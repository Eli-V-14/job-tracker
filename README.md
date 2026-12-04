# job-tracker
Job application tracker built as a microservices app: a Flask web app and REST API for logging applications and updating their status, a stats service that analyzes your job search, and Redis for storage. Each service is containerized with Docker, pushed to Google Artifact Registry, and deployed to Google Kubernetes Engine (GKE). The API is protected with API keys, and every endpoint's usage is counted and reported through an admin endpoint. Built for the CSC5201 Microservices final project.

## Architecture

```
browser / API client -> tracker (LoadBalancer :80) -> stats (ClusterIP :5000)
                               |                             |
                               \-> redis (ClusterIP :6379) <-/
```

| Service | Job | Exposed |
|---|---|---|
| `tracker` | Web UI, REST API for applications, admin usage endpoint | Public (LoadBalancer) |
| `stats` | Computes totals, response rate, offer rate, average salary | Internal (ClusterIP) |
| `redis` | Stores each application as a hash, a `next_id` counter, and usage counters | Internal (ClusterIP) |

The tracker calls the stats service over REST. If the stats service is down, the tracker still works and only hides the stats panel.

## Installation

### Run locally (Docker Desktop must be running)

```
git clone https://github.com/Eli-V-14/job-tracker.git
cd job-tracker
docker compose up --build
```

Open http://localhost:8080. Locally the keys are `dev-api-key` and `dev-admin-key` (set in `docker-compose.yml`).

### Deploy to GKE (PowerShell)

Requires the `gcloud` CLI, `kubectl`, and Docker.

```
gcloud artifacts repositories create job-tracker --repository-format=docker --location=us-central1
gcloud auth configure-docker us-central1-docker.pkg.dev

docker build -t us-central1-docker.pkg.dev/gke-flask-kubernetes/job-tracker/tracker:v1 .
docker build -t us-central1-docker.pkg.dev/gke-flask-kubernetes/job-tracker/stats:v1 ./stats
docker push us-central1-docker.pkg.dev/gke-flask-kubernetes/job-tracker/tracker:v1
docker push us-central1-docker.pkg.dev/gke-flask-kubernetes/job-tracker/stats:v1

gcloud container clusters create-auto job-tracker-cluster --region=us-central1
gcloud container clusters get-credentials job-tracker-cluster --region=us-central1

# the API keys live in a Kubernetes Secret, not in the code; pick your own values
kubectl create secret generic job-tracker-keys --from-literal=API_KEY=<your-api-key> --from-literal=ADMIN_KEY=<your-admin-key>

kubectl apply -f k8s/
kubectl get service tracker --watch
```

Open `http://<EXTERNAL-IP>` once the tracker service has an external IP.

### Clean up

```
kubectl delete -f k8s/
gcloud container clusters delete job-tracker-cluster --region=us-central1
```

## Import and export

The **Import / Export** tab moves applications between the tracker and a spreadsheet.

- **Import:** save your Excel or Google Sheet as CSV and upload it. Spreadsheets are laid out differently for everyone, so the tracker:
  1. finds the row with the column names, skipping any title or summary rows above it
  2. guesses which column is the company, job title, location, status, date and salary from common column names
  3. shows a review screen where you fix any wrong guesses and match your own status words (for example, "Ghosted" to Applied) to the tracker's
  4. cleans the values (`$124,127.00` becomes `124127`, `9/13/2026` becomes `2026-09-13`, `Not Available` becomes blank) and skips rows that are already on the board
- **Export:** downloads every application as a CSV that opens in Excel or Google Sheets and can be imported back without changes.

## API documentation

Base URL: `http://localhost:8080` locally, or `http://<EXTERNAL-IP>` on GKE. All request and response bodies are JSON.

### Authentication
| Path | Header |
|---|---|
| `/api/*` | `X-API-Key: <API_KEY>` |
| `/admin/*` | `X-Admin-Key: <ADMIN_KEY>` |

A missing or wrong key returns `401 {"error": "invalid or missing API key"}`.

### Endpoints
| Method | Path | Description | Success | Errors |
|---|---|---|---|---|
| GET | `/api/applications` | List all applications | 200 | 401 |
| POST | `/api/applications` | Create an application (status starts as `applied`) | 201 | 400, 401 |
| GET | `/api/applications/<id>` | Get one application | 200 | 401, 404 |
| PUT | `/api/applications/<id>` | Update any fields, including `status` | 200 | 400, 401, 404 |
| DELETE | `/api/applications/<id>` | Delete an application | 204 | 401, 404 |
| GET | `/admin/usage` | Request counts per endpoint for each service | 200 | 401 |
| GET | `/health` | Checks the Redis connection (no key needed) | 200 | 500 |

**Application fields:** `company_name`, `job_title`, `salary_min`, `salary_max` (whole numbers), and `date_applied` (`YYYY-MM-DD`) are required; `location` and `company_description` are optional. `status` is one of `applied`, `interviewing`, `offer`, `rejected`. When an application moves to `interviewing` or `offer`, the tracker also sets `interviewed: "1"` so the stats flow can tell a rejection after an interview from one without.

### Use cases (PowerShell)

```powershell
$base = "http://localhost:8080"
$headers = @{ "X-API-Key" = "dev-api-key" }
```

**1. Log a new application**
```powershell
$body = @{ company_name = "Acme"; job_title = "Software Engineer"; location = "Remote"; salary_min = 90000; salary_max = 120000; date_applied = "2026-12-01" } | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri "$base/api/applications" -Headers $headers -ContentType "application/json" -Body $body
```
Response (201):
```json
{"id": 1, "company_name": "Acme", "company_description": "", "job_title": "Software Engineer",
 "location": "Remote", "salary_min": "90000", "salary_max": "120000", "date_applied": "2026-12-01", "status": "applied"}
```

**2. See all applications**
```powershell
Invoke-RestMethod -Uri "$base/api/applications" -Headers $headers
```

**3. Got an interview, so update the status**
```powershell
$body = @{ status = "interviewing" } | ConvertTo-Json
Invoke-RestMethod -Method Put -Uri "$base/api/applications/1" -Headers $headers -ContentType "application/json" -Body $body
```

**4. Remove an application**
```powershell
Invoke-RestMethod -Method Delete -Uri "$base/api/applications/1" -Headers $headers
```

**5. Admin: check endpoint usage**
```powershell
Invoke-RestMethod -Uri "$base/admin/usage" -Headers @{ "X-Admin-Key" = "dev-admin-key" }
```
Response:
```json
{"tracker": {"GET /api/applications": 12, "POST /api/applications": 3, "GET /": 20},
 "stats": {"GET /stats": 20}}
```

## Performance testing

`loadtest.py` uses only the Python standard library. It sends requests at increasing numbers of concurrent users and prints the average, 95th-percentile and maximum latency and the throughput at each level.

```
python loadtest.py http://<EXTERNAL-IP>/api/applications --api-key <your-api-key>
```

To show scalability, run it with one tracker pod, scale up, and run it again:

```
kubectl scale deployment tracker --replicas=3
kubectl get pods
python loadtest.py http://<EXTERNAL-IP>/api/applications --api-key <your-api-key>
```

Each tracker pod runs one gunicorn worker and requests a quarter of a CPU, so one pod saturates quickly under load. With more replicas the load balancer spreads requests across pods, and latency at high concurrency should drop.

### Results
_Add the output of both runs here._
