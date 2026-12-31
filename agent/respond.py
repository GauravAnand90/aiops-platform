"""Investigate alerts, then offer a policy-checked, human-approved rollback."""
import argparse
import json
import os

from agent import actions
from agent.grouping import describe_group, group_alerts
from agent.investigate import investigate


def handle(alert_text, no_approve=False):
    finding, stats = investigate(alert_text, verbose=True)
    print(json.dumps({"finding": finding, "stats": stats}, indent=2))
    allowed, reason, ns, name = actions.check_policy(finding)
    if not allowed:
        print(f"\nNo automatic action: {reason}. Handing over to on-call.")
        actions.audit("not_proposed", target=f"{ns}/{name}", reason=reason, investigation=stats["investigation"])
        return
    print(f"\nProposed action: roll back deployment/{name} in namespace {ns}")
    print(f"Current image: {actions.current_images(ns, name)}")
    answer = "" if no_approve else input(f"Type '{name}' to approve, anything else to cancel: ").strip()
    if answer != name:
        print("Cancelled. Nothing was changed.")
        actions.audit("denied", target=f"{ns}/{name}", investigation=stats["investigation"])
        return
    ok, detail = actions.rollback(ns, name, approved_by=os.environ.get("USER", "unknown"),
                                  investigation=stats["investigation"])
    print(("Rolled back and healthy: " if ok else "Rolled back but NOT healthy, check now: ") + detail)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--alert")
    p.add_argument("--alerts-file")
    p.add_argument("--no-approve", action="store_true", help="never act, only investigate and propose")
    a = p.parse_args()
    if a.alerts_file:
        with open(a.alerts_file) as f:
            alerts = json.load(f)
        groups = group_alerts(alerts)
        print(f"{len(alerts)} alerts -> {len(groups)} incident(s)")
        for g in groups:
            text = describe_group(g)
            print(f"\n=== {text}")
            handle(text, a.no_approve)
    elif a.alert:
        handle(a.alert, a.no_approve)
    else:
        p.error("give --alert or --alerts-file")
