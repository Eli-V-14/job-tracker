"""Simple load test: sends requests at increasing concurrency and reports latency.

Usage:
    python loadtest.py http://localhost:8080/api/applications --api-key dev-api-key
    python loadtest.py http://<EXTERNAL-IP>/api/applications --api-key <key> --levels 1,10,25,50 --requests 300
"""
import argparse
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor


def timed_get(url, headers):
    start = time.perf_counter()
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30) as response:
            response.read()
            ok = response.status == 200
    except Exception:
        ok = False
    return time.perf_counter() - start, ok


def main():
    parser = argparse.ArgumentParser(description='Measure response latency under load.')
    parser.add_argument('url', help='full URL to hit, e.g. http://localhost:8080/api/applications')
    parser.add_argument('--api-key', help='sent as the X-API-Key header')
    parser.add_argument('--levels', default='1,5,10,25,50', help='comma-separated concurrent users to test')
    parser.add_argument('--requests', type=int, default=200, help='requests sent at each level')
    args = parser.parse_args()

    headers = {'X-API-Key': args.api_key} if args.api_key else {}
    levels = [int(level) for level in args.levels.split(',')]

    print(f"{'users':>6} {'requests':>9} {'errors':>7} {'avg ms':>8} {'p95 ms':>8} {'max ms':>8} {'req/s':>7}")
    for users in levels:
        start = time.perf_counter()
        with ThreadPoolExecutor(max_workers=users) as pool:
            results = list(pool.map(lambda _: timed_get(args.url, headers), range(args.requests)))
        elapsed = time.perf_counter() - start

        times = sorted(seconds * 1000 for seconds, ok in results if ok)
        errors = len(results) - len(times)
        if times:
            avg = sum(times) / len(times)
            p95 = times[min(len(times) - 1, int(len(times) * 0.95))]
            slowest = times[-1]
        else:
            avg = p95 = slowest = 0
        print(f'{users:>6} {len(results):>9} {errors:>7} {avg:>8.1f} {p95:>8.1f} {slowest:>8.1f} {len(results) / elapsed:>7.1f}')


if __name__ == '__main__':
    main()
