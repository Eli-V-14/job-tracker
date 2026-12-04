# job-tracker
Job application tracker built as a microservices app for the CSC5201 Microservices final project.

## Features

- **Board:** applications sit in Applied, Interviewing, Offer, and Rejected columns. Drag a card to change its status. Each column scrolls on its own.
- **Job details:** click a card to see the company overview, location, salary range, and date applied, and to edit or delete it.
- **Filters:** search by company, title, or location, filter by when you applied, and sort by date, company, or salary.
- **Suggestions:** the Add Job form suggests companies, job titles, and locations you've already entered.
- **Stats page:** totals, response rate, offer rate, average salary, and a Sankey chart showing how applications flow from applied to interviewing to offers and rejections. It also separates rejections before an interview from rejections after one.
- **Import and export:** bring in an existing Excel or Google Sheets tracker as CSV, whatever its layout, or download everything as a CSV.
- **REST API:** create, read, update, and delete applications as JSON, protected with an API key.
- **Usage statistics:** every endpoint's request count is recorded and reported through an admin endpoint protected with a separate admin key.

## How it's built

Three services: a Flask **tracker** (web UI, REST API, admin endpoint), a Flask **stats** service that analyzes the job search, and **Redis** for storage. The tracker talks to the stats service over REST. Each service runs in its own Docker container. The images are pushed to Google Artifact Registry and deployed to Google Kubernetes Engine (GKE) with Deployments, Services, a public load balancer, and a Kubernetes Secret for the API keys. The tracker keeps no data of its own, so it can be scaled to more pods with one command.

## Architecture

```
browser / API client -> tracker (LoadBalancer :80) -> stats (ClusterIP :5000)
                               |                             |
                               \-> redis (ClusterIP :6379) <-/
```

| Service | Job | Exposed |
|---|---|---|
| `tracker` | Web UI, REST API, CSV import/export, admin usage endpoint | Public (LoadBalancer) |
| `stats` | Computes totals, response rate, offer rate, average salary, and the application flow | Internal (ClusterIP) |
| `redis` | Stores each application as a hash, a `next_id` counter, and usage counters | Internal (ClusterIP) |

The tracker calls the stats service over REST. If the stats service is down, the board still works and only the Stats page shows a message.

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

Run against `GET /api/applications` on GKE Autopilot (each tracker pod: 1 gunicorn worker, 250m CPU, 512Mi), 300 requests per concurrency level, from one client machine.

**1 tracker pod**
```
 users  requests  errors   avg ms   p95 ms   max ms   req/s
     1       300       0    171.1    243.9   7726.3     5.8
    10       300       0    624.9   1099.2   1250.6    15.8
    25       300       0   1391.0   1871.6   2852.4    17.3
    50       300       0   2627.7   3513.4   3539.7    17.1
```

**3 tracker pods** (`kubectl scale deployment tracker --replicas=3`)
```
 users  requests  errors   avg ms   p95 ms   max ms   req/s
     1       300       0    145.2    182.2    411.0     6.9
    10       300       0    244.4    430.2    549.9    40.1
    25       300       0    510.5    847.7   1144.1    46.8
    50       300       0    975.6   1521.4   1639.1    45.1
```

| Concurrent users | Throughput, 1 → 3 pods | Avg latency, 1 → 3 pods | p95 latency, 1 → 3 pods |
|---|---|---|---|
| 1 | 5.8 → 6.9 req/s | 171 → 145 ms | 244 → 182 ms |
| 10 | 15.8 → 40.1 req/s (2.5x) | 625 → 244 ms | 1,099 → 430 ms |
| 25 | 17.3 → 46.8 req/s (2.7x) | 1,391 → 511 ms | 1,872 → 848 ms |
| 50 | 17.1 → 45.1 req/s (2.6x) | 2,628 → 976 ms (63% lower) | 3,513 → 1,521 ms (57% lower) |

**What it shows:**
- **With one pod, throughput stops at about 17 requests per second.** From 25 to 50 users, latency keeps climbing and throughput stays flat, because extra requests wait in line for the single worker.
- **With three pods, the load balancer spreads requests across them.** Throughput rises about 2.6x, close to the 3x you'd expect if scaling were perfect, and latency at 50 users drops by about 60%.
- **Scaling didn't take any code changes,** only one `kubectl scale` command, because the tracker keeps no data of its own (everything is in Redis).
- **Three pods still stop at about 45–47 requests per second.** More pods should push that higher until the single Redis or the client machine becomes the bottleneck.
- **At 1 user, the two runs are close,** because a single user never fills even one pod.
- The 7.7 s max in the first 1-pod run is a one-off from the first request warming up the connection.
