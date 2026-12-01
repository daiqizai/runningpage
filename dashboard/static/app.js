/* Runner OS Frontend Controller & HiDPI Telemetry Charts */
const STATE = {
  isStatic: false,
  staticMaster: null,
  staticWorkoutsAll: null,
  staticSleepIndex: null,
  selectedDate: null,
  historyDays: 90,
  pmcStyle: 'garmin',
  activeTab: 'overview',
  overview: null,
  sleep: null,
  selectedPpgIdx: 0,
  workoutsData: null,
  selectedWorkoutId: null,
  workoutDetail: null,
  insights: null,
  efMode: 'pace',
  heatmapYear: '2026',
};

const TIER_META = {
  prime: { text: '巅峰绿灯 · Prime', cls: 'pill-emerald', color: '#10b981' },
  steady_aerobic: { text: '有氧稳态 · Steady', cls: 'pill-primary', color: '#38bdf8' },
  ready_easy_after_hard: { text: '负荷吸收过渡 · Easy', cls: 'pill-primary', color: '#38bdf8' },
  trained_today_good: { text: '今日已练 · 状态良好', cls: 'pill-emerald', color: '#10b981' },
  trained_today_fatigued: { text: '今日已练 · 注意恢复', cls: 'pill-amber', color: '#f59e0b' },
  caution: { text: '谨慎控制 · Caution', cls: 'pill-amber', color: '#f59e0b' },
  recover: { text: '疲劳休整 · Recover', cls: 'pill-rose', color: '#f43f5e' },
};

const TYPE_BADGE = {
  interval: ['间歇', 'pill-rose'],
  tempo: ['阈值', 'pill-amber'],
  time_trial_or_fast_tempo: ['竞速/测试', 'pill-rose'],
  race: ['比赛', 'pill-rose'],
  lsd: ['长距离', 'pill-primary'],
  steady_mp: ['稳态M配', 'pill-amber'],
  easy_with_strides: ['慢跑+冲刺', 'pill-emerald'],
  easy: ['轻松跑', 'pill-emerald'],
};

function cssVar(name, fb) {
  const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  return v || fb;
}

function fmtPace(sec) {
  if (!sec || sec <= 0 || !isFinite(sec)) return '--';
  let m = Math.floor(sec / 60);
  let s = Math.round(sec % 60);
  if (s === 60) { m += 1; s = 0; }
  return `${m}'${String(s).padStart(2, '0')}"`;
}

function fmtMinHm(mins) {
  if (!mins && mins !== 0) return '--';
  const h = Math.floor(mins / 60);
  const m = Math.round(mins % 60);
  return h > 0 ? `${h}h${String(m).padStart(2, '0')}m` : `${m}m`;
}

function showToast(msg, ms = 3200) {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.style.display = 'block';
  clearTimeout(el._timer);
  el._timer = setTimeout(() => { el.style.display = 'none'; }, ms);
}

function showTooltip(ev, html) {
  const tt = document.getElementById('tooltip');
  tt.innerHTML = html;
  tt.style.display = 'block';
  const pad = 14;
  let x = ev.clientX + pad;
  let y = ev.clientY + pad;
  const rect = tt.getBoundingClientRect();
  if (x + rect.width > window.innerWidth - 10) x = ev.clientX - rect.width - pad;
  if (y + rect.height > window.innerHeight - 10) y = ev.clientY - rect.height - pad;
  tt.style.left = `${Math.max(8, x)}px`;
  tt.style.top = `${Math.max(8, y)}px`;
}

function hideTooltip() {
  document.getElementById('tooltip').style.display = 'none';
}

function setupCanvas(id, heightPx) {
  const canvas = document.getElementById(id);
  if (!canvas) return null;
  const dpr = window.devicePixelRatio || 1;
  const w = Math.max(300, canvas.parentElement.clientWidth || 600);
  const h = heightPx;
  canvas.style.height = `${h}px`;
  canvas.width = Math.round(w * dpr);
  canvas.height = Math.round(h * dpr);
  const ctx = canvas.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);
  return { canvas, ctx, w, h };
}

function toggleTheme() {
  const isLight = document.documentElement.classList.toggle('light');
  localStorage.setItem('runner_theme', isLight ? 'light' : 'dark');
  document.getElementById('theme-btn').textContent = isLight ? '🌙' : '☀️';
  redrawActiveCharts();
}

function switchTab(tab) {
  STATE.activeTab = tab;
  document.querySelectorAll('.nav-tab').forEach(b => b.classList.toggle('active', b.dataset.tab === tab));
  document.querySelectorAll('.tab-panel').forEach(p => p.classList.toggle('active', p.id === `tab-${tab}`));
  if (tab === 'sleep') {
    if (!STATE.sleep || STATE.sleep.selected_date !== STATE.selectedDate) {
      loadSleepDetail(STATE.selectedDate);
    } else {
      requestAnimationFrame(() => { drawSleepTrajectory(); drawSleepHCurve(); drawPpgStrip(); });
    }
  } else if (tab === 'workouts') {
    if (!STATE.workoutsData) loadWorkouts();
    else requestAnimationFrame(() => { drawWeeklyStack(); drawWorkoutStream(); });
  } else if (tab === 'insights') {
    if (!STATE.insights) loadInsights();
    else requestAnimationFrame(() => { drawEfChart(); renderHeatmap(); });
  } else if (tab === 'overview') {
    requestAnimationFrame(() => { drawPmcChart(); drawHrvChart(); });
  }
}

function redrawActiveCharts() {
  if (STATE.activeTab === 'overview' && STATE.overview) {
    drawPmcChart();
    drawHrvChart();
  } else if (STATE.activeTab === 'sleep' && STATE.sleep) {
    drawSleepTrajectory();
    drawSleepHCurve();
    drawPpgStrip();
  } else if (STATE.activeTab === 'workouts' && STATE.workoutsData) {
    drawWeeklyStack();
    drawWorkoutStream();
  } else if (STATE.activeTab === 'insights' && STATE.insights) {
    drawEfChart();
  }
}

async function fetchJson(url, opts) {
  const res = await fetch(url, opts);
  if (!res.ok) throw new Error(await res.text());
  return res.json();
}

/* ==================== OVERVIEW & PMC ==================== */
async function loadOverview(dateOpt = STATE.selectedDate) {
  let data;
  if (STATE.isStatic) {
    if (!STATE.staticMaster) {
      STATE.staticMaster = await fetchJson('./data/overview.json');
    }
    const master = STATE.staticMaster;
    const fullHist = master.readiness.history || [];
    let endIdx = fullHist.length - 1;
    if (dateOpt) {
      const found = fullHist.findIndex(x => x.day === dateOpt);
      if (found >= 0) endIdx = found;
    }
    const startIdx = Math.max(0, endIdx - STATE.historyDays + 1);
    const sliced = fullHist.slice(startIdx, endIdx + 1);
    const cur = sliced[sliced.length - 1] || master.readiness.current;
    data = {
      sync: master.sync,
      available_dates: master.available_dates,
      readiness: {
        target_date: cur.day,
        current: cur,
        history: sliced,
      },
      plan: master.plan,
    };
  } else {
    const q = new URLSearchParams({ days: String(STATE.historyDays) });
    if (dateOpt) q.set('date', dateOpt);
    data = await fetchJson(`./api/overview?${q}`);
  }
  STATE.overview = data;
  STATE.selectedDate = data.readiness.target_date;

  // Populate date selector
  const sel = document.getElementById('date-select');
  sel.innerHTML = data.available_dates.map(d => `<option value="${d}" ${d === STATE.selectedDate ? 'selected' : ''}>${d}</option>`).join('');

  // Topbar sync info
  const hwSrc = (data.sync.sources || []).find(s => s.source === 'huawei');
  const syncTime = hwSrc ? hwSrc.through.slice(0, 16).replace('T', ' ') : (data.sync.exported_at || '--');
  document.getElementById('sync-caption').textContent = STATE.isStatic
    ? `在线快照 · 同步至 ${syncTime}`
    : `本地实时 · 已同步至 ${syncTime}`;
  const c = data.sync.career || {};
  document.getElementById('career-caption').textContent = `生涯 ${c.total_runs || 0} 跑 · ${c.total_km || 0} km | 2026年 ${c.ytd_2026_km || 0} km | 半马PB ${c.half_marathon_pb || '--'}`;

  renderReadinessHero(data.readiness.current);
  renderOverviewRight(data.readiness.current, data.plan);
  renderPlanTab(data.plan);

  if (STATE.activeTab === 'overview') {
    requestAnimationFrame(() => { drawPmcChart(); drawHrvChart(); });
  }
}

function renderReadinessHero(cur) {
  const meta = TIER_META[cur.tier] || TIER_META.steady_aerobic;
  document.getElementById('rdy-date-sub').textContent = `评估日期：${cur.day} · 45% HRV + 25% RHR + 20% 跑前负荷 + 10% 睡眠`;
  const pill = document.getElementById('rdy-tier-pill');
  pill.className = `pill ${meta.cls}`;
  pill.textContent = meta.text;

  document.getElementById('rdy-score').textContent = cur.readiness_score;
  const arc = document.getElementById('gauge-arc');
  const circumference = 314.16;
  arc.style.strokeDashoffset = String(circumference * (1 - clamp01(cur.readiness_score / 100)));
  arc.style.stroke = meta.color;

  document.getElementById('rdy-headline').textContent = cur.guidance.headline;
  document.getElementById('rdy-session').textContent = `建议课型：${cur.guidance.recommended_session}`;
  document.getElementById('rdy-cap').textContent = `控制上限：${cur.guidance.intensity_cap}`;

  const p = cur.physiology;
  const lm = cur.load_metrics;
  const comps = [
    {
      name: '睡眠 HRV (45%)',
      score: cur.components.hrv_score ?? 75,
      val: p.hrv_ms ? `${p.hrv_ms} ms (${p.hrv_z_score >= 0 ? '+' : ''}${p.hrv_z_score ?? 0} SD)` : '缺测',
      col: 'var(--emerald)',
    },
    {
      name: '静息心率 (25%)',
      score: cur.components.rhr_score ?? 75,
      val: p.rest_hr_bpm ? `${p.rest_hr_bpm} bpm (${p.rest_hr_delta_bpm >= 0 ? '+' : ''}${p.rest_hr_delta_bpm ?? 0})` : '缺测',
      col: 'var(--primary)',
    },
    {
      name: '负荷新鲜度 (20%)',
      score: cur.components.load_score ?? 80,
      val: `跑前 ACWR ${lm.pre_workout_acwr ?? '--'}`,
      col: 'var(--violet)',
    },
    {
      name: '深睡与防欠债 (10%)',
      score: cur.components.sleep_score ?? 75,
      val: `${fmtMinHm(p.sleep_min)} · 深睡 ${p.deep_sleep_min ?? '--'}m`,
      col: 'var(--amber)',
    },
  ];
  document.getElementById('rdy-components').innerHTML = comps.map(c => `
    <div class="comp-row">
      <span style="color:var(--muted)">${c.name}</span>
      <div class="bar-track"><div class="bar-fill" style="width:${c.score}%; background:${c.col}"></div></div>
      <span class="mono" style="text-align:right; font-size:12px;">${c.val}</span>
    </div>
  `).join('');
}

function renderOverviewRight(cur, plan) {
  const aw = plan?.active_week;
  const dp = plan?.today_dispatch;
  document.getElementById('ov-week-badge').textContent = aw
    ? `第 ${aw.week}/12 周 · 已跑 ${aw.completed_km} / ${aw.target_km[0]}–${aw.target_km[1]} km`
    : '冬训周期外';
  document.getElementById('ov-dispatch-title').textContent = dp ? dp.headline : cur.guidance.headline;
  document.getElementById('ov-dispatch-desc').textContent = dp ? dp.detail : cur.guidance.recommended_session;

  const lm = cur.load_metrics;
  const p = cur.physiology;
  const acwrTone = !lm.acwr ? 'var(--fg)' : (lm.acwr <= 1.25 && lm.acwr >= 0.8 ? 'var(--emerald)' : (lm.acwr <= 1.35 ? 'var(--amber)' : 'var(--rose)'));
  const tsbTone = lm.form_tsb >= -4 ? 'var(--emerald)' : (lm.form_tsb >= -10 ? 'var(--primary)' : 'var(--amber)');

  const histRev = [...(STATE.overview?.readiness?.history || [])].reverse();
  const vo2Val = p.vo2max ?? histRev.find(x => x.physiology?.vo2max)?.physiology?.vo2max;
  const rlVal = p.run_level ?? histRev.find(x => x.physiology?.run_level)?.physiology?.run_level;
  const lthrPace = p.lthr_pace_s_km ?? histRev.find(x => x.physiology?.lthr_pace_s_km)?.physiology?.lthr_pace_s_km;
  const lthrBpm = p.lthr_bpm ?? histRev.find(x => x.physiology?.lthr_bpm)?.physiology?.lthr_bpm;

  const tiles = [
    { name: '基础体能 (高驰42天)', val: lm.chronic_load_ctl, foot: `7天变化 ${lm.ctl_ramp_7d >= 0 ? '+' : ''}${lm.ctl_ramp_7d}`, color: 'var(--primary)' },
    { name: '短期负荷 (佳明7天)', val: lm.acute_load_atl, foot: `最佳绿区 ${(lm.chronic_load_ctl * 0.8).toFixed(0)}–${(lm.chronic_load_ctl * 1.28).toFixed(0)}`, color: 'var(--violet)' },
    { name: '表现状态 (体能-疲劳)', val: (lm.form_tsb >= 0 ? '+' : '') + lm.form_tsb, foot: lm.form_tsb >= 2 ? '精力充沛·适合比赛' : (lm.form_tsb >= -8 ? '良性刺激·最佳化区' : '疲劳累积·注意恢复'), color: tsbTone },
    { name: '负荷比 (短期/长期)', val: lm.acwr ? `${lm.acwr}×` : '--', foot: lm.acwr_zone === 'optimal_sweet_spot' ? '最佳绿区 (0.8–1.28×)' : lm.acwr_zone, color: acwrTone },
    { name: '近 7 天累积跑量', val: `${lm.run_km_7d} km`, foot: `前两日连跑 ${lm.prev2_run_km} km`, color: 'var(--fg)' },
    { name: 'VO2max / 跑力指数', val: `${vo2Val ?? '--'} / ${rlVal ?? '--'}`, foot: lthrPace ? `乳酸阈 ${fmtPace(lthrPace)}/km (${lthrBpm}bpm)` : '华为有氧能力评估', color: 'var(--emerald)' },
  ];

  document.getElementById('ov-kpi-grid').innerHTML = tiles.map(t => `
    <div class="kpi-tile">
      <div class="kpi-name">${t.name}</div>
      <div class="kpi-val mono" style="color:${t.color}">${t.val}</div>
      <div class="kpi-foot mono">${t.foot}</div>
    </div>
  `).join('');
}

function clamp(lo, hi, v) { return Math.max(lo, Math.min(hi, v)); }
function clamp01(v) { return Math.max(0, Math.min(1, v)); }

function setHistoryDays(days) {
  STATE.historyDays = days;
  document.querySelectorAll('#pmc-range-group .seg-btn').forEach(b => {
    b.classList.toggle('active', b.textContent.includes(days === 365 ? '1年' : String(days)));
  });
  loadOverview(STATE.selectedDate);
}

function onDateSelect(val) {
  STATE.selectedDate = val;
  loadOverview(val);
  if (STATE.activeTab === 'sleep') loadSleepDetail(val);
}

function shiftDate(delta) {
  if (!STATE.overview) return;
  const dates = STATE.overview.available_dates; // descending
  const idx = dates.indexOf(STATE.selectedDate);
  const nextIdx = idx - delta; // -1 day means idx+1 in descending array
  if (nextIdx >= 0 && nextIdx < dates.length) {
    onDateSelect(dates[nextIdx]);
  }
}

function jumpLatest() {
  if (!STATE.overview?.available_dates?.length) return;
  onDateSelect(STATE.overview.available_dates[0]);
}

/* ==================== GARMIN x COROS TRAINING STATUS & LOAD HUB ==================== */
const GARMIN_STATES = {
  productive:   { key: 'productive',   label: '高效训练', short: '高效', color: '#10b981', cls: 'pill-emerald', desc: '短期负荷稳居最佳绿区，基础体能持续上升' },
  peaking:      { key: 'peaking',      label: '巅峰状态', short: '巅峰', color: '#38bdf8', cls: 'pill-primary', desc: '前期体能底座扎实且近期疲劳消退，适合比赛或测验' },
  maintaining:  { key: 'maintaining',  label: '平稳维持', short: '维持', color: '#eab308', cls: 'pill-amber',   desc: '近期负荷适中，足以维持当前有氧耐力水准' },
  recovery:     { key: 'recovery',     label: '主动恢复', short: '恢复', color: '#2dd4bf', cls: 'pill-emerald', desc: '训练刺激回落，身体正在吸收前期负荷并修复' },
  overreaching: { key: 'overreaching', label: '负荷过载', short: '过载', color: '#f43f5e', cls: 'pill-rose',    desc: '短期负荷冲出安全上限，注意减量排酸以防伤病' },
  detraining:   { key: 'detraining',   label: '体能减退', short: '减退', color: '#64748b', cls: 'pill-primary', desc: '近期训练刺激偏低，基础有氧体能呈缓慢回落趋势' },
};

function classifyTrainingStatus(d, prev7Ctl) {
  const lm = d.load_metrics;
  const ctl = lm.chronic_load_ctl || 0;
  const atl = lm.acute_load_atl || 0;
  const tsb = lm.form_tsb || 0;
  const acwr = lm.acwr ?? (ctl > 3 ? atl / ctl : 1.0);
  const ramp = prev7Ctl != null ? (ctl - prev7Ctl) : (lm.ctl_ramp_7d || 0);

  if (acwr > 1.30 || tsb < -11) return GARMIN_STATES.overreaching;
  if (ctl >= 24 && tsb >= 1.8 && acwr >= 0.72 && acwr <= 1.02) return GARMIN_STATES.peaking;
  if (acwr >= 0.92 && acwr <= 1.30 && ramp >= 0.15) return GARMIN_STATES.productive;
  if (acwr >= 0.80 && acwr <= 1.30) return ramp >= 0.35 ? GARMIN_STATES.productive : GARMIN_STATES.maintaining;
  if (acwr >= 0.62 && acwr < 0.80) return GARMIN_STATES.recovery;
  return GARMIN_STATES.detraining;
}

function setPmcStyle(style) {
  STATE.pmcStyle = style;
  document.querySelectorAll('#pmc-style-group .seg-btn').forEach(b => {
    b.classList.toggle('active', b.dataset.style === style);
  });
  document.getElementById('pmc-mode-sub').textContent = style === 'garmin'
    ? '融合佳明「最佳负荷绿区隧道」与训练状态色带 · 短期负荷稳在绿区内即安全涨体能（点击图表任意日可回看）'
    : '还原高驰 EvoLab「基础体能 vs 短期疲劳」与「表现状态三区间」· 一眼分辨最佳化训练期与赛前巅峰期';
  drawPmcChart();
}

function renderLoadHubStrip(hist) {
  const curIdx = hist.length - 1;
  const cur = hist[curIdx];
  const prev7Ctl = curIdx >= 7 ? hist[curIdx - 7].load_metrics.chronic_load_ctl : null;
  const st = classifyTrainingStatus(cur, prev7Ctl);
  const lm = cur.load_metrics;
  const ctl = lm.chronic_load_ctl || 0;
  const atl = lm.acute_load_atl || 0;
  const tsb = lm.form_tsb || 0;
  const acwr = lm.acwr ?? 1.0;
  const optLo = (ctl * 0.80).toFixed(0);
  const optHi = (ctl * 1.28).toFixed(0);

  // Map acwr (0.50 -> 0%, 0.80 -> 25%, 1.28 -> 72%, 1.65 -> 100%)
  let ptrPct;
  if (acwr <= 0.80) ptrPct = clamp(3, 25, ((acwr - 0.50) / 0.30) * 25);
  else if (acwr <= 1.28) ptrPct = 25 + ((acwr - 0.80) / 0.48) * 47;
  else ptrPct = clamp(72, 97, 72 + ((acwr - 1.28) / 0.37) * 28);

  const rangeDelta = (ctl - (hist[0]?.load_metrics?.chronic_load_ctl || ctl));
  const formZone = tsb > 2.0
    ? { txt: '巅峰充沛区', col: '#38bdf8', hint: '疲劳已褪去，身体轻盈适合破PB' }
    : (tsb >= -8.5
        ? { txt: '最佳化刺激区', col: '#10b981', hint: '高驰推荐日常进阶区间 (-8 ~ +2)' }
        : { txt: '高疲劳累积区', col: '#f43f5e', hint: '短期冲击偏大，宜安排慢摇或休息' });

  document.getElementById('load-hub-strip').innerHTML = `
    <div class="hub-box">
      <div style="display:flex; justify-content:space-between; align-items:center;">
        <span class="kpi-name">训练状态 (Garmin)</span>
        <span class="mono" style="font-size:11.5px; color:var(--muted);">${cur.day}</span>
      </div>
      <div style="display:flex; align-items:center; gap:8px; margin:6px 0 3px;">
        <span style="width:10px; height:10px; border-radius:50%; background:${st.color}; box-shadow:0 0 8px ${st.color};"></span>
        <span style="font-size:18px; font-weight:800; color:${st.color};">${st.label}</span>
      </div>
      <div style="font-size:11.5px; color:var(--muted);">${st.desc}</div>
    </div>

    <div class="hub-box">
      <div style="display:flex; justify-content:space-between; align-items:center;">
        <span class="kpi-name">短期负荷 vs 最佳绿区</span>
        <span class="mono" style="font-size:12px;"><b>${atl.toFixed(1)}</b> <span style="color:var(--muted)">/ 绿区 ${optLo}–${optHi} (${acwr}×)</span></span>
      </div>
      <div class="zone-gauge-track">
        <div class="zone-seg-low"></div>
        <div class="zone-seg-opt"></div>
        <div class="zone-seg-high"></div>
        <div class="zone-pointer" style="left:${ptrPct.toFixed(1)}%;"></div>
      </div>
      <div style="display:flex; justify-content:space-between; font-size:11px; color:var(--subtle);" class="mono">
        <span>偏低 &lt;0.8×</span>
        <span style="color:var(--emerald); font-weight:600;">最佳区间 0.8–1.28×</span>
        <span>过载 &gt;1.3×</span>
      </div>
    </div>

    <div class="hub-box">
      <div class="kpi-name">基础体能 (COROS 42天)</div>
      <div class="mono" style="font-size:20px; font-weight:800; color:var(--primary); margin:4px 0 2px;">
        ${ctl.toFixed(1)}
        <span style="font-size:12px; font-weight:600; color:${rangeDelta >= 0 ? 'var(--emerald)' : 'var(--amber)'};">
          (${rangeDelta >= 0 ? '+' : ''}${rangeDelta.toFixed(1)})
        </span>
      </div>
      <div style="font-size:11.5px; color:var(--muted);">近 ${hist.length} 天有氧耐力底盘变化</div>
    </div>

    <div class="hub-box">
      <div style="display:flex; justify-content:space-between; align-items:center;">
        <span class="kpi-name">表现状态 (COROS 趋势)</span>
        <span class="mono" style="font-weight:700; color:${formZone.col};">${tsb >= 0 ? '+' : ''}${tsb.toFixed(1)}</span>
      </div>
      <div style="font-size:15.5px; font-weight:800; color:${formZone.col}; margin:5px 0 2px;">${formZone.txt}</div>
      <div style="font-size:11.5px; color:var(--muted);">${formZone.hint}</div>
    </div>
  `;

  const leg = document.getElementById('pmc-legend-row');
  if (STATE.pmcStyle === 'garmin') {
    leg.innerHTML = `
      <div class="legend-items">
        <span class="legend-item"><i style="width:14px; height:9px; border-radius:3px; background:rgba(16,185,129,0.28); border:1px dashed #10b981; display:inline-block;"></i>最佳短期负荷隧道 (0.8–1.28×)</span>
        <span class="legend-item"><i style="width:12px; height:3px; background:#10b981; display:inline-block;"></i>短期负荷 (7天压力 · 超限变红)</span>
        <span class="legend-item"><i style="width:12px; height:2px; border-top:2px dashed #38bdf8; display:inline-block;"></i>基础体能 (42天底座)</span>
        <span class="legend-item"><i style="width:8px; height:9px; border-radius:2px; background:#f59e0b; display:inline-block;"></i>底部柱 = 每日单次训练负荷</span>
      </div>
      <span class="mono" style="font-size:11.5px;">顶部色带 = 佳明每日训练状态演变</span>
    `;
  } else {
    leg.innerHTML = `
      <div class="legend-items">
        <span class="legend-item"><i style="width:12px; height:9px; border-radius:2px; background:rgba(56,189,248,0.28); border-top:2px solid #38bdf8; display:inline-block;"></i>基础体能 (42天长期耐力)</span>
        <span class="legend-item"><i style="width:12px; height:3px; background:#f472b6; display:inline-block;"></i>短期疲劳冲击 (7天负荷)</span>
        <span class="legend-item"><i style="width:10px; height:10px; border-radius:50%; background:#10b981; display:inline-block;"></i>下方曲线 = 表现状态 (巅峰 / 最佳化 / 疲劳过载)</span>
      </div>
      <span class="mono" style="font-size:11.5px;">参照 COROS Training Hub 体能管理双图</span>
    `;
  }
}

function drawPmcChart() {
  const setup = setupCanvas('pmc-canvas', 330);
  if (!setup || !STATE.overview) return;
  const { canvas, ctx, w, h } = setup;
  const hist = STATE.overview.readiness.history;
  if (!hist.length) return;

  renderLoadHubStrip(hist);

  const muted = cssVar('--muted', '#8fa1b8');
  const grid = cssVar('--border', 'rgba(148,163,184,0.14)');
  const fg = cssVar('--fg', '#edf2f7');
  const padL = 44, padR = 52;
  const plotW = w - padL - padR;
  const n = hist.length;
  const xAt = i => padL + (n === 1 ? plotW / 2 : (i / (n - 1)) * plotW);

  const states = hist.map((d, i) => classifyTrainingStatus(d, i >= 7 ? hist[i - 7].load_metrics.chronic_load_ctl : null));
  const selIdx = hist.findIndex(d => d.day === STATE.selectedDate);

  if (STATE.pmcStyle === 'garmin') {
    // ===== VIEW A: GARMIN GREEN TUNNEL + STATUS RIBBON + DAILY LOAD BARS =====
    const ribTop = 6, ribH = 18;
    const mainTop = 36, mainBot = 232, mainH = mainBot - mainTop;
    const barTop = 248, barBot = h - 24, barH = barBot - barTop;

    // 1. Top Garmin Training Status Timeline Ribbon
    const segW = n > 1 ? plotW / (n - 1) : plotW;
    let runStart = 0;
    for (let i = 0; i <= n; i++) {
      if (i === n || states[i].key !== states[runStart].key) {
        const x0 = i === 1 && n === 1 ? padL : Math.max(padL, xAt(runStart) - segW * 0.5);
        const x1 = i === n ? (w - padR) : Math.min(w - padR, xAt(i - 1) + segW * 0.5);
        const st = states[runStart];
        ctx.fillStyle = st.color;
        ctx.globalAlpha = 0.82;
        ctx.fillRect(x0, ribTop, Math.max(1.5, x1 - x0), ribH);
        ctx.globalAlpha = 1;
        if (x1 - x0 >= 44) {
          ctx.fillStyle = '#071019';
          ctx.font = 'bold 11px sans-serif';
          ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
          ctx.fillText(st.label, (x0 + x1) / 2, ribTop + ribH / 2 + 0.5);
        }
        runStart = i;
      }
    }
    ctx.fillStyle = muted; ctx.font = '11px sans-serif'; ctx.textAlign = 'right'; ctx.textBaseline = 'middle';
    ctx.fillText('状态', padL - 6, ribTop + ribH / 2);

    // 2. Main Plot: Optimal Green Tunnel (0.80*CTL .. 1.28*CTL) + CTL + ATL
    const hiVals = hist.map(d => Math.max((d.load_metrics.chronic_load_ctl || 0) * 1.36, d.load_metrics.acute_load_atl || 0));
    const loVals = hist.map(d => Math.min((d.load_metrics.chronic_load_ctl || 20) * 0.72, d.load_metrics.acute_load_atl || 20));
    const maxLoad = Math.max(42, ...hiVals) + 4;
    const minLoad = Math.max(0, Math.min(...loVals) - 4);
    const yLoad = v => mainTop + ((maxLoad - v) / Math.max(1, maxLoad - minLoad)) * mainH;

    ctx.font = '11.5px ui-monospace, SFMono-Regular, monospace';
    for (let s = 0; s <= 4; s++) {
      const val = minLoad + (s / 4) * (maxLoad - minLoad);
      const y = yLoad(val);
      ctx.strokeStyle = grid; ctx.lineWidth = 1;
      ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(w - padR, y); ctx.stroke();
      ctx.fillStyle = muted; ctx.textAlign = 'right'; ctx.textBaseline = 'middle';
      ctx.fillText(val.toFixed(0), padL - 6, y);
    }

    // Green Optimal Tunnel Polygon
    ctx.beginPath();
    hist.forEach((d, i) => {
      const x = xAt(i), y = yLoad((d.load_metrics.chronic_load_ctl || 0) * 1.28);
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    for (let i = n - 1; i >= 0; i--) {
      ctx.lineTo(xAt(i), yLoad((hist[i].load_metrics.chronic_load_ctl || 0) * 0.80));
    }
    ctx.closePath();
    ctx.fillStyle = 'rgba(16, 185, 129, 0.17)';
    ctx.fill();

    // Tunnel upper & lower subtle dashed bounds
    ctx.setLineDash([3, 3]); ctx.lineWidth = 1; ctx.strokeStyle = 'rgba(16, 185, 129, 0.45)';
    ctx.beginPath();
    hist.forEach((d, i) => { const x = xAt(i), y = yLoad((d.load_metrics.chronic_load_ctl || 0) * 1.28); if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y); });
    ctx.stroke();
    ctx.beginPath();
    hist.forEach((d, i) => { const x = xAt(i), y = yLoad((d.load_metrics.chronic_load_ctl || 0) * 0.80); if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y); });
    ctx.stroke();

    // Base Fitness (42d CTL) smooth dashed cyan line
    ctx.setLineDash([6, 4]); ctx.lineWidth = 2.0; ctx.strokeStyle = '#38bdf8';
    ctx.beginPath();
    hist.forEach((d, i) => { const x = xAt(i), y = yLoad(d.load_metrics.chronic_load_ctl); if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y); });
    ctx.stroke();
    ctx.setLineDash([]);

    // Acute Load (7d ATL) dynamic color-coded segments (Green in tunnel, Rose above, Sky below!)
    const pointColor = d => {
      const ctl = d.load_metrics.chronic_load_ctl || 1;
      const r = (d.load_metrics.acute_load_atl || 0) / ctl;
      if (r > 1.30) return '#f43f5e';
      if (r > 1.22) return '#f59e0b';
      if (r < 0.80) return '#38bdf8';
      return '#10b981';
    };
    ctx.lineWidth = 2.5;
    for (let i = 0; i < n - 1; i++) {
      ctx.strokeStyle = pointColor(hist[i + 1]);
      ctx.beginPath();
      ctx.moveTo(xAt(i), yLoad(hist[i].load_metrics.acute_load_atl));
      ctx.lineTo(xAt(i + 1), yLoad(hist[i + 1].load_metrics.acute_load_atl));
      ctx.stroke();
    }
    const dotR = n > 120 ? 2.0 : 3.1;
    hist.forEach((d, i) => {
      ctx.fillStyle = pointColor(d);
      ctx.beginPath(); ctx.arc(xAt(i), yLoad(d.load_metrics.acute_load_atl), dotR, 0, Math.PI * 2); ctx.fill();
    });

    // Right-axis direct labels
    const lastD = hist[n - 1].load_metrics;
    ctx.font = 'bold 11px ui-monospace, monospace'; ctx.textAlign = 'left';
    ctx.fillStyle = '#38bdf8'; ctx.fillText(`体能 ${lastD.chronic_load_ctl.toFixed(0)}`, w - padR + 4, yLoad(lastD.chronic_load_ctl));
    ctx.fillStyle = pointColor(hist[n - 1]); ctx.fillText(`短期 ${lastD.acute_load_atl.toFixed(0)}`, w - padR + 4, yLoad(lastD.acute_load_atl) + (Math.abs(yLoad(lastD.acute_load_atl) - yLoad(lastD.chronic_load_ctl)) < 12 ? -11 : 0));

    // 3. Bottom Sub-Track: Daily Single-Session Training Load Bars
    ctx.strokeStyle = grid; ctx.beginPath(); ctx.moveTo(padL, barBot); ctx.lineTo(w - padR, barBot); ctx.stroke();
    ctx.fillStyle = muted; ctx.font = '11px sans-serif'; ctx.textAlign = 'right';
    ctx.fillText('日负荷', padL - 6, barTop + barH / 2);

    const maxDayLd = Math.max(70, ...hist.map(d => d.load_metrics.day_load || 0));
    const barW = Math.max(2.5, Math.min(11, (plotW / n) * 0.64));
    hist.forEach((d, i) => {
      const ld = d.load_metrics.day_load || 0;
      if (ld <= 0) return;
      const bh = Math.max(2, (ld / maxDayLd) * barH);
      ctx.fillStyle = ld >= 55 ? '#f43f5e' : (ld >= 35 ? '#f59e0b' : '#10b981');
      ctx.globalAlpha = 0.85;
      ctx.fillRect(xAt(i) - barW / 2, barBot - bh, barW, bh);
      ctx.globalAlpha = 1;
    });
  } else {
    // ===== VIEW B: COROS EVOLAB BASE FITNESS / LOAD IMPACT + 3-ZONE FORM =====
    const topT = 14, topB = 172, topH = topB - topT;
    const botT = 192, botB = h - 24, botH = botB - botT;

    const allLoads = hist.flatMap(d => [d.load_metrics.chronic_load_ctl || 0, d.load_metrics.acute_load_atl || 0]);
    const maxL = Math.max(45, ...allLoads) + 5;
    const minL = Math.max(0, Math.min(...allLoads) - 5);
    const yTop = v => topT + ((maxL - v) / Math.max(1, maxL - minL)) * topH;

    ctx.font = '11.5px ui-monospace, SFMono-Regular, monospace';
    for (let s = 0; s <= 3; s++) {
      const val = minL + (s / 3) * (maxL - minL);
      const y = yTop(val);
      ctx.strokeStyle = grid; ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(w - padR, y); ctx.stroke();
      ctx.fillStyle = muted; ctx.textAlign = 'right'; ctx.textBaseline = 'middle';
      ctx.fillText(val.toFixed(0), padL - 6, y);
    }

    // COROS Base Fitness filled mountain (42d)
    ctx.beginPath();
    hist.forEach((d, i) => { const x = xAt(i), y = yTop(d.load_metrics.chronic_load_ctl); if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y); });
    ctx.strokeStyle = '#38bdf8'; ctx.lineWidth = 2.6; ctx.stroke();
    ctx.lineTo(xAt(n - 1), topB); ctx.lineTo(xAt(0), topB); ctx.closePath();
    ctx.fillStyle = 'rgba(56, 189, 248, 0.16)'; ctx.fill();

    // COROS Short-Term Load Impact (7d)
    ctx.beginPath();
    hist.forEach((d, i) => { const x = xAt(i), y = yTop(d.load_metrics.acute_load_atl); if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y); });
    ctx.strokeStyle = '#f472b6'; ctx.lineWidth = 2.1; ctx.stroke();

    // Lower COROS Form / Intensity Trend (-20 .. +15) with colored background bands!
    const fMin = -20, fMax = 15;
    const yForm = v => botT + ((fMax - clamp(fMin, fMax, v)) / (fMax - fMin)) * botH;

    // 3 Zone Horizontal Bands: Peaking (+2..+15), Optimal (-8..+2), Overloaded (-20..-8)
    ctx.fillStyle = 'rgba(56, 189, 248, 0.11)';
    ctx.fillRect(padL, yForm(15), plotW, yForm(2) - yForm(15));
    ctx.fillStyle = 'rgba(16, 185, 129, 0.14)';
    ctx.fillRect(padL, yForm(2), plotW, yForm(-8) - yForm(2));
    ctx.fillStyle = 'rgba(244, 63, 94, 0.11)';
    ctx.fillRect(padL, yForm(-8), plotW, yForm(-20) - yForm(-8));

    // Zero line
    ctx.setLineDash([4, 3]); ctx.strokeStyle = 'rgba(148,163,184,0.4)';
    ctx.beginPath(); ctx.moveTo(padL, yForm(0)); ctx.lineTo(w - padR, yForm(0)); ctx.stroke();
    ctx.setLineDash([]);

    // Zone labels on right & Y values on left
    ctx.font = '11px sans-serif'; ctx.textAlign = 'left'; ctx.textBaseline = 'middle';
    ctx.fillStyle = '#38bdf8'; ctx.fillText('巅峰区', w - padR + 5, (yForm(15) + yForm(2)) / 2);
    ctx.fillStyle = '#10b981'; ctx.fillText('最佳化', w - padR + 5, (yForm(2) + yForm(-8)) / 2);
    ctx.fillStyle = '#f43f5e'; ctx.fillText('高疲劳', w - padR + 5, (yForm(-8) + yForm(-20)) / 2);

    ctx.font = '11px ui-monospace, monospace'; ctx.textAlign = 'right'; ctx.fillStyle = muted;
    [10, 0, -10].forEach(fv => ctx.fillText(fv > 0 ? `+${fv}` : `${fv}`, padL - 6, yForm(fv)));

    // Form curve
    ctx.beginPath();
    hist.forEach((d, i) => {
      const x = xAt(i), y = yForm(d.load_metrics.form_tsb || 0);
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    ctx.strokeStyle = '#10b981'; ctx.lineWidth = 2.2; ctx.stroke();
  }

  // Selected Date Vertical Highlight Line
  if (selIdx >= 0) {
    const sx = xAt(selIdx);
    ctx.save();
    ctx.setLineDash([3, 3]);
    ctx.strokeStyle = fg;
    ctx.globalAlpha = 0.45;
    ctx.beginPath(); ctx.moveTo(sx, 28); ctx.lineTo(sx, h - 24); ctx.stroke();
    ctx.restore();
  }

  // X-axis date ticks
  ctx.font = '11.5px ui-monospace, SFMono-Regular, monospace';
  ctx.textAlign = 'center'; ctx.textBaseline = 'top'; ctx.fillStyle = muted;
  const step = Math.max(1, Math.floor(n / 8));
  for (let i = 0; i < n; i += step) {
    ctx.fillText(hist[i].day.slice(5), xAt(i), h - 18);
  }

  // Rich Garmin x COROS Plain-Chinese Tooltip & Click Time-Travel
  canvas.onmousemove = ev => {
    const r = canvas.getBoundingClientRect();
    const mx = ev.clientX - r.left;
    const idx = Math.round(((mx - padL) / plotW) * (n - 1));
    if (idx < 0 || idx >= n) { hideTooltip(); return; }
    const d = hist[idx];
    const lm = d.load_metrics;
    const st = states[idx];
    const optLo = (lm.chronic_load_ctl * 0.80).toFixed(0);
    const optHi = (lm.chronic_load_ctl * 1.28).toFixed(0);
    showTooltip(ev, `
      <div style="display:flex; justify-content:space-between; align-items:center; gap:10px; margin-bottom:5px;">
        <b class="mono">${d.day}</b>
        <span style="color:${st.color}; font-weight:700;">● ${st.label}</span>
      </div>
      <div class="mono">短期负荷 (7天): <b>${lm.acute_load_atl}</b> <span style="color:var(--muted)">(最佳绿区 ${optLo}–${optHi})</span></div>
      <div class="mono">基础体能 (42天): <b style="color:#38bdf8">${lm.chronic_load_ctl}</b> ｜ 负荷比: <b>${lm.acwr ?? '--'}×</b></div>
      <div class="mono">表现状态 (体能-疲劳): <b>${lm.form_tsb >= 0 ? '+' : ''}${lm.form_tsb}</b> ｜ 准备度: <b>${d.readiness_score}分</b></div>
      <div class="mono" style="margin-top:3px;">当日训练: <b>${lm.run_km} km</b> (单日负荷 ${lm.day_load})</div>
      <div style="color:var(--muted); font-size:11px; margin-top:3px;">点击可切换到该日查看睡眠与详情</div>
    `);
  };
  canvas.onmouseleave = hideTooltip;
  canvas.onclick = ev => {
    const r = canvas.getBoundingClientRect();
    const idx = Math.round(((ev.clientX - r.left - padL) / plotW) * (n - 1));
    if (idx >= 0 && idx < n) onDateSelect(hist[idx].day);
  };
}

/* ==================== CHART 2: HRV CORRIDOR & RHR ==================== */
function drawHrvChart() {
  const setup = setupCanvas('hrv-canvas', 230);
  if (!setup || !STATE.overview) return;
  const { canvas, ctx, w, h } = setup;
  const hist = STATE.overview.readiness.history.filter(d => d.physiology.hrv_ms || d.physiology.rest_hr_bpm);
  if (hist.length < 2) return;

  const curP = STATE.overview.readiness.current.physiology;
  document.getElementById('hrv-corridor-Readout').textContent = curP.hrv_band_low_ms
    ? `当前个人28天绿区走廊：${curP.hrv_band_low_ms.toFixed(0)}–${curP.hrv_band_high_ms.toFixed(0)} ms (基线 ${curP.hrv_baseline_28d_ms.toFixed(0)} ms)`
    : '';

  const muted = cssVar('--muted', '#8fa1b8');
  const grid = cssVar('--border', 'rgba(148,163,184,0.14)');
  const cHrv = cssVar('--emerald', '#10b981');
  const cRhr = cssVar('--amber', '#f59e0b');
  const cRose = cssVar('--rose', '#f43f5e');

  const padL = 44, padR = 42, padT = 16, padB = h - 26;
  const plotW = w - padL - padR, plotH = padB - padT;
  const n = hist.length;
  const xAt = i => padL + (i / (n - 1)) * plotW;

  const hrvVals = hist.map(d => d.physiology.hrv_ms).filter(Boolean);
  const hrvMin = Math.max(40, Math.min(...hrvVals) - 14);
  const hrvMax = Math.max(...hrvVals) + 14;
  const yHrv = v => padT + ((hrvMax - v) / (hrvMax - hrvMin)) * plotH;

  const rhrVals = hist.map(d => d.physiology.rest_hr_bpm).filter(Boolean);
  const rhrMin = Math.min(...rhrVals, 42) - 3;
  const rhrMax = Math.max(...rhrVals, 56) + 4;
  const yRhr = v => padT + ((rhrMax - v) / (rhrMax - rhrMin)) * plotH;

  ctx.font = '11.5px ui-monospace, SFMono-Regular, monospace';
  for (let s = 0; s <= 4; s++) {
    const val = hrvMin + (s / 4) * (hrvMax - hrvMin);
    const y = yHrv(val);
    ctx.strokeStyle = grid;
    ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(w - padR, y); ctx.stroke();
    ctx.fillStyle = muted; ctx.textAlign = 'right'; ctx.textBaseline = 'middle';
    ctx.fillText(`${val.toFixed(0)}`, padL - 6, y);
  }
  [45, 50, 55].forEach(rv => {
    if (rv >= rhrMin && rv <= rhrMax) {
      ctx.fillStyle = cRhr; ctx.textAlign = 'left';
      ctx.fillText(`${rv}bpm`, w - padR + 5, yRhr(rv));
    }
  });

  // Shaded personal HRV corridor
  const bandPts = hist.map((d, i) => ({ i, lo: d.physiology.hrv_band_low_ms, hi: d.physiology.hrv_band_high_ms })).filter(p => p.lo && p.hi);
  if (bandPts.length > 2) {
    ctx.beginPath();
    bandPts.forEach((p, k) => { if (k === 0) ctx.moveTo(xAt(p.i), yHrv(p.hi)); else ctx.lineTo(xAt(p.i), yHrv(p.hi)); });
    for (let k = bandPts.length - 1; k >= 0; k--) ctx.lineTo(xAt(bandPts[k].i), yHrv(bandPts[k].lo));
    ctx.closePath();
    ctx.fillStyle = 'rgba(16, 185, 129, 0.13)';
    ctx.fill();
  }

  // RHR dashed line
  ctx.beginPath();
  ctx.setLineDash([4, 3]);
  let startedR = false;
  hist.forEach((d, i) => {
    const v = d.physiology.rest_hr_bpm;
    if (!v) return;
    if (!startedR) { ctx.moveTo(xAt(i), yRhr(v)); startedR = true; } else ctx.lineTo(xAt(i), yRhr(v));
  });
  ctx.strokeStyle = cRhr; ctx.lineWidth = 1.6; ctx.stroke();
  ctx.setLineDash([]);

  // HRV line + status dots
  ctx.beginPath();
  let startedH = false;
  hist.forEach((d, i) => {
    const v = d.physiology.hrv_ms;
    if (!v) return;
    if (!startedH) { ctx.moveTo(xAt(i), yHrv(v)); startedH = true; } else ctx.lineTo(xAt(i), yHrv(v));
  });
  ctx.strokeStyle = cHrv; ctx.lineWidth = 2.2; ctx.stroke();

  hist.forEach((d, i) => {
    const v = d.physiology.hrv_ms;
    if (!v) return;
    const lo = d.physiology.hrv_band_low_ms;
    ctx.fillStyle = (lo && v < lo) ? cRose : cHrv;
    ctx.beginPath(); ctx.arc(xAt(i), yHrv(v), n > 100 ? 2.2 : 3.2, 0, Math.PI * 2); ctx.fill();
  });

  // X labels
  ctx.textAlign = 'center'; ctx.textBaseline = 'top'; ctx.fillStyle = muted;
  const step = Math.max(1, Math.floor(n / 8));
  for (let i = 0; i < n; i += step) ctx.fillText(hist[i].day.slice(5), xAt(i), padB + 6);

  canvas.onmousemove = ev => {
    const r = canvas.getBoundingClientRect();
    const idx = Math.round(((ev.clientX - r.left - padL) / plotW) * (n - 1));
    if (idx < 0 || idx >= n) { hideTooltip(); return; }
    const d = hist[idx];
    const p = d.physiology;
    showTooltip(ev, `
      <div class="mono" style="font-weight:700; margin-bottom:4px;">${d.day}</div>
      <div class="mono">睡眠 HRV: <b style="color:${cHrv}">${p.hrv_ms ?? '--'} ms</b> (Z=${p.hrv_z_score ?? '--'})</div>
      <div class="mono">28天基线: ${p.hrv_baseline_28d_ms ?? '--'} ms</div>
      <div class="mono">静息心率: <b style="color:${cRhr}">${p.rest_hr_bpm ?? '--'} bpm</b> | 睡眠均心: ${p.sleep_hr_bpm ?? '--'} bpm</div>
      <div class="mono">睡眠时长: ${fmtMinHm(p.sleep_min)} (深睡 ${p.deep_sleep_min ?? '--'}m)</div>
    `);
  };
  canvas.onmouseleave = hideTooltip;
}

/* ==================== TAB 2: SLEEP & PPG MICROSCOPE ==================== */
async function loadSleepDetail(dateOpt) {
  let data;
  if (STATE.isStatic) {
    const fallbackNight = STATE.staticSleepIndex?.[0] || STATE.staticMaster?.available_dates?.[0];
    const tryDay = (dateOpt && (!STATE.staticSleepIndex || STATE.staticSleepIndex.includes(dateOpt))) ? dateOpt : fallbackNight;
    try {
      data = await fetchJson(`./data/sleep/${encodeURIComponent(tryDay)}.json`);
    } catch (_) {
      data = await fetchJson(`./data/sleep/${encodeURIComponent(fallbackNight)}.json`);
    }
    STATE.staticSleepIndex = data.available_nights || [];
  } else {
    const q = dateOpt ? `?date=${encodeURIComponent(dateOpt)}` : '';
    data = await fetchJson(`./api/sleep-detail${q}`);
  }
  STATE.sleep = data;
  if (!data.selected_date) return;

  const sel = document.getElementById('sleep-night-select');
  sel.innerHTML = data.available_nights.map(d => `<option value="${d}" ${d === data.selected_date ? 'selected' : ''}>${d} 晨醒睡眠</option>`).join('');

  const s = data.summary;
  const run = s.pre_sleep_run;
  const bufPill = document.getElementById('sleep-buffer-pill');
  if (run) {
    const shortBuf = run.buffer_hours < 2.2;
    bufPill.className = `pill ${shortBuf ? 'pill-amber' : 'pill-emerald'}`;
    bufPill.textContent = `前晚跑步 ${run.start_hm}–${run.end_hm} (${run.km}km, HR ${run.avg_hr ?? '--'}) · 睡前缓冲 ${run.buffer_hours}h`;
  } else {
    bufPill.className = 'pill pill-primary';
    bufPill.textContent = '前一日未跑步 · 纯休息基准夜';
  }

  document.getElementById('sleep-stage-summary').textContent =
    `深睡 ${s.deep_min ?? 0}m · REM ${s.rem_min ?? 0}m · 浅睡 ${s.light_min ?? 0}m · 入睡潜伏 ${s.latency_min}m`;

  const kpis = [
    { name: '入睡 → 醒来', val: `${s.asleep_hm} → ${s.wake_hm}`, foot: `上床 ${s.bed_hm}` },
    { name: '总睡眠 / 评分', val: `${fmtMinHm(s.sleep_min)}`, foot: `华为睡眠分 ${s.sleep_score ?? '--'}` },
    { name: '入睡首小时均心 H1', val: `${s.h1_hr_avg ?? '--'} bpm`, foot: '休息日基准 48.1 bpm' },
    { name: '整晚均心 / 最低', val: `${s.sleep_hr_avg ?? '--'} / ${s.sleep_hr_min ?? '--'}`, foot: '单位 bpm' },
    { name: '整晚平均 HRV', val: `${s.sleep_hrv_ms ?? '--'} ms`, foot: `晨起 RHR ${s.rest_hr_bpm ?? '--'} bpm` },
    { name: '夜间血氧 SpO2', val: `${s.spo2_avg ?? '--'}%`, foot: `最低 ${s.spo2_min ?? '--'}%` },
  ];
  document.getElementById('sleep-kpi-grid').innerHTML = kpis.map(k => `
    <div class="kpi-tile">
      <div class="kpi-name">${k.name}</div>
      <div class="kpi-val mono" style="font-size:17px;">${k.val}</div>
      <div class="kpi-foot mono">${k.foot}</div>
    </div>
  `).join('');

  // Render PPG table
  const arr = data.arrhythmia;
  document.getElementById('ppg-night-summary').textContent =
    `当晚共筛查 ${arr.total} 次：正常 ${arr.normal} 次 · 疑似早搏 ${arr.premature_5} 次 · 疑似房颤 ${arr.afib_4} 次`;

  const firstAbn = arr.strips.findIndex(x => x.code !== 1);
  STATE.selectedPpgIdx = firstAbn >= 0 ? firstAbn : 0;
  renderPpgTable();

  requestAnimationFrame(() => {
    drawSleepTrajectory();
    drawSleepHCurve();
    drawPpgStrip();
  });
}

function renderPpgTable() {
  const strips = STATE.sleep?.arrhythmia?.strips || [];
  const tbody = document.getElementById('ppg-table-body');
  if (!strips.length) {
    tbody.innerHTML = '<tr><td colspan="5" style="color:var(--muted)">该时段无 PPG 心律筛查记录</td></tr>';
    return;
  }
  tbody.innerHTML = strips.map((st, idx) => {
    const pillCls = st.code === 1 ? 'pill-emerald' : (st.code === 4 ? 'pill-rose' : 'pill-amber');
    return `
      <tr class="clickable-row ${idx === STATE.selectedPpgIdx ? 'selected-row' : ''}" onclick="selectPpg(${idx})">
        <td class="mono">${st.hm}${st.measure_type === 1 ? ' (手动)' : ''}</td>
        <td><span class="pill ${pillCls}" style="padding:1px 7px; font-size:11.5px;">${st.label}</span></td>
        <td class="mono">${st.mean_hr ?? '--'} bpm</td>
        <td class="mono">${st.non_std_waves}/${st.total_beats}</td>
        <td>${st.diagnosis}</td>
      </tr>
    `;
  }).join('');
}

function selectPpg(idx) {
  STATE.selectedPpgIdx = idx;
  renderPpgTable();
  drawPpgStrip();
}

function drawSleepTrajectory() {
  const setup = setupCanvas('sleep-traj-canvas', 255);
  if (!setup || !STATE.sleep) return;
  const { canvas, ctx, w, h } = setup;
  const pts = STATE.sleep.half_hour_series || [];
  const stages = STATE.sleep.stages || [];
  if (pts.length < 2) return;

  const muted = cssVar('--muted', '#8fa1b8');
  const grid = cssVar('--border', 'rgba(148,163,184,0.14)');
  const cHr = cssVar('--emerald', '#10b981');
  const cHrv = cssVar('--primary', '#38bdf8');

  const padL = 44, padR = 44, stageTop = 10, stageH = 16, padT = 38, padB = h - 26;
  const plotW = w - padL - padR, plotH = padB - padT;
  const tMin = pts[0].ts_ms, tMax = pts[pts.length - 1].ts_ms + 1800_000;
  const xAtMs = ms => padL + ((ms - tMin) / Math.max(1, tMax - tMin)) * plotW;

  // Top sleep-stage hypnogram ribbon!
  const stColors = { deep: '#6366f1', rem: '#38bdf8', light: 'rgba(148,163,184,0.38)', wake: '#f59e0b' };
  stages.forEach(sg => {
    const x0 = Math.max(padL, xAtMs(sg.start_ms));
    const x1 = Math.min(w - padR, xAtMs(sg.end_ms));
    if (x1 > x0) {
      ctx.fillStyle = stColors[sg.stage] || stColors.light;
      ctx.fillRect(x0, stageTop, x1 - x0, stageH);
    }
  });
  ctx.fillStyle = muted; ctx.font = '11px sans-serif'; ctx.textAlign = 'right'; ctx.textBaseline = 'middle';
  ctx.fillText('分期', padL - 6, stageTop + stageH / 2);

  const allHi = pts.map(p => p.hr_max).filter(Boolean);
  const allLo = pts.map(p => p.hr_min).filter(Boolean);
  const hrMin = Math.max(35, Math.min(...allLo, 42) - 4);
  const hrMax = Math.min(115, Math.max(...allHi, 72) + 5);
  const yHr = v => padT + ((hrMax - v) / (hrMax - hrMin)) * plotH;
  const yHrv = v => padT + ((210 - Math.min(210, v)) / 210) * plotH;

  ctx.font = '11.5px ui-monospace, SFMono-Regular, monospace';
  for (let s = 0; s <= 4; s++) {
    const v = hrMin + (s / 4) * (hrMax - hrMin);
    const y = yHr(v);
    ctx.strokeStyle = grid;
    ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(w - padR, y); ctx.stroke();
    ctx.fillStyle = muted; ctx.textAlign = 'right';
    ctx.fillText(`${v.toFixed(0)}`, padL - 6, y);
  }
  [80, 140, 200].forEach(rv => {
    ctx.fillStyle = cHrv; ctx.textAlign = 'left';
    ctx.fillText(`${rv}ms`, w - padR + 5, yHrv(rv));
  });

  // HRV bars
  const barW = Math.max(6, (plotW / pts.length) * 0.44);
  pts.forEach(p => {
    if (!p.hrv_avg) return;
    const cx = xAtMs(p.ts_ms + 900_000);
    const y = yHrv(p.hrv_avg);
    ctx.fillStyle = cHrv; ctx.globalAlpha = 0.24;
    ctx.fillRect(cx - barW / 2, y, barW, padB - y);
    ctx.globalAlpha = 1;
  });

  // HR min-max range band + average line
  const hrPts = pts.filter(p => p.hr_avg != null);
  if (hrPts.length >= 2) {
    ctx.beginPath();
    hrPts.forEach((p, i) => {
      const cx = xAtMs(p.ts_ms + 900_000), y = yHr(Math.min(hrMax, p.hr_max));
      if (i === 0) ctx.moveTo(cx, y); else ctx.lineTo(cx, y);
    });
    for (let i = hrPts.length - 1; i >= 0; i--) {
      ctx.lineTo(xAtMs(hrPts[i].ts_ms + 900_000), yHr(Math.max(hrMin, hrPts[i].hr_min)));
    }
    ctx.closePath();
    ctx.fillStyle = 'rgba(16, 185, 129, 0.16)';
    ctx.fill();

    ctx.beginPath();
    hrPts.forEach((p, i) => {
      const cx = xAtMs(p.ts_ms + 900_000), y = yHr(p.hr_avg);
      if (i === 0) ctx.moveTo(cx, y); else ctx.lineTo(cx, y);
    });
    ctx.strokeStyle = cHr; ctx.lineWidth = 2.3; ctx.stroke();

    hrPts.forEach(p => {
      ctx.fillStyle = cHr;
      ctx.beginPath(); ctx.arc(xAtMs(p.ts_ms + 900_000), yHr(p.hr_avg), 3, 0, Math.PI * 2); ctx.fill();
    });
  }

  // Plot arrhythmia check markers along bottom axis!
  (STATE.sleep.arrhythmia?.strips || []).forEach((st, idx) => {
    if (st.ts_ms < tMin || st.ts_ms > tMax) return;
    const x = xAtMs(st.ts_ms);
    ctx.fillStyle = st.code === 1 ? 'rgba(16,185,129,0.55)' : (st.code === 4 ? '#f43f5e' : '#f59e0b');
    ctx.beginPath(); ctx.arc(x, padB - 5, st.code === 1 ? 3 : 4.5, 0, Math.PI * 2); ctx.fill();
  });

  // X time labels
  ctx.fillStyle = muted; ctx.textAlign = 'center'; ctx.textBaseline = 'top';
  pts.forEach((p, i) => {
    if (i % 3 === 0) ctx.fillText(p.hm, xAtMs(p.ts_ms + 900_000), padB + 6);
  });

  canvas.onmousemove = ev => {
    const r = canvas.getBoundingClientRect();
    const tHover = tMin + ((ev.clientX - r.left - padL) / plotW) * (tMax - tMin);
    const nearest = pts.reduce((best, cur) => Math.abs(cur.ts_ms + 900_000 - tHover) < Math.abs(best.ts_ms + 900_000 - tHover) ? cur : best, pts[0]);
    showTooltip(ev, `
      <div class="mono" style="font-weight:700;">${nearest.hm} 半小时窗口</div>
      <div class="mono">睡眠心率: <b>${nearest.hr_avg ?? '--'} bpm</b> (范围 ${nearest.hr_min ?? '--'}–${nearest.hr_max ?? '--'})</div>
      <div class="mono">实时 HRV: <b>${nearest.hrv_avg ?? '--'} ms</b></div>
    `);
  };
  canvas.onmouseleave = hideTooltip;
}

function drawSleepHCurve() {
  const setup = setupCanvas('sleep-hcurve-canvas', 220);
  if (!setup || !STATE.sleep) return;
  const { ctx, w, h } = setup;
  const rows = STATE.sleep.hourly_post_sleep || [];
  if (!rows.length) return;

  const muted = cssVar('--muted', '#8fa1b8');
  const grid = cssVar('--border', 'rgba(148,163,184,0.14)');
  const cCur = cssVar('--primary', '#38bdf8');
  const cBase = cssVar('--emerald', '#10b981');

  const padL = 42, padR = 18, padT = 18, padB = h - 28;
  const plotW = w - padL - padR, plotH = padB - padT;
  const n = rows.length;
  const xAt = i => padL + (n === 1 ? plotW / 2 : (i / (n - 1)) * plotW);

  const vals = rows.flatMap(r => [r.hr_avg, r.rest_baseline_hr]);
  const yMin = Math.floor(Math.min(...vals) - 2.5);
  const yMax = Math.ceil(Math.max(...vals) + 2.5);
  const yAt = v => padT + ((yMax - v) / (yMax - yMin)) * plotH;

  ctx.font = '11.5px ui-monospace, SFMono-Regular, monospace';
  for (let s = 0; s <= 4; s++) {
    const v = yMin + (s / 4) * (yMax - yMin);
    const y = yAt(v);
    ctx.strokeStyle = grid;
    ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(w - padR, y); ctx.stroke();
    ctx.fillStyle = muted; ctx.textAlign = 'right'; ctx.textBaseline = 'middle';
    ctx.fillText(`${v.toFixed(0)}`, padL - 6, y);
  }

  // Personal rest baseline dashed green
  ctx.beginPath(); ctx.setLineDash([4, 3]);
  rows.forEach((r, i) => { if (i === 0) ctx.moveTo(xAt(i), yAt(r.rest_baseline_hr)); else ctx.lineTo(xAt(i), yAt(r.rest_baseline_hr)); });
  ctx.strokeStyle = cBase; ctx.lineWidth = 1.8; ctx.stroke(); ctx.setLineDash([]);

  // Actual night curve
  ctx.beginPath();
  rows.forEach((r, i) => { if (i === 0) ctx.moveTo(xAt(i), yAt(r.hr_avg)); else ctx.lineTo(xAt(i), yAt(r.hr_avg)); });
  ctx.strokeStyle = cCur; ctx.lineWidth = 2.4; ctx.stroke();

  rows.forEach((r, i) => {
    const x = xAt(i), y = yAt(r.hr_avg);
    ctx.fillStyle = cCur;
    ctx.beginPath(); ctx.arc(x, y, 3.6, 0, Math.PI * 2); ctx.fill();
    ctx.fillStyle = cssVar('--fg', '#fff'); ctx.textAlign = 'center'; ctx.textBaseline = 'bottom';
    ctx.fillText(r.hr_avg.toFixed(1), x, y - 5);
    ctx.fillStyle = muted; ctx.textBaseline = 'top';
    ctx.fillText(r.hour, x, padB + 6);
  });
}

function drawPpgStrip() {
  const setup = setupCanvas('ppg-strip-canvas', 155);
  if (!setup) return;
  const { ctx, w, h } = setup;
  const strips = STATE.sleep?.arrhythmia?.strips || [];
  const st = strips[STATE.selectedPpgIdx];
  const cap = document.getElementById('ppg-strip-caption');
  if (!st || !st.rris?.length) {
    cap.textContent = '暂无选中的逐搏脉搏间期记录';
    return;
  }
  cap.textContent = `[${st.dt}] ${st.label} · 均心 ${st.mean_hr} bpm · RMSSD ${st.rmssd ?? '--'} ms · 绿点=标准波(WC=1) 橙/红=变形或伪差波 — ${st.diagnosis}`;

  const muted = cssVar('--muted', '#8fa1b8');
  const grid = cssVar('--border', 'rgba(148,163,184,0.14)');
  const padL = 46, padR = 14, padT = 12, padB = h - 22;
  const plotW = w - padL - padR, plotH = padB - padT;
  const rris = st.rris;
  const yMin = Math.max(300, Math.min(...rris) - 90);
  const yMax = Math.min(2000, Math.max(...rris) + 90);
  const xAt = i => padL + (i / Math.max(1, rris.length - 1)) * plotW;
  const yAt = v => padT + ((yMax - v) / (yMax - yMin)) * plotH;

  ctx.font = '11px ui-monospace, SFMono-Regular, monospace';
  [600, 1000, 1400].forEach(yv => {
    if (yv >= yMin && yv <= yMax) {
      const y = yAt(yv);
      ctx.strokeStyle = grid; ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(w - padR, y); ctx.stroke();
      ctx.fillStyle = muted; ctx.textAlign = 'right'; ctx.textBaseline = 'middle';
      ctx.fillText(`${yv}ms`, padL - 5, y);
    }
  });

  ctx.beginPath();
  rris.forEach((v, i) => { if (i === 0) ctx.moveTo(xAt(i), yAt(v)); else ctx.lineTo(xAt(i), yAt(v)); });
  ctx.strokeStyle = cssVar('--primary', '#38bdf8'); ctx.lineWidth = 1.8; ctx.stroke();

  rris.forEach((v, i) => {
    const wc = st.wcs[i];
    ctx.fillStyle = (wc === 1 || i === 0) ? '#10b981' : (wc === 2 || wc === 3 ? '#f59e0b' : '#f43f5e');
    ctx.beginPath(); ctx.arc(xAt(i), yAt(v), 3.1, 0, Math.PI * 2); ctx.fill();
  });
}

/* ==================== TAB 3: 12-WEEK TRAINING PLAN CONSOLE ==================== */
function renderPlanTab(plan) {
  if (!plan || plan.plan_status === 'missing') return;
  document.getElementById('plan-title').textContent = plan.plan_name;
  document.getElementById('plan-goal-sub').textContent = `${plan.goal.primary} ｜ 目标：${plan.goal.spring_target}`;

  const aw = plan.active_week;
  const dp = plan.today_dispatch;

  if (dp) {
    document.getElementById('plan-dispatch-banner').innerHTML = `
      <div class="dispatch-title">${dp.headline}</div>
      <div class="dispatch-desc">${dp.detail}</div>
      ${aw ? `<div class="mono" style="font-size:12px; margin-top:6px; color:var(--primary);">缩放系数：${aw.volume_scale}× (${aw.scale_reason}) · 本周剩余可跑 ${aw.remaining_runnable_days} 天</div>` : ''}
    `;
  }

  if (aw) {
    const curMode = aw.override?.mode || 'normal';
    document.querySelectorAll('#week-mode-group .seg-btn').forEach(b => b.classList.toggle('active', b.dataset.mode === curMode));
    document.getElementById('plan-week-km-stat').textContent =
      `第 ${aw.week} 周 (${aw.from} ~ ${aw.to}) · 已完成 ${aw.completed_km} km / 目标 ${aw.target_km[0]}–${aw.target_km[1]} km`;

    document.getElementById('plan-week-strip').innerHTML = aw.week_dates.map(d => {
      const hasRun = d.run_km > 0;
      const statusHtml = hasRun
        ? `<span class="pill pill-emerald" style="font-size:11px; padding:1px 6px;">✓ 实跑 ${d.run_km}km</span>`
        : (d.busy_reason
            ? `<span class="pill pill-amber" style="font-size:11px; padding:1px 6px;">休 · 免练</span>`
            : `<span style="font-size:11.5px; color:var(--subtle);">可排课</span>`);
      return `
        <div class="day-cell ${d.is_today ? 'is-today' : ''} ${d.busy_reason ? 'is-busy' : ''}" onclick="toggleBusyDate('${d.date}')">
          <div style="display:flex; justify-content:space-between; align-items:center;">
            <span style="font-weight:700; font-size:12.5px;">${d.weekday}</span>
            <span class="mono" style="font-size:11.5px; color:var(--muted);">${d.date.slice(5)}</span>
          </div>
          <div style="margin-top:8px;">${statusHtml}</div>
          <div style="font-size:11px; color:var(--muted); margin-top:4px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;">
            ${hasRun ? (d.runs[0]?.summary || '') : (d.busy_reason || '点击切换休息')}
          </div>
        </div>
      `;
    }).join('');

    const statusBadge = {
      completed: ['已核销 ✓', 'pill-emerald'],
      pending: ['待执行', 'pill-primary'],
      skipped_auto: ['自动豁免', 'pill-amber'],
      merged_auto: ['保护合并', 'pill-amber'],
      dropped_due_to_schedule: ['日程精简', 'pill-amber'],
    };

    document.getElementById('plan-pool-grid').innerHTML = aw.pool.map(s => {
      const [stTxt, stCls] = statusBadge[s.status] || [s.status, 'pill-primary'];
      const isDone = s.status === 'completed';
      const isMuted = s.status !== 'completed' && s.status !== 'pending';
      return `
        <div class="slot-card ${isDone ? 'done' : ''} ${isMuted ? 'muted-slot' : ''}">
          <div>
            <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:6px;">
              <span class="mono" style="font-weight:800; font-size:14px;">${s.slot} · ${s.scaled_km}km</span>
              <span class="pill ${stCls}" style="padding:1px 8px; font-size:11.5px;">${stTxt}</span>
            </div>
            <div style="font-weight:700; font-size:13.5px; margin-bottom:4px;">${s.title}</div>
            <div style="font-size:12px; color:var(--muted);">${s.detail}</div>
          </div>
          ${s.matched_workout ? `
            <div style="border-top:1px solid var(--border); padding-top:7px; font-size:12px; display:flex; justify-content:space-between; align-items:center; gap:8px;">
              <span class="mono" style="color:var(--emerald); min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">${s.matched_workout.day.slice(5)} · ${s.matched_workout.summary}</span>
              <button class="btn" style="padding:2px 8px; font-size:11px; white-space:nowrap; flex-shrink:0;" onclick="openWorkoutFromPlan('${s.matched_workout.id}')">看曲线</button>
            </div>
          ` : (s.adaptation_note ? `<div style="font-size:11.5px; color:var(--amber);">${s.adaptation_note}</div>` : '')}
        </div>
      `;
    }).join('');
  }

  // 12-week roadmap
  document.getElementById('plan-roadmap-grid').innerHTML = (plan.roadmap_12_weeks || []).map(w => {
    const isCur = aw && aw.week === w.week;
    const pct = Math.min(100, Math.round(((w.completed_km || 0) / w.target_km[0]) * 100));
    return `
      <div class="kpi-tile" style="${isCur ? 'border-color:var(--primary); box-shadow:inset 0 0 0 1px var(--primary);' : ''}">
        <div style="display:flex; justify-content:space-between; font-size:12px;">
          <b class="mono">W${w.week}${w.is_cutback ? ' 减量' : ''}</b>
          <span class="mono" style="color:var(--muted); font-size:11px;">${w.from.slice(5)}</span>
        </div>
        <div class="mono" style="font-size:13px; font-weight:700; margin:5px 0;">${w.completed_km || 0} <span style="color:var(--muted); font-weight:400;">/ ${w.target_km[0]}k</span></div>
        <div class="bar-track"><div class="bar-fill" style="width:${pct}%; background:${w.completed_km >= w.target_km[0] * 0.8 ? 'var(--emerald)' : 'var(--primary)'}"></div></div>
      </div>
    `;
  }).join('');

  // Pace zones & notes
  document.getElementById('plan-pace-zones').innerHTML = Object.entries(plan.pace_zones || {}).map(([k, v]) => `
    <div class="kpi-tile" style="padding:8px 10px;">
      <span class="mono" style="font-weight:800; color:var(--primary); margin-right:6px;">${k}</span>
      <span class="mono" style="font-size:12px;">${v}</span>
    </div>
  `).join('');

  const notes = (plan.notes || []).slice().reverse();
  document.getElementById('plan-notes-list').innerHTML = notes.length
    ? notes.map(n => `<div><span class="mono" style="color:var(--subtle)">[${String(n.at).slice(0, 10)}]</span> ${n.note}</div>`).join('')
    : '<div>暂无变更记录</div>';
}

async function toggleBusyDate(dateStr) {
  if (STATE.isStatic) {
    showToast('当前为 GitHub Pages 只读在线版，排课修改请在本地环境操作后同步发布');
    return;
  }
  const res = await fetchJson('./api/plan/update', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ toggle_busy_date: dateStr, busy_reason: '网页端标记免练休息', date: STATE.selectedDate }),
  });
  STATE.overview.plan = res.plan;
  renderPlanTab(res.plan);
  renderOverviewRight(STATE.overview.readiness.current, res.plan);
  showToast(`已更新 ${dateStr} 排课状态并自动重算本周课次池`);
}

async function setWeekMode(mode) {
  if (STATE.isStatic) {
    showToast('当前为 GitHub Pages 只读在线版，模式切换请在本地环境操作后同步发布');
    return;
  }
  const wk = STATE.overview?.plan?.active_week?.week;
  if (!wk) return;
  const ov = mode === 'normal'
    ? { week: wk, mode: 'normal' }
    : { week: wk, mode, max_runs: mode === 'travel' ? 3 : 4, note: `网页切换为 ${mode}` };
  const res = await fetchJson('./api/plan/update', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ week_override: ov, date: STATE.selectedDate }),
  });
  STATE.overview.plan = res.plan;
  renderPlanTab(res.plan);
  renderOverviewRight(STATE.overview.readiness.current, res.plan);
  showToast(`第 ${wk} 周已切换为 ${mode === 'normal' ? '正常进阶' : mode === 'light' ? '主动减量 (0.75×)' : '出差保底'} 模式`);
}

function openWorkoutFromPlan(wid) {
  switchTab('workouts');
  if (!STATE.workoutsData) {
    loadWorkouts(wid);
  } else {
    selectWorkout(wid);
  }
}

/* ==================== TAB 4: WORKOUTS & STREAM ANALYZER ==================== */
async function loadWorkouts(preferId = null) {
  const wtype = document.getElementById('workout-type-filter')?.value || '';
  let data;
  if (STATE.isStatic) {
    if (!STATE.staticWorkoutsAll) {
      STATE.staticWorkoutsAll = await fetchJson('./data/workouts.json');
    }
    const filtered = wtype
      ? STATE.staticWorkoutsAll.workouts.filter(w => w.workout_type === wtype)
      : STATE.staticWorkoutsAll.workouts;
    data = {
      workouts: filtered.slice(0, 120),
      weekly_series: STATE.staticWorkoutsAll.weekly_series,
      yearly_summary: STATE.staticWorkoutsAll.yearly_summary,
    };
  } else {
    data = await fetchJson(`./api/workouts?limit=60&sport=running&workout_type=${encodeURIComponent(wtype)}`);
  }
  STATE.workoutsData = data;

  document.getElementById('yearly-badges').innerHTML = (data.yearly_summary || []).map(y =>
    `<span><b>${y.yr}</b>: ${y.km}km (${y.runs}跑·质量${y.quality_cnt})</span>`
  ).join(' ｜ ');

  renderWorkoutsTable();
  requestAnimationFrame(drawWeeklyStack);

  const pickId = preferId || (data.workouts[0]?.id ?? null);
  if (pickId) selectWorkout(pickId);
}

function renderWorkoutsTable() {
  const rows = STATE.workoutsData?.workouts || [];
  document.getElementById('workouts-tbody').innerHTML = rows.map(w => {
    const [bTxt, bCls] = TYPE_BADGE[w.workout_type] || [w.workout_type || '跑步', 'pill-primary'];
    return `
      <tr class="clickable-row ${w.id === STATE.selectedWorkoutId ? 'selected-row' : ''}" onclick="selectWorkout('${w.id}')">
        <td class="mono">${w.day}<br/><span style="color:var(--muted); font-size:11px;">${w.start_hm}–${w.end_hm}</span></td>
        <td class="mono"><b>${w.km}</b> km</td>
        <td class="mono">${fmtPace(w.pace_s_km)}</td>
        <td class="mono">${w.avg_hr ? Math.round(w.avg_hr) : '--'}<span style="color:var(--muted)">/${w.max_hr ? Math.round(w.max_hr) : '--'}</span></td>
        <td><span class="pill ${bCls}" style="padding:1px 7px; font-size:11px; margin-right:4px;">${bTxt}</span><span style="font-size:11.5px; color:var(--muted);">${w.structure_summary || ''}</span></td>
      </tr>
    `;
  }).join('');
}

async function selectWorkout(wid) {
  STATE.selectedWorkoutId = wid;
  renderWorkoutsTable();
  let detail;
  if (STATE.isStatic) {
    try {
      detail = await fetchJson(`./data/streams/${encodeURIComponent(wid)}.json`);
    } catch (_) {
      const row = (STATE.staticWorkoutsAll?.workouts || []).find(x => x.id === wid);
      if (!row) return;
      detail = {
        workout: row,
        structure: { workout_type: row.workout_type, structure_summary: row.structure_summary, fast_km: row.fast_km, moderate_km: row.moderate_km, easy_km: row.easy_km, bouts: [] },
        stream: [],
      };
    }
  } else {
    detail = await fetchJson(`./api/workout/${encodeURIComponent(wid)}`);
  }
  STATE.workoutDetail = detail;

  const w = detail.workout;
  const st = detail.structure;
  const km = ((w.distance_m || 0) / 1000).toFixed(2);
  const pace = fmtPace((w.moving_s || w.elapsed_s) / ((w.distance_m || 1) / 1000));
  document.getElementById('stream-title').textContent = `${w.day} ${w.local_start.slice(11, 16)} · ${km} km @ ${pace}/km`;
  document.getElementById('stream-sub').textContent = st?.structure_summary || w.name || '单次运动遥测流';
  document.getElementById('stream-load-pill').textContent = `负荷 ${w.training_load ? Math.round(w.training_load) : '--'} · 均心 ${w.avg_hr ? Math.round(w.avg_hr) : '--'} bpm`;

  const decPill = document.getElementById('stream-decoup-pill');
  const dec = detail.decoupling;
  if (dec && dec.applicable) {
    decPill.style.display = 'inline-flex';
    const dPct = dec.decoupling_pct;
    decPill.className = `pill ${dPct <= 3.5 ? 'pill-emerald' : (dPct <= 5.0 ? 'pill-primary' : 'pill-amber')}`;
    decPill.textContent = `心率解耦 ${dPct >= 0 ? '+' : ''}${dPct}% (${dec.grade})`;
    decPill.title = `前半 ${fmtPace(dec.first_half_pace_s)}/${dec.first_half_hr}bpm → 后半 ${fmtPace(dec.second_half_pace_s)}/${dec.second_half_hr}bpm`;
  } else {
    decPill.style.display = 'none';
  }

  const bouts = st?.bouts || [];
  const box = document.getElementById('stream-bouts-box');
  if (bouts.length) {
    box.innerHTML = `
      <div style="font-weight:700; margin-bottom:6px;">识别出的快跑段落明细（共 ${bouts.length} 段，图表红区高亮）：</div>
      <div style="display:flex; flex-wrap:wrap; gap:6px;">
        ${bouts.map((b, i) => `
          <span class="kpi-tile mono" style="padding:5px 9px; font-size:12px;">
            #${i + 1} <b>${((b.distance_m ?? b.dist_m ?? 0) / 1000).toFixed(2)}km</b> @ <span style="color:var(--rose)">${fmtPace(b.pace_s_km)}</span>
            ${b.avg_hr ? `(${Math.round(b.avg_hr)}bpm)` : ''}${b.rest_after_s ? ` 休${b.rest_after_s}s` : ''}
          </span>
        `).join('')}
      </div>
    `;
  } else {
    box.innerHTML = `<div style="color:var(--muted);">全程稳态有氧无快间歇切段 ｜ 快跑(≤4'30"): ${st?.fast_km ?? 0}km · 中速(4'30"–5'00"): ${st?.moderate_km ?? 0}km · 轻松(>5'00"): ${st?.easy_km ?? km}km</div>`;
  }

  requestAnimationFrame(drawWorkoutStream);
}

function drawWeeklyStack() {
  const setup = setupCanvas('weekly-stack-canvas', 220);
  if (!setup || !STATE.workoutsData) return;
  const { canvas, ctx, w, h } = setup;
  const wks = STATE.workoutsData.weekly_series || [];
  if (!wks.length) return;

  const muted = cssVar('--muted', '#8fa1b8');
  const grid = cssVar('--border', 'rgba(148,163,184,0.14)');
  const padL = 40, padR = 16, padT = 16, padB = h - 26;
  const plotW = w - padL - padR, plotH = padB - padT;
  const n = wks.length;
  const maxKm = Math.max(40, ...wks.map(x => x.km || 0)) * 1.1;
  const yAt = v => padT + ((maxKm - v) / maxKm) * plotH;

  ctx.font = '11.5px ui-monospace, SFMono-Regular, monospace';
  [0, 20, 40, 60].forEach(yv => {
    if (yv <= maxKm) {
      const y = yAt(yv);
      ctx.strokeStyle = grid; ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(w - padR, y); ctx.stroke();
      ctx.fillStyle = muted; ctx.textAlign = 'right'; ctx.textBaseline = 'middle';
      ctx.fillText(`${yv}k`, padL - 6, y);
    }
  });

  const stepW = plotW / n;
  const barW = Math.max(6, Math.min(24, stepW * 0.66));
  wks.forEach((wk, i) => {
    const cx = padL + (i + 0.5) * stepW;
    const x = cx - barW / 2;
    const easy = Math.max(0, (wk.km || 0) - (wk.fast_km || 0) - (wk.moderate_km || 0));
    const mod = wk.moderate_km || 0;
    const fast = wk.fast_km || 0;

    let curY = padB;
    [
      [easy, '#10b981'],
      [mod, '#f59e0b'],
      [fast, '#f43f5e'],
    ].forEach(([val, col]) => {
      if (val <= 0) return;
      const bh = (val / maxKm) * plotH;
      ctx.fillStyle = col;
      ctx.fillRect(x, curY - bh, barW, bh);
      curY -= bh;
    });

    if (i % 3 === 0 || i === n - 1) {
      ctx.fillStyle = muted; ctx.textAlign = 'center'; ctx.textBaseline = 'top';
      ctx.fillText(wk.week_start.slice(5), cx, padB + 6);
    }
  });

  canvas.onmousemove = ev => {
    const r = canvas.getBoundingClientRect();
    const idx = Math.floor(((ev.clientX - r.left - padL) / plotW) * n);
    if (idx < 0 || idx >= n) { hideTooltip(); return; }
    const wk = wks[idx];
    showTooltip(ev, `
      <div class="mono" style="font-weight:700;">周起点 ${wk.week_start} (${wk.runs} 跑)</div>
      <div class="mono">周总跑量: <b>${wk.km} km</b> (最长 ${wk.longest_km}km)</div>
      <div class="mono" style="color:#f43f5e">快配 ≤4'30": ${wk.fast_km} km</div>
      <div class="mono" style="color:#f59e0b">稳态 4'30"–5'00": ${wk.moderate_km} km</div>
      <div class="mono" style="color:#10b981">轻松 >5'00": ${Math.max(0, wk.km - wk.fast_km - wk.moderate_km).toFixed(2)} km</div>
    `);
  };
  canvas.onmouseleave = hideTooltip;
}

function drawWorkoutStream() {
  const setup = setupCanvas('workout-stream-canvas', 235);
  if (!setup) return;
  const { canvas, ctx, w, h } = setup;
  const pts = STATE.workoutDetail?.stream || [];
  const muted = cssVar('--muted', '#8fa1b8');
  const grid = cssVar('--border', 'rgba(148,163,184,0.14)');

  if (pts.length < 5) {
    ctx.fillStyle = muted; ctx.font = '13px sans-serif'; ctx.textAlign = 'center';
    ctx.fillText('该记录无逐秒速度/心率流数据', w / 2, h / 2);
    return;
  }

  const padL = 48, padR = 42, padT = 16, padB = h - 26;
  const plotW = w - padL - padR, plotH = padB - padT;
  const tMax = Math.max(1, pts[pts.length - 1].t);
  const xAtT = t => padL + (t / tMax) * plotW;

  const paces = pts.map(p => p.pace_s).filter(v => v && v >= 170 && v <= 520);
  const pFast = Math.min(...paces, 230) - 12; // faster = smaller sec/km = higher on chart!
  const pSlow = Math.max(...paces, 370) + 15;
  const yPace = s => padT + ((s - pFast) / Math.max(1, pSlow - pFast)) * plotH;

  const hrs = pts.map(p => p.hr).filter(Boolean);
  const hrMin = hrs.length ? Math.max(85, Math.min(...hrs) - 10) : 100;
  const hrMax = hrs.length ? Math.max(...hrs) + 8 : 190;
  const yHr = v => padT + ((hrMax - v) / Math.max(1, hrMax - hrMin)) * plotH;

  // Highlight interval fast bouts
  (STATE.workoutDetail?.structure?.bouts || []).forEach(b => {
    if (b.start_s != null && b.end_s != null) {
      const x0 = xAtT(b.start_s), x1 = xAtT(b.end_s);
      ctx.fillStyle = 'rgba(244, 63, 94, 0.14)';
      ctx.fillRect(x0, padT, Math.max(2, x1 - x0), plotH);
    }
  });

  ctx.font = '11px ui-monospace, SFMono-Regular, monospace';
  for (let s = 0; s <= 4; s++) {
    const pv = pFast + (s / 4) * (pSlow - pFast);
    const y = yPace(pv);
    ctx.strokeStyle = grid; ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(w - padR, y); ctx.stroke();
    ctx.fillStyle = '#38bdf8'; ctx.textAlign = 'right'; ctx.textBaseline = 'middle';
    ctx.fillText(fmtPace(pv), padL - 5, y);
  }
  [130, 150, 170, 185].forEach(hv => {
    if (hv >= hrMin && hv <= hrMax) {
      ctx.fillStyle = '#f43f5e'; ctx.textAlign = 'left';
      ctx.fillText(`${hv}`, w - padR + 5, yHr(hv));
    }
  });

  // Pace curve (cyan)
  ctx.beginPath();
  let sp = false;
  pts.forEach(p => {
    if (!p.pace_s || p.pace_s > 540) return;
    const x = xAtT(p.t), y = yPace(Math.min(pSlow, Math.max(pFast, p.pace_s)));
    if (!sp) { ctx.moveTo(x, y); sp = true; } else ctx.lineTo(x, y);
  });
  ctx.strokeStyle = '#38bdf8'; ctx.lineWidth = 1.9; ctx.stroke();

  // HR curve (rose)
  if (hrs.length > 5) {
    ctx.beginPath();
    let sh = false;
    pts.forEach(p => {
      if (!p.hr) return;
      const x = xAtT(p.t), y = yHr(p.hr);
      if (!sh) { ctx.moveTo(x, y); sh = true; } else ctx.lineTo(x, y);
    });
    ctx.strokeStyle = '#f43f5e'; ctx.lineWidth = 1.7; ctx.stroke();
  }

  // X distance / time labels
  ctx.fillStyle = muted; ctx.textAlign = 'center'; ctx.textBaseline = 'top';
  for (let s = 0; s <= 5; s++) {
    const t = (s / 5) * tMax;
    ctx.fillText(`${Math.round(t / 60)}m`, xAtT(t), padB + 6);
  }

  canvas.onmousemove = ev => {
    const r = canvas.getBoundingClientRect();
    const tHover = ((ev.clientX - r.left - padL) / plotW) * tMax;
    const p = pts.reduce((best, cur) => Math.abs(cur.t - tHover) < Math.abs(best.t - tHover) ? cur : best, pts[0]);
    showTooltip(ev, `
      <div class="mono" style="font-weight:700;">用时 ${Math.floor(p.t / 60)}:${String(Math.round(p.t % 60)).padStart(2, '0')} · ${p.km ?? '--'} km</div>
      <div class="mono" style="color:#38bdf8">实时配速: <b>${fmtPace(p.pace_s)}/km</b></div>
      <div class="mono" style="color:#f43f5e">实时心率: <b>${p.hr ?? '--'} bpm</b></div>
      ${p.cadence ? `<div class="mono">步频: ${Math.round(p.cadence)} spm</div>` : ''}
    `);
  };
  canvas.onmouseleave = hideTooltip;
}

function fmtDurationClock(sec) {
  if (!sec || !isFinite(sec)) return '--';
  const sTot = Math.round(sec);
  const h = Math.floor(sTot / 3600);
  const m = Math.floor((sTot % 3600) / 60);
  const s = sTot % 60;
  if (h > 0) return `${h}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
  return `${m}:${String(s).padStart(2, '0')}`;
}

/* ==================== TAB 5: PR WALL, AEROBIC EF, HEATMAP, GEAR & SILHOUETTES ==================== */
async function loadInsights() {
  const url = STATE.isStatic ? './data/insights.json' : './api/insights';
  const data = await fetchJson(url);
  STATE.insights = data;
  if (data.heatmap?.years?.length && !data.heatmap.by_year[STATE.heatmapYear]) {
    STATE.heatmapYear = data.heatmap.years[0].year;
  }
  renderPrAndPredictions(data);
  renderShoeGrid(data.gear);
  renderRouteSilhouettes(data.route_silhouettes || []);
  renderHeatmap();
  requestAnimationFrame(drawEfChart);
}

function renderPrAndPredictions(data) {
  const tbody = document.getElementById('pr-table-body');
  tbody.innerHTML = (data.best_efforts || []).map(row => {
    const at = row.all_time;
    const yt = row.ytd_2026;
    const wid = at?.workout_id || '';
    return `
      <tr class="${wid ? 'clickable-row' : ''}" ${wid ? `onclick="openWorkoutFromPlan('${wid}')"` : ''}>
        <td class="mono" style="font-weight:800;">${row.label}</td>
        <td class="mono">
          <b style="color:var(--emerald); font-size:13.5px;">${at ? fmtDurationClock(at.time_s) : '--'}</b>
          ${at ? `<span style="color:var(--muted); font-size:11px; margin-left:4px;">(${at.day})</span>` : ''}
        </td>
        <td class="mono">${at ? `${fmtPace(at.pace_s_km)}/km` : '--'}${at?.avg_hr ? ` <span style="color:var(--muted)">· ${at.avg_hr}bpm</span>` : ''}</td>
        <td class="mono">
          ${yt ? `<b>${fmtDurationClock(yt.time_s)}</b> <span style="color:var(--muted); font-size:11px;">(${yt.day.slice(5)})</span>` : '--'}
        </td>
      </tr>
    `;
  }).join('');

  const pred = data.predictions || {};
  document.getElementById('pred-sub').textContent =
    `锚定个人半马实绩 · 当前基础体能 ${pred.current_ctl ?? '--'} · 近6周最长跑 ${pred.longest_42d_km ?? '--'} km`;
  document.getElementById('race-pred-grid').innerHTML = (pred.races || []).map(r => `
    <div class="kpi-tile">
      <div class="kpi-name">${r.label}</div>
      <div class="kpi-val mono" style="color:var(--primary); font-size:19px;">${fmtDurationClock(r.pred_s)}</div>
      <div class="kpi-foot mono">${fmtPace(r.pace_s_km)}/km · ${r.target_note}</div>
    </div>
  `).join('');

  const ed = data.eddington || {};
  const nexts = ed.next_targets || [];
  document.getElementById('eddington-box').innerHTML = `
    <div style="display:flex; justify-content:space-between; align-items:center; gap:10px; margin-bottom:8px;">
      <div>
        <div style="font-weight:800; font-size:15px;">🏅 爱丁顿耐力勋章 · <span class="mono" style="color:var(--emerald); font-size:20px;">E = ${ed.current_e ?? 0}</span></div>
        <div style="font-size:12px; color:var(--muted);">生涯累计已有 <b>${ed.current_e ?? 0}</b> 天单日跑满 <b>≥ ${ed.current_e ?? 0} km</b>（总出勤 ${ed.total_run_days ?? 0} 天）</div>
      </div>
    </div>
    <div style="display:flex; flex-direction:column; gap:6px;">
      ${nexts.slice(0, 2).map(nx => {
        const pct = Math.min(100, Math.round((nx.have_days / nx.target_e) * 100));
        return `
          <div style="font-size:12px;">
            <div style="display:flex; justify-content:space-between; margin-bottom:2px;" class="mono">
              <span>冲击 <b>E = ${nx.target_e}</b> (≥${nx.target_e}km)</span>
              <span style="color:var(--emerald);">已完成 ${nx.have_days}/${nx.target_e} 天 · 仅差 <b>${nx.need_more_days}</b> 次！</span>
            </div>
            <div class="bar-track"><div class="bar-fill" style="width:${pct}%; background:var(--emerald);"></div></div>
          </div>
        `;
      }).join('')}
    </div>
  `;
}

function setEfMode(mode) {
  STATE.efMode = mode;
  document.querySelectorAll('#ef-mode-group .seg-btn').forEach(b => b.classList.toggle('active', b.dataset.ef === mode));
  document.getElementById('ef-sub').textContent = mode === 'pace'
    ? '追踪每次稳态有氧跑「折合 145bpm 心率下的等效配速」—— 越往上代表同样心率跑得越快！'
    : '追踪心脏每跳动 1 次身体向前推进的米数（速度 ÷ 心率）—— 直观反映每搏输出量与跑步经济性进化';
  drawEfChart();
}

function drawEfChart() {
  const setup = setupCanvas('ef-canvas', 235);
  if (!setup || !STATE.insights) return;
  const { canvas, ctx, w, h } = setup;
  const pts = STATE.insights.aerobic_efficiency || [];
  if (pts.length < 3) return;

  const muted = cssVar('--muted', '#8fa1b8');
  const grid = cssVar('--border', 'rgba(148,163,184,0.14)');
  const cTrend = cssVar('--emerald', '#10b981');
  const cDot = cssVar('--primary', '#38bdf8');
  const isPace = STATE.efMode === 'pace';

  const padL = 52, padR = 20, padT = 16, padB = h - 26;
  const plotW = w - padL - padR, plotH = padB - padT;
  const n = pts.length;
  const xAt = i => padL + (i / (n - 1)) * plotW;

  const rawVals = pts.map(p => isPace ? p.equiv_pace_145_s : p.meters_per_beat);
  const vMin = Math.min(...rawVals) - (isPace ? 10 : 0.04);
  const vMax = Math.max(...rawVals) + (isPace ? 10 : 0.04);
  // For pace, smaller seconds (faster) is HIGHER on Y!
  const yAt = v => isPace
    ? padT + ((v - vMin) / Math.max(1, vMax - vMin)) * plotH
    : padT + ((vMax - v) / Math.max(0.01, vMax - vMin)) * plotH;

  ctx.font = '11.5px ui-monospace, SFMono-Regular, monospace';
  for (let s = 0; s <= 4; s++) {
    const val = vMin + (s / 4) * (vMax - vMin);
    const y = yAt(val);
    ctx.strokeStyle = grid; ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(w - padR, y); ctx.stroke();
    ctx.fillStyle = muted; ctx.textAlign = 'right'; ctx.textBaseline = 'middle';
    ctx.fillText(isPace ? fmtPace(val) : `${val.toFixed(2)}m`, padL - 6, y);
  }

  // Individual run scatter dots
  pts.forEach((p, i) => {
    const val = isPace ? p.equiv_pace_145_s : p.meters_per_beat;
    ctx.fillStyle = cDot; ctx.globalAlpha = 0.42;
    ctx.beginPath(); ctx.arc(xAt(i), yAt(val), 3.0, 0, Math.PI * 2); ctx.fill();
  });
  ctx.globalAlpha = 1;

  // 10-run rolling median trend line
  ctx.beginPath();
  pts.forEach((p, i) => {
    const rv = isPace ? p.rolling_pace_145_s : p.rolling_mpb;
    if (i === 0) ctx.moveTo(xAt(i), yAt(rv)); else ctx.lineTo(xAt(i), yAt(rv));
  });
  ctx.strokeStyle = cTrend; ctx.lineWidth = 2.6; ctx.stroke();

  // X date labels
  ctx.fillStyle = muted; ctx.textAlign = 'center'; ctx.textBaseline = 'top';
  const step = Math.max(1, Math.floor(n / 8));
  for (let i = 0; i < n; i += step) ctx.fillText(pts[i].day.slice(2, 7), xAt(i), padB + 6);

  canvas.onmousemove = ev => {
    const r = canvas.getBoundingClientRect();
    const idx = Math.round(((ev.clientX - r.left - padL) / plotW) * (n - 1));
    if (idx < 0 || idx >= n) { hideTooltip(); return; }
    const p = pts[idx];
    showTooltip(ev, `
      <div class="mono" style="font-weight:700;">${p.day} · ${p.km} km</div>
      <div class="mono">实跑配速/心率: <b>${fmtPace(p.pace_s_km)}/km</b> @ <b>${p.avg_hr} bpm</b></div>
      <div class="mono" style="color:${cTrend}">145bpm等效配速: <b>${fmtPace(p.equiv_pace_145_s)}/km</b> (近10跑均值 ${fmtPace(p.rolling_pace_145_s)})</div>
      <div class="mono">每搏推进距离: <b>${p.meters_per_beat} 米/跳</b></div>
      <div style="color:var(--muted); font-size:11px; margin-top:2px;">点击查看当场逐秒曲线</div>
    `);
  };
  canvas.onmouseleave = hideTooltip;
  canvas.onclick = ev => {
    const r = canvas.getBoundingClientRect();
    const idx = Math.round(((ev.clientX - r.left - padL) / plotW) * (n - 1));
    if (idx >= 0 && idx < n) openWorkoutFromPlan(pts[idx].id);
  };
}

function setHeatmapYear(yr) {
  STATE.heatmapYear = String(yr);
  renderHeatmap();
}

function renderHeatmap() {
  const hm = STATE.insights?.heatmap;
  if (!hm) return;
  const years = hm.years || [];
  const yr = STATE.heatmapYear;
  document.getElementById('heatmap-year-group').innerHTML = years.map(y =>
    `<button class="seg-btn ${y.year === yr ? 'active' : ''}" onclick="setHeatmapYear('${y.year}')">${y.year}</button>`
  ).join('');

  const yStat = years.find(y => y.year === yr) || {};
  document.getElementById('heatmap-year-stat').textContent =
    `${yr} 年累计 ${yStat.total_km ?? 0} km · 出勤 ${yStat.run_days ?? 0} 天 · 活跃 ${yStat.active_weeks ?? 0} 周 · 质量课 ${yStat.quality_days ?? 0} 次 · 最长连跑 ${yStat.max_day_streak ?? 0} 天`;

  const dayMap = hm.by_year[yr] || {};
  // Build SVG 53 weeks x 7 days GitHub-style contribution calendar
  const jan1 = new Date(`${yr}-01-01T00:00:00Z`);
  const dec31 = new Date(`${yr}-12-31T00:00:00Z`);
  const startOffset = (jan1.getUTCDay() + 6) % 7; // Monday=0 .. Sunday=6
  const cell = 14, gap = 3, step = cell + gap;
  const leftPad = 32, topPad = 20;

  let rects = '';
  let monthLabels = '';
  let lastMonth = -1;
  let cur = new Date(jan1);
  let dayIdx = 0;

  while (cur <= dec31) {
    const iso = cur.toISOString().slice(0, 10);
    const col = Math.floor((startOffset + dayIdx) / 7);
    const row = (startOffset + dayIdx) % 7;
    const x = leftPad + col * step;
    const y = topPad + row * step;

    const m = cur.getUTCMonth();
    if (m !== lastMonth && row <= 2) {
      monthLabels += `<text x="${x}" y="13" fill="var(--muted)" font-size="11" font-family="ui-monospace,monospace">${m + 1}月</text>`;
      lastMonth = m;
    }

    const rec = dayMap[iso];
    let fill = 'rgba(148,163,184,0.12)';
    if (rec) {
      if (rec.is_quality) fill = '#f43f5e';
      else if (rec.km >= 15) fill = '#10b981';
      else if (rec.km >= 9) fill = 'rgba(16,185,129,0.75)';
      else fill = 'rgba(16,185,129,0.42)';
    }
    const clickAttr = rec ? `onclick="openWorkoutFromPlan('${rec.id}')" style="cursor:pointer"` : '';
    const dataAttr = rec ? `data-iso="${iso}" data-km="${rec.km}" data-sum="${(rec.summary || '').replace(/"/g, '&quot;')}"` : `data-iso="${iso}"`;
    rects += `<rect x="${x}" y="${y}" width="${cell}" height="${cell}" rx="3" fill="${fill}" class="hm-cell" ${dataAttr} ${clickAttr} />`;

    cur.setUTCDate(cur.getUTCDate() + 1);
    dayIdx += 1;
  }

  const totalCols = Math.ceil((startOffset + dayIdx) / 7);
  const svgW = leftPad + totalCols * step + 10;
  const svgH = topPad + 7 * step + 6;
  const wdLabels = ['一', '', '三', '', '五', '', '日'].map((t, r) =>
    t ? `<text x="6" y="${topPad + r * step + 11}" fill="var(--muted)" font-size="11">${t}</text>` : ''
  ).join('');

  const container = document.getElementById('heatmap-container');
  container.innerHTML = `<svg width="${svgW}" height="${svgH}" style="display:block;">${monthLabels}${wdLabels}${rects}</svg>`;

  container.querySelectorAll('.hm-cell').forEach(el => {
    el.addEventListener('mousemove', ev => {
      const iso = el.getAttribute('data-iso');
      const km = el.getAttribute('data-km');
      const sum = el.getAttribute('data-sum');
      showTooltip(ev, km
        ? `<div class="mono"><b>${iso}</b> · <b style="color:#10b981">${km} km</b></div><div style="font-size:11.5px; color:var(--muted);">${sum} (点击查看曲线)</div>`
        : `<div class="mono">${iso} · 休息日</div>`
      );
    });
    el.addEventListener('mouseleave', hideTooltip);
  });
}

function renderShoeGrid(gear) {
  const shoes = gear?.shoes || [];
  const addBtn = document.getElementById('add-shoe-btn');
  if (addBtn && STATE.isStatic) addBtn.style.display = 'none';

  document.getElementById('shoe-grid').innerHTML = shoes.map(sh => {
    const barCol = sh.wear_pct >= 92 ? 'var(--rose)' : (sh.wear_pct >= 75 ? 'var(--amber)' : sh.color || 'var(--emerald)');
    const pillCls = sh.retired ? 'pill-amber' : (sh.wear_pct >= 92 ? 'pill-rose' : 'pill-emerald');
    const shoeJson = encodeURIComponent(JSON.stringify(sh));
    return `
      <div class="shoe-card ${sh.retired ? 'retired' : ''}">
        <div>
          <div style="display:flex; justify-content:space-between; align-items:flex-start; gap:8px;">
            <div>
              <div style="font-weight:700; font-size:14.5px;">👟 ${sh.name}</div>
              <div style="font-size:12px; color:var(--muted);">${sh.role || '跑步轮换'} · 启用自 ${sh.since}</div>
            </div>
            <span class="pill ${pillCls}" style="font-size:11.5px;">${sh.status}</span>
          </div>

          <div style="display:flex; justify-content:space-between; align-items:baseline; margin:12px 0 5px;" class="mono">
            <span style="font-size:22px; font-weight:800;">${sh.total_km} <span style="font-size:13px; font-weight:500; color:var(--muted);">/ ${sh.max_km} km</span></span>
            <span style="font-size:12px; color:var(--muted);">剩余 ${sh.remaining_km} km (${sh.wear_pct}%)</span>
          </div>
          <div class="bar-track" style="height:8px;"><div class="bar-fill" style="width:${Math.min(100, sh.wear_pct)}%; background:${barCol};"></div></div>
        </div>

        <div style="display:flex; justify-content:space-between; align-items:center; padding-top:8px; border-top:1px solid var(--border); font-size:12px; color:var(--muted);" class="mono">
          <span>${sh.runs_count} 跑 · 均配 ${sh.avg_pace_s_km ? fmtPace(sh.avg_pace_s_km) : '--'} · ${sh.avg_hr ? sh.avg_hr + 'bpm' : '--'}</span>
          ${!STATE.isStatic ? `<button class="btn" style="padding:2px 8px; font-size:11.5px;" onclick="editShoe('${shoeJson}')">编辑</button>` : ''}
        </div>
      </div>
    `;
  }).join('');
}

function openShoeModal(sh = null) {
  if (STATE.isStatic) {
    showToast('当前为 GitHub Pages 只读在线版，请在本地环境编辑跑鞋后同步发布');
    return;
  }
  document.getElementById('shoe-id').value = sh?.id || '';
  document.getElementById('shoe-name').value = sh?.name || '';
  document.getElementById('shoe-role').value = sh?.role || '日常有氧缓冲';
  document.getElementById('shoe-since').value = sh?.since || '2026-08-01';
  document.getElementById('shoe-max-km').value = sh?.max_km ?? 700;
  document.getElementById('shoe-init-km').value = sh?.initial_km ?? 0;
  const types = new Set(sh?.auto_types || ['easy']);
  document.querySelectorAll('#shoe-types-checks input[type="checkbox"]').forEach(cb => {
    cb.checked = types.has(cb.value);
  });
  document.getElementById('shoe-modal').classList.add('open');
}

function editShoe(encoded) {
  openShoeModal(JSON.parse(decodeURIComponent(encoded)));
}

function closeShoeModal() {
  document.getElementById('shoe-modal').classList.remove('open');
}

async function saveShoeForm() {
  const autoTypes = Array.from(document.querySelectorAll('#shoe-types-checks input:checked')).map(cb => cb.value);
  const shoe = {
    id: document.getElementById('shoe-id').value || undefined,
    name: document.getElementById('shoe-name').value.trim() || '主力跑鞋',
    role: document.getElementById('shoe-role').value.trim(),
    since: document.getElementById('shoe-since').value || '2026-08-01',
    max_km: Number(document.getElementById('shoe-max-km').value) || 700,
    initial_km: Number(document.getElementById('shoe-init-km').value) || 0,
    auto_types: autoTypes,
  };
  const res = await fetchJson('./api/gear/update', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ action: 'upsert_shoe', shoe }),
  });
  STATE.insights.gear = res.gear;
  renderShoeGrid(res.gear);
  closeShoeModal();
  showToast('已保存跑鞋配置并重新统计里程');
}

function renderRouteSilhouettes(items) {
  const strokeFor = t => {
    if (['interval', 'race', 'time_trial_or_fast_tempo'].includes(t)) return '#f43f5e';
    if (['lsd', 'tempo', 'steady_mp'].includes(t)) return '#f59e0b';
    return '#10b981';
  };
  document.getElementById('silhouette-grid').innerHTML = items.map(it => {
    const col = strokeFor(it.type);
    const ptsAttr = (it.path || []).map(p => `${(p[0] * 100).toFixed(1)},${(p[1] * 100).toFixed(1)}`).join(' ');
    return `
      <div class="silhouette-tile" onclick="openWorkoutFromPlan('${it.id}')">
        <svg viewBox="0 0 100 100" width="96" height="96" style="overflow:visible;">
          <polyline points="${ptsAttr}" fill="none" stroke="${col}" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"
            style="filter: drop-shadow(0 0 4px ${col}66);" />
        </svg>
        <div class="mono" style="font-weight:700; font-size:12.5px; margin-top:4px;">${it.km} km <span style="color:var(--muted); font-weight:400;">· ${fmtPace(it.pace_s_km)}</span></div>
        <div class="mono" style="font-size:11px; color:var(--subtle);">${it.day}</div>
      </div>
    `;
  }).join('');
}

/* ==================== LIVE CLOUD SYNC ==================== */
async function triggerSync() {
  const btn = document.getElementById('sync-btn');
  btn.disabled = true;
  btn.textContent = '⏳ 正在同步华为与Intervals...';
  showToast('已启动后台云端增量同步（约需 35–50 秒）...');
  try {
    await fetchJson('/api/sync', { method: 'POST', body: '{}' });
    const poll = setInterval(async () => {
      const st = await fetchJson('/api/sync/status');
      if (!st.live_job.running) {
        clearInterval(poll);
        btn.disabled = false;
        btn.textContent = '🔄 同步手表与云端';
        if (st.live_job.error) {
          showToast(`同步提示：${st.live_job.error}`, 5000);
        } else {
          showToast('✅ 最新手表与训练数据同步完成！已自动刷新图表');
          await loadOverview(null);
          if (STATE.activeTab === 'sleep') loadSleepDetail(null);
          if (STATE.activeTab === 'workouts') loadWorkouts(STATE.selectedWorkoutId);
        }
      }
    }, 2500);
  } catch (e) {
    btn.disabled = false;
    btn.textContent = '🔄 同步手表与云端';
    showToast(`触发同步失败：${e.message}`, 4500);
  }
}

/* ==================== BOOTSTRAP ==================== */
(async function init() {
  if (localStorage.getItem('runner_theme') === 'light') {
    document.documentElement.classList.add('light');
    document.getElementById('theme-btn').textContent = '🌙';
  }
  window.addEventListener('resize', () => redrawActiveCharts());

  // Auto-detect Live Local Python Server vs GitHub Pages Static Hosting
  try {
    const probe = await fetch('./api/sync/status', { cache: 'no-store' });
    const ct = probe.headers.get('content-type') || '';
    STATE.isStatic = !(probe.ok && ct.includes('application/json'));
  } catch (_) {
    STATE.isStatic = true;
  }

  if (STATE.isStatic) {
    const syncBtn = document.getElementById('sync-btn');
    if (syncBtn) syncBtn.style.display = 'none';
  }

  if ('serviceWorker' in navigator) {
    navigator.serviceWorker.register('./sw.js').catch(() => {});
  }

  loadOverview(null).catch(err => {
    document.getElementById('sync-caption').textContent = `加载失败: ${err.message}`;
  });
})();
