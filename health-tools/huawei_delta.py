"""WSL collector. Emit native read responses to the private spool opened by sync.py."""
import calendar
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import sys
import time

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent/'work/health-integration'))
from huawei_calendar import range_queries,CYCLE_ITEMS


def groups(days,limit):
    ordered=sorted(days)
    if not ordered:return
    start=last=ordered[0]
    for d in ordered[1:]:
        if d-last!=dt.timedelta(days=1) or (d-start).days>=limit:
            yield start,last
            start=d
        last=d
    yield start,last


def event_days(row,zone):
    result=set()
    if row.get('recordDay'):
        try:result.add(dt.datetime.strptime(str(row['recordDay']),'%Y%m%d').date())
        except ValueError:pass
    for key in ('startTime','endTime'):
        ms=row.get(key)
        if isinstance(ms,(int,float)) and 1388534400000<=ms<4102444800000:
            result.add(dt.datetime.fromtimestamp(ms/1000,zone).date())
    return result


def default_session(base):
    folder=base/'.secrets/huawei-health'
    candidates=sorted(folder.glob('session-*.json'),key=lambda p:(p.stat().st_mtime,p.name)) if folder.is_dir() else []
    return candidates[-1] if candidates else folder/'session.json'


def collect(config):
    base=Path.home()/'work/running'
    repo=Path(os.environ.get('HEALTH_HUAWEI_REPO',base/'huawei-health-cloud-export'))
    session=Path(os.environ['HEALTH_HUAWEI_SESSION']) if os.environ.get('HEALTH_HUAWEI_SESSION') else default_session(base)
    sys.path.insert(0,str(repo/'scripts'))
    import health
    import export as plan
    end=dt.datetime.fromisoformat(config['until']).astimezone(health.ZONE)
    last=dt.datetime.fromisoformat(config['since']).astimezone(health.ZONE)
    day=dt.timedelta(days=1)
    start=min(last.date(),end.date())-6*day
    dates={start+n*day for n in range((end.date()-start).days+1)}
    client=health.Client(session)
    identity=hashlib.sha256(('huawei:'+str(client.session['uid'])).encode()).hexdigest()
    if config.get('account') and config['account']!=identity:
        raise ValueError('Huawei session belongs to a different account')
    client.ready()
    def emit(row):
        sys.stdout.buffer.write(json.dumps(row,ensure_ascii=False,separators=(',',':')).encode()+b'\n')
    count=0
    def read(job,path,params):
        nonlocal count
        for attempt in range(3):
            try:
                rsp=client.query(path,params)
                break
            except health.HealthError as e:
                if 'Network or JSON failure' not in str(e) or attempt==2:raise
                time.sleep(2**(attempt+1))
        emit(dict(job=job,path=path,params=params,response=rsp))
        count+=1
        time.sleep(.15)
        return rsp
    definitions=json.loads((repo/'references/type-mapping.json').read_bytes())['types']
    kinds={int(x['cloudType']):x['category'] for x in definitions if x['category'] in (0,1,2)
           and x['typeId'] not in plan.INVALID_TYPES and x['typeId'] not in (33259,33260)}
    kinds.update({key:0 for key in plan.CORE})
    cloud=sorted(set(kinds)|{1})
    targets={}
    for i in range(0,len(cloud),25):
        rsp=read('versions',plan.VERSIONS,{'syncKeys':[{'type':k,'dataType':2} for k in cloud[i:i+25]]})
        for r in rsp.get('versions',[]):targets[int(r['type'])]=int(r['version'])
    after={}
    def walk(job,path,params,target):
        old,target_before=config['cursors'].get(job,[0,None])
        cur=int(old or 0)
        if target_before is not None and target is None:
            raise ValueError('Huawei omitted a previously available sync target for '+job)
        if target is not None and target_before is not None and target<target_before:
            raise ValueError('Huawei sync target moved backwards for '+job)
        if target is not None and cur>=target:
            after[job]=[cur,target]
            return
        while True:
            rsp=read(job,path,dict(params,version=cur))
            for row in plan.records(rsp):
                dates.update(d for d in event_days(row,health.ZONE) if d<=end.date())
            nxt=int(rsp.get('currentVersion') or 0)
            if target is not None and nxt>=target:
                cur=nxt
                break
            if nxt<=cur:
                if target is not None:raise ValueError('Huawei pagination stopped before its target for '+job)
                break
            cur=nxt
        after[job]=[cur,target]
    walk('workouts',plan.TRACK,dict(dataType=2,deviceCode=0),None)
    for kind,cat in sorted(kinds.items()):
        params=dict(type=kind,dataType=2)
        params.update({'dataSource':2} if cat==2 else {'deviceCode':0})
        if cat==1:params['subTypes']=[]
        walk('type/'+str(kind),(plan.HEALTH,plan.SEQUENCE,plan.STAT)[cat],params,targets.get(kind))
    walk('activity_segments',plan.SPORT,dict(dataType=2,deviceCode=0),targets.get(1))
    for left,right in groups(dates,28):
        for job,(route,params) in range_queries(left,right).items():read(job,route,params)
    to_ms=lambda d:int(dt.datetime.combine(d,dt.time(),health.ZONE).timestamp()*1000)
    until=int(end.timestamp()*1000)
    for a,b in groups(dates,7):
        left=to_ms(a);right=min(to_ms(b+day)-1,until)
        for kind in (7,500044):
            read('time/'+str(kind),'/dataQuery/health/getHealthData',
                 dict(type=kind,queryType=2,dataType=2,deviceCode=0,startTime=left,endTime=right))
        read('sport_time','/dataQuery/sport/getSportsDataByTime',dict(queryType=2,dataType=2,deviceCode=0,
                startTime=left,endTime=right,sportTypes=[6,7,8]))
        read('recent_sleep','/dataQuery/sport/getSleepSportsDataLatest',dict(timestamp=right+1,days=(b-a).days+1,dataType=2))
    for d in sorted(dates):
        read('day/800001','/dataQuery/health/getHealthDataByRecordDay',
             dict(recordDay=int(d.strftime('%Y%m%d')),type=800001,dataType=2,deviceCode=0))
    for month in sorted({d.replace(day=1) for d in dates}):
        following=month+calendar.monthrange(month.year,month.month)[1]*day
        read('cycle','/dataQuery/report/getCycleReport',dict(bestItems=CYCLE_ITEMS,queryType=1,
             startTime=to_ms(month),endTime=min(to_ms(following)-1,until),timeZone='+0800'))
    read('personal','/dataQuery/report/getPersonalReport',dict(accumulatedItems=['accumPerfectGoalAchievedDays']))
    read('latest/9','/dataQuery/health/getHealthDataLatest',dict(timestamp=until,counts=1,type=9,dataType=2))
    cutoff=until
    while cutoff>=to_ms(start):
        rsp=read('latest/300012','/dataQuery/health/getHealthDataLatest',dict(timestamp=cutoff,counts=1,type=300012,dataType=0))
        stamps=[r['startTime'] for r in plan.records(rsp) if r.get('startTime')]
        if not stamps or min(stamps)>=cutoff:break
        cutoff=min(stamps)-1
    emit(dict(done=True,cursors=after,account=identity,calls=count,window_start=str(start)))


if __name__=='__main__':
    try:collect(json.load(sys.stdin))
    except Exception as error:
        print(str(error)[:350],file=sys.stderr)
        sys.exit(1)
