"""Resume a read-only Huawei backfill against the exporter installed in WSL."""
import argparse
import calendar
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import time
import zlib


def packed(value):
    return json.dumps(value, separators=(',', ':'), ensure_ascii=False).encode()


def main():
    parser = argparse.ArgumentParser()
    for key in ('repo', 'session', 'cache'):
        parser.add_argument('--' + key, type=Path, required=True)
    args = parser.parse_args()
    sys.path.insert(0, str(args.repo / 'scripts'))
    import health
    import export as plan
    os.umask(0o077)
    args.cache.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(args.cache)
    db.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS config(key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE IF NOT EXISTS replies(id INTEGER PRIMARY KEY, job TEXT, endpoint TEXT, params TEXT,
            sha256 TEXT, payload BLOB, error TEXT, UNIQUE(endpoint, params));
        CREATE TABLE IF NOT EXISTS coverage(job TEXT PRIMARY KEY, status TEXT, pages INTEGER, records INTEGER,
            first_day TEXT, last_day TEXT, target INTEGER, last_cursor INTEGER, note TEXT);
    """)
    get = lambda key: db.execute('SELECT value FROM config WHERE key=?',(key,)).fetchone()
    def set_value(key, value):
        db.execute('INSERT OR REPLACE INTO config VALUES(?,?)',(key,str(value)))
        db.commit()
    if get('halt'):
        print('Huawei previously stopped:', get('halt')[0], flush=True)
        return
    today = dt.datetime.now(health.ZONE)
    if not get('snapshot'):
        set_value('snapshot', today.isoformat())
    end = dt.datetime.fromisoformat(get('snapshot')[0])
    client = health.Client(args.session)
    try:
        client.ready()
    except health.HealthError as e:
        set_value('session_failure', e)
        print('Huawei session failed:', str(e), flush=True)
        return
    print('Huawei account session validated.', flush=True)
    calls = db.execute('SELECT count(*) FROM replies').fetchone()[0]
    def request(job, path, params):
        nonlocal calls
        p = json.dumps(params, separators=(',', ':'), sort_keys=True)
        ck = db.execute('SELECT payload,error FROM replies WHERE endpoint=? AND params=?',(path,p)).fetchone()
        if ck:
            return json.loads(zlib.decompress(ck[0])) if ck[0] is not None else None
        response = None
        error = None
        for attempt in range(3):
            try:
                response = client.query(path, params)
                break
            except health.HealthError as e:
                error = str(e)
                if 'Network or JSON failure' in error and attempt < 2:
                    time.sleep(2 ** (attempt + 1))
                    continue
                break
        data = packed(response) if response is not None else None
        error = None if data is not None else error
        db.execute('INSERT INTO replies(job,endpoint,params,sha256,payload,error) VALUES(?,?,?,?,?,?)',
                   (job,path,p,hashlib.sha256(data).hexdigest() if data else None,
                    zlib.compress(data,2) if data else None,error))
        db.commit()
        calls += 1
        if calls % 100 == 0:
            print('Huawei requests saved:', calls, 'current series:', job, flush=True)
        if error and any(x in error for x in ('HTTP 401','HTTP 403','HTTP 429','/commonAbility/')):
            set_value('halt', error)
            raise SystemExit('Huawei stopped: ' + error)
        time.sleep(.15)
        return response
    definitions=json.loads((args.repo/'references/type-mapping.json').read_text())['types']
    definitions += [dict(typeId=k,name=v,category=0,cloudType=k,subTypes=[]) for k,v in plan.CORE.items()]
    kinds = {i['cloudType']:i['category'] for i in definitions
             if i['category'] in (0,1,2) and i['typeId'] not in (33259,33260) and i['typeId'] not in plan.INVALID_TYPES}
    targets = {}
    ids = sorted(set(kinds) | {1})
    for i in range(0,len(ids),25):
        rsp = request('versions',plan.VERSIONS,{'syncKeys':[{'type':n,'dataType':2} for n in ids[i:i+25]]})
        if rsp:
            targets.update({x['type']:int(x['version']) for x in rsp.get('versions',[])})
    def record_day(row):
        if row.get('recordDay'):
            try: return dt.datetime.strptime(str(row['recordDay']), '%Y%m%d').date()
            except ValueError: pass
        ms = row.get('startTime') or row.get('endTime')
        if isinstance(ms,(int,float)) and 86400000 <= ms <= 4102444800000:
            return dt.datetime.fromtimestamp(ms/1000,health.ZONE).date()
    def version_walk(job, path, params, target):
        if db.execute('SELECT 1 FROM coverage WHERE job=?',(job,)).fetchone(): return
        cursor = 0
        first = last = None
        nums = pages = 0
        while True:
            rsp=request(job,path,dict(params,version=cursor))
            if rsp is None:
                status, note = 'partial','request failed'
                break
            pages+=1
            rows=plan.records(rsp)
            nums+=len(rows)
            for row in rows:
                d=record_day(row)
                if d:
                    first=min(first,d) if first else d
                    last=max(last,d) if last else d
            nxt=int(rsp.get('currentVersion') or 0)
            if target is not None and nxt>=target:
                status,note='complete','reached snapshot version'
                cursor=nxt
                break
            if nxt<=cursor:
                status,note='partial','no target or cursor stopped advancing'
                break
            cursor=nxt
        db.execute('INSERT INTO coverage VALUES(?,?,?,?,?,?,?,?,?)',
            (job,status,pages,nums,str(first) if first else None,str(last) if last else None,target,cursor,note))
        db.commit()
        if nums and (nums>=1000 or job=='workouts'):
            print(job,nums,str(first),str(last),status,flush=True)
    version_walk('workouts',plan.TRACK,dict(dataType=2,deviceCode=0),None)
    for kind in sorted(kinds,key=lambda k:(k not in (7,500044,9), k)):
        category=kinds[kind]
        param=dict(type=kind,dataType=2)
        param.update({'dataSource':2} if category==2 else {'deviceCode':0})
        if category==1: param['subTypes']=[]
        version_walk('type/'+str(kind),[plan.HEALTH,plan.SEQUENCE,plan.STAT][category],param,targets.get(kind))
    version_walk('activity_segments',plan.SPORT,dict(dataType=2,deviceCode=0),targets.get(1))
    set_value('version_pass','done')
    from huawei_calendar import backfill_calendar
    backfill_calendar(db,request,record_day,end,health.ZONE)
    set_value('done',1)
    print('Huawei backfill finished.', flush=True)


if __name__ == '__main__':
    main()
