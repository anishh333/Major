"""
HYBO-CityInsideOut: Pydantic Data Models & Schemas
"""

from typing import Annotated, List, Literal, Optional, Dict, Any
from enum import Enum
from pydantic import BaseModel, ConfigDict, Field, field_validator


class UserRole(str, Enum):
    CITIZEN = "CITIZEN"
    OFFICIAL = "OFFICIAL"
    ADMIN = "ADMIN"


class UserStatus(str, Enum):
    ACTIVE = "active"
    PENDING_VERIFICATION = "pending_verification"
    REJECTED = "rejected"
    SUSPENDED = "suspended"


class DocAccessLevel(str, Enum):
    PUBLIC = "PUBLIC"
    OFFICIAL_INTERNAL = "OFFICIAL_INTERNAL"
    CONFIDENTIAL_ADMIN = "CONFIDENTIAL_ADMIN"


class IngestionStatus(str, Enum):
    PENDING = "pending"
    EXTRACTING = "extracting"
    CHUNKING = "chunking"
    EMBEDDING = "embedding"
    INDEXED = "indexed"
    FAILED = "failed"


# --- AUTH SCHEMAS ---

class RegisterCitizenRequest(BaseModel):
    email: str
    password: str = Field(..., min_length=6)
    full_name: str
    phone: Optional[str] = None
    district: str = "Hyderabad"


class RegisterOfficialRequest(BaseModel):
    email: str
    password: str = Field(..., min_length=6)
    full_name: str
    phone: Optional[str] = None
    department: str
    district: str = "Hyderabad"
    gov_employee_id: str
    designation: str


class LoginRequest(BaseModel):
    email: str
    password: str


class OTPVerifyRequest(BaseModel):
    email: str
    otp: str
    purpose: str = "registration"


class AuthTokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user_id: str
    email: str
    full_name: str
    role: UserRole
    status: UserStatus
    department: Optional[str] = None
    district: Optional[str] = None


class UserProfileResponse(BaseModel):
    id: str
    email: str
    full_name: str
    phone: Optional[str] = None
    role: UserRole
    department: Optional[str] = None
    district: Optional[str] = None
    gov_employee_id: Optional[str] = None
    designation: Optional[str] = None
    status: UserStatus
    is_otp_verified: bool


class OfficialVerificationRequest(BaseModel):
    user_id: str
    decision: str = Field(..., description="'approve' or 'reject'")
    rejection_reason: Optional[str] = None


# --- CIVICCONNECT DRAFTS ---

ComplaintText = Annotated[str, Field(min_length=1, max_length=5000)]


class ComplaintLocation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    district_context: Optional[str] = Field(None, max_length=100)
    locality: Optional[str] = Field(None, max_length=500)
    city: Optional[str] = Field(None, max_length=100)
    state: Optional[str] = Field(None, max_length=100)

    @field_validator("locality", "city", "state", "district_context")
    @classmethod
    def normalize_location(cls, value):
        return (value.strip() or None) if value is not None else None

    @field_validator("description", check_fields=False)
    @classmethod
    def require_text(cls, value):
        if value is None or not value.strip():
            raise ValueError("Describe the issue in your own words.")
        return value


WaterIssue = Literal["no_supply", "irregular_supply", "low_pressure", "quality", "supply_leak"]


class IssueDetails(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    summary: str = Field(default="", max_length=300)
    symptoms: str = Field(default="", max_length=1000)
    timing: str = Field(default="", max_length=200)


class WaterDetails(IssueDetails):
    issue_type: Optional[WaterIssue] = None


ElectricityIssue = Literal["outage", "voltage", "equipment", "meter", "billing"]


class ElectricityDetails(IssueDetails):
    issue_type: Optional[ElectricityIssue] = None


class ElectricityDraft(ElectricityDetails):
    provider: Literal["unknown", "tgspdcl", "other"] = "unknown"
    immediate_hazard: bool = False


class ElectricitySuggestion(BaseModel):
    details: ElectricityDetails
    guidance: str
    immediate_hazard: bool


class WaterDraft(WaterDetails):
    provider: Literal["unknown", "hmwssb", "other"] = "unknown"


class ComplaintReview(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_updated_at: str
    confirm_review: Literal[True]
    confirm_location: Literal[True]


class WaterSuggestion(BaseModel):
    details: WaterDetails
    guidance: str


class ComplaintHandoff(BaseModel):
    complaint: str
    guidance: str
    portal_url: Optional[str] = None
    customer_care: Optional[str] = None


class ElectricityHandoff(ComplaintHandoff):
    channel_label: Optional[str] = None


RoadIssue = Literal["pothole", "surface", "trench", "sign_marking", "bridge_flyover"]


class RoadDetails(IssueDetails):
    issue_type: Optional[RoadIssue] = None


class RoadDraft(RoadDetails):
    road_name: str = Field(default="", max_length=200)
    stretch: str = Field(default="", max_length=300)
    direction_lane: str = Field(default="", max_length=120)
    authority: Literal["unknown", "conflicting", "other", "ghmc", "telangana_rb", "nhai"] = "unknown"


class RoadSuggestion(BaseModel):
    details: RoadDetails
    guidance: str


class MunicipalHandoff(ComplaintHandoff):
    channel_label: Optional[str] = None


StreetlightIssue = Literal["single_out", "multiple_out", "intermittent", "daylight", "damaged_fixture"]


class StreetlightDetails(IssueDetails):
    issue_type: Optional[StreetlightIssue] = None


class StreetlightDraft(StreetlightDetails):
    locator: str = Field(default="", max_length=300)
    pole_number: str = Field(default="", max_length=100)
    maintainer: Literal["unknown", "other", "ghmc"] = "unknown"


class StreetlightSuggestion(BaseModel):
    details: StreetlightDetails
    guidance: str
    immediate_danger: bool = False


GarbageIssue = Literal["missed_collection", "overflowing_bin", "suspected_dumping"]


class GarbageDetails(IssueDetails):
    issue_type: Optional[GarbageIssue] = None


class GarbageDraft(GarbageDetails):
    site: str = Field(default="", max_length=300)
    bin_id: str = Field(default="", max_length=100)
    municipality: Literal["unknown", "other", "ghmc", "cyberabad", "malkajgiri"] = "unknown"
    drain_intent: Literal["unknown", "waste_removal", "drain_clearance"] = "unknown"


class GarbageSuggestion(BaseModel):
    details: GarbageDetails
    guidance: str


DrainageIssue = Literal["blocked_storm_drain", "waterlogging", "sewer_overflow", "cover_fault", "unclear"]
DrainageAsset = Literal["unknown", "storm_drain", "public_sewer", "private", "other"]
DrainageAuthority = Literal["unknown", "conflicting", "other", "ghmc", "cyberabad", "malkajgiri", "hmwssb"]


class DrainageDetails(IssueDetails):
    issue_type: Optional[DrainageIssue] = None


class DrainageDraft(DrainageDetails):
    site: str = Field(default="", max_length=300)
    asset_id: str = Field(default="", max_length=100)
    asset_type: DrainageAsset = "unknown"
    authority: DrainageAuthority = "unknown"


class DrainageSuggestion(BaseModel):
    details: DrainageDetails
    guidance: str
    immediate_danger: bool = False


class ComplaintCreate(ComplaintLocation):
    description: ComplaintText
    water: Optional[WaterDraft] = None
    electricity: Optional[ElectricityDraft] = None
    roads: Optional[RoadDraft] = None
    streetlights: Optional[StreetlightDraft] = None
    garbage: Optional[GarbageDraft] = None
    drainage: Optional[DrainageDraft] = None


class ComplaintPatch(ComplaintLocation):
    description: Optional[ComplaintText] = None
    water: Optional[WaterDraft] = None
    electricity: Optional[ElectricityDraft] = None
    roads: Optional[RoadDraft] = None
    streetlights: Optional[StreetlightDraft] = None
    garbage: Optional[GarbageDraft] = None
    drainage: Optional[DrainageDraft] = None
    confirm_water_provider_for_location: bool = False
    confirm_electricity_provider_for_location: bool = False
    confirm_road_authority_for_stretch: bool = False
    confirm_streetlight_maintainer_for_location: bool = False
    confirm_garbage_municipality_for_site: bool = False
    confirm_drainage_authority_for_asset: bool = False
    expected_updated_at: Optional[str] = None


class ComplaintDraft(ComplaintCreate):
    water_reviewed_at: Optional[str] = None
    electricity_reviewed_at: Optional[str] = None
    roads_reviewed_at: Optional[str] = None
    streetlights_reviewed_at: Optional[str] = None
    garbage_reviewed_at: Optional[str] = None
    drainage_reviewed_at: Optional[str] = None
    id: str
    status: Literal["draft"]
    created_at: str
    updated_at: str


# --- DOCUMENT SCHEMAS ---

class DocumentMetadata(BaseModel):
    document_id: str
    filename: str
    file_type: str
    department: str = "General Administration"
    district: str = "All Telangana"
    category: str = "Citizen Service"
    source: str = "Government of Telangana"
    source_url: Optional[str] = None
    access_level: DocAccessLevel = DocAccessLevel.PUBLIC
    required_role: UserRole = UserRole.CITIZEN
    uploaded_by: Optional[str] = None
    uploaded_at: str
    version: str = "1.0"
    processing_status: IngestionStatus = IngestionStatus.PENDING
    file_size_bytes: int = 0
    error_message: Optional[str] = None


class DocumentChunk(BaseModel):
    chunk_id: str
    document_id: str
    chunk_index: int
    chunk_content: str
    token_count: int
    metadata: Dict[str, Any]
    similarity: Optional[float] = None


# --- RAG & CHAT SCHEMAS ---

class RAGQueryRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=1000)
    language: str = "en"  # "en", "te", "hi", "ur"
    session_id: Optional[str] = None
    latitude: Optional[float] = Field(None, ge=-90, le=90)
    longitude: Optional[float] = Field(None, ge=-180, le=180)


class SourceCitation(BaseModel):
    document_title: str
    department: str
    district: str
    category: str
    source_url: Optional[str] = None
    helpline: Optional[str] = None
    address: Optional[str] = None
    access_level: str


class StructuredServiceCard(BaseModel):
    title: str
    department: str
    description: str
    action_url: Optional[str] = None
    helpline: Optional[str] = None
    location_address: Optional[str] = None
    required_documents: Optional[List[str]] = None


class RAGQueryResponse(BaseModel):
    answer: str
    language: str
    is_telangana_scope: bool
    response_type: str  # "informational", "structured_service", "scope_redirection"
    sources: List[SourceCitation] = []
    service_cards: List[StructuredServiceCard] = []
    suggested_questions: List[str] = []
    query_timestamp: str
    session_id: Optional[str] = None
    transport_data: Optional[Dict[str, Any]] = None
    twin_data: Optional[Dict[str, Any]] = None
    mcp_tools_used: List[Dict[str, Any]] = []


# --- AUDIT SCHEMAS ---

class AuditLogEntry(BaseModel):
    log_id: str
    user_id: Optional[str] = None
    user_role: str
    action: str
    resource_type: str
    resource_id: Optional[str] = None
    ip_address: Optional[str] = None
    status: str = "SUCCESS"
    details: Dict[str, Any] = {}
    created_at: str


# --- MULTILINGUAL TRANSLATION SCHEMAS ---

class TranslateMessageRequest(BaseModel):
    message_id: Optional[str] = None
    text: str
    target_language: str = "en"
    source_language: Optional[str] = "en"


class ConversationMessageItem(BaseModel):
    id: str
    role: str
    content: str
    original_content: Optional[str] = None
    original_language: Optional[str] = "en"


class TranslateConversationRequest(BaseModel):
    session_id: Optional[str] = None
    messages: List[ConversationMessageItem]
    target_language: str

