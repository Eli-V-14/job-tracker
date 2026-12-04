import os
from datetime import date, timedelta

import redis
from flask import Flask, request

app = Flask(__name__)

# same Redis the tracker writes to; REDIS_HOST is "redis" in Docker Compose and Kubernetes
r = redis.Redis(host=os.environ.get('REDIS_HOST', 'localhost'), port=6379, decode_responses=True)

@app.before_request
def count_request():
    rule = request.url_rule.rule if request.url_rule else 'unknown'
    r.hincrby('usage:stats', f'{request.method} {rule}', 1)

API_KEY = os.environ.get('API_KEY', 'dev-api-key')
STATUSES = ['applied', 'interviewing', 'offer', 'rejected']


@app.before_request
def check_access():
    if request.path != '/health' and request.headers.get('X-API-Key') != API_KEY:
        return {'error': 'invalid or missing API key'}, 401

def load_applications():
    # a pipeline sends all the reads to Redis in one round trip instead of one per application
    last_id = int(r.get('next_id') or 0)
    pipe = r.pipeline()
    for application_id in range(1, last_id + 1):
        pipe.hgetall(f'application:{application_id}')
    return [application for application in pipe.execute() if application]


def average(values):
    # only count salaries that were filled in, so "Not Available" doesn't drag the average toward 0
    numbers = [int(value) for value in values if str(value).isdigit()]
    return round(sum(numbers) / len(numbers)) if numbers else 0


@app.route('/stats')
def stats():
    applications = load_applications()
    total = len(applications)
    # how many applications are in each status, used for the flow chart on the Stats page
    by_status = {status: sum(1 for a in applications if a.get('status') == status) for status in STATUSES}

    # where each application ended up, for the Sankey flow chart; the tracker sets "interviewed" when a job reaches interviewing
    rejected_after_interview = sum(1 for a in applications if a.get('status') == 'rejected' and a.get('interviewed') == '1')
    flow = {
        'no_response': by_status['applied'],
        'rejected_no_interview': by_status['rejected'] - rejected_after_interview,
        'interviewed': by_status['interviewing'] + by_status['offer'] + rejected_after_interview,
        'still_interviewing': by_status['interviewing'],
        'offer': by_status['offer'],
        'rejected_after_interview': rejected_after_interview,
    }
    if total == 0:
        return {'total': 0, 'this_week': 0, 'response_rate': 0, 'offer_rate': 0,
                'avg_salary_min': 0, 'avg_salary_max': 0, 'by_status': by_status, 'flow': flow}

    week_ago = date.today() - timedelta(days=7)
    this_week = 0
    for application in applications:
        try:
            if date.fromisoformat(application['date_applied']) >= week_ago:
                this_week += 1
        except (KeyError, ValueError):
            pass

    # "responded" = the company got back to you in any way (moved past "applied")
    responded = sum(1 for a in applications if a.get('status') in ('interviewing', 'offer', 'rejected'))
    offers = sum(1 for a in applications if a.get('status') == 'offer')

    return {
        'total': total,
        'this_week': this_week,
        'response_rate': round(100 * responded / total),
        'offer_rate': round(100 * offers / total),
        'avg_salary_min': average(a.get('salary_min') for a in applications),
        'avg_salary_max': average(a.get('salary_max') for a in applications),
        'by_status': by_status,
        'flow': flow,
    }


@app.route('/health')
def health():
    r.ping()
    return {'status': 'ok'}
