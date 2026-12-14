"""
HYBO-CityInsideOut: Model Context Protocol (MCP) Server
Provides typed, schema-validated urban governance, RAG, civic routing, and
transportation tools over the official MCP SDK.

Security invariant (Paper Section IV-D / V-C):
This server executes capabilities only; caller authorization, role clearance,
department scoping, and argument policy enforcement happen in app/mcp_gateway.py
before any MCP tool is invoked.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional

from mcp.server.mcpserver import MCPServer

from app.civicconnect_categories import LABELS as CIVIC_LABELS, suggest_category
from app.civicconnect_destinations import VERIFIED_DESTINATIONS
from app.config import settings
from app.database import db
from app.departments_policy import get_department_policy
from app.embeddings import embedding_engine
from app.official_ops import create_advisory_draft, get_department_triage
from app.transport import TRANSPORT_OFFICIAL_SOURCES, transport_tools
from app.twin import twin_engine


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


mcp_server = MCPServer(
    name="HYBO-SmartCityTwinGPT",
    instructions=(
        "Telangana Urban Governance & Citizen Services MCP Server. "
        "All tool outputs include source metadata and freshness labels."
    ),
)


@mcp_server.tool()
def search_government_documents(
    query: str,
    user_role: str = "CITIZEN",
    user_department: Optional[str] = None,
    top_k: int = 5,
) -> Dict[str, Any]:
    """
    Permission-aware semantic retrieval over indexed Telangana government
    records (GOs, circulars, schemes, guidelines, and transport references).
    """
    bounded_k = max(1, min(int(top_k), 10))
    query_vector = embedding_engine.get_embedding(query)
    chunks = db.search_similar_chunks(
        query_vector=query_vector,
        user_role=user_role,
        user_department=user_department,
        top_k=bounded_k,
        threshold=settings.SIMILARITY_THRESHOLD,
    )
    return {
        "status": "ok" if chunks else "no_results",
        "effective_role": user_role,
        "count": len(chunks),
        "chunks": chunks,
        "retrieved_at": _utc_now(),
    }


@mcp_server.tool()
def get_district_profile(district: str) -> Dict[str, Any]:
    """
    Retrieve verified administrative metadata, collector details, mandals,
    population, official portal URL, and helpline for any of Telangana's 33 districts.
    """
    record = db.get_district_by_name_or_id(district)
    if not record:
        return {
            "status": "not_found",
            "query": district,
            "reason": f"No Telangana district matched '{district}'.",
            "retrieved_at": _utc_now(),
        }
    return {
        "status": "ok",
        "district": record,
        "source": "Telangana State District Directory (HYBO DB)",
        "source_url": record.get("portal_url") or "https://www.telangana.gov.in",
        "retrieved_at": _utc_now(),
        "freshness": "verified reference data",
    }


@mcp_server.tool()
def get_civic_grievance_routing(
    category: Optional[
        Literal["water", "electricity", "roads", "streetlights", "garbage", "drainage"]
    ] = None,
    issue_summary: str = "",
) -> Dict[str, Any]:
    """
    Identify the verified Telangana department, official grievance portal,
    emergency helpline, and CivicConnect structured workflow for a civic issue.
    Never invents ticket IDs or submits complaints without citizen review.
    """
    selected_category = category
    category_suggestion = None
    if not selected_category and issue_summary.strip():
        category_suggestion = suggest_category(issue_summary)
        selected_category = category_suggestion.get("category")

    if not selected_category:
        return {
            "status": "clarification_needed",
            "available_categories": CIVIC_LABELS,
            "suggestion": category_suggestion,
            "guidance": (
                "Specify one of the six CivicConnect categories (water, electricity, "
                "roads, streetlights, garbage, drainage) in the CivicConnect AI tab "
                "to prepare a reviewed draft."
            ),
            "retrieved_at": _utc_now(),
        }

    channels = [
        {
            "jurisdiction_id": dest.jurisdiction_id,
            "issue_types": list(dest.issue_types),
            "label": dest.label,
            "portal_url": str(dest.portal_url) if dest.portal_url else None,
            "customer_care": dest.customer_care,
            "instructions": dest.instructions,
            "verification_source": str(dest.verification_source),
        }
        for dest in VERIFIED_DESTINATIONS
        if dest.resource == selected_category
    ]

    emergency_note = None
    if selected_category == "electricity":
        emergency_note = "For fallen wires or active sparking, keep away and call 1912 immediately."
    elif selected_category in ("streetlights", "drainage"):
        emergency_note = "If anyone is in immediate danger (live wires or open hazards), call 112."

    return {
        "status": "ok",
        "category": selected_category,
        "category_label": CIVIC_LABELS.get(selected_category, selected_category),
        "emergency_note": emergency_note,
        "verified_channels": channels,
        "workflow": "Open the CivicConnect AI tab to prepare, review, and approve your complaint draft before handoff.",
        "source": "HYBO CivicConnect Verified Destination Registry",
        "source_url": channels[0]["verification_source"] if channels else "https://www.telangana.gov.in",
        "retrieved_at": _utc_now(),
        "freshness": "verified public channel registry",
    }


@mcp_server.tool()
def get_nearby_fuel_stations(
    latitude: float,
    longitude: float,
    radius_m: int = 5000,
) -> Dict[str, Any]:
    """Find mapped petrol/diesel/CNG stations near coordinates using OpenStreetMap Overpass."""
    return transport_tools.get_nearby_fuel_stations(latitude, longitude, radius_m)


@mcp_server.tool()
def get_nearby_ev_charging_stations(
    latitude: float,
    longitude: float,
    radius_m: int = 5000,
) -> Dict[str, Any]:
    """Find EV charging stations near coordinates via configured provider or OpenStreetMap Overpass."""
    return transport_tools.get_ev_charging_stations(latitude, longitude, radius_m)


@mcp_server.tool()
def get_fuel_prices(location: str = "Hyderabad") -> Dict[str, Any]:
    """Retrieve live fuel prices from configured authorized feed, or report unavailability honestly."""
    return transport_tools.get_fuel_prices(location)


@mcp_server.tool()
def get_transit_information(
    mode: Literal["bus", "metro", "rta"],
) -> Dict[str, Any]:
    """Retrieve TGSRTC bus, Hyderabad Metro (HMRL), or Telangana Transport RTA/SARATHI service guidance."""
    if mode == "bus":
        return transport_tools.get_bus_information()
    if mode == "metro":
        return transport_tools.get_metro_information()
    return transport_tools.get_transport_department_services()


@mcp_server.tool()
def get_official_department_brief(
    query: str,
    user_role: str = "OFFICIAL",
    user_department: Optional[str] = None,
    top_k: int = 5,
) -> Dict[str, Any]:
    """
    Privileged MCP tool for verified Government Officials and Admins only.
    Retrieves internal SOPs, monsoon/inundation protocols, and department briefs.
    """
    bounded_k = max(1, min(int(top_k), 10))
    query_vector = embedding_engine.get_embedding(query)
    chunks = db.search_similar_chunks(
        query_vector=query_vector,
        user_role=user_role,
        user_department=user_department,
        top_k=bounded_k,
        threshold=settings.SIMILARITY_THRESHOLD,
    )
    internal_chunks = [
        c for c in chunks
        if c.get("metadata", {}).get("access_level") in ("OFFICIAL_INTERNAL", "CONFIDENTIAL_ADMIN")
    ]
    selected = internal_chunks or chunks
    return {
        "status": "ok" if selected else "no_results",
        "effective_role": user_role,
        "department": user_department,
        "internal_hits": len(internal_chunks),
        "chunks": selected,
        "source": "HYBO Official Intranet & Protocol Repository",
        "source_url": TRANSPORT_OFFICIAL_SOURCES["transport_department"],
        "retrieved_at": _utc_now(),
        "freshness": "restricted departmental knowledge base",
    }


@mcp_server.tool()
def get_security_audit_summary(
    limit: int = 10,
    user_role: str = "ADMIN",
    user_department: Optional[str] = None,
    user_id: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Privileged MCP tool for verified Officials and Admins only.
    Admins see system-wide events; Officials see only own/departmental events.
    """
    bounded_limit = max(1, min(int(limit), 50))
    logs = db.get_audit_logs(limit=max(bounded_limit, 100) if user_role == "OFFICIAL" else bounded_limit)
    if user_role == "OFFICIAL":
        logs = [
            entry for entry in logs
            if (user_id and entry.get("user_id") == user_id)
            or (
                user_department
                and entry.get("resource_type") in {"ADVISORY", "DOCUMENT", "DEPARTMENT_OPS", "MCP_TOOL"}
                and entry.get("details", {}).get("department") == user_department
            )
        ][:bounded_limit]
    else:
        logs = logs[:bounded_limit]

    summary_items: List[Dict[str, Any]] = [
        {
            "action": entry.get("action"),
            "resource_type": entry.get("resource_type"),
            "user_role": entry.get("user_role"),
            "status": entry.get("status"),
            "created_at": entry.get("created_at"),
        }
        for entry in logs
    ]
    return {
        "status": "ok",
        "count": len(summary_items),
        "recent_events": summary_items,
        "source": "HYBO Security Audit Log",
        "retrieved_at": _utc_now(),
        "freshness": "live local audit ledger",
    }


@mcp_server.tool()
def get_urban_digital_twin_snapshot(
    domain: Literal["all", "water", "power", "environment", "transport", "civic_hotspots"] = "all",
    latitude: float = 17.3850,
    longitude: float = 78.4867,
    district: str = "Hyderabad",
) -> Dict[str, Any]:
    """
    Retrieve Urban Digital Twin telemetry across environment (weather/AQI),
    water supply reservoirs, electricity grid hubs, transport nodes, and civic pulse.
    """
    return twin_engine.get_overview(
        latitude=latitude,
        longitude=longitude,
        district=district,
        domain=domain,
    )


@mcp_server.tool()
def get_civic_hotspot_summary(
    district: Optional[str] = None,
    user_role: str = "ADMIN",
    user_department: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Privileged MCP tool for verified Officials and Admins only.
    Returns anonymized district-level CivicConnect complaint category counts
    scoped to the official's department & territory (Admin sees all).
    """
    if user_role == "OFFICIAL":
        policy = get_department_policy(user_department)
        if not policy:
            return {"status": "permission_denied", "reason": "Department scope not configured.", "hotspots": []}
        return twin_engine.get_civic_hotspots(
            district=district,
            allowed_categories=policy.civic_categories,
            allowed_districts=policy.allowed_districts,
        )
    return twin_engine.get_civic_hotspots(district=district)


@mcp_server.tool()
def get_department_triage_summary(
    district: Optional[str] = None,
    user_role: str = "OFFICIAL",
    user_department: Optional[str] = None,
    user_district: Optional[str] = None,
    user_id: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Privileged MCP tool for verified Officials and Admins only.
    Returns PII-redacted, hazard-first operational triage counts and live weather
    strictly scoped to the official's department and assigned district.
    """
    user_ctx = {
        "sub": user_id,
        "role": user_role,
        "status": "active",
        "department": user_department,
        "district": user_district,
    }
    try:
        return get_department_triage(user_ctx, district=district)
    except Exception as exc:
        return {"status": "permission_denied", "reason": str(getattr(exc, "detail", exc))}


@mcp_server.tool()
def draft_department_advisory(
    district: Optional[str] = None,
    focus: str = "operational_triage",
    user_role: str = "OFFICIAL",
    user_department: Optional[str] = None,
    user_district: Optional[str] = None,
    user_id: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Privileged MCP tool for verified Officials and Admins only.
    Generates a SOP-grounded operational advisory draft saved strictly in
    pending_approval state for explicit human review (never auto-published).
    """
    user_ctx = {
        "sub": user_id,
        "role": user_role,
        "status": "active",
        "department": user_department,
        "district": user_district,
    }
    try:
        draft = create_advisory_draft(user_ctx, district=district, focus=focus)
        return {
            "status": "ok",
            "hitl_status": "pending_approval",
            "advisory": draft,
            "source": "HYBO Department HITL Advisory Studio",
            "retrieved_at": _utc_now(),
        }
    except Exception as exc:
        return {"status": "permission_denied", "reason": str(getattr(exc, "detail", exc))}


if __name__ == "__main__":
    mcp_server.run()
