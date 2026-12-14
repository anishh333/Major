"""
HYBO-CityInsideOut: Department Operations, PII-Safe Triage, HITL Advisories & What-If Simulator
Enforces strict departmental + territorial RBAC, anti-prompt-injection triage
(no raw citizen text/PII), and human-in-the-loop approval before publication.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

from app.audit import record_audit
from app.config import settings
from app.database import db
from app.departments_policy import (
    DEPARTMENT_POLICIES,
    DepartmentPolicy,
    get_department_policy,
    is_district_authorized,
)
from app.embeddings import embedding_engine
from app.llm import hf_llm
from app.models import UserRole, UserStatus
from app.twin import DISTRICT_CENTROIDS, twin_engine


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _resolve_active_official_context(
    user: Optional[Dict[str, Any]],
    requested_department: Optional[str] = None,
) -> Dict[str, Any]:
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required.")

    user_id = user.get("sub") or user.get("id")
    profile = db.get_profile_by_id(user_id) if user_id else None
    role = (profile or user).get("role", UserRole.CITIZEN.value)
    status = (profile or user).get("status", UserStatus.ACTIVE.value)
    dept = (profile or user).get("department")
    assigned_district = (profile or user).get("district")

    if role == UserRole.OFFICIAL.value and status != UserStatus.ACTIVE.value:
        raise HTTPException(
            status_code=403,
            detail="Official account is pending verification or inactive.",
        )
    if role not in (UserRole.OFFICIAL.value, UserRole.ADMIN.value):
        raise HTTPException(
            status_code=403,
            detail="Verified Government Official or Admin role required.",
        )

    effective_dept = dept
    if role == UserRole.ADMIN.value and requested_department:
        effective_dept = requested_department
    elif role == UserRole.OFFICIAL.value and requested_department and requested_department != dept:
        raise HTTPException(
            status_code=403,
            detail=f"Cross-department access denied. Account is scoped to '{dept}'.",
        )

    policy = get_department_policy(effective_dept)
    if not policy and role == UserRole.ADMIN.value:
        policy = DEPARTMENT_POLICIES["Southern Power Distribution Company of Telangana"]
        effective_dept = policy.name
    elif not policy:
        raise HTTPException(
            status_code=403,
            detail=f"Department '{effective_dept or 'Unassigned'}' is not enabled for operational triage.",
        )

    return {
        "user_id": user_id,
        "role": role,
        "department": policy.name,
        "policy": policy,
        "assigned_district": assigned_district,
    }


def get_department_triage(
    user: Optional[Dict[str, Any]],
    district: Optional[str] = None,
    requested_department: Optional[str] = None,
) -> Dict[str, Any]:
    ctx = _resolve_active_official_context(user, requested_department=requested_department)
    policy: DepartmentPolicy = ctx["policy"]
    target_district = (district or ctx["assigned_district"] or "Hyderabad").strip()

    allowed, reason = is_district_authorized(
        ctx["role"], ctx["department"], ctx["assigned_district"], target_district
    )
    if not allowed:
        record_audit(
            action="DEPARTMENT_TRIAGE_DENIED",
            resource_type="DEPARTMENT_OPS",
            user_role=ctx["role"],
            user_id=ctx["user_id"],
            status="DENIED",
            details={"department": ctx["department"], "requested_district": target_district, "reason": reason},
        )
        raise HTTPException(status_code=403, detail=reason)

    # Query ONLY structured JSON columns (never description, locality, or owner_profile_id!)
    with db.get_connection() as conn:
        rows = conn.execute(
            """
            SELECT district_context, city,
                   water_json, electricity_json, roads_json,
                   streetlights_json, garbage_json, drainage_json,
                   updated_at
            FROM civicconnect_complaints
            """
        ).fetchall()

    issue_breakdown: Dict[str, int] = {}
    hazard_clusters: Dict[str, int] = {}
    priority_hazards_count = 0
    total_reports = 0

    for row in rows:
        row_dist = (row["district_context"] or row["city"] or "Hyderabad").strip() or "Hyderabad"
        if row_dist.lower() != target_district.lower():
            continue

        for cat in policy.civic_categories:
            raw_json = row[f"{cat}_json"]
            if not raw_json:
                continue
            try:
                details = json.loads(raw_json)
            except ValueError:
                continue
            if not isinstance(details, dict):
                continue

            # Department-specific sub-scoping for shared domains
            if cat == "drainage":
                asset_type = details.get("asset_type", "unknown")
                if policy.code == "HMWSSB" and asset_type not in ("public_sewer", "unclear", "unknown"):
                    continue
                if policy.code == "GHMC" and asset_type == "public_sewer":
                    continue
            if cat == "streetlights" and policy.code == "TSSPDCL":
                # Electricity utility sees electrical/damaged fixture safety issues only
                if details.get("issue_type") != "damaged_fixture":
                    continue

            total_reports += 1
            issue_type = str(details.get("issue_type") or "unspecified")
            key = f"{cat}:{issue_type}"
            issue_breakdown[key] = issue_breakdown.get(key, 0) + 1

            is_hazard = bool(details.get("immediate_hazard") or details.get("immediate_danger"))
            if is_hazard:
                priority_hazards_count += 1
                hazard_clusters[key] = hazard_clusters.get(key, 0) + 1

    lat, lon = DISTRICT_CENTROIDS.get(target_district, (17.3850, 78.4867))
    env = twin_engine.get_environment_telemetry(lat, lon)
    domain_state = {}
    if "power" in policy.twin_domains:
        domain_state["power"] = twin_engine.get_power_twin_state()
    if "water" in policy.twin_domains:
        domain_state["water"] = twin_engine.get_water_twin_state()

    dept_docs = [
        {
            "filename": d.get("filename"),
            "category": d.get("category"),
            "access_level": d.get("access_level"),
            "version": d.get("version", "1.0"),
            "uploaded_at": d.get("uploaded_at"),
        }
        for d in db.list_documents(user_role=ctx["role"], user_dept=ctx["department"])
        if d.get("department") == ctx["department"]
    ]

    return {
        "status": "ok",
        "department": ctx["department"],
        "department_code": policy.code,
        "district": target_district,
        "role": ctx["role"],
        "helpline": policy.helpline,
        "sla_guidance": policy.sla_guidance,
        "privacy_guardrail": (
            "PII-Redacted Operational View: Citizen text, phone numbers, "
            "and street addresses are excluded to prevent PII exposure and indirect prompt injection."
        ),
        "total_relevant_reports": total_reports,
        "priority_hazards_count": priority_hazards_count,
        "priority_hazards": [
            {"issue": k, "count": v, "severity": "critical"}
            for k, v in sorted(hazard_clusters.items(), key=lambda x: x[1], reverse=True)
        ],
        "issue_breakdown": issue_breakdown,
        "environment": env,
        "infrastructure": domain_state,
        "allowed_scenarios": list(policy.allowed_scenarios),
        "department_sops": dept_docs,
        "retrieved_at": _utc_now(),
    }


def create_advisory_draft(
    user: Optional[Dict[str, Any]],
    district: Optional[str] = None,
    focus: str = "operational_triage",
    scenario_type: Optional[str] = None,
    requested_department: Optional[str] = None,
) -> Dict[str, Any]:
    triage = get_department_triage(
        user,
        district=district,
        requested_department=requested_department,
    )
    ctx = _resolve_active_official_context(user, requested_department=requested_department)
    policy: DepartmentPolicy = ctx["policy"]

    scenario_summary = None
    if scenario_type:
        sim = simulate_department_scenario(
            user,
            scenario_type=scenario_type,
            district=triage["district"],
            requested_department=requested_department,
        )
        scenario_summary = sim["impact_summary"]

    sop_query = f"{policy.code} {policy.name} {focus} {triage['district']} SOP SLA"
    q_vec = embedding_engine.get_embedding(sop_query)
    sop_chunks = db.search_similar_chunks(
        query_vector=q_vec,
        user_role=ctx["role"],
        user_department=ctx["department"],
        top_k=3,
        threshold=settings.SIMILARITY_THRESHOLD,
    )
    dept_chunks = [
        c for c in sop_chunks
        if c.get("metadata", {}).get("department") == ctx["department"]
    ] or sop_chunks

    sop_snippets = [c.get("chunk_content", "") for c in dept_chunks]
    sop_citations = sorted({c.get("metadata", {}).get("filename", "Official SOP") for c in dept_chunks})

    drafted = hf_llm.draft_official_advisory(
        department_name=policy.name,
        department_code=policy.code,
        district=triage["district"],
        helpline=policy.helpline,
        sla_guidance=policy.sla_guidance,
        triage_summary={
            "total_relevant_reports": triage["total_relevant_reports"],
            "priority_hazards_count": triage["priority_hazards_count"],
            "issue_breakdown": triage["issue_breakdown"],
        },
        weather_summary={
            "temperature_c": triage["environment"].get("temperature_c"),
            "precipitation_mm": triage["environment"].get("precipitation_mm"),
            "wind_kmh": triage["environment"].get("wind_kmh"),
            "monsoon_alert": triage["environment"].get("monsoon_alert"),
        },
        sop_snippets=sop_snippets,
        focus=focus,
        scenario_summary=scenario_summary,
    )

    advisory_id = str(uuid.uuid4())
    now_str = _utc_now()
    row = {
        "id": advisory_id,
        "department": policy.name,
        "district": triage["district"],
        "category": policy.civic_categories[0],
        "title": drafted["title"],
        "advisory_text": drafted["advisory_text"],
        "sop_citations_json": json.dumps(sop_citations),
        "severity": drafted["severity"],
        "status": "pending_approval",  # HITL invariant: AI never auto-publishes
        "version": 1,
        "created_by": ctx["user_id"],
        "reviewed_by": None,
        "decision_note": None,
        "created_at": now_str,
        "updated_at": now_str,
        "published_at": None,
    }
    with db.get_connection() as conn:
        conn.execute(
            """
            INSERT INTO official_advisories (
                id, department, district, category, title, advisory_text,
                sop_citations_json, severity, status, version, created_by,
                reviewed_by, decision_note, created_at, updated_at, published_at
            ) VALUES (
                :id, :department, :district, :category, :title, :advisory_text,
                :sop_citations_json, :severity, :status, :version, :created_by,
                :reviewed_by, :decision_note, :created_at, :updated_at, :published_at
            )
            """,
            row,
        )
        conn.commit()

    record_audit(
        action="ADVISORY_DRAFT_CREATED",
        resource_type="ADVISORY",
        user_role=ctx["role"],
        user_id=ctx["user_id"],
        resource_id=advisory_id,
        details={
            "department": policy.name,
            "district": triage["district"],
            "severity": drafted["severity"],
            "status": "pending_approval",
        },
    )
    return _unpack_advisory(row)


def _unpack_advisory(row: Any) -> Dict[str, Any]:
    item = dict(row)
    raw_cites = item.pop("sop_citations_json", "[]")
    try:
        item["sop_citations"] = json.loads(raw_cites) if raw_cites else []
    except ValueError:
        item["sop_citations"] = []
    return item


def list_department_advisories(
    user: Optional[Dict[str, Any]],
    status_filter: Optional[str] = None,
    requested_department: Optional[str] = None,
) -> List[Dict[str, Any]]:
    ctx = _resolve_active_official_context(user, requested_department=requested_department)
    with db.get_connection() as conn:
        if ctx["role"] == UserRole.ADMIN.value and not requested_department:
            if status_filter:
                rows = conn.execute(
                    "SELECT * FROM official_advisories WHERE status = ? ORDER BY updated_at DESC",
                    (status_filter,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM official_advisories ORDER BY updated_at DESC").fetchall()
        else:
            params: List[Any] = [ctx["department"]]
            sql = "SELECT * FROM official_advisories WHERE department = ?"
            if ctx["role"] == UserRole.OFFICIAL.value and ctx["assigned_district"] and ctx["assigned_district"].lower() not in ("all telangana", "all"):
                sql += " AND lower(district) = lower(?)"
                params.append(ctx["assigned_district"])
            if status_filter:
                sql += " AND status = ?"
                params.append(status_filter)
            sql += " ORDER BY updated_at DESC"
            rows = conn.execute(sql, params).fetchall()
    return [_unpack_advisory(r) for r in rows]


def decide_advisory(
    user: Optional[Dict[str, Any]],
    advisory_id: str,
    decision: str,
    expected_version: Optional[int] = None,
    advisory_text: Optional[str] = None,
    title: Optional[str] = None,
    decision_note: Optional[str] = None,
) -> Dict[str, Any]:
    ctx = _resolve_active_official_context(user)
    clean_decision = decision.strip().lower()
    if clean_decision not in ("approve", "reject"):
        raise HTTPException(status_code=422, detail="decision must be 'approve' or 'reject'.")

    denied_audit: Optional[Dict[str, Any]] = None
    updated_row: Optional[Dict[str, Any]] = None

    with db.get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM official_advisories WHERE id = ?", (advisory_id,)).fetchone()
        if not row:
            conn.rollback()
            raise HTTPException(status_code=404, detail="Advisory draft not found.")

        record = dict(row)
        if ctx["role"] != UserRole.ADMIN.value:
            if record["department"] != ctx["department"]:
                denied_audit = {
                    "action": "ADVISORY_ACCESS_DENIED",
                    "resource_type": "ADVISORY",
                    "user_role": ctx["role"],
                    "user_id": ctx["user_id"],
                    "resource_id": advisory_id,
                    "status": "DENIED",
                    "details": {"reason": "cross_department", "owner_dept": record["department"], "caller_dept": ctx["department"]},
                }
                conn.rollback()
            else:
                allowed, reason = is_district_authorized(
                    ctx["role"], ctx["department"], ctx["assigned_district"], record["district"]
                )
                if not allowed:
                    denied_audit = {
                        "action": "ADVISORY_ACCESS_DENIED",
                        "resource_type": "ADVISORY",
                        "user_role": ctx["role"],
                        "user_id": ctx["user_id"],
                        "resource_id": advisory_id,
                        "status": "DENIED",
                        "details": {"reason": reason},
                    }
                    conn.rollback()

        if denied_audit is None:
            if expected_version is not None and record["version"] != expected_version:
                conn.rollback()
                raise HTTPException(status_code=409, detail="Advisory version changed. Reload and review the latest draft.")

            new_status = "approved" if clean_decision == "approve" else "rejected"
            now_str = _utc_now()
            new_version = record["version"] + 1
            new_title = (title or record["title"]).strip()[:160]
            new_text = (advisory_text or record["advisory_text"]).strip()[:1800]
            published_at = now_str if new_status == "approved" else None

            conn.execute(
                """
                UPDATE official_advisories
                SET title = ?, advisory_text = ?, status = ?, version = ?,
                    reviewed_by = ?, decision_note = ?, updated_at = ?, published_at = ?
                WHERE id = ?
                """,
                (new_title, new_text, new_status, new_version, ctx["user_id"], decision_note, now_str, published_at, advisory_id),
            )
            updated_row = _unpack_advisory(
                conn.execute("SELECT * FROM official_advisories WHERE id = ?", (advisory_id,)).fetchone()
            )
            conn.commit()

    if denied_audit is not None:
        record_audit(**denied_audit)
        raise HTTPException(status_code=403, detail=denied_audit["details"].get("reason", "Advisory access denied."))

    record_audit(
        action=f"ADVISORY_{updated_row['status'].upper()}",
        resource_type="ADVISORY",
        user_role=ctx["role"],
        user_id=ctx["user_id"],
        resource_id=advisory_id,
        details={"department": record["department"], "district": record["district"], "version": updated_row["version"]},
    )
    return updated_row


def list_public_advisories(district: Optional[str] = None, limit: int = 10) -> List[Dict[str, Any]]:
    """Return ONLY human-approved public department advisories (never pending/rejected drafts)."""
    bounded = max(1, min(int(limit), 25))
    with db.get_connection() as conn:
        if district:
            rows = conn.execute(
                """
                SELECT id, department, district, category, title, advisory_text,
                       sop_citations_json, severity, published_at
                FROM official_advisories
                WHERE status = 'approved' AND lower(district) = lower(?)
                ORDER BY published_at DESC LIMIT ?
                """,
                (district.strip(), bounded),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT id, department, district, category, title, advisory_text,
                       sop_citations_json, severity, published_at
                FROM official_advisories
                WHERE status = 'approved'
                ORDER BY published_at DESC LIMIT ?
                """,
                (bounded,),
            ).fetchall()
    return [_unpack_advisory(r) for r in rows]


SCENARIO_PLAYBOOKS: Dict[str, Dict[str, Any]] = {
    "heavy_monsoon_feeder_trip": {
        "label": "Heavy Monsoon & High-Wind 33/11kV Feeder Trip",
        "risk_level": "high",
        "impact_summary": (
            "Simulated 45+ mm/h rain & gusty winds across distribution feeders: "
            "elevated risk of insulator flashovers, fallen overhead conductors, and DTR trips."
        ),
        "recommended_actions": [
            "Prioritize any immediate_hazard (fallen wire/sparking) reports via 1912 isolation crews.",
            "Pre-stage fuse-off teams at high-load substations for 4-hour urban restoral SLA.",
            "Issue a citizen safety advisory on wet-pole/fallen-line avoidance (requires Official HITL approval).",
        ],
    },
    "peak_summer_transformer_load": {
        "label": "Peak Summer Cooling Load & DTR Thermal Stress",
        "risk_level": "high",
        "impact_summary": (
            "Simulated sustained >41°C ambient load: elevated 11kV distribution transformer "
            "oil-temperature stress and evening voltage drop risk."
        ),
        "recommended_actions": [
            "Inspect substations serving dense residential corridors for load balancing.",
            "Stage mobile replacement transformers to meet 24-hour urban DTR replacement SLA.",
            "Monitor voltage complaint clusters in CivicConnect triage.",
        ],
    },
    "substation_fault_cascade": {
        "label": "Substation Breaker Trip & Contingency Rerouting",
        "risk_level": "critical",
        "impact_summary": (
            "Simulated single-substation feeder outage requiring adjacent 33/11kV load transfer."
        ),
        "recommended_actions": [
            "Verify alternate feeder ring availability before switching.",
            "Prepare district outage communication draft for official approval (never auto-publish).",
        ],
    },
    "supply_main_burst": {
        "label": "Trunk Water Main Pressure Drop & Tanker Mobilization",
        "risk_level": "high",
        "impact_summary": (
            "Simulated trunk pipeline isolation requiring 5,000L/10,000L Dial-a-Tanker rerouting."
        ),
        "recommended_actions": [
            "Activate HMWSSB 12-hour tanker dispatch SLA for affected low-pressure zones.",
            "Coordinate emergency sewerage/water leak repair via 155313.",
        ],
    },
    "reservoir_low_level": {
        "label": "Reservoir Storage Drawdown & Supply Scheduling",
        "risk_level": "medium",
        "impact_summary": (
            "Simulated seasonal drawdown across Osmansagar/Himayatsagar requiring alternate-day scheduling."
        ),
        "recommended_actions": [
            "Publish approved supply timing advisory to affected Hyderabad circles.",
        ],
    },
    "urban_flash_flood_50mm": {
        "label": "Urban Flash Flood (50mm+ Rain) & Underpass Dewatering",
        "risk_level": "critical",
        "impact_summary": (
            "Simulated intense urban runoff impacting low-lying underpasses and storm drains."
        ),
        "recommended_actions": [
            "Activate GHMC DREMC-2026 dewatering pump readiness at vulnerable underpasses.",
            "Triage blocked storm drain and waterlogging reports in affected wards.",
        ],
    },
    "drainage_choke_monsoon": {
        "label": "Pre-Monsoon Nala & Catch-Pit Silt Clearance",
        "risk_level": "high",
        "impact_summary": (
            "Simulated storm-drain blockage clusters raising localized street inundation risk."
        ),
        "recommended_actions": [
            "Dispatch municipal sanitation & stormwater desilting teams to top hotspot wards.",
        ],
    },
    "highway_fog_monsoon_diversion": {
        "label": "Highway Visibility / Monsoon Freight Diversion Protocol",
        "risk_level": "high",
        "impact_summary": (
            "Simulated low-visibility corridor alerts requiring RTA border checkpost & speed-governor checks."
        ),
        "recommended_actions": [
            "Enforce 60 kmph school/passenger bus safety audits under RTA-ENF-2026.",
        ],
    },
}


def simulate_department_scenario(
    user: Optional[Dict[str, Any]],
    scenario_type: str,
    district: Optional[str] = None,
    requested_department: Optional[str] = None,
) -> Dict[str, Any]:
    ctx = _resolve_active_official_context(user, requested_department=requested_department)
    policy: DepartmentPolicy = ctx["policy"]
    target_district = (district or ctx["assigned_district"] or "Hyderabad").strip()

    allowed, reason = is_district_authorized(
        ctx["role"], ctx["department"], ctx["assigned_district"], target_district
    )
    if not allowed:
        raise HTTPException(status_code=403, detail=reason)

    if ctx["role"] != UserRole.ADMIN.value and scenario_type not in policy.allowed_scenarios:
        record_audit(
            action="SCENARIO_ACCESS_DENIED",
            resource_type="DEPARTMENT_OPS",
            user_role=ctx["role"],
            user_id=ctx["user_id"],
            status="DENIED",
            details={"department": ctx["department"], "scenario_type": scenario_type},
        )
        raise HTTPException(
            status_code=403,
            detail=f"Scenario '{scenario_type}' is outside {policy.code} departmental scope.",
        )

    playbook = SCENARIO_PLAYBOOKS.get(scenario_type)
    if not playbook:
        raise HTTPException(status_code=422, detail=f"Unknown scenario '{scenario_type}'.")

    triage = get_department_triage(user, district=target_district, requested_department=requested_department)
    affected_nodes = []
    if "power" in policy.twin_domains:
        affected_nodes = [n["name"] for n in triage["infrastructure"].get("power", {}).get("nodes", [])]
    elif "water" in policy.twin_domains:
        affected_nodes = [n["name"] for n in triage["infrastructure"].get("water", {}).get("nodes", [])]

    record_audit(
        action="DEPARTMENT_SCENARIO_SIMULATED",
        resource_type="DEPARTMENT_OPS",
        user_role=ctx["role"],
        user_id=ctx["user_id"],
        details={"department": policy.name, "district": target_district, "scenario_type": scenario_type},
    )

    return {
        "status": "ok",
        "simulation_disclaimer": "What-If Operational Simulation (does not modify live grid or dispatch automatically).",
        "department": policy.name,
        "department_code": policy.code,
        "district": target_district,
        "scenario_type": scenario_type,
        "scenario_label": playbook["label"],
        "risk_level": playbook["risk_level"],
        "impact_summary": playbook["impact_summary"],
        "active_reports_in_district": triage["total_relevant_reports"],
        "priority_hazards_in_district": triage["priority_hazards_count"],
        "affected_twin_nodes": affected_nodes,
        "recommended_actions": playbook["recommended_actions"],
        "sla_reference": policy.sla_guidance,
        "requires_human_approval": True,
        "simulated_at": _utc_now(),
    }
