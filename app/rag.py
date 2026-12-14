"""
HYBO-CityInsideOut: RAG Orchestration, MCP Query Router & Scope Validation Engine
Implements Paper Algorithms 1 & 2:
1. Identity & Effective Role Resolution (pending/inactive officials -> CITIZEN)
2. Telangana Scope Check (Scope Redirection vs General Factual vs Telangana Gov)
3. LLM Intent Classification & Query Router (with deterministic offline fallback)
4. Permission-Aware Document Retrieval & Schema-Validated MCP Tool Execution
   strictly through app/mcp_gateway.py
5. Grounded Response Generation & Anti-Hallucination Validation
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import math
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from app.config import settings
from app.database import db
from app.llm import PlannedToolCall, QueryRoutePlan, hf_llm
from app.mcp_gateway import mcp_gateway, resolve_security_context
from app.models import (
    RAGQueryRequest,
    RAGQueryResponse,
    SourceCitation,
    StructuredServiceCard,
)
from app.transport import TRANSPORT_OFFICIAL_SOURCES


NEARBY_FUEL_KEYWORDS = (
    "nearest pump", "closest pump", "nearest petrol", "nearest fuel",
    "nearby petrol", "nearby fuel", "fuel station near", "petrol pump near",
    "closest petrol", "closest fuel station",
)

FUEL_PRICE_KEYWORDS = (
    "petrol price", "diesel price", "cng price", "fuel price",
    "price of petrol", "price of diesel", "price of cng",
    "petrol rate", "diesel rate", "current petrol", "current diesel",
    "today petrol", "today's petrol", "today diesel", "today's diesel",
)

EV_CHARGING_KEYWORDS = (
    "ev charging", "charging station", "ev charger", "electric vehicle charging",
)


def evaluate_query_scope(query: str) -> Tuple[bool, str, Optional[str]]:
    """
    Evaluate if query is:
    - Outside Telangana Scope (Other states' governance/politics) -> (False, "scope_redirection", explanation)
    - General Factual (Not requiring Telangana Gov data) -> (True, "general_factual", answer)
    - Telangana Specific -> (True, "telangana_gov", None)
    """
    q = query.lower().strip()

    other_states = [
        "andhra pradesh", "andhra", "ap cm", "ap chief minister", "ap govt", "ap government",
        "tamil nadu", "karnataka", "maharashtra", "delhi govt", "kerala govt", "uttar pradesh",
    ]

    factual_patterns = [
        r"what is the capital of\s+([a-zA-Z\s]+)",
        r"who was the first\s+([a-zA-Z\s]+)",
        r"how many\s+(districts|states|kilometers|meters|days)",
        r"what is the formula",
        r"who invented",
        r"define\s+",
    ]

    for pat in factual_patterns:
        if re.search(pat, q):
            if "capital of andhra pradesh" in q:
                return (True, "general_factual", "The designated capital of Andhra Pradesh is Amaravati.")
            if "capital of india" in q:
                return (True, "general_factual", "The capital of India is New Delhi.")
            if "capital of karnataka" in q:
                return (True, "general_factual", "The capital of Karnataka is Bengaluru.")
            if "capital of maharashtra" in q:
                return (True, "general_factual", "The capital of Maharashtra is Mumbai.")

    for state in other_states:
        if state in q and not ("telangana" in q or "hyderabad" in q or "bifurcation" in q):
            if any(term in q for term in [
                "cm", "chief minister", "doing", "scheme", "police",
                "collector", "mla", "minister", "order",
            ]):
                return (
                    False,
                    "scope_redirection",
                    "I appreciate your interest, but HYBO is focused on Telangana government services, "
                    "districts, schemes, infrastructure, and related information. I can help you with "
                    "Telangana-related information or general factual questions.",
                )

    return (True, "telangana_gov", None)


class RAGOrchestrator:
    def process_query(
        self,
        request: RAGQueryRequest,
        user: Optional[Dict[str, Any]] = None,
    ) -> RAGQueryResponse:
        """Synchronous entrypoint (safe whether or not an event loop is already active)."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self.aprocess_query(request, user))

        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(asyncio.run, self.aprocess_query(request, user)).result()

    async def aprocess_query(
        self,
        request: RAGQueryRequest,
        user: Optional[Dict[str, Any]] = None,
    ) -> RAGQueryResponse:
        """Execute complete permission-aware RAG + MCP orchestration pipeline."""
        now_str = datetime.now(timezone.utc).isoformat()
        query = request.query.strip()
        language = request.language or "en"

        # 1. Role & Clearance Resolution (enforced server-side)
        sec_ctx = resolve_security_context(user)
        user_role = sec_ctx["effective_role"]
        user_dept = sec_ctx["department"]

        # 2. Scope Validation
        is_telangana, scope_type, quick_answer = evaluate_query_scope(query)

        if not is_telangana and scope_type == "scope_redirection":
            return RAGQueryResponse(
                answer=quick_answer,
                language=language,
                is_telangana_scope=False,
                response_type="scope_redirection",
                sources=[],
                service_cards=[],
                suggested_questions=[
                    "What are the 6 Guarantees of Praja Palana in Telangana?",
                    "How to apply for Mahalakshmi free bus scheme in Telangana?",
                    "How to pay GHMC property tax online?",
                    "What is the helpline for TSSPDCL electricity complaints?",
                ],
                query_timestamp=now_str,
            )

        if scope_type == "general_factual" and quick_answer:
            return RAGQueryResponse(
                answer=quick_answer,
                language=language,
                is_telangana_scope=True,
                response_type="informational",
                sources=[],
                service_cards=[],
                suggested_questions=[
                    "What are the major schemes of Telangana government?",
                    "Tell me about MeeSeva citizen services",
                ],
                query_timestamp=now_str,
            )

        q = query.lower()

        # Coordinate guard before tool execution for explicit nearby-station requests
        if any(k in q for k in NEARBY_FUEL_KEYWORDS) and (
            request.latitude is None or request.longitude is None
        ):
            return RAGQueryResponse(
                answer=(
                    "To find the nearest petrol pump, choose a point on the "
                    'Transportation map or use its "Use my location" button, then '
                    "ask again. HYBO only uses location after you select or share it."
                ),
                language=language,
                is_telangana_scope=True,
                response_type="informational",
                sources=[SourceCitation(
                    document_title="OpenStreetMap fuel station lookup",
                    department="Transportation Intelligence",
                    district="Selected map area",
                    category="Map data",
                    source_url="https://www.openstreetmap.org/copyright",
                    access_level="PUBLIC",
                )],
                service_cards=[],
                suggested_questions=[
                    "How do I share my location on the transport map?",
                    "What is today's petrol price in Hyderabad?",
                ],
                query_timestamp=now_str,
            )

        # 3. Query Classification & MCP Route Planning (LLM + deterministic fallback)
        authorized_tools = await mcp_gateway.list_authorized_tools(user)
        authorized_names = {t["name"] for t in authorized_tools}
        route_plan = hf_llm.plan_query_route(
            query=query,
            authorized_tools=authorized_tools,
            latitude=request.latitude,
            longitude=request.longitude,
        )
        if route_plan is None:
            route_plan = self._deterministic_route_plan(
                query=query,
                authorized_tool_names=authorized_names,
                latitude=request.latitude,
                longitude=request.longitude,
            )

        retrieved_chunks: List[Dict[str, Any]] = []
        seen_chunk_ids = set()
        mcp_tools_used: List[Dict[str, Any]] = []
        twin_action_data: Optional[Dict[str, Any]] = None

        def _merge_chunks(chunks: List[Dict[str, Any]]) -> None:
            for chunk in chunks:
                cid = chunk.get("chunk_id")
                if cid and cid in seen_chunk_ids:
                    continue
                if cid:
                    seen_chunk_ids.add(cid)
                retrieved_chunks.append(chunk)

        # 4. Algorithm 1: Permission-Aware Document Retrieval via MCP Gateway
        if route_plan.needs_rag:
            rag_res = await mcp_gateway.call_tool(
                "search_government_documents",
                {"query": query, "top_k": settings.TOP_K_CHUNKS},
                user=user,
            )
            mcp_tools_used.append({
                "tool": "search_government_documents",
                "status": rag_res.get("status"),
                "authorized": rag_res.get("authorized", False),
                "router_mode": route_plan.router_mode,
                "latency_ms": rag_res.get("latency_ms"),
            })
            if rag_res.get("status") == "ok":
                _merge_chunks(rag_res.get("data", {}).get("chunks", []))

        # 5. Algorithm 2: Controlled MCP Tool Execution via Zero-Trust Gateway
        for planned in route_plan.tool_calls:
            if planned.name == "search_government_documents":
                continue

            tool_res = await mcp_gateway.call_tool(
                planned.name,
                planned.arguments,
                user=user,
            )
            mcp_tools_used.append({
                "tool": planned.name,
                "status": tool_res.get("status"),
                "authorized": tool_res.get("authorized", False),
                "router_mode": route_plan.router_mode,
                "latency_ms": tool_res.get("latency_ms"),
            })

            if tool_res.get("status") != "ok":
                continue

            tool_context = tool_res.get("data", {})

            if planned.name == "get_official_department_brief":
                _merge_chunks(tool_context.get("chunks", []))
                continue

            if planned.name == "get_fuel_prices":
                return self._build_fuel_price_response(
                    tool_context=tool_context,
                    language=language,
                    now_str=now_str,
                    mcp_tools_used=mcp_tools_used,
                )

            if planned.name == "get_nearby_fuel_stations":
                return self._build_nearby_fuel_response(
                    tool_context=tool_context,
                    language=language,
                    now_str=now_str,
                    mcp_tools_used=mcp_tools_used,
                )

            if planned.name == "get_urban_digital_twin_snapshot":
                env = tool_context.get("environment") or {}
                water = tool_context.get("water") or {}
                power = tool_context.get("power") or {}
                hotspots = tool_context.get("civic_hotspots") or {}
                summary_lines = [
                    f"Urban Digital Twin Snapshot ({tool_context.get('district', 'Hyderabad')}):",
                ]
                if env:
                    if env.get("status") == "ok":
                        summary_lines.append(
                            f"- Environment & AQI: {env.get('temperature_c')}°C, "
                            f"Humidity {env.get('humidity_pct')}%, Rain {env.get('precipitation_mm')} mm, "
                            f"US AQI {env.get('us_aqi')} ({env.get('aqi_category')}) — {env.get('monsoon_alert')}"
                        )
                    else:
                        summary_lines.append(f"- Environment & AQI: {env.get('reason', 'Live telemetry unavailable')}")
                if water:
                    summary_lines.append(f"- Water Supply ({water.get('agency', 'HMWSSB')}): {water.get('summary', 'Operational')}")
                if power:
                    summary_lines.append(f"- Electricity Grid ({power.get('agency', 'TSSPDCL')}): {power.get('summary', 'Operational')}")
                if hotspots:
                    summary_lines.append(f"- Civic Pulse: {hotspots.get('total_reports', 0)} anonymized complaint drafts across {hotspots.get('districts_count', 0)} district(s)")
                twin_action_data = {
                    "action": "focus_twin",
                    "center": tool_context.get("center", [17.3850, 78.4867]),
                    "zoom": 11,
                    "highlight_layer": (
                        "water" if tool_context.get("domain") == "water"
                        else "power" if tool_context.get("domain") == "power"
                        else "civic" if tool_context.get("domain") == "civic_hotspots"
                        else "all"
                    ),
                    "overview": tool_context,
                }
                chunk_text = "\n".join(summary_lines)
            elif planned.name == "get_civic_hotspot_summary":
                hotspots = tool_context.get("hotspots", [])
                lines = [
                    f"Anonymized CivicConnect Hotspots (Total drafts: {tool_context.get('total_reports', 0)}):"
                ]
                for h in hotspots[:5]:
                    cats = ", ".join(f"{k}={v}" for k, v in h.get("categories", {}).items() if v > 0)
                    lines.append(f"- {h['district']}: {h['total']} draft(s)" + (f" ({cats})" if cats else ""))
                twin_action_data = {
                    "action": "highlight_layer",
                    "highlight_layer": "civic",
                    "center": [hotspots[0]["latitude"], hotspots[0]["longitude"]] if hotspots else [17.3850, 78.4867],
                    "zoom": 10,
                    "hotspots": hotspots,
                }
                chunk_text = "\n".join(lines)
            elif planned.name == "get_nearby_ev_charging_stations":
                ev_stations = tool_context.get("stations", [])
                if ev_stations:
                    ev_lines = [
                        f"{idx}. {st['name']} (~{st['distance_meters']} m)"
                        for idx, st in enumerate(ev_stations[:5], start=1)
                    ]
                    chunk_text = "Nearby mapped EV charging stations (OpenStreetMap):\n" + "\n".join(ev_lines)
                else:
                    chunk_text = tool_context.get("reason") or "No mapped EV charging stations found near the selected location."
                twin_action_data = {
                    "action": "show_ev_stations",
                    "stations": ev_stations,
                    "center": [
                        tool_context.get("latitude", 17.3850),
                        tool_context.get("longitude", 78.4867),
                    ],
                    "zoom": 13,
                }
            else:
                chunk_text = (
                    f"MCP TOOL: {planned.name}\n"
                    f"STATUS/FRESHNESS: {tool_context.get('freshness', 'verified tool output')}\n"
                    f"RESULT: {tool_context}"
                )

            tool_source = tool_context.get("source")
            tool_source_url = tool_context.get("source_url")
            if not tool_source_url and isinstance(tool_source, dict):
                tool_source_url = tool_source.get("url")

            retrieved_chunks.append({
                "chunk_id": f"mcp-tool-{planned.name}-{len(mcp_tools_used)}",
                "document_id": f"mcp-{planned.name}",
                "chunk_content": chunk_text,
                "similarity": 1.0,
                "metadata": {
                    "filename": f"{planned.name}.json",
                    "department": (
                        "Telangana Transportation"
                        if tool_res.get("domain") == "transport"
                        else "HYBO Urban Digital Twin"
                        if tool_res.get("domain") == "twin"
                        else "Government of Telangana"
                    ),
                    "district": tool_context.get("district", "Telangana") if isinstance(tool_context.get("district"), str) else "Telangana",
                    "category": (
                        "Transportation Intelligence"
                        if tool_res.get("domain") == "transport"
                        else "Urban Digital Twin"
                        if tool_res.get("domain") == "twin"
                        else "MCP Governance Tool"
                    ),
                    "source": f"HYBO MCP Gateway ({planned.name})",
                    "source_url": tool_source_url,
                    "access_level": "PUBLIC" if tool_res.get("domain") != "admin" else "OFFICIAL_INTERNAL",
                },
            })

        # 6. Grounded LLM Response Generation
        llm_result = hf_llm.generate_rag_response(
            query=query,
            retrieved_chunks=retrieved_chunks,
            user_role=user_role,
            user_department=user_dept,
            language=language,
        )

        response_type = "structured_service" if llm_result.get("service_cards") else "informational"
        suggestions = self._generate_suggestions(query, retrieved_chunks)

        return RAGQueryResponse(
            answer=llm_result["answer"],
            language=language,
            is_telangana_scope=True,
            response_type=response_type,
            sources=llm_result["sources"],
            service_cards=llm_result["service_cards"],
            suggested_questions=suggestions,
            query_timestamp=now_str,
            twin_data=twin_action_data,
            mcp_tools_used=mcp_tools_used,
        )

    def _deterministic_route_plan(
        self,
        query: str,
        authorized_tool_names: set[str],
        latitude: Optional[float],
        longitude: Optional[float],
    ) -> QueryRoutePlan:
        """Offline-resilient deterministic MCP query router fallback."""
        q = query.lower()
        tool_calls: List[PlannedToolCall] = []
        needs_rag = True

        if any(k in q for k in NEARBY_FUEL_KEYWORDS) and latitude is not None and longitude is not None:
            tool_calls.append(PlannedToolCall(
                name="get_nearby_fuel_stations",
                arguments={"latitude": latitude, "longitude": longitude, "radius_m": 5000},
            ))
            needs_rag = False
        elif any(k in q for k in FUEL_PRICE_KEYWORDS):
            tool_calls.append(PlannedToolCall(
                name="get_fuel_prices",
                arguments={"location": "Telangana" if "telangana" in q else "Hyderabad"},
            ))
            needs_rag = False
        elif any(k in q for k in EV_CHARGING_KEYWORDS) and latitude is not None and longitude is not None:
            tool_calls.append(PlannedToolCall(
                name="get_nearby_ev_charging_stations",
                arguments={"latitude": latitude, "longitude": longitude, "radius_m": 5000},
            ))
        elif "metro" in q or "hmrl" in q:
            tool_calls.append(PlannedToolCall(name="get_transit_information", arguments={"mode": "metro"}))
        elif "bus" in q or "tgsrtc" in q:
            tool_calls.append(PlannedToolCall(name="get_transit_information", arguments={"mode": "bus"}))
        elif any(k in q for k in ("driving licence", "driving license", "rto", "rta", "vehicle")):
            tool_calls.append(PlannedToolCall(name="get_transit_information", arguments={"mode": "rta"}))

        if any(k in q for k in ("collector", "mandal", "district headquarters", "district portal")):
            for dist in db.list_districts():
                d_name = (dist.get("name") or "").lower()
                if d_name and d_name in q:
                    tool_calls.append(PlannedToolCall(
                        name="get_district_profile",
                        arguments={"district": dist["name"]},
                    ))
                    break

        if any(k in q for k in (
            "complaint", "grievance", "pothole", "streetlight", "garbage",
            "drainage", "sewer", "waterlogging", "power outage", "no power",
            "no water", "water leak", "water supply", "how to report", "how do i report",
            "lodge a", "file a complaint",
        )):
            tool_calls.append(PlannedToolCall(
                name="get_civic_grievance_routing",
                arguments={"issue_summary": query[:400]},
            ))

        if any(k in q for k in (
            "aqi", "air quality", "weather", "rain", "monsoon", "temperature",
            "digital twin", "city status", "reservoir", "osmansagar", "himayatsagar",
            "substation", "power grid", "feeder",
        )):
            domain = "all"
            if any(k in q for k in ("aqi", "air quality", "weather", "rain", "monsoon", "temperature")):
                domain = "environment"
            elif any(k in q for k in ("reservoir", "osmansagar", "himayatsagar")):
                domain = "water"
            elif any(k in q for k in ("substation", "power grid", "feeder")):
                domain = "power"
            tool_calls.append(PlannedToolCall(
                name="get_urban_digital_twin_snapshot",
                arguments={
                    "domain": domain,
                    "latitude": latitude if latitude is not None else 17.3850,
                    "longitude": longitude if longitude is not None else 78.4867,
                    "district": "Hyderabad",
                },
            ))

        if "get_department_triage_summary" in authorized_tool_names and any(
            k in q for k in ("triage", "priority hazard", "department complaints", "power complaints", "outage summary", "water complaints")
        ):
            tool_calls.append(PlannedToolCall(
                name="get_department_triage_summary",
                arguments={},
            ))

        if "draft_department_advisory" in authorized_tool_names and any(
            k in q for k in ("draft advisory", "draft an advisory", "outage advisory", "draft bulletin")
        ):
            tool_calls.append(PlannedToolCall(
                name="draft_department_advisory",
                arguments={"focus": "operational_triage"},
            ))

        if "get_civic_hotspot_summary" in authorized_tool_names and any(
            k in q for k in ("hotspot", "complaint spike", "complaint summary", "grievance summary", "civic pulse")
        ):
            tool_calls.append(PlannedToolCall(
                name="get_civic_hotspot_summary",
                arguments={},
            ))

        if "get_official_department_brief" in authorized_tool_names and any(
            k in q for k in (
                "internal", "sop", "sluice", "dewatering", "monsoon protocol",
                "radio frequency", "official circular",
            )
        ):
            tool_calls.append(PlannedToolCall(
                name="get_official_department_brief",
                arguments={"query": query, "top_k": 5},
            ))

        if "get_security_audit_summary" in authorized_tool_names and any(
            k in q for k in ("audit log", "audit trail", "security log", "recent audit")
        ):
            tool_calls.append(PlannedToolCall(
                name="get_security_audit_summary",
                arguments={"limit": 10},
            ))

        return QueryRoutePlan(
            needs_rag=needs_rag,
            tool_calls=tool_calls[:3],
            router_mode="deterministic_fallback",
        )

    def _build_fuel_price_response(
        self,
        tool_context: Dict[str, Any],
        language: str,
        now_str: str,
        mcp_tools_used: List[Dict[str, Any]],
    ) -> RAGQueryResponse:
        location = tool_context.get("location", "Hyderabad")
        price_items = tool_context.get("prices", [])
        effective_at = tool_context.get("effective_at")
        provider_source = tool_context.get("source", {})
        source_url = (
            provider_source.get("url")
            if isinstance(provider_source, dict)
            else None
        ) or TRANSPORT_OFFICIAL_SOURCES["fuel"]
        valid_prices = [
            item for item in price_items
            if isinstance(item, dict)
            and isinstance(item.get("fuel_type"), str)
            and isinstance(item.get("price"), (int, float))
            and not isinstance(item.get("price"), bool)
            and math.isfinite(item.get("price"))
            and item.get("price") >= 0
            and isinstance(item.get("currency"), str)
        ]
        effective_datetime = None
        if isinstance(effective_at, str):
            try:
                effective_datetime = datetime.fromisoformat(effective_at.replace("Z", "+00:00"))
                if effective_datetime.tzinfo is None:
                    effective_datetime = None
            except ValueError:
                effective_datetime = None
        now_utc = datetime.now(timezone.utc)
        fresh_timestamp = (
            effective_datetime is not None
            and now_utc - effective_datetime.astimezone(timezone.utc) <= timedelta(hours=36)
            and effective_datetime.astimezone(timezone.utc) <= now_utc + timedelta(minutes=10)
        )
        if tool_context.get("status") == "ok" and valid_prices and fresh_timestamp:
            prices_text = "\n".join(
                f"- {item['fuel_type'].title()}: {item['currency']} {item['price']}"
                for item in valid_prices
            )
            answer = (
                f"The configured provider reports these fuel prices for "
                f"{tool_context.get('location', location)}:\n{prices_text}\n\n"
                f"Effective at: {effective_at}. Retrieved by HYBO at "
                f"{tool_context.get('retrieved_at')}. Source: {source_url}. "
                "Confirm the price with the retailer before purchase."
            )
        elif tool_context.get("status") == "provider_error":
            answer = (
                "HYBO could not retrieve a valid current price from the configured "
                f"fuel-price provider. {tool_context.get('reason', '')} "
                f"Verify directly with an authorized source: {source_url}."
            )
        else:
            answer = (
                f"Live petrol, diesel and CNG prices for {location} are unavailable "
                "because HYBO has no valid authorized feed with a dated price. "
                "Do not rely on estimated prices. Check the official Petroleum "
                f"Planning and Analysis Cell source at {source_url} or an authorized "
                "oil-marketing company page, and verify the retrieval date shown there."
            )
        return RAGQueryResponse(
            answer=answer,
            language=language,
            is_telangana_scope=True,
            response_type="informational",
            sources=[SourceCitation(
                document_title="Authorized fuel-price availability",
                department="Transportation Intelligence",
                district=location,
                category="Live Information",
                source_url=source_url,
                access_level="PUBLIC",
            )],
            service_cards=[],
            suggested_questions=[
                "How can I find the nearest fuel station?",
                "Where can I find EV charging stations in Hyderabad?",
                "What is the official source for transport statistics?",
            ],
            query_timestamp=now_str,
            mcp_tools_used=mcp_tools_used,
        )

    def _build_nearby_fuel_response(
        self,
        tool_context: Dict[str, Any],
        language: str,
        now_str: str,
        mcp_tools_used: List[Dict[str, Any]],
    ) -> RAGQueryResponse:
        stations = tool_context.get("stations", [])
        if stations:
            station_lines = [
                f"{index}. **{station['name']}** — approximately "
                f"{station['distance_meters']} m away"
                + (f"; {station['address']}" if station.get("address") else "")
                + f"\n   Map: {station['osm_url']}"
                for index, station in enumerate(stations[:5], start=1)
            ]
            answer = (
                "Nearest mapped fuel stations by straight-line distance "
                "(not road distance):\n\n"
                + "\n".join(station_lines)
                + "\n\nOpenStreetMap listings may be incomplete or outdated. "
                "Confirm the station is open and sells the fuel you need before travelling."
            )
        elif tool_context.get("status") == "provider_error":
            answer = "The OpenStreetMap station lookup is temporarily unavailable. Please try again shortly."
        else:
            answer = (
                "I couldn't find mapped fuel stations near that selected point. "
                "Try a larger radius or a nearby map location. OSM coverage may be incomplete."
            )
        stations_source = tool_context.get("source", {})
        return RAGQueryResponse(
            answer=answer,
            language=language,
            is_telangana_scope=True,
            response_type="informational",
            sources=[SourceCitation(
                document_title="Nearby fuel stations (OpenStreetMap)",
                department="Transportation Intelligence",
                district="Selected map area",
                category="Map data",
                source_url=stations_source.get("url"),
                access_level="PUBLIC",
            )],
            service_cards=[
                StructuredServiceCard(
                    title=station["name"],
                    department=station.get("brand") or station.get("operator") or "Fuel station",
                    description=(
                        f"Approximately {station['distance_meters']} m straight-line distance. "
                        "Verify open status and fuel availability with the station."
                    ),
                    action_url=station["osm_url"],
                    location_address=station.get("address"),
                )
                for station in stations[:5]
            ],
            suggested_questions=[
                "What is today's petrol price in Hyderabad?",
                "Find EV charging stations near this location",
            ],
            query_timestamp=now_str,
            transport_data=tool_context,
            mcp_tools_used=mcp_tools_used,
        )

    def _generate_suggestions(self, query: str, chunks: List[Dict[str, Any]]) -> List[str]:
        q = query.lower()
        if "water" in q or "hmwssb" in q:
            return [
                "How to book a water tanker in Hyderabad?",
                "What is the HMWSSB customer care number?",
                "How to check Hyderabad water bill status online?",
            ]
        if "power" in q or "electricity" in q or "tsspdcl" in q:
            return [
                "How to report a power outage in Hyderabad?",
                "What is the Gruha Jyothi 200 units free power scheme?",
                "How to register a complaint via 1912?",
            ]
        if "property tax" in q or "ghmc" in q:
            return [
                "How to calculate GHMC property tax online?",
                "What are the due dates for GHMC property tax rebate?",
                "How to apply for building permission through TS-bPASS?",
            ]
        if any(k in q for k in (
            "transport", "rto", "rta", "driving", "licence", "license",
            "vehicle", "tgsrtc", "bus", "metro", "hmrl", "tg-",
        )):
            return [
                "How to apply for a Driving Licence or Learner's Licence in Telangana?",
                "What are the TG vehicle registration RTO codes for Telangana districts?",
                "What are the Hyderabad Metro Rail corridors and helpline?",
                "How does Mahalakshmi free bus travel work in TGSRTC?",
            ]
        if "scheme" in q or "praja palana" in q:
            return [
                "What documents are needed for Praja Palana applications?",
                "Who is eligible for the Mahalakshmi scheme?",
                "What is the Cheyutha pension amount in Telangana?",
            ]
        return [
            "What services are available on Telangana MeeSeva portal?",
            "List emergency helplines for Hyderabad and Telangana",
            "What are the 33 districts of Telangana?",
        ]


rag_orchestrator = RAGOrchestrator()
