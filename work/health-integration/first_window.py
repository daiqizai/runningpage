"""Read the supported portion of the very first weekly interval if its initial timestamp was rejected."""
import argparse
import datetime as dt
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import time
import zlib


def main():
    parser=argparse.ArgumentParser()
    for name in ('repo','session','cache'):parser.add_argument('--'+name,type=Path,required=True)
    a=parser.parse_args()
    sys.path.insert(0,str(a.repo/'scripts'))
    import health
    db=sqlite3.connect(a.cache)
    cfg=dict(db.execute('SELECT * FROM config'))
    if cfg.get('halt'):raise SystemExit(cfg['halt'])
    if not cfg.get('early_calendar_done'):raise SystemExit('Earlier calendar scan is still running')
    start=dt.date.fromisoformat(cfg['early_calendar_start'])
    start_local=int(dt.datetime.combine(start,dt.time(),health.ZONE).timestamp()*1000)
    start_utc=int(dt.datetime.combine(start,dt.time(),dt.timezone.utc).timestamp()*1000)
    client=health.Client(a.session)
    client.ready()
    for job,path,params in list(db.execute("""SELECT job,endpoint,params FROM replies
           WHERE job IN ('time/7','time/500044','sport_time','cycle') AND error IS NOT NULL AND json_extract(params,'$.startTime')=?""",(start_local,))):
        param=json.loads(params)
        for clip in (start_utc,start_local+86400000):
            revised=dict(param,startTime=clip)
            p=json.dumps(revised,separators=(',',':'),sort_keys=True)
            saved=db.execute('SELECT error FROM replies WHERE endpoint=? AND params=?',(path,p)).fetchone()
            if saved and saved[0] is None:break
            if saved:continue
            try:
                rsp=client.query(path,revised)
                raw=json.dumps(rsp,ensure_ascii=False,separators=(',',':')).encode()
                reply=(hashlib.sha256(raw).hexdigest(),zlib.compress(raw,2),None)
            except health.HealthError as e:
                reply=(None,None,str(e))
            db.execute('INSERT INTO replies(job,endpoint,params,sha256,payload,error) VALUES(?,?,?,?,?,?)',
                       (job,path,p,*reply))
            db.commit()
            time.sleep(.25)
            if reply[2] is None:break
            if any(c in reply[2] for c in ('HTTP 401','HTTP 403','HTTP 429','/commonAbility/')):
                db.execute("INSERT OR REPLACE INTO config VALUES('halt',?)",(reply[2],));db.commit();raise SystemExit(reply[2])
    db.execute("INSERT OR REPLACE INTO config VALUES('boundary_checked','1')")
    db.commit()


if __name__=='__main__':main()
