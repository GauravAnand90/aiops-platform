"""Group related alerts so one incident gets one investigation."""
import re
from datetime import datetime, timedelta, timezone

POD_RE = re.compile(r"^(?P<workload>.+)-[a-z0-9]{8,10}-[a-z0-9]{5}$")
WINDOW = timedelta(minutes=10)


def workload_of(labels):
    if labels.get("deployment"):
        return labels["deployment"]
    pod = labels.get("pod", "")
    m = POD_RE.match(pod)
    return m.group("workload") if m else (pod or labels.get("service", "unknown"))


def _ts(s):
    if not s:
        return datetime.now(timezone.utc)
    s = re.sub(r"\.(\d{6})\d+", r".\1", s.replace("Z", "+00:00"))
    return datetime.fromisoformat(s)


def group_alerts(alerts):
    groups = []
    for a in sorted(alerts, key=lambda a: a.get("startsAt", "")):
        labels = a["labels"]
        key = (labels.get("namespace", ""), workload_of(labels))
        t = _ts(a.get("startsAt"))
        for g in groups:
            if g["key"] == key and t - g["last"] <= WINDOW:
                g["alerts"].append(a)
                g["last"] = t
                break
        else:
            groups.append({"key": key, "first": t, "last": t, "alerts": [a]})
    return groups


def describe_group(g):
    ns, wl = g["key"]
    names = sorted({a["labels"].get("alertname", "?") for a in g["alerts"]})
    return (f"{len(g['alerts'])} related alerts for workload {wl} in namespace {ns} "
            f"between {g['first'].strftime('%H:%M')} and {g['last'].strftime('%H:%M')} UTC: {', '.join(names)}")
