import time
from datetime import datetime, timedelta, timezone

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from fastapi.testclient import TestClient
from google.auth import crypt, jwt
from google.auth.exceptions import TransportError
from google.oauth2 import id_token

import app as app_module
import auth

CLIENT_ID = "test.apps.googleusercontent.com"
OWNER = "owner@example.com"


def _key_and_certificate() -> tuple[crypt.RSASigner, str]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test")])
    now = datetime.now(timezone.utc)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    )
    return (
        crypt.RSASigner.from_string(pem, key_id="k1"),
        certificate.public_bytes(serialization.Encoding.PEM).decode(),
    )


GOOGLE_KEY, GOOGLE_CERTIFICATE = _key_and_certificate()
OTHER_KEY, _ = _key_and_certificate()


def google_token(key=GOOGLE_KEY, **changes) -> str:
    now = int(time.time())
    claims = {
        "iss": "https://accounts.google.com",
        "aud": CLIENT_ID,
        "sub": "1",
        "email": OWNER,
        "email_verified": True,
        "iat": now,
        "exp": now + 3600,
        **changes,
    }
    return jwt.encode(key, claims).decode()


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("API_TOKEN", "test-token")
    monkeypatch.setenv("GOOGLE_CLIENT_ID", CLIENT_ID)
    monkeypatch.setenv("ALLOWED_EMAILS", f"someone@example.com, {OWNER.title()}")
    monkeypatch.setattr(
        id_token, "_fetch_certs", lambda *_: {"k1": GOOGLE_CERTIFICATE}
    )
    # https, because the session cookie is only sent over a secure connection.
    return TestClient(app_module.app, base_url="https://testserver")


def sign_in(client, **changes):
    return client.post("/auth/google", json={"credential": google_token(**changes)})


def is_signed_in(client) -> bool:
    # An empty enquiry is rejected with 422, but only after the access check.
    return client.post("/classify-lead", json={}).status_code == 422


def test_allowed_user_signs_in_and_out(client):
    assert not is_signed_in(client)

    response = sign_in(client)

    assert response.status_code == 200
    cookie = response.headers["set-cookie"].lower()
    for attribute in ("httponly", "secure", "samesite=strict"):
        assert attribute in cookie
    assert client.get("/auth/session").json()["email"] == OWNER
    assert is_signed_in(client)

    client.post("/auth/sign-out")
    assert client.get("/auth/session").json()["email"] is None
    assert not is_signed_in(client)


@pytest.mark.parametrize(
    "changes",
    [
        {"key": OTHER_KEY},
        {"aud": "another-site.apps.googleusercontent.com"},
        {"iss": "https://attacker.example.com"},
        {"exp": int(time.time()) - 600, "iat": int(time.time()) - 4200},
        {"email_verified": False},
        {"email": None},
    ],
    ids=["forged", "other-site", "issuer", "expired", "unverified", "no-email"],
)
def test_bad_google_tokens_are_rejected(client, changes):
    assert sign_in(client, **changes).status_code == 401
    assert not is_signed_in(client)


def test_garbage_credential_is_rejected(client):
    response = client.post("/auth/google", json={"credential": "not-a-token"})

    assert response.status_code == 401


def test_user_who_is_not_on_the_list_is_refused(client):
    response = sign_in(client, email="stranger@example.com")

    assert response.status_code == 403
    assert "stranger@example.com" in response.json()["detail"]
    assert not is_signed_in(client)


def test_empty_list_allows_nobody(client, monkeypatch):
    monkeypatch.setenv("ALLOWED_EMAILS", " , ")

    assert sign_in(client).status_code == 403


def test_removing_an_address_ends_its_session(client, monkeypatch):
    sign_in(client)
    monkeypatch.setenv("ALLOWED_EMAILS", "someone@example.com")

    assert not is_signed_in(client)


def test_changing_the_api_token_ends_sessions(client, monkeypatch):
    sign_in(client)
    monkeypatch.setenv("API_TOKEN", "new-token")

    assert not is_signed_in(client)


def test_expired_and_altered_sessions_are_rejected(client, monkeypatch):
    session = auth.create_session(OWNER)
    other = auth.create_session("someone@example.com")

    assert auth.session_email(session) == OWNER
    # One person's data with another person's signature.
    assert auth.session_email(f"{other.split('.')[0]}.{session.split('.')[1]}") is None
    for value in ("", ".", "x", "x.y", "é.é"):
        assert auth.session_email(value) is None

    later = time.time() + auth.SESSION_SECONDS + 1
    monkeypatch.setattr(auth.time, "time", lambda: later)
    assert auth.session_email(session) is None


def test_api_token_still_works_with_google_enabled(client):
    response = client.post(
        "/classify-lead", json={}, headers={"X-API-Key": "test-token"}
    )

    assert response.status_code == 422


def test_unreachable_google_returns_503(client, monkeypatch):
    def fail(*_):
        raise TransportError("no connection")

    monkeypatch.setattr(id_token, "_fetch_certs", fail)

    assert sign_in(client).status_code == 503


def test_without_a_client_id_google_sign_in_is_off(client, monkeypatch):
    session = auth.create_session(OWNER)
    monkeypatch.delenv("GOOGLE_CLIENT_ID")

    assert sign_in(client).status_code == 503
    assert auth.session_email(session) is None
    assert client.get("/auth/session").json() == {
        "google_client_id": None,
        "email": None,
    }
    policy = client.get("/dashboard").headers["content-security-policy"]
    assert "google" not in policy


def test_dashboard_allows_only_the_google_button(client):
    headers = client.get("/dashboard").headers

    assert (
        "script-src 'self' https://accounts.google.com/gsi/client;"
        in headers["content-security-policy"]
    )
    assert "script-src 'self' 'unsafe-inline'" not in headers["content-security-policy"]
    assert headers["referrer-policy"] == "strict-origin-when-cross-origin"
