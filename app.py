import json
import os
import socket
import urllib.request

import redis
from flask import Flask, Response, render_template, request, redirect, url_for

import importer

app = Flask(__name__)
app.config['MAX_CONTENT_LENGTH'] = 5 * 1024 * 1024  # largest spreadsheet upload: 5 MB

# REDIS_HOST is "redis" in Docker Compose and Kubernetes (the service name), localhost otherwise
r = redis.Redis(host=os.environ.get('REDIS_HOST', 'localhost'), port=6379, decode_responses=True)

@app.before_request
def count_request():
    # one counter per endpoint, e.g. "GET /api/applications/<int:application_id>"
    rule = request.url_rule.rule if request.url_rule else 'unknown'
    r.hincrby('usage:tracker', f'{request.method} {rule}', 1)

# keys come from environment variables (a Kubernetes Secret when deployed); the defaults are for local testing only
API_KEY = os.environ.get('API_KEY', 'dev-api-key')
ADMIN_KEY = os.environ.get('ADMIN_KEY', 'dev-admin-key')


@app.before_request
def check_access():
    if request.path.startswith('/api/') and request.headers.get('X-API-Key') != API_KEY:
        return {'error': 'invalid or missing API key'}, 401
    if request.path.startswith('/admin/') and request.headers.get('X-Admin-Key') != ADMIN_KEY:
        return {'error': 'invalid or missing admin key'}, 401

STATUSES = ['applied', 'interviewing', 'offer', 'rejected']

# the stats microservice; "stats" is its service name in Docker Compose and Kubernetes
STATS_URL = os.environ.get('STATS_URL', 'http://localhost:5000')


def get_stats():
    # if the stats service is down, return None so the tracker page still works without it
    try:
        stats_request = urllib.request.Request(f'{STATS_URL}/stats', headers={'X-API-Key': API_KEY})
        with urllib.request.urlopen(stats_request, timeout=2) as response:
            return json.load(response)
    except Exception:
        return None


def load_applications():
    # each application is a Redis hash at "application:<id>"; "next_id" counts how many ids were handed out
    # a pipeline sends all the reads to Redis in one round trip instead of one per application
    last_id = int(r.get('next_id') or 0)
    ids = list(range(last_id, 0, -1))  # newest first
    pipe = r.pipeline()
    for application_id in ids:
        pipe.hgetall(f'application:{application_id}')
    return {application_id: application for application_id, application in zip(ids, pipe.execute()) if application}


@app.route('/')
@app.route('/applications')
def applications():
    apps = load_applications()

    counts = {status: 0 for status in STATUSES}
    for application in apps.values():
        counts[application['status']] += 1

    # values already saved, for the suggestions in the Add Job form
    companies = sorted({application['company_name'] for application in apps.values()}, key=str.lower)
    job_titles = sorted({application['job_title'] for application in apps.values()}, key=str.lower)
    locations = sorted({application.get('location', '') for application in apps.values()} - {''}, key=str.lower)

    # optional ?status=offer filter, applied after counting so the summary always shows totals
    selected = request.args.get('status')
    if selected in STATUSES:
        apps = {i: a for i, a in apps.items() if a['status'] == selected}

    return render_template('starting-page.html', page='board', apps=apps, statuses=STATUSES, counts=counts,
                           companies=companies, job_titles=job_titles, locations=locations, selected=selected, pod=socket.gethostname())


@app.route('/stats')
def stats_page():
    # the Stats tab: numbers come from the stats microservice over REST
    return render_template('starting-page.html', page='stats', stats=get_stats(), pod=socket.gethostname())


# ---------- Import / Export ----------

def import_page(**context):
    return render_template('starting-page.html', page='import', pod=socket.gethostname(), **context)


@app.route('/import')
def import_start():
    return import_page()


@app.route('/import', methods=['POST'])
def import_upload():
    # step 1: read the uploaded CSV and show the review screen with our best guess at the column mapping
    upload = request.files.get('file')
    if not upload or not upload.filename.lower().endswith('.csv'):
        return import_page(error='Please choose a .csv file. In Google Sheets use File > Download > CSV; '
                                 'in Excel use Save As > CSV.')
    return import_review(importer.decode(upload.read()))


def import_review(csv_text, error=None):
    rows = importer.parse_rows(csv_text)
    if not rows:
        return import_page(error='That file is empty.')
    header_index = importer.find_header_row(rows)
    headers = rows[header_index]
    data = [row for row in rows[header_index + 1:] if any(cell.strip() for cell in row)]
    mapping = importer.guess_mapping(headers)

    # every different status written in the file, so the user can match each one to ours
    status_values = []
    if 'status' in mapping:
        column = mapping['status']
        status_values = sorted({row[column].strip() for row in data if column < len(row)} - {''})[:30]

    # the CSV text rides along in a hidden field, so step 2 works on any pod without saving the upload anywhere
    return import_page(review=True, error=error, csv_text=csv_text, header_index=header_index, headers=headers,
                       preview=data[:5], row_count=len(data), mapping=mapping, fields=importer.FIELDS,
                       status_values=status_values,
                       status_guesses={value: importer.guess_status(value) for value in status_values},
                       status_choices=importer.STATUS_CHOICES)


@app.route('/import/confirm', methods=['POST'])
def import_confirm():
    # step 2: apply the mapping the user confirmed and save each row
    csv_text = request.form['csv_text']
    header_index = int(request.form['header_index'])
    mapping = {field: int(request.form[field]) for field in importer.FIELDS if request.form.get(field)}
    if 'company_name' not in mapping or 'job_title' not in mapping:
        return import_review(csv_text, error='Choose which columns hold the company and the job title.')

    status_map = {request.form[f'status_value_{i}']: request.form[f'status_map_{i}']
                  for i in range(int(request.form.get('status_count', 0)))}

    # skip rows already on the board (same company, title and date), so importing twice is safe
    def same_job(a):
        return a['company_name'].lower(), a['job_title'].lower(), a.get('date_applied', '')
    existing = {same_job(a) for a in load_applications().values()}

    imported = duplicates = skipped = 0
    for row in importer.parse_rows(csv_text)[header_index + 1:]:
        if not any(cell.strip() for cell in row):
            continue  # blank line
        application = importer.build_application(row, mapping, status_map)
        if not application['company_name'] or not application['job_title']:
            skipped += 1
            continue
        if same_job(application) in existing:
            duplicates += 1
            continue
        existing.add(same_job(application))
        r.hset(f'application:{r.incr("next_id")}', mapping=application)
        imported += 1

    return import_page(result={'imported': imported, 'duplicates': duplicates, 'skipped': skipped})


@app.route('/applications/clear', methods=['POST'])
def clear_applications():
    # removes every application (usage counters are kept); the form makes you type DELETE first
    if request.form.get('confirm') != 'DELETE':
        return import_page(error='Nothing was deleted. Type DELETE in the box to confirm.')
    keys = list(r.scan_iter('application:*'))
    if keys:
        r.delete(*keys)
    r.delete('next_id')
    return import_page(cleared=len(keys))


@app.route('/export')
def export_csv():
    applications = sorted(load_applications().values(), key=lambda a: a['company_name'].lower())
    return Response(importer.to_csv(applications), mimetype='text/csv',
                    headers={'Content-Disposition': 'attachment; filename=job-applications.csv'})


@app.route('/applications', methods=['POST'])
def add_application():
    application_id = r.incr('next_id')  # INCR adds 1 and returns the new value in one step
    r.hset(f'application:{application_id}', mapping={
        'company_name': request.form['company_name'],
        'company_description': request.form.get('company_description', ''),
        'job_title': request.form['job_title'],
        'location': request.form.get('location', ''),
        'salary_min': request.form['salary_min'],
        'salary_max': request.form['salary_max'],
        'status': 'applied',
        'date_applied': request.form['date_applied'],
    })
    return redirect(url_for('applications'))


@app.route('/applications/<int:application_id>/edit', methods=['POST'])
def edit_application(application_id):
    # the Edit form in the job popup sends every field back, so overwrite them all (status is changed by dragging)
    key = f'application:{application_id}'
    if r.exists(key):
        r.hset(key, mapping={field: request.form.get(field, '') for field in FIELDS})
        # "I had an interview" checkbox: decides whether a rejection counts as before or after an interview
        if request.form.get('interviewed') or r.hget(key, 'status') in ('interviewing', 'offer'):
            r.hset(key, 'interviewed', '1')
        else:
            r.hdel(key, 'interviewed')
    return redirect(url_for('applications'))


@app.route('/applications/<int:application_id>/status', methods=['POST'])
def update_status(application_id):
    r.hset(f'application:{application_id}', mapping=status_update(request.form['status']))
    return redirect(url_for('applications'))


def status_update(status):
    # remember that a job reached the interview stage, so a later rejection shows as "after interview" in the stats flow
    update = {'status': status}
    if status in ('interviewing', 'offer'):
        update['interviewed'] = '1'
    return update


@app.route('/applications/<int:application_id>/delete', methods=['POST'])
def delete_application(application_id):
    r.delete(f'application:{application_id}')
    return redirect(url_for('applications'))


@app.route('/health')
def health():
    r.ping()  # raises an error (500) if Redis is unreachable
    return {'status': 'ok'}

# ---------- REST API ----------

FIELDS = ['company_name', 'company_description', 'job_title', 'location', 'salary_min', 'salary_max', 'date_applied']
REQUIRED = ['company_name', 'job_title', 'salary_min', 'salary_max', 'date_applied']


def bad_salaries(data):
    # salaries must be whole numbers, otherwise the stats service can't average them
    return [field for field in ('salary_min', 'salary_max') if field in data and not str(data[field]).isdigit()]


@app.route('/api/applications', methods=['GET'])
def api_list_applications():
    # oldest first
    return [{'id': application_id, **application}
            for application_id, application in reversed(load_applications().items())]


@app.route('/api/applications', methods=['POST'])
def api_create_application():
    data = request.get_json(silent=True) or {}
    missing = [field for field in REQUIRED if not data.get(field)]
    if missing:
        return {'error': f'missing fields: {", ".join(missing)}'}, 400
    if bad_salaries(data):
        return {'error': f'must be whole numbers: {", ".join(bad_salaries(data))}'}, 400

    application_id = r.incr('next_id')
    application = {field: str(data.get(field, '')) for field in FIELDS}
    application['status'] = 'applied'
    r.hset(f'application:{application_id}', mapping=application)
    return {'id': application_id, **application}, 201


@app.route('/api/applications/<int:application_id>', methods=['GET'])
def api_get_application(application_id):
    application = r.hgetall(f'application:{application_id}')
    if not application:
        return {'error': 'application not found'}, 404
    return {'id': application_id, **application}


@app.route('/api/applications/<int:application_id>', methods=['PUT'])
def api_update_application(application_id):
    key = f'application:{application_id}'
    if not r.exists(key):
        return {'error': 'application not found'}, 404

    data = request.get_json(silent=True) or {}
    if 'status' in data and data['status'] not in STATUSES:
        return {'error': f'status must be one of: {", ".join(STATUSES)}'}, 400
    if bad_salaries(data):
        return {'error': f'must be whole numbers: {", ".join(bad_salaries(data))}'}, 400

    updates = {field: str(data[field]) for field in FIELDS if field in data}
    if 'status' in data:
        updates.update(status_update(data['status']))
    if updates:
        r.hset(key, mapping=updates)
    return {'id': application_id, **r.hgetall(key)}


@app.route('/api/applications/<int:application_id>', methods=['DELETE'])
def api_delete_application(application_id):
    if not r.delete(f'application:{application_id}'):
        return {'error': 'application not found'}, 404
    return '', 204


# ---------- Admin ----------

@app.route('/admin/usage')
def admin_usage():
    # both services write their counters to the shared Redis, so one endpoint can report them all
    return {
        service: {endpoint: int(count) for endpoint, count in r.hgetall(f'usage:{service}').items()}
        for service in ('tracker', 'stats')
    }