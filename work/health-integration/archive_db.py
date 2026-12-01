"""Build a local, self-contained SQLite archive. Raw rows and source responses remain recoverable."""
import collections
import datetime as dt
import gzip
import hashlib
import json
import math
from pathlib import Path
import sqlite3
import zlib
from zoneinfo import ZoneInfo

ZONE=ZoneInfo('Asia/Shanghai')
DAILY_TABLE="""CREATE TABLE daily(day TEXT PRIMARY KEY,workout_count INTEGER,workout_km REAL,run_km REAL,
    workout_moving_min REAL,huawei_steps REAL,huawei_activity_distance_m REAL,huawei_active_kcal REAL,huawei_floors REAL,
    huawei_sleep_min REAL,huawei_sleep_score REAL,huawei_deep_sleep_min REAL,huawei_light_sleep_min REAL,
    huawei_rem_sleep_min REAL,huawei_sleep_hr REAL,huawei_sleep_resp_rate REAL,huawei_rest_hr REAL,
    huawei_sleep_hrv_ms REAL,huawei_rmssd_median_ms REAL,huawei_spo2_pct REAL,huawei_stress REAL,
    huawei_run_level REAL,huawei_vo2max REAL,huawei_training_load REAL,huawei_fitness REAL,huawei_fatigue REAL,
    huawei_condition REAL,huawei_lthr_bpm REAL,huawei_lthr_pace_s_km REAL,
    icu_rest_hr REAL,icu_hrv_ms REAL,icu_sleep_min REAL,icu_ctl REAL,icu_atl REAL);"""
SCHEMA="""
PRAGMA foreign_keys=ON;
CREATE TABLE info(key TEXT PRIMARY KEY,value TEXT);
CREATE TABLE source_files(name TEXT PRIMARY KEY,encoding TEXT,sha256 TEXT,byte_count INTEGER,content BLOB);
CREATE TABLE huawei_calls(id INTEGER PRIMARY KEY,source TEXT NOT NULL,job TEXT,endpoint TEXT,params TEXT,
    raw_sha256 TEXT,response_zlib BLOB,error TEXT);
CREATE TABLE huawei_coverage(series TEXT PRIMARY KEY,status TEXT,pages INTEGER,source_row_count INTEGER,
    first_date TEXT,last_date TEXT,target_version INTEGER,last_cursor INTEGER,note TEXT);
CREATE TABLE huawei_types(type_id INTEGER PRIMARY KEY,name TEXT,cloud_type INTEGER,category INTEGER,subtypes_json TEXT,
    access_status TEXT,reason TEXT);
CREATE TABLE huawei_records(id INTEGER PRIMARY KEY, series TEXT NOT NULL,logical_key TEXT NOT NULL,day TEXT,
    start_ms INTEGER,end_ms INTEGER,version INTEGER,device TEXT,subtype TEXT,source_call INTEGER REFERENCES huawei_calls,
    record_json TEXT NOT NULL, UNIQUE(series,logical_key));
CREATE TABLE huawei_deleted(source_call INTEGER REFERENCES huawei_calls,series TEXT,entry_json TEXT);
CREATE TABLE huawei_sample_points(record INTEGER REFERENCES huawei_records,key TEXT,start_ms INTEGER,end_ms INTEGER,
    value_number REAL,unit TEXT,value_json TEXT);
CREATE TABLE huawei_day_rows(series TEXT,day TEXT,source TEXT,device TEXT,identity TEXT,version INTEGER,
    source_call INTEGER REFERENCES huawei_calls,row_json TEXT,PRIMARY KEY(series,day,source,device,identity));
CREATE TABLE intervals_activities(id TEXT PRIMARY KEY,activity_json TEXT);
CREATE TABLE intervals_wellness(day TEXT PRIMARY KEY,row_json TEXT);
CREATE TABLE intervals_files(activity TEXT REFERENCES intervals_activities,kind TEXT,status TEXT,filename TEXT,
    encoding TEXT,bytes INTEGER,sha256 TEXT,content BLOB,PRIMARY KEY(activity,kind));
CREATE TABLE intervals_laps(activity TEXT REFERENCES intervals_activities,position INTEGER,lap_json TEXT,
    PRIMARY KEY(activity,position));
CREATE TABLE intervals_streams(activity TEXT REFERENCES intervals_activities,position INTEGER,name TEXT,
    sample_count INTEGER,stream_json TEXT,PRIMARY KEY(activity,position));
CREATE TABLE workouts(id TEXT PRIMARY KEY,day TEXT,local_start TEXT,sport TEXT,name TEXT,distance_m REAL,
    elapsed_s REAL,moving_s REAL,avg_hr REAL,max_hr REAL,climb_m REAL,training_load REAL,
    intervals_id TEXT UNIQUE REFERENCES intervals_activities,huawei_row INTEGER UNIQUE REFERENCES huawei_records,
    device_source TEXT,match_method TEXT,start_delta_s REAL,distance_delta_m REAL,
    huawei_distance_m REAL,huawei_duration_s REAL,reported_race_net_s INTEGER);
CREATE TABLE huawei_splits(workout TEXT REFERENCES workouts,km REAL,elapsed_s REAL,PRIMARY KEY(workout,km));
"""+DAILY_TABLE+"""
CREATE INDEX hw_day ON huawei_records(series,day);
CREATE INDEX hw_start ON huawei_records(series,start_ms);
CREATE INDEX daily_source ON huawei_day_rows(day,series);
CREATE INDEX workout_day ON workouts(day);
"""


def dump(x):
    return json.dumps(x,ensure_ascii=False,separators=(',',':'),allow_nan=False)


def digest(b):
    return hashlib.sha256(b).hexdigest()


def parsed(x):
    if isinstance(x,str) and x.lstrip().startswith(('{','[')):
        try: return json.loads(x)
        except ValueError: pass
    return x


def num(v):
    try:
        n=float(v)
        return n if math.isfinite(n) else None
    except (TypeError,ValueError,OverflowError): return None


def date8(value):
    v=str(value or '')
    if len(v)==8 and v.isdigit():
        return v[:4]+'-'+v[4:6]+'-'+v[6:]
    return None


def local_day(ms):
    if isinstance(ms,(float,int)) and 0<ms<4102444800000:
        return dt.datetime.fromtimestamp(ms/1000,ZONE).date().isoformat()


def rows_in(group):
    if isinstance(group,dict):
        for key, values in group.items():
            if isinstance(values,list):
                for v in values:
                    if isinstance(v,dict): yield key,v
            elif isinstance(values,dict):yield key,values
    elif isinstance(group,list):
        for v in group:
            if isinstance(v,dict): yield None,v


def series_name(endpoint,params, fallback):
    op=endpoint.rsplit('/',1)[-1]
    if op=='getMotionPathByVersion':return 'workouts'
    if op in ('getSportsDataByVersion','getSportsDataByTime'):return 'activity_segments'
    if op in ('getHealthData','getHealthDataByVersion','getSampleSequenceByVersion','getHealthStatisticsByVersion',
              'getHealthDataLatest','getHealthDataByRecordDay'):return 'type/'+str(params.get('type'))
    return fallback


def record_identity(series,row):
    device=str(row.get('deviceCode') or 0)
    rid=row.get('recordId')
    if rid not in (None,0,'0',''): return dump([device,str(rid),str(row.get('subType',''))])
    if row.get('recordDay'):
        return dump([str(row['recordDay']),device,row.get('dataSource'),str(row.get('type','')),str(row.get('subType','')),str(row.get('sportType',''))])
    if row.get('startTime') is not None:
        return dump([device,row.get('startTime'),row.get('endTime'),row.get('sportType'),str(row.get('dataId',''))])
    return digest(dump(row).encode())


def daily_row(db,call,series,day,r):
    if not day:return
    db.execute("""INSERT INTO huawei_day_rows VALUES(?,?,?,?,?,?,?,?)
      ON CONFLICT(series,day,source,device,identity) DO UPDATE SET version=excluded.version,
        source_call=excluded.source_call,row_json=excluded.row_json WHERE excluded.version>huawei_day_rows.version
          OR (excluded.version=huawei_day_rows.version AND excluded.row_json!=huawei_day_rows.row_json)""",
      (series,day,str(r.get('dataSource','')),str(r.get('deviceCode','')),
       dump([str(r.get('dataId','')),str(r.get('sportType','')),str(r.get('type','')),str(r.get('subType',''))]),
       int(r.get('version') or r.get('generateTime') or 0),call,dump(r)))


def import_response(db,call,endpoint,params,rsp,job):
    series=series_name(endpoint,params,job)
    op=endpoint.rsplit('/',1)[-1]
    if op in ('getSportsStat','getSportsDimenStat','getHealthStat','getSleepStat','getHealthStatistics',
              'getRunLevel','getSampleReportByDay'):
        for group,values in rsp.items():
            if group not in ('data','sportStat','professionalSleepTotal','heartRateTotal','stressTotal','statisticTotal','sleepTotal',
                             'sleepTotals','bloodOxygenSaturationTotal','bradycardiaAlarmTotal','exerciseIntensityTotal',
                             'heartRateRiseAlarmTotal','menstrualTotal'):continue
            for key,row in rows_in(values):
                d=date8(row.get('recordDay')) or date8(key)
                daily_row(db,call,op+'/'+group,d,row)
        return
    if not(series.startswith('type/') or series in ('workouts','activity_segments','recent_sleep')):return
    ins=[]
    for group in ('detailInfos','data','statisticTotal','sportStat','sleepTotals','sleepTotal'):
        for key,r in rows_in(rsp.get(group)):
            s=series
            begin=r.get('startTime')
            day=date8(r.get('recordDay')) or local_day(begin) or date8(key)
            ins.append((s,record_identity(s,r),day,begin,r.get('endTime'),int(r.get('version') or r.get('modifiedTime') or 0),
                        str(r.get('deviceCode','')),str(r.get('subType','')),call,dump(r)))
    if ins:
        db.executemany("""INSERT INTO huawei_records(series,logical_key,day,start_ms,end_ms,version,device,
            subtype,source_call,record_json) VALUES(?,?,?,?,?,?,?,?,?,?)
          ON CONFLICT(series,logical_key) DO UPDATE SET day=excluded.day,start_ms=excluded.start_ms,end_ms=excluded.end_ms,
          version=excluded.version,source_call=excluded.source_call,record_json=excluded.record_json
          WHERE excluded.version>huawei_records.version OR
          (excluded.version=huawei_records.version AND excluded.record_json!=huawei_records.record_json)""",ins)
    for entry in rsp.get('deleteInfos') or []:
        db.execute('INSERT INTO huawei_deleted VALUES(?,?,?)',(call,series,dump(entry)))


def import_snapshot(db,base):
    zipped=(base/'huawei-health-data.zip').read_bytes()
    db.execute('INSERT INTO source_files VALUES(?,?,?,?,?)',('huawei-previous-export.zip','raw',digest(zipped),len(zipped),zipped))
    manifest=json.loads((base/'manifest.json').read_text())
    mapping=json.loads((base/'type-mapping.json').read_text())['types']
    status={str(x.get('type')):x for x in manifest['datasets']}
    for t in mapping:
        state=status.get(str(t['typeId']),{})
        db.execute('INSERT OR REPLACE INTO huawei_types VALUES(?,?,?,?,?,?,?)',
          (t['typeId'],t['name'],t['cloudType'],t['category'],dump(t.get('subTypes',[])),
           'not_called' if state.get('status')=='not_called' else 'readable',state.get('reason') if state.get('status')=='not_called' else None))
    for s in manifest['interfaces']:
        doc=json.loads((base/s['file']).read_bytes())
        for ci,c in enumerate(doc['calls']):
            resp=c.get('response')
            data=dump(resp).encode() if resp is not None else None
            call=db.execute('INSERT INTO huawei_calls(source,job,endpoint,params,raw_sha256,response_zlib,error) VALUES(?,?,?,?,?,?,?)',
              ('previous',s['file']+'#'+str(ci),s['endpoint'],dump(c['parameters']),digest(data) if data else None,
               zlib.compress(data,2) if data else None,c.get('error'))).lastrowid
            if resp is not None:import_response(db,call,s['endpoint'],c['parameters'],resp,'snapshot')
        db.commit()


def import_backfill(db,cache):
    src=sqlite3.connect(f'file:{cache}?mode=ro',uri=True)
    src.execute('BEGIN')  # Hold one consistent read view if an extended calendar scan is running.
    for key,val in src.execute('SELECT key,value FROM config'):
        db.execute('INSERT OR REPLACE INTO info VALUES(?,?)',('huawei_'+key,val))
    db.executemany('INSERT INTO huawei_coverage VALUES(?,?,?,?,?,?,?,?,?)',src.execute('SELECT * FROM coverage'))
    for n,(job,endpoint,p,h,blob,e) in enumerate(src.execute('SELECT job,endpoint,params,sha256,payload,error FROM replies ORDER BY id')):
        pk=db.execute('INSERT INTO huawei_calls(source,job,endpoint,params,raw_sha256,response_zlib,error) VALUES(?,?,?,?,?,?,?)',
           ('history',job,endpoint,p,h,blob,e)).lastrowid
        if blob:
            b=zlib.decompress(blob)
            if digest(b)!=h:raise ValueError('Huawei response checksum mismatch')
            import_response(db,pk,endpoint,json.loads(p),json.loads(b),job)
        if n%100==0:db.commit()
    db.commit()
    src.close()


def expand_points(db, *, changed_only=False,live=False,commit=True):
    batch=[]
    source='live_huawei_records' if live else 'huawei_records'
    if changed_only:
        db.execute('DELETE FROM huawei_sample_points WHERE record IN (SELECT id FROM sync_changed_records)')
        source='live_huawei_records JOIN sync_changed_records USING(id)'
    for pk,text in db.execute(f"SELECT id,record_json FROM {source} WHERE series LIKE 'type/%'"):
        r=json.loads(text)
        for point in r.get('samplePoints') or ():
            val=parsed(point.get('value'))
            number=num(val)
            if isinstance(val,dict):
                for key in ('heartRateVariabilityRMSSD','vo2Max','vo2max','altitude','spo2','avgSaturation',
                            'stress','score','bodyWeight','bodyTemperature','skinTemperature','lthrHr'):
                    if key in val:
                        number=num(val[key]);break
            batch.append((pk,str(point.get('key','')),point.get('startTime',r.get('startTime')),
                          point.get('endTime',r.get('endTime')),number,point.get('unit'),dump(val)))
        if len(batch)>=4000:
            db.executemany('INSERT INTO huawei_sample_points VALUES(?,?,?,?,?,?,?)',batch);batch=[]
    if batch:db.executemany('INSERT INTO huawei_sample_points VALUES(?,?,?,?,?,?,?)',batch)
    db.execute('CREATE INDEX IF NOT EXISTS points_key_time ON huawei_sample_points(key,start_ms)')
    db.execute('CREATE INDEX IF NOT EXISTS points_record ON huawei_sample_points(record)')
    if commit:db.commit()


def original_extension(b):
    if b[:2]==b'\x1f\x8b':
        try: return original_extension(gzip.decompress(b))+'.gz'
        except (OSError,ValueError):return '.gz'
    if b[8:12]==b'.FIT':return '.fit'
    if b[:2]==b'PK':return '.zip'
    low=b[:450].lower()
    if b'<gpx' in low:return '.gpx'
    if b'<trainingcenterdatabase' in low:return '.tcx'
    return '.bin'


def import_intervals(db,cache):
    for name in ('activities','wellness'):
        raw=(cache/(name+'.json')).read_bytes()
        db.execute('INSERT INTO source_files VALUES(?,?,?,?,?)',('intervals-'+name+'.json','zlib',digest(raw),len(raw),zlib.compress(raw,2)))
        rows=json.loads(raw)
        table='intervals_activities' if name=='activities' else 'intervals_wellness'
        db.executemany(f'INSERT INTO {table} VALUES(?,?)',((r['id'],dump(r)) for r in rows))
    for i,(aid,) in enumerate(db.execute('SELECT id FROM intervals_activities')):
        for kind,ext in [('detail','.json.gz'),('streams','.json.gz'),('original','.bin')]:
            f=cache/kind/(aid+ext)
            if not f.is_file():
                es=f.with_name(f.name+'.status.json')
                status=str(json.loads(es.read_bytes())['status']) if es.is_file() else 'not_downloaded'
                db.execute('INSERT INTO intervals_files(activity,kind,status) VALUES(?,?,?)',(aid,kind,status))
                continue
            disk=f.read_bytes()
            raw=disk if kind=='original' else gzip.decompress(disk)
            if kind=='original':
                filename=aid+original_extension(raw)
                content=zlib.compress(raw,2) if not filename.endswith(('.zip','.gz')) else raw
                codec='raw' if content is raw else 'zlib'
            else:
                filename=aid+'-'+kind+'.json'
                codec='gzip'
                content=disk
            db.execute('INSERT INTO intervals_files VALUES(?,?,?,?,?,?,?,?)',
                       (aid,kind,'ok',filename,codec,len(raw),digest(raw),content))
            if kind=='detail':
                detail=json.loads(raw)
                if str(detail.get('id'))!=aid:raise ValueError('Activity identifier mismatch')
                for n,lap in enumerate(detail.get('icu_intervals') or []):
                    db.execute('INSERT INTO intervals_laps VALUES(?,?,?)',(aid,n,dump(lap)))
            if kind=='streams':
                for n,stream in enumerate(json.loads(raw)):
                    db.execute('INSERT INTO intervals_streams VALUES(?,?,?,?,?)',
                       (aid,n,stream.get('type'),len(stream.get('data') or []),dump(stream)))
        if i%60==0:db.commit()
    db.commit()
