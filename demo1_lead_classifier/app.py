import json
import logging
import os
import secrets
import time
from datetime import datetime, timedelta, timezone
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Literal
from uuid import UUID

import anthropic
import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query, Request, Response, Security
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.security import APIKeyCookie, APIKeyHeader
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import Session

from auth import (
    SESSION_COOKIE,
    SESSION_SECONDS,
    SignInError,
    SignInUnavailableError,
    create_session,
    google_client_id,
    is_allowed,
    session_email,
    verify_google_credential,
)
from db import (
    Classification,
    Lead,
    database_url,
    get_engine,
    get_stats,
    latest_classification,
    list_leads,
    upsert_lead,
)
from models import (
    ClassificationRecord,
    ClassifyResponse,
    DailyCounts,
    GoogleSignIn,
    HealthResponse,
    LabelCounts,
    LeadDetail,
    LeadInput,
    LeadOutput,
    LeadPage,
    LeadRecord,
    LeadUpsert,
    SessionInfo,
    StatsResponse,
)
from prompts import CLASSIFY_PROMPT, PROMPT_VERSION

load_dotenv()

logger = logging.getLogger(__name__)

INDIA = timezone(timedelta(hours=5, minutes=30))

NVIDIA_BASE_URL = os.getenv(
    "NVIDIA_BASE_URL", "https://integrate.api.nvidia.com/v1"
).rstrip("/")
NVIDIA_MODEL = os.getenv(
    "NVIDIA_MODEL", "nvidia/nemotron-3.5-lightning-30b-a3b"
)
ANTHROPIC_MODEL = os.getenv("ANTHROPIC_MODEL", "claude-sonnet-4-6")

app = FastAPI(
    title="AI Lead Intelligence API",
    description=(
        "Sorts interior design enquiries into HOT, WARM or COLD, picks out "
        "the job details and drafts a reply with a configured LLM provider."
    ),
    version="1.6.0",
    docs_url="/docs",
    redoc_url="/redoc",
)

cors_origins = [
    origin.strip()
    for origin in os.getenv("CORS_ORIGINS", "").split(",")
    if origin.strip()
]
if cors_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type", "X-API-Key"],
    )

STATIC_DIR = Path(__file__).parent / "static"
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

GOOGLE = "https://accounts.google.com/gsi/"


def _dashboard_headers() -> dict[str, str]:
    """Let the dashboard load and call only this origin and Google's button."""
    google = google_client_id() is not None
    # Google's script inserts <style> elements without a nonce, so its button
    # needs inline styles. Inline scripts stay blocked.
    script, style, connect, frame = (
        (f" {GOOGLE}client", f" 'unsafe-inline' {GOOGLE}style", f" {GOOGLE}", GOOGLE)
        if google
        else ("", "", "", "'none'")
    )
    return {
        "Content-Security-Policy": (
            f"default-src 'none'; script-src 'self'{script}; "
            f"style-src 'self'{style}; connect-src 'self'{connect}; "
            f"frame-src {frame}; img-src 'self' data:; base-uri 'none'; "
            "form-action 'none'; frame-ancestors 'none'"
        ),
        # Google checks which site shows its button, so it needs the origin.
        "Referrer-Policy": (
            "strict-origin-when-cross-origin" if google else "no-referrer"
        ),
        "X-Content-Type-Options": "nosniff",
    }


api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)
session_cookie = APIKeyCookie(name=SESSION_COOKIE, auto_error=False)


class LLMNotConfiguredError(RuntimeError):
    pass


class LLMProviderError(RuntimeError):
    pass


@dataclass(frozen=True)
class Completion:
    text: str
    model: str
    input_tokens: int | None = None
    output_tokens: int | None = None


@app.exception_handler(OperationalError)
def _database_unavailable(_request: Request, exc: OperationalError) -> JSONResponse:
    logger.error("Database unavailable", exc_info=exc)
    return JSONResponse(
        status_code=503, content={"detail": "Lead storage is unavailable"}
    )


def _require_api_key(
    provided: str | None = Security(api_key_header),
    session: str | None = Security(session_cookie),
) -> None:
    """Accept the API token, or the cookie of someone signed in with Google."""
    expected = os.getenv("API_TOKEN")
    if not expected:
        return
    if provided and secrets.compare_digest(provided.encode(), expected.encode()):
        return
    if not session_email(session):
        raise HTTPException(status_code=401, detail="Invalid or missing credentials")


def _require_storage(_: None = Security(_require_api_key)) -> None:
    """Guard endpoints that read or write stored contact details.

    Unlike /classify-lead, these stay closed when API_TOKEN is missing, so a
    misconfigured deployment cannot expose leads publicly.
    """
    if not database_url():
        raise HTTPException(status_code=503, detail="Lead storage is not configured")
    if not os.getenv("API_TOKEN"):
        raise HTTPException(
            status_code=503, detail="Lead storage requires API_TOKEN to be set"
        )


def _provider_configuration() -> tuple[str, str | None]:
    requested = os.getenv("LLM_PROVIDER", "").strip().lower()

    if requested and requested not in {"nvidia", "anthropic"}:
        return requested, None
    if requested == "nvidia":
        return requested, os.getenv("NVIDIA_API_KEY")
    if requested == "anthropic":
        return requested, os.getenv("ANTHROPIC_API_KEY")
    if os.getenv("NVIDIA_API_KEY"):
        return "nvidia", os.getenv("NVIDIA_API_KEY")
    if os.getenv("ANTHROPIC_API_KEY"):
        return "anthropic", os.getenv("ANTHROPIC_API_KEY")
    return "unconfigured", None


def _build_user_message(lead: LeadInput) -> str:
    return f"""
Today's date: {datetime.now(INDIA):%d %B %Y}
Reply language: {lead.reply_language}

Enquiry:
------------------------------
Name: {lead.name or 'Not provided'}
Company: {lead.company or 'Not provided'}
Business type: {lead.business_type or 'Not provided'}
Source: {lead.source or 'form'}
Message: {lead.message}
------------------------------

Sort this enquiry and return the JSON.
"""


async def _nvidia_completion(api_key: str, user_message: str) -> Completion:
    payload = {
        "model": NVIDIA_MODEL,
        "messages": [
            {"role": "system", "content": CLASSIFY_PROMPT},
            {"role": "user", "content": user_message},
        ],
        "temperature": 0.2,
        # Tamil text takes several times more tokens than English.
        "max_tokens": 2000,
        # Nemotron 3.5 reasons before it answers. Reasoning counts against
        # max_tokens and can leave the answer empty, so it is turned off.
        "chat_template_kwargs": {"enable_thinking": False},
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    try:
        timeout = httpx.Timeout(60.0, connect=10.0)
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.post(
                f"{NVIDIA_BASE_URL}/chat/completions",
                headers=headers,
                json=payload,
            )
            response.raise_for_status()
            body: dict[str, Any] = response.json()
        choice = body["choices"][0]
        text = (choice["message"].get("content") or "").strip()
        usage = body.get("usage") or {}
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        logger.error(
            "NVIDIA returned HTTP %s for model %s: %s",
            status, NVIDIA_MODEL, exc.response.text[:500],
        )
        raise LLMProviderError(f"NVIDIA returned HTTP {status}") from exc
    except httpx.TimeoutException as exc:
        raise LLMProviderError("NVIDIA did not answer in time") from exc
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
        logger.exception("NVIDIA generation failed")
        raise LLMProviderError("NVIDIA generation failed") from exc

    if not text:
        raise LLMProviderError(
            f"NVIDIA returned an empty answer ({choice.get('finish_reason')})"
        )
    return Completion(
        text=text,
        model=NVIDIA_MODEL,
        input_tokens=usage.get("prompt_tokens"),
        output_tokens=usage.get("completion_tokens"),
    )


async def _anthropic_completion(api_key: str, user_message: str) -> Completion:
    cached_system = [
        {
            "type": "text",
            "text": CLASSIFY_PROMPT,
            "cache_control": {"type": "ephemeral"},
        }
    ]
    try:
        client = anthropic.AsyncAnthropic(api_key=api_key)
        response = await client.messages.create(
            model=ANTHROPIC_MODEL,
            max_tokens=2000,
            system=cached_system,
            messages=[{"role": "user", "content": user_message}],
        )
        usage = response.usage
        return Completion(
            text=response.content[0].text.strip(),
            model=ANTHROPIC_MODEL,
            # input_tokens excludes tokens written to or read from the cache.
            input_tokens=usage.input_tokens
            + (usage.cache_creation_input_tokens or 0)
            + (usage.cache_read_input_tokens or 0),
            output_tokens=usage.output_tokens,
        )
    except (anthropic.APIError, AttributeError, IndexError) as exc:
        raise LLMProviderError("Anthropic generation failed") from exc


async def _generate_completion(user_message: str) -> Completion:
    provider, api_key = _provider_configuration()
    if not api_key:
        raise LLMNotConfiguredError(
            f"LLM provider '{provider}' does not have a configured API key"
        )
    if provider == "nvidia":
        return await _nvidia_completion(api_key, user_message)
    if provider == "anthropic":
        return await _anthropic_completion(api_key, user_message)
    raise LLMNotConfiguredError(f"Unsupported LLM provider '{provider}'")


def _parse_model_output(raw_text: str) -> LeadOutput:
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.removeprefix("```json").removeprefix("```")
        cleaned = cleaned.removesuffix("```").strip()
    result = json.loads(cleaned)
    return LeadOutput.model_validate(result)


def _store_classification(
    lead: LeadInput, result: LeadOutput, completion: Completion, latency_ms: int
) -> UUID | None:
    """Persist the lead and its classification in one transaction.

    A storage failure is logged rather than raised: the caller has already
    waited for a valid classification and should still receive it.
    """
    if not database_url():
        return None
    try:
        with Session(get_engine()) as session, session.begin():
            lead_id = upsert_lead(
                session,
                email=lead.email,
                name=lead.name,
                phone=lead.phone,
                company=lead.company,
                source=lead.source,
            ).id
            session.add(
                Classification(
                    lead_id=lead_id,
                    label=result.classification,
                    enquiry=lead.message,
                    details=result.details.model_dump(),
                    model=completion.model,
                    prompt_version=PROMPT_VERSION,
                    latency_ms=latency_ms,
                    input_tokens=completion.input_tokens,
                    output_tokens=completion.output_tokens,
                )
            )
        return lead_id
    except SQLAlchemyError:
        logger.exception("Could not store the classification")
        return None


@app.get("/", tags=["Root"])
def root(request: Request, response: Response):
    """Send browsers to the dashboard; API clients get the service summary."""
    if "text/html" in request.headers.get("accept", ""):
        return RedirectResponse("/dashboard", headers={"Vary": "Accept"})
    response.headers["Vary"] = "Accept"
    provider, api_key = _provider_configuration()
    return {
        "service": "AI Lead Intelligence API",
        "version": "1.6.0",
        "status": "running",
        "llm_provider": provider,
        "llm_configured": bool(api_key),
        "endpoints": {
            "classify": "POST /classify-lead",
            "upsert_lead": "POST /leads",
            "list_leads": "GET /leads",
            "get_lead": "GET /leads/{lead_id}",
            "stats": "GET /stats",
            "dashboard": "GET /dashboard",
            "sign_in": "POST /auth/google",
            "health": "GET /health",
            "docs": "GET /docs",
        },
    }


@app.get("/dashboard", include_in_schema=False)
def dashboard():
    """The page itself is public; it asks for the API token to load any data."""
    return FileResponse(STATIC_DIR / "dashboard.html", headers=_dashboard_headers())


@app.get("/auth/session", response_model=SessionInfo, tags=["Sign-in"])
def current_session(
    response: Response, session: str | None = Security(session_cookie)
):
    """Tell the dashboard how to sign in and who is signed in."""
    response.headers["Cache-Control"] = "no-store"
    return SessionInfo(
        google_client_id=google_client_id(), email=session_email(session)
    )


@app.post("/auth/google", response_model=SessionInfo, tags=["Sign-in"])
def sign_in_with_google(body: GoogleSignIn, request: Request, response: Response):
    """Exchange a Google ID token for a session cookie."""
    if not google_client_id():
        raise HTTPException(status_code=503, detail="Google sign-in is not configured")
    try:
        email = verify_google_credential(body.credential)
    except SignInUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except SignInError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    if not is_allowed(email):
        raise HTTPException(
            status_code=403, detail=f"{email} does not have access to this dashboard"
        )
    session = create_session(email)
    if not session:
        raise HTTPException(
            status_code=503, detail="Sign-in requires API_TOKEN to be set"
        )
    response.set_cookie(
        SESSION_COOKIE,
        session,
        max_age=SESSION_SECONDS,
        httponly=True,
        samesite="strict",
        secure=request.url.hostname not in {"localhost", "127.0.0.1"},
    )
    return SessionInfo(google_client_id=google_client_id(), email=email)


@app.post("/auth/sign-out", status_code=204, tags=["Sign-in"])
def sign_out(response: Response):
    response.delete_cookie(SESSION_COOKIE)


@app.get("/health", response_model=HealthResponse, tags=["Health"])
def health():
    provider, api_key = _provider_configuration()
    return HealthResponse(
        status="ok",
        service="lead-classifier",
        version="1.6.0",
        llm_provider=provider,
        llm_configured=bool(api_key),
    )


@app.post(
    "/classify-lead",
    response_model=ClassifyResponse,
    tags=["Lead Classification"],
    dependencies=[Security(_require_api_key)],
)
async def classify_lead(lead: LeadInput):
    if not lead.message.strip():
        raise HTTPException(status_code=400, detail="Message field cannot be empty")

    try:
        started = time.perf_counter()
        completion = await _generate_completion(_build_user_message(lead))
        latency_ms = round((time.perf_counter() - started) * 1000)
        result = _parse_model_output(completion.text)
    except LLMNotConfiguredError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except LLMProviderError as exc:
        raise HTTPException(
            status_code=502, detail=f"The LLM provider is unavailable: {exc}"
        ) from exc
    except (json.JSONDecodeError, ValidationError, TypeError) as exc:
        raise HTTPException(
            status_code=502, detail="The LLM returned an invalid structured response"
        ) from exc

    lead_id = await run_in_threadpool(
        _store_classification, lead, result, completion, latency_ms
    )
    return ClassifyResponse(**result.model_dump(), lead_id=lead_id)


@app.post(
    "/leads",
    response_model=LeadRecord,
    tags=["Leads"],
    dependencies=[Security(_require_storage)],
)
def create_or_update_lead(lead: LeadUpsert):
    """Idempotent: posting the same email again updates the existing lead."""
    with Session(get_engine()) as session, session.begin():
        row = upsert_lead(
            session,
            email=lead.email,
            name=lead.name,
            phone=lead.phone,
            company=lead.company,
            source=lead.source,
        )
        return LeadRecord.model_validate(row)


def _lead_detail(lead: Lead, latest: Classification | None) -> LeadDetail:
    return LeadDetail(
        **LeadRecord.model_validate(lead).model_dump(),
        latest_classification=(
            ClassificationRecord.model_validate(latest) if latest else None
        ),
    )


def _rounded(value: float | None) -> int | None:
    return None if value is None else round(value)


@app.get(
    "/leads",
    response_model=LeadPage,
    tags=["Leads"],
    dependencies=[Security(_require_storage)],
)
def get_leads(
    days: Annotated[int, Query(ge=1, le=90)] = 30,
    label: Literal["HOT", "WARM", "COLD"] | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    """List leads active in the last `days` days, most recent first.

    `label` matches a lead's latest classification, not its history.
    """
    with Session(get_engine()) as session:
        total, rows = list_leads(
            session, days=days, label=label, limit=limit, offset=offset
        )
        return LeadPage(total=total, items=[_lead_detail(*row) for row in rows])


@app.get(
    "/leads/{lead_id}",
    response_model=LeadDetail,
    tags=["Leads"],
    dependencies=[Security(_require_storage)],
)
def get_lead(lead_id: UUID):
    with Session(get_engine()) as session:
        lead = session.get(Lead, lead_id)
        if lead is None:
            raise HTTPException(status_code=404, detail="Lead not found")
        return _lead_detail(lead, latest_classification(session, lead_id))


@app.get(
    "/stats",
    response_model=StatsResponse,
    tags=["Leads"],
    dependencies=[Security(_require_storage)],
)
def stats(days: Annotated[int, Query(ge=1, le=90)] = 30):
    """Summarize the last `days` days, in UTC and including today."""
    with Session(get_engine()) as session:
        result = get_stats(session, days=days)
    return StatsResponse(
        days=days,
        leads=sum(result.leads_by_label.values()),
        leads_by_label=LabelCounts(
            **{label: n for label, n in result.leads_by_label.items() if label}
        ),
        classifications=result.classifications,
        latency_p50_ms=_rounded(result.latency_p50_ms),
        latency_p95_ms=_rounded(result.latency_p95_ms),
        avg_input_tokens=_rounded(result.avg_input_tokens),
        avg_output_tokens=_rounded(result.avg_output_tokens),
        daily=[DailyCounts(date=day, **counts) for day, counts in result.daily],
    )


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app:app", host="0.0.0.0", port=8000, reload=True)
