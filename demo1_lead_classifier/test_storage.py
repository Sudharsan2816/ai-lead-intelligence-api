"""Integration tests against a real PostgreSQL.

They delete data, so they only ever use TEST_DATABASE_URL, never the
development DATABASE_URL, and are skipped when it is not set.
"""

import os
import uuid

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import func, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import app as app_module
from db import Classification, Lead, database_url, get_engine
from prompts import PROMPT_VERSION

TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not TEST_DATABASE_URL, reason="TEST_DATABASE_URL is not set"
)

HEADERS = {"X-API-Key": "test-token"}
client = TestClient(app_module.app, headers=HEADERS)
alembic_config = Config(os.path.join(os.path.dirname(__file__), "alembic.ini"))


@pytest.fixture(autouse=True)
def database(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", TEST_DATABASE_URL)
    monkeypatch.setenv("API_TOKEN", "test-token")
    command.upgrade(alembic_config, "head")
    with get_engine().begin() as connection:
        connection.execute(text("TRUNCATE leads CASCADE"))


@pytest.fixture
def fake_llm(monkeypatch):
    """Return a function that sets the label of the next classification."""

    def set_label(label: str) -> None:
        async def fake_completion(_user_message: str) -> app_module.Completion:
            return app_module.Completion(
                text=(
                    f'{{"classification": "{label}", "confidence": 0.9, '
                    '"reasoning": "r", "signals": [], "response": "hello", '
                    '"details": {"budget": 800000, "locality": "Velachery"}}'
                ),
                model="test-model",
                input_tokens=420,
                output_tokens=80,
            )

        monkeypatch.setattr(app_module, "_generate_completion", fake_completion)

    set_label("HOT")
    return set_label


def count(model) -> int:
    with Session(get_engine()) as session:
        return session.scalar(select(func.count()).select_from(model))


def classify(**fields) -> dict:
    response = client.post("/classify-lead", json={"message": "Pricing?", **fields})
    assert response.status_code == 200
    return response.json()


def test_same_email_twice_keeps_one_lead():
    first = client.post(
        "/leads",
        json={"email": "ravi@startup.com", "company": "Acme", "source": "ad"},
    )
    second = client.post(
        "/leads", json={"email": " Ravi@Startup.com ", "source": "webinar"}
    )

    assert first.status_code == second.status_code == 200
    assert count(Lead) == 1
    # Same row; the missing company did not erase the old one, and the original
    # source is kept.
    assert second.json() == first.json()


def test_resubmission_updates_company():
    client.post("/leads", json={"email": "ravi@startup.com", "company": "Old"})
    updated = client.post(
        "/leads", json={"email": "ravi@startup.com", "company": "New"}
    )

    assert updated.json()["company"] == "New"


def test_invalid_email_is_rejected():
    assert client.post("/leads", json={"email": "not-an-email"}).status_code == 422


def test_classification_is_stored_with_usage(fake_llm):
    lead_id = classify(email="ravi@startup.com", company="Acme")["lead_id"]

    body = client.get(f"/leads/{lead_id}").json()

    assert body["email"] == "ravi@startup.com"
    assert body["company"] == "Acme"
    latest = body["latest_classification"]
    assert latest["label"] == "HOT"
    assert latest["model"] == "test-model"
    assert latest["prompt_version"] == PROMPT_VERSION
    assert latest["latency_ms"] >= 0
    assert (latest["input_tokens"], latest["output_tokens"]) == (420, 80)


def test_contact_and_enquiry_details_are_stored(fake_llm):
    lead_id = classify(
        email="ravi@startup.com", name="Ravi", phone="90000 00000"
    )["lead_id"]
    classify(email="ravi@startup.com", phone="90000 11111")

    body = client.get(f"/leads/{lead_id}").json()

    # The later enquiry updates the phone and does not erase the name.
    assert (body["name"], body["phone"]) == ("Ravi", "90000 11111")
    latest = body["latest_classification"]
    assert latest["enquiry"] == "Pricing?"
    assert latest["details"] == {
        "property_type": None,
        "scope": None,
        "budget": "800000",
        "timeline": None,
        "locality": "Velachery",
    }


def test_get_lead_returns_latest_classification(fake_llm):
    first = classify(email="ravi@startup.com")
    fake_llm("COLD")
    second = classify(email="ravi@startup.com")

    assert first["lead_id"] == second["lead_id"]
    assert count(Classification) == 2
    body = client.get(f"/leads/{first['lead_id']}").json()
    assert body["latest_classification"]["label"] == "COLD"


def test_leads_without_email_stay_separate(fake_llm):
    assert classify()["lead_id"] != classify()["lead_id"]
    assert count(Lead) == 2


def test_lead_without_classification_and_unknown_lead():
    lead = client.post("/leads", json={"email": "ravi@startup.com"}).json()

    found = client.get(f"/leads/{lead['id']}")

    assert found.json()["latest_classification"] is None
    assert client.get(f"/leads/{uuid.uuid4()}").status_code == 404


def test_deleting_a_lead_cascades_to_classifications(fake_llm):
    classify(email="ravi@startup.com")
    assert count(Classification) == 1

    with get_engine().begin() as connection:
        connection.execute(text("DELETE FROM leads"))

    assert count(Classification) == 0


def test_database_rejects_unknown_label():
    lead = client.post("/leads", json={"email": "ravi@startup.com"}).json()

    with pytest.raises(IntegrityError, match="ck_classifications_label"):
        with get_engine().begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO classifications "
                    "(lead_id, label, model, prompt_version, latency_ms) "
                    "VALUES (:lead_id, 'LUKEWARM', 'm', 'v1', 1)"
                ),
                {"lead_id": lead["id"]},
            )


def test_stored_leads_are_never_public(monkeypatch):
    anonymous = TestClient(app_module.app)
    payload = {"email": "ravi@startup.com"}

    assert anonymous.post("/leads", json=payload).status_code == 401
    assert anonymous.get(f"/leads/{uuid.uuid4()}").status_code == 401
    assert anonymous.get("/leads").status_code == 401
    assert anonymous.get("/stats").status_code == 401

    monkeypatch.delenv("API_TOKEN")
    assert anonymous.post("/leads", json=payload).status_code == 503


def age_everything(days: int) -> None:
    with get_engine().begin() as connection:
        for table in ("leads", "classifications"):
            connection.execute(
                text(
                    f"UPDATE {table} SET created_at = "
                    "created_at - make_interval(days => :days)"
                ),
                {"days": days},
            )


def test_list_filters_on_the_latest_label_only(fake_llm):
    classify(email="cooled@x.com")
    classify(email="hot@x.com")
    fake_llm("COLD")
    classify(email="cooled@x.com")
    client.post("/leads", json={"email": "new@x.com"})

    def emails(**params):
        body = client.get("/leads", params=params).json()
        return body["total"], [item["email"] for item in body["items"]]

    assert emails() == (3, ["new@x.com", "cooled@x.com", "hot@x.com"])
    assert emails(label="HOT") == (1, ["hot@x.com"])
    assert emails(label="COLD") == (1, ["cooled@x.com"])
    assert emails(limit=1, offset=1) == (3, ["cooled@x.com"])
    assert client.get("/leads", params={"label": "LUKEWARM"}).status_code == 422


def test_date_range_uses_last_activity(fake_llm):
    classify(email="old@x.com")
    classify(email="returning@x.com")
    age_everything(days=40)
    classify(email="returning@x.com")

    recent = client.get("/leads", params={"days": 30}).json()

    assert [item["email"] for item in recent["items"]] == ["returning@x.com"]
    assert client.get("/leads", params={"days": 90}).json()["total"] == 2
    assert client.get("/stats", params={"days": 30}).json()["classifications"] == 1


def test_stats_summarize_leads_and_usage(fake_llm):
    classify(email="cooled@x.com")
    classify(email="hot@x.com")
    fake_llm("COLD")
    classify(email="cooled@x.com")
    client.post("/leads", json={"email": "new@x.com"})
    with get_engine().begin() as connection:
        connection.execute(text("UPDATE classifications SET latency_ms = 800"))

    body = client.get("/stats", params={"days": 7}).json()

    assert body["leads"] == 3
    assert body["leads_by_label"] == {"HOT": 1, "WARM": 0, "COLD": 1}
    assert body["classifications"] == 3
    assert (body["latency_p50_ms"], body["latency_p95_ms"]) == (800, 800)
    assert (body["avg_input_tokens"], body["avg_output_tokens"]) == (420, 80)
    assert len(body["daily"]) == 7
    assert body["daily"][-1] | {"date": ""} == {
        "HOT": 2, "WARM": 0, "COLD": 1, "date": "",
    }
    assert sum(day["HOT"] + day["COLD"] for day in body["daily"][:-1]) == 0


def test_stats_without_any_data():
    body = client.get("/stats").json()

    assert body["leads"] == body["classifications"] == 0
    assert body["latency_p50_ms"] is None
    assert len(body["daily"]) == 30


def test_unreachable_database(monkeypatch, fake_llm):
    monkeypatch.setenv("DATABASE_URL", "postgresql://nobody@127.0.0.1:1/none")

    # The caller still gets the classification, marked as not stored.
    result = classify(email="ravi@startup.com")
    assert result["classification"] == "HOT"
    assert result["lead_id"] is None

    response = client.post("/leads", json={"email": "ravi@startup.com"})
    assert response.status_code == 503


@pytest.mark.parametrize("scheme", ["postgres", "postgresql", "postgresql+psycopg"])
def test_hosted_database_urls_use_psycopg3(monkeypatch, scheme):
    monkeypatch.setenv("DATABASE_URL", f"{scheme}://u:p@host/db")
    assert database_url() == "postgresql+psycopg://u:p@host/db"


def test_prompt_version_migration_backfills_existing_rows():
    engine = get_engine()
    command.downgrade(alembic_config, "0001")
    with engine.begin() as connection:
        connection.execute(
            text(
                "WITH lead AS (INSERT INTO leads (email) VALUES ('old@x.com') "
                "RETURNING id) INSERT INTO classifications "
                "(lead_id, label, model, latency_ms) "
                "SELECT id, 'WARM', 'm', 1 FROM lead"
            )
        )

    command.upgrade(alembic_config, "head")

    with engine.connect() as connection:
        rows = connection.execute(
            text("SELECT label, prompt_version FROM classifications")
        ).all()
    assert rows == [("WARM", "v1")]
    columns = {c["name"]: c for c in inspect(engine).get_columns("classifications")}
    assert columns["prompt_version"]["nullable"] is False


def test_migrations_downgrade_to_empty_and_back():
    command.downgrade(alembic_config, "base")
    assert set(inspect(get_engine()).get_table_names()) == {"alembic_version"}

    command.upgrade(alembic_config, "head")
    assert {"leads", "classifications"} <= set(
        inspect(get_engine()).get_table_names()
    )
