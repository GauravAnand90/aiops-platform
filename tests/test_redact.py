from agent.tools import redact


def test_aws_key():
    assert "AKIA" not in redact("key AKIAABCDEFGHIJKLMNOP here")


def test_password_value():
    assert redact("password=hunter2") == "password=[REDACTED]"


def test_bearer_token():
    assert "abcdefghij" not in redact("Authorization: Bearer abcdefghijklmnopqrstuvwxyz")


def test_keeps_normal_kubectl_text():
    text = "Error: secret 'db-credentials' not found"
    assert redact(text) == text
