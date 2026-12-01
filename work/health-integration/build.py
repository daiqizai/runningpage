import argparse
import collections
import csv
import datetime as dt
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import zipfile
import zlib
from archive_db import (SCHEMA, ZONE, digest, dump, expand_points, import_snapshot,
                        import_backfill, import_intervals)
from summaries import sessions, derived_daily
from native_details import enrich
from calendar_audit import audits


WORKOUT_COLUMNS={
 'day':'日期','local_start':'当地开始时间','sport':'运动类型','name':'活动名称','distance_m':'距离（米）',
 'moving_s':'移动时间（秒）','elapsed_s':'经过时间（秒）','avg_hr':'平均心率','max_hr':'最高心率',
 'climb_m':'累计爬升（米）','training_load':'Intervals 训练负荷','device_source':'设备来源',
 'intervals_id':'Intervals 运动 ID','huawei_row':'华为库内记录 ID','huawei_distance_m':'华为距离（米）',
 'huawei_duration_s':'华为时长（秒）','reported_race_net_s':'本人提供的比赛净时（秒）'}
DAILY_NAMES=('日期','已记录运动次数','已记录运动总公里','跑步公里（含越野和室内）','已记录运动移动分钟',
 '华为步数','华为日活动距离（米）','华为活动热量（千卡）','华为楼层','华为睡眠（分钟）',
 '华为睡眠得分','华为深睡（分钟）','华为浅睡（分钟）','华为快速眼动睡眠（分钟）',
 '华为睡眠平均心率','华为睡眠平均呼吸率',
 '华为平均静息心率','华为主睡眠平均 HRV（毫秒）','华为全天 RMSSD 中位数（毫秒）',
 '华为平均血氧（%）','华为平均压力','华为跑力','华为最大摄氧量','华为训练负荷','华为体能','华为疲劳','华为状态',
 '华为乳酸阈心率','华为乳酸阈配速（秒/公里）','Intervals 静息心率','Intervals HRV（毫秒）',
 'Intervals 睡眠（分钟）','Intervals 慢性负荷 CTL','Intervals 急性负荷 ATL')


def export_csv(path,names,query,db):
    with path.open('w',newline='',encoding='utf-8-sig') as f:
        w=csv.writer(f)
        w.writerow(names)
        for row in db.execute(query):
            w.writerow([round(v,3) if isinstance(v,float) else v for v in row])


def deliver(db,out,snapshot):
    out.mkdir(exist_ok=True,parents=True)
    export_csv(out/'workouts.csv',WORKOUT_COLUMNS.values(),'SELECT '+','.join(WORKOUT_COLUMNS)+' FROM workouts ORDER BY local_start',db)
    daily_cols=[r[1] for r in db.execute('PRAGMA table_info(daily)')]
    assert len(daily_cols)==len(DAILY_NAMES)
    export_csv(out/'daily.csv',DAILY_NAMES,'SELECT * FROM daily ORDER BY day',db)
    manifest=json.loads((snapshot/'manifest.json').read_bytes())
    config=dict(db.execute('SELECT * FROM info'))
    audit=audits(db)
    sums={}
    for title,stmt in {
      'workouts':"SELECT count(*),min(day),max(day) FROM workouts",
      'matched':"SELECT count(*),min(day),max(day) FROM workouts WHERE intervals_id IS NOT NULL AND huawei_row IS NOT NULL",
      'huawei_workouts':"SELECT count(*),min(day),max(day) FROM workouts WHERE huawei_row IS NOT NULL",
      'intervals_workouts':"SELECT count(*),min(day),max(day) FROM workouts WHERE intervals_id IS NOT NULL",
      'daily':"SELECT count(*),min(day),max(day) FROM daily",
      'icu_wellness':"SELECT count(*),min(day),max(day) FROM intervals_wellness",
      'huawei_records':"SELECT count(*),min(day),max(day) FROM huawei_records",
      'huawei_daily':"SELECT count(distinct day),min(day),max(day) FROM huawei_day_rows",
      'points':'SELECT count(*) FROM huawei_sample_points',
      'raw_calls':"SELECT count(*),count(error) FROM huawei_calls WHERE source='history'",
      'raw_previous':"SELECT count(*),count(error) FROM huawei_calls WHERE source='previous'",
      'intervals_laps':"SELECT count(*) FROM intervals_laps",
      'intervals_streams':"SELECT count(*) FROM intervals_streams",
      'huawei_track_points':"SELECT count(*) FROM huawei_track_points"
    }.items(): sums[title]=list(db.execute(stmt).fetchone())
    counts=list(db.execute('SELECT kind,status,count(*) FROM intervals_files GROUP BY kind,status ORDER BY kind,status'))
    integrity=db.execute('PRAGMA integrity_check').fetchall()
    if integrity!=[('ok',)] or db.execute('PRAGMA foreign_key_check').fetchone():raise ValueError('SQLite integrity check failed')
    n=sums['workouts'][0]
    if n!=sums['huawei_workouts'][0]+sums['intervals_workouts'][0]-sums['matched'][0]:
        raise ValueError('Cross-source reconciliation failed')
    for kind in ('detail','streams','original'):
        if sum(x[2] for x in counts if x[0]==kind)!=sums['intervals_workouts'][0]:
            raise ValueError('Intervals manifest is missing an activity')
    if any(s=='not_downloaded' for _,s,_ in counts):raise ValueError('Intervals bulk fetch still has pending jobs')
    with zipfile.ZipFile(snapshot/'huawei-health-data.zip') as z:
        if z.testzip():raise ValueError('Legacy export ZIP CRC failed')
    # Re-read each embedded Intervals resource to verify the bytes after insertion.
    for codec,sha,size,blob in db.execute("SELECT encoding,sha256,bytes,content FROM intervals_files WHERE status='ok'"):
        raw=blob if codec=='raw' else (gzip.decompress(blob) if codec=='gzip' else zlib.decompress(blob))
        if len(raw)!=size or digest(raw)!=sha:raise ValueError('Archived activity file checksum mismatch')
    hc=list(db.execute('SELECT series,status,pages,source_row_count,first_date,last_date,note FROM huawei_coverage ORDER BY series'))
    types=list(db.execute('SELECT type_id,name,cloud_type,category,subtypes_json,access_status,reason FROM huawei_types ORDER BY type_id'))
    ntypes=len(types)
    notcalled=[x['endpoint'] for x in manifest['interfaces'] if x['status']=='not_called']
    responses=list(db.execute("""SELECT endpoint,count(*),count(error) FROM huawei_calls WHERE source='history'
                             GROUP BY endpoint ORDER BY endpoint"""))
    errors=list(db.execute("""SELECT job,error,count(*) FROM huawei_calls WHERE source='history' AND error IS NOT NULL
                          GROUP BY job,error ORDER BY job"""))
    version_status=collections.Counter(x[1] for x in hc if x[0].startswith('type/') or x[0] in ('workouts','activity_segments'))
    cells=[]
    for typ,name,cloud,category,subs,access,reason in types:
        if access=='not_called':
            cells.append([typ,name,cloud,access,None,None,None,reason]);continue
        series='type/'+str(cloud)
        allowed=json.loads(subs)
        sql='SELECT count(*),min(day),max(day) FROM huawei_records WHERE series=?'
        params=[series]
        if allowed:
            sql+=' AND subtype IN ('+','.join('?' for _ in allowed)+')'
            params.extend(map(str,allowed))
        nrows,lo,hi=db.execute(sql,params).fetchone()
        coverage=next((x for x in hc if x[0]==series),None)
        state=coverage[1] if coverage else 'see raw responses'
        cells.append([typ,name,cloud,state,nrows,lo,hi,coverage[-1] if coverage else ''])
    for series in ('workouts','activity_segments'):
        nrows,lo,hi=db.execute('SELECT count(*),min(day),max(day) FROM huawei_records WHERE series=?',(series,)).fetchone()
        cov=next((x for x in hc if x[0]==series),None)
        cells.append([series,series,None,cov[1] if cov else '',nrows,lo,hi,cov[-1] if cov else ''])
    known_clouds={str(c[2]) for c in cells}
    for series,nrows,lo,hi in db.execute("""SELECT series,count(*),min(day),max(day) FROM huawei_records
                                         WHERE series LIKE 'type/%' GROUP BY series"""):
        code=series.split('/',1)[1]
        if code not in known_clouds:
            cells.append([code,'LACTATE_THRESHOLD' if code=='300012' else series,code,'date or latest',
                          nrows,lo,hi,'日期或最新值接口返回，逐次结果见 huawei_calls'])
    for series,nrows,lo,hi in db.execute('SELECT series,count(*),min(day),max(day) FROM huawei_day_rows GROUP BY series'):
        cells.append(['',series,'','day records',nrows,lo,hi,'逐来源日统计，实际响应行数'])
    for name,nrows,lo,hi in db.execute('SELECT kind,count(*),min(reported_day),max(reported_day) FROM huawei_reports GROUP BY kind'):
        cells.append(['',name,'','report objects',nrows,lo,hi,'去重的报告版本，仅采用云端写明的日期'])
    with (out/'huawei-coverage.csv').open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.writer(f);w.writerow(['类型 ID','类型名称','云端主类型','版本覆盖状态','归并后记录数','最早记录','最近记录','覆盖说明']);w.writerows(cells)
    for src in (sums['workouts'],sums['huawei_workouts'],sums['icu_wellness']):
        if not src[0]:raise ValueError('A required source was empty')
    fp=sums['raw_calls']
    lines=[
       '华为运动健康与 Intervals.icu 本地整合结果','',
       f"华为读取快照 {config.get('huawei_snapshot','')}。日期按上海时区展示，Intervals 运动保留设备当地开始时间。",
       f"合并后共 {n} 次运动，覆盖 {sums['workouts'][1]} 至 {sums['workouts'][2]}。Intervals.icu 有 {sums['intervals_workouts'][0]} 次，华为轨迹有 {sums['huawei_workouts'][0]} 条，跨来源成功匹配 {sums['matched'][0]} 次。",
       f"华为轨迹日期为 {sums['huawei_workouts'][1]} 至 {sums['huawei_workouts'][2]}。逐日汇总首次出现于 {sums['huawei_daily'][1]}。更早有 Intervals 训练记录。",
       f"华为归并后有 {sums['huawei_records'][0]:,} 条明细及 {sums['points'][0]:,} 个样本点。历史日历行和运动原始响应另存。",
       f"Intervals.icu 日历里的训练负荷及健康行共 {sums['icu_wellness'][0]:,} 天，覆盖 {sums['icu_wellness'][1]} 至 {sums['icu_wellness'][2]}。部分日期只有平台计算的负荷。",
       'Intervals 文件按类型与返回状态计数为 '+', '.join(f'{k} {s} {cnt}' for k,s,cnt in counts)+'。','',
       '华为历史的实际覆盖','',
       f"从初始同步游标读取所有支持的健康主类型。可取得同步目标且游标到达目标的系列有 {version_status['complete']} 个。另有 {version_status['partial']} 个系列未能从服务端确认末页。",
       f"历史查询保存 {fp[0]:,} 个请求结果，其中 {fp[1]:,} 个返回错误。旧快照的 {sums['raw_previous'][0]} 次调用另存。错误包含超出服务支持范围的日期探测，逐次参数、返回值及较小窗口的结果都可在 huawei_calls 查阅。",
       f"按时间查询的心率、HRV 和分类型活动从 {config.get('huawei_early_calendar_start',config.get('huawei_time_window_start','未完成'))} 起每段最多七天，指定日期的接口逐日检查。更早的日统计用日期范围回查，较长范围被拒绝的跑力与负荷改用小窗口。接口无法证明手机端尚未同步的记录。",
       '华为运动轨迹的接口没有提供目标版本，已读取到游标停止推进。最新值、累计报告等按接口实际返回的粒度保存。',
       f"本机导出器的字典涵盖 {ntypes} 个类别，另有活动片段和运动轨迹。未调用的接口共 {len(notcalled)} 个，下面列出其路径。字典中未支持的类型也已逐类列入 huawei-coverage.csv。",
       *notcalled,'','数据使用','',
       'workouts.csv 每场运动一行。有华为来源标记、运动类型相同、开始时间相差不超过 1 秒且距离相差不超过 1 米的记录，在双方各有唯一候选时合并。精度较低的候选还需核对时长。原始轨迹、移动用时和经过用时均保留。10 月 25 日半马的比赛净时来自本人提供。',
       'daily.csv 每日一行。华为日统计优先使用平台的合计来源，每个指标分别保留平台来源。睡眠平均 HRV 取当天醒来的最长有效睡眠，全天 RMSSD 取不同测量时刻的中位数。空格表示缺测，运动次数为零表示该日库中没有运动。华为日活动距离包含日常活动。',
       f"health.sqlite 可直接在 SQLite 浏览器中打开。workouts、daily 是汇总表，huawei_records、huawei_sample_points、huawei_day_rows 提供华为逐条数据。huawei_track_points 包含 {sums['huawei_track_points'][0]:,} 行原生轨迹及运动信号，huawei_splits 提供分段用时，huawei_reports 可查询跑力区间、成绩预测与累计报告。intervals_laps、intervals_streams 提供 Intervals 圈段与逐点流。",
       'huawei_calls 存储逐次查询参数及 zlib 压缩的 JSON。intervals_files 保留原始运动文件、详细 JSON、全部逐点流及 SHA-256。source_files 含前次华为完整 ZIP 和 Intervals 索引原文。huawei_deleted 保存删除标记。云端响应中有些心电、PPG、RR 和其他字段仍为厂商格式。',
       '同目录的 extract.py 可以用运动 ID 提取原始 FIT，也可按响应 ID 提取华为 JSON，例如 python extract.py --activity 运动ID。它在写出文件前核对 SHA-256。',
       'SQLite 完整性与外键、合并计数、运动文件 SHA-256 和旧快照 ZIP 的 CRC 均已校验通过。'
    ]
    (out/'coverage.txt').write_text('\n'.join(lines)+'\n',encoding='utf-8-sig')
    with (out/'coverage.txt').open('a',encoding='utf-8') as f:
        f.write('\n逐日与短时间窗的覆盖核验\n\n')
        for job,title,left,right,ok,total,gaps,positive in audit:
            f.write(f'{title}　{left} 至 {right}，有成功响应覆盖的日期 {ok:,}/{total:,} 天')
            if gaps!='[]': f.write(f'，日期缺口 {gaps}')
            f.write('。\n')
        if config.get('huawei_boundary_checked'):
            for key,title in [('time/7','心率'),('time/500044','HRV'),('sport_time','分类型活动'),('cycle','月度报告')]:
                row=db.execute("""SELECT min(json_extract(params,'$.startTime')),max(json_extract(params,'$.endTime'))
                                  FROM huawei_calls WHERE source='history' AND job=? AND error IS NULL""",(key,)).fetchone()
                if row[0] is not None:
                    span=[dt.datetime.fromtimestamp(v/1000,ZONE).isoformat(timespec='seconds') for v in row]
                    f.write(f'{title}时间接口实际接受的最早起点为 {span[0]}，本次查询终点为 {span[1]}。\n')
    report=dict(snapshot=config,sums=sums,intervals_files=counts,huawei_calls=responses,errors=errors,
          status=dict(version_status),unsupported_interfaces=notcalled)
    print(json.dumps(report,ensure_ascii=True,separators=(',',':')),flush=True)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('action',choices=['snapshot','intervals','finish'])
    for k in ('snapshot','raw','icu','db','out'):
        parser.add_argument('--'+k,type=Path,required=True)
    a=parser.parse_args()
    a.db.parent.mkdir(exist_ok=True,parents=True)
    db=sqlite3.connect(a.db)
    db.execute('PRAGMA foreign_keys=ON')
    db.execute('PRAGMA synchronous=NORMAL')
    db.execute('PRAGMA temp_store=MEMORY')
    db.execute('PRAGMA cache_size=-55000')
    if a.action=='snapshot':
        db.executescript(SCHEMA)
        import_snapshot(db,a.snapshot)
    elif a.action=='intervals':
        bulk=json.loads((a.icu/'progress.json').read_bytes())
        if bulk['state']!='finished':raise RuntimeError('Intervals download pending')
        import_intervals(db,a.icu)
    else:
        src=sqlite3.connect(f'file:{a.raw}?mode=ro',uri=True)
        if not src.execute("SELECT value FROM config WHERE key='done'").fetchone():raise RuntimeError('Huawei history download pending')
        src.close()
        import_backfill(db,a.raw)
        expand_points(db)
        sessions(db)
        derived_daily(db)
        enrich(db)
        db.execute("INSERT OR REPLACE INTO info VALUES ('timezone','Asia/Shanghai')")
        db.commit()
        deliver(db,a.out,a.snapshot)
    db.close()


if __name__=='__main__':
    main()
