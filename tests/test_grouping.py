from agent.grouping import group_alerts, workload_of


def alert(name, pod, ns="shop", t="2026-12-30T10:00:00Z"):
    return {"labels": {"alertname": name, "namespace": ns, "pod": pod}, "startsAt": t}


def test_pod_name_maps_to_deployment():
    assert workload_of({"pod": "api-7bd844644c-6xzhc"}) == "api"


def test_same_workload_is_one_incident():
    g = group_alerts([alert("KubePodNotReady", "api-7bd844644c-6xzhc"),
                      alert("KubeContainerWaiting", "api-7bd844644c-fmtxb", t="2026-12-30T10:03:00Z")])
    assert len(g) == 1 and len(g[0]["alerts"]) == 2


def test_different_workloads_are_split():
    g = group_alerts([alert("KubePodNotReady", "api-7bd844644c-6xzhc"),
                      alert("KubePodNotReady", "web-6b777bdfc7-dn4xl")])
    assert len(g) == 2


def test_outside_time_window_is_split():
    g = group_alerts([alert("KubePodNotReady", "api-7bd844644c-6xzhc"),
                      alert("KubePodNotReady", "api-7bd844644c-6xzhc", t="2026-12-30T10:30:00Z")])
    assert len(g) == 2
