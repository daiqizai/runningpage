"""Run the two read-only collectors and commit verified updates to the local archive."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import contextlib
import datetime as dt
import hashlib
import json
import msvcrt
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent/'work/health-integration'))
from archive_db import ZONE,dump
from build import WORKOUT_COLUMNS,DAILY_NAMES,export_csv
import intervals_delta
import intervals_push
import live_store as store

DEFAULT_DB=HERE.parent/'outputs/health-data/health.sqlite'


@contextlib.contextmanager
def exclusive_run(path):
    local=Path(os.environ['LOCALAPPDATA'])/'PersonalTrainingData'
    local.mkdir(parents=True,exist_ok=True)
    ident=hashlib.sha256(str(path.resolve()).lower().encode()).hexdigest()[:16]
    with (local/(ident+'.lock')).open('a+b') as f:
        if f.tell()==0:f.write(b'0');f.flush()
        f.seek(0)
        try:msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
        except OSError:
            yield False
            return
        try:yield True
        finally:
            f.seek(0);msvcrt.locking(f.fileno(),msvcrt.LK_UNLCK,1)


def huawei_batch(config,spool):
    distro=os.environ.get('HEALTH_WSL_DISTRO','Ubuntu-24.04')
    wsl=['wsl.exe','-d',distro,'--exec']
    dest=subprocess.run(wsl+['wslpath','-u',str(HERE/'huawei_delta.py')],check=True,capture_output=True,timeout=45)
    script=dest.stdout.decode().strip()
    with spool.open('wb') as f:
        run=subprocess.run(wsl+['python3',script],input=dump(config).encode(),stdout=f,
                           stderr=subprocess.PIPE,creationflags=subprocess.CREATE_NO_WINDOW)
    if run.returncode:
        raise RuntimeError(run.stderr.decode(errors='replace').strip()[-350:] or 'Huawei collector exited early')
    return spool


def summaries(db,output):
    w_cols=[*WORKOUT_COLUMNS.values(),'课型分类','快跑与间歇结构','快跑里程（<=4:30/km）']
    w_sql='SELECT '+','.join('w.'+k for k in WORKOUT_COLUMNS)+',s.workout_type,s.structure_summary,s.fast_km FROM workouts w LEFT JOIN workout_structure s ON s.workout=w.id ORDER BY w.local_start'
    queries=[('workouts.csv',w_cols,w_sql),
             ('daily.csv',DAILY_NAMES,'SELECT * FROM daily ORDER BY day')]
    with tempfile.TemporaryDirectory(dir=output,prefix='.daily-') as temp:
        for name,columns,query in queries:export_csv(Path(temp)/name,columns,query,db)
        for name,_,_ in queries:os.replace(Path(temp)/name,output/name)


def status(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='sync_sources'").fetchone():
        return {'baseline':db.execute("SELECT value FROM info WHERE key='huawei_snapshot'").fetchone()[0]}
    sources={s:dict(through=t,**json.loads(j)) for s,t,j in db.execute('SELECT source,through,details FROM sync_sources')}
    last=db.execute('SELECT id,started,finished,status,details FROM sync_runs ORDER BY id DESC LIMIT 1').fetchone()
    return dict(sources=sources,last_run=None if not last else dict(id=last[0],started=last[1],finished=last[2],
                status=last[3],details=json.loads(last[4]) if last[4] else None))


def already_current(path,now):
    deadline=now.replace(hour=22,minute=30,second=0,microsecond=0)
    if now<deadline:deadline-=dt.timedelta(days=1)
    with contextlib.closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='sync_sources'").fetchone():return False
        sources=dict(db.execute('SELECT source,through FROM sync_sources'))
        last=db.execute('SELECT status FROM sync_runs ORDER BY id DESC LIMIT 1').fetchone()
        return bool(last and last[0]=='ok' and all(s in sources and dt.datetime.fromisoformat(sources[s])>=deadline
                                                   for s in ('huawei','intervals')))


def run(dbpath,source,push_wellness=False):
    if not dbpath.is_file():raise FileNotFoundError(dbpath)
    db=sqlite3.connect(dbpath,timeout=30)
    db.execute('PRAGMA foreign_keys=ON')
    db.execute('PRAGMA journal_mode=WAL')
    db.execute('PRAGMA synchronous=FULL')
    store.initialize(db)
    until=dt.datetime.now(ZONE)
    through=until.isoformat(timespec='seconds')
    db.execute("UPDATE sync_runs SET status='interrupted',finished=? WHERE finished IS NULL",(through,))
    run_id=db.execute("INSERT INTO sync_runs(started,status) VALUES(?,'running')",(through,)).lastrowid
    db.commit()
    details={};errors={}
    try:
        with tempfile.TemporaryDirectory(prefix='personal-training-sync-') as temp:
            stage=Path(temp)
            jobs={}
            with ThreadPoolExecutor(max_workers=2) as pool:
                if source in ('both','huawei'):
                    jobs['huawei']=pool.submit(huawei_batch,store.huawei_config(db,through),stage/'huawei.ndjson')
                if source in ('both','intervals'):
                    last,pinned=store.checkpoint(db,'intervals')
                    athletes=[a for (a,) in db.execute("""SELECT DISTINCT json_extract(activity_json,'$.icu_athlete_id')
                               FROM intervals_activities WHERE json_extract(activity_json,'$.icu_athlete_id') IS NOT NULL""")]
                    if not pinned and len(athletes)!=1:
                        errors['intervals']='Cannot determine the archive athlete'
                    else:
                        jobs['intervals']=pool.submit(intervals_delta.collect,dbpath,stage,until,last,pinned or athletes[0])
            old_call=db.execute('SELECT coalesce(max(id),0) FROM huawei_calls').fetchone()[0]
            db.execute('BEGIN IMMEDIATE')
            db.execute('PRAGMA defer_foreign_keys=ON')
            for name,task in jobs.items():
                db.execute('SAVEPOINT source_batch')
                try:
                    batch=task.result()
                    if name=='huawei':stats,account=store.apply_huawei(db,batch)
                    else:stats,account=store.apply_intervals(db,stage,batch,through)
                    db.execute('INSERT OR REPLACE INTO sync_sources VALUES(?,?,?,?)',(name,through,account,dump(stats)))
                    db.execute('RELEASE source_batch')
                    details[name]=stats
                    if stats.get('pending_rechecks'):
                        errors['intervals_resources']='Previously available resources need another read: '+str(stats['pending_rechecks'])
                except Exception as exc:
                    db.execute('ROLLBACK TO source_batch');db.execute('RELEASE source_batch')
                    errors[name]=str(exc)[:420]
            if details:store.refresh_views(db,old_call)
            db.commit()
            if push_wellness and 'huawei' in details and 'intervals' not in errors:
                try:
                    updates=intervals_push.build_updates(db)
                    if updates:
                        pushed=intervals_push.push_bulk(updates)
                        db.execute('BEGIN IMMEDIATE')
                        for patch in updates:
                            cur=db.execute('SELECT row_json FROM intervals_wellness WHERE day=?',(patch['id'],)).fetchone()
                            merged={**(json.loads(cur[0]) if cur else {'id':patch['id']}),**patch}
                            db.execute('INSERT OR REPLACE INTO intervals_wellness VALUES(?,?)',(patch['id'],dump(merged)))
                        db.execute('DELETE FROM daily')
                        store.derived_daily(db,live=True,commit=False)
                        db.commit()
                        details['intervals_push']=pushed
                except Exception as exc:
                    db.rollback()
                    errors['intervals_push']=str(exc)[:300]
            if details:
                try:summaries(db,dbpath.parent)
                except OSError as e:errors['csv']='CSV refresh pending: '+str(e)[:200]
    except Exception as exc:
        db.rollback()
        errors['sync']=str(exc)[:420]
        details={}
    state=('partial' if details else 'failed') if errors else 'ok'
    result=dict(status=state,through=through,sources=details,errors=errors)
    db.execute('UPDATE sync_runs SET finished=?,status=?,details=? WHERE id=?',
            (dt.datetime.now(ZONE).isoformat(timespec='seconds'),state,dump(result),run_id))
    db.commit()
    with contextlib.suppress(sqlite3.Error):db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
    db.close()
    return result


def main():
    arg=argparse.ArgumentParser(description=__doc__)
    arg.add_argument('--database',type=Path,default=Path(os.environ.get('HEALTH_DATABASE',DEFAULT_DB)))
    arg.add_argument('--source',choices=['both','huawei','intervals'],default='both')
    arg.add_argument('--no-push',action='store_true',help='Do not push missing Huawei wellness metrics back to Intervals.icu')
    arg.add_argument('--status',action='store_true')
    arg.add_argument('--if-due',action='store_true',help='Skip if both sources already passed the most recent 22:30 Shanghai deadline')
    args=arg.parse_args()
    path=args.database.resolve()
    if args.status:
        with sqlite3.connect(path.as_uri()+'?mode=ro',uri=True) as db:result=status(db)
    else:
        with exclusive_run(path) as acquired:
            if not acquired:result={'status':'already_running'}
            elif args.if_due and already_current(path,dt.datetime.now(ZONE)):result={'status':'already_current'}
            else:result=run(path,args.source,push_wellness=(args.source=='both' and not args.no_push))
    print(json.dumps(result,ensure_ascii=True))
    return 1 if result.get('status') in ('partial','failed') else 0


if __name__=='__main__':raise SystemExit(main())
