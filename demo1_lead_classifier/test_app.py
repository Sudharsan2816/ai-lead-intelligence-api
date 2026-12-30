from datetime import datetime

import app as app_module
import evaluate
import httpx
import pytest
from fastapi.testclient import TestClient

from models import LeadInput


client = TestClient(app_module.app)


@pytest.fixture(autouse=True)
def without_storage(monkeypatch):
    """These tests cover the API without a database; see test_storage.py."""
    monkeypatch.delenv("DATABASE_URL", raising=False)


def test_root_and_docs_are_available(monkeypatch):
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.delenv("NVIDIA_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    root = client.get("/")
    docs = client.get("/docs")

    assert root.status_code == 200
    assert root.json()["status"] == "running"
    assert docs.status_code == 200


def test_health_does_not_require_llm_key(monkeypatch):
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.delenv("NVIDIA_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "service": "lead-classifier",
        "version": "1.5.0",
        "llm_provider": "unconfigured",
        "llm_configured": False,
    }


def test_classification_returns_503_without_provider_key(monkeypatch):
    monkeypatch.delenv("API_TOKEN", raising=False)
    monkeypatch.setenv("LLM_PROVIDER", "nvidia")
    monkeypatch.delenv("NVIDIA_API_KEY", raising=False)

    response = client.post(
        "/classify-lead", json={"message": "I need pricing for a launch next week"}
    )

    assert response.status_code == 503
    assert "does not have a configured API key" in response.json()["detail"]


def test_classification_validates_structured_output(monkeypatch):
    monkeypatch.delenv("API_TOKEN", raising=False)

    async def fake_completion(_user_message: str) -> app_module.Completion:
        return app_module.Completion(model="test-model", text="""{
            "classification": "HOT",
            "confidence": 0.94,
            "reasoning": "The lead requested pricing and has a deadline.",
            "signals": ["pricing", "deadline"],
            "response": "I can help you prepare for next week's launch.",
            "follow_up_question": null
        }""")

    monkeypatch.setattr(app_module, "_generate_completion", fake_completion)

    response = client.post(
        "/classify-lead", json={"message": "I need pricing for a launch next week"}
    )

    assert response.status_code == 200
    assert response.json()["classification"] == "HOT"
    assert response.json()["confidence"] == 0.94
    assert response.json()["lead_id"] is None


def test_lead_endpoints_return_503_without_database(monkeypatch):
    monkeypatch.delenv("API_TOKEN", raising=False)

    response = client.post("/leads", json={"email": "ravi@startup.com"})

    assert response.status_code == 503
    assert response.json()["detail"] == "Lead storage is not configured"


def test_malformed_model_output_returns_502(monkeypatch):
    monkeypatch.delenv("API_TOKEN", raising=False)

    async def fake_completion(_user_message: str) -> app_module.Completion:
        return app_module.Completion(model="test-model", text="not-json")

    monkeypatch.setattr(app_module, "_generate_completion", fake_completion)

    response = client.post(
        "/classify-lead", json={"message": "Tell me more about your product"}
    )

    assert response.status_code == 502
    assert response.json()["detail"] == (
        "The LLM returned an invalid structured response"
    )


def test_classification_requires_api_key_when_configured(monkeypatch):
    monkeypatch.setenv("API_TOKEN", "test-deployment-token")

    unauthorized = client.post(
        "/classify-lead", json={"message": "I need pricing next week"}
    )

    assert unauthorized.status_code == 401

    async def fake_completion(_user_message: str) -> app_module.Completion:
        return app_module.Completion(model="test-model", text="""{
            "classification": "HOT",
            "confidence": 0.9,
            "reasoning": "The lead requested pricing with a deadline.",
            "signals": ["pricing", "deadline"],
            "response": "Let us discuss your launch requirements.",
            "follow_up_question": null
        }""")

    monkeypatch.setattr(app_module, "_generate_completion", fake_completion)
    authorized = client.post(
        "/classify-lead",
        headers={"X-API-Key": "test-deployment-token"},
        json={"message": "I need pricing next week"},
    )

    assert authorized.status_code == 200


def test_dashboard_page_and_assets_are_served_without_a_token(monkeypatch):
    monkeypatch.setenv("API_TOKEN", "test-deployment-token")

    page = client.get("/dashboard")

    assert page.status_code == 200
    assert "script-src 'self'" in page.headers["content-security-policy"]
    for asset in ("dashboard.css", "dashboard.js"):
        assert f"/static/{asset}" in page.text
        assert client.get(f"/static/{asset}").status_code == 200
    assert client.get("/stats").status_code == 401


def test_root_sends_browsers_to_the_dashboard():
    browser = client.get(
        "/", headers={"Accept": "text/html,*/*;q=0.8"}, follow_redirects=False
    )

    assert browser.status_code == 307
    assert browser.headers["location"] == "/dashboard"
    assert client.get("/").json()["status"] == "running"


@pytest.fixture
def nvidia(monkeypatch):
    """Answer NVIDIA requests with a given response and record the payload."""
    monkeypatch.delenv("API_TOKEN", raising=False)
    monkeypatch.setenv("LLM_PROVIDER", "nvidia")
    monkeypatch.setenv("NVIDIA_API_KEY", "test-key")
    sent = {}

    def respond_with(status: int, body: dict) -> dict:
        async def post(_client, url, *, headers, json):
            sent.update(json)
            return httpx.Response(
                status, json=body, request=httpx.Request("POST", url)
            )

        monkeypatch.setattr(httpx.AsyncClient, "post", post)
        return sent

    return respond_with


def test_nvidia_request_turns_reasoning_off(nvidia):
    answer = (
        '{"classification": "WARM", "confidence": 0.7, "reasoning": "r", '
        '"signals": [], "response": "hello"}'
    )
    sent = nvidia(200, {"choices": [{"message": {"content": answer}}]})

    response = client.post("/classify-lead", json={"message": "Pricing?"})

    assert response.status_code == 200
    assert response.json()["classification"] == "WARM"
    assert sent["chat_template_kwargs"] == {"enable_thinking": False}


@pytest.mark.parametrize(
    ("status", "body", "reason"),
    [
        (404, {"detail": "Not found"}, "NVIDIA returned HTTP 404"),
        (
            200,
            {"choices": [{"message": {"content": None}, "finish_reason": "length"}]},
            "NVIDIA returned an empty answer (length)",
        ),
    ],
)
def test_provider_failures_say_what_went_wrong(nvidia, status, body, reason):
    nvidia(status, body)

    response = client.post("/classify-lead", json={"message": "Pricing?"})

    assert response.status_code == 502
    assert response.json()["detail"] == f"The LLM provider is unavailable: {reason}"


def test_model_is_told_the_date_and_reply_language(nvidia):
    sent = nvidia(200, {"choices": [{"message": {"content": "{}"}}]})

    client.post(
        "/classify-lead", json={"message": "Pricing?", "reply_language": "Tamil"}
    )

    prompt = sent["messages"][1]["content"]
    assert "Reply language: Tamil" in prompt
    assert f"Today's date: {datetime.now(app_module.INDIA):%d %B %Y}" in prompt


def test_missing_details_are_accepted():
    output = app_module._parse_model_output(
        '{"classification": "COLD", "confidence": 0.8, "reasoning": "r", '
        '"details": null, "response": "Thanks."}'
    )

    assert output.details.budget is None


def test_evaluation_set_is_valid():
    cases = evaluate.load_cases()

    assert {case["label"] for case in cases} == {"HOT", "WARM", "COLD"}
    for case in cases:
        LeadInput(**case["input"])
