"""Audit requested and successfully returned local calendar windows independently of event dates."""
import datetime as dt
import json
import zlib
from archive_db import ZONE,date8,dump


def audits(db):
    rows=[]
    config=dict(db.execute('SELECT key,value FROM info'))
    first=dt.date.fromisoformat(config.get('huawei_early_calendar_start',config['huawei_time_window_start']))
    last=dt.datetime.fromisoformat(config['huawei_snapshot']).date()
    all_days={first+dt.timedelta(days=i) for i in range((last-first).days+1)}
    def local(ms):
        return dt.datetime.fromtimestamp(ms/1000,ZONE).date()
    names={'activity_days':'日活动','health_days':'日健康统计','sport_days':'按运动类型的日统计','sleep_days':'日睡眠统计',
           'running_index':'每日跑力','training_load':'每日训练负荷','threshold_days':'阈值日统计',
           'day/800001':'指定日期的 800001 类型','time/7':'逐点心率时间接口','time/500044':'逐点 HRV 时间接口',
           'sport_time':'分类型活动时间接口','recent_sleep':'近期睡眠','cycle':'月度最佳跳绳报告'}
    db.execute("""CREATE TABLE huawei_calendar_coverage(job TEXT PRIMARY KEY,description TEXT,from_day TEXT,
       through_day TEXT,successful_days INTEGER,requested_days INTEGER,missing_day_ranges TEXT,returned_data_windows INTEGER)""")
    for job,title in names.items():
        ok=set();successful=0
        for p,blob in db.execute("SELECT params,response_zlib FROM huawei_calls WHERE source='history' AND job=? AND error IS NULL",(job,)):
            p=json.loads(p)
            if job in ('time/7','time/500044','sport_time','cycle'):
                left=local(p['startTime']);right=local(p['endTime'])
            elif job=='recent_sleep':
                right=local(p['timestamp']-1)
                left=right-dt.timedelta(days=p['days']-1)
            elif job=='day/800001':
                left=right=dt.date.fromisoformat(date8(p['recordDay']))
            else:
                left=dt.date.fromisoformat(date8(p.get('startDay',p.get('startTime'))))
                right=dt.date.fromisoformat(date8(p.get('endDay',p.get('endTime'))))
            low=max(first,left);high=min(right,last)
            if low<=high:
                ok.update(low+dt.timedelta(days=i) for i in range((high-low).days+1))
            # Overall predictions or a current snapshot returned alongside an old query are not a dated event.
            rsp=json.loads(zlib.decompress(blob))
            if job=='cycle':
                obj=rsp.get('userCycleReport',{})
                has_data=any(isinstance(x,dict) and any(v is not None and v!=0 and v!={} and v!=[] for v in x.values()) for x in obj.values())
            else:
                has_data=any(rsp.get(key) for key in ('data','detailInfos','sportStat','professionalSleepTotal','heartRateTotal',
                       'stressTotal','statisticTotal','sleepTotal','sleepTotals','bloodOxygenSaturationTotal'))
            successful+=bool(has_data)
        missing=sorted(all_days-ok)
        groups=[]
        for day in missing:
            if groups and day-groups[-1][1]==dt.timedelta(days=1):groups[-1][1]=day
            else:groups.append([day,day])
        spans=[[str(a),str(b)] for a,b in groups]
        row=(job,title,str(first),str(last),len(ok),len(all_days),dump(spans),successful)
        db.execute('INSERT INTO huawei_calendar_coverage VALUES(?,?,?,?,?,?,?,?)',row)
        rows.append(row)
    db.commit()
    return rows
