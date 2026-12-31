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


from agent.investigate import validate_finding


def test_empty_evidence_is_rejected():
    f = {"root_cause_category": "image_pull", "evidence": [], "confidence": 0.9}
    assert any("evidence" in p for p in validate_finding(f))


def test_unknown_may_have_no_evidence():
    assert validate_finding({"root_cause_category": "unknown", "evidence": [], "confidence": 0.2}) == []


def test_bad_confidence_is_rejected():
    f = {"root_cause_category": "image_pull", "evidence": ["x"], "confidence": "high"}
    assert any("confidence" in p for p in validate_finding(f))
