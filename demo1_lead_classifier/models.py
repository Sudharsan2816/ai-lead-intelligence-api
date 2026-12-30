from datetime import date, datetime
from typing import Literal, Optional
from uuid import UUID

from pydantic import BaseModel, Field, field_validator


class LeadInput(BaseModel):
    name: Optional[str] = Field(default=None, max_length=200)
    email: Optional[str] = Field(default=None, max_length=320)
    phone: Optional[str] = Field(default=None, max_length=30)
    company: Optional[str] = Field(default=None, max_length=200)
    business_type: Optional[str] = Field(default=None, max_length=200)
    message: str = Field(min_length=1, max_length=10_000)
    source: Optional[str] = Field(default="form", max_length=200)
    reply_language: Literal["Same as the enquiry", "English", "Tamil"] = (
        "Same as the enquiry"
    )

    model_config = {
        "extra": "forbid",
        "json_schema_extra": {
            "examples": [
                {
                    "name": "Ravi Kumar",
                    "email": "ravi@example.com",
                    "message": (
                        "Getting my 3BHK in Velachery next month. Need a modular "
                        "kitchen and wardrobes, budget 8 lakhs. Can you visit?"
                    ),
                    "source": "website",
                }
            ]
        },
    }


class EnquiryDetails(BaseModel):
    """What the customer stated; null means they did not say."""

    property_type: Optional[str] = Field(default=None, max_length=300)
    scope: Optional[str] = Field(default=None, max_length=300)
    budget: Optional[str] = Field(default=None, max_length=300)
    timeline: Optional[str] = Field(default=None, max_length=300)
    locality: Optional[str] = Field(default=None, max_length=300)

    # Models sometimes write a budget as a bare number.
    model_config = {"coerce_numbers_to_str": True}


class LeadOutput(BaseModel):
    classification: Literal["HOT", "WARM", "COLD"]
    confidence: float = Field(ge=0.0, le=1.0)
    reasoning: str = Field(min_length=1, max_length=2_000)
    signals: list[str] = Field(default_factory=list, max_length=20)
    details: EnquiryDetails = Field(default_factory=EnquiryDetails)
    response: str = Field(min_length=1, max_length=5_000)
    follow_up_question: Optional[str] = Field(default=None, max_length=1_000)

    model_config = {"extra": "forbid"}

    @field_validator("details", mode="before")
    @classmethod
    def _null_means_no_details(cls, value):
        return {} if value is None else value


class ClassifyResponse(LeadOutput):
    # Null when storage is not configured or the write failed.
    lead_id: Optional[UUID] = None


class LeadUpsert(BaseModel):
    email: str = Field(max_length=320, pattern=r"^[^@\s]+@[^@\s]+$")
    name: Optional[str] = Field(default=None, max_length=200)
    phone: Optional[str] = Field(default=None, max_length=30)
    company: Optional[str] = Field(default=None, max_length=200)
    source: Optional[str] = Field(default=None, max_length=200)

    model_config = {"extra": "forbid", "str_strip_whitespace": True}


class LeadRecord(BaseModel):
    id: UUID
    email: Optional[str]
    name: Optional[str]
    phone: Optional[str]
    company: Optional[str]
    source: Optional[str]
    created_at: datetime

    model_config = {"from_attributes": True}


class ClassificationRecord(BaseModel):
    label: Literal["HOT", "WARM", "COLD"]
    model: str
    prompt_version: str
    enquiry: Optional[str]
    details: Optional[EnquiryDetails]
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


class GoogleSignIn(BaseModel):
    credential: str = Field(min_length=1, max_length=10_000)


class SessionInfo(BaseModel):
    google_client_id: Optional[str]
    email: Optional[str]
