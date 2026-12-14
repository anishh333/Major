"""
HYBO-CityInsideOut: Main FastAPI Application Server
Provides REST APIs for:
- Role-based RAG orchestration & Telangana scope validation
- Multi-format file ingestion & Supabase pgvector embedding
- Secure citizen and government official authentication (with pending verification)
- Administrative official verification and audit trail logging
- Static asset serving for the modern web interface (Zero Vercel)
"""

import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, List, Dict, Any
import httpx

from fastapi import FastAPI, Depends, HTTPException, UploadFile, File, Form, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse

from pydantic import BaseModel, Field

from app.config import settings, BASE_DIR, DEMO_ACCOUNTS, DEMO_EMAILS
from app.models import (
    UserRole, UserStatus, DocAccessLevel,
    RegisterCitizenRequest, RegisterOfficialRequest, LoginRequest,
    OTPVerifyRequest, AuthTokenResponse, UserProfileResponse,
    OfficialVerificationRequest, RAGQueryRequest, RAGQueryResponse,
    AuditLogEntry, TranslateMessageRequest, TranslateConversationRequest
)
from app.auth import (
    hash_password, verify_password, generate_otp,
    create_access_token, get_current_user, get_current_user_optional,
    require_role
)
from app.civicconnect import router as civicconnect_router
from app.database import db
from app.ingestion import ingestion_engine
from app.mcp_gateway import mcp_gateway, resolve_security_context
from app.rag import rag_orchestrator
from app.audit import record_audit
from app.translator import translator
from app.transport import transport_tools
from app.twin import twin_engine
from app.departments_policy import get_department_policy
from app.official_ops import (
    create_advisory_draft,
    decide_advisory,
    get_department_triage,
    list_department_advisories,
    list_public_advisories,
    simulate_department_scenario,
)


# Initialize FastAPI App
app = FastAPI(
    title=settings.APP_NAME,
    version=settings.APP_VERSION,
    description=settings.APP_DESCRIPTION,
    docs_url="/api/docs",
    redoc_url="/api/redoc"
)

app.include_router(civicconnect_router)

# CORS Middleware (Neutral, allowing secure local/deployed origin access)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin.strip() for origin in settings.CORS_ALLOWED_ORIGINS.split(",") if origin.strip()],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.middleware("http")
async def add_cache_control_headers(request: Request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/api/civicconnect/"):
        response.headers["Cache-Control"] = "private, no-store"
    elif request.url.path.startswith("/static") or request.url.path == "/":
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    return response


# --- SYSTEM & HEALTH ENDPOINTS ---

@app.get("/api/health")
async def health_check():
    """Health check for Docker / Hugging Face Spaces readiness probes."""
    # Check if local Ollama server is responsive
    ollama_ok = False
    if settings.USE_OLLAMA:
        try:
            async with httpx.AsyncClient(timeout=3.0) as client:
                r = await client.get(f"{settings.OLLAMA_BASE_URL}/api/tags")
                ollama_ok = r.status_code == 200
        except Exception:
            ollama_ok = False

    active_llm = (
        f"Ollama {settings.OLLAMA_MODEL}" if (settings.USE_OLLAMA and ollama_ok)
        else f"Gemini {settings.GEMINI_MODEL}" if settings.GEMINI_API_KEY
        else settings.HF_LLM_MODEL
    )

    return {
        "status": "healthy",
        "app": settings.APP_NAME,
        "version": settings.APP_VERSION,
        "environment": settings.APP_ENV,
        "active_llm": active_llm,
        "use_ollama": settings.USE_OLLAMA,
        "ollama_model": settings.OLLAMA_MODEL,
        "ollama_connected": ollama_ok,
        "gemini_configured": bool(settings.GEMINI_API_KEY),
        "gemini_model": settings.GEMINI_MODEL,
        "hf_llm_model": settings.HF_LLM_MODEL,
        "hf_embedding_model": settings.HF_EMBEDDING_MODEL,
        "supabase_connected": db.use_supabase,
        "timestamp": datetime.now(timezone.utc).isoformat()
    }


@app.get("/api/admin/system-config")
async def get_system_config(current_user: Dict[str, Any] = Depends(get_current_user)):
    """
    Inspect active Hugging Face model and Supabase runtime configuration.
    CRITICAL: Secrets (HF_TOKEN, Supabase Service Key) are strictly MASKED.
    """
    await require_role(current_user, [UserRole.ADMIN.value, UserRole.OFFICIAL.value])

    return {
        "hf_llm_model": settings.HF_LLM_MODEL,
        "hf_embedding_model": settings.HF_EMBEDDING_MODEL,
        "hf_token_configured": bool(settings.HF_TOKEN),
        "hf_token_masked": f"{settings.HF_TOKEN[:4]}...{settings.HF_TOKEN[-4:]}" if len(settings.HF_TOKEN) > 8 else "Not set",
        "hf_inference_endpoint": settings.HF_INFERENCE_ENDPOINT or "Default Serverless Inference / Router",
        "supabase_configured": db.use_supabase,
        "supabase_url": settings.SUPABASE_URL or "Local SQLite/Vector Fallback Mode",
        "supabase_storage_bucket": settings.SUPABASE_STORAGE_BUCKET,
        "embedding_dimensions": settings.EMBEDDING_DIM,
        "chunk_size": settings.CHUNK_SIZE,
        "chunk_overlap": settings.CHUNK_OVERLAP,
        "supported_file_extensions": sorted(list(settings.ALLOWED_EXTENSIONS))
    }


# --- AUTHENTICATION & OFFICIAL VERIFICATION ---

@app.get("/api/auth/options")
def auth_options():
    return JSONResponse({"demo_accounts": DEMO_ACCOUNTS if settings.demo_enabled else {}},
                        headers={"Cache-Control": "no-store"})


def require_registration_delivery():
    if not settings.demo_enabled:
        raise HTTPException(503, "Registration is unavailable until account verification delivery is configured.")


@app.post("/api/auth/register-citizen", response_model=Dict[str, Any])
async def register_citizen(req: RegisterCitizenRequest, request: Request):
    """Register a new citizen account. Auto-generates OTP for verification."""
    require_registration_delivery()
    existing = db.get_profile_by_email(req.email)
    if existing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="An account with this email already exists."
        )

    user_id = str(uuid.uuid4())
    now_str = datetime.now(timezone.utc).isoformat()
    profile = {
        "id": user_id,
        "email": req.email.lower(),
        "hashed_password": hash_password(req.password),
        "full_name": req.full_name,
        "phone": req.phone,
        "role": UserRole.CITIZEN.value,
        "department": None,
        "district": req.district,
        "gov_employee_id": None,
        "designation": None,
        "status": UserStatus.ACTIVE.value,
        "is_otp_verified": 0,
        "created_at": now_str,
        "updated_at": now_str
    }
    db.create_profile(profile)

    # Generate registration OTP
    otp, otp_hash, expires_at = generate_otp()
    db.save_otp(req.email, otp_hash, expires_at.isoformat(), purpose="registration")

    record_audit(
        action="REGISTER_CITIZEN",
        resource_type="USER",
        user_role=UserRole.CITIZEN.value,
        user_id=user_id,
        ip_address=request.client.host if request.client else None,
        details={"email": req.email, "district": req.district}
    )

    return {
        "message": "Citizen registration successful. Please verify using OTP.",
        "user_id": user_id,
        "email": req.email,
        **({"demo_otp_code": otp} if settings.APP_ENV != "production" else {})
    }


@app.post("/api/auth/register-official", response_model=Dict[str, Any])
async def register_official(req: RegisterOfficialRequest, request: Request):
    """
    Register a Government Official account.
    CRITICAL SECURITY RULE:
    The registration flow does NOT automatically grant official privileges merely because
    a user enters a government ID!
    Status is set to 'pending_verification' and requires administrative approval.
    """
    require_registration_delivery()
    existing = db.get_profile_by_email(req.email)
    if existing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="An account with this email already exists."
        )

    user_id = str(uuid.uuid4())
    now_str = datetime.now(timezone.utc).isoformat()
    profile = {
        "id": user_id,
        "email": req.email.lower(),
        "hashed_password": hash_password(req.password),
        "full_name": req.full_name,
        "phone": req.phone,
        "role": UserRole.OFFICIAL.value,
        "department": req.department,
        "district": req.district,
        "gov_employee_id": req.gov_employee_id,
        "designation": req.designation,
        "status": UserStatus.PENDING_VERIFICATION.value,  # MANDATORY PENDING STATE
        "is_otp_verified": 0,
        "created_at": now_str,
        "updated_at": now_str
    }
    db.create_profile(profile)

    otp, otp_hash, expires_at = generate_otp()
    db.save_otp(req.email, otp_hash, expires_at.isoformat(), purpose="registration")

    record_audit(
        action="REGISTER_OFFICIAL_PENDING",
        resource_type="USER",
        user_role=UserRole.OFFICIAL.value,
        user_id=user_id,
        ip_address=request.client.host if request.client else None,
        details={
            "email": req.email,
            "department": req.department,
            "gov_id": req.gov_employee_id,
            "status": "pending_verification"
        }
    )

    return {
        "message": "Official account submitted. Status is pending administrative verification. An administrator must verify your credentials before privileged official access is granted.",
        "user_id": user_id,
        "email": req.email,
        "status": UserStatus.PENDING_VERIFICATION.value,
        **({"demo_otp_code": otp} if settings.APP_ENV != "production" else {})
    }


@app.post("/api/auth/verify-otp")
async def verify_otp(req: OTPVerifyRequest):
    """Verify OTP code for an account."""
    is_valid = db.verify_otp_entry(req.email, req.otp, req.purpose)
    if not is_valid:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired OTP code."
        )
    return {"message": "OTP verification successful. Account verified."}


@app.post("/api/auth/login", response_model=AuthTokenResponse)
async def login(req: LoginRequest, request: Request):
    """Authenticate citizen, official, or admin and issue JWT token."""
    profile = db.get_profile_by_email(req.email)
    if not profile or (not settings.demo_enabled and profile["email"].casefold() in DEMO_EMAILS):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password."
        )

    if not verify_password(req.password, profile["hashed_password"]):
        record_audit(
            action="LOGIN_FAILED",
            resource_type="USER",
            user_role=profile["role"],
            user_id=profile["id"],
            ip_address=request.client.host if request.client else None,
            status="FAILED",
            details={"email": req.email}
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password."
        )

    if not settings.demo_enabled and not profile["is_otp_verified"]:
        raise HTTPException(403, "Account verification is required before sign-in.")

    token = create_access_token(
        user_id=profile["id"],
        email=profile["email"],
        role=UserRole(profile["role"]),
        status=UserStatus(profile["status"]),
        department=profile.get("department"),
        district=profile.get("district")
    )

    record_audit(
        action="LOGIN_SUCCESS",
        resource_type="USER",
        user_role=profile["role"],
        user_id=profile["id"],
        ip_address=request.client.host if request.client else None,
        details={"status": profile["status"]}
    )

    return AuthTokenResponse(
        access_token=token,
        token_type="bearer",
        user_id=profile["id"],
        email=profile["email"],
        full_name=profile["full_name"],
        role=UserRole(profile["role"]),
        status=UserStatus(profile["status"]),
        department=profile.get("department"),
        district=profile.get("district")
    )


@app.get("/api/auth/me", response_model=UserProfileResponse)
async def get_my_profile(current_user: Dict[str, Any] = Depends(get_current_user)):
    """Fetch profile of currently authenticated user."""
    profile = db.get_profile_by_id(current_user["sub"])
    if not profile:
        raise HTTPException(status_code=404, detail="User profile not found.")
    
    return UserProfileResponse(
        id=profile["id"],
        email=profile["email"],
        full_name=profile["full_name"],
        phone=profile.get("phone"),
        role=UserRole(profile["role"]),
        department=profile.get("department"),
        district=profile.get("district"),
        gov_employee_id=profile.get("gov_employee_id"),
        designation=profile.get("designation"),
        status=UserStatus(profile["status"]),
        is_otp_verified=bool(profile.get("is_otp_verified"))
    )


# --- ADMIN: OFFICIAL VERIFICATION QUEUE ---

@app.get("/api/admin/pending-officials")
async def list_pending_officials(current_user: Dict[str, Any] = Depends(get_current_user)):
    """Admin-only endpoint: List pending official accounts requiring verification."""
    await require_role(current_user, [UserRole.ADMIN.value])
    return db.list_pending_officials()


@app.post("/api/admin/verify-official")
async def verify_official_account(
    req: OfficialVerificationRequest,
    request: Request,
    current_user: Dict[str, Any] = Depends(get_current_user)
):
    """
    Admin-only endpoint: Approve or reject a pending government official account.
    """
    await require_role(current_user, [UserRole.ADMIN.value])

    target = db.get_profile_by_id(req.user_id)
    if not target:
        raise HTTPException(status_code=404, detail="Official profile not found.")

    new_status = UserStatus.ACTIVE.value if req.decision.lower() == "approve" else UserStatus.REJECTED.value
    success = db.update_profile_status(req.user_id, new_status)
    if not success:
        raise HTTPException(status_code=500, detail="Failed to update official status.")

    record_audit(
        action=f"OFFICIAL_{req.decision.upper()}",
        resource_type="USER",
        user_role=current_user["role"],
        user_id=current_user["sub"],
        resource_id=req.user_id,
        ip_address=request.client.host if request.client else None,
        details={
            "target_email": target["email"],
            "target_gov_id": target.get("gov_employee_id"),
            "decision": req.decision,
            "reason": req.rejection_reason
        }
    )

    return {
        "message": f"Official account '{target['email']}' has been {req.decision}d successfully.",
        "user_id": req.user_id,
        "new_status": new_status
    }


# --- RAG CHATBOT ENDPOINT ---

@app.post("/api/rag/query", response_model=RAGQueryResponse)
async def query_rag(
    req: RAGQueryRequest,
    user: Optional[Dict[str, Any]] = Depends(get_current_user_optional)
):
    """
    Role-Aware RAG Chatbot:
    1. Validates user & active role.
    2. Performs Telangana Scope check.
    3. Executes permission-aware vector search on Supabase pgvector / local vector DB.
    4. Invokes Hugging Face LLM.
    5. Returns structured answer with source citations, URLs, helplines & location data.
    """
    result = await rag_orchestrator.aprocess_query(req, user)
    session_id = req.session_id or str(uuid.uuid4())
    now_str = datetime.now(timezone.utc).isoformat()
    db.ensure_chat_session(
        session_id=session_id,
        user_id=user.get("sub") if user else None,
        title="HYBO Transportation/Civic Assistance",
    )
    db.save_chat_message({
        "message_id": str(uuid.uuid4()),
        "session_id": session_id,
        "sender": "user",
        "content": req.query,
        "language": req.language,
        "original_language": req.language,
        "sources_json": "[]",
        "is_telangana_scope": result.is_telangana_scope,
        "response_type": "user_query",
        "created_at": now_str,
    })
    db.save_chat_message({
        "message_id": str(uuid.uuid4()),
        "session_id": session_id,
        "sender": "assistant",
        "content": result.answer,
        "language": result.language,
        "original_language": result.language,
        "sources_json": __import__("json").dumps([source.model_dump() for source in result.sources]),
        "is_telangana_scope": result.is_telangana_scope,
        "response_type": result.response_type,
        "created_at": datetime.now(timezone.utc).isoformat(),
    })
    response = result.model_dump()
    response["session_id"] = session_id
    return response


# --- ORIGIN / DATA MANAGEMENT (DOCUMENT INGESTION) ---

@app.post("/api/documents/upload")
async def upload_and_ingest_document(
    file: UploadFile = File(...),
    department: str = Form("General Administration"),
    district: str = Form("All Telangana"),
    category: str = Form("Citizen Service"),
    source: str = Form("Government of Telangana"),
    source_url: Optional[str] = Form(None),
    access_level: DocAccessLevel = Form(DocAccessLevel.PUBLIC),
    required_role: UserRole = Form(UserRole.CITIZEN),
    request: Request = None,
    current_user: Dict[str, Any] = Depends(get_current_user)
):
    """
    Origin / Data Management Pipeline:
    Upload -> Validate -> Supabase Storage -> Extract -> Normalize -> Chunk -> Attach Metadata -> Hugging Face Embeddings -> pgvector -> Index.
    """
    # Only ADMIN or verified OFFICIAL can upload documents
    await require_role(current_user, [UserRole.ADMIN.value, UserRole.OFFICIAL.value])

    # If official, can only upload for their assigned department
    if current_user["role"] == UserRole.OFFICIAL.value:
        if current_user.get("department") and department != current_user["department"]:
            department = current_user["department"]

    result = await ingestion_engine.ingest_uploaded_file(
        file=file,
        department=department,
        district=district,
        category=category,
        source=source,
        source_url=source_url,
        access_level=access_level,
        required_role=required_role,
        uploaded_by_user_id=current_user["sub"]
    )

    record_audit(
        action="DOCUMENT_UPLOAD_INGEST",
        resource_type="DOCUMENT",
        user_role=current_user["role"],
        user_id=current_user["sub"],
        resource_id=result.get("document_id"),
        ip_address=request.client.host if request and request.client else None,
        details={
            "filename": file.filename,
            "department": department,
            "access_level": access_level.value,
            "chunks_count": result.get("chunks_count", 0)
        }
    )

    return result


@app.get("/api/documents/list")
async def list_documents(user: Optional[Dict[str, Any]] = Depends(get_current_user_optional)):
    """List documents filtered strictly by authenticated user's role and department."""
    user_role = user.get("role", "CITIZEN") if user else "CITIZEN"
    user_status = user.get("status", "active") if user else "active"
    user_dept = user.get("department") if user else None

    # Pending official downgraded to Citizen
    if user_role == UserRole.OFFICIAL.value and user_status == UserStatus.PENDING_VERIFICATION.value:
        user_role = UserRole.CITIZEN.value

    return db.list_documents(user_role=user_role, user_dept=user_dept)


@app.delete("/api/documents/{doc_id}")
async def delete_document(
    doc_id: str,
    request: Request,
    current_user: Dict[str, Any] = Depends(get_current_user)
):
    """Admin-only document deletion."""
    await require_role(current_user, [UserRole.ADMIN.value])
    success = db.delete_document(doc_id)
    if not success:
        raise HTTPException(status_code=404, detail="Document not found.")

    record_audit(
        action="DOCUMENT_DELETE",
        resource_type="DOCUMENT",
        user_role=current_user["role"],
        user_id=current_user["sub"],
        resource_id=doc_id,
        ip_address=request.client.host if request.client else None
    )

    return {"message": "Document and associated vector chunks deleted successfully."}


# --- AUDIT LOGS ---

@app.get("/api/admin/audit-logs", response_model=List[Dict[str, Any]])
async def get_audit_trail(
    limit: int = 50,
    current_user: Dict[str, Any] = Depends(get_current_user)
):
    """View system audit logs (ADMIN sees all; verified OFFICIAL sees only own/departmental events)."""
    await require_role(current_user, [UserRole.ADMIN.value, UserRole.OFFICIAL.value])
    logs = db.get_audit_logs(limit=max(limit, 100) if current_user["role"] == UserRole.OFFICIAL.value else limit)
    if current_user["role"] == UserRole.ADMIN.value:
        return logs[:limit]

    dept = current_user.get("department")
    uid = current_user.get("sub")
    scoped = [
        entry for entry in logs
        if entry.get("user_id") == uid
        or (
            dept
            and entry.get("resource_type") in {"ADVISORY", "DOCUMENT", "DEPARTMENT_OPS", "MCP_TOOL"}
            and entry.get("details", {}).get("department") == dept
        )
    ]
    return scoped[:limit]


# --- DEPARTMENT OFFICIAL OPERATIONS (PII-SAFE TRIAGE, HITL ADVISORIES & SIMULATOR) ---

class AdvisoryDraftRequest(BaseModel):
    district: Optional[str] = Field(None, max_length=100)
    focus: str = Field(default="operational_triage", max_length=200)
    scenario_type: Optional[str] = Field(None, max_length=100)
    department: Optional[str] = Field(None, max_length=200)


class AdvisoryDecisionRequest(BaseModel):
    decision: str = Field(..., description="'approve' or 'reject'")
    expected_version: Optional[int] = Field(None, ge=1)
    title: Optional[str] = Field(None, max_length=160)
    advisory_text: Optional[str] = Field(None, max_length=1800)
    decision_note: Optional[str] = Field(None, max_length=500)


class ScenarioSimulationRequest(BaseModel):
    scenario_type: str = Field(..., min_length=1, max_length=100)
    district: Optional[str] = Field(None, max_length=100)
    department: Optional[str] = Field(None, max_length=200)


@app.get("/api/official/triage")
async def official_department_triage(
    district: Optional[str] = None,
    department: Optional[str] = None,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """PII-redacted, hazard-first departmental triage dashboard."""
    await require_role(current_user, [UserRole.ADMIN.value, UserRole.OFFICIAL.value])
    return get_department_triage(current_user, district=district, requested_department=department)


@app.get("/api/official/advisories")
async def official_list_advisories(
    status_filter: Optional[str] = None,
    department: Optional[str] = None,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """List HITL advisory drafts & decisions scoped to the verified official's department & district."""
    await require_role(current_user, [UserRole.ADMIN.value, UserRole.OFFICIAL.value])
    return list_department_advisories(current_user, status_filter=status_filter, requested_department=department)


@app.post("/api/official/advisories/draft", status_code=201)
async def official_create_advisory_draft(
    req: AdvisoryDraftRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Generate a grounded operational advisory draft in pending_approval state (never auto-published)."""
    await require_role(current_user, [UserRole.ADMIN.value, UserRole.OFFICIAL.value])
    return create_advisory_draft(
        current_user,
        district=req.district,
        focus=req.focus,
        scenario_type=req.scenario_type,
        requested_department=req.department,
    )


@app.post("/api/official/advisories/{advisory_id}/decide")
async def official_decide_advisory(
    advisory_id: str,
    req: AdvisoryDecisionRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Human-in-the-loop approval or rejection of a departmental advisory draft."""
    await require_role(current_user, [UserRole.ADMIN.value, UserRole.OFFICIAL.value])
    return decide_advisory(
        current_user,
        advisory_id=advisory_id,
        decision=req.decision,
        expected_version=req.expected_version,
        advisory_text=req.advisory_text,
        title=req.title,
        decision_note=req.decision_note,
    )


@app.post("/api/official/simulate")
async def official_simulate_scenario(
    req: ScenarioSimulationRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Run a department-scoped What-If stress/monsoon scenario simulation."""
    await require_role(current_user, [UserRole.ADMIN.value, UserRole.OFFICIAL.value])
    return simulate_department_scenario(
        current_user,
        scenario_type=req.scenario_type,
        district=req.district,
        requested_department=req.department,
    )


@app.get("/api/advisories/public")
async def get_public_advisories(district: Optional[str] = None, limit: int = 10):
    """Return ONLY human-approved public department advisories for the Citizen & City Portal."""
    return list_public_advisories(district=district, limit=limit)


# --- TELANGANA CIVIC DATA ---

@app.get("/api/districts")
async def get_districts():
    """Returns list of all 33 Telangana districts with complete administrative metadata and helplines."""
    return db.list_districts()


@app.get("/api/districts/{ident}")
async def get_district_detail(ident: str):
    """Returns detailed administrative profile of a specific district by name, slug, or ID."""
    district = db.get_district_by_name_or_id(ident)
    if not district:
        raise HTTPException(status_code=404, detail=f"Telangana district '{ident}' not found.")
    return district


@app.get("/api/departments")
async def get_departments():
    """Returns list of major Telangana government departments, portals, and emergency contacts."""
    return db.list_departments()


@app.get("/api/transport/rto-codes")
async def get_transport_rto_codes(district: Optional[str] = None):
    """Returns Telangana Transport Department (RTA) TG series district codes (TG-01 to TG-38)."""
    return db.list_rto_offices(district=district)


@app.get("/api/transport/overview")
async def get_transport_overview():
    """Returns comprehensive Telangana Transportation Department & Mobility overview."""
    all_depts = db.list_departments()
    transport_codes = {"TRANSPORT", "TGSRTC", "HMRL"}
    agencies = [d for d in all_depts if d.get("code") in transport_codes]
    rto_offices = db.list_rto_offices()
    return {
        "department": "Telangana Transport, Roads & Public Transit",
        "agencies": agencies,
        "rto_codes_count": len(rto_offices),
        "rto_offices": rto_offices,
        "helplines": {
            "transport_rta": "040-23370081",
            "transport_rta_alt": ["040-23370083", "040-23370084"],
            "tgsrtc": "040-69440000",
            "hmrl_metro": "040-23332555"
        },
        "key_services": [
            {
                "id": "rta_dl_ll",
                "agency": "TRANSPORT",
                "title": "Driving Licence & Learner's Licence (Sarathi)",
                "description": "Book LL/DL slots, renew driving licences, update address, or apply for an International Driving Permit.",
                "portal_url": "https://sarathi.parivahan.gov.in",
                "helpline": "040-23370081"
            },
            {
                "id": "rta_vehicle_rc",
                "agency": "TRANSPORT",
                "title": "TG Vehicle Registration, Tax & Fitness (RTA)",
                "description": "Manage TG-series vehicle registration, ownership transfer, hypothecation, road tax, fitness certificates, and fancy numbers.",
                "portal_url": "https://transport.telangana.gov.in",
                "helpline": "040-23370081"
            },
            {
                "id": "tgsrtc_transit",
                "agency": "TGSRTC",
                "title": "TGSRTC Buses, Mahalakshmi & Airport Pushpak",
                "description": "Intercity reservations, Mahalakshmi free bus travel for domicile women in Palle Velugu & Express buses, T-24 & student passes.",
                "portal_url": "https://www.tgsrtc.telangana.gov.in",
                "helpline": "040-69440000"
            },
            {
                "id": "hmrl_metro",
                "agency": "HMRL",
                "title": "Hyderabad Metro Rail (Red, Green & Blue Corridors)",
                "description": "3-corridor 69 km urban metro network across 57 stations (Miyapur–LB Nagar, JBS–MGBS, Nagole–Raidurg).",
                "portal_url": "https://www.ltmetro.com",
                "helpline": "040-23332555"
            }
        ]
    }

class MCPToolCallRequest(BaseModel):
    tool_name: str = Field(..., min_length=1, max_length=100)
    arguments: Dict[str, Any] = Field(default_factory=dict)


@app.get("/api/mcp/tools")
async def list_mcp_tools(user: Optional[Dict[str, Any]] = Depends(get_current_user_optional)):
    """Return role-authorized MCP tools and JSON schemas for the active caller."""
    sec_ctx = resolve_security_context(user)
    tools = await mcp_gateway.list_authorized_tools(user)
    return {
        "effective_role": sec_ctx["effective_role"],
        "tools_count": len(tools),
        "tools": tools,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


@app.post("/api/mcp/call")
async def execute_mcp_tool(
    req: MCPToolCallRequest,
    user: Optional[Dict[str, Any]] = Depends(get_current_user_optional),
):
    """Execute a registered MCP tool strictly through the backend zero-trust policy gateway."""
    result = await mcp_gateway.call_tool(req.tool_name, req.arguments, user=user)
    if result["status"] == "unknown_tool":
        raise HTTPException(status_code=404, detail=result["error"])
    if result["status"] == "permission_denied":
        raise HTTPException(status_code=403, detail=result["error"])
    if result["status"] == "invalid_arguments":
        raise HTTPException(status_code=422, detail=result["error"])
    return result


@app.get("/api/transport/tools")
async def get_transport_tools(current_user: Dict[str, Any] = Depends(get_current_user_optional)):
            """Return registered transportation tool capabilities and provider status."""
            return {"tools": transport_tools.list_tools(), "timestamp": datetime.now(timezone.utc).isoformat()}


@app.get("/api/transport/map")
async def get_transport_map():
            return transport_tools.get_transport_map()


@app.get("/api/transport/fuel-prices")
async def get_fuel_prices(location: str = "Hyderabad"):
            return transport_tools.get_fuel_prices(location)


@app.get("/api/transport/fuel-stations")
async def get_fuel_stations(latitude: float, longitude: float, radius_m: int = 5000):
            if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
                raise HTTPException(status_code=422, detail="Invalid latitude or longitude.")
            if not 100 <= radius_m <= 5000:
                raise HTTPException(status_code=422, detail="radius_m must be between 100 and 5000.")
            return transport_tools.get_nearby_fuel_stations(latitude, longitude, radius_m)


@app.get("/api/transport/ev-charging")
async def get_ev_stations(latitude: float, longitude: float, radius_m: int = 5000):
            if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
                raise HTTPException(status_code=422, detail="Invalid latitude or longitude.")
            if not 100 <= radius_m <= 5000:
                raise HTTPException(status_code=422, detail="radius_m must be between 100 and 5000.")
            return transport_tools.get_ev_charging_stations(latitude, longitude, radius_m)


@app.get("/api/twin/overview")
async def get_twin_overview(
    latitude: float = 17.3850,
    longitude: float = 78.4867,
    district: str = "Hyderabad",
    domain: str = "all",
):
    """Unified Urban Digital Twin telemetry across environment, water, power, transport, and civic pulse."""
    if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
        raise HTTPException(status_code=422, detail="Invalid latitude or longitude.")
    if domain not in {"all", "water", "power", "environment", "transport", "civic_hotspots"}:
        raise HTTPException(status_code=422, detail="Invalid twin domain.")
    return twin_engine.get_overview(
        latitude=latitude,
        longitude=longitude,
        district=district,
        domain=domain,
    )


@app.get("/api/twin/environment")
async def get_twin_environment(latitude: float = 17.3850, longitude: float = 78.4867):
    if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
        raise HTTPException(status_code=422, detail="Invalid latitude or longitude.")
    return twin_engine.get_environment_telemetry(latitude=latitude, longitude=longitude)


@app.get("/api/twin/civic-hotspots")
async def get_twin_civic_hotspots(
    district: Optional[str] = None,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Role- and department-protected anonymized CivicConnect hotspot counts."""
    await require_role(current_user, [UserRole.ADMIN.value, UserRole.OFFICIAL.value])
    if current_user["role"] == UserRole.OFFICIAL.value:
        policy = get_department_policy(current_user.get("department"))
        if not policy:
            raise HTTPException(status_code=403, detail="Official department has no configured hotspot scope.")
        return twin_engine.get_civic_hotspots(
            district=district,
            allowed_categories=policy.civic_categories,
            allowed_districts=policy.allowed_districts,
        )
    return twin_engine.get_civic_hotspots(district=district)


@app.get("/api/transport/bus")
async def get_bus_information():
            return transport_tools.get_bus_information()


@app.get("/api/transport/metro")
async def get_metro_information():
            return transport_tools.get_metro_information()


@app.post("/api/transport/route")
async def get_transport_route(
            origin_latitude: float,
            origin_longitude: float,
            destination_latitude: float,
            destination_longitude: float,
):
            return await transport_tools.get_route_distance_and_duration(
                origin_latitude,
                origin_longitude,
                destination_latitude,
                destination_longitude,
            )


@app.get("/api/portals/directory")
async def get_portal_directory():
    """
    Returns verified Telangana Government Portal Directory.
    Sourced strictly from the existing state databases (never fabricated).
    """
    departments = db.list_departments()
    districts = db.list_districts()
    return {
        "title": "Telangana State Government Portal Directory",
        "official_state_portal": "https://www.telangana.gov.in",
        "departments_count": len(departments),
        "districts_count": len(districts),
        "departments": departments,
        "district_portals": [
            {
                "district_id": d.get("district_id"),
                "name": d.get("name"),
                "headquarters": d.get("headquarters"),
                "portal_url": d.get("portal_url"),
                "helpline_number": d.get("helpline_number"),
                "collector_name": d.get("collector_name"),
                "collector_email": d.get("collector_email"),
                "collector_phone": d.get("collector_phone"),
                "additional_collector_name": d.get("additional_collector_name"),
                "additional_collector_desig": d.get("additional_collector_desig"),
                "police_chief_name": d.get("police_chief_name"),
                "police_chief_desig": d.get("police_chief_desig")
            }
            for d in districts
        ]
    }


# --- MULTILINGUAL TRANSLATION (CANONICAL STORAGE & CACHING) ---

@app.post("/api/chat/translate")
async def translate_chat_text(req: TranslateMessageRequest):
    """
    Translates individual message content preserving entities and caching translation.
    """
    translated = translator.translate_text(
        text=req.text,
        target_lang=req.target_language,
        source_lang=req.source_language,
        message_id=req.message_id
    )
    return {
        "original_text": req.text,
        "translated_text": translated,
        "target_language": req.target_language,
        "message_id": req.message_id
    }


@app.post("/api/chat/translate-conversation")
async def translate_conversation(req: TranslateConversationRequest):
    """
    Translates entire visible conversation when user switches language in chatbot UI.
    Preserves canonical original content and loads or stores translations in cache.
    """
    results = []
    for msg in req.messages:
        text_to_translate = msg.original_content or msg.content
        source_lang = msg.original_language or "en"
        
        translated_text = translator.translate_text(
            text=text_to_translate,
            target_lang=req.target_language,
            source_lang=source_lang,
            message_id=msg.id
        )
        results.append({
            "id": msg.id,
            "role": msg.role,
            "content": translated_text,
            "original_content": text_to_translate,
            "original_language": source_lang,
            "language": req.target_language
        })

    return {
        "target_language": req.target_language,
        "translated_messages": results
    }


# --- FRONTEND STATIC MOUNTING (ZERO VERCEL) ---

STATIC_DIR = BASE_DIR / "static"
STATIC_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
@app.get("/district/{slug}")
async def serve_index(slug: Optional[str] = None):
    """Serve modern single-page civic application with deep-link district routing."""
    index_file = STATIC_DIR / "index.html"
    if index_file.exists():
        return FileResponse(str(index_file))
    return {"message": "HYBO-CityInsideOut API is online. Static frontend not yet compiled."}

