#!/usr/bin/env python3
"""Local web dashboard server for personal running, readiness, sleep & heart telemetry."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
import sqlite3
import statistics
import struct
import subprocess
import threading
import traceback
from collections import Counter, defaultdict
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse
from zoneinfo import ZoneInfo

from analytics import (
    compute_aerobic_decoupling,
    compute_gear_stats,
    compute_insights_payload,
    resolve_gear_path,
    update_gear_config,
)

ZONE = ZoneInfo("Asia/Shanghai")
HERE = Path(__file__).resolve().parent
STATIC_DIR = HERE / "static"

DEFAULT_DB = Path("/home/lulu/work/running/health-data/health.sqlite")


def discover_win_sync() -> tuple[Path | None, str | None]:
    win_py = os.environ.get("HEALTH_SYNC_PYTHON")
    if win_py and Path(win_py).exists():
        py_path = Path(win_py)
    else:
        cands = sorted(Path("/mnt/c/Users").glob("*/.cache/codex-runtimes/codex-primary-runtime/dependencies/python/python.exe"))
        py_path = cands[0] if cands else None

    sync_env = os.environ.get("HEALTH_SYNC_SCRIPT")
    if sync_env:
        return py_path, sync_env
    # Resolve sibling health-tools/sync.py next to symlinked health-data/outputs
    try:
        real_db = resolve_db_path()
        cand_sync = real_db.parent.parent.parent / "health-tools" / "sync.py"
        if cand_sync.exists():
            res = subprocess.run(["wslpath", "-w", str(cand_sync)], capture_output=True, text=True, check=True)
            return py_path, res.stdout.strip()
    except Exception:
        pass
    return py_path, None

REST_H_BASELINE = [48.1, 48.6, 49.0, 48.0, 48.9, 49.7, 51.2]

SYNC_LOCK = threading.Lock()
SYNC_STATE: dict = {
    "running": False,
    "started_at": None,
    "finished_at": None,
    "last_result": None,
    "error": None,
}


def resolve_db_path() -> Path:
    env_db = os.environ.get("HEALTH_DATABASE")
    p = Path(env_db) if env_db else DEFAULT_DB
    return p.resolve()


def resolve_plan_path(db_path: Path) -> Path:
    env_plan = os.environ.get("TRAINING_PLAN_FILE")
    if env_plan:
        return Path(env_plan).resolve()
    return db_path.parent / "training-plan.json"


def open_ro_db(db_path: Path) -> sqlite3.Connection:
    # immutable=1 avoids 9p/DrvFs lock I/O errors on WSL2 while reading fresh snapshot per request
    uri = f"file:{db_path.as_posix()}?mode=ro&immutable=1"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    return conn


def round2(v: float | None) -> float | None:
    return round(v, 2) if v is not None else None


def clamp(lo: float, hi: float, v: float) -> float:
    return max(lo, min(hi, v))


def mean_sd(vals: list[float]) -> tuple[float | None, float | None]:
    if not vals:
        return None, None
    m = sum(vals) / len(vals)
    var = sum((x - m) ** 2 for x in vals) / len(vals)
    return m, math.sqrt(var)


def fmt_hm_ms(ms: int | float | None) -> str | None:
    if not ms:
        return None
    return dt.datetime.fromtimestamp(ms / 1000.0, ZONE).strftime("%H:%M")


def fmt_dt_ms(ms: int | float | None) -> str | None:
    if not ms:
        return None
    return dt.datetime.fromtimestamp(ms / 1000.0, ZONE).strftime("%Y-%m-%d %H:%M")


def add_days(iso_day: str, delta: int) -> str:
    return (dt.date.fromisoformat(iso_day) + dt.timedelta(days=delta)).isoformat()


def days_between(start_iso: str, end_iso: str) -> list[str]:
    out = []
    cur = dt.date.fromisoformat(start_iso)
    end = dt.date.fromisoformat(end_iso)
    while cur <= end:
        out.append(cur.isoformat())
        cur += dt.timedelta(days=1)
    return out


def compute_readiness_series(conn: sqlite3.Connection, target_opt: str | None = None, history_days: int = 90) -> dict:
    row_max = conn.execute(
        "SELECT max(day) d FROM daily WHERE coalesce(huawei_sleep_min,huawei_rest_hr,icu_ctl,run_km) IS NOT NULL"
    ).fetchone()
    max_db_day = row_max["d"] if row_max else None
    if not max_db_day:
        raise ValueError("No daily records in database.")

    target = target_opt if (target_opt and target_opt <= max_db_day) else max_db_day
    lookback = max(history_days + 35, 65)
    start_day = add_days(target, -lookback)

    rows = conn.execute(
        """
        SELECT d.day, d.run_km, d.workout_km,
               d.huawei_sleep_hrv_ms hw_hrv, d.icu_hrv_ms icu_hrv,
               d.huawei_rest_hr hw_rhr, d.icu_rest_hr icu_rhr,
               d.huawei_sleep_hr sleep_hr,
               coalesce(d.huawei_sleep_min, d.icu_sleep_min) sleep_min,
               d.huawei_sleep_score sleep_score,
               d.huawei_deep_sleep_min deep_min,
               d.huawei_light_sleep_min light_min,
               d.huawei_rem_sleep_min rem_min,
               d.huawei_spo2_pct spo2_pct,
               d.huawei_stress stress,
               d.icu_ctl ctl, d.icu_atl atl,
               d.huawei_run_level run_level, d.huawei_vo2max vo2max,
               d.huawei_lthr_bpm lthr_bpm, d.huawei_lthr_pace_s_km lthr_pace,
               coalesce((SELECT sum(w.training_load) FROM workouts w WHERE w.day=d.day), 0) day_load,
               (SELECT group_concat(coalesce(s.workout_type, w.sport), ',')
                FROM workouts w LEFT JOIN workout_structure s ON s.workout=w.id
                WHERE w.day=d.day) types
        FROM daily d
        WHERE d.day BETWEEN ? AND ?
        ORDER BY d.day
        """,
        (start_day, target),
    ).fetchall()

    if not rows:
        raise ValueError("No daily records found in range.")

    ewma_ctl = rows[0]["ctl"] if rows[0]["ctl"] is not None else 20.0
    ewma_atl = rows[0]["atl"] if rows[0]["atl"] is not None else 20.0
    k_ctl = 1.0 - math.exp(-1.0 / 42.0)
    k_atl = 1.0 - math.exp(-1.0 / 7.0)

    def is_hard_day(r_item) -> bool:
        t_str = r_item["types"] or ""
        if any(k in t_str for k in ("race", "time_trial_or_fast_tempo", "interval", "tempo", "lsd")):
            return True
        if (r_item["day_load"] or 0) >= 54 or (r_item["run_km"] or 0) >= 11.5:
            return True
        return False

    computed = []
    for i, r in enumerate(rows):
        pre_ctl, pre_atl = ewma_ctl, ewma_atl
        day_load = float(r["day_load"] or 0.0)
        ewma_ctl = float(r["ctl"]) if r["ctl"] is not None else (ewma_ctl + (day_load - ewma_ctl) * k_ctl)
        ewma_atl = float(r["atl"]) if r["atl"] is not None else (ewma_atl + (day_load - ewma_atl) * k_atl)
        ctl, atl = ewma_ctl, ewma_atl
        tsb = ctl - atl
        acwr = (atl / ctl) if ctl > 3.0 else None

        if i > 0:
            prev = rows[i - 1]
            pre_tsb = (float(prev["ctl"]) - float(prev["atl"])) if (prev["ctl"] is not None and prev["atl"] is not None) else (pre_ctl - pre_atl)
            pre_acwr = (float(prev["atl"]) / float(prev["ctl"])) if (prev["ctl"] is not None and prev["ctl"] > 3.0 and prev["atl"] is not None) else acwr
        else:
            pre_tsb, pre_acwr = tsb, acwr

        use_hw_hrv = bool(r["hw_hrv"] and r["hw_hrv"] > 0)
        hrv = r["hw_hrv"] if use_hw_hrv else r["icu_hrv"]
        use_hw_rhr = bool(r["hw_rhr"] and r["hw_rhr"] > 0)
        rhr = r["hw_rhr"] if use_hw_rhr else r["icu_rhr"]

        win28 = rows[max(0, i - 28):i]
        hrv_hist = [
            math.log(float(x["hw_hrv"] if use_hw_hrv else x["icu_hrv"]))
            for x in win28
            if (x["hw_hrv"] if use_hw_hrv else x["icu_hrv"]) and float(x["hw_hrv"] if use_hw_hrv else x["icu_hrv"]) > 0
        ]
        rhr_hist = [
            float(x["hw_rhr"] if use_hw_rhr else x["icu_rhr"])
            for x in win28
            if (x["hw_rhr"] if use_hw_rhr else x["icu_rhr"]) and float(x["hw_rhr"] if use_hw_rhr else x["icu_rhr"]) > 0
        ]

        ln_mean, ln_sd_raw = mean_sd(hrv_hist)
        rhr_mean, _ = mean_sd(rhr_hist)
        ln_sd = max(ln_sd_raw, 0.06) if ln_sd_raw is not None else None

        z_hrv = ((math.log(float(hrv)) - ln_mean) / ln_sd) if (hrv and hrv > 0 and ln_mean is not None and len(hrv_hist) >= 5) else None
        hrv_score = clamp(20.0, 100.0, 78.0 + 18.0 * z_hrv) if z_hrv is not None else (75.0 if (hrv and hrv > 0) else None)

        delta_rhr = (float(rhr) - rhr_mean) if (rhr and rhr > 0 and rhr_mean is not None and len(rhr_hist) >= 5) else None
        rhr_score = clamp(20.0, 100.0, 82.0 - 8.5 * delta_rhr) if delta_rhr is not None else (75.0 if (rhr and rhr > 0) else None)

        sleep_min = r["sleep_min"]
        sleep_score = r["sleep_score"]
        deep_min = r["deep_min"]
        stress = r["stress"]

        sleep_comp = None
        if (sleep_min and sleep_min > 0) or (sleep_score and sleep_score > 0):
            dur_sc = (86.0 if sleep_min >= 435 else clamp(25.0, 86.0, 86.0 - (435.0 - float(sleep_min)) * 0.45)) if (sleep_min and sleep_min > 0) else float(sleep_score or 75.0)
            deep_bonus = (6.0 if deep_min >= 85 else (-4.0 if deep_min < 65 else 0.0)) if (deep_min and deep_min > 0) else 0.0
            prev3 = [float(x["sleep_min"]) for x in rows[max(0, i - 2):i + 1] if x["sleep_min"] and x["sleep_min"] > 0]
            avg3 = (sum(prev3) / len(prev3)) if prev3 else 435.0
            debt_pen = clamp(0.0, 12.0, (400.0 - avg3) * 0.16) if avg3 < 400.0 else 0.0
            stress_adj = (3.0 if stress <= 24 else (-5.0 if stress >= 30 else 0.0)) if (stress and stress > 0) else 0.0
            sleep_comp = clamp(20.0, 100.0, dur_sc + deep_bonus - debt_pen + stress_adj)

        load_comp = 86.0
        if pre_acwr is not None:
            if pre_acwr > 1.35:
                load_comp -= clamp(14.0, 35.0, (pre_acwr - 1.30) * 120.0)
            elif pre_acwr > 1.22:
                load_comp -= clamp(4.0, 14.0, (pre_acwr - 1.20) * 65.0)
            elif pre_acwr < 0.75:
                load_comp -= 6.0
        if pre_tsb < -7.0:
            load_comp -= clamp(4.0, 16.0, (-7.0 - pre_tsb) * 2.0)

        days_since_hard = None
        for j in range(i - 1, -1, -1):
            if is_hard_day(rows[j]):
                days_since_hard = i - j
                break
        # Also check 2-day back-to-back mileage accumulation (e.g. Sun 11.8km + Mon 10.1km = 22km)
        prev2_run_km = sum(float(rows[j]["run_km"] or 0.0) for j in range(max(0, i - 2), i))
        consecutive_two_days = (i >= 2 and float(rows[i - 1]["run_km"] or 0) >= 7.0 and float(rows[i - 2]["run_km"] or 0) >= 7.0)

        if days_since_hard == 1:
            load_comp -= 14.0
        elif consecutive_two_days and prev2_run_km >= 18.0:
            load_comp -= 8.0
        load_comp = clamp(25.0, 98.0, load_comp)

        parts = []
        if hrv_score is not None:
            parts.append(("hrv", hrv_score, 0.45))
        if rhr_score is not None:
            parts.append(("rhr", rhr_score, 0.25))
        parts.append(("load", load_comp, 0.20))
        if sleep_comp is not None:
            parts.append(("sleep", sleep_comp, 0.10))

        w_sum = sum(w for _, _, w in parts)
        readiness = round(sum(v * w for _, v, w in parts) / w_sum)

        win7 = rows[max(0, i - 6):i + 1]
        loads7 = [float(x["day_load"] or 0.0) for x in win7]
        l_mean, l_sd = mean_sd(loads7)
        monotony = round2(l_mean / l_sd) if (l_mean is not None and l_sd and l_sd > 1.0) else None
        load_7d = round(sum(loads7))
        run_km_7d = round2(sum(float(x["run_km"] or 0.0) for x in win7))
        ctl7_ago = float(rows[i - 7]["ctl"]) if (i >= 7 and rows[i - 7]["ctl"] is not None) else ctl
        ramp_7d = round2(ctl - ctl7_ago)

        trained_today = float(r["run_km"] or 0.0) >= 2.0 or day_load >= 20.0
        if trained_today:
            tier = "trained_today_good" if readiness >= 75 else "trained_today_fatigued"
            headline = f"当日已完成训练（跑量 {round2(float(r['run_km'] or 0))} km，负荷 {round(day_load)}），跑前准备度 {readiness} 分"
            session = "今日训练已入账；注意补水与碳水补充，尽量在 01:15 前入睡保障深睡恢复"
            cap = "晚间仅适合散步或泡沫轴拉伸"
        elif readiness < 60 or (z_hrv is not None and z_hrv < -1.0) or (delta_rhr is not None and delta_rhr >= 2.5) or (pre_acwr is not None and pre_acwr > 1.35):
            tier = "recover"
            headline = "疲劳或自主神经抑制预警：建议主动全休或极慢排酸跑"
            session = "全休 / 轻松散步拉伸，或不超过 5–6 km 极慢恢复跑"
            cap = "配速 5'40\"–6'10\"/km，心率严格 < 142 bpm"
        elif days_since_hard == 1 or (consecutive_two_days and prev2_run_km >= 20.0):
            tier = "ready_easy_after_hard" if readiness >= 78 else "caution"
            reason_txt = f"前两日已连跑 {round2(prev2_run_km)} km" if (consecutive_two_days and prev2_run_km >= 20.0) else "昨日刚完成中高负荷课"
            headline = f"心肺恢复良好（{readiness}分），但{reason_txt}，建议休整或纯有氧过渡"
            session = "最推荐主动休息一天吸收肌腱负荷（把核心间歇留到明天满血跑），或仅跑 6–8 km 纯轻松有氧"
            cap = "配速 5'25\"–5'45\"/km，心率严格 < 146 bpm"
        elif readiness >= 78 and (acwr is None or acwr <= 1.28):
            tier = "prime"
            headline = "巅峰准备度：自主神经与肌体新鲜度双绿灯，适合拿下核心质量课"
            session = "可安排本周 Q1 间歇/阈值课（建议 21:15 前结束）或周末渐进长距离"
            cap = "质量段心率可推至 166–182 bpm；热身冷身 < 148 bpm"
        else:
            tier = "steady_aerobic"
            headline = "状态平稳：适合常规有氧建设与步频神经唤醒"
            session = "8–11 km 轻松有氧跑，腿部轻快时可在尾段加 200m 快步跑"
            cap = "有氧段配速 5'15\"–5'35\"/km，心率 < 150 bpm"

        hrv_base_ms = round2(math.exp(ln_mean)) if ln_mean is not None else None
        hrv_band_lo = round2(math.exp(ln_mean - 0.75 * ln_sd)) if (ln_mean is not None and ln_sd is not None) else None
        hrv_band_hi = round2(math.exp(ln_mean + 0.95 * ln_sd)) if (ln_mean is not None and ln_sd is not None) else None

        computed.append({
            "day": r["day"],
            "readiness_score": readiness,
            "tier": tier,
            "components": {
                "hrv_score": round(hrv_score) if hrv_score is not None else None,
                "rhr_score": round(rhr_score) if rhr_score is not None else None,
                "sleep_score": round(sleep_comp) if sleep_comp is not None else None,
                "load_score": round(load_comp),
            },
            "physiology": {
                "hrv_ms": hrv,
                "hrv_baseline_28d_ms": hrv_base_ms,
                "hrv_band_low_ms": hrv_band_lo,
                "hrv_band_high_ms": hrv_band_hi,
                "hrv_z_score": round2(z_hrv),
                "rest_hr_bpm": rhr,
                "rest_hr_baseline_28d_bpm": round2(rhr_mean),
                "rest_hr_delta_bpm": round2(delta_rhr),
                "sleep_hr_bpm": r["sleep_hr"],
                "sleep_min": sleep_min,
                "huawei_sleep_score": sleep_score,
                "deep_sleep_min": deep_min,
                "light_sleep_min": r["light_min"],
                "rem_sleep_min": r["rem_min"],
                "spo2_pct": r["spo2_pct"],
                "stress": stress,
                "vo2max": r["vo2max"],
                "run_level": r["run_level"],
                "lthr_bpm": r["lthr_bpm"],
                "lthr_pace_s_km": r["lthr_pace"],
            },
            "load_metrics": {
                "day_load": round(day_load),
                "run_km": round2(float(r["run_km"] or 0.0)),
                "chronic_load_ctl": round2(ctl),
                "acute_load_atl": round2(atl),
                "form_tsb": round2(tsb),
                "acwr": round2(acwr),
                "pre_workout_tsb": round2(pre_tsb),
                "pre_workout_acwr": round2(pre_acwr),
                "acwr_zone": "unknown" if acwr is None else ("undertraining_or_taper" if acwr < 0.8 else ("optimal_sweet_spot" if acwr <= 1.25 else ("high_caution" if acwr <= 1.35 else "spike_risk"))),
                "ctl_ramp_7d": ramp_7d,
                "load_7d": load_7d,
                "run_km_7d": run_km_7d,
                "prev2_run_km": round2(prev2_run_km),
                "monotony_7d": monotony,
                "days_since_hard_session": days_since_hard,
            },
            "guidance": {
                "headline": headline,
                "recommended_session": session,
                "intensity_cap": cap,
            },
        })

    latest = computed[-1]
    hist = computed[-history_days:]
    return {"target_date": latest["day"], "max_db_day": max_db_day, "current": latest, "history": hist}


def evaluate_plan(conn: sqlite3.Connection, plan_path: Path, date_opt: str | None = None) -> dict:
    if not plan_path.exists():
        return {"plan_status": "missing"}
    plan = json.loads(plan_path.read_text("utf-8"))
    today = date_opt or dt.datetime.now(ZONE).strftime("%Y-%m-%d")

    # Compute completed km per week across entire plan for the 12-week progress bar!
    p_start = plan.get("start_date") or plan["weeks"][0]["from"]
    p_end = plan.get("end_date") or plan["weeks"][-1]["to"]
    all_plan_runs = conn.execute(
        """
        SELECT w.id, w.day, w.distance_m, w.moving_s, w.avg_hr, w.training_load,
               s.workout_type, s.structure_summary, s.fast_km
        FROM workouts w LEFT JOIN workout_structure s ON s.workout=w.id
        WHERE w.sport IN ('Run','TrailRun','VirtualRun') AND w.day BETWEEN ? AND ?
        ORDER BY w.day, w.local_start, w.id
        """,
        (p_start, p_end),
    ).fetchall()

    roadmap = []
    for w in plan["weeks"]:
        w_runs = [x for x in all_plan_runs if w["from"] <= x["day"] <= w["to"] and x["day"] <= today]
        comp_km = round2(sum(float(x["distance_m"] or 0) / 1000.0 for x in w_runs))
        ov = (plan.get("week_overrides") or {}).get(str(w["week"]))
        roadmap.append({
            "week": w["week"],
            "from": w["from"],
            "to": w["to"],
            "phase": w["phase"],
            "is_cutback": w["is_cutback"],
            "target_km": w["target_km"],
            "completed_km": comp_km,
            "run_count": len(w_runs),
            "override": ov,
            "key_quality": w["pool"][0]["title"] if w["pool"] else None,
            "key_long": w["pool"][1]["title"] if len(w["pool"]) > 1 else None,
        })

    overview = {
        "plan_name": plan["name"],
        "goal": plan["goal"],
        "pace_zones": plan["pace_zones"],
        "evaluation_date": today,
        "start_date": p_start,
        "end_date": p_end,
        "busy_dates": plan.get("busy_dates") or {},
        "week_overrides": plan.get("week_overrides") or {},
        "notes": (plan.get("notes") or [])[-8:],
        "roadmap_12_weeks": roadmap,
    }

    active_week = next((w for w in plan["weeks"] if w["from"] <= today <= w["to"]), None)
    if not active_week:
        st = "not_started" if today < p_start else ("ended" if today > p_end else "no_active_week")
        return {**overview, "plan_status": st, "active_week": None, "today_dispatch": None}

    r_cur = compute_readiness_series(conn, today, 14)["current"]
    week_ov = (plan.get("week_overrides") or {}).get(str(active_week["week"]))
    week_runs = [x for x in all_plan_runs if active_week["from"] <= x["day"] <= today]

    prev_start, prev_end = add_days(active_week["from"], -7), add_days(active_week["from"], -1)
    prev_km = conn.execute(
        "SELECT coalesce(sum(distance_m)/1000.0, 0) km FROM workouts WHERE sport IN ('Run','TrailRun','VirtualRun') AND day BETWEEN ? AND ?",
        (prev_start, prev_end),
    ).fetchone()["km"]
    acwr = r_cur["load_metrics"]["pre_workout_acwr"] or r_cur["load_metrics"]["acwr"] or 1.0

    volume_scale = 1.0
    scale_reason = "正常进阶节奏"
    if week_ov and week_ov.get("mode") in ("light", "travel"):
        volume_scale = 0.75
        scale_reason = f"本周已设为{'出差/忙碌保底' if week_ov['mode']=='travel' else '主动减量保护'}模式（自动缩减25%容量并豁免非核心课）"
    elif 0 < prev_km < 22 and not active_week["is_cutback"]:
        volume_scale = 0.85
        scale_reason = f"上周实际跑量较低（{round2(prev_km)}km），本周自动下调 15% 单次长距离防急慢比陡增"
    elif acwr > 1.28:
        volume_scale = 0.85
        scale_reason = f"当前急慢负荷比偏高（ACWR {round2(acwr)}），自动压缩 15% 负荷保护恢复"

    pool = [
        {
            **s,
            "scaled_km": max(6, round(s["km"] * volume_scale)),
            "status": "pending",
            "matched_workout": None,
            "adaptation_note": None,
        }
        for s in active_week["pool"]
    ]

    def pending_slot(kind: str):
        return next(( sl for sl in pool if sl["status"] == "pending" and sl["kind"] == kind ), None)

    for run in week_runs:
        km = float(run["distance_m"] or 0) / 1000.0
        wtype = run["workout_type"] or ""
        is_q = wtype in ("race", "time_trial_or_fast_tempo", "interval", "tempo")
        is_l = wtype == "lsd" or km >= (15.0 if is_q else 14.5)
        slot = (
            (pending_slot("quality") if is_q else None)
            or (pending_slot("long") if is_l else None)
            or (pending_slot("strides") if wtype == "easy_with_strides" else None)
            or pending_slot("easy")
            or pending_slot("strides")
            or pending_slot("optional_easy")
        )
        if not slot:
            continue
        slot["status"] = "completed"
        slot["matched_workout"] = {
            "id": run["id"],
            "day": run["day"],
            "km": round2(km),
            "type": wtype,
            "summary": run["structure_summary"],
        }

    rem_dates = days_between(today, active_week["to"]) if today <= active_week["to"] else []
    busy_map = plan.get("busy_dates") or {}
    busy_in_rem = [d for d in rem_dates if d in busy_map]
    runnable_dates = [d for d in rem_dates if d not in busy_map]
    rem_days = len(runnable_dates)
    max_runs_cap = week_ov.get("max_runs") if week_ov else None
    completed_cnt = sum(1 for s in pool if s["status"] == "completed")
    allowed_more = max(0, max_runs_cap - completed_cnt) if max_runs_cap is not None else rem_days

    opt = pending_slot("optional_easy")
    pending_core = lambda: [s for s in pool if s["status"] == "pending" and s["priority"] <= 2]
    if opt and (volume_scale < 1.0 or acwr > 1.22 or allowed_more <= len(pending_core())):
        opt["status"] = "skipped_auto"
        opt["adaptation_note"] = "因剩余可跑天数或负荷保护自动豁免可选加餐跑"

    q_pend = pending_slot("quality")
    l_pend = pending_slot("long")
    if q_pend and l_pend and (len(rem_dates) <= 2 or allowed_more <= 1):
        l_pend["status"] = "merged_auto"
        l_pend["adaptation_note"] = "本周仅剩 <=2 天无法同时排开质量课与长距离（防背靠背受伤），已自动豁免独立长距离"

    for kind in ("easy", "strides", "long"):
        if len(pending_core()) <= allowed_more:
            break
        cand = pending_slot(kind)
        if cand:
            cand["status"] = "dropped_due_to_schedule"
            cand["adaptation_note"] = f"因本周日程受限（剩余可跑 {allowed_more} 次），按优先级自动精简该课次"

    ran_today = [w for w in week_runs if w["day"] == today]
    busy_reason = busy_map.get(today)
    r_score = r_cur["readiness_score"]
    hard_yesterday = (r_cur["load_metrics"]["days_since_hard_session"] == 1) or (r_cur["load_metrics"]["prev2_run_km"] >= 20.0 and r_cur["tier"] in ("ready_easy_after_hard", "caution"))
    red_flag = r_score < 60 or ((r_cur["physiology"]["hrv_z_score"] or 0) < -1.0) or ((r_cur["physiology"]["rest_hr_delta_bpm"] or 0) >= 2.5)
    active_pending = [s for s in pool if s["status"] == "pending"]

    if ran_today:
        km_str = "+".join(f"{round2(float(x['distance_m'])/1000)}km" for x in ran_today)
        dispatch = {"action": "done_today", "slot": None, "headline": f"今日已完成跑步（{km_str}），课次池已自动核销", "detail": "注意补水与恢复，明早同步手表后自动刷新下一课建议。"}
    elif busy_reason:
        dispatch = {"action": "busy_rest", "slot": None, "headline": f"今日已标记免练休息（{busy_reason}）", "detail": f"本周剩余 {rem_days} 个可跑日，未完成核心课已自动顺延。"}
    elif not active_pending:
        dispatch = {"action": "week_complete", "slot": None, "headline": "本周目标课次已全部圆满完成！", "detail": "安心休息或轻松散步拉伸即可。"}
    elif red_flag:
        ez = next((s for s in active_pending if s["priority"] >= 2), None)
        dispatch = {"action": "recovery_override", "slot": ez["slot"] if ez else None, "headline": f"身体准备度预警（{r_score}分）：已自动锁死高强度课", "detail": "建议今日直接全休；若很想动仅限 5–6km 极慢跑 (<142 bpm)。"}
    elif hard_yesterday:
        ez = next((s for s in active_pending if s["kind"] in ("easy", "strides")), None)
        spare = rem_days - len([s for s in active_pending if s["priority"] <= 2])
        dispatch = {
            "action": "rest_or_easy" if spare >= 1 else "easy_transition",
            "slot": ez["slot"] if ez else None,
            "headline": f"前两日累积负荷较高（准备度 {r_score}分）：48h 肌腱保护建议生效",
            "detail": f"本周剩余 {rem_days} 天足够排开剩余核心课！今天最推荐【主动休息】吸收负荷，明天满血再冲 Q1 质量课。" if spare >= 1 else f"建议今天跑 {ez['slot'] if ez else '8km纯有氧'} 做恢复过渡。",
        }
    elif r_score >= 75 and any(s["kind"] == "quality" for s in active_pending):
        q = next(s for s in active_pending if s["kind"] == "quality")
        dispatch = {"action": "execute_quality", "slot": q["slot"], "headline": f"准备度绿灯（{r_score}分）：推荐今日拿下核心质量课 {q['slot']}", "detail": f"{q['title']}（约 {q['scaled_km']}km，建议 21:15 前跑完）—— {q['detail']}"}
    elif r_score >= 75 and any(s["kind"] == "long" for s in active_pending) and (dt.date.fromisoformat(today).weekday() in (5, 6) or rem_days <= 2):
        l_s = next(s for s in active_pending if s["kind"] == "long")
        dispatch = {"action": "execute_long", "slot": l_s["slot"], "headline": f"长距离窗口开启（准备度 {r_score}分）：推荐执行 {l_s['slot']}", "detail": f"{l_s['title']}（自适应里程 {l_s['scaled_km']}km）—— {l_s['detail']}"}
    else:
        pick = next((s for s in active_pending if s["kind"] == "strides" and r_score >= 70), None) or next((s for s in active_pending if s["priority"] >= 2), active_pending[0])
        dispatch = {"action": "execute_aerobic", "slot": pick["slot"], "headline": f"推荐今日执行 {pick['slot']}：{pick['title']}", "detail": f"目标约 {pick['scaled_km']}km —— {pick['detail']}"}

    week_dates = []
    for d in days_between(active_week["from"], active_week["to"]):
        d_runs = [x for x in all_plan_runs if x["day"] == d]
        week_dates.append({
            "date": d,
            "weekday": ["周一", "周二", "周三", "周四", "周五", "周六", "周日"][dt.date.fromisoformat(d).weekday()],
            "is_today": d == today,
            "busy_reason": busy_map.get(d),
            "run_km": round2(sum(float(x["distance_m"] or 0) / 1000.0 for x in d_runs)),
            "runs": [{"id": x["id"], "km": round2(float(x["distance_m"] or 0) / 1000.0), "type": x["workout_type"], "summary": x["structure_summary"]} for x in d_runs],
        })

    return {
        **overview,
        "plan_status": "active",
        "active_week": {
            "week": active_week["week"],
            "from": active_week["from"],
            "to": active_week["to"],
            "phase": active_week["phase"],
            "is_cutback": active_week["is_cutback"],
            "target_km": active_week["target_km"],
            "completed_km": round2(sum(float(x["distance_m"] or 0) / 1000.0 for x in week_runs)),
            "prev_week_km": round2(prev_km),
            "volume_scale": volume_scale,
            "scale_reason": scale_reason,
            "remaining_runnable_days": rem_days,
            "override": week_ov,
            "week_dates": week_dates,
            "pool": pool,
        },
        "today_dispatch": dispatch,
    }


def classify_ppg_strip(code: int, rris: list[int], wcs: list[int]) -> str:
    if not rris:
        return "无逐搏数据"
    if code == 1:
        return "正常窦性节律（呼吸自然起伏）"
    med = statistics.median(rris[2:]) if len(rris) > 4 else statistics.median(rris)
    non1 = sum(1 for w in wcs if w != 1)
    # Check dicrotic double-count (two consecutive beats summing cleanly to ~1 normal beat!)
    for i in range(1, len(rris) - 1):
        if rris[i] < 520 and 0.90 * med <= (rris[i] + rris[i + 1]) <= 1.15 * med:
            return f"压迫/重搏双计伪差（{rris[i]}+{rris[i+1]}={rris[i]+rris[i+1]}ms 恰等于单拍周期）"
    if code == 4:
        max_hr = 60000.0 / statistics.mean(rris)
        if max_hr < 70 and non1 / max(1, len(wcs)) >= 0.20:
            return f"低心率({max_hr:.0f}bpm)高迷走呼吸起伏 + {non1}/{len(wcs)}拍受压变形误报"
        return f"慢心率({max_hr:.0f}bpm)睡眠微觉醒/深呼吸节律波动"
    # Code 5
    sl = [(rris[i], rris[i + 1]) for i in range(1, len(rris) - 1) if rris[i] < 0.78 * med and rris[i + 1] > 1.12 * med]
    if sl:
        return f"孤立单发早搏偶联（提前 {sl[0][0]}ms → 代偿 {sl[0][1]}ms）"
    if max(rris[1:]) >= 1500 and min(rris[1:]) >= 840:
        return f"深慢呼吸迷走长间歇（最慢单拍 {max(rris[1:])}ms ≈ {60000/max(rris[1:]):.0f}bpm 触发阈值）"
    return "偶发单次脉搏间期波动（无连发快心率）"


def get_sleep_detail(conn: sqlite3.Connection, target_opt: str | None = None) -> dict:
    # Load recent Huawei sleep nights
    slp_rows = {}
    for r in conn.execute(
        """
        SELECT day, version, row_json FROM huawei_day_rows
        WHERE series = 'getHealthStat/professionalSleepTotal'
        ORDER BY day, version
        """
    ):
        ps = (json.loads(r["row_json"]).get("professionalSleep") or {})
        if ps.get("allSleepTime") and ps.get("fallAsleepTime") and ps.get("wakeupTime"):
            slp_rows[r["day"]] = ps

    nights = sorted(slp_rows.keys())
    if not nights:
        return {"available_nights": [], "selected_date": None}

    sel = target_opt if (target_opt in slp_rows) else nights[-1]
    ps = slp_rows[sel]
    fa = int(ps["fallAsleepTime"])
    wu = int(ps["wakeupTime"])
    bed = int(ps.get("goBedTime") or fa)

    d_row = conn.execute(
        """
        SELECT huawei_sleep_min, huawei_sleep_score, huawei_deep_sleep_min, huawei_light_sleep_min,
               huawei_rem_sleep_min, huawei_sleep_hr, huawei_rest_hr, huawei_sleep_hrv_ms, huawei_spo2_pct, huawei_stress
        FROM daily WHERE day = ?
        """,
        (sel,),
    ).fetchone()

    # Check preceding day's runs to compute exact pre-sleep buffer!
    prev_day = add_days(sel, -1)
    prev_runs = conn.execute(
        """
        SELECT w.id, w.local_start, w.distance_m, w.moving_s, w.elapsed_s, w.avg_hr, w.training_load, s.workout_type, s.structure_summary
        FROM workouts w LEFT JOIN workout_structure s ON s.workout=w.id
        WHERE w.day = ? AND w.sport IN ('Run','TrailRun','VirtualRun') AND w.distance_m >= 2000
        ORDER BY w.local_start
        """,
        (prev_day,),
    ).fetchall()

    pre_sleep_run = None
    if prev_runs:
        last_r = prev_runs[-1]
        sdt = dt.datetime.fromisoformat(last_r["local_start"][:19]).replace(tzinfo=ZONE)
        edt = sdt + dt.timedelta(seconds=float(last_r["elapsed_s"] or last_r["moving_s"] or 0))
        gap_h = (fa / 1000.0 - edt.timestamp()) / 3600.0
        pre_sleep_run = {
            "id": last_r["id"],
            "start_hm": sdt.strftime("%H:%M"),
            "end_hm": edt.strftime("%H:%M"),
            "km": round2(float(last_r["distance_m"]) / 1000.0),
            "avg_hr": last_r["avg_hr"],
            "load": last_r["training_load"],
            "type": last_r["workout_type"],
            "summary": last_r["structure_summary"],
            "buffer_hours": round2(gap_h),
        }

    # HR & HRV sample points from 45m before bed through 30m after wake
    win_lo, win_hi = min(bed, fa) - 2700_000, wu + 1800_000
    hrs = conn.execute(
        "SELECT start_ms, value_number FROM huawei_sample_points WHERE key='DATA_POINT_DYNAMIC_HEARTRATE' AND start_ms BETWEEN ? AND ? AND value_number>0 ORDER BY start_ms",
        (win_lo, win_hi),
    ).fetchall()
    hrvs = conn.execute(
        "SELECT start_ms, value_number FROM huawei_sample_points WHERE key='HEART_RATE_VARIABILITY' AND start_ms BETWEEN ? AND ? AND value_number>0 ORDER BY start_ms",
        (win_lo, win_hi),
    ).fetchall()

    # Half-hour clock bins
    bins_hr = defaultdict(list)
    bins_hrv = defaultdict(list)
    bin_ts = {}
    for r in hrs:
        b = (int(r["start_ms"]) // 1800_000) * 1800_000
        bins_hr[b].append(float(r["value_number"]))
        bin_ts[b] = b
    for r in hrvs:
        b = (int(r["start_ms"]) // 1800_000) * 1800_000
        bins_hrv[b].append(float(r["value_number"]))
        bin_ts[b] = b

    half_hour_series = []
    for b in sorted(bin_ts.keys()):
        hv = bins_hr.get(b, [])
        rv = bins_hrv.get(b, [])
        half_hour_series.append({
            "ts_ms": b,
            "hm": fmt_hm_ms(b),
            "asleep": (fa - 900_000) <= b <= wu,
            "hr_avg": round(statistics.mean(hv), 1) if hv else None,
            "hr_min": round(min(hv)) if hv else None,
            "hr_max": round(max(hv)) if hv else None,
            "hrv_avg": round(statistics.mean(rv)) if rv else None,
        })

    # Post-sleep H1..H8 comparison vs rest-night baseline
    hourly_post_sleep = []
    asleep_hrs = [(int(r["start_ms"]), float(r["value_number"])) for r in hrs if fa <= int(r["start_ms"]) <= wu]
    asleep_hrvs = [(int(r["start_ms"]), float(r["value_number"])) for r in hrvs if fa <= int(r["start_ms"]) <= wu]
    for h_idx in range(8):
        s0, s1 = fa + h_idx * 3600_000, min(wu, fa + (h_idx + 1) * 3600_000)
        if s0 >= wu:
            break
        sub_h = [v for t, v in asleep_hrs if s0 <= t < s1]
        sub_r = [v for t, v in asleep_hrvs if s0 <= t < s1]
        if sub_h:
            hourly_post_sleep.append({
                "hour": f"H{h_idx + 1}",
                "range": f"{fmt_hm_ms(s0)}–{fmt_hm_ms(s1)}",
                "hr_avg": round(statistics.mean(sub_h), 1),
                "rest_baseline_hr": REST_H_BASELINE[h_idx] if h_idx < len(REST_H_BASELINE) else 51.2,
                "hrv_avg": round(statistics.mean(sub_r)) if sub_r else None,
            })

    # Sleep stage hypnogram segments
    stages = []
    stage_map = {
        "PROFESSIONAL_SLEEP_DEEP": "deep",
        "PROFESSIONAL_SLEEP_DREAM": "rem",
        "PROFESSIONAL_SLEEP_SHALLOW": "light",
        "PROFESSIONAL_SLEEP_WAKE": "wake",
    }
    for sk, label in stage_map.items():
        for r in conn.execute(
            "SELECT start_ms, end_ms FROM huawei_sample_points WHERE key=? AND end_ms>? AND start_ms<? ORDER BY start_ms",
            (sk, fa, wu),
        ):
            s_c, e_c = max(fa, int(r["start_ms"])), min(wu, int(r["end_ms"]))
            if e_c > s_c:
                stages.append({"stage": label, "start_ms": s_c, "end_ms": e_c, "start_hm": fmt_hm_ms(s_c), "end_hm": fmt_hm_ms(e_c)})
    stages.sort(key=lambda x: x["start_ms"])

    # Arrhythmia PPG strips during evening -> morning window
    arr_lo = int(dt.datetime.fromisoformat(f"{prev_day}T18:00:00").replace(tzinfo=ZONE).timestamp() * 1000)
    arr_hi = int(dt.datetime.fromisoformat(f"{sel}T12:00:00").replace(tzinfo=ZONE).timestamp() * 1000)
    res_map = {}
    for r in conn.execute("SELECT start_ms, record_json FROM huawei_records WHERE series='type/500007' AND start_ms BETWEEN ? AND ?", (arr_lo, arr_hi)):
        for sp in json.loads(r["record_json"]).get("samplePoints", []):
            v = json.loads(sp["value"])
            res_map[int(r["start_ms"])] = (v.get("measureType"), v.get("ppgIrregularHeartbeat"))

    arr_strips = []
    for r in conn.execute("SELECT start_ms, record_json FROM huawei_records WHERE series='type/700004' AND start_ms BETWEEN ? AND ? ORDER BY start_ms", (arr_lo, arr_hi)):
        sms = int(r["start_ms"])
        if sms not in res_map:
            continue
        mt, code = res_map[sms]
        sd = json.loads(json.loads(r["record_json"]).get("summaryData") or "{}")
        hrri, n_len, hwc = sd.get("rriArray") or "", sd.get("rriArrayLen") or 0, sd.get("waveClass") or ""
        rris = []
        for i in range(min(n_len, len(hrri) // 4)):
            v = struct.unpack("<H", bytes.fromhex(hrri[4 * i:4 * i + 4]))[0]
            if v > 0:
                rris.append(v)
        wcs = [int(hwc[2 * i:2 * i + 2], 16) for i in range(min(len(rris), len(hwc) // 2))]
        arr_strips.append({
            "ts_ms": sms,
            "dt": fmt_dt_ms(sms),
            "hm": fmt_hm_ms(sms),
            "measure_type": mt,
            "code": code,
            "label": {1: "未见异常", 4: "疑似房颤", 5: "疑似早搏"}.get(code, f"Code {code}"),
            "mean_hr": round(60000.0 / statistics.mean(rris), 1) if rris else None,
            "rmssd": round(math.sqrt(statistics.mean((rris[i + 1] - rris[i]) ** 2 for i in range(len(rris) - 1)))) if len(rris) > 2 else None,
            "non_std_waves": sum(1 for w in wcs if w != 1),
            "total_beats": len(rris),
            "diagnosis": classify_ppg_strip(code, rris, wcs),
            "rris": rris,
            "wcs": wcs,
        })

    spo2_vals = [float(r["value_number"]) for r in conn.execute("SELECT value_number FROM huawei_sample_points WHERE key='BLOOD_OXYGEN_SATURATION' AND start_ms BETWEEN ? AND ? AND value_number>0", (fa, wu))]
    min_slp_hr = min((v for _, v in asleep_hrs), default=None)

    return {
        "available_nights": nights[-45:][::-1],
        "selected_date": sel,
        "summary": {
            "bed_hm": fmt_hm_ms(bed),
            "asleep_hm": fmt_hm_ms(fa),
            "wake_hm": fmt_hm_ms(wu),
            "asleep_ms": fa,
            "wake_ms": wu,
            "latency_min": max(0, round((fa - bed) / 60000)),
            "sleep_min": d_row["huawei_sleep_min"] if d_row else ps.get("allSleepTime"),
            "sleep_score": d_row["huawei_sleep_score"] if d_row else ps.get("sleepScore"),
            "deep_min": d_row["huawei_deep_sleep_min"] if d_row else round(sum((e["end_ms"] - e["start_ms"]) / 60000 for e in stages if e["stage"] == "deep")),
            "rem_min": d_row["huawei_rem_sleep_min"] if d_row else round(sum((e["end_ms"] - e["start_ms"]) / 60000 for e in stages if e["stage"] == "rem")),
            "light_min": d_row["huawei_light_sleep_min"] if d_row else round(sum((e["end_ms"] - e["start_ms"]) / 60000 for e in stages if e["stage"] == "light")),
            "sleep_hr_avg": d_row["huawei_sleep_hr"] if d_row else ps.get("lastAvgHeartrate"),
            "sleep_hr_min": round(min_slp_hr) if min_slp_hr else None,
            "h1_hr_avg": hourly_post_sleep[0]["hr_avg"] if hourly_post_sleep else None,
            "sleep_hrv_ms": d_row["huawei_sleep_hrv_ms"] if d_row else ps.get("lastAvgHrv"),
            "rest_hr_bpm": d_row["huawei_rest_hr"] if d_row else None,
            "spo2_avg": round(statistics.mean(spo2_vals), 1) if spo2_vals else (d_row["huawei_spo2_pct"] if d_row else None),
            "spo2_min": round(min(spo2_vals)) if spo2_vals else None,
            "pre_sleep_run": pre_sleep_run,
        },
        "half_hour_series": half_hour_series,
        "hourly_post_sleep": hourly_post_sleep,
        "stages": stages,
        "arrhythmia": {
            "total": len(arr_strips),
            "normal": sum(1 for x in arr_strips if x["code"] == 1),
            "afib_4": sum(1 for x in arr_strips if x["code"] == 4),
            "premature_5": sum(1 for x in arr_strips if x["code"] == 5),
            "strips": arr_strips,
        },
    }


def get_workouts_payload(conn: sqlite3.Connection, limit: int = 50, offset: int = 0, sport_filter: str = "running", wtype: str = "") -> dict:
    sport_clause = "w.sport IN ('Run','TrailRun','VirtualRun')" if sport_filter == "running" else ("1=1" if sport_filter == "all" else "w.sport IN ('Ride','VirtualRide')")
    params: list = []
    type_clause = ""
    if wtype:
        type_clause = " AND s.workout_type = ?"
        params.append(wtype)

    rows = conn.execute(
        f"""
        SELECT w.id, w.day, w.local_start, w.sport, w.name, w.distance_m, w.moving_s, w.elapsed_s,
               w.avg_hr, w.max_hr, w.climb_m, w.training_load, w.device_source, w.reported_race_net_s,
               s.workout_type, s.structure_summary, s.rep_count, s.fast_km, s.moderate_km, s.easy_km
        FROM workouts w LEFT JOIN workout_structure s ON s.workout=w.id
        WHERE {sport_clause} {type_clause}
        ORDER BY w.local_start DESC, w.id
        LIMIT ? OFFSET ?
        """,
        (*params, limit, offset),
    ).fetchall()

    items = []
    for r in rows:
        dist = float(r["distance_m"] or 0.0)
        mov = float(r["moving_s"] or r["elapsed_s"] or 0.0)
        pace_s = (mov / (dist / 1000.0)) if (dist >= 100 and mov > 0) else None
        sdt = dt.datetime.fromisoformat(r["local_start"][:19])
        edt = sdt + dt.timedelta(seconds=float(r["elapsed_s"] or mov))
        items.append({
            **dict(r),
            "km": round2(dist / 1000.0),
            "pace_s_km": round(pace_s, 1) if pace_s else None,
            "start_hm": sdt.strftime("%H:%M"),
            "end_hm": edt.strftime("%H:%M"),
        })

    # Weekly running mileage breakdown (last 28 weeks)
    weeks = conn.execute(
        """
        SELECT date(w.day, '-6 days', 'weekday 1') week_start,
               count(*) runs,
               round(sum(w.distance_m)/1000.0, 2) km,
               round(max(w.distance_m)/1000.0, 2) longest_km,
               round(sum(w.training_load), 1) load,
               sum(CASE WHEN s.workout_type IN ('race','time_trial_or_fast_tempo','interval','tempo') THEN 1 ELSE 0 END) quality_cnt,
               round(sum(coalesce(s.fast_km, 0)), 2) fast_km,
               round(sum(coalesce(s.moderate_km, 0)), 2) moderate_km,
               round(sum(coalesce(s.easy_km, w.distance_m/1000.0)), 2) easy_km
        FROM workouts w LEFT JOIN workout_structure s ON s.workout=w.id
        WHERE w.sport IN ('Run','TrailRun','VirtualRun')
        GROUP BY week_start
        ORDER BY week_start DESC
        LIMIT 28
        """
    ).fetchall()

    # Yearly career summary
    years = conn.execute(
        """
        SELECT substr(w.day, 1, 4) yr,
               count(*) runs,
               round(sum(w.distance_m)/1000.0, 1) km,
               round(avg(w.avg_hr), 1) avg_hr,
               sum(CASE WHEN s.workout_type IN ('race','time_trial_or_fast_tempo','interval','tempo') THEN 1 ELSE 0 END) quality_cnt,
               round(sum(coalesce(s.fast_km, 0)), 1) fast_km
        FROM workouts w LEFT JOIN workout_structure s ON s.workout=w.id
        WHERE w.sport IN ('Run','TrailRun','VirtualRun') AND w.distance_m >= 1000
        GROUP BY yr ORDER BY yr
        """
    ).fetchall()

    return {
        "workouts": items,
        "weekly_series": [dict(x) for x in reversed(weeks)],
        "yearly_summary": [dict(x) for x in years],
    }


def get_workout_detail(conn: sqlite3.Connection, wid: str) -> dict:
    row = conn.execute("SELECT * FROM workouts WHERE id = ?", (wid,)).fetchone()
    if not row:
        raise KeyError(f"Workout {wid} not found")
    w = dict(row)
    st = conn.execute(
        "SELECT workout_type, structure_summary, rep_count, fast_km, moderate_km, easy_km, bouts_json FROM workout_structure WHERE workout = ?",
        (wid,),
    ).fetchone()
    structure = None
    if st:
        bparsed = json.loads(st["bouts_json"]) if st["bouts_json"] else {}
        structure = {
            "workout_type": st["workout_type"],
            "structure_summary": st["structure_summary"],
            "rep_count": st["rep_count"],
            "fast_km": st["fast_km"],
            "moderate_km": st["moderate_km"],
            "easy_km": st["easy_km"],
            "pace_zones_km": bparsed.get("pace_zones_km"),
            "bouts": bparsed.get("bouts") or [],
        }

    # Build aligned downsampled stream (~360 points max) from intervals_streams
    stream_points = []
    if w.get("intervals_id"):
        ch_rows = conn.execute(
            "SELECT name, stream_json FROM intervals_streams WHERE activity = ? AND name IN ('time','distance','velocity_smooth','heartrate','cadence','altitude')",
            (w["intervals_id"],),
        ).fetchall()
        ch_map = {r["name"]: (json.loads(r["stream_json"]).get("data") or []) for r in ch_rows}
        times = ch_map.get("time") or []
        vel = ch_map.get("velocity_smooth") or []
        hr = ch_map.get("heartrate") or []
        dist = ch_map.get("distance") or []
        cad = ch_map.get("cadence") or []
        alt = ch_map.get("altitude") or []
        n = max(len(times), len(vel), len(hr))
        if n > 0:
            stride = max(1, n // 380)
            for i in range(0, n, stride):
                v = vel[i] if i < len(vel) else None
                pace_s = round(1000.0 / v, 1) if (v and v > 1.25) else None
                c_val = cad[i] if i < len(cad) else None
                if c_val and c_val < 115:
                    c_val = c_val * 2  # single-leg to SPM
                stream_points.append({
                    "t": times[i] if i < len(times) else i,
                    "km": round2((dist[i] / 1000.0)) if (i < len(dist) and dist[i] is not None) else None,
                    "pace_s": pace_s,
                    "hr": hr[i] if i < len(hr) else None,
                    "cadence": c_val,
                    "alt": round(alt[i], 1) if (i < len(alt) and alt[i] is not None) else None,
                })

    splits = [dict(x) for x in conn.execute("SELECT km, elapsed_s FROM huawei_splits WHERE workout=? ORDER BY km", (wid,)).fetchall()]
    laps = []
    if w.get("intervals_id"):
        for r in conn.execute("SELECT position, lap_json FROM intervals_laps WHERE activity=? ORDER BY position", (w["intervals_id"],)):
            lp = json.loads(r["lap_json"])
            d_m = lp.get("distance") or 0
            m_s = lp.get("moving_time") or lp.get("elapsed_time") or 0
            laps.append({
                "pos": r["position"],
                "label": lp.get("label") or f"Lap {r['position']}",
                "km": round2(d_m / 1000.0) if d_m else None,
                "moving_s": m_s,
                "pace_s_km": round(m_s / (d_m / 1000.0), 1) if (d_m >= 80 and m_s > 0) else None,
                "avg_hr": lp.get("average_heartrate"),
                "max_hr": lp.get("max_heartrate"),
            })

    decoupling = compute_aerobic_decoupling(stream_points, structure["workout_type"] if structure else None)
    return {"workout": w, "structure": structure, "decoupling": decoupling, "stream": stream_points, "laps": laps, "splits": splits}


def get_sync_overview(conn: sqlite3.Connection) -> dict:
    sources = [dict(r) for r in conn.execute("SELECT source, through FROM sync_sources ORDER BY source").fetchall()]
    last = conn.execute("SELECT started, finished, status, details FROM sync_runs ORDER BY id DESC LIMIT 1").fetchone()
    career = conn.execute(
        """
        SELECT count(*) total_runs,
               round(sum(distance_m)/1000.0, 1) total_km,
               round(sum(CASE WHEN substr(day,1,4)='2026' THEN distance_m ELSE 0 END)/1000.0, 1) ytd_2026_km,
               sum(CASE WHEN substr(day,1,4)='2026' THEN 1 ELSE 0 END) ytd_2026_runs
        FROM workouts WHERE sport IN ('Run','TrailRun','VirtualRun')
        """
    ).fetchone()
    return {
        "sources": sources,
        "latest_run": {**dict(last), "details": json.loads(last["details"]) if last["details"] else None} if last else None,
        "live_job": dict(SYNC_STATE),
        "career": {
            **dict(career),
            "half_marathon_pb": "1:30:35 (2026-10-25)",
        },
    }


def update_plan_file(plan_path: Path, body: dict) -> None:
    plan = json.loads(plan_path.read_text("utf-8"))
    plan.setdefault("busy_dates", {})
    plan.setdefault("week_overrides", {})
    plan.setdefault("notes", [])

    reason = str(body.get("busy_reason") or "手动标记免练休息")[:120]
    if body.get("toggle_busy_date"):
        d = str(body["toggle_busy_date"])
        if d in plan["busy_dates"]:
            del plan["busy_dates"][d]
        else:
            plan["busy_dates"][d] = reason

    for d in body.get("add_busy_dates") or []:
        plan["busy_dates"][str(d)] = reason
    for d in body.get("remove_busy_dates") or []:
        plan["busy_dates"].pop(str(d), None)

    if "week_override" in body and body["week_override"]:
        ov = body["week_override"]
        wk_key = str(int(ov["week"]))
        if ov.get("mode") == "normal" and ov.get("max_runs") is None:
            plan["week_overrides"].pop(wk_key, None)
        else:
            plan["week_overrides"][wk_key] = {
                "week": int(ov["week"]),
                "mode": ov["mode"],
                **({"max_runs": int(ov["max_runs"])} if ov.get("max_runs") is not None else {}),
                **({"note": str(ov["note"])[:200]} if ov.get("note") else {}),
            }

    if "set_race_date" in body:
        plan["goal"]["race_date"] = body["set_race_date"] or None

    if body.get("note"):
        plan["notes"].append({"at": dt.datetime.now(ZONE).isoformat(timespec="seconds"), "note": str(body["note"])[:240]})

    tmp = plan_path.with_name(f"{plan_path.name}.tmp-{os.getpid()}")
    tmp.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", "utf-8")
    os.replace(tmp, plan_path)


def trigger_background_sync() -> dict:
    with SYNC_LOCK:
        if SYNC_STATE["running"]:
            return dict(SYNC_STATE)
        SYNC_STATE["running"] = True
        SYNC_STATE["started_at"] = dt.datetime.now(ZONE).isoformat(timespec="seconds")
        SYNC_STATE["finished_at"] = None
        SYNC_STATE["error"] = None

    def worker():
        try:
            win_py, win_sync_py = discover_win_sync()
            if not win_py or not win_sync_py:
                raise RuntimeError("Windows Python runtime or sync.py path was not found.")
            proc = subprocess.run(
                [str(win_py), win_sync_py],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=180,
            )
            out = (proc.stdout or "").strip().splitlines()
            parsed = json.loads(out[-1]) if out else {"returncode": proc.returncode}
            with SYNC_LOCK:
                SYNC_STATE["last_result"] = parsed
                if proc.returncode != 0:
                    SYNC_STATE["error"] = (proc.stderr or str(parsed))[-400:]
        except Exception as exc:
            with SYNC_LOCK:
                SYNC_STATE["error"] = str(exc)[:400]
        finally:
            with SYNC_LOCK:
                SYNC_STATE["running"] = False
                SYNC_STATE["finished_at"] = dt.datetime.now(ZONE).isoformat(timespec="seconds")

    threading.Thread(target=worker, daemon=True).start()
    return dict(SYNC_STATE)


class DashboardHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC_DIR), **kwargs)

    def log_message(self, fmt: str, *args) -> None:
        # Quiet clean logs
        pass

    def send_json(self, payload: dict, status: int = HTTPStatus.OK) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if not path.startswith("/api/"):
            if path == "/":
                self.path = "/index.html"
            return super().do_GET()

        db_path = resolve_db_path()
        plan_path = resolve_plan_path(db_path)
        try:
            with open_ro_db(db_path) as conn:
                if path == "/api/overview":
                    date_opt = qs.get("date", [None])[0]
                    days = clamp(14, 365, int(qs.get("days", ["90"])[0]))
                    r_data = compute_readiness_series(conn, date_opt, int(days))
                    p_data = evaluate_plan(conn, plan_path, r_data["target_date"])
                    s_data = get_sync_overview(conn)
                    avail = [r["day"] for r in conn.execute("SELECT day FROM daily WHERE day >= '2025-09-01' ORDER BY day DESC LIMIT 180").fetchall()]
                    self.send_json({
                        "sync": s_data,
                        "available_dates": avail,
                        "readiness": r_data,
                        "plan": p_data,
                    })
                elif path == "/api/sleep-detail":
                    date_opt = qs.get("date", [None])[0]
                    self.send_json(get_sleep_detail(conn, date_opt))
                elif path == "/api/workouts":
                    limit = int(clamp(5, 200, int(qs.get("limit", ["50"])[0])))
                    offset = max(0, int(qs.get("offset", ["0"])[0]))
                    sport = qs.get("sport", ["running"])[0]
                    wtype = qs.get("workout_type", [""])[0]
                    self.send_json(get_workouts_payload(conn, limit, offset, sport, wtype))
                elif path.startswith("/api/workout/"):
                    wid = unquote(path[len("/api/workout/"):])
                    self.send_json(get_workout_detail(conn, wid))
                elif path == "/api/insights":
                    self.send_json(compute_insights_payload(conn, resolve_gear_path(db_path)))
                elif path == "/api/sync/status":
                    self.send_json({"live_job": dict(SYNC_STATE), "sync": get_sync_overview(conn)})
                else:
                    self.send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)
        except KeyError as exc:
            self.send_json({"error": str(exc)}, HTTPStatus.NOT_FOUND)
        except Exception as exc:
            traceback.print_exc()
            self.send_json({"error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        length = int(self.headers.get("Content-Length") or 0)
        raw_body = self.rfile.read(length).decode("utf-8") if length > 0 else "{}"
        body = json.loads(raw_body) if raw_body.strip() else {}

        db_path = resolve_db_path()
        plan_path = resolve_plan_path(db_path)
        try:
            if path == "/api/plan/update":
                update_plan_file(plan_path, body)
                with open_ro_db(db_path) as conn:
                    eval_date = body.get("date")
                    self.send_json({"updated": True, "plan": evaluate_plan(conn, plan_path, eval_date)})
            elif path == "/api/gear/update":
                gear_path = resolve_gear_path(db_path)
                update_gear_config(gear_path, body)
                with open_ro_db(db_path) as conn:
                    self.send_json({"updated": True, "gear": compute_gear_stats(conn, gear_path)})
            elif path == "/api/sync":
                st = trigger_background_sync()
                self.send_json({"triggered": True, "live_job": st})
            else:
                self.send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)
        except Exception as exc:
            traceback.print_exc()
            self.send_json({"error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)


class ReusableHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8788)
    args = parser.parse_args()

    STATIC_DIR.mkdir(parents=True, exist_ok=True)
    # Warm up stream analytics cache asynchronously on startup
    def _warmup():
        try:
            db_p = resolve_db_path()
            with open_ro_db(db_p) as conn:
                compute_insights_payload(conn, resolve_gear_path(db_p))
        except Exception:
            pass
    threading.Thread(target=_warmup, daemon=True).start()

    httpd = ReusableHTTPServer((args.host, args.port), DashboardHandler)
    print(f"Runner Status Dashboard listening on http://localhost:{args.port} (DB: {resolve_db_path()})", flush=True)
    httpd.serve_forever()


if __name__ == "__main__":
    main()
