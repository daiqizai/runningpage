"""Read the athlete's inventory, then fetch changed activity resources only."""
import base64
import datetime as dt
import hashlib
import json
import sqlite3
import time
import urllib.error
import urllib.request
from pathlib import Path
from credential import read_key


SUFFIX={'detail':'?intervals=true','streams':'/streams.json','original':'/file'}
FILE_FIELDS=('analyzed','icu_sync_date','external_id','file_type','start_date','distance',
             'elapsed_time','moving_time','device_name','stream_types','icu_intervals_edited')


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args):return None


def resources(row,previous,known,recheck):
    if previous is None or any(row.get(k)!=previous.get(k) for k in FILE_FIELDS):
        return list(SUFFIX)
    due=set()
    if row!=previous or recheck:due.add('detail')
    if recheck and not any(row.get(k) for k in ('analyzed','icu_sync_date')):due.update(SUFFIX)
    for kind in SUFFIX:
        if kind not in known or (recheck and known[kind]!='ok'):due.add(kind)
    return [k for k in SUFFIX if k in due]


def collect(dbpath,stage,until,last_success,expected):
    from archive_db import ZONE
    stage=Path(stage)
    secret=read_key()
    auth='Basic '+base64.b64encode(('API_KEY:'+secret).encode('ascii')).decode('ascii')
    opener=urllib.request.build_opener(NoRedirect)
    calls=0
    def get(path,resource=False):
        nonlocal calls
        url='https://intervals.icu/api/v1/'+path
        for attempt in range(3):
            req=urllib.request.Request(url,headers={'Authorization':auth,'User-Agent':'PersonalTrainingData/1.0'})
            calls+=1
            try:
                with opener.open(req,timeout=45) as rsp:
                    data=rsp.read()
                    if rsp.status==204 or not data:
                        if resource:return '204',None
                        raise RuntimeError('Intervals returned an empty inventory response')
                    if 'text/html' in rsp.headers.get('Content-Type',''):raise RuntimeError('Unexpected Intervals response format')
                    return 'ok',data
            except urllib.error.HTTPError as e:
                if resource and e.code in (404,422):return str(e.code),None
                if e.code in (500,502,503,504) and attempt<2:
                    time.sleep(2**(attempt+1));continue
                raise RuntimeError(f'Intervals HTTP {e.code} on {path.split("?")[0]}') from None
            except (urllib.error.URLError,TimeoutError) as e:
                if attempt==2:raise RuntimeError('Intervals connection timed out or failed') from None
                time.sleep(2**(attempt+1))
    athlete=json.loads(get('athlete/0')[1])
    if not expected or athlete.get('id')!=expected:raise ValueError('Intervals athlete does not match the archive')
    today=until.astimezone(ZONE).date()
    query='?oldest=1970-01-01&newest='+today.isoformat()
    for name in ('activities','wellness'):
        _,raw=get('athlete/0/'+name+query)
        rows=json.loads(raw)
        if not isinstance(rows,list):raise ValueError('Invalid Intervals '+name+' inventory')
        if len(rows)!=len({r['id'] for r in rows}):raise ValueError('Duplicate ids in Intervals '+name+' inventory')
        (stage/(name+'.json')).write_bytes(raw)
    db=sqlite3.connect(dbpath.resolve().as_uri()+'?mode=ro',uri=True)
    try:
        previous={i:json.loads(r) for i,r in db.execute('SELECT id,activity_json FROM intervals_activities')}
        files={}
        for i,k,s in db.execute('SELECT activity,kind,status FROM intervals_files'):files.setdefault(i,{})[k]=s
        pending=set(db.execute('SELECT activity,kind FROM sync_resource_state WHERE retry=1'))
    finally:db.close()
    manifest=[]
    renewed=dt.datetime.fromisoformat(last_success).astimezone(ZONE).date()<today
    cutoff=(today-dt.timedelta(days=6)).isoformat()
    for row in json.loads((stage/'activities.json').read_bytes()):
        aid=row.get('id')
        if not isinstance(aid,str) or not aid.isascii() or not aid.replace('-','').replace('_','').isalnum():
            raise ValueError('Invalid activity identifier')
        if row.get('icu_athlete_id') not in (None,expected):raise ValueError('Unexpected athlete in inventory')
        if not row.get('start_date_local'):raise ValueError('Intervals returned a restricted activity stub without a date')
        recent=renewed and row['start_date_local'][:10]>=cutoff
        due=set(resources(row,previous.get(aid),files.get(aid,{}),recent))
        for kind in SUFFIX:
            if kind not in due and (aid,kind) not in pending:continue
            status,data=get('activity/'+aid+SUFFIX[kind],resource=True)
            item=dict(activity=aid,kind=kind,status=status)
            if data is not None:
                if kind=='detail' and json.loads(data).get('id')!=aid:raise ValueError('Wrong activity detail')
                if kind=='streams' and not isinstance(json.loads(data),list):raise ValueError('Invalid streams')
                name=aid+'-'+kind
                (stage/name).write_bytes(data)
                item.update(file=name,sha256=hashlib.sha256(data).hexdigest())
            manifest.append(item)
            time.sleep(.15)
    return dict(account=expected,calls=calls,files=manifest)
