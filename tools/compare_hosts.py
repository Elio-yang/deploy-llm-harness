#!/usr/bin/env python3
"""Summarize matched, successful requests from the two hosts without running inference."""
import json
import statistics
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CPU = ROOT / "cpu/results/cpu-reference.jsonl"
GPU = ROOT / "gh200/logs"


def collect(path):
    # A running trial can have an incomplete last record.
    rows = [json.loads(line) for line in path.read_text().splitlines(keepends=True)
            if line.strip() and line.endswith("\n")]
    if not rows or rows[0].get("model") != "qwen4-v3-q8" or any("error" in r for r in rows):
        return {}
    samples = defaultdict(list)
    for row in rows:
        if not row.get("passed") or row.get("repeats") != 48 or row["active"] != row["n"]:
            continue
        if len(row["results"]) != row["n"]:
            continue
        timings = [r["timings"] for r in row["results"]]
        if any(t.get("cache_n", 0) or not t.get("predicted_per_second") for t in timings):
            continue
        key = row["n"], row["effort"], tuple(t["prompt_n"] for t in timings)
        samples[key].extend(row["results"])
    return samples


def summary(samples):
    speed = statistics.median(r["timings"]["predicted_per_second"] for r in samples)
    first = statistics.median(r["ttft"] for r in samples)
    return speed, first


def main():
    cpu = collect(CPU)
    if not cpu:
        raise SystemExit("No successful CPU reference samples.")
    print("Median per request, with first token including any thinking tokens.")
    print(f"{'Run':<21} {'Slots':>5} {'Effort':>7} {'Samples':>7} {'First (s)':>10} {'Tokens/s':>10} {'vs CPU':>9}")
    for path in [CPU, *sorted(GPU.glob("*.jsonl"))]:
        groups = cpu if path == CPU else collect(path)
        for key, samples in groups.items():
            if key not in cpu:
                continue
            n, effort, _ = key
            speed, first = summary(samples)
            ratio = speed / summary(cpu[key])[0]
            print(f"{path.stem:<21} {n:5} {effort:>7} {len(samples):7} {first:10.3f} {speed:10.2f} {ratio:8.2f}x")


if __name__ == "__main__":
    main()
