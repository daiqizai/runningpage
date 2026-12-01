"""Cross-reference genuine matching sessions and build user-facing daily views."""
import collections
import datetime as dt
import json
import statistics
from archive_db import ZONE, date8, dump, local_day, num, parsed

SPORTS={3:'Ride',4:'Run',5:'Walk',101:'VirtualRun',102:'Swim',140:'Workout'}
RUNS={'Run','TrailRun','VirtualRun'}


def sessions(db, *, live=False,commit=True):
    prefix='live_' if live else ''
    acts={aid:json.loads(s) for aid,s in db.execute(f'SELECT id,activity_json FROM {prefix}intervals_activities')}
    hw={rid:json.loads(s) for rid,s in db.execute(f"SELECT id,record_json FROM {prefix}huawei_records WHERE series='workouts'")}
    epochs={i:dt.datetime.fromisoformat(a['start_date']).timestamp() for i,a in acts.items() if a.get('start_date')}
    options=collections.defaultdict(list)
    proposed=collections.Counter()
    for rid,r in hw.items():
        code=SPORTS.get(r.get('sportType'))
        distance=num(r.get('totalDistance'))
        duration=(num(r.get('totalTime')) or 0)/1000
        for i,ts in epochs.items():
            a=acts[i]
            td=abs(ts-r['startTime']/1000)
            if td>60 or code!=a.get('type'):continue
            ad=num(a.get('distance'))
            delta=abs(ad-distance) if ad is not None and distance is not None else None
            if delta is not None and delta>100:continue
            durations=[x for x in [num(a.get('elapsed_time')),num(a.get('moving_time'))] if x is not None]
            wall=(r['endTime']-r['startTime'])/1000 if r.get('endTime') else duration
            dd=min((abs(x-y) for x in durations for y in (duration,wall)),default=None)
            forwarded=a.get('source')=='HUAWEI'
            exact_copy=forwarded and td<=1 and delta is not None and delta<=1
            if not exact_copy:
                if (delta is None or min(distance,ad)<100) and (not forwarded or dd is None or dd>60):continue
                if dd is not None and dd>max(120,.05*max(duration,wall)):continue
            method='Huawei device source, same sport, start within 1s, distance within 1m' if exact_copy else 'unique sport/time/distance/duration'
            options[rid].append((i,td,delta,method))
            proposed[i]+=1
    matched={}
    for rid,found in options.items():
        if len(found)==1 and proposed[found[0][0]]==1:
            i,td,dd,method=found[0];matched[i]=(rid,td,dd,method)
    def add(workout,cell,sport,record,method,td=None,dd=None):
        a=cell or {}
        r=hw.get(record,{})
        start=a.get('start_date_local')
        if not start:start=dt.datetime.fromtimestamp(r['startTime']/1000,ZONE).replace(tzinfo=None).isoformat()
        distance=num(a.get('distance'))
        if distance is None:distance=num(r.get('totalDistance'))
        elapsed=num(a.get('elapsed_time'))
        if elapsed is None and r.get('endTime') is not None:elapsed=(r['endTime']-r['startTime'])/1000
        duration=num(r.get('totalTime'))
        duration=duration/1000 if duration is not None else None
        db.execute('INSERT INTO workouts VALUES('+','.join('?' for _ in range(21))+')',
          (workout,start[:10],start,sport,a.get('name'),distance,elapsed,num(a.get('moving_time')),
           num(a.get('average_heartrate')),num(a.get('max_heartrate')),num(a.get('total_elevation_gain')),
           num(a.get('icu_training_load')),a.get('id'),record,a.get('source') or 'HUAWEI',method,td,dd,
           num(r.get('totalDistance')),duration,None))
        for k,v in (r.get('partTimeMap') or {}).items():
            if num(k) is not None and num(v) is not None:
                db.execute('INSERT OR REPLACE INTO huawei_splits VALUES(?,?,?)',(workout,float(k),float(v)))
    for i,a in acts.items():
        m=matched.get(i)
        add(i,a,a.get('type'),m[0] if m else None,m[3] if m else 'Intervals.icu',
            m[1] if m else None,m[2] if m else None)
    attached={v[0] for v in matched.values()}
    for rid,r in hw.items():
        if rid not in attached:
            add('hw-'+str(rid),None,SPORTS.get(r.get('sportType'),'Huawei '+str(r.get('sportType'))),rid,
                'ambiguous' if options.get(rid) else 'Huawei')
    race=db.execute("SELECT id FROM workouts WHERE day='2026-10-25' AND sport IN ('Run','TrailRun') AND distance_m BETWEEN 20700 AND 21500").fetchall()
    if len(race)==1:
        db.execute('UPDATE workouts SET reported_race_net_s=? WHERE id=?',(5435,race[0][0]))
        db.execute("INSERT OR IGNORE INTO info VALUES('race_net_time_source',?)",('2026-10-25 half marathon. Net time 1:30:35 as supplied by the runner.',))
    if commit:db.commit()


def derived_daily(db, *, live=False,commit=True):
    prefix='live_' if live else ''
    data=collections.defaultdict(dict)
    def setday(d,**kw):
        if d:data[d].update({k:v for k,v in kw.items() if v is not None})
    # A single native daily aggregate is used. Multiple devices are not added together.
    grouped=collections.defaultdict(list)
    for series,day,source,device,version,j in db.execute('SELECT series,day,source,device,version,row_json FROM huawei_day_rows'):
        grouped[series,day].append((source,device,version,json.loads(j)))
    for (series,d),sources in grouped.items():
        def preference(x):
            return (x[0]=='999' and x[1]=='0',x[1]=='0',x[2])
        _,_,_,r=max(sources,key=preference)
        if series=='getSportsStat/sportStat':
            v=r.get('sportBasicInfo') or {};cal=num(v.get('calorie'))
            setday(d,huawei_steps=num(v.get('steps')),huawei_activity_distance_m=num(v.get('distance')),
                   huawei_active_kcal=cal/1000 if cal is not None else None,huawei_floors=num(v.get('floor')))
        elif series=='getHealthStat/professionalSleepTotal':
            s=r.get('professionalSleep') or {}
            pos=lambda *ks:next((num(s.get(k)) for k in ks if (num(s.get(k)) or 0)>0),None)
            setday(d,huawei_sleep_min=pos('allSleepTime'),
                   huawei_sleep_score=pos('sleepScore'),
                   huawei_deep_sleep_min=pos('dayDeepDurationN3','deepSleepTime'),
                   huawei_light_sleep_min=pos('dayShallowDurationN1N2','lightSleepTime'),
                   huawei_rem_sleep_min=pos('dayDreamDurationREM','dreamTime'),
                   huawei_sleep_hr=pos('lastAvgHeartrate'),
                   huawei_sleep_resp_rate=pos('lastAvgBreathrate'))
            hrv=pos('lastAvgHrv')
            if hrv and 0<hrv<255 and data[d].get('huawei_sleep_hrv_ms') is None:
                setday(d,huawei_sleep_hrv_ms=hrv)
            spo2=pos('lastAvgSpO2')
            if spo2 and 0<spo2<=100 and data[d].get('huawei_spo2_pct') is None:
                setday(d,huawei_spo2_pct=spo2)
        elif series=='getHealthStat/heartRateTotal':
            h=r.get('heartRateBasic') or {}
            rest=num(h.get('avgRestingHeartRate'))
            if not rest or rest<=0:rest=num(h.get('lastRestHeartRate'))
            setday(d,huawei_rest_hr=rest if rest and rest>0 else None)
        elif series=='getHealthStat/bloodOxygenSaturationTotal':
            o=r.get('bloodOxygenSaturationBasic') or {};sat=num(o.get('avgSaturation'))
            setday(d,huawei_spo2_pct=sat if sat and 0<sat<=100 else None)
        elif series=='getHealthStat/stressTotal':
            v=r.get('stressBasic') or {};setday(d,huawei_stress=num(v.get('meanScore')))
        elif series=='getRunLevel/data':
            setday(d,huawei_run_level=num(r.get('currentRunLevel')),huawei_fitness=num(r.get('fitness')),
                   huawei_fatigue=num(r.get('fatigue')),huawei_condition=num(r.get('condition')))
        elif series=='getSampleReportByDay/data':
            v=parsed(r.get('fields') or {});setday(d,huawei_training_load=num(v.get('trainingLoads')) if isinstance(v,dict) else None)
        elif series=='getHealthStatistics/statisticTotal':
            v=r.get('statistics') or {}
            setday(d,huawei_lthr_bpm=num(v.get('lastLthrHr')),huawei_lthr_pace_s_km=num(v.get('lastLthrPace')))
    nights={}
    for begin,end,j in db.execute(f"SELECT start_ms,end_ms,record_json FROM {prefix}huawei_records WHERE series='type/700013'"):
        if not begin or not end:continue
        s=parsed(json.loads(j).get('summaryData'))
        if not isinstance(s,dict):continue
        hrv=num(s.get('avgHrv'))
        if not hrv or not 0<hrv<255:continue
        d=local_day(end)
        if d not in nights or nights[d][0]<end-begin:nights[d]=(end-begin,hrv)
    for d,(_,hrv) in nights.items():setday(d,huawei_sleep_hrv_ms=hrv)
    values=collections.defaultdict(dict)
    for ms,v in db.execute("SELECT start_ms,value_number FROM huawei_sample_points WHERE key='HEART_RATE_VARIABILITY' AND value_number>0"):
        if ms:values[local_day(ms)][ms]=v
    for d,by_time in values.items():setday(d,huawei_rmssd_median_ms=statistics.median(by_time.values()))
    rest_points={}
    for ms,v in db.execute("""SELECT start_ms,value_number FROM huawei_sample_points
           WHERE key IN ('DATA_POINT_NEW_REST_HEARTRATE','DATA_POINT_REST_HEARTRATE') AND value_number>0 ORDER BY start_ms"""):
        if ms:rest_points[local_day(ms)]=v
    for d,v in rest_points.items():
        if data[d].get('huawei_rest_hr') is None:setday(d,huawei_rest_hr=v)
    vo2_points={}
    for ms,v in db.execute("SELECT start_ms,value_number FROM huawei_sample_points WHERE key='VO2MAX' AND value_number>0 ORDER BY start_ms"):
        if ms:vo2_points[local_day(ms)]=v
    for d,v in vo2_points.items():setday(d,huawei_vo2max=v)
    for d,j in db.execute(f'SELECT day,row_json FROM {prefix}intervals_wellness'):
        row=json.loads(j); secs=num(row.get('sleepSecs'))
        setday(d,icu_rest_hr=num(row.get('restingHR')),icu_hrv_ms=num(row.get('hrv')),
               icu_sleep_min=secs/60 if secs is not None else None,icu_ctl=num(row.get('ctl')),icu_atl=num(row.get('atl')))
    for (d,) in db.execute(f"SELECT DISTINCT day FROM {prefix}huawei_records WHERE day IS NOT NULL"):
        data[d]
    cols=[r[1] for r in db.execute('PRAGMA table_info(daily)')]
    workout_days={d:(ct,metres,runs,mins) for d,ct,metres,runs,mins in db.execute("""
        SELECT day,count(*),sum(distance_m)/1000,
          sum(CASE WHEN sport IN ('Run','VirtualRun','TrailRun') THEN distance_m ELSE 0 END)/1000,
          sum(coalesce(moving_s,huawei_duration_s))/60 FROM workouts GROUP BY day""")}
    for d in set(data)|set(workout_days):
        n,km,run,minutes=workout_days.get(d,(0,0,0,0))
        row=dict(data[d],day=d,workout_count=n,workout_km=km,run_km=run,workout_moving_min=minutes)
        db.execute('INSERT INTO daily VALUES('+','.join('?' for _ in cols)+')',[row.get(k) for k in cols])
    if commit:db.commit()
