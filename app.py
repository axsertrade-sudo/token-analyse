import os
import threading
import time
import uuid
from datetime import datetime, timezone

from flask import Flask, jsonify, render_template, request

import onchain
import social


app = Flask(__name__)

jobs = {}
jobs_lock = threading.Lock()
MAX_LOG_LINES = 200


def append_job_log(job_id: str, message: str) -> None:
    with jobs_lock:
        job = jobs[job_id]
        job["log"].append({"ts": time.time(), "msg": message})
        if len(job["log"]) > MAX_LOG_LINES:
            job["log"] = job["log"][-MAX_LOG_LINES:]


def update_job(job_id: str, *, status=None, progress=None, result=None, error=None) -> None:
    with jobs_lock:
        job = jobs[job_id]
        if status is not None:
            job["status"] = status
        if progress is not None:
            job["progress"] = progress
        if result is not None:
            job["result"] = result
        if error is not None:
            job["error"] = error


def calculate_risk(data: dict) -> dict:
    score = 0
    flags = []

    def flag(level: str, message: str, points: int) -> None:
        nonlocal score
        score += points
        flags.append({"level": level, "msg": message})

    top_holder = float(data.get("top_holder_pct") or 0)
    suspicious_count = int(data.get("suspicious_wallet_count") or 0)
    cluster_count = int(data.get("cluster_count") or 0)
    token_age_days = data.get("token_age_days")

    if top_holder > 50:
        flag("CRITICAL", f"Top holder controls {top_holder:.2f}% of supply", 30)
    elif top_holder > 30:
        flag("HIGH", f"Top holder controls {top_holder:.2f}% of supply", 20)
    elif top_holder > 15:
        flag("MEDIUM", f"Top holder controls {top_holder:.2f}% of supply", 10)

    if suspicious_count > 10:
        flag("CRITICAL", f"{suspicious_count} suspicious wallets detected", 25)
    elif suspicious_count > 3:
        flag("HIGH", f"{suspicious_count} suspicious wallets detected", 15)
    elif suspicious_count > 0:
        flag("MEDIUM", f"{suspicious_count} suspicious wallet(s) detected", 8)

    if cluster_count > 5:
        flag("HIGH", f"{cluster_count} coordinated clusters detected", 20)
    elif cluster_count > 2:
        flag("MEDIUM", f"{cluster_count} coordinated clusters detected", 10)

    if token_age_days is not None:
        if token_age_days < 1:
            flag("HIGH", f"Token age is {token_age_days * 24:.1f} hours", 15)
        elif token_age_days < 7:
            flag("MEDIUM", f"Token age is {token_age_days:.1f} days", 8)

    github = data.get("github") or {}
    if not github.get("found"):
        flag("MEDIUM", "No GitHub repository found", 10)
    else:
        days_since_commit = github.get("days_since_commit")
        if days_since_commit is not None and days_since_commit > 180:
            flag("HIGH", f"GitHub repository looks abandoned ({days_since_commit} days)", 15)

    score = min(score, 100)
    if score >= 60:
        level, color = "CRITICAL", "#ff4d4d"
    elif score >= 40:
        level, color = "HIGH", "#ff9f1c"
    elif score >= 20:
        level, color = "MEDIUM", "#ffe066"
    else:
        level, color = "LOW", "#00ff41"

    if not flags:
        flags.append({"level": "OK", "msg": "No major risk factors detected"})

    return {"score": score, "level": level, "color": color, "flags": flags}


def run_analysis(job_id: str, contract: str, chain: str) -> None:
    def progress(message: str, percent=None) -> None:
        if percent is not None:
            update_job(job_id, progress=percent)
        append_job_log(job_id, message)

    try:
        update_job(job_id, status="running", progress=2)
        append_job_log(job_id, f"Starting {chain.upper()} analysis for {contract}")

        if chain == "base":
            chain_data = onchain.analyze_base(contract, progress_cb=progress)
        else:
            chain_data = onchain.analyze_solana(contract, progress_cb=progress)

        update_job(job_id, progress=72)
        append_job_log(job_id, "Collecting social signals")

        token_name = chain_data.get("name") or ""
        token_symbol = chain_data.get("symbol") or ""
        github_data = social.fetch_github(token_name, token_symbol)
        twitter_data = social.fetch_twitter(token_name, token_symbol)

        update_job(job_id, progress=88)
        append_job_log(job_id, "Calculating risk score")

        merged = {**chain_data, "github": github_data, "twitter": twitter_data}
        risk = calculate_risk(merged)
        result = {
            **merged,
            "contract": contract,
            "chain": chain,
            "risk_score": risk["score"],
            "risk_level": risk["level"],
            "risk_color": risk["color"],
            "risk_flags": risk["flags"],
            "analyzed_at": datetime.now(timezone.utc).isoformat(),
        }

        update_job(job_id, status="complete", progress=100, result=result)
        append_job_log(job_id, f"Analysis complete: {risk['level']} risk ({risk['score']}/100)")
    except Exception as exc:
        update_job(job_id, status="error", progress=100, error=str(exc))
        append_job_log(job_id, f"ERROR: {exc}")


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/analyze", methods=["POST"])
def analyze():
    payload = request.get_json(silent=True) or {}
    contract = (payload.get("contract") or "").strip()
    chain = (payload.get("chain") or "").strip().lower()

    if not contract:
        return jsonify({"error": "contract address is required"}), 400
    if chain not in {"base", "solana"}:
        return jsonify({"error": "chain must be base or solana"}), 400

    job_id = str(uuid.uuid4())
    with jobs_lock:
        jobs[job_id] = {
            "status": "queued",
            "progress": 0,
            "log": [],
            "result": None,
            "error": None,
            "created_at": time.time(),
        }

    thread = threading.Thread(target=run_analysis, args=(job_id, contract, chain), daemon=True)
    thread.start()
    return jsonify({"job_id": job_id})


@app.route("/status/<job_id>")
def status(job_id: str):
    with jobs_lock:
        job = jobs.get(job_id)
        if not job:
            return jsonify({"error": "job not found"}), 404
        snapshot = dict(job)
    return jsonify(snapshot)


@app.route("/health")
def health():
    return jsonify({"status": "ok", "app": "token-risk"})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    app.run(host="0.0.0.0", port=port, debug=False)
