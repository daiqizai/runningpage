#!/usr/bin/env python3
"""Export privacy-safe static JSON bundle (zero GPS, zero credentials) for GitHub Pages."""
from __future__ import annotations

import datetime as dt
import json
import shutil
import tempfile
from pathlib import Path

from analytics import compute_insights_payload, resolve_gear_path
from server import (
    ZONE,
    STATIC_DIR,
    compute_readiness_series,
    evaluate_plan,
    get_sleep_detail,
    get_sync_overview,
    get_workout_detail,
    get_workouts_payload,
    open_ro_db,
    resolve_db_path,
    resolve_plan_path,
)

DATA_DIR = STATIC_DIR / "data"


def sanitize_sync(sync_obj: dict) -> dict:
    out = {
        "sources": sync_obj.get("sources") or [],
        "career": sync_obj.get("career") or {},
        "exported_at": dt.datetime.now(ZONE).strftime("%Y-%m-%d %H:%M"),
    }
    return out


def sanitize_workout_row(w: dict) -> dict:
    # Keep only performance & physiological summary fields; drop internal/account IDs
    keep = (
        "id", "day", "local_start", "sport", "name", "distance_m", "moving_s", "elapsed_s",
        "avg_hr", "max_hr", "climb_m", "training_load", "device_source", "reported_race_net_s",
        "workout_type", "structure_summary", "rep_count", "fast_km", "moderate_km", "easy_km",
        "km", "pace_s_km", "start_hm", "end_hm",
    )
    return {k: w[k] for k in keep if k in w}


def write_json(path: Path, obj: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")), "utf-8")


def export_all() -> dict:
    db_path = resolve_db_path()
    plan_path = resolve_plan_path(db_path)

    if DATA_DIR.exists():
        shutil.rmtree(DATA_DIR)
    (DATA_DIR / "sleep").mkdir(parents=True, exist_ok=True)
    (DATA_DIR / "streams").mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="runner_export_") as tmpdir:
        local_db = Path(tmpdir) / "health.sqlite"
        shutil.copyfile(db_path, local_db)
        return _export_from_db(local_db, db_path, plan_path)


def _export_from_db(local_db: Path, orig_db_path: Path, plan_path: Path) -> dict:
    with open_ro_db(local_db) as conn:
        # 1. Overview (full 365-day readiness & PMC history + plan + career KPIs)
        r_data = compute_readiness_series(conn, None, 365)
        p_data = evaluate_plan(conn, plan_path, r_data["target_date"])
        s_data = sanitize_sync(get_sync_overview(conn))
        avail_dates = [x["day"] for x in reversed(r_data["history"])]
        write_json(DATA_DIR / "overview.json", {
            "mode": "static",
            "sync": s_data,
            "available_dates": avail_dates,
            "readiness": r_data,
            "plan": p_data,
        })

        # 2. All Huawei Sleep + PPG beat-to-beat nights
        all_nights = [
            r["day"]
            for r in conn.execute(
                """
                SELECT DISTINCT day FROM huawei_day_rows
                WHERE series = 'getHealthStat/professionalSleepTotal'
                ORDER BY day DESC
                """
            ).fetchall()
        ]
        sleep_cache = {}
        exported_nights = []
        for night in all_nights:
            detail = get_sleep_detail(conn, night)
            if detail.get("selected_date") == night:
                exported_nights.append(night)
                sleep_cache[night] = detail
        for night in exported_nights:
            detail = sleep_cache[night]
            detail["available_nights"] = exported_nights
            write_json(DATA_DIR / "sleep" / f"{night}.json", detail)

        # 3. Full career running workouts list (up to 1000 runs) + weekly/yearly summaries
        w_payload = get_workouts_payload(conn, limit=1000, offset=0, sport_filter="running", wtype="")
        w_payload["workouts"] = [sanitize_workout_row(x) for x in w_payload["workouts"]]
        write_json(DATA_DIR / "workouts.json", w_payload)

        # 4. Second-by-second pace/HR streams (ZERO GPS!) for recent 120 runs + all career quality/long sessions
        stream_count = 0
        for idx, w in enumerate(w_payload["workouts"]):
            wid = w["id"]
            is_key_session = (w.get("workout_type") in ("interval", "tempo", "time_trial_or_fast_tempo", "race", "lsd", "easy_with_strides")) or (w.get("km") or 0) >= 14.0
            if idx >= 120 and not is_key_session:
                continue
            det = get_workout_detail(conn, wid)
            # Strip altitude/GPS, downsample to <=260 points for ultra-fast mobile loading
            raw_pts = det.get("stream") or []
            step = max(1, len(raw_pts) // 260)
            clean_pts = [
                {
                    "t": p["t"],
                    "km": p.get("km"),
                    "pace_s": p.get("pace_s"),
                    "hr": p.get("hr"),
                    **({"cadence": p["cadence"]} if p.get("cadence") else {}),
                }
                for p in raw_pts[::step]
            ]
            safe_det = {
                "workout": sanitize_workout_row(det["workout"]),
                "structure": det.get("structure"),
                "decoupling": det.get("decoupling"),
                "stream": clean_pts,
                "splits": det.get("splits") or [],
            }
            write_json(DATA_DIR / "streams" / f"{wid}.json", safe_det)
            stream_count += 1

        # 5. Advanced Insights (PR Wall, Race Predictor, Eddington, EF Curve, Heatmap, Gear, Privacy-Safe Silhouettes)
        insights = compute_insights_payload(conn, resolve_gear_path(orig_db_path))
        write_json(DATA_DIR / "insights.json", insights)

    total_bytes = sum(f.stat().st_size for f in DATA_DIR.rglob("*.json"))
    summary = {
        "target_date": r_data["target_date"],
        "history_days": len(r_data["history"]),
        "sleep_nights": len(exported_nights),
        "workouts": len(w_payload["workouts"]),
        "streams_exported": stream_count,
        "bundle_mb": round(total_bytes / (1024 * 1024), 2),
    }
    print(json.dumps(summary, ensure_ascii=False))
    return summary


if __name__ == "__main__":
    export_all()
