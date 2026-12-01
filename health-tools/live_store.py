"""Apply complete source batches to the existing archive with atomic checkpoints."""
import json
import zlib
from pathlib import Path
from archive_db import DAILY_TABLE,date8,digest,dump,import_response,series_name,original_extension,expand_points
from summaries import sessions,derived_daily
from native_details import add_tracks,add_reports
from workout_structure import STRUCTURE_SCHEMA,update_workout_structures


def initialize(db):
    db.executescript("""
      CREATE TABLE IF NOT EXISTS sync_sources(source TEXT PRIMARY KEY,through TEXT NOT NULL,account TEXT,details TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS sync_runs(id INTEGER PRIMARY KEY,started TEXT NOT NULL,finished TEXT,status TEXT NOT NULL,details TEXT);
      CREATE TABLE IF NOT EXISTS sync_cursors(series TEXT PRIMARY KEY,cursor INTEGER NOT NULL,target INTEGER);
      CREATE TABLE IF NOT EXISTS sync_retired(section TEXT,key TEXT,since TEXT,PRIMARY KEY(section,key));
      CREATE TABLE IF NOT EXISTS sync_huawei_removed(record INTEGER PRIMARY KEY REFERENCES huawei_records,version INTEGER,source_call INTEGER);
      CREATE TABLE IF NOT EXISTS sync_unresolved_deletions(hash TEXT PRIMARY KEY,source_call INTEGER,series TEXT,entry TEXT);
      CREATE TABLE IF NOT EXISTS sync_file_versions(activity TEXT,kind TEXT,sha256 TEXT,filename TEXT,encoding TEXT,
          bytes INTEGER,content BLOB,PRIMARY KEY(activity,kind,sha256));
      CREATE TABLE IF NOT EXISTS sync_resource_state(activity TEXT,kind TEXT,remote_status TEXT,checked TEXT,retry INTEGER,
          PRIMARY KEY(activity,kind));
      CREATE INDEX IF NOT EXISTS sync_call_lookup ON huawei_calls(endpoint,params,id);
      CREATE VIEW IF NOT EXISTS live_huawei_records AS SELECT r.* FROM huawei_records r WHERE NOT EXISTS
          (SELECT 1 FROM sync_huawei_removed t WHERE t.record=r.id AND t.version>=r.version);
      CREATE VIEW IF NOT EXISTS live_intervals_activities AS SELECT a.* FROM intervals_activities a WHERE NOT EXISTS
          (SELECT 1 FROM sync_retired t WHERE t.section='activities' AND t.key=a.id);
      CREATE VIEW IF NOT EXISTS live_intervals_wellness AS SELECT w.* FROM intervals_wellness w WHERE NOT EXISTS
          (SELECT 1 FROM sync_retired t WHERE t.section='wellness' AND t.key=w.day);
      CREATE TEMP TABLE sync_changed_records(id INTEGER PRIMARY KEY);
      CREATE TEMP TRIGGER mark_new_record AFTER INSERT ON main.huawei_records BEGIN
          INSERT INTO sync_changed_records VALUES(new.id) ON CONFLICT DO NOTHING; END;
      CREATE TEMP TRIGGER mark_changed_record AFTER UPDATE OF record_json ON main.huawei_records BEGIN
          INSERT INTO sync_changed_records VALUES(new.id) ON CONFLICT DO NOTHING; END;
      CREATE TEMP TABLE sync_prior_tracks(row_id INTEGER PRIMARY KEY,workout TEXT);
      CREATE TEMP TABLE sync_rebuild_tracks(id TEXT PRIMARY KEY);
    """)
    cols={r[1] for r in db.execute('PRAGMA table_info(daily)')}
    if 'huawei_vo2max' not in cols:
        db.executescript('DROP TABLE IF EXISTS daily; '+DAILY_TABLE)
        derived_daily(db,live=True)
    db.executescript(STRUCTURE_SCHEMA)


def checkpoint(db,source):
    row=db.execute('SELECT through,account FROM sync_sources WHERE source=?',(source,)).fetchone()
    baseline=db.execute("SELECT value FROM info WHERE key='huawei_snapshot'").fetchone()[0]
    return row or (baseline,None)


def huawei_config(db,until):
    since,account=checkpoint(db,'huawei')
    cursors={s:[c,t] for s,c,t in db.execute("""SELECT series,last_cursor,target_version FROM huawei_coverage
         WHERE series LIKE 'type/%' OR series IN ('activity_segments','workouts')""")}
    cursors.update({s:[c,t] for s,c,t in db.execute('SELECT series,cursor,target FROM sync_cursors')})
    return dict(since=since,until=until,account=account,cursors=cursors)


def mark_tombstones(db,call,series,response):
    for item in response.get('deleteInfos') or []:
        candidates=[]
        if isinstance(item,dict):
            device=item.get('deviceCode')
            rid=item.get('recordId')
            if rid not in ('',None,0,'0'):
                candidates=db.execute("""SELECT id,version,device FROM huawei_records WHERE series=?
                    AND CASE WHEN json_valid(logical_key) THEN json_extract(logical_key,'$[1]') END=?""",(series,str(rid))).fetchall()
            elif item.get('startTime') and item.get('dataId') is not None:
                candidates=[(key,v,d) for key,v,d,j in db.execute(
                    'SELECT id,version,device,record_json FROM huawei_records WHERE series=? AND start_ms=?',(series,item['startTime']))
                    if str(json.loads(j).get('dataId'))==str(item['dataId'])]
            if device not in ('',None):candidates=[r for r in candidates if r[2]==str(device)]
        tag=digest(dump([series,item]).encode())
        if len(candidates)!=1:
            db.execute('INSERT OR IGNORE INTO sync_unresolved_deletions VALUES(?,?,?,?)',(tag,call,series,dump(item)))
            continue
        key,previous,_=candidates[0]
        version=int(item.get('version') or item.get('modifiedTime') or response.get('currentVersion') or previous)
        db.execute("""INSERT INTO sync_huawei_removed VALUES(?,?,?) ON CONFLICT(record) DO UPDATE
                    SET version=excluded.version,source_call=excluded.source_call WHERE excluded.version>sync_huawei_removed.version""",(key,version,call))
        db.execute('INSERT OR IGNORE INTO sync_changed_records VALUES(?)',(key,))
        db.execute('DELETE FROM sync_unresolved_deletions WHERE hash=?',(tag,))


DATE_JOBS={'activity_days','sport_days','health_days','sleep_days','running_index','training_load','threshold_days'}


def apply_huawei(db,spool):
    done=None
    appended=0
    with Path(spool).open('rb') as f:
        for line in f:
            item=json.loads(line)
            if item.get('done'):
                done=item
                continue
            if done:raise ValueError('Unexpected response after Huawei checkpoint')
            job,path,params,rsp=(item[k] for k in ('job','path','params','response'))
            encoded=dump(rsp).encode()
            fingerprint=digest(encoded)
            p=json.dumps(params,sort_keys=True,separators=(',',':'))
            prev=db.execute('SELECT id,raw_sha256 FROM huawei_calls WHERE endpoint=? AND params=? ORDER BY id DESC LIMIT 1',(path,p)).fetchone()
            repeated=prev is not None and prev[1]==fingerprint
            if repeated:call=prev[0]
            else:
                call=db.execute("""INSERT INTO huawei_calls(source,job,endpoint,params,raw_sha256,response_zlib)
                                 VALUES('daily',?,?,?,?,?)""",(job,path,p,fingerprint,zlib.compress(encoded,2))).lastrowid
                appended+=1
            if job in DATE_JOBS:
                left=date8(params.get('startDay',params.get('startTime')))
                right=date8(params.get('endDay',params.get('endTime')))
                db.execute('DELETE FROM huawei_day_rows WHERE series LIKE ? AND day BETWEEN ? AND ?',
                           (path.rsplit('/',1)[-1]+'/%',left,right))
            if not repeated or job in DATE_JOBS:
                import_response(db,call,path,params,rsp,job)
                mark_tombstones(db,call,series_name(path,params,job),rsp)
    if done is None:raise ValueError('Huawei batch has no completion checkpoint')
    for call,series,item,blob in list(db.execute("""SELECT u.source_call,u.series,u.entry,c.response_zlib
            FROM sync_unresolved_deletions u JOIN huawei_calls c ON c.id=u.source_call""")):
        current=json.loads(zlib.decompress(blob)).get('currentVersion')
        mark_tombstones(db,call,series,dict(currentVersion=current,deleteInfos=[json.loads(item)]))
    db.executemany('INSERT OR REPLACE INTO sync_cursors VALUES(?,?,?)',[(s,*v) for s,v in done['cursors'].items()])
    return dict(calls=done['calls'],new_responses=appended,changed_records=db.execute('SELECT count(*) FROM sync_changed_records').fetchone()[0],
                from_day=done['window_start']),done['account']


def apply_intervals(db,stage,batch,now):
    stats=dict(calls=batch['calls'],added_workouts=0,changed_workouts=0,changed_wellness=0,resources_checked=len(batch['files']),resources_changed=0)
    for section,table,key,value in [('activities','intervals_activities','id','activity_json'),('wellness','intervals_wellness','day','row_json')]:
        raw=(stage/(section+'.json')).read_bytes()
        rows=json.loads(raw)
        old={i:json.loads(j) for i,j in db.execute(f'SELECT {key},{value} FROM {table}')}
        ids=set()
        for r in rows:
            ident=r['id']
            ids.add(ident)
            if r!=old.get(ident):
                db.execute(f'INSERT INTO {table} VALUES(?,?) ON CONFLICT({key}) DO UPDATE SET {value}=excluded.{value}',(ident,dump(r)))
                field='changed_wellness' if section=='wellness' else 'changed_workouts' if ident in old else 'added_workouts'
                stats[field]+=1
        absent=[i for i in old.keys()-ids if (i if section=='wellness' else old[i].get('start_date_local','')[:10])<=now[:10]]
        db.executemany('INSERT OR IGNORE INTO sync_retired VALUES(?,?,?)',[(section,i,now) for i in absent])
        previously={i for i, in db.execute('SELECT key FROM sync_retired WHERE section=?',(section,))}
        db.executemany('DELETE FROM sync_retired WHERE section=? AND key=?',[(section,i) for i in previously&ids])
        name='intervals-'+section+'.json'
        sha=digest(raw)
        if db.execute('SELECT sha256 FROM source_files WHERE name=?',(name,)).fetchone()!=(sha,):
            db.execute("""INSERT OR IGNORE INTO source_files SELECT ?,encoding,sha256,byte_count,content FROM source_files
                          WHERE name=?""",('baseline-'+name,name))
            db.execute('INSERT OR REPLACE INTO source_files VALUES(?,?,?,?,?)',(name,'zlib',sha,len(raw),zlib.compress(raw,2)))
    for item in batch['files']:
        aid,k,s=(item[a] for a in ('activity','kind','status'))
        old=db.execute('SELECT sha256,status FROM intervals_files WHERE activity=? AND kind=?',(aid,k)).fetchone()
        retry=bool(s!='ok' and old and old[1]=='ok')
        db.execute('INSERT OR REPLACE INTO sync_resource_state VALUES(?,?,?,?,?)',(aid,k,s,now,int(retry)))
        if s!='ok':
            if not old:db.execute('INSERT INTO intervals_files(activity,kind,status) VALUES(?,?,?)',(aid,k,s))
            elif old[1]!='ok':db.execute('UPDATE intervals_files SET status=? WHERE activity=? AND kind=?',(s,aid,k))
            stats['unavailable_resources']=stats.get('unavailable_resources',0)+1
            if retry:stats['pending_rechecks']=stats.get('pending_rechecks',0)+1
            continue
        raw=(stage/item['file']).read_bytes()
        sha=digest(raw)
        if sha!=item['sha256']:raise ValueError('Intervals staging checksum mismatch')
        if old and old[0]==sha:continue
        if old and old[1]=='ok':
            db.execute("""INSERT OR IGNORE INTO sync_file_versions SELECT activity,kind,sha256,filename,encoding,bytes,content
                         FROM intervals_files WHERE activity=? AND kind=?""",(aid,k))
        name=aid+original_extension(raw) if k=='original' else aid+'-'+k+'.json'
        db.execute('INSERT OR REPLACE INTO intervals_files VALUES(?,?,?,?,?,?,?,?)',
                   (aid,k,'ok',name,'zlib',len(raw),sha,zlib.compress(raw,2)))
        if k=='detail':
            db.execute('DELETE FROM intervals_laps WHERE activity=?',(aid,))
            db.executemany('INSERT INTO intervals_laps VALUES(?,?,?)',
               [(aid,i,dump(v)) for i,v in enumerate(json.loads(raw).get('icu_intervals') or [])])
        elif k=='streams':
            db.execute('DELETE FROM intervals_streams WHERE activity=?',(aid,))
            db.executemany('INSERT INTO intervals_streams VALUES(?,?,?,?,?)',
               [(aid,i,v.get('type'),len(v.get('data') or []),dump(v)) for i,v in enumerate(json.loads(raw))])
        stats['resources_changed']+=1
    return stats,batch['account']


def refresh_views(db,old_call):
    db.execute('PRAGMA defer_foreign_keys=ON')
    db.execute('DELETE FROM sync_prior_tracks')
    db.execute('DELETE FROM sync_rebuild_tracks')
    db.execute('INSERT INTO sync_prior_tracks SELECT huawei_row,id FROM workouts WHERE huawei_row IS NOT NULL')
    official=list(db.execute('SELECT reported_race_net_s,id FROM workouts WHERE reported_race_net_s IS NOT NULL'))
    expand_points(db,changed_only=True,commit=False)
    db.execute('DELETE FROM huawei_splits')
    db.execute('DELETE FROM workouts')
    sessions(db,live=True,commit=False)
    db.executemany('UPDATE workouts SET reported_race_net_s=? WHERE id=?',official)
    update_workout_structures(db,commit=False)
    db.execute("""INSERT INTO sync_rebuild_tracks SELECT w.id FROM workouts w LEFT JOIN sync_prior_tracks p ON p.row_id=w.huawei_row
       WHERE w.huawei_row IS NOT NULL AND (p.workout IS NULL OR p.workout!=w.id OR w.huawei_row IN (SELECT id FROM sync_changed_records))""")
    db.execute("""DELETE FROM huawei_track_points WHERE workout IN(SELECT id FROM sync_rebuild_tracks)
       OR workout IN(SELECT p.workout FROM sync_prior_tracks p WHERE NOT EXISTS
                    (SELECT 1 FROM workouts w WHERE w.id=p.workout AND w.huawei_row=p.row_id))""")
    add_tracks(db,changed_only=True)
    add_reports(db,old_call)
    db.execute('DELETE FROM daily')
    derived_daily(db,live=True,commit=False)
    # Replacing the small workout index can defer FK accounting. Verify all surviving child keys.
    if db.execute('PRAGMA foreign_key_check').fetchone():raise ValueError('Foreign key check failed')
