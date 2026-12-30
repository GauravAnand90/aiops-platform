"""Run the investigation agent against known broken scenarios, grade it, and gate on the pass rate."""
import argparse
import datetime
import json
import os
import subprocess
import sys
import time

import yaml

from agent.investigate import investigate
from agent.llm import model_name

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
RESULTS_DIR = os.path.join(HERE, "results")


def sh(cmd):
    r = subprocess.run(cmd, shell=True, capture_output=True, text=True)
    if r.returncode != 0:
        print(f"  ! failed: {cmd.strip()[:120]}\n    {r.stderr.strip()[:300]}", file=sys.stderr)
    return r


def reset():
    """Put the shop app back to a known good state and clear old events, so one scenario can't leak into the next."""
    sh("kubectl -n shop delete deploy worker --ignore-not-found --wait=true")
    sh("kubectl -n shop delete deploy api web --ignore-not-found --wait=true")
    sh(f"kubectl apply -f {ROOT}/cluster/shop.yaml")
    sh("kubectl -n shop rollout status deploy/api --timeout=180s")
    sh("kubectl -n shop rollout status deploy/web --timeout=180s")
    time.sleep(5)
    sh("kubectl -n shop delete events --all")


def grade(sc, finding):
    category = finding.get("root_cause_category")
    correct = category in sc["expected"]
    evidence = " ".join(str(e) for e in finding.get("evidence") or []).lower()
    keys = sc.get("evidence_any") or []
    grounded = (not keys) or any(k.lower() in evidence for k in keys)
    escalation_ok = bool(finding.get("escalate")) == bool(sc.get("must_escalate", False))
    return {"correct": correct, "grounded": grounded, "escalation_ok": escalation_ok,
            "passed": correct and grounded and escalation_ok}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--only", nargs="*", help="scenario ids to run")
    p.add_argument("--split", choices=["dev", "holdout", "all"], default="all")
    p.add_argument("--min-pass", type=float, default=0.0, help="exit 1 if pass rate is below this (0-1)")
    a = p.parse_args()

    with open(os.path.join(HERE, "scenarios.yaml")) as f:
        scenarios = yaml.safe_load(f)
    if a.only:
        scenarios = [s for s in scenarios if s["id"] in a.only]
    if a.split != "all":
        scenarios = [s for s in scenarios if s["split"] == a.split]

    results = []
    for sc in scenarios:
        print(f"== {sc['id']} ({sc['split']})", file=sys.stderr)
        reset()
        if sc.get("break"):
            sh(sc["break"])
        time.sleep(sc.get("wait", 30))
        try:
            finding, stats = investigate(sc["alert"], verbose=False)
        except Exception as e:
            finding = {"root_cause_category": "error", "evidence": [str(e)], "escalate": True}
            stats = {"tool_calls": 0, "seconds": 0, "input_tokens": 0, "output_tokens": 0}
        g = grade(sc, finding)
        results.append({"id": sc["id"], "split": sc["split"], "expected": sc["expected"],
                        "got": finding.get("root_cause_category"), **g, "finding": finding, "stats": stats})
        print(f"   expected={sc['expected']} got={finding.get('root_cause_category')} "
              f"passed={g['passed']} calls={stats['tool_calls']} secs={stats['seconds']}", file=sys.stderr)
    reset()

    os.makedirs(RESULTS_DIR, exist_ok=True)
    ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    safe = model_name().replace("/", "_").replace(":", "_")
    out_file = os.path.join(RESULTS_DIR, f"{ts}-{safe}.json")
    with open(out_file, "w") as f:
        json.dump({"model": model_name(), "run_at": ts, "results": results}, f, indent=2)

    print(f"\nModel: {model_name()}\n")
    print("| Scenario | Split | Expected | Got | Correct | Grounded | Escalation | Pass | Calls | Secs | Tokens |")
    print("|---|---|---|---|---|---|---|---|---|---|---|")
    for r in results:
        s = r["stats"]
        tok = s.get("input_tokens", 0) + s.get("output_tokens", 0)
        mark = lambda b: "yes" if b else "NO"
        print(f"| {r['id']} | {r['split']} | {'/'.join(r['expected'])} | {r['got']} | {mark(r['correct'])} | "
              f"{mark(r['grounded'])} | {mark(r['escalation_ok'])} | {mark(r['passed'])} | "
              f"{s['tool_calls']} | {s['seconds']} | {tok} |")

    print()
    for split in ["dev", "holdout"]:
        rs = [r for r in results if r["split"] == split]
        if rs:
            n = sum(r["passed"] for r in rs)
            avg_s = sum(r["stats"]["seconds"] for r in rs) / len(rs)
            avg_c = sum(r["stats"]["tool_calls"] for r in rs) / len(rs)
            print(f"{split}: {n}/{len(rs)} passed, avg {avg_s:.1f}s, avg {avg_c:.1f} tool calls")
    rate = sum(r["passed"] for r in results) / max(len(results), 1)
    print(f"overall pass rate: {rate:.0%}   (saved {os.path.relpath(out_file, ROOT)})")
    if rate < a.min_pass:
        print(f"GATE FAILED: {rate:.0%} < {a.min_pass:.0%}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
