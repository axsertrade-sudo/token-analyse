"""
app.py — Token Risk Scanner v2 — Flask Application
Parallel execution via ThreadPoolExecutor.
"""
import os
import time
import uuid
import logging
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed

from flask import Flask, jsonify, render_template, request
from dotenv import load_dotenv

load_dotenv()

from utils import setup_logging, validate_address

setup_logging()
logger = logging.getLogger(__name__)

import market_data
import solana_analyzer
import base_analyzer
import social
import scorer

app = Flask(__name__)

HELIUS_API_KEY = os.environ.get("HELIUS_API_KEY", "")
BASESCAN_API_KEY = os.environ.get("BASESCAN_API_KEY", "")
RUGCHECK_API_KEY = os.environ.get("RUGCHECK_API_KEY", "")

jobs: dict = {}
jobs_lock = threading.Lock()
JOB_TTL = 3600


def _purge_old_jobs():
    cutoff = time.time() - JOB_TTL
    to_delete = [jid for jid, j in jobs.items() if j.get("created_at", 0) < cutoff]
    for jid in to_delete:
        del jobs[jid]


def _update_job(job_id: str, **kwargs):
    with jobs_lock:
        job = jobs.get(job_id)
        if job:
            job.update(kwargs)


def run_analysis(job_id: str, address: str, chain: str):
    start_time = time.time()

    def step(pct: int, msg: str):
        _update_job(job_id, progress=pct, current_step=msg)
        logger.info(f"[{job_id[:8]}] {pct}% — {msg}")

    try:
        step(0, "Validating address...")

        # ── Parallel phase: DexScreener + primary security API ───────────
        step(5, "Fetching market data and security info in parallel...")

        dex = None
        onchain_data = None

        with ThreadPoolExecutor(max_workers=2) as executor:
            future_dex = executor.submit(market_data.get_market_data, address, chain)

            if chain == "solana":
                future_onchain = executor.submit(
                    solana_analyzer.analyze_solana, address, HELIUS_API_KEY, RUGCHECK_API_KEY
                )
            else:
                future_onchain = executor.submit(
                    base_analyzer.analyze_base, address, BASESCAN_API_KEY or None
                )

            # Collect results
            for future in as_completed([future_dex, future_onchain]):
                try:
                    if future == future_dex:
                        dex = future.result()
                        step(35, "Market data received")
                    else:
                        onchain_data = future.result()
                        step(50, "Security/holder data received")
                except Exception as e:
                    if future == future_dex:
                        logger.error(f"[{job_id[:8]}] DexScreener failed: {e}")
                        step(35, "Market data failed — continuing...")
                    else:
                        logger.error(f"[{job_id[:8]}] On-chain analysis failed: {e}", exc_info=True)
                        step(50, "Security analysis failed — continuing...")

        # Ensure we have at least empty onchain data
        if onchain_data is None:
            onchain_data = {}

        # Token name from DexScreener
        token_name = (dex or {}).get("base_token_name") or ""
        token_symbol = (dex or {}).get("base_token_symbol") or ""

        # ── Social check (GitHub) ────────────────────────────────────────
        step(80, "Checking social/dev signals...")
        soc = None
        try:
            soc = social.check_social(token_name, token_symbol)
        except Exception as e:
            logger.error(f"[{job_id[:8]}] Social check failed: {e}")

        step(85, "Social data received")

        # ── Risk scoring ─────────────────────────────────────────────────
        step(90, "Calculating risk score...")
        try:
            risk = scorer.calculate_score(chain, dex, onchain_data, soc or {})
        except Exception as e:
            logger.error(f"[{job_id[:8]}] Scoring failed: {e}", exc_info=True)
            risk = {
                "total_score": 0,
                "risk_level": "CRITICAL",
                "categories": {},
                "red_flags": ["Scoring engine error"],
                "green_flags": [],
            }

        step(95, "Compiling results...")

        duration = round(time.time() - start_time, 2)

        # Build data sources list
        data_sources = ["DexScreener"] if dex else []
        if chain == "solana":
            if onchain_data.get("_rugcheck_available"):
                data_sources.append("RugCheck")
            data_sources.append("Helius")
        else:
            data_sources.extend(["GoPlus", "Base RPC"])
            if BASESCAN_API_KEY:
                data_sources.append("Basescan")
        if soc and soc.get("github_found"):
            data_sources.append("GitHub")

        result = {
            "token": {
                "name": token_name or "Unknown",
                "symbol": token_symbol or "???",
                "chain": chain,
                "address": address,
            },
            "market": dex,
            "onchain": onchain_data,
            "social": soc,
            "risk": risk,
            "data_sources": data_sources,
            "analysis_time_sec": duration,
            "timestamp": int(time.time()),
        }

        step(100, "Analysis complete")
        _update_job(job_id, status="completed", progress=100, result=result)
        logger.info(f"[{job_id[:8]}] Complete in {duration}s — score: {risk['total_score']} {risk['risk_level']}")

    except Exception as e:
        logger.error(f"[{job_id[:8]}] Unexpected error: {e}", exc_info=True)
        _update_job(job_id, status="error", progress=100, error=str(e))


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

    # Auto-detect chain or use override
    try:
        address, detected_chain = validate_address(raw_address)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400

    chain = chain_override if chain_override in ("solana", "base") else detected_chain

    with jobs_lock:
        _purge_old_jobs()
        job_id = str(uuid.uuid4())
        jobs[job_id] = {
            "status": "running",
            "progress": 0,
            "current_step": "Queued...",
            "result": None,
            "error": None,
            "created_at": time.time(),
        }

    thread = threading.Thread(target=run_analysis, args=(job_id, address, chain), daemon=True)
    thread.start()

    return jsonify({"job_id": job_id})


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
    return jsonify({"status": "ok", "version": "2.1"})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    app.run(host="0.0.0.0", port=port, debug=False, threaded=True)
