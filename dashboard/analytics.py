#!/usr/bin/env python3
"""Advanced endurance analytics: PR scanner, Aerobic Efficiency, Decoupling, Heatmap, Eddington, Gear & Privacy-Safe Route Silhouettes."""
from __future__ import annotations

import datetime as dt
import json
import math
import os
import sqlite3
import statistics
from collections import defaultdict
from pathlib import Path

PR_DISTANCES = [
    ("400m", 400.0, 62.0),       # min plausible seconds (~2'35"/km cap against GPS teleport)
    ("1km", 1000.0, 175.0),      # min plausible ~2'55"/km
    ("3km", 3000.0, 600.0),      # min plausible ~3'20"/km
    ("5km", 5000.0, 1050.0),     # min plausible ~3'30"/km
    ("10km", 10000.0, 2220.0),   # min plausible ~3'42"/km
    ("15km", 15000.0, 3450.0),   # min plausible ~3'50"/km
    ("半马", 21097.5, 5000.0),    # min plausible ~3'57"/km
]

_ANALYTICS_CACHE: dict = {"sig": None, "payload": None}


def default_gear_config() -> dict:
    return {
        "shoes": [
            {
                "id": "shoe-daily",
                "name": "日常有氧缓冲慢跑鞋",
                "brand": "主力慢跑轮换",
                "role": "有氧 / 长距离保护",
                "since": "2026-08-01",
                "max_km": 800,
                "initial_km": 0,
                "auto_types": ["easy", "lsd", "steady_mp"],
                "retired": False,
                "color": "#10b981",
            },
            {
                "id": "shoe-tempo",
                "name": "速度训练 / 间歇训鞋",
                "brand": "轻量竞速训练",
                "role": "间歇 / 阈值 / 冲刺",
                "since": "2026-05-01",
                "max_km": 650,
                "initial_km": 0,
                "auto_types": ["interval", "tempo", "easy_with_strides"],
                "retired": False,
                "color": "#f59e0b",
            },
            {
                "id": "shoe-race",
                "name": "比赛碳板竞速鞋",
                "brand": "马拉松竞速",
                "role": "半马比赛 / 计时测试",
                "since": "2026-01-01",
                "max_km": 500,
                "initial_km": 0,
                "auto_types": ["race", "time_trial_or_fast_tempo"],
                "retired": False,
                "color": "#f43f5e",
            },
        ],
        "workout_overrides": {},
    }


def resolve_gear_path(db_path: Path) -> Path:
    env_p = os.environ.get("GEAR_CONFIG_FILE")
    return Path(env_p).resolve() if env_p else (db_path.parent / "gear.json")


def load_gear(gear_path: Path) -> dict:
    if not gear_path.exists():
        cfg = default_gear_config()
        try:
            save_gear(gear_path, cfg)
        except OSError:
            pass
        return cfg
    return json.loads(gear_path.read_text("utf-8"))


def save_gear(gear_path: Path, cfg: dict) -> None:
    tmp = gear_path.with_name(f"{gear_path.name}.tmp-{os.getpid()}")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", "utf-8")
    os.replace(tmp, gear_path)


def compute_gear_stats(conn: sqlite3.Connection, gear_path: Path) -> dict:
    cfg = load_gear(gear_path)
    shoes = cfg.get("shoes") or []
    overrides = cfg.get("workout_overrides") or {}

    runs = conn.execute(
        """
        SELECT w.id, w.day, w.distance_m, w.moving_s, w.elapsed_s, w.avg_hr,
               coalesce(s.workout_type, 'easy') wtype
        FROM workouts w LEFT JOIN workout_structure s ON s.workout=w.id
        WHERE w.sport IN ('Run','TrailRun','VirtualRun') AND w.distance_m >= 500
        ORDER BY w.day, w.local_start
        """
    ).fetchall()

    stats_by_id = {
        sh["id"]: {
            **sh,
            "logged_km": 0.0,
            "runs_count": 0,
            "total_dist_m": 0.0,
            "total_mov_s": 0.0,
            "hr_sum": 0.0,
            "hr_cnt": 0,
            "last_used": None,
        }
        for sh in shoes
    }

    for r in runs:
        wid = r["id"]
        day = r["day"]
        wtype = r["wtype"]
        chosen_id = overrides.get(wid)
        if not chosen_id or chosen_id not in stats_by_id:
            # Match first active shoe whose since <= day and wtype in auto_types
            for sh in shoes:
                if sh.get("retired"):
                    continue
                if day >= (sh.get("since") or "2000-01-01") and wtype in (sh.get("auto_types") or []):
                    chosen_id = sh["id"]
                    break
        if not chosen_id or chosen_id not in stats_by_id:
            continue
        st = stats_by_id[chosen_id]
        dist_m = float(r["distance_m"] or 0.0)
        mov_s = float(r["moving_s"] or r["elapsed_s"] or 0.0)
        st["logged_km"] += dist_m / 1000.0
        st["runs_count"] += 1
        st["total_dist_m"] += dist_m
        st["total_mov_s"] += mov_s
        if r["avg_hr"] and r["avg_hr"] > 80:
            st["hr_sum"] += float(r["avg_hr"])
            st["hr_cnt"] += 1
        st["last_used"] = day

    out_shoes = []
    for sh in shoes:
        st = stats_by_id[sh["id"]]
        total_km = round(float(sh.get("initial_km") or 0.0) + st["logged_km"], 1)
        max_km = max(100, int(sh.get("max_km") or 700))
        pct = round(total_km / max_km * 100.0, 1)
        avg_pace = round(st["total_mov_s"] / (st["total_dist_m"] / 1000.0), 1) if st["total_dist_m"] >= 1000 else None
        avg_hr = round(st["hr_sum"] / st["hr_cnt"]) if st["hr_cnt"] > 0 else None
        status = "已退役" if sh.get("retired") else ("建议更换" if pct >= 92 else ("黄金期" if pct >= 15 else "新鞋磨合"))
        out_shoes.append({
            "id": sh["id"],
            "name": sh["name"],
            "brand": sh.get("brand") or "",
            "role": sh.get("role") or "",
            "since": sh.get("since") or "2026-01-01",
            "max_km": max_km,
            "initial_km": float(sh.get("initial_km") or 0.0),
            "total_km": total_km,
            "wear_pct": pct,
            "remaining_km": round(max(0.0, max_km - total_km), 1),
            "runs_count": st["runs_count"],
            "avg_pace_s_km": avg_pace,
            "avg_hr": avg_hr,
            "last_used": st["last_used"],
            "auto_types": sh.get("auto_types") or [],
            "retired": bool(sh.get("retired")),
            "status": status,
            "color": sh.get("color") or "#38bdf8",
        })

    return {"shoes": out_shoes}


def update_gear_config(gear_path: Path, body: dict) -> None:
    cfg = load_gear(gear_path)
    shoes = cfg.setdefault("shoes", [])
    action = body.get("action")
    if action == "upsert_shoe":
        item = body["shoe"]
        sid = str(item.get("id") or f"shoe-{int(dt.datetime.now().timestamp())}")
        entry = {
            "id": sid,
            "name": str(item.get("name") or "未命名跑鞋")[:50],
            "brand": str(item.get("brand") or "")[:40],
            "role": str(item.get("role") or "")[:40],
            "since": str(item.get("since") or "2026-01-01")[:10],
            "max_km": max(100, min(3000, int(item.get("max_km") or 700))),
            "initial_km": max(0.0, round(float(item.get("initial_km") or 0.0), 1)),
            "auto_types": [str(x) for x in (item.get("auto_types") or [])],
            "retired": bool(item.get("retired", False)),
            "color": str(item.get("color") or "#38bdf8")[:20],
        }
        idx = next((i for i, x in enumerate(shoes) if x["id"] == sid), None)
        if idx is not None:
            shoes[idx] = entry
        else:
            shoes.append(entry)
    elif action == "delete_shoe":
        sid = str(body.get("id") or "")
        cfg["shoes"] = [x for x in shoes if x["id"] != sid]
    elif action == "toggle_retire":
        sid = str(body.get("id") or "")
        for x in shoes:
            if x["id"] == sid:
                x["retired"] = not x.get("retired", False)
    save_gear(gear_path, cfg)


def compute_aerobic_decoupling(stream_pts: list[dict], workout_type: str | None) -> dict | None:
    """Compute Pa:Hr aerobic decoupling (%) between 1st and 2nd half of steady running."""
    if workout_type in ("interval", "easy_with_strides"):
        return {"applicable": False, "reason": "变速/间歇课不适用稳态解耦"}
    valid = [p for p in stream_pts if p.get("pace_s") and 180 <= p["pace_s"] <= 500 and p.get("hr") and p["hr"] >= 105]
    if len(valid) < 24:
        return None
    # Skip initial ~5 min warm-up cardiac lag when run is >= 25 min
    t0 = valid[0]["t"]
    t_end = valid[-1]["t"]
    if t_end - t0 >= 1500:
        steady = [p for p in valid if p["t"] >= t0 + 300]
        if len(steady) >= 20:
            valid = steady
    mid = len(valid) // 2
    h1, h2 = valid[:mid], valid[mid:]
    spd1 = statistics.mean(1000.0 / p["pace_s"] for p in h1)
    hr1 = statistics.mean(p["hr"] for p in h1)
    spd2 = statistics.mean(1000.0 / p["pace_s"] for p in h2)
    hr2 = statistics.mean(p["hr"] for p in h2)
    ef1 = spd1 / hr1
    ef2 = spd2 / hr2
    decoup = round((ef1 - ef2) / ef1 * 100.0, 2)
    grade = "极稳" if decoup <= 3.5 else ("达标" if decoup <= 5.0 else "漂移偏大")
    return {
        "applicable": True,
        "decoupling_pct": decoup,
        "grade": grade,
        "first_half_hr": round(hr1, 1),
        "second_half_hr": round(hr2, 1),
        "first_half_pace_s": round(1000.0 / spd1, 1),
        "second_half_pace_s": round(1000.0 / spd2, 1),
    }


def _scan_best_efforts_in_stream(times: list, dists: list, hrs: list) -> dict[str, tuple[float, float | None]]:
    """Two-pointer O(N) scan for fastest contiguous time covering each target distance."""
    n = min(len(times), len(dists))
    if n < 20 or not dists[-1] or dists[-1] < 400:
        return {}
    found: dict[str, tuple[float, float | None]] = {}
    has_hr = len(hrs) >= n
    # Prefix sum for HR to get O(1) window mean HR
    hr_pref = [0.0] * (n + 1)
    if has_hr:
        for i in range(n):
            hr_pref[i + 1] = hr_pref[i] + float(hrs[i] or 0.0)

    max_d = float(dists[n - 1] or 0.0)
    for label, target_m, min_plausible_s in PR_DISTANCES:
        if max_d < target_m * 0.998:
            continue
        adj_target = min(target_m, max_d * 0.9995) if target_m == 21097.5 and max_d >= 21080 else target_m
        if max_d < adj_target:
            continue
        best_dt = None
        best_hr = None
        left = 0
        for right in range(1, n):
            dr = dists[right]
            tr = times[right]
            if dr is None or tr is None:
                continue
            while left + 1 < right and dists[left + 1] is not None and (dr - dists[left + 1]) >= adj_target:
                left += 1
            dl = dists[left]
            tl = times[left]
            if dl is None or tl is None:
                continue
            span_d = dr - dl
            if span_d < adj_target:
                continue
            span_t = tr - tl
            if span_t <= 0:
                continue
            # Linear interpolation for exact target distance duration
            exact_t = span_t * (target_m / span_d)
            # Guard against GPS jump anomalies (check max instantaneous step speed too)
            if exact_t < min_plausible_s:
                continue
            if best_dt is None or exact_t < best_dt:
                # Verify there isn't a >9.5 m/s single-sample GPS jump inside the window for short reps
                if target_m <= 1000:
                    max_step_v = max(
                        ((dists[k] - dists[k - 1]) / max(1.0, times[k] - times[k - 1]))
                        for k in range(left + 1, right + 1)
                        if dists[k] is not None and dists[k - 1] is not None and times[k] is not None and times[k - 1] is not None
                    )
                    if max_step_v > 8.2:  # faster than 2'02"/km instantaneous = GPS glitch
                        continue
                best_dt = exact_t
                if has_hr and right > left:
                    h_avg = (hr_pref[right + 1] - hr_pref[left]) / (right - left + 1)
                    best_hr = round(h_avg) if h_avg > 90 else None
        if best_dt is not None:
            found[label] = (round(best_dt, 1), best_hr)
    return found


def _normalize_route_silhouette(lats: list, lngs: list, target_pts: int = 68) -> list[list[float]] | None:
    """Privacy-safe dimensionless 0..1 silhouette: strips real coordinates, scale & doorstep 80m."""
    pts = [(float(la), float(ln)) for la, ln in zip(lats, lngs) if la is not None and ln is not None and abs(la) > 1 and abs(ln) > 1]
    if len(pts) < 35:
        return None
    # Trim first & last ~6% of points (home/start/finish doorstep privacy!)
    trim = max(3, min(25, len(pts) // 18))
    if len(pts) > 2 * trim + 20:
        pts = pts[trim:-trim]

    lat0 = statistics.mean(p[0] for p in pts)
    cos_lat = math.cos(math.radians(lat0))
    xy = [((p[1] - pts[0][1]) * cos_lat, p[0] - pts[0][0]) for p in pts]

    # Downsample evenly
    stride = max(1, len(xy) // target_pts)
    sampled = xy[::stride]
    if sampled[-1] != xy[-1]:
        sampled.append(xy[-1])

    xs = [p[0] for p in sampled]
    ys = [p[1] for p in sampled]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    span = max(max_x - min_x, max_y - min_y)
    if span < 1e-5:
        return None

    # Center inside [0.08, 0.92] unit square preserving exact aspect ratio (flipping Y for screen coords)
    pad = 0.08
    usable = 1.0 - 2 * pad
    off_x = pad + (usable - (max_x - min_x) / span * usable) / 2.0
    off_y = pad + (usable - (max_y - min_y) / span * usable) / 2.0

    norm = [
        [
            round(off_x + ((x - min_x) / span) * usable, 3),
            round(1.0 - (off_y + ((y - min_y) / span) * usable), 3),
        ]
        for x, y in sampled
    ]
    return norm


def compute_insights_payload(conn: sqlite3.Connection, gear_path: Path) -> dict:
    sig_row = conn.execute(
        "SELECT count(*) cnt, max(id) max_id, round(sum(distance_m),0) sum_d FROM workouts WHERE sport IN ('Run','TrailRun','VirtualRun')"
    ).fetchone()
    sig = (sig_row["cnt"], sig_row["max_id"], sig_row["sum_d"])

    if _ANALYTICS_CACHE["sig"] != sig or _ANALYTICS_CACHE["payload"] is None:
        _ANALYTICS_CACHE["payload"] = _build_core_insights(conn)
        _ANALYTICS_CACHE["sig"] = sig

    base = _ANALYTICS_CACHE["payload"]
    gear = compute_gear_stats(conn, gear_path)
    return {**base, "gear": gear}


def _build_core_insights(conn: sqlite3.Connection) -> dict:
    runs = conn.execute(
        """
        SELECT w.id, w.intervals_id, w.day, w.local_start, w.distance_m, w.moving_s, w.elapsed_s,
               w.avg_hr, w.max_hr, w.training_load, w.reported_race_net_s,
               coalesce(s.workout_type, 'easy') wtype, s.structure_summary
        FROM workouts w LEFT JOIN workout_structure s ON s.workout=w.id
        WHERE w.sport IN ('Run','TrailRun','VirtualRun') AND w.distance_m >= 400
        ORDER BY w.day, w.local_start
        """
    ).fetchall()

    # 1. Calendar Heatmap by Year (2022..2026) & Daily Run Totals for Eddington Number
    heatmap_by_year: dict[str, dict] = defaultdict(dict)
    year_stats: dict[str, dict] = {}
    daily_km_totals: dict[str, float] = defaultdict(float)

    for r in runs:
        day = r["day"]
        yr = day[:4]
        km = float(r["distance_m"] or 0.0) / 1000.0
        daily_km_totals[day] += km
        cur = heatmap_by_year[yr].get(day)
        wtype = r["wtype"]
        is_q = wtype in ("race", "time_trial_or_fast_tempo", "interval", "tempo")
        if not cur:
            heatmap_by_year[yr][day] = {
                "km": round(km, 2),
                "load": round(float(r["training_load"] or 0.0)),
                "type": wtype,
                "is_quality": is_q,
                "id": r["id"],
                "summary": r["structure_summary"] or f"{km:.1f}km",
            }
        else:
            cur["km"] = round(cur["km"] + km, 2)
            cur["load"] += round(float(r["training_load"] or 0.0))
            if is_q:
                cur["is_quality"] = True
                cur["type"] = wtype
                cur["id"] = r["id"]

    for yr, dmap in sorted(heatmap_by_year.items()):
        sorted_days = sorted(dmap.keys())
        max_streak = cur_streak = 0
        prev_dt = None
        weeks_active = set()
        for d_iso in sorted_days:
            d_obj = dt.date.fromisoformat(d_iso)
            weeks_active.add(d_obj.isocalendar()[:2])
            if prev_dt and (d_obj - prev_dt).days == 1:
                cur_streak += 1
            else:
                cur_streak = 1
            max_streak = max(max_streak, cur_streak)
            prev_dt = d_obj
        year_stats[yr] = {
            "year": yr,
            "run_days": len(dmap),
            "active_weeks": len(weeks_active),
            "total_km": round(sum(v["km"] for v in dmap.values()), 1),
            "quality_days": sum(1 for v in dmap.values() if v["is_quality"]),
            "max_day_streak": max_streak,
        }

    # 2. Eddington Number (E: E days with >= E km)
    day_kms_desc = sorted(daily_km_totals.values(), reverse=True)
    eddington = 0
    for idx, val in enumerate(day_kms_desc, start=1):
        if val >= idx:
            eddington = idx
        else:
            break
    next_eddington = []
    for target in range(eddington + 1, eddington + 4):
        have = sum(1 for v in day_kms_desc if v >= target)
        next_eddington.append({
            "target_e": target,
            "have_days": have,
            "need_more_days": max(0, target - have),
        })

    # 3. Aerobic Efficiency Evolution (EF = meters per beat & Equivalent Pace @ 145 bpm)
    ef_points = []
    for r in runs:
        dist_m = float(r["distance_m"] or 0.0)
        mov_s = float(r["moving_s"] or r["elapsed_s"] or 0.0)
        hr = float(r["avg_hr"] or 0.0)
        if dist_m < 5000 or mov_s <= 0 or not (125 <= hr <= 166):
            continue
        pace_s = mov_s / (dist_m / 1000.0)
        if not (235 <= pace_s <= 430):
            continue
        spd_m_min = (dist_m / mov_s) * 60.0
        mpb = spd_m_min / hr  # meters advanced per single heartbeat!
        equiv_pace_145 = 1000.0 / ((mpb * 145.0) / 60.0)
        ef_points.append({
            "id": r["id"],
            "day": r["day"],
            "km": round(dist_m / 1000.0, 2),
            "avg_hr": round(hr),
            "pace_s_km": round(pace_s, 1),
            "meters_per_beat": round(mpb, 3),
            "equiv_pace_145_s": round(equiv_pace_145, 1),
            "type": r["wtype"],
        })
    # Add 10-run rolling median smooth trend to EF series
    for i, p in enumerate(ef_points):
        win = [x["meters_per_beat"] for x in ef_points[max(0, i - 9):i + 1]]
        win_p = [x["equiv_pace_145_s"] for x in ef_points[max(0, i - 9):i + 1]]
        p["rolling_mpb"] = round(statistics.median(win), 3)
        p["rolling_pace_145_s"] = round(statistics.median(win_p), 1)

    # 4. Scan All Streams for All-Time & 2026 Best Efforts (PRs)
    # Batch fetch time, distance, heartrate streams for running activities
    icu_to_run = {r["intervals_id"]: r for r in runs if r["intervals_id"]}
    streams_by_act: dict[str, dict] = defaultdict(dict)
    for row in conn.execute(
        "SELECT activity, name, stream_json FROM intervals_streams WHERE name IN ('time','distance','heartrate')"
    ):
        act = row["activity"]
        if act in icu_to_run:
            streams_by_act[act][row["name"]] = json.loads(row["stream_json"]).get("data") or []

    all_time_prs: dict[str, dict] = {}
    ytd_prs: dict[str, dict] = {}

    def record_pr(store: dict, label: str, dist_m: float, sec: float, hr_val: float | None, run_row) -> None:
        cur = store.get(label)
        if cur is None or sec < cur["time_s"]:
            store[label] = {
                "label": label,
                "distance_m": dist_m,
                "time_s": round(sec, 1),
                "pace_s_km": round(sec / (dist_m / 1000.0), 1),
                "avg_hr": hr_val,
                "day": run_row["day"],
                "workout_id": run_row["id"],
                "workout_type": run_row["wtype"],
            }

    for r in runs:
        # Check whole-workout official race net time first (e.g. 2026-10-25 HM 1:30:35)
        dist_m = float(r["distance_m"] or 0.0)
        mov_s = float(r["reported_race_net_s"] or r["moving_s"] or r["elapsed_s"] or 0.0)
        for label, target_m, min_s in PR_DISTANCES:
            if dist_m >= target_m * 0.997 and mov_s > 0:
                scaled_s = mov_s if (r["reported_race_net_s"] and label == "半马") else mov_s * (target_m / dist_m)
                if scaled_s >= min_s:
                    record_pr(all_time_prs, label, target_m, scaled_s, round(r["avg_hr"]) if r["avg_hr"] else None, r)
                    if r["day"].startswith("2026"):
                        record_pr(ytd_prs, label, target_m, scaled_s, round(r["avg_hr"]) if r["avg_hr"] else None, r)

        act = r["intervals_id"]
        if act and act in streams_by_act:
            sm = streams_by_act[act]
            if "time" in sm and "distance" in sm:
                bests = _scan_best_efforts_in_stream(sm["time"], sm["distance"], sm.get("heartrate") or [])
                for label, (sec, b_hr) in bests.items():
                    if label == "半马" and r["reported_race_net_s"]:
                        sec = float(r["reported_race_net_s"])
                    t_m = next(x[1] for x in PR_DISTANCES if x[0] == label)
                    record_pr(all_time_prs, label, t_m, sec, b_hr, r)
                    if r["day"].startswith("2026"):
                        record_pr(ytd_prs, label, t_m, sec, b_hr, r)

    pr_table = []
    for label, target_m, _ in PR_DISTANCES:
        pr_table.append({
            "label": label,
            "distance_m": target_m,
            "all_time": all_time_prs.get(label),
            "ytd_2026": ytd_prs.get(label),
        })

    # 5. Live Race Predictor (VDOT anchor from recent 2026 10km/HM PR + current CTL & Long-run shape)
    ctl_row = conn.execute("SELECT icu_ctl, huawei_vo2max, huawei_run_level FROM daily WHERE icu_ctl IS NOT NULL ORDER BY day DESC LIMIT 1").fetchone()
    cur_ctl = float(ctl_row["icu_ctl"]) if ctl_row else 30.0
    max_day = conn.execute("SELECT max(day) d FROM workouts").fetchone()["d"] or "2026-12-01"
    cut_42 = (dt.date.fromisoformat(max_day) - dt.timedelta(days=42)).isoformat()
    long_42 = float(conn.execute(
        "SELECT coalesce(max(distance_m)/1000.0, 12.0) m FROM workouts WHERE sport IN ('Run','TrailRun','VirtualRun') AND day >= ?",
        (cut_42,),
    ).fetchone()["m"])

    # Anchor on verified 2026 HM PB (5435s = 1:30:35 at CTL ~26-28) adjusted gently by current CTL vs race CTL
    hm_anchor_s = (ytd_prs.get("半马") or all_time_prs.get("半马") or {"time_s": 5435.0})["time_s"]
    ctl_boost = max(-0.025, min(0.035, (cur_ctl - 27.5) * 0.0032))
    hm_now_s = round(hm_anchor_s * (1.0 - ctl_boost))
    # Riegel scaling with realistic endurance exponent (1.055 for 5k/10k, penalized slightly for FM if long_run < 25km)
    t_10k_s = round(hm_now_s * ((10.0 / 21.0975) ** 1.058))
    t_5k_s = round(t_10k_s * ((5.0 / 10.0) ** 1.055))
    fm_exp = 1.072 if long_42 >= 26 else (1.085 if long_42 >= 18 else 1.098)
    t_fm_s = round(hm_now_s * ((42.195 / 21.0975) ** fm_exp))

    predictions = {
        "current_ctl": round(cur_ctl, 1),
        "longest_42d_km": round(long_42, 1),
        "races": [
            {"label": "5 km 预测", "pred_s": t_5k_s, "pace_s_km": round(t_5k_s / 5.0, 1), "target_note": "冬训结营目标 < 19'15\""},
            {"label": "10 km 预测", "pred_s": t_10k_s, "pace_s_km": round(t_10k_s / 10.0, 1), "target_note": "春季目标破 40:00"},
            {"label": "半程马拉松预测", "pred_s": hm_now_s, "pace_s_km": round(hm_now_s / 21.0975, 1), "target_note": "春季目标 1:27:00–1:28:30"},
            {"label": "全程马拉松推算", "pred_s": t_fm_s, "pace_s_km": round(t_fm_s / 42.195, 1), "target_note": f"受限于近6周最长跑 {long_42:.0f}km"},
        ],
    }

    # 6. Zero-Privacy-Leak Normalized Route Silhouettes (Recent 36 Outdoor Runs >= 3km)
    silhouettes = []
    for r in reversed(runs):
        if len(silhouettes) >= 36:
            break
        if float(r["distance_m"] or 0) < 3000:
            continue
        norm_pts = None
        if r["intervals_id"]:
            ll_row = conn.execute(
                "SELECT stream_json FROM intervals_streams WHERE activity=? AND name='latlng'",
                (r["intervals_id"],),
            ).fetchone()
            if ll_row:
                ll_obj = json.loads(ll_row["stream_json"])
                norm_pts = _normalize_route_silhouette(ll_obj.get("data") or [], ll_obj.get("data2") or [])
        if not norm_pts:
            hw_pts = conn.execute(
                "SELECT latitude, longitude FROM huawei_track_points WHERE workout=? AND channel='lbs' AND latitude IS NOT NULL ORDER BY line_number",
                (r["id"],),
            ).fetchall()
            if hw_pts:
                norm_pts = _normalize_route_silhouette([x[0] for x in hw_pts], [x[1] for x in hw_pts])
        if norm_pts:
            km = round(float(r["distance_m"]) / 1000.0, 2)
            mov_s = float(r["moving_s"] or r["elapsed_s"] or 1.0)
            silhouettes.append({
                "id": r["id"],
                "day": r["day"],
                "km": km,
                "pace_s_km": round(mov_s / km, 1),
                "avg_hr": round(r["avg_hr"]) if r["avg_hr"] else None,
                "type": r["wtype"],
                "path": norm_pts,  # Pure dimensionless [0..1] geometry!
            })

    return {
        "best_efforts": pr_table,
        "predictions": predictions,
        "eddington": {
            "current_e": eddington,
            "total_run_days": len(day_kms_desc),
            "next_targets": next_eddington,
        },
        "aerobic_efficiency": ef_points[-180:],  # Recent 180 qualifying aerobic runs
        "heatmap": {
            "years": [year_stats[k] for k in sorted(year_stats.keys(), reverse=True)],
            "by_year": dict(heatmap_by_year),
        },
        "route_silhouettes": silhouettes,
    }
