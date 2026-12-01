"""Check read endpoints that accept only days or short time windows before the first account row."""
import argparse
import calendar
from concurrent.futures import ThreadPoolExecutor
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import threading
import time
import zlib


def main():
    ap=argparse.ArgumentParser()
    for opt in ('repo','session','cache'):ap.add_argument('--'+opt,type=Path,required=True)
    args=ap.parse_args()
    sys.path.insert(0,str(args.repo/'scripts'))
    import health
    import export as plan
    os.umask(0o077)
    db=sqlite3.connect(args.cache)
    config=dict(db.execute('SELECT * FROM config'))
    if config.get('early_calendar_done'):return
    if 'halt' in config or 'done' not in config:raise SystemExit('Primary read must finish successfully before historical checks')
    first=dt.date.fromisoformat(config['time_window_start'])
    # The native daily-stat endpoint explicitly rejected earlier calendar years.
    ok=[json.loads(p)['startTime'] for p, in db.execute("SELECT params FROM replies WHERE job='activity_days' AND error IS NULL")]
    start=dt.datetime.strptime(str(min(ok)),'%Y%m%d').date()
    if start>=first:return
    client=health.Client(args.session)
    client.ready()
    day=dt.timedelta(days=1)
    def ms(d):return int(dt.datetime.combine(d,dt.time(),health.ZONE).timestamp()*1000)
    def tasks():
        h='/dataQuery/health/'
        s='/dataQuery/sport/'
        for left,right in plan.chunks(ms(start),ms(first)-1):
            for kind in (7,500044):
                yield 'time/'+str(kind),h+'getHealthData',dict(type=kind,queryType=2,dataType=2,deviceCode=0,startTime=left,endTime=right)
            yield 'sport_time',s+'getSportsDataByTime',dict(queryType=2,dataType=2,deviceCode=0,startTime=left,endTime=right,sportTypes=[6,7,8])
            yield 'recent_sleep',s+'getSleepSportsDataLatest',dict(timestamp=right+1,days=min(7,(right-left)//86400000+1),dataType=2)
        cur=start
        while cur<first:
            yield 'day/800001',h+'getHealthDataByRecordDay',dict(recordDay=int(cur.strftime('%Y%m%d')),type=800001,dataType=2,deviceCode=0)
            cur+=day
        cur=start.replace(day=1)
        while cur<first.replace(day=1):
            e=cur.replace(day=calendar.monthrange(cur.year,cur.month)[1])+day
            yield 'cycle','/dataQuery/report/getCycleReport',dict(bestItems=['bestRopeSkippingSingleCount','bestRopeSkippingContinuousCount',
               'bestRopeSkippingMaxSpeed1MIN','bestRopeSkippingEnduranceAbility','bestRopeSkippingEnduranceTimeAbility'],
               queryType=1,startTime=ms(cur),endTime=ms(e)-1,timeZone='+0800')
            cur=e
    have=set(db.execute('SELECT endpoint,params FROM replies'))
    todo=[]
    for job,path,params in tasks():
        p=json.dumps(params,separators=(',',':'),sort_keys=True)
        if (path,p) not in have:todo.append((job,path,p,params))
    print('Early calendar',start,first-day,'remaining',len(todo),flush=True)
    guard=threading.Lock()
    fatal=threading.Event()
    schedule=[time.monotonic()]
    def one(task):
        job,path,p,params=task
        if fatal.is_set():return None
        with guard:
            due=max(time.monotonic(),schedule[0])
            schedule[0]=due+.22
        time.sleep(max(0,due-time.monotonic()))
        if fatal.is_set():return None
        # Only one thread should ever refresh the session. Normal reads continue independently.
        try:
            with guard:
                if int(client.session['accessTokenExpireTime']) <= int(time.time()*1000)+150000:
                    client.ready()
            for i in range(3):
                try:
                    response=client.query(path,params)
                    data=json.dumps(response,ensure_ascii=False,separators=(',',':')).encode()
                    return job,path,p,hashlib.sha256(data).hexdigest(),zlib.compress(data,2),None
                except health.HealthError as e:
                    if 'Network or JSON failure' in str(e) and i<2:
                        time.sleep(2**(i+1))
                        if fatal.is_set():return None
                        continue
                    raise
        except health.HealthError as e:
            err=str(e)
            if any(v in err for v in ('HTTP 401','HTTP 403','HTTP 429','/commonAbility/')):fatal.set()
            return job,path,p,None,None,err
    from concurrent.futures import wait,FIRST_COMPLETED
    it=iter(todo)
    num=0
    with ThreadPoolExecutor(max_workers=3) as pool:
        in_flight={pool.submit(one,t) for t in [next(it,None) for _ in range(3)] if t}
        while in_flight:
            resolved,in_flight=wait(in_flight,return_when=FIRST_COMPLETED)
            for task in resolved:
                res=task.result()
                if res:
                    db.execute('INSERT INTO replies(job,endpoint,params,sha256,payload,error) VALUES(?,?,?,?,?,?)',res)
                    if res[-1] and any(v in res[-1] for v in ('HTTP 401','HTTP 403','HTTP 429','/commonAbility/')):
                        db.execute("INSERT OR REPLACE INTO config VALUES('halt',?)",(res[-1],))
                    db.commit()
                    num+=1
                    if num%500==0:print('Early calendar reads saved',num,'of',len(todo),flush=True)
                if not fatal.is_set():
                    nxt=next(it,None)
                    if nxt:in_flight.add(pool.submit(one,nxt))
    if fatal.is_set():raise SystemExit('Huawei stopped due to authentication or rate limit. Completed reads are saved.')
    db.executemany('INSERT OR REPLACE INTO config VALUES(?,?)',
                   [('early_calendar_start',str(start)),('early_calendar_done','1')])
    db.commit()
    print('Earlier calendar checks finished.',flush=True)


if __name__=='__main__':main()
