"""
app.py — Token Risk Scanner v2 — Flask Application
Conservative scoring with bounded background concurrency and source-quality reporting.
"""
import logging
import os
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed

from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request

load_dotenv()

from utils import setup_logging, validate_address

setup_logging()
logger = logging.getLogger(__name__)

import base_analyzer
import market_data
import scorer
import social
import solana_analyzer

app = Flask(__name__)

HELIUS_API_KEY = os.environ.get("HELIUS_API_KEY", "")
BASESCAN_API_KEY = os.environ.get("BASESCAN_API_KEY", "")
RUGCHECK_API_KEY = os.environ.get("RUGCHECK_API_KEY", "")

JOB_TTL = int(os.environ.get("JOB_TTL_SECONDS", "3600"))
JOB_PURGE_INTERVAL = int(os.environ.get("JOB_PURGE_INTERVAL_SECONDS", "300"))
MAX_ACTIVE_JOBS = max(1, int(os.environ.get("MAX_ACTIVE_JOBS", "6")))
MAX_STORED_JOBS = max(MAX_ACTIVE_JOBS, int(os.environ.get("MAX_STORED_JOBS", "200")))

jobs: dict = {}
jobs_lock = threading.Lock()
analysis_executor = ThreadPoolExecutor(max_workers=MAX_ACTIVE_JOBS, thread_name_prefix="analysis-job")

SOURCE_LABELS = {
    "dexscreener": "DexScreener",
    "goplus": "GoPlus",
    "base_rpc": "Base RPC",
    "basescan_source": "Basescan",
    "basescan_deployer": "Basescan",
    "rugcheck": "RugCheck",
    "helius_holders": "Helius",
    "helius_deployer": "Helius",
    "github": "GitHub",
}


def _purge_old_jobs_locked():
    cutoff = time.time() - JOB_TTL
    stale = [job_id for job_id, job in jobs.items() if job.get("created_at", 0) < cutoff]
    for job_id in stale:
        del jobs[job_id]


def _trim_jobs_locked():
    if len(jobs) <= MAX_STORED_JOBS:
        return
    ordered = sorted(jobs.items(), key=lambda item: item[1].get("created_at", 0))
    for job_id, job in ordered:
        if len(jobs) <= MAX_STORED_JOBS:
            break
        if job.get("status") != "running":
            del jobs[job_id]


def _running_jobs_locked() -> int:
    return sum(1 for job in jobs.values() if job.get("status") == "running")


def _update_job(job_id: str, **kwargs):
    with jobs_lock:
        job = jobs.get(job_id)
        if job:
            job.update(kwargs)


def _housekeeper():
    while True:
        time.sleep(JOB_PURGE_INTERVAL)
        with jobs_lock:
            _purge_old_jobs_locked()
            _trim_jobs_locked()


def _collect_source_status(*payloads: dict | None) -> dict:
    merged = {}
    for payload in payloads:
        for key, meta in ((payload or {}).get("_source_status") or {}).items():
            merged[key] = meta or {}
    return merged


def _summarize_analysis_quality(source_status: dict) -> tuple[str, float, list[str], list[str]]:
    considered = []
    warnings = []
    data_sources = []
    blocking = 0
    degraded = 0

    for key, meta in source_status.items():
        status = (meta or {}).get("status", "unknown")
        detail = (meta or {}).get("detail", "")
        confidence = float((meta or {}).get("confidence") or 0.0)
        label = SOURCE_LABELS.get(key, key.replace("_", " ").title())

        if status not in {"unknown", "not_checked"}:
            considered.append(confidence)
        if status in {"ok", "partial", "heuristic"}:
            data_sources.append(label)
        if status in {"error", "missing"}:
            blocking += 1
        elif status in {"partial", "heuristic", "not_found", "ambiguous"}:
            degraded += 1

        if status in {"error", "missing", "partial", "heuristic", "not_found", "ambiguous"} and detail:
            warnings.append(f"{label}: {detail}")

    confidence = round(sum(considered) / len(considered), 2) if considered else 0.0
    if confidence >= 0.8 and blocking == 0 and degraded <= 1:
        quality = "HIGH"
    elif confidence >= 0.55 and blocking <= 1:
        quality = "MEDIUM"
    else:
        quality = "LOW"

    return quality, confidence, list(dict.fromkeys(warnings)), list(dict.fromkeys(data_sources))


def run_analysis(job_id: str, address: str, chain: str):
    start_time = time.time()

    def step(progress: int, message: str):
        _update_job(job_id, progress=progress, current_step=message)
        logger.info(f"[{job_id[:8]}] {progress}% — {message}")

    try:
        step(0, "Validating address...")
        step(5, "Fetching market data and on-chain signals in parallel...")

        market = None
        onchain_data = None

        with ThreadPoolExecutor(max_workers=2) as executor:
            future_market = executor.submit(market_data.get_market_data, address, chain)
            if chain == "solana":
                future_onchain = executor.submit(
                    solana_analyzer.analyze_solana,
                    address,
                    HELIUS_API_KEY,
                    RUGCHECK_API_KEY,
                )
            else:
                future_onchain = executor.submit(
                    base_analyzer.analyze_base,
                    address,
                    BASESCAN_API_KEY or None,
                )

            for future in as_completed([future_market, future_onchain]):
                try:
                    if future == future_market:
                        market = future.result()
                        step(35, "Market data received")
                    else:
                        onchain_data = future.result()
                        step(55, "On-chain analysis received")
                except Exception as exc:
                    if future == future_market:
                        logger.error(f"[{job_id[:8]}] Market data failed: {exc}")
                        step(35, "Market data failed — continuing...")
                    else:
                        logger.error(f"[{job_id[:8]}] On-chain analysis failed: {exc}", exc_info=True)
                        step(55, "On-chain analysis failed — continuing...")

        market = market or {}
        onchain_data = onchain_data or {}

        token_name = market.get("base_token_name") or ""
        token_symbol = market.get("base_token_symbol") or ""
        official_urls = (market.get("website_urls") or []) + (market.get("social_urls") or [])

        step(75, "Checking social/dev signals...")
        social_data = {}
        try:
            social_data = social.check_social(token_name, token_symbol, official_urls=official_urls)
        except Exception as exc:
            logger.error(f"[{job_id[:8]}] Social check failed: {exc}")
            social_data = {
                "_source_status": {
                    "github": {
                        "status": "error",
                        "detail": f"GitHub check failed: {exc}",
                        "confidence": 0.0,
                    }
                }
            }

        step(85, "Calculating risk score...")
        try:
            risk = scorer.calculate_score(chain, market, onchain_data, social_data)
        except Exception as exc:
            logger.error(f"[{job_id[:8]}] Scoring failed: {exc}", exc_info=True)
            risk = {
                "total_score": 0,
                "risk_level": "CRITICAL",
                "categories": {},
                "red_flags": ["Scoring engine error"],
                "green_flags": [],
            }

        source_status = _collect_source_status(market, onchain_data, social_data)
        analysis_quality, analysis_confidence, analysis_warnings, data_sources = _summarize_analysis_quality(source_status)

        step(95, "Compiling results...")
        duration = round(time.time() - start_time, 2)

        result = {
            "token": {
                "name": token_name or "Unknown",
                "symbol": token_symbol or "???",
                "chain": chain,
                "address": address,
            },
            "market": market,
            "onchain": onchain_data,
            "social": social_data,
            "risk": risk,
            "source_status": source_status,
            "data_sources": data_sources,
            "analysis_quality": analysis_quality,
            "analysis_confidence": analysis_confidence,
            "analysis_warnings": analysis_warnings,
            "analysis_time_sec": duration,
            "timestamp": int(time.time()),
        }

        step(100, "Analysis complete")
        _update_job(job_id, status="completed", progress=100, result=result, completed_at=time.time())
        logger.info(
            f"[{job_id[:8]}] Complete in {duration}s — score: {risk['total_score']} {risk['risk_level']} ({analysis_quality})"
        )
    except Exception as exc:
        logger.error(f"[{job_id[:8]}] Unexpected error: {exc}", exc_info=True)
        _update_job(job_id, status="error", progress=100, error=str(exc), completed_at=time.time())


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/analyze", methods=["POST"])
def analyze():
    payload = request.get_json(silent=True) or {}
    raw_address = (payload.get("address") or payload.get("contract") or "").strip()
    chain_override = (payload.get("chain") or "").strip().lower()

    if not raw_address:
        return jsonify({"error": "address is required"}), 400

    try:
        address, detected_chain = validate_address(raw_address)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    chain = chain_override if chain_override in ("solana", "base") else detected_chain

    with jobs_lock:
        _purge_old_jobs_locked()
        _trim_jobs_locked()
        active_jobs = _running_jobs_locked()
        if active_jobs >= MAX_ACTIVE_JOBS:
            return jsonify(
                {
                    "error": "analysis queue is full, please retry shortly",
                    "active_jobs": active_jobs,
                    "max_active_jobs": MAX_ACTIVE_JOBS,
                }
            ), 429

        job_id = str(uuid.uuid4())
        jobs[job_id] = {
            "status": "running",
            "progress": 0,
            "current_step": "Queued...",
            "result": None,
            "error": None,
            "created_at": time.time(),
            "completed_at": None,
        }

    try:
        analysis_executor.submit(run_analysis, job_id, address, chain)
    except Exception as exc:
        logger.error(f"Failed to submit analysis job: {exc}", exc_info=True)
        with jobs_lock:
            jobs.pop(job_id, None)
        return jsonify({"error": "failed to queue analysis"}), 500

    return jsonify({"job_id": job_id, "max_active_jobs": MAX_ACTIVE_JOBS})


@app.route("/status/<job_id>")
def status(job_id: str):
    with jobs_lock:
        job = jobs.get(job_id)
        if not job:
            return jsonify({"error": "job not found"}), 404
        snapshot = {
            "status": job["status"],
            "progress": job["progress"],
            "current_step": job.get("current_step", ""),
            "result": job["result"],
            "error": job["error"],
        }
    return jsonify(snapshot)


@app.route("/health")
def health():
    with jobs_lock:
        active_jobs = _running_jobs_locked()
        stored_jobs = len(jobs)
    return jsonify(
        {
            "status": "ok",
            "version": "2.2",
            "active_jobs": active_jobs,
            "max_active_jobs": MAX_ACTIVE_JOBS,
            "stored_jobs": stored_jobs,
        }
    )


threading.Thread(target=_housekeeper, daemon=True, name="job-housekeeper").start()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    app.run(host="0.0.0.0", port=port, debug=False, threaded=True)
