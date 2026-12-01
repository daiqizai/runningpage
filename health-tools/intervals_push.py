"""Backfill missing Intervals.icu wellness fields from verified local Huawei metrics."""
import argparse
import base64
import json
import os
from pathlib import Path
import sqlite3
import sys
import urllib.error
import urllib.request

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / 'work/health-integration'))
from credential import read_key

DEFAULT_DB = HERE.parent / 'outputs/health-data/health.sqlite'


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def build_updates(db, start_day=None, end_day=None):
    existing = {
        day: json.loads(raw)
        for day, raw in db.execute('SELECT day, row_json FROM live_intervals_wellness')
    }
    weights = {}
    for day, val in db.execute("""
        SELECT r.day, p.value_number
        FROM live_huawei_records r JOIN huawei_sample_points p ON p.record = r.id
        WHERE p.key = 'WEIGHT_BODYFAT_BROAD' AND p.value_number > 0 AND r.day IS NOT NULL
        ORDER BY r.start_ms
    """):
        weights[day] = round(float(val), 2)

    sql = """
        SELECT day, huawei_rest_hr, huawei_sleep_hrv_ms, huawei_sleep_min, huawei_sleep_score,
               huawei_sleep_hr, huawei_sleep_resp_rate, huawei_spo2_pct, huawei_steps,
               huawei_floors, huawei_vo2max
        FROM daily
        WHERE day BETWEEN ? AND ?
        ORDER BY day
    """
    rows = db.execute(sql, (start_day or '0001-01-01', end_day or '9999-12-31')).fetchall()
    updates = []
    for (day, rest_hr, hrv_ms, sleep_min, sleep_score, sleep_hr,
         resp_rate, spo2, steps, floors, vo2max) in rows:
        cur = existing.get(day, {})
        patch = {}
        candidates = {
            'hrv': round(float(hrv_ms), 1) if hrv_ms and hrv_ms > 0 else None,
            'avgSleepingHR': round(float(sleep_hr), 1) if sleep_hr and sleep_hr > 0 else None,
            'spO2': round(float(spo2), 1) if spo2 and 0 < spo2 <= 100 else None,
            'respiration': round(float(resp_rate), 1) if resp_rate and resp_rate > 0 else None,
            'restingHR': int(round(float(rest_hr))) if rest_hr and rest_hr > 0 else None,
            'sleepSecs': int(round(float(sleep_min) * 60)) if sleep_min and sleep_min > 0 else None,
            'sleepScore': round(float(sleep_score), 1) if sleep_score and sleep_score > 0 else None,
            'steps': int(round(float(steps))) if steps and steps > 0 else None,
            'floorsClimbed': round(float(floors), 1) if floors and floors > 0 else None,
            'vo2max': round(float(vo2max), 1) if vo2max and vo2max > 0 else None,
            'weight': weights.get(day),
        }
        for field, value in candidates.items():
            if value is not None and cur.get(field) is None:
                patch[field] = value
        if patch:
            updates.append({'id': day, **patch})
    return updates


def push_bulk(updates):
    secret = read_key()
    auth = 'Basic ' + base64.b64encode(('API_KEY:' + secret).encode('ascii')).decode('ascii')
    opener = urllib.request.build_opener(NoRedirect)

    def req(method, path, payload=None):
        headers = {'Authorization': auth, 'User-Agent': 'PersonalTrainingData/1.0'}
        data = None
        if payload is not None:
            headers['Content-Type'] = 'application/json'
            data = json.dumps(payload, separators=(',', ':')).encode('utf-8')
        request = urllib.request.Request('https://intervals.icu/api/v1/' + path, data=data, headers=headers, method=method)
        with opener.open(request, timeout=45) as rsp:
            return rsp.status, rsp.read()

    _, raw = req('GET', 'athlete/0')
    athlete = json.loads(raw)
    aid = athlete['id']
    status, _ = req('PUT', f'athlete/{aid}/wellness-bulk', updates)
    return {'athlete': aid, 'httpStatus': status, 'updatedDays': len(updates)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', type=Path, default=Path(os.environ.get('HEALTH_DATABASE', DEFAULT_DB)))
    parser.add_argument('--from', dest='start_day', help='Start ISO date YYYY-MM-DD')
    parser.add_argument('--to', dest='end_day', help='End ISO date YYYY-MM-DD')
    parser.add_argument('--apply', action='store_true', help='Actually PUT updates to Intervals.icu (default: dry-run)')
    args = parser.parse_args()

    uri = args.database.resolve().as_uri() + '?mode=ro'
    if sys.platform != 'win32':
        uri += '&immutable=1'
    with sqlite3.connect(uri, uri=True) as db:
        updates = build_updates(db, args.start_day, args.end_day)

    field_counts = {}
    for row in updates:
        for k in row:
            if k != 'id':
                field_counts[k] = field_counts.get(k, 0) + 1

    summary = {
        'mode': 'apply' if args.apply else 'dry-run',
        'daysToUpdate': len(updates),
        'firstDay': updates[0]['id'] if updates else None,
        'lastDay': updates[-1]['id'] if updates else None,
        'fieldCounts': field_counts,
        'recentSample': updates[-3:],
    }
    if args.apply and updates:
        try:
            summary['remote'] = push_bulk(updates)
        except urllib.error.HTTPError as err:
            summary['error'] = f'Intervals HTTP {err.code}: check if API key has WELLNESS:WRITE permission'
            print(json.dumps(summary, ensure_ascii=False, indent=2))
            return 1
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
