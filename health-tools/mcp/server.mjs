import fs from 'node:fs';
import path from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import { fileURLToPath } from 'node:url';
import { McpServer } from '@modelcontextprotocol/sdk/server/mcp.js';
import { StdioServerTransport } from '@modelcontextprotocol/sdk/server/stdio.js';
import { z } from 'zod';

const archive = process.env.HEALTH_DATABASE || fileURLToPath(new URL('../../outputs/health-data/health.sqlite', import.meta.url));
const planFile = process.env.TRAINING_PLAN_FILE || path.join(path.dirname(archive), 'training-plan.json');
const server = new McpServer({name:'personal-training-data', version:'1.0.0'});
const date = z.iso.date();
const period = {from:date, to:date};
const page = {offset:z.number().int().nonnegative().default(0), limit:z.number().int().min(1).max(100).default(30)};
const activityId = z.string().min(1).max(100);
const metrics = ['workout_count','workout_km','run_km','workout_moving_min','huawei_steps','huawei_activity_distance_m',
  'huawei_active_kcal','huawei_floors','huawei_sleep_min','huawei_sleep_score','huawei_deep_sleep_min','huawei_light_sleep_min',
  'huawei_rem_sleep_min','huawei_sleep_hr','huawei_sleep_resp_rate','huawei_rest_hr','huawei_sleep_hrv_ms','huawei_rmssd_median_ms',
  'huawei_spo2_pct','huawei_stress','huawei_run_level','huawei_vo2max','huawei_training_load','huawei_fitness','huawei_fatigue',
  'huawei_condition','huawei_lthr_bpm','huawei_lthr_pace_s_km','icu_rest_hr','icu_hrv_ms','icu_sleep_min','icu_ctl','icu_atl'];
const workoutTypes = ['race','time_trial_or_fast_tempo','interval','tempo','easy_with_strides','lsd','steady_mp','easy','cross_training'];
const measures = 'w.id,w.day,w.local_start,w.sport,w.name,w.distance_m,w.moving_s,w.elapsed_s,w.avg_hr,w.max_hr,w.climb_m,w.training_load,w.device_source,w.reported_race_net_s,s.workout_type,s.structure_summary,s.rep_count,s.fast_km';
const annotations = {readOnlyHint:true,destructiveHint:false,idempotentHint:true,openWorldHint:false};

function tool(name,description,inputSchema,handler,customAnnotations=annotations) {
  server.registerTool(name,{description,inputSchema,annotations:customAnnotations},args=>{
    if (args.from && args.to && args.from>args.to) throw Error('from must precede or equal to');
    const db=new DatabaseSync(archive,{readOnly:true});
    try {
      db.exec('PRAGMA query_only=ON; PRAGMA trusted_schema=OFF; PRAGMA busy_timeout=5000; BEGIN');
      const result=handler(db,args);
      return {content:[{type:'text',text:JSON.stringify(result)}]};
    } finally {db.close();}
  });
}

function paged(rows,offset,limit) {
  return {rows:rows.slice(0,limit),next_offset:rows.length>limit?offset+limit:null};
}

function activity(db,id) {
  const row=db.prepare('SELECT * FROM workouts WHERE id=?').get(id);
  if (!row) throw Error('Workout was not found. Use list_workouts to obtain an ID.');
  return row;
}

function preview(v) {
  if (typeof v==='string' && v.length>850) return {preview:v.slice(0,850),characters:v.length};
  if (Array.isArray(v)) {
    if(v.length>8) return {first_values:v.slice(0,8).map(preview),length:v.length};
    return v.map(preview);
  }
  if(v && typeof v==='object') return Object.fromEntries(Object.entries(v).map(([k,x])=>[k,preview(x)]));
  return v;
}

tool('sync_status','各来源最近成功的同步时间、最近一次运行结果和归并后运动总数。日期默认为上海时区。',{},(db)=>{
  const last=db.prepare('SELECT started,finished,status,details FROM sync_runs ORDER BY id DESC LIMIT 1').get();
  return {timezone:'Asia/Shanghai',sources:db.prepare('SELECT source,through FROM sync_sources ORDER BY source').all(),
    latest:last?{...last,details:JSON.parse(last.details||'null')}:null,
    workouts:db.prepare('SELECT count(*) count,min(day) first_day,max(day) last_day FROM workouts').get(),
    unresolved_deletions:db.prepare('SELECT count(*) n FROM sync_unresolved_deletions').get().n};
});

tool('list_workouts','列出已经跨来源去重的运动，按当地开始时间倒序，并附带基于逐秒速度流识别的课型（workout_type，如 interval/tempo/easy_with_strides/lsd/easy）与间歇结构摘要（structure_summary），避免整场均速掩盖间歇课。可用 sport 或 workout_type 筛选。',
  {from:date.optional(),to:date.optional(),sport:z.string().max(50).optional(),workout_type:z.enum(workoutTypes).optional(),...page},(db,a)=>{
    const rows=db.prepare(`SELECT ${measures} FROM workouts w LEFT JOIN workout_structure s ON s.workout=w.id
      WHERE w.day BETWEEN ? AND ? AND (? IS NULL OR w.sport=?) AND (? IS NULL OR s.workout_type=?)
      ORDER BY w.local_start DESC,w.id LIMIT ? OFFSET ?`).all(a.from??'0001-01-01',a.to??'9999-12-31',a.sport??null,a.sport??null,a.workout_type??null,a.workout_type??null,a.limit+1,a.offset);
    return paged(rows,a.offset,a.limit);
  });

tool('training_summary','按周或月统计有运动记录的周期。自然周从周一开始，running 包含路跑、越野和室内跑。除总里程外，还按逐秒流统计质量课次数（quality_workouts）以及快配速（<=4:30/km）、中速（4:30-5:00/km）、轻松（>5:00/km）实际里程。',
  {...period,group_by:z.enum(['week','month']).default('week'),category:z.enum(['all','running','cycling']).default('running'),...page},(db,a)=>{
    const bucket=a.group_by==='week'?"date(w.day,'-6 days','weekday 1')":"substr(w.day,1,7)||'-01'";
    const sports={all:'1',running:"w.sport IN ('Run','TrailRun','VirtualRun')",cycling:"w.sport IN ('Ride','VirtualRide','GravelRide','MountainBikeRide')"};
    const rows=db.prepare(`SELECT ${bucket} period_start,count(*) workouts,round(sum(w.distance_m)/1000.0,2) km,
      round(max(w.distance_m)/1000.0,2) longest_km,round(sum(coalesce(w.moving_s,w.huawei_duration_s))/60.0,1) moving_min,
      round(sum(w.training_load),1) intervals_load,
      sum(CASE WHEN s.workout_type IN ('race','time_trial_or_fast_tempo','interval','tempo') THEN 1 ELSE 0 END) quality_workouts,
      round(sum(coalesce(s.fast_km,0)),2) fast_km,round(sum(coalesce(s.moderate_km,0)),2) moderate_km,round(sum(coalesce(s.easy_km,0)),2) easy_km
      FROM workouts w LEFT JOIN workout_structure s ON s.workout=w.id
      WHERE w.day BETWEEN ? AND ? AND ${sports[a.category]}
      GROUP BY period_start ORDER BY period_start LIMIT ? OFFSET ?`).all(a.from,a.to,a.limit+1,a.offset);
    return paged(rows,a.offset,a.limit);
  });

tool('get_workout','单次运动摘要、逐秒流识别的课型与间歇快跑段明细（structure.bouts，含华为无分段记录的真实间歇拆解）、分页 Intervals 分段、华为原生分段与可用信号列表。',
  {id:activityId,...page},(db,a)=>{
    const row=activity(db,a.id);
    const st=db.prepare('SELECT workout_type,structure_summary,rep_count,fast_km,moderate_km,easy_km,bouts_json FROM workout_structure WHERE workout=?').get(row.id);
    const parsed=st?.bouts_json?JSON.parse(st.bouts_json):null;
    const structure=st?{workout_type:st.workout_type,structure_summary:st.structure_summary,rep_count:st.rep_count,
      fast_km:st.fast_km,moderate_km:st.moderate_km,easy_km:st.easy_km,
      pace_zones_km:parsed?.pace_zones_km??null,bouts:parsed?.bouts??[]}:null;
    const laps=db.prepare('SELECT position,lap_json FROM intervals_laps WHERE activity=? ORDER BY position LIMIT ? OFFSET ?')
      .all(row.intervals_id,a.limit+1,a.offset).map(x=>{
        const lap=JSON.parse(x.lap_json);
        const wanted=['type','label','start_index','end_index','distance','moving_time','elapsed_time','average_heartrate','max_heartrate',
          'average_speed','average_watts','average_cadence','training_load'];
        return {position:x.position,...Object.fromEntries(wanted.filter(k=>lap[k]!=null).map(k=>[k,lap[k]]))};
      });
    const splits=db.prepare('SELECT km,elapsed_s FROM huawei_splits WHERE workout=? ORDER BY km LIMIT ? OFFSET ?')
      .all(row.id,a.limit+1,a.offset);
    return {workout:row,structure,intervals_laps:paged(laps,a.offset,a.limit),huawei_splits:paged(splits,a.offset,a.limit),
      resource_rechecks:db.prepare('SELECT kind,remote_status,checked FROM sync_resource_state WHERE activity=? AND retry=1').all(row.intervals_id),
      intervals_channels:db.prepare('SELECT name,sample_count FROM intervals_streams WHERE activity=? ORDER BY position').all(row.intervals_id),
      huawei_channels:db.prepare('SELECT channel,count(*) samples FROM huawei_track_points WHERE workout=? GROUP BY channel').all(row.id)};
  });

tool('workout_stream','读取某一运动的逐点信号，如 Intervals 的 heartrate、distance 或 velocity_smooth。时间为相对起点的秒数。华为使用原始通道名和原始时间。stride 指定按样本序号的抽样间隔。',
  {id:activityId,source:z.enum(['intervals','huawei']).default('intervals'),channel:z.string().min(1).max(80),
   stride:z.number().int().min(1).max(10000).default(1),offset:page.offset,limit:z.number().int().min(1).max(500).default(100)},(db,a)=>{
    const row=activity(db,a.id);
    if(a.source==='huawei') {
      const result=db.prepare(`SELECT line_number,native_index,native_time,value,latitude,longitude,altitude,extra_json FROM
        (SELECT *,row_number() OVER(ORDER BY line_number)-1 ix FROM huawei_track_points WHERE workout=? AND channel=?)
        WHERE ix>=? AND (ix-?)%?=0 ORDER BY ix LIMIT ?`).all(a.id,a.channel,a.offset,a.offset,a.stride,a.limit+1);
      return {channel:a.channel,rows:result.slice(0,a.limit),next_offset:result.length>a.limit?a.offset+a.limit*a.stride:null};
    }
    if(!row.intervals_id) throw Error('Workout only has Huawei native data; pass source="huawei".');
    const stream=db.prepare('SELECT stream_json FROM intervals_streams WHERE activity=? AND name=?').get(row.intervals_id,a.channel);
    if(!stream) throw Error('Channel not found. get_workout lists the available channels.');
    const series=JSON.parse(stream.stream_json);
    const timeline=db.prepare("SELECT stream_json FROM intervals_streams WHERE activity=? AND name='time'").get(row.intervals_id);
    const times=timeline?JSON.parse(timeline.stream_json).data:[];
    const values=series.data??[], second=series.data2??[];
    const rows=[];let i=a.offset;
    for(;i<values.length && rows.length<a.limit;i+=a.stride) {
      const point={index:i,time_s:times?.[i]??null,value:values[i]};
      if(second.length) point.value2=second[i]??null;
      rows.push(point);
    }
    return {channel:a.channel,total_samples:values.length,rows,next_offset:i<values.length?i:null};
  });

tool('daily_health','按上海日期对齐的训练和恢复。可选择指标。心率单位 bpm，HRV 单位毫秒，睡眠单位分钟。null 表示缺测，两个平台的指标分别保留。',
  {...period,metrics:z.array(z.enum(metrics)).min(1).max(metrics.length).optional(),...page},(db,a)=>{
    const fields=[...new Set(a.metrics??metrics)];
    return paged(db.prepare(`SELECT day,${fields.join(',')} FROM daily WHERE day BETWEEN ? AND ? ORDER BY day LIMIT ? OFFSET ?`)
      .all(a.from,a.to,a.limit+1,a.offset),a.offset,a.limit);
  });

function stats(arr) {
  if (!arr.length) return {mean:null,sd:null};
  const mean=arr.reduce((s,x)=>s+x,0)/arr.length;
  const variance=arr.reduce((s,x)=>s+(x-mean)**2,0)/arr.length;
  return {mean,sd:Math.sqrt(variance)};
}
const clamp=(lo,hi,v)=>Math.max(lo,Math.min(hi,v));

function computeReadiness(db,dateOpt,historyDays=14) {
  const maxDbDay=db.prepare('SELECT max(day) d FROM daily WHERE coalesce(huawei_sleep_min,huawei_rest_hr,icu_ctl,run_km) IS NOT NULL').get()?.d;
  if(!maxDbDay) throw Error('No daily records available.');
  const target=(dateOpt && dateOpt<=maxDbDay)?dateOpt:maxDbDay;
  const lookback=historyDays+35;
  const rows=db.prepare(`
      SELECT d.day,d.run_km,d.workout_km,
             d.huawei_sleep_hrv_ms hw_hrv,d.icu_hrv_ms icu_hrv,
             d.huawei_rest_hr hw_rhr,d.icu_rest_hr icu_rhr,
             d.huawei_sleep_hr sleep_hr,
             coalesce(d.huawei_sleep_min,d.icu_sleep_min) sleep_min,
             d.huawei_sleep_score sleep_score,
             d.huawei_deep_sleep_min deep_min,
             d.huawei_rem_sleep_min rem_min,
             d.huawei_stress stress,
             d.icu_ctl ctl,d.icu_atl atl,d.huawei_run_level run_level,d.huawei_vo2max vo2max,
             coalesce((SELECT sum(w.training_load) FROM workouts w WHERE w.day=d.day),0) day_load,
             (SELECT group_concat(coalesce(s.workout_type,w.sport),',') FROM workouts w LEFT JOIN workout_structure s ON s.workout=w.id WHERE w.day=d.day) types
      FROM daily d
      WHERE d.day BETWEEN date(?,'-'||?||' days') AND ?
      ORDER BY d.day
    `).all(target,lookback,target);
  if(!rows.length) throw Error('No records found up to target date.');

    let ewmaCtl=rows[0].ctl??20, ewmaAtl=rows[0].atl??20;
    const kCtl=1-Math.exp(-1/42), kAtl=1-Math.exp(-1/7);
    const computed=rows.map((r,i)=>{
      const preCtl=ewmaCtl, preAtl=ewmaAtl;
      ewmaCtl=r.ctl??(ewmaCtl+(r.day_load-ewmaCtl)*kCtl);
      ewmaAtl=r.atl??(ewmaAtl+(r.day_load-ewmaAtl)*kAtl);
      const ctl=ewmaCtl, atl=ewmaAtl, tsb=ctl-atl, acwr=ctl>3?atl/ctl:null;
      const preTsb=i>0?(rows[i-1].ctl!=null && rows[i-1].atl!=null?rows[i-1].ctl-rows[i-1].atl:preCtl-preAtl):tsb;
      const preAcwr=i>0?(rows[i-1].ctl>3?rows[i-1].atl/rows[i-1].ctl:acwr):acwr;

      // Isolate within-sensor 28-day baselines (Huawei vs legacy device) to prevent cross-device jump bias
      const useHwHrv=r.hw_hrv>0, hrv=useHwHrv?r.hw_hrv:r.icu_hrv;
      const useHwRhr=r.hw_rhr>0, rhr=useHwRhr?r.hw_rhr:r.icu_rhr;
      const win28=rows.slice(Math.max(0,i-28),i);
      const hrvHist=win28.map(x=>useHwHrv?x.hw_hrv:x.icu_hrv).filter(v=>v>0).map(v=>Math.log(v));
      const rhrHist=win28.map(x=>useHwRhr?x.hw_rhr:x.icu_rhr).filter(v=>v>0);
      const {mean:lnMean,sd:lnSdRaw}=stats(hrvHist);
      const {mean:rhrMean}=stats(rhrHist);
      const lnSd=lnSdRaw?Math.max(lnSdRaw,0.06):null;

      const zHrv=(hrv>0 && lnMean!=null && hrvHist.length>=5)?(Math.log(hrv)-lnMean)/lnSd:null;
      const hrvScore=zHrv!=null?clamp(20,100,78+18*zHrv):(hrv>0?75:null);

      const deltaRhr=(rhr>0 && rhrMean!=null && rhrHist.length>=5)?(rhr-rhrMean):null;
      const rhrScore=deltaRhr!=null?clamp(20,100,82-8.5*deltaRhr):(rhr>0?75:null);

      // Plateau-saturated sleep curve (avoids rewarding fatigue-induced oversleep >7h15m; rewards deep>=85m & penalizes debt)
      let sleepComp=null;
      if(r.sleep_min>0 || r.sleep_score>0) {
        const durScore=r.sleep_min>0?(r.sleep_min>=435?86:clamp(25,86,86-(435-r.sleep_min)*0.45)):(r.sleep_score??75);
        const deepBonus=r.deep_min>0?(r.deep_min>=85?6:(r.deep_min<65?-4:0)):0;
        const prev3=rows.slice(Math.max(0,i-2),i+1).filter(x=>x.sleep_min>0).map(x=>x.sleep_min);
        const avg3=prev3.length?stats(prev3).mean:435;
        const debtPenalty=avg3<400?clamp(0,12,(400-avg3)*0.16):0;
        const stressAdj=r.stress>0?(r.stress<=24?3:r.stress>=30?-5:0):0;
        sleepComp=clamp(20,100,durScore+deepBonus-debtPenalty+stressAdj);
      }

      // Strictly causal pre-workout load freshness (uses prior day's CTL/ATL so same-day workout doesn't leak)
      let loadComp=86;
      if(preAcwr!=null) {
        if(preAcwr>1.35) loadComp-=clamp(14,35,(preAcwr-1.30)*120);
        else if(preAcwr>1.22) loadComp-=clamp(4,14,(preAcwr-1.20)*65);
        else if(preAcwr<0.75) loadComp-=6;
      }
      if(preTsb<-7) loadComp-=clamp(4,16,(-7-preTsb)*2.0);
      const isQuality=x=>/(race|time_trial_or_fast_tempo|interval|tempo|lsd)/.test(x.types||'') || x.day_load>=65 || x.run_km>=15;
      let daysSinceHard=null;
      for(let j=i-1;j>=0;j--) {
        if(isQuality(rows[j])) {daysSinceHard=i-j;break;}
      }
      if(daysSinceHard===1) loadComp-=14;
      loadComp=clamp(25,98,loadComp);

      // Empirically calibrated personal weights: 45% HRV + 25% RHR + 20% Pre-Load + 10% Sleep-Guard
      const parts=[
        hrvScore!=null?{k:'hrv',v:hrvScore,w:0.45}:null,
        rhrScore!=null?{k:'rhr',v:rhrScore,w:0.25}:null,
        {k:'load',v:loadComp,w:0.20},
        sleepComp!=null?{k:'sleep',v:sleepComp,w:0.10}:null
      ].filter(Boolean);
      const wSum=parts.reduce((s,p)=>s+p.w,0);
      const readiness=Math.round(parts.reduce((s,p)=>s+p.v*p.w,0)/wSum);

      const win7=rows.slice(Math.max(0,i-6),i+1);
      const loads7=win7.map(x=>x.day_load);
      const {mean:lMean,sd:lSd}=stats(loads7);
      const monotony=(lSd && lSd>1)?round2(lMean/lSd):null;
      const load7d=Math.round(loads7.reduce((s,x)=>s+x,0));
      const runKm7d=round2(win7.reduce((s,x)=>s+(x.run_km||0),0));
      const ctl7Ago=i>=7?(rows[i-7].ctl??ctl):ctl;
      const ramp7d=round2(ctl-ctl7Ago);

      const trainedToday=(r.run_km??0)>=2 || r.day_load>=20;
      let tier,headline,session,cap;
      if(trainedToday) {
        tier=readiness>=75?'trained_today_good':'trained_today_fatigued';
        headline=`当日已完成训练（跑量 ${round2(r.run_km||0)}km，负荷 ${Math.round(r.day_load)}），跑前就绪度 ${readiness} 分`;
        session='今日无需再加练；注意补水补碳水，争取今晚深睡 >= 85 分钟以消化刺激';
        cap='晚间仅适合拉伸或散步放松';
      } else if(readiness<60 || (zHrv!=null && zHrv<-1.0) || (deltaRhr!=null && deltaRhr>=2.5) || (preAcwr!=null && preAcwr>1.35)) {
        tier='recover';
        headline='疲劳或自主神经抑制预警：建议休息或纯恢复慢跑';
        session='全休 / 散步拉伸，或不超过 5–6km 极轻松慢跑';
        cap="配速 5'40\"–6'10\"/km，心率严格 < 142 bpm";
      } else if(daysSinceHard===1) {
        tier=readiness>=78?'ready_easy_after_hard':'caution';
        headline=readiness>=78?'心肺与睡眠恢复极佳，但昨日刚完成大负荷课，今日宜主动恢复过渡':'昨日大负荷后恢复中，今日控制强度做纯有氧';
        session='休息，或 8–10km 纯有氧轻松跑（把间歇/阈值质量课留给明天或后天）';
        cap="配速 5'20\"–5'40\"/km，心率 < 148 bpm";
      } else if(readiness>=78 && (acwr==null || acwr<=1.28)) {
        tier='prime';
        headline='巅峰准备度：自主神经与肌体新鲜度双绿灯，适合安排本周核心质量课';
        session="可安排 3×2km 阈值巡航 (@ 4'06\"–4'12\"/km)、6×1000m 间歇 (@ 3'50\"–3'55\"/km) 或 18–20km 渐进长距离";
        cap="质量段心率可推至 166–182 bpm；热身冷身 < 148 bpm";
      } else {
        tier='steady_aerobic';
        headline='状态平稳：适合常规有氧建设与步频神经唤醒';
        session="8–12km 轻松有氧跑，若腿部轻快可在尾段加 5×200m @ 3'15\"–3'25\"/km 快步冲刺";
        cap="有氧段配速 5'15\"–5'35\"/km，心率 < 150 bpm";
      }

      return {
        day:r.day,
        readiness_score:readiness,
        tier,
        components:{
          hrv_score:hrvScore!=null?Math.round(hrvScore):null,
          rhr_score:rhrScore!=null?Math.round(rhrScore):null,
          sleep_score:sleepComp!=null?Math.round(sleepComp):null,
          load_score:Math.round(loadComp)
        },
        physiology:{
          hrv_ms:hrv,
          hrv_baseline_28d_ms:lnMean!=null?round2(Math.exp(lnMean)):null,
          hrv_z_score:zHrv!=null?round2(zHrv):null,
          rest_hr_bpm:rhr,
          rest_hr_baseline_28d_bpm:rhrMean!=null?round2(rhrMean):null,
          rest_hr_delta_bpm:deltaRhr!=null?round2(deltaRhr):null,
          sleep_min:r.sleep_min,
          huawei_sleep_score:r.sleep_score,
          deep_sleep_min:r.deep_min,
          rem_sleep_min:r.rem_min,
          stress:r.stress
        },
        load_metrics:{
          chronic_load_ctl:round2(ctl),
          acute_load_atl:round2(atl),
          form_tsb:round2(tsb),
          acwr:acwr!=null?round2(acwr):null,
          pre_workout_tsb:round2(preTsb),
          pre_workout_acwr:preAcwr!=null?round2(preAcwr):null,
          acwr_zone:acwr==null?'unknown':acwr<0.8?'undertraining_or_taper':acwr<=1.25?'optimal_sweet_spot':acwr<=1.35?'high_caution':'spike_risk',
          ctl_ramp_7d:ramp7d,
          load_7d:load7d,
          run_km_7d:runKm7d,
          monotony_7d:monotony,
          days_since_hard_session:daysSinceHard
        },
        guidance:{headline,recommended_session:session,intensity_cap:cap}
      };
    });

    const latest=computed[computed.length-1];
    const history=computed.slice(-historyDays).map(x=>({
      day:x.day,readiness_score:x.readiness_score,tier:x.tier,
      ctl:x.load_metrics.chronic_load_ctl,atl:x.load_metrics.acute_load_atl,
      tsb:x.load_metrics.form_tsb,acwr:x.load_metrics.acwr,
      hrv_ms:x.physiology.hrv_ms,rest_hr_bpm:x.physiology.rest_hr_bpm,sleep_min:x.physiology.sleep_min
    }));
    return {target_date:latest.day,current:latest,history};
}

tool('training_readiness','综合个人28天实证校准基线（45%睡眠HRV对数Z分数、25%静息心率偏移、20%跑前负荷新鲜度、10%深睡与欠睡底线）与长期体能CTL/短期疲劳ATL/状态TSB/急慢比ACWR，计算0-100身体准备度评分并给出当日课型与配速上限。',
  {date:date.optional(),history_days:z.number().int().min(1).max(90).default(14)},(db,a)=>computeReadiness(db,a.date,a.history_days));

function addDays(iso,delta) {
  const [y,m,d]=iso.split('-').map(Number);
  return new Date(Date.UTC(y,m-1,d+delta)).toISOString().slice(0,10);
}
function daysBetween(fromIso,toIso) {
  const out=[];
  for(let cur=fromIso;cur<=toIso;cur=addDays(cur,1)) out.push(cur);
  return out;
}
function loadPlan() {
  if(!fs.existsSync(planFile)) throw Error('Training plan file not found at '+planFile);
  return JSON.parse(fs.readFileSync(planFile,'utf8'));
}
function savePlan(plan) {
  const tmp=planFile+'.tmp-'+process.pid;
  fs.writeFileSync(tmp,JSON.stringify(plan,null,2)+'\n','utf8');
  fs.renameSync(tmp,planFile);
}

function evaluatePlan(db,dateOpt,includeAllWeeks=false) {
  const plan=loadPlan();
  const today=dateOpt??new Date().toLocaleDateString('sv-SE',{timeZone:'Asia/Shanghai'});
  const overview={
    plan_name:plan.name, goal:plan.goal, pace_zones:plan.pace_zones, evaluation_date:today,
    start_date:plan.start_date??plan.weeks[0]?.from,
    end_date:plan.end_date??plan.weeks.at(-1)?.to
  };
  if(includeAllWeeks) {
    overview.roadmap_12_weeks=plan.weeks.map(w=>({
      week:w.week,from:w.from,to:w.to,phase:w.phase,is_cutback:w.is_cutback,target_km:w.target_km,
      key_quality:w.pool[0]?.title,key_long:w.pool[1]?.title
    }));
  }
  const activeWeek=plan.weeks.find(w=>today>=w.from && today<=w.to);
  if(!activeWeek) {
    let status='no_active_week';
    if(today<overview.start_date) status='not_started';
    else if(today>overview.end_date) status='ended';
    return {...overview,plan_status:status,active_week:null,readiness_snapshot:null,today_dispatch:null};
  }

  const rCur=computeReadiness(db,today,7).current;
  const weekOverride=plan.week_overrides?.[String(activeWeek.week)]??null;

  // Completed runs this week up to today
  const weekRuns=db.prepare(`
    SELECT w.id,w.day,w.distance_m,w.moving_s,w.avg_hr,w.training_load,s.workout_type,s.structure_summary,s.fast_km
    FROM workouts w LEFT JOIN workout_structure s ON s.workout=w.id
    WHERE w.sport IN ('Run','TrailRun','VirtualRun') AND w.day BETWEEN ? AND ?
    ORDER BY w.day,w.local_start,w.id
  `).all(activeWeek.from,today);

  // Previous 7-day block execution check for cross-week auto-scaling
  const prevStart=addDays(activeWeek.from,-7), prevEnd=addDays(activeWeek.from,-1);
  const prevKm=db.prepare(`SELECT coalesce(sum(distance_m)/1000.0,0) km FROM workouts
    WHERE sport IN ('Run','TrailRun','VirtualRun') AND day BETWEEN ? AND ?`).get(prevStart,prevEnd).km;
  const acwr=rCur.load_metrics.pre_workout_acwr??rCur.load_metrics.acwr??1.0;

  let volumeScale=1.0, scaleReason='正常进阶节奏';
  if(weekOverride?.mode==='light' || weekOverride?.mode==='travel') {
    volumeScale=0.75;
    scaleReason=`本周已设为${weekOverride.mode==='travel'?'出差/忙碌保底':'主动减量'}模式（自动缩减25%容量并豁免非核心课）`;
  } else if(prevKm>0 && prevKm<22 && !activeWeek.is_cutback) {
    volumeScale=0.85;
    scaleReason=`上周实际跑量较低（${round2(prevKm)}km），本周自动下调 15% 单次长距离防急慢比陡增`;
  } else if(acwr>1.28) {
    volumeScale=0.85;
    scaleReason=`当前急慢负荷比偏高（ACWR ${acwr}），自动压缩 15% 负荷保护恢复`;
  }

  // Match completed runs to weekly session pool slots
  const pool=activeWeek.pool.map(s=>({
    ...s,
    scaled_km:Math.max(6,Math.round(s.km*volumeScale)),
    status:'pending',
    matched_workout:null,
    adaptation_note:null
  }));
  const pendingSlot=kind=>pool.find(slot=>slot.status==='pending' && slot.kind===kind);
  for(const run of weekRuns) {
    const km=run.distance_m/1000;
    const isQuality=['race','time_trial_or_fast_tempo','interval','tempo'].includes(run.workout_type);
    const isLong=run.workout_type==='lsd' || km>=(isQuality?15:14.5);
    const slot=(isQuality && pendingSlot('quality'))
      || (isLong && pendingSlot('long'))
      || (run.workout_type==='easy_with_strides' && pendingSlot('strides'))
      || pendingSlot('easy') || pendingSlot('strides') || pendingSlot('optional_easy');
    if(!slot) continue;
    slot.status='completed';
    slot.matched_workout={id:run.id,day:run.day,km:round2(km),type:run.workout_type,summary:run.structure_summary};
  }

  // Remaining runnable days in active week (from today through Sunday, excluding busy_dates)
  const remDates=today<=activeWeek.to?daysBetween(today,activeWeek.to):[];
  const busyInRem=remDates.filter(d=>plan.busy_dates?.[d]);
  const runnableDates=remDates.filter(d=>!plan.busy_dates?.[d]);
  const remDays=runnableDates.length;
  const maxRunsCap=weekOverride?.max_runs??null;
  const completedCount=pool.filter(s=>s.status==='completed').length;
  const allowedMoreRuns=maxRunsCap!=null?Math.max(0,maxRunsCap-completedCount):remDays;

  // Dynamic Re-balancer when days were missed / busy:
  // Rule 1: Optional E3 is dropped if ACWR > 1.22, light/travel week, or runnable days < pending all slots
  const opt=pool.find(s=>s.status==='pending' && s.kind==='optional_easy');
  const pendingCore=()=>pool.filter(s=>s.status==='pending' && s.priority<=2);
  if(opt && (volumeScale<1.0 || acwr>1.22 || allowedMoreRuns<=pendingCore().length)) {
    opt.status='skipped_auto';
    opt.adaptation_note='因剩余可跑天数或负荷保护自动豁免可选加餐跑';
  }
  // Rule 2: 48h hard-session spacing! Q1 and L1 cannot be crammed into <=2 consecutive days
  const qPending=pool.find(s=>s.status==='pending' && s.kind==='quality');
  const lPending=pool.find(s=>s.status==='pending' && s.kind==='long');
  if(qPending && lPending && (remDates.length<=2 || allowedMoreRuns<=1)) {
    lPending.status='merged_auto';
    lPending.adaptation_note='本周仅剩 <=2 天无法同时排开质量课与长距离（防背靠背受伤），已自动豁免独立长距离，保留 Q1 核心刺激';
  }
  // Rule 3: Drop lower-priority easy slots if runnable days < remaining pending core slots
  for(const kind of ['easy','strides','long']) {
    if(pendingCore().length<=allowedMoreRuns) break;
    const candidate=pool.find(s=>s.status==='pending' && s.kind===kind);
    if(candidate) {
      candidate.status='dropped_due_to_schedule';
      candidate.adaptation_note=`因本周日程受限（剩余可跑 ${allowedMoreRuns} 次），按优先级自动精简该课次，不补课不堆量`;
    }
  }

  // Today's Live Dispatcher
  const ranToday=weekRuns.filter(w=>w.day===today);
  const busyReason=plan.busy_dates?.[today]??null;
  const isTodayExact=today===rCur.day;
  const rScore=rCur.readiness_score;
  const hardYesterday=isTodayExact?(rCur.load_metrics.days_since_hard_session===1):false;
  const redFlag=isTodayExact && (rScore<60 || (rCur.physiology.hrv_z_score!=null && rCur.physiology.hrv_z_score<-1.0) || (rCur.physiology.rest_hr_delta_bpm!=null && rCur.physiology.rest_hr_delta_bpm>=2.5));

  const activePending=pool.filter(s=>s.status==='pending');
  let todayAction;
  if(ranToday.length) {
    todayAction={action:'done_today',slot:null,headline:`今日已完成跑步（${ranToday.map(x=>round2(x.distance_m/1000)+'km').join('+')}），课次池已自动核销`,detail:'好好补水与睡眠，系统将在明早根据最新 HRV 更新下一课调度。'};
  } else if(busyReason) {
    todayAction={action:'busy_rest',slot:null,headline:`今日已标记有事免练（${busyReason}）`,detail:`无需焦虑或熬夜补跑！本周剩余 ${remDays} 个可跑日，未完成的核心课已自动顺延重排。`};
  } else if(!activePending.length) {
    todayAction={action:'week_complete',slot:null,headline:'本周目标课次已全部圆满完成！',detail:'今日安心休息或轻松散步拉伸即可。'};
  } else if(redFlag) {
    const ez=activePending.find(s=>s.priority>=2);
    todayAction={action:'recovery_override',slot:ez?.slot??null,headline:`身体准备度红灯（${rScore}分）：自动锁死高强度课`,detail:'建议今日直接全休（把今天当休息日，课次顺延）；若很想动仅限 5–6km 极慢跑 (<142 bpm)。'};
  } else if(hardYesterday) {
    const ez=activePending.find(s=>s.kind==='easy') || activePending.find(s=>s.kind==='strides');
    const spareDays=remDays-activePending.filter(s=>s.priority<=2).length;
    todayAction={
      action:spareDays>=1?'rest_or_easy':'easy_transition',
      slot:ez?.slot??null,
      headline:`昨日刚完成大负荷课（今日准备度 ${rScore}分）：48h 肌腱保护生效，暂缓 Q1/L1`,
      detail:spareDays>=1
        ?`本周剩余 ${remDays} 天只需完成 ${activePending.filter(s=>s.priority<=2).length} 堂核心课，时间充裕！今天推荐【休息】或先跑 ${ez?ez.slot+'（'+ez.title+'）':'8km纯有氧'}，明天满血解锁 Q1 质量课。`
        :`建议今天执行 ${ez?ez.slot+'（'+ez.title+'）':'8km纯有氧 (<148 bpm)'} 做主动恢复过渡。`
    };
  } else if(rScore>=75 && activePending.some(s=>s.kind==='quality')) {
    const q=activePending.find(s=>s.kind==='quality');
    todayAction={action:'execute_quality',slot:q.slot,headline:`准备度绿灯（${rScore}分）：推荐今日拿下本周核心质量课 ${q.slot}`,detail:`${q.title}（约 ${q.scaled_km}km）—— ${q.detail}`};
  } else if(rScore>=75 && activePending.some(s=>s.kind==='long') && (new Date(today+'T00:00:00Z').getUTCDay()===0 || new Date(today+'T00:00:00Z').getUTCDay()===6 || remDays<=2)) {
    const l=activePending.find(s=>s.kind==='long');
    todayAction={action:'execute_long',slot:l.slot,headline:`周末/长距离窗口开启（准备度 ${rScore}分）：推荐执行 ${l.slot}`,detail:`${l.title}（自适应里程 ${l.scaled_km}km）—— ${l.detail}`};
  } else {
    const pick=activePending.find(s=>s.kind==='strides' && rScore>=70) || activePending.find(s=>s.priority>=2) || activePending[0];
    todayAction={action:'execute_aerobic',slot:pick.slot,headline:`推荐今日执行 ${pick.slot}：${pick.title}`,detail:`目标约 ${pick.scaled_km}km —— ${pick.detail}`};
  }

  return {
    ...overview,
    plan_status:'active',
    readiness_snapshot:{
      date:rCur.day,score:rCur.readiness_score,tier:rCur.tier,
      ctl:rCur.load_metrics.chronic_load_ctl,atl:rCur.load_metrics.acute_load_atl,
      tsb:rCur.load_metrics.form_tsb,acwr:rCur.load_metrics.acwr
    },
    active_week:{
      week:activeWeek.week,from:activeWeek.from,to:activeWeek.to,phase:activeWeek.phase,is_cutback:activeWeek.is_cutback,
      target_km:activeWeek.target_km,completed_km:round2(weekRuns.reduce((s,x)=>s+x.distance_m/1000,0)),
      prev_week_km:round2(prevKm),volume_scale:volumeScale,scale_reason:scaleReason,
      remaining_runnable_days:remDays,busy_dates_this_week:busyInRem.map(d=>({date:d,reason:plan.busy_dates[d]})),
      pool
    },
    today_dispatch:todayAction
  };
}

tool('training_plan','查询12周冬训计划。日期默认上海今天，每次实跑最多抵一堂课，本周进度统计至查询日（含当天）。结合身体准备度、负荷和可跑天数安排剩余课次。查询日处于训练周外时，plan_status 表明计划未开始、已结束或本周无排期，active_week 和 today_dispatch 为空。',
  {date:date.optional(),include_roadmap:z.boolean().default(false)},(db,a)=>evaluatePlan(db,a.date,a.include_roadmap));

tool('update_training_plan','动态记录日常变动并自动重算训练计划：支持标记某天有事没空练（add_busy_dates）、取消请假（remove_busy_dates）、设置某周出差/减量模式（week_override）或登记春季目标半马比赛日期（set_race_date）。仅更新 training-plan.json，不修改健康数据库。',
  {
    add_busy_dates:z.array(date).max(14).optional(),
    busy_reason:z.string().max(120).default('临时有事免练'),
    remove_busy_dates:z.array(date).max(14).optional(),
    week_override:z.object({
      week:z.number().int().min(1).max(20),
      mode:z.enum(['normal','light','travel']),
      max_runs:z.number().int().min(1).max(6).optional(),
      note:z.string().max(200).optional()
    }).optional(),
    set_race_date:date.nullable().optional(),
    note:z.string().max(240).optional()
  },(db,a)=>{
    const plan=loadPlan();
    plan.busy_dates=plan.busy_dates||{};
    plan.week_overrides=plan.week_overrides||{};
    plan.notes=plan.notes||[];
    for(const d of (a.add_busy_dates||[])) plan.busy_dates[d]=a.busy_reason;
    for(const d of (a.remove_busy_dates||[])) delete plan.busy_dates[d];
    if(a.week_override) {
      if(a.week_override.mode==='normal' && a.week_override.max_runs==null) delete plan.week_overrides[String(a.week_override.week)];
      else plan.week_overrides[String(a.week_override.week)]=a.week_override;
    }
    if(a.set_race_date!==undefined) plan.goal.race_date=a.set_race_date;
    if(a.note) plan.notes.push({at:new Date().toISOString(),note:a.note});
    savePlan(plan);
    return {updated:true,recalculated:evaluatePlan(db,undefined,false)};
  },{readOnlyHint:false,destructiveHint:false,idempotentHint:true,openWorldHint:false});

function round2(v) { return Math.round(v*100)/100; }

tool('list_health_series','发现底层华为健康明细、日统计、报告以及 Intervals 日健康记录。使用返回的 series 查询 health_records。',{},db=>{
  const labels=new Map();
  for(const t of db.prepare('SELECT cloud_type,name FROM huawei_types ORDER BY type_id').all()) {
    const key='type/'+t.cloud_type; const items=labels.get(key)??[];items.push(t.name);labels.set(key,items);
  }
  const native=db.prepare('SELECT series,count(*) records,min(day) first_day,max(day) last_day FROM live_huawei_records GROUP BY series')
    .all().map(r=>({...r,labels:labels.get(r.series)??[]}));
  const daily=db.prepare("SELECT 'daily/'||series series,count(*) records,min(day) first_day,max(day) last_day FROM huawei_day_rows GROUP BY series").all();
  const reports=db.prepare("SELECT 'report/'||kind series,count(*) records,min(reported_day) first_day,max(reported_day) last_day FROM huawei_reports GROUP BY kind").all();
  return [...native,...daily,...reports,db.prepare("SELECT 'intervals/wellness' series,count(*) records,min(day) first_day,max(day) last_day FROM live_intervals_wellness").get()];
});

tool('health_records','分页读取指定健康数据系列。华为测量和睡眠点包含 samplePoints，原始 ECG 等大型厂商字段可按记录 ID 使用 native_record_text 读取。报告包含云端标记为无日期的版本。',
  {series:z.string().min(1).max(100),from:date.optional(),to:date.optional(),offset:page.offset,
   limit:z.number().int().min(1).max(40).default(10)},(db,a)=>{
    const lo=a.from??'0001-01-01',hi=a.to??'9999-12-31',args=[a.series,lo,hi,a.limit+1,a.offset];
    let sql;
    if(a.series==='intervals/wellness') {
      sql="SELECT day record_key,day,row_json payload FROM live_intervals_wellness WHERE ?='intervals/wellness' AND day BETWEEN ? AND ? ORDER BY day";
    } else if(a.series.startsWith('daily/')) {
      sql="SELECT rowid record_key,day,row_json payload FROM huawei_day_rows WHERE series=substr(?,7) AND day BETWEEN ? AND ? ORDER BY day,rowid";
    } else if(a.series.startsWith('report/')) {
      sql="SELECT id record_key,reported_day day,report_json payload FROM huawei_reports WHERE kind=substr(?,8) AND (reported_day IS NULL OR reported_day BETWEEN ? AND ?) ORDER BY reported_day,id";
    } else {
      sql=`SELECT id record_key,day,json_remove(record_json,'$.attribute','$.detailData') payload FROM live_huawei_records
        WHERE series=? AND (day BETWEEN ? AND ? OR day IS NULL) ORDER BY day,start_ms,id`;
    }
    const rows=db.prepare(sql+' LIMIT ? OFFSET ?').all(...args);
    const result=paged(rows,a.offset,a.limit);
    result.rows=result.rows.map(x=>({record_key:x.record_key,day:x.day,record:preview(JSON.parse(x.payload))}));
    return result;
  });

tool('native_record_text','按字符分段读取一条华为原生明细的原文 JSON，保留大整数和厂商格式。record_key 来自原生系列的 health_records。',
  {record_key:z.number().int().positive(),offset:page.offset,length:z.number().int().min(1).max(8192).default(2048)},(db,a)=>{
    const r=db.prepare('SELECT series,day,length(record_json) characters,substr(record_json,?,?) text FROM live_huawei_records WHERE id=?')
      .get(a.offset+1,a.length,a.record_key);
    if(!r) throw Error('Native record not found.');
    return {...r,next_offset:a.offset+a.length<r.characters?a.offset+a.length:null};
  });

await server.connect(new StdioServerTransport());
