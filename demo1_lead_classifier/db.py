"""PostgreSQL schema and queries for leads and their classifications."""

import os
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache

from dotenv import load_dotenv
from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Engine,
    ForeignKey,
    Identity,
    Index,
    Text,
    create_engine,
    func,
    select,
    text,
    true,
)
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, aliased, mapped_column

load_dotenv()


class Base(DeclarativeBase):
    pass


class Lead(Base):
    __tablename__ = "leads"

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()")
    )
    # Nullable because the classifier accepts leads without contact details.
    # PostgreSQL treats NULLs as distinct, so anonymous leads never collide.
    email: Mapped[str | None] = mapped_column(Text, unique=True)
    name: Mapped[str | None] = mapped_column(Text)
    phone: Mapped[str | None] = mapped_column(Text)
    company: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class Classification(Base):
    __tablename__ = "classifications"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    lead_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("leads.id", ondelete="CASCADE")
    )
    label: Mapped[str] = mapped_column(Text)
    model: Mapped[str] = mapped_column(Text)
    latency_ms: Mapped[int]
    # Nullable: a provider may omit usage, and unknown is not the same as zero.
    input_tokens: Mapped[int | None]
    output_tokens: Mapped[int | None]
    prompt_version: Mapped[str] = mapped_column(Text)
    # Null for classifications made before these columns existed.
    enquiry: Mapped[str | None] = mapped_column(Text)
    details: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "label IN ('HOT', 'WARM', 'COLD')", name="ck_classifications_label"
        ),
        Index(
            "ix_classifications_lead_id_created_at", "lead_id", created_at.desc()
        ),
    )


def database_url() -> str | None:
    """Return DATABASE_URL with the psycopg 3 driver selected.

    Hosted providers such as Railway issue postgres:// or postgresql:// URLs,
    which SQLAlchemy would otherwise route to a different driver.
    """
    url = os.getenv("DATABASE_URL", "").strip()
    for prefix in ("postgresql://", "postgres://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url.removeprefix(prefix)
    return url or None


@lru_cache
def _engine(url: str) -> Engine:
    # Server-side prepared statements are off because serverless deployments
    # connect through a transaction pooler, which may not support them.
    return create_engine(
        url,
        pool_pre_ping=True,
        connect_args={"connect_timeout": 5, "prepare_threshold": None},
    )


def get_engine() -> Engine:
    url = database_url()
    if not url:
        raise RuntimeError("DATABASE_URL is not configured")
    return _engine(url)


def _normalize_email(email: str | None) -> str | None:
    return (email or "").strip().lower() or None


def upsert_lead(
    session: Session,
    *,
    email: str | None,
    name: str | None = None,
    phone: str | None = None,
    company: str | None = None,
    source: str | None = None,
) -> Lead:
    """Insert a lead, or update the existing row with the same email.

    A resubmission never erases data: the newest non-null name, phone and company
    win, and the first non-null source is kept because it records where the lead
    came from.
    """
    stmt = insert(Lead).values(
        email=_normalize_email(email),
        name=name,
        phone=phone,
        company=company,
        source=source,
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=[Lead.email],
        set_={
            "name": func.coalesce(stmt.excluded.name, Lead.name),
            "phone": func.coalesce(stmt.excluded.phone, Lead.phone),
            "company": func.coalesce(stmt.excluded.company, Lead.company),
            "source": func.coalesce(Lead.source, stmt.excluded.source),
        },
    ).returning(Lead)
    return session.scalars(
        stmt, execution_options={"populate_existing": True}
    ).one()


def latest_classification(
    session: Session, lead_id: uuid.UUID
) -> Classification | None:
    """Served by ix_classifications_lead_id_created_at."""
    return session.scalars(
        select(Classification)
        .where(Classification.lead_id == lead_id)
        .order_by(Classification.created_at.desc())
        .limit(1)
    ).first()


def _range_start(days: int) -> datetime:
    """Midnight UTC at the start of a window of `days` days that includes today."""
    today = datetime.now(timezone.utc).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    return today - timedelta(days=days - 1)


def _leads_with_latest(since: datetime):
    """Join each lead active since `since` to its latest classification.

    Returns the classification alias, the last activity expression and the
    date filter. A lead's activity is its creation or latest classification.
    The lateral subquery runs once per lead, as a single probe of
    ix_classifications_lead_id_created_at.
    """
    latest = aliased(
        Classification,
        select(Classification)
        .where(Classification.lead_id == Lead.id)
        .order_by(Classification.created_at.desc())
        .limit(1)
        .lateral("latest"),
    )
    last_activity = func.greatest(Lead.created_at, latest.created_at)
    return latest, last_activity, last_activity >= since


def list_leads(
    session: Session, *, days: int, label: str | None, limit: int, offset: int
) -> tuple[int, list[tuple[Lead, Classification | None]]]:
    """Return the number of matching leads and one page, most recent first."""
    latest, last_activity, active = _leads_with_latest(_range_start(days))
    conditions = [active]
    if label:
        conditions.append(latest.label == label)

    total = session.scalar(
        select(func.count())
        .select_from(Lead)
        .outerjoin(latest, true())
        .where(*conditions)
    )
    rows = session.execute(
        select(Lead, latest)
        .outerjoin(latest, true())
        .where(*conditions)
        .order_by(last_activity.desc(), Lead.id)
        .limit(limit)
        .offset(offset)
    )
    return total, [(lead, classification) for lead, classification in rows]


@dataclass(frozen=True)
class Stats:
    leads_by_label: dict[str | None, int]
    classifications: int
    latency_p50_ms: float | None
    latency_p95_ms: float | None
    avg_input_tokens: float | None
    avg_output_tokens: float | None
    daily: list[tuple[date, dict[str, int]]]


def get_stats(session: Session, *, days: int) -> Stats:
    since = _range_start(days)
    latest, _, active = _leads_with_latest(since)
    by_label = session.execute(
        select(latest.label, func.count())
        .select_from(Lead)
        .outerjoin(latest, true())
        .where(active)
        .group_by(latest.label)
    )
    usage = session.execute(
        select(
            func.count(),
            func.percentile_cont(0.5).within_group(Classification.latency_ms),
            func.percentile_cont(0.95).within_group(Classification.latency_ms),
            func.avg(Classification.input_tokens),
            func.avg(Classification.output_tokens),
        ).where(Classification.created_at >= since)
    ).one()

    # Start from every day in the window so that quiet days show up as zero.
    daily = {since.date() + timedelta(days=n): {} for n in range(days)}
    day = func.date(func.timezone("UTC", Classification.created_at))
    for day_value, label, count in session.execute(
        select(day, Classification.label, func.count())
        .where(Classification.created_at >= since)
        .group_by(day, Classification.label)
    ):
        daily.setdefault(day_value, {})[label] = count

    return Stats({label: n for label, n in by_label}, *usage, sorted(daily.items()))
