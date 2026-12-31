from agent.investigate import clean_finding


def test_strips_leaked_markup():
    f = clean_finding({"next_step": "Monitor for recurrence.</step>\n</invoke>", "evidence": ["ok"]})
    assert f["next_step"] == "Monitor for recurrence."


def test_keeps_kubectl_placeholders():
    f = clean_finding({"evidence": ["Endpoints: <none>"]})
    assert f["evidence"] == ["Endpoints: <none>"]


def test_evidence_always_a_list():
    assert clean_finding({"evidence": "single line"})["evidence"] == ["single line"]


def test_strips_tags_named_after_schema_fields():
    f = clean_finding({"next_step": "Add a CI check.</next_step>", "evidence": ["<evidence>x</evidence>"]})
    assert f["next_step"] == "Add a CI check."
    assert f["evidence"] == ["x"]
