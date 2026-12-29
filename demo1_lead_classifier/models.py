from datetime import date, datetime
from typing import Literal, Optional
from uuid import UUID

from pydantic import BaseModel, Field


class LeadInput(BaseModel):
    name: Optional[str] = Field(default=None, max_length=200)
    email: Optional[str] = Field(default=None, max_length=320)
    company: Optional[str] = Field(default=None, max_length=200)
    business_type: Optional[str] = Field(default=None, max_length=200)
    message: str = Field(min_length=1, max_length=10_000)
    source: Optional[str] = Field(default="form", max_length=200)

    model_config = {
        "extra": "forbid",
        "json_schema_extra": {
            "examples": [
                {
                    "name": "Ravi Kumar",
                    "email": "ravi@startup.com",
                    "business_type": "SaaS",
                    "message": "Need funnels for product launch next month. Pricing?",
                    "source": "landing_page",
                }
            ]
        },
    }


class LeadOutput(BaseModel):
    classification: Literal["HOT", "WARM", "COLD"]
    confidence: float = Field(ge=0.0, le=1.0)
    reasoning: str = Field(min_length=1, max_length=2_000)
    signals: list[str] = Field(default_factory=list, max_length=20)
    response: str = Field(min_length=1, max_length=5_000)
    follow_up_question: Optional[str] = Field(default=None, max_length=1_000)

    model_config = {"extra": "forbid"}


class ClassifyResponse(LeadOutput):
    # Null when storage is not configured or the write failed.
    lead_id: Optional[UUID] = None


class LeadUpsert(BaseModel):
    email: str = Field(max_length=320, pattern=r"^[^@\s]+@[^@\s]+$")
    company: Optional[str] = Field(default=None, max_length=200)
    source: Optional[str] = Field(default=None, max_length=200)

    model_config = {"extra": "forbid", "str_strip_whitespace": True}


class LeadRecord(BaseModel):
    id: UUID
    email: Optional[str]
    company: Optional[str]
    source: Optional[str]
    created_at: datetime

    model_config = {"from_attributes": True}


class ClassificationRecord(BaseModel):
    label: Literal["HOT", "WARM", "COLD"]
    model: str
    prompt_version: str
    latency_ms: int
    input_tokens: Optional[int]
    output_tokens: Optional[int]
    created_at: datetime

    model_config = {"from_attributes": True}


class LeadDetail(LeadRecord):
    latest_classification: Optional[ClassificationRecord] = None


class LeadPage(BaseModel):
    total: int
    items: list[LeadDetail]


class LabelCounts(BaseModel):
    HOT: int = 0
    WARM: int = 0
    COLD: int = 0


class DailyCounts(LabelCounts):
    date: date


class StatsResponse(BaseModel):
    days: int
    leads: int
    leads_by_label: LabelCounts
    classifications: int
    # Null when the window holds no classifications, or no reported usage.
    latency_p50_ms: Optional[int]
    latency_p95_ms: Optional[int]
    avg_input_tokens: Optional[int]
    avg_output_tokens: Optional[int]
    daily: list[DailyCounts]


class HealthResponse(BaseModel):
    status: str
    service: str
    version: str
    llm_provider: str
    llm_configured: bool
