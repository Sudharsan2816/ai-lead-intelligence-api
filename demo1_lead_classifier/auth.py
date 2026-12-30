"""Google sign-in for the dashboard.

Google proves who the user is, ALLOWED_EMAILS decides whether they may enter,
and a signed cookie keeps them signed in. API clients use X-API-Key instead.
"""

import base64
import hashlib
import hmac
import json
import os
import time
from functools import partial

from google.auth.exceptions import GoogleAuthError, TransportError
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token

SESSION_COOKIE = "dashboard_session"
SESSION_SECONDS = 7 * 24 * 60 * 60


class SignInError(RuntimeError):
    """Google did not confirm who the user is."""


class SignInUnavailableError(RuntimeError):
    """Google could not be reached."""


def google_client_id() -> str | None:
    return os.getenv("GOOGLE_CLIENT_ID", "").strip() or None


def is_allowed(email: str) -> bool:
    allowed = os.getenv("ALLOWED_EMAILS", "").split(",")
    return email.lower() in {item.strip().lower() for item in allowed if item.strip()}


def verify_google_credential(credential: str) -> str:
    """Return the verified email address in a Google ID token."""
    client_id = google_client_id()
    if not client_id:
        # Without an audience, tokens issued to any other site would pass.
        raise SignInError("Google sign-in is not configured")
    try:
        claims = id_token.verify_oauth2_token(
            credential,
            partial(google_requests.Request(), timeout=10),
            audience=client_id,
            clock_skew_in_seconds=10,
        )
    except TransportError as exc:
        raise SignInUnavailableError("Could not reach Google") from exc
    except (GoogleAuthError, ValueError) as exc:
        raise SignInError("Google sign-in failed") from exc
    if claims.get("email_verified") is not True or not claims.get("email"):
        raise SignInError("This Google account has no verified email address")
    return claims["email"].lower()


def _sign(payload: str) -> str | None:
    # Derived from API_TOKEN, so changing that token also ends every session.
    secret = os.getenv("API_TOKEN")
    if not secret:
        return None
    return hmac.new(
        secret.encode(), f"dashboard-session:{payload}".encode(), hashlib.sha256
    ).hexdigest()


def create_session(email: str) -> str | None:
    """Return a signed cookie value, or None if API_TOKEN is not set."""
    data = json.dumps({"email": email, "expires": int(time.time()) + SESSION_SECONDS})
    payload = base64.urlsafe_b64encode(data.encode()).decode()
    signature = _sign(payload)
    return f"{payload}.{signature}" if signature else None


def session_email(cookie: str | None) -> str | None:
    """Return the signed-in email, or None if the session is not valid.

    ALLOWED_EMAILS is checked every time, so removing an address from it ends
    that person's access without waiting for the cookie to expire.
    """
    if not cookie or not google_client_id():
        return None
    payload, _, signature = cookie.partition(".")
    expected = _sign(payload)
    if not expected or not hmac.compare_digest(
        signature.encode(), expected.encode()
    ):
        return None
    data = json.loads(base64.urlsafe_b64decode(payload))
    if data["expires"] < time.time() or not is_allowed(data["email"]):
        return None
    return data["email"]
