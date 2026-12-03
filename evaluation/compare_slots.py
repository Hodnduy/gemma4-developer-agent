#!/usr/bin/env python3
"""Compare two candidate Final Submission slots (e.g. Slot #1 vs Slot #2) for union & private LB boost."""

from __future__ import annotations

import argparse
import json
import random
from collections import defaultdict
from pathlib import Path
from typing import Any


def load_slot_results(result_dirs: list[Path]) -> dict[str, dict[str, Any]]:
    """Merge task records from one or more suite_summary.json directories (later dirs override duplicates)."""
    tasks: dict[str, dict[str, Any]] = {}
    for d in result_dirs:
        sp = d / "suite_summary.json" if d.is_dir() else d
        if not sp.is_file():
            raise FileNotFoundError(f"Missing suite_summary.json: {sp}")
        data = json.loads(sp.read_text(encoding="utf-8"))
        for t in data.get("tasks", []):
            tasks[t["id"]] = dict(t)
    return tasks


def compare_slots(
    slot1: dict[str, dict[str, Any]],
    slot2: dict[str, dict[str, Any]],
    *,
    n_private: int = 58,
    n_trials: int = 20000,
    seed: int = 2026,
) -> dict[str, Any]:
    """Compute overlap, discordance, union pass rate, and expected Private LB max(Slot 1, Slot 2)."""
    common_ids = [tid for tid in slot1 if tid in slot2]
    if not common_ids:
        raise ValueError("No overlapping task IDs found between Slot #1 and Slot #2.")

    both_pass: list[str] = []
    only_1: list[str] = []
    only_2: list[str] = []
    both_fail: list[str] = []
    by_bucket: dict[str, dict[str, int]] = defaultdict(lambda: {"total": 0, "s1": 0, "s2": 0, "union": 0})

    for tid in common_ids:
        r1 = bool(slot1[tid].get("resolved"))
        r2 = bool(slot2[tid].get("resolved"))
        bucket = slot1[tid].get("bucket") or slot2[tid].get("bucket") or "unspecified"
        by_bucket[bucket]["total"] += 1
        by_bucket[bucket]["s1"] += int(r1)
        by_bucket[bucket]["s2"] += int(r2)
        by_bucket[bucket]["union"] += int(r1 or r2)
        if r1 and r2:
            both_pass.append(tid)
        elif r1:
            only_1.append(tid)
        elif r2:
            only_2.append(tid)
        else:
            both_fail.append(tid)

    n = len(common_ids)
    p11 = len(both_pass) / n
    p10 = len(only_1) / n
    p01 = len(only_2) / n
    p00 = len(both_fail) / n

    # Estimate expected max(Slot 1, Slot 2) on n_private tasks via multinomial simulation
    rng = random.Random(seed)
    c11 = p11
    c10 = c11 + p10
    c01 = c10 + p01
    sum_s1 = 0
    sum_s2 = 0
    sum_best = 0
    for _ in range(n_trials):
        s1_hits = 0
        s2_hits = 0
        for _ in range(n_private):
            u = rng.random()
            if u < c11:
                s1_hits += 1
                s2_hits += 1
            elif u < c10:
                s1_hits += 1
            elif u < c01:
                s2_hits += 1
        sum_s1 += s1_hits
        sum_s2 += s2_hits
        sum_best += max(s1_hits, s2_hits)

    exp_s1 = sum_s1 / n_trials
    exp_s2 = sum_s2 / n_trials
    exp_best = sum_best / n_trials
    best_single = max(exp_s1, exp_s2)

    avg_dur_1 = sum(float(slot1[t].get("duration_seconds", 0.0)) for t in common_ids) / n
    avg_dur_2 = sum(float(slot2[t].get("duration_seconds", 0.0)) for t in common_ids) / n
    non_empty_1 = sum(1 for t in common_ids if int(slot1[t].get("patch_chars", 0)) > 0)
    non_empty_2 = sum(1 for t in common_ids if int(slot2[t].get("patch_chars", 0)) > 0)

    return {
        "common_tasks": n,
        "slot1_resolved": len(both_pass) + len(only_1),
        "slot2_resolved": len(both_pass) + len(only_2),
        "union_resolved": len(both_pass) + len(only_1) + len(only_2),
        "both_pass": both_pass,
        "only_slot1": only_1,
        "only_slot2": only_2,
        "discordant_count": len(only_1) + len(only_2),
        "discordant_rate": round((len(only_1) + len(only_2)) / n, 4),
        "slot1_non_empty": non_empty_1,
        "slot2_non_empty": non_empty_2,
        "slot1_avg_duration_s": round(avg_dur_1, 1),
        "slot2_avg_duration_s": round(avg_dur_2, 1),
        "slot1_proj_120_min": round(avg_dur_1 * 120 / 60 + 85.0, 1),
        "slot2_proj_120_min": round(avg_dur_2 * 120 / 60 + 85.0, 1),
        "n_private": n_private,
        "expected_private_slot1": round(exp_s1, 2),
        "expected_private_slot2": round(exp_s2, 2),
        "expected_private_max_of_2": round(exp_best, 2),
        "expected_private_gain_over_best_single": round(exp_best - best_single, 2),
        "by_bucket": dict(sorted(by_bucket.items())),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compare Slot #1 and Slot #2 evaluation runs.")
    parser.add_argument("--slot1", nargs="+", type=Path, required=True, help="Result dir(s) for Slot #1")
    parser.add_argument("--slot2", nargs="+", type=Path, required=True, help="Result dir(s) for Slot #2")
    parser.add_argument("--n-private", type=int, default=58, help="Private split size (default: 58)")
    parser.add_argument("--json", action="store_true", help="Print raw JSON output")
    args = parser.parse_args(argv)

    s1 = load_slot_results(args.slot1)
    s2 = load_slot_results(args.slot2)
    report = compare_slots(s1, s2, n_private=args.n_private)

    if args.json:
        print(json.dumps(report, indent=2))
        return 0

    n = report["common_tasks"]
    print(f"=== SLOT #1 vs SLOT #2 COMPARISON ({n} overlapping tasks) ===")
    print(
        f"  Slot #1 : {report['slot1_resolved']:2d}/{n} ({100*report['slot1_resolved']/n:5.1f}%) | "
        f"non-empty={report['slot1_non_empty']}/{n} | avg={report['slot1_avg_duration_s']}s "
        f"(proj 120={report['slot1_proj_120_min']}m)"
    )
    print(
        f"  Slot #2 : {report['slot2_resolved']:2d}/{n} ({100*report['slot2_resolved']/n:5.1f}%) | "
        f"non-empty={report['slot2_non_empty']}/{n} | avg={report['slot2_avg_duration_s']}s "
        f"(proj 120={report['slot2_proj_120_min']}m)"
    )
    print(
        f"  UNION   : {report['union_resolved']:2d}/{n} ({100*report['union_resolved']/n:5.1f}%) | "
        f"discordant={report['discordant_count']} ({100*report['discordant_rate']:.1f}%)"
    )
    print(f"  Only Slot #1 ({len(report['only_slot1'])}): {report['only_slot1']}")
    print(f"  Only Slot #2 ({len(report['only_slot2'])}): {report['only_slot2']}")
    print("\nBy Bucket (Slot #1 / Slot #2 / Union):")
    for b, stats in report["by_bucket"].items():
        print(f"  - {b:20s}: S1={stats['s1']}/{stats['total']} | S2={stats['s2']}/{stats['total']} | Union={stats['union']}/{stats['total']}")
    print(
        f"\nExpected Private LB ({report['n_private']} tasks): "
        f"S1={report['expected_private_slot1']:.2f} | S2={report['expected_private_slot2']:.2f} | "
        f"max(S1,S2)={report['expected_private_max_of_2']:.2f} "
        f"(+{report['expected_private_gain_over_best_single']:.2f} tasks over best single slot)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
