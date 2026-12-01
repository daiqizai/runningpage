"""Extract second-by-second pace zones, fast bouts, and workout classification from activity streams."""
import json
import statistics

RUN_SPORTS = {'Run', 'TrailRun', 'VirtualRun'}

STRUCTURE_SCHEMA = """
CREATE TABLE IF NOT EXISTS workout_structure(
    workout TEXT PRIMARY KEY,
    source_sig TEXT NOT NULL,
    workout_type TEXT NOT NULL,
    structure_summary TEXT,
    rep_count INTEGER NOT NULL DEFAULT 0,
    fast_km REAL NOT NULL DEFAULT 0,
    moderate_km REAL NOT NULL DEFAULT 0,
    easy_km REAL NOT NULL DEFAULT 0,
    bouts_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_workout_structure_type ON workout_structure(workout_type);
"""


def fmt_pace(sec_per_km):
    if not sec_per_km or sec_per_km <= 0:
        return None
    s = int(round(sec_per_km))
    return f"{s // 60}'{s % 60:02d}\"/km"


def fmt_dist(m):
    if m >= 950:
        km = round(m / 1000.0, 2)
        return f"{km:g}km"
    return f"{int(round(m, -1))}m"


def analyze_stream(times, velocities, heartrates, cadences, total_km, moving_s):
    n = len(times)
    if n < 10 or len(velocities) != n:
        return None

    # 5-point centered smoothing on velocity_smooth to suppress 1s GPS jitter
    smooth_v = [0.0] * n
    for i in range(n):
        lo = max(0, i - 2)
        hi = min(n, i + 3)
        vals = [velocities[k] for k in range(lo, hi) if velocities[k] is not None]
        smooth_v[i] = sum(vals) / len(vals) if vals else 0.0

    zones = {'r': 0.0, 'i': 0.0, 't': 0.0, 'm': 0.0, 'e': 0.0}
    raw_bouts = []

    in_bout = False
    b_start_idx = 0
    b_start_t = 0
    b_dur = 0.0
    b_dist = 0.0
    slow_gap_t = 0.0
    slow_gap_dist = 0.0
    last_fast_idx = 0
    last_fast_t = 0

    # Hysteresis thresholds:
    # Enter fast bout at <= 4:27/km (v >= 3.745 m/s)
    # Exit fast bout only when velocity stays < 3.40 m/s (> 4:54/km) for >= 18s
    ENTER_V = 3.745
    EXIT_V = 3.40

    for i in range(1, n):
        dt = times[i] - times[i - 1]
        if dt <= 0 or dt > 12:
            continue
        v = smooth_v[i]
        raw_v = velocities[i] if velocities[i] is not None else v
        if raw_v >= 0.5:
            dm = raw_v * dt / 1000.0
            if v > 4.444:
                zones['r'] += dm
            elif v > 4.082:
                zones['i'] += dm
            elif v > 3.704:
                zones['t'] += dm
            elif v > 3.333:
                zones['m'] += dm
            else:
                zones['e'] += dm

        if not in_bout:
            if v >= ENTER_V:
                in_bout = True
                b_start_idx = i - 1
                b_start_t = times[i - 1]
                b_dur = float(dt)
                b_dist = max(raw_v, v) * dt
                slow_gap_t = 0.0
                slow_gap_dist = 0.0
                last_fast_idx = i
                last_fast_t = times[i]
        else:
            if v >= EXIT_V:
                b_dur += slow_gap_t + dt
                b_dist += slow_gap_dist + max(raw_v, v) * dt
                slow_gap_t = 0.0
                slow_gap_dist = 0.0
                last_fast_idx = i
                last_fast_t = times[i]
            else:
                slow_gap_t += dt
                slow_gap_dist += max(0.0, raw_v) * dt
                if slow_gap_t >= 18:
                    raw_bouts.append((b_start_idx, last_fast_idx, b_start_t, last_fast_t, b_dur, b_dist))
                    in_bout = False
                    slow_gap_t = 0.0
                    slow_gap_dist = 0.0

    if in_bout:
        raw_bouts.append((b_start_idx, last_fast_idx, b_start_t, last_fast_t, b_dur, b_dist))

    bouts = []
    for s_idx, e_idx, s_t, e_t, dur, dist in raw_bouts:
        if dur < 16 or dist < 75:
            continue
        pace_s = dur / (dist / 1000.0)
        if pace_s > 268:
            continue
        hrs = [heartrates[k] for k in range(s_idx, min(e_idx + 1, len(heartrates))) if heartrates and heartrates[k] and heartrates[k] > 60]
        cads = [cadences[k] * 2 if cadences[k] < 120 else cadences[k]
                for k in range(s_idx, min(e_idx + 1, len(cadences))) if cadences and cadences[k] and cadences[k] > 50]
        bouts.append({
            'start_s': int(round(s_t)),
            'end_s': int(round(e_t)),
            'duration_s': int(round(dur)),
            'distance_m': int(round(dist)),
            'pace_s_km': round(pace_s, 1),
            'pace': fmt_pace(pace_s),
            'avg_hr': round(statistics.mean(hrs), 1) if hrs else None,
            'max_hr': int(max(hrs)) if hrs else None,
            'avg_cadence': round(statistics.mean(cads), 1) if cads else None,
            'rest_after_s': None,
        })

    for idx in range(len(bouts)):
        bouts[idx]['rep'] = idx + 1
        if idx + 1 < len(bouts):
            bouts[idx]['rest_after_s'] = max(0, bouts[idx + 1]['start_s'] - bouts[idx]['end_s'])

    fast_km = round(zones['r'] + zones['i'] + zones['t'], 2)
    mod_km = round(zones['m'], 2)
    easy_km = round(zones['e'], 2)
    tot_km = max(fast_km + mod_km + easy_km, total_km or 0.01)
    whole_pace = (moving_s / total_km) if (total_km and moving_s) else None

    nb = len(bouts)
    med_dist = statistics.median([b['distance_m'] for b in bouts]) if bouts else 0
    sum_bout_km = sum(b['distance_m'] for b in bouts) / 1000.0
    rests = [b['rest_after_s'] for b in bouts[:-1] if b['rest_after_s'] is not None]
    med_rest = int(round(statistics.median(rests))) if rests else 0

    # Classification
    if tot_km >= 18.0 and whole_pace and whole_pace <= 268:
        wtype = 'race'
    elif tot_km >= 4.5 and fast_km / tot_km >= 0.85 and nb <= 2:
        wtype = 'time_trial_or_fast_tempo'
    elif nb >= 3 and med_dist < 330 and easy_km / tot_km >= 0.60:
        wtype = 'easy_with_strides'
    elif (nb >= 3 and sum_bout_km >= 1.2) or (nb == 2 and med_dist >= 1200 and med_rest >= 40):
        wtype = 'interval'
    elif fast_km >= 2.8 or (tot_km >= 3.0 and fast_km / tot_km >= 0.35):
        wtype = 'tempo'
    elif tot_km >= 16.0:
        wtype = 'lsd'
    elif mod_km / tot_km >= 0.45:
        wtype = 'steady_mp'
    else:
        wtype = 'easy'

    # Concise summary string
    if wtype == 'race':
        summary = f"半马/长距离竞速 {total_km:.2f}km @ {fmt_pace(whole_pace)}"
    elif wtype == 'easy_with_strides':
        avg_p = statistics.mean([b['pace_s_km'] for b in bouts])
        summary = f"有氧跑 + {nb}×{fmt_dist(med_dist)} 冲刺 (均 {fmt_pace(avg_p)})"
    elif wtype == 'interval':
        if nb <= 4:
            parts = ', '.join(f"{fmt_dist(b['distance_m'])}@{b['pace'][:-3]}" for b in bouts)
            rest_str = f" (间休~{med_rest}s)" if med_rest else ""
            summary = f"间歇 {nb}组: {parts}{rest_str}"
        else:
            avg_p = sum(b['duration_s'] for b in bouts) / sum_bout_km
            rest_str = f" (间休~{med_rest}s)" if med_rest else ""
            summary = f"间歇 {nb}×{fmt_dist(med_dist)} @ {fmt_pace(avg_p)}{rest_str}"
    elif wtype in ('tempo', 'time_trial_or_fast_tempo'):
        main_b = max(bouts, key=lambda x: x['distance_m']) if bouts else None
        if main_b and main_b['distance_m'] >= 2000:
            summary = f"阈值/节奏主课 {fmt_dist(main_b['distance_m'])} @ {main_b['pace']}"
        else:
            summary = f"节奏跑 (快配速累计 {fast_km:.1f}km)"
    elif wtype == 'lsd':
        extra = f"，含快跑 {fast_km:.1f}km" if fast_km >= 1.5 else ""
        summary = f"有氧长距离 {total_km:.1f}km @ {fmt_pace(whole_pace)}{extra}"
    elif wtype == 'steady_mp':
        summary = f"中速稳态跑 (M配速 {mod_km:.1f}km / 总 {total_km:.1f}km)"
    else:
        summary = f"轻松有氧跑 {total_km:.1f}km @ {fmt_pace(whole_pace)}"

    return {
        'workout_type': wtype,
        'structure_summary': summary,
        'rep_count': nb,
        'fast_km': fast_km,
        'moderate_km': mod_km,
        'easy_km': easy_km,
        'pace_zones_km': {k: round(v, 2) for k, v in zones.items()},
        'bouts': bouts,
    }


def ensure_structure_schema(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='workout_structure'").fetchone():
        for stmt in STRUCTURE_SCHEMA.strip().split(';'):
            if stmt.strip():
                db.execute(stmt)


def update_workout_structures(db, *, commit=False):
    ensure_structure_schema(db)
    existing = dict(db.execute('SELECT workout, source_sig FROM workout_structure').fetchall())

    workouts = db.execute("""
        SELECT w.id, w.sport, w.distance_m, w.moving_s, w.elapsed_s, w.intervals_id, w.huawei_row,
               (SELECT sha256 FROM intervals_files f WHERE f.activity = w.intervals_id AND f.kind = 'streams')
        FROM workouts w
    """).fetchall()

    live_ids = {r[0] for r in workouts}
    stale = set(existing) - live_ids
    if stale:
        db.executemany('DELETE FROM workout_structure WHERE workout = ?', [(wid,) for wid in stale])

    to_process = []
    for wid, sport, dist_m, mov_s, elap_s, aid, hw_row, stream_sha in workouts:
        sig = f"{sport}:{round(dist_m or 0)}:{round(mov_s or elap_s or 0)}:{aid or ''}:{stream_sha or ''}:{hw_row or ''}"
        if existing.get(wid) != sig:
            to_process.append((wid, sport, dist_m, mov_s or elap_s, aid, sig))

    if not to_process:
        return 0

    batch = []
    for wid, sport, dist_m, dur_s, aid, sig in to_process:
        total_km = (dist_m or 0) / 1000.0
        if sport not in RUN_SPORTS:
            batch.append((wid, sig, 'cross_training', f"{sport} ({total_km:.1f}km)" if total_km else sport, 0, 0.0, 0.0, 0.0, None))
            continue

        parsed = None
        if aid:
            st = {
                name: json.loads(sj).get('data') or []
                for name, sj in db.execute(
                    "SELECT name, stream_json FROM intervals_streams WHERE activity = ? AND name IN ('time','velocity_smooth','heartrate','cadence')",
                    (aid,),
                )
            }
            if st.get('time') and st.get('velocity_smooth'):
                parsed = analyze_stream(
                    st['time'], st['velocity_smooth'], st.get('heartrate') or [], st.get('cadence') or [],
                    total_km, dur_s,
                )

        if parsed is None:
            wp = (dur_s / total_km) if (total_km and dur_s) else None
            wtype = 'lsd' if total_km >= 16.0 else ('tempo' if wp and wp <= 268 else ('steady_mp' if wp and wp <= 300 else 'easy'))
            batch.append((wid, sig, wtype, f"{wtype} {total_km:.1f}km", 0, 0.0, 0.0, round(total_km, 2), None))
        else:
            payload = json.dumps({'pace_zones_km': parsed['pace_zones_km'], 'bouts': parsed['bouts']}, ensure_ascii=False, separators=(',', ':'))
            batch.append((
                wid, sig, parsed['workout_type'], parsed['structure_summary'],
                parsed['rep_count'], parsed['fast_km'], parsed['moderate_km'], parsed['easy_km'], payload,
            ))

    db.executemany("""
        INSERT OR REPLACE INTO workout_structure(
            workout, source_sig, workout_type, structure_summary, rep_count, fast_km, moderate_km, easy_km, bouts_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, batch)
    if commit:
        db.commit()
    return len(batch)
