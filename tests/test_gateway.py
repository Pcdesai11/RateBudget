def test_health(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_ready(client):
    response = client.get("/ready")
    assert response.status_code == 200
    assert response.json()["ready"] is True


def test_rejects_missing_auth(client):
    response = client.post(
        "/v1/chat/completions",
        json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert response.status_code == 401


def test_chat_completion_success(client):
    response = client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer rb_live_platform_demo"},
        json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "hello gateway"}]},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["choices"][0]["message"]["content"]
    assert response.headers["x-ratebudget-provider"] == "openai"
    assert float(response.headers["x-ratebudget-cost-usd"]) >= 0


def test_model_not_allowed_for_sandbox(client):
    response = client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer rb_live_sandbox_demo"},
        json={"model": "gpt-4o", "messages": [{"role": "user", "content": "nope"}]},
    )
    assert response.status_code == 403


def test_failover_when_primary_is_down(client):
    fail = client.post(
        "/admin/providers/openai/fail?status_code=503",
        headers={"X-Admin-Key": "rb_admin_demo_change_me"},
    )
    assert fail.status_code == 200
    response = client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer rb_live_platform_demo"},
        json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "failover please"}]},
    )
    assert response.status_code == 200
    assert response.headers["x-ratebudget-provider"] == "anthropic"
    assert response.headers["x-ratebudget-failover-count"] == "1"


def test_sandbox_rate_limit(client):
    headers = {"Authorization": "Bearer rb_live_sandbox_demo"}
    payload = {"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "burst"}]}
    statuses = [client.post("/v1/chat/completions", headers=headers, json=payload).status_code for _ in range(4)]
    assert 429 in statuses


def test_metrics_expose_prometheus(client):
    client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer rb_live_platform_demo"},
        json={"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "metrics"}]},
    )
    metrics = client.get("/metrics")
    assert metrics.status_code == 200
    assert "ratebudget_requests_total" in metrics.text


def test_admin_overview(client):
    response = client.get("/admin/overview", headers={"X-Admin-Key": "rb_admin_demo_change_me"})
    assert response.status_code == 200
    body = response.json()
    assert {team["id"] for team in body["teams"]} == {"platform", "research", "sandbox"}


def test_price_for_dated_openai_snapshot():
    from pathlib import Path

    from app.config import load_config

    config = load_config(Path("config/gateway.yaml"))
    exact = config.price_for("openai", "gpt-4o-mini")
    dated = config.price_for("openai", "gpt-4o-mini-2024-07-18")
    full = config.price_for("openai", "gpt-4o")
    assert dated.prompt == exact.prompt
    assert dated.completion == exact.completion
    assert full.prompt != exact.prompt
