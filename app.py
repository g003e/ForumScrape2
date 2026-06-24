"""
Airline Edge Pro — Flask Web Server
Serves the interactive UI and REST API endpoints.
Manages recurring scan schedules via APScheduler.
"""

from __future__ import annotations

import datetime
import json
import logging
import os
from pathlib import Path

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.interval import IntervalTrigger
from flask import Flask, jsonify, request, send_from_directory
from flask_cors import CORS

import emailer
import scanner

# ── Config ─────────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
log = logging.getLogger(__name__)

RESULTS_FILE   = "last_results.json"
SCHEDULES_FILE = "schedules.json"

app = Flask(__name__, static_folder=".", static_url_path="")
CORS(app)

scheduler = BackgroundScheduler(daemon=True)
scheduler.start()

# ── Persistence ────────────────────────────────────────────────────────────────

def _load_json(path: str) -> dict | list:
    if Path(path).exists():
        with open(path) as f:
            return json.load(f)
    return {} if path == RESULTS_FILE else []


def _save_json(path: str, data) -> None:
    with open(path, "w") as f:
        json.dump(data, f, indent=2)


# ── Background job ─────────────────────────────────────────────────────────────

def _run_scheduled_job(schedule_id: str, api_key: str, hours: int, emails: list[str], smtp: dict):
    log.info(f"Scheduled scan [{schedule_id}] starting...")
    try:
        result = scanner.run_full_scan(api_key=api_key, hours=hours)
        _save_json(RESULTS_FILE, result)
        for addr in emails:
            if smtp:
                emailer.send_report(result, addr, **smtp)
    except Exception as e:
        log.error(f"Scheduled scan [{schedule_id}] failed: {e}")


# ── Routes ─────────────────────────────────────────────────────────────────────

@app.route("/")
def index():
    return send_from_directory(".", "index.html")


# ── Scan ──────────────────────────────────────────────────────────────────────

@app.route("/api/scan", methods=["POST"])
def api_scan():
    body    = request.get_json(silent=True) or {}
    api_key = body.get("api_key", "").strip()
    hours   = int(body.get("hours", 48))

    if not api_key:
        return jsonify({"error": "Anthropic API key required"}), 400

    try:
        result = scanner.run_full_scan(api_key=api_key, hours=hours)
        _save_json(RESULTS_FILE, result)
        return jsonify(result)
    except Exception as e:
        log.exception("Scan error")
        return jsonify({"error": str(e)}), 500


@app.route("/api/results/latest", methods=["GET"])
def api_latest():
    data = _load_json(RESULTS_FILE)
    if not data:
        return jsonify({"error": "No results yet"}), 404
    return jsonify(data)


# ── Schedules ─────────────────────────────────────────────────────────────────

FREQ_TO_HOURS = {
    "every_6h":  6,
    "every_12h": 12,
    "every_24h": 24,
    "every_48h": 48,
}


@app.route("/api/schedules", methods=["GET"])
def api_list_schedules():
    schedules = _load_json(SCHEDULES_FILE)
    # Attach next_run from live scheduler
    for s in schedules:
        job = scheduler.get_job(s["id"])
        if job and job.next_run_time:
            s["next_run"] = job.next_run_time.isoformat()
        else:
            s["next_run"] = None
    return jsonify(schedules)


@app.route("/api/schedules", methods=["POST"])
def api_create_schedule():
    body    = request.get_json(silent=True) or {}
    api_key = body.get("api_key", "").strip()
    emails  = [e.strip() for e in body.get("emails", "").split(",") if e.strip()]
    freq    = body.get("frequency", "every_12h")
    hours   = int(body.get("hours", 48))
    smtp    = body.get("smtp", {})

    if not api_key:
        return jsonify({"error": "API key required"}), 400
    if not emails:
        return jsonify({"error": "At least one email address required"}), 400

    schedule_id  = datetime.datetime.utcnow().strftime("%Y%m%d%H%M%S")
    freq_hours   = FREQ_TO_HOURS.get(freq, 12)
    trigger      = IntervalTrigger(hours=freq_hours)

    scheduler.add_job(
        _run_scheduled_job,
        trigger=trigger,
        id=schedule_id,
        args=[schedule_id, api_key, hours, emails, smtp],
        replace_existing=True,
        misfire_grace_time=3600,
    )

    job      = scheduler.get_job(schedule_id)
    next_run = job.next_run_time.isoformat() if job and job.next_run_time else None

    record = {
        "id":        schedule_id,
        "emails":    emails,
        "frequency": freq,
        "hours":     hours,
        "has_smtp":  bool(smtp),
        "created":   datetime.datetime.utcnow().isoformat() + "Z",
        "next_run":  next_run,
    }

    schedules = _load_json(SCHEDULES_FILE)
    schedules.append(record)
    _save_json(SCHEDULES_FILE, schedules)

    return jsonify(record), 201


@app.route("/api/schedules/<schedule_id>", methods=["DELETE"])
def api_delete_schedule(schedule_id: str):
    if scheduler.get_job(schedule_id):
        scheduler.remove_job(schedule_id)

    schedules = [s for s in _load_json(SCHEDULES_FILE) if s["id"] != schedule_id]
    _save_json(SCHEDULES_FILE, schedules)

    return jsonify({"deleted": schedule_id})


# ── Email test ─────────────────────────────────────────────────────────────────

@app.route("/api/test-email", methods=["POST"])
def api_test_email():
    body = request.get_json(silent=True) or {}
    smtp = {
        "smtp_host": body.get("smtp_host", ""),
        "smtp_port": int(body.get("smtp_port", 587)),
        "smtp_user": body.get("smtp_user", ""),
        "smtp_pass": body.get("smtp_pass", ""),
    }
    dummy = {
        "scan_timestamp": datetime.datetime.utcnow().isoformat() + "Z",
        "hours_covered":  48,
        "total_signals":  0,
        "posts_scraped":  {k: 0 for k in scanner.FORUM_SCRAPERS},
        "signals_by_forum": {k: [] for k in scanner.FORUM_SCRAPERS},
    }
    ok = emailer.send_report(dummy, body.get("email", ""), **smtp)
    return jsonify({"success": ok})


# ──────────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    print("\n  ✈  Airline Edge Pro")
    print("  Server → http://localhost:5050\n")
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5050)), debug=False, use_reloader=False)
