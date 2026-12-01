import json
import zlib
from archive_db import date8,digest,dump,num


def enrich(db):
    db.executescript("""
      CREATE TABLE huawei_reports(id INTEGER PRIMARY KEY,kind TEXT,sha256 TEXT,reported_day TEXT,
          report_json TEXT,UNIQUE(kind,sha256));
      CREATE TABLE huawei_report_calls(source_call INTEGER REFERENCES huawei_calls,
          report INTEGER REFERENCES huawei_reports,PRIMARY KEY(source_call,report));
      CREATE TABLE huawei_track_points(workout TEXT REFERENCES workouts,line_number INTEGER,channel TEXT,
          native_index REAL,native_time REAL,latitude REAL,longitude REAL,altitude REAL,value REAL,extra_json TEXT);
    """)
    add_reports(db)
    add_tracks(db)
    db.execute('CREATE INDEX native_track_channel ON huawei_track_points(workout,channel,native_index)')
    db.commit()


def add_reports(db,after_call=0):
    for call,blob in db.execute("""SELECT id,response_zlib FROM huawei_calls WHERE id>? AND response_zlib IS NOT NULL
           AND (endpoint LIKE '%/getRunLevel' OR endpoint LIKE '%/getCycleReport' OR endpoint LIKE '%/getPersonalReport')""",(after_call,)):
        response=json.loads(zlib.decompress(blob))
        for key in ('userRunLevelData','userCycleReport','accumulatedReports'):
            val=response.get(key)
            if not val:continue
            enc=json.dumps(val,ensure_ascii=False,separators=(',',':'),sort_keys=True)
            sig=digest(enc.encode())
            day=date8(val.get('lastRecordDay')) if isinstance(val,dict) else None
            db.execute('INSERT OR IGNORE INTO huawei_reports(kind,sha256,reported_day,report_json) VALUES(?,?,?,?)',
                       (key,sig,day,enc))
            db.execute('INSERT INTO huawei_report_calls SELECT ?,id FROM huawei_reports WHERE kind=? AND sha256=?',(call,key,sig))


def add_tracks(db,*,changed_only=False):
    batch=[]
    condition=' WHERE w.id IN (SELECT id FROM sync_rebuild_tracks)' if changed_only else ''
    for wid,val in db.execute('''SELECT w.id,json_extract(r.record_json,'$.attribute')
                              FROM workouts w JOIN huawei_records r ON r.id=w.huawei_row'''+condition):
        if not isinstance(val,str):continue
        for segment in val.split('&&'):
            if not segment.startswith('HW_EXT_TRACK_DETAIL@is'):continue
            for i,line in enumerate(segment.split('@is',1)[1].splitlines()):
                if not line.startswith('tp='):continue
                row=dict(part.split('=',1) for part in line.split(';') if '=' in part)
                channel=row.pop('tp')
                def number(key):
                    val=num(row.get(key))
                    if val is not None:row.pop(key)
                    return val
                index=number('k'); t=number('t')
                if t is None:t=number('timeStamp')
                lat=number('lat'); lon=number('lon'); alt=number('alt'); v=number('v')
                batch.append((wid,i,channel,index,t,lat,lon,alt,v,dump(row) if row else None))
                if len(batch)>=5000:
                    db.executemany('INSERT INTO huawei_track_points VALUES(?,?,?,?,?,?,?,?,?,?)',batch)
                    batch.clear()
    if batch:db.executemany('INSERT INTO huawei_track_points VALUES(?,?,?,?,?,?,?,?,?,?)',batch)
