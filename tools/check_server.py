#!/usr/bin/env python3
"""Inspect a local llama.cpp server, with an optional bounded concurrency test."""
import argparse
import concurrent.futures
import datetime
import http.client
import json
import os
import socket
import sys
import threading
import time


def request(path, payload=None):
    conn = http.client.HTTPConnection("127.0.0.1", args.port, timeout=120)
    headers = {"Connection": "close", "Content-Type": "application/json"}
    if os.environ.get("LLAMA_API_KEY"):
        headers["Authorization"] = "Bearer " + os.environ["LLAMA_API_KEY"]
    try:
        conn.request("POST" if payload else "GET", path,
                     json.dumps(payload) if payload else None, headers)
        response = conn.getresponse()
        if response.status != 200:
            raise RuntimeError(f"{path}: HTTP {response.status} {response.reason}")
        return json.load(response)
    finally:
        conn.close()


def active_slots():
    # Do not log prompts, outputs, or settings from other clients.
    return sum(slot["is_processing"] for slot in request("/slots"))


def generate(model, label, gate):
    expected = " ".join(f"{label}{i}" for i in range(1, 9))
    payload = {
        "model": model, "temperature": 0, "seed": 42, "max_tokens": 64,
        "reasoning_effort": "off",
        "messages": [{"role": "user", "content":
                      f"Reply with exactly this text, without quotes or punctuation: {expected}"}],
    }
    gate.wait(timeout=10)
    started = time.monotonic()
    result = request("/v1/chat/completions", payload)
    elapsed = time.monotonic() - started
    answer = result["choices"][0]
    timings = result.get("timings", {})
    return {
        "expected": expected,
        "correct": (answer["message"]["content"] or "").strip() == expected,
        "finish": answer["finish_reason"],
        "seconds": round(elapsed, 3),
        "completion_tokens": result["usage"]["completion_tokens"],
        "generation_tokens_per_s": timings.get("predicted_per_second"),
        "prompt_ms": timings.get("prompt_ms"),
        "cached_tokens": timings.get("cache_n"),
    }


def main():
    health = request("/health")["status"]
    props = request("/props")
    model = props["model_alias"]
    report = {
        "time_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "host": socket.gethostname(), "port": args.port, "status": health,
        "model": model, "build": props.get("build_info"),
        "slots": props["total_slots"], "active_requests": active_slots(),
        "context_per_slot": props["default_generation_settings"]["n_ctx"],
    }
    ok = health == "ok"
    if args.probe:
        n = args.requests
        if not ok or report["active_requests"] or report["slots"] < n:
            raise RuntimeError("Probe skipped. Requires a healthy, idle server with enough slots.")
        gate = threading.Barrier(n)
        peak = 0
        with concurrent.futures.ThreadPoolExecutor(max_workers=n) as pool:
            jobs = [pool.submit(generate, model, label, gate) for label in ("A", "B")[:n]]
            while not all(job.done() for job in jobs):
                peak = max(peak, active_slots())
                if peak >= n:
                    break
                time.sleep(0.05)
            results = [job.result() for job in jobs]
        report.update(peak_active=peak, reasoning_effort="off", results=results)
        ok = peak == n and all(r["correct"] and r["finish"] == "stop" for r in results)
        report["passed"] = ok
    print(json.dumps(report, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--probe", action="store_true", help="send short synthetic requests")
    parser.add_argument("--requests", type=int, default=2, choices=[1, 2])
    args = parser.parse_args()
    try:
        sys.exit(main())
    except (OSError, http.client.HTTPException, KeyError, ValueError, RuntimeError) as exc:
        sys.exit(f"Server check failed on port {args.port}: {exc}")
