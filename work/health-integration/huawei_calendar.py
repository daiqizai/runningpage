"""Read date-based series and the cursor variants supported by the local Huawei exporter."""
import calendar
import datetime as dt
import json


def range_queries(a,b):
    ymd=lambda d:int(d.strftime('%Y%m%d'))
    dates=dict(startTime=ymd(a),endTime=ymd(b))
    stats=dict(**dates,dataSource=2,deviceCode=0)
    by_day=dict(startDay=ymd(a),endDay=ymd(b))
    return {
      'activity_days':('/dataQuery/sport/v2/getSportsStat',stats),
      'sport_days':('/dataQuery/sport/getSportsDimenStat',dict(**dates,dataSource=2)),
      'health_days':('/dataQuery/health/getHealthStat',dict(**stats,types=[3,7,9,11,16])),
      'sleep_days':('/dataQuery/sport/getSleepStat',stats),
      'running_index':('/dataAnalyse/app/getRunLevel',dict(**by_day,queryType=0,types=[1,2,3,4,5,6],timeZone='+0800')),
      'threshold_days':('/dataQuery/health/getHealthStatistics',dict(**dates,types=[300012])),
      'training_load':('/dataQuery/report/getSampleReportByDay',dict(**by_day,type=300010,dataType=2,deviceCode=0))}


CYCLE_ITEMS=['bestRopeSkippingSingleCount','bestRopeSkippingContinuousCount','bestRopeSkippingMaxSpeed1MIN',
             'bestRopeSkippingEnduranceAbility','bestRopeSkippingEnduranceTimeAbility']


def backfill_calendar(db, request, record_day, end, zone):
    import export as plan
    day = dt.timedelta(days=1)
    end_day = end.date()
    until = int(end.timestamp()*1000)
    first = dt.date.fromisoformat(db.execute('SELECT min(first_day) FROM coverage WHERE first_day IS NOT NULL').fetchone()[0])
    def millis(d): return int(dt.datetime.combine(d,dt.time(),zone).timestamp()*1000)
    def ymd(d): return int(d.strftime('%Y%m%d'))
    def finish(job,status,count,rows,left,right,note):
        db.execute('INSERT OR REPLACE INTO coverage VALUES(?,?,?,?,?,?,?,?,?)',
                   (job,status,count,rows,str(left) if left else None,str(right) if right else None,None,None,note))
        db.commit()
    # This endpoint rejects version=0 on some accounts. Use real timestamps as in the exporter.
    segment=db.execute("SELECT records,status FROM coverage WHERE job='activity_segments'").fetchone()
    if segment and segment[1] != 'complete':
        target=db.execute("SELECT target FROM coverage WHERE job='activity_segments'").fetchone()[0]
        for origin in (dt.date(1970,1,2),dt.date(2000,1,1),first-day):
            cursor=millis(origin)
            seen=pages=0
            dates=set()
            while True:
                rsp=request('activity_segments',plan.SPORT,dict(version=cursor,dataType=2,deviceCode=0))
                if rsp is None: break
                pages+=1
                rows=plan.records(rsp)
                seen+=len(rows)
                dates.update(d for row in rows if (d:=record_day(row)))
                nxt=int(rsp.get('currentVersion') or 0)
                if target is not None and nxt>=target or nxt<=cursor:
                    done=target is not None and nxt>=target
                    msg='initial calendar cursor '+str(origin)+('; reached snapshot version' if done else '; cursor stopped')
                    db.execute('UPDATE coverage SET status=?,pages=?,records=?,first_day=?,last_day=?,last_cursor=?,note=? WHERE job=?',
                      ('complete' if done else 'partial',pages,seen,str(min(dates)) if dates else None,
                       str(max(dates)) if dates else None,nxt,msg,'activity_segments'))
                    db.commit()
                    break
                cursor=nxt
            if pages:
                if dates: first=min(first,min(dates))
                break

    sport='/dataQuery/sport/'
    health='/dataQuery/health/'
    report='/dataQuery/report/'
    def ranged(tag,a,b):
        path,params=range_queries(a,b)[tag]
        return request(tag,path,params)
    def observed_dates(response):
        found=set()
        def visit(obj):
            if isinstance(obj,list):
                for item in obj: visit(item)
            elif isinstance(obj,dict):
                if obj.get('recordDay'):
                    val=record_day(obj)
                    if val: found.add(val)
                for k,v in obj.items():
                    if len(k)==8 and k.isdigit() and k.startswith(('19','20')):
                        try: found.add(dt.datetime.strptime(k,'%Y%m%d').date())
                        except ValueError: pass
                    if isinstance(v,(list,dict)): visit(v)
        visit(response or {})
        return found
    tags=['activity_days','health_days','running_index','training_load','threshold_days','sport_days','sleep_days']
    # Historical calendar endpoints can hold records independently of versioned sensor streams.
    # Probe older years independently. Re-read every month with any historic hits in small windows.
    old_end=first-day
    old_windows=[]
    a=dt.date(1970,1,1)
    while a<=old_end:
        b=min(dt.date(1999 if a.year==1970 else a.year,12,31),old_end)
        old_windows.append((a,b))
        a=b+day
    spans={tag:[] for tag in tags}
    for tag in tags:
        for a,b in reversed(old_windows):
            rsp=ranged(tag,a,b)
            dates=sorted(d for d in observed_dates(rsp) if a<=d<=b)
            if dates:
                spans[tag].append((a,b))
                first=min(first,dates[0])
            elif rsp is None:
                # Some routes limit the number of calendar days per request.
                # Record the limitation and use smaller windows for the modern service years.
                if b.year>=2012: spans[tag].append((a,b))
        print('Huawei calendar history checked:',tag,'earliest evidence',first,flush=True)
    baseline=first
    def small(a,b):
        while a<=b:
            right=min(a+dt.timedelta(days=27),b)
            yield a,right
            a=right+day
    for tag in tags:
        ranges=[(baseline,end_day)] + [(a,min(b,baseline-day)) for a,b in spans[tag] if a<baseline]
        for a,b in ranges:
            for start,stop in small(a,b):
                ranged(tag,start,stop)
    # Endpoints with a fixed time-window limit are checked for every interval from first evidence.
    for left,right in plan.chunks(millis(baseline),until):
        for kind in (7,500044):
            request('time/'+str(kind),health+'getHealthData',
                    dict(type=kind,queryType=2,dataType=2,deviceCode=0,startTime=left,endTime=right))
        request('sport_time',sport+'getSportsDataByTime',dict(queryType=2,dataType=2,deviceCode=0,
            startTime=left,endTime=right,sportTypes=[6,7,8]))
        request('recent_sleep',sport+'getSleepSportsDataLatest',
                dict(timestamp=right+1,days=min(7,(right-left)//86400000+1),dataType=2))
    cur=baseline
    while cur<=end_day:
        request('day/800001',health+'getHealthDataByRecordDay',dict(recordDay=ymd(cur),type=800001,dataType=2,deviceCode=0))
        cur+=day
    for kind,source in [(300012,0),(9,2)]:
        cutoff=until
        entries=nr=0
        while cutoff>0:
            r=request('latest/'+str(kind),health+'getHealthDataLatest',dict(timestamp=cutoff,counts=1,type=kind,dataType=source))
            if r is None: break
            nr+=1
            rows=plan.records(r)
            if not rows: break
            entries+=len(rows)
            if kind==9: break  # The complete versioned sleep-stage series is already in the archive.
            dates=[int(x['startTime']) for x in rows if x.get('startTime')]
            if not dates or min(dates)>=cutoff: break
            cutoff=min(dates)-1
        finish('latest_walk/'+str(kind),'as_of',nr,entries,None,None,'latest sample before each preceding timestamp; raw calls retained')
    cur=baseline.replace(day=1)
    while cur<=end_day:
        last=cur.replace(day=calendar.monthrange(cur.year,cur.month)[1])
        request('cycle',report+'getCycleReport',dict(bestItems=CYCLE_ITEMS,
            queryType=1,startTime=millis(cur),endTime=min(until,millis(last+day)-1),timeZone='+0800'))
        cur=last+day
    request('personal',report+'getPersonalReport',dict(accumulatedItems=['accumPerfectGoalAchievedDays']))
    db.execute("INSERT OR REPLACE INTO config VALUES('time_window_start',?)",(str(baseline),))
    db.commit()
