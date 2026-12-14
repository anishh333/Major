"""
HYBO-CityInsideOut: Zero-Trust MCP Policy Gateway
Implements Paper Algorithm 1 & Algorithm 2 security boundaries:
1. Resolves effective user role & clearance from verified JWT claims
   (downgrades pending_verification / inactive officials to CITIZEN).
2. Enforces per-tool RBAC BEFORE any MCP execution.
3. Validates arguments against strict Pydantic schemas and injects server-owned
   identity fields (user_role, user_department) so an LLM cannot escalate scope.
4. Executes tools over a real MCP ClientSession connected to app/mcp_server.py.
5. Writes immutable audit records for both allowed and denied tool calls.
"""

from __future__ import annotations

import json
import time
from typing import Any, Dict, FrozenSet, List, Literal, Optional, Type

import anyio
from mcp.client.session import ClientSession
from mcp.shared.memory import create_client_server_memory_streams
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.audit import record_audit
from app.mcp_server import mcp_server
from app.models import UserRole, UserStatus


# --- STRICT ARGUMENT VALIDATION SCHEMAS ---

class SearchDocsArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    query: str = Field(..., min_length=1, max_length=1000)
    top_k: int = Field(default=5, ge=1, le=10)


class DistrictProfileArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    district: str = Field(..., min_length=1, max_length=100)


class CivicRoutingArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    category: Optional[
        Literal["water", "electricity", "roads", "streetlights", "garbage", "drainage"]
    ] = None
    issue_summary: str = Field(default="", max_length=1000)


class GeoRadiusArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    latitude: float = Field(..., ge=-90.0, le=90.0)
    longitude: float = Field(..., ge=-180.0, le=180.0)
    radius_m: int = Field(default=5000, ge=100, le=5000)


class FuelPriceArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    location: str = Field(default="Hyderabad", min_length=1, max_length=100)


class TransitInfoArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["bus", "metro", "rta"]


class OfficialBriefArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    query: str = Field(..., min_length=1, max_length=1000)
    top_k: int = Field(default=5, ge=1, le=10)


class AuditSummaryArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    limit: int = Field(default=10, ge=1, le=50)


class TwinSnapshotArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    domain: Literal["all", "water", "power", "environment", "transport", "civic_hotspots"] = "all"
    latitude: float = Field(default=17.3850, ge=-90.0, le=90.0)
    longitude: float = Field(default=78.4867, ge=-180.0, le=180.0)
    district: str = Field(default="Hyderabad", min_length=1, max_length=100)


class CivicHotspotArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    district: Optional[str] = Field(default=None, max_length=100)


class DepartmentTriageArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    district: Optional[str] = Field(default=None, max_length=100)


class DraftAdvisoryArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    district: Optional[str] = Field(default=None, max_length=100)
    focus: str = Field(default="operational_triage", max_length=200)


class ToolPolicy(BaseModel):
    model_config = ConfigDict(frozen=True)
    allowed_roles: FrozenSet[str]
    args_schema: Type[BaseModel]
    inject_identity: bool = False
    identity_fields: tuple[str, ...] = ("user_role", "user_department")
    domain: str
    access_label: str


PUBLIC_ROLES = frozenset({
    UserRole.CITIZEN.value,
    UserRole.OFFICIAL.value,
    UserRole.ADMIN.value,
})
OFFICIAL_ROLES = frozenset({
    UserRole.OFFICIAL.value,
    UserRole.ADMIN.value,
})

TOOL_POLICIES: Dict[str, ToolPolicy] = {
    "search_government_documents": ToolPolicy(
        allowed_roles=PUBLIC_ROLES,
        args_schema=SearchDocsArgs,
        inject_identity=True,
        domain="rag",
        access_label="ROLE_FILTERED",
    ),
    "get_district_profile": ToolPolicy(
        allowed_roles=PUBLIC_ROLES,
        args_schema=DistrictProfileArgs,
        domain="civic",
        access_label="PUBLIC",
    ),
    "get_civic_grievance_routing": ToolPolicy(
        allowed_roles=PUBLIC_ROLES,
        args_schema=CivicRoutingArgs,
        domain="civic",
        access_label="PUBLIC",
    ),
    "get_nearby_fuel_stations": ToolPolicy(
        allowed_roles=PUBLIC_ROLES,
        args_schema=GeoRadiusArgs,
        domain="transport",
        access_label="PUBLIC",
    ),
    "get_nearby_ev_charging_stations": ToolPolicy(
        allowed_roles=PUBLIC_ROLES,
        args_schema=GeoRadiusArgs,
        domain="transport",
        access_label="PUBLIC",
    ),
    "get_fuel_prices": ToolPolicy(
        allowed_roles=PUBLIC_ROLES,
        args_schema=FuelPriceArgs,
        domain="transport",
        access_label="PUBLIC",
    ),
    "get_transit_information": ToolPolicy(
        allowed_roles=PUBLIC_ROLES,
        args_schema=TransitInfoArgs,
        domain="transport",
        access_label="PUBLIC",
    ),
    "get_official_department_brief": ToolPolicy(
        allowed_roles=OFFICIAL_ROLES,
        args_schema=OfficialBriefArgs,
        inject_identity=True,
        domain="official",
        access_label="OFFICIAL_INTERNAL",
    ),
    "get_security_audit_summary": ToolPolicy(
        allowed_roles=OFFICIAL_ROLES,
        args_schema=AuditSummaryArgs,
        inject_identity=True,
        identity_fields=("user_role", "user_department", "user_id"),
        domain="admin",
        access_label="OFFICIAL_ADMIN",
    ),
    "get_urban_digital_twin_snapshot": ToolPolicy(
        allowed_roles=PUBLIC_ROLES,
        args_schema=TwinSnapshotArgs,
        domain="twin",
        access_label="PUBLIC",
    ),
    "get_civic_hotspot_summary": ToolPolicy(
        allowed_roles=OFFICIAL_ROLES,
        args_schema=CivicHotspotArgs,
        inject_identity=True,
        identity_fields=("user_role", "user_department"),
        domain="twin",
        access_label="OFFICIAL_INTERNAL",
    ),
    "get_department_triage_summary": ToolPolicy(
        allowed_roles=OFFICIAL_ROLES,
        args_schema=DepartmentTriageArgs,
        inject_identity=True,
        identity_fields=("user_role", "user_department", "user_district", "user_id"),
        domain="official",
        access_label="OFFICIAL_INTERNAL",
    ),
    "draft_department_advisory": ToolPolicy(
        allowed_roles=OFFICIAL_ROLES,
        args_schema=DraftAdvisoryArgs,
        inject_identity=True,
        identity_fields=("user_role", "user_department", "user_district", "user_id"),
        domain="official",
        access_label="OFFICIAL_INTERNAL",
    ),
}


def resolve_security_context(user: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Derive effective role & department from verified JWT claims.
    Pending, rejected, or suspended officials are downgraded to CITIZEN.
    """
    if not user:
        return {
            "user_id": None,
            "effective_role": UserRole.CITIZEN.value,
            "raw_role": UserRole.CITIZEN.value,
            "user_status": UserStatus.ACTIVE.value,
            "department": None,
        }

    user_id = user.get("sub") or user.get("id")
    raw_role = user.get("role", UserRole.CITIZEN.value)
    user_status = user.get("status", UserStatus.ACTIVE.value)
    department = user.get("department")

    effective_role = raw_role
    if user_status != UserStatus.ACTIVE.value:
        effective_role = UserRole.CITIZEN.value
        department = None
    elif raw_role not in PUBLIC_ROLES:
        effective_role = UserRole.CITIZEN.value
        department = None

    return {
        "user_id": user_id,
        "effective_role": effective_role,
        "raw_role": raw_role,
        "user_status": user_status,
        "department": department,
        "district": user.get("district") if effective_role != UserRole.CITIZEN.value else None,
    }


def _parse_tool_result(result: Any) -> Dict[str, Any]:
    if getattr(result, "structured_content", None) is not None:
        data = result.structured_content
        if isinstance(data, dict):
            if set(data.keys()) == {"result"} and isinstance(data["result"], dict):
                return data["result"]
            return data
    for block in getattr(result, "content", []) or []:
        text = getattr(block, "text", None)
        if text:
            try:
                parsed = json.loads(text)
                if isinstance(parsed, dict):
                    if set(parsed.keys()) == {"result"} and isinstance(parsed["result"], dict):
                        return parsed["result"]
                    return parsed
                return {"result": parsed}
            except json.JSONDecodeError:
                return {"text": text}
    return {"status": "empty"}


class MCPPolicyGateway:
    """Backend authorization and MCP protocol client gateway."""

    async def list_authorized_tools(
        self,
        user: Optional[Dict[str, Any]] = None,
    ) -> List[Dict[str, Any]]:
        ctx = resolve_security_context(user)
        effective_role = ctx["effective_role"]

        async with create_client_server_memory_streams() as (client_streams, server_streams):
            async with anyio.create_task_group() as tg:
                tg.start_soon(
                    mcp_server._lowlevel_server.run,
                    server_streams[0],
                    server_streams[1],
                    mcp_server._lowlevel_server.create_initialization_options(),
                )
                async with ClientSession(client_streams[0], client_streams[1]) as session:
                    await session.initialize()
                    listed = await session.list_tools()
                tg.cancel_scope.cancel()

        authorized: List[Dict[str, Any]] = []
        for tool in listed.tools:
            policy = TOOL_POLICIES.get(tool.name)
            if not policy or effective_role not in policy.allowed_roles:
                continue
            schema = dict(tool.input_schema or {})
            if policy.inject_identity and isinstance(schema.get("properties"), dict):
                hidden = set(policy.identity_fields)
                props = {
                    k: v for k, v in schema["properties"].items()
                    if k not in hidden
                }
                schema["properties"] = props
                if isinstance(schema.get("required"), list):
                    schema["required"] = [
                        r for r in schema["required"]
                        if r not in hidden
                    ]
            authorized.append({
                "name": tool.name,
                "description": tool.description or "",
                "domain": policy.domain,
                "access_label": policy.access_label,
                "input_schema": schema,
            })
        return authorized

    async def call_tool(
        self,
        tool_name: str,
        raw_arguments: Optional[Dict[str, Any]] = None,
        user: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        started = time.perf_counter()
        ctx = resolve_security_context(user)
        effective_role = ctx["effective_role"]
        user_id = ctx["user_id"]

        policy = TOOL_POLICIES.get(tool_name)
        if not policy:
            record_audit(
                action="MCP_TOOL_UNKNOWN",
                resource_type="MCP_TOOL",
                user_role=effective_role,
                user_id=user_id,
                resource_id=tool_name,
                status="FAILED",
                details={"tool": tool_name},
            )
            return {
                "status": "unknown_tool",
                "authorized": False,
                "tool": tool_name,
                "error": f"Tool '{tool_name}' is not registered in the MCP gateway.",
            }

        if effective_role not in policy.allowed_roles:
            record_audit(
                action="MCP_TOOL_DENIED",
                resource_type="MCP_TOOL",
                user_role=effective_role,
                user_id=user_id,
                resource_id=tool_name,
                status="DENIED",
                details={
                    "tool": tool_name,
                    "effective_role": effective_role,
                    "raw_role": ctx["raw_role"],
                    "user_status": ctx["user_status"],
                },
            )
            return {
                "status": "permission_denied",
                "authorized": False,
                "tool": tool_name,
                "effective_role": effective_role,
                "error": (
                    f"Role '{effective_role}' is not authorized to execute "
                    f"privileged MCP tool '{tool_name}'."
                ),
            }

        # Validate arguments strictly (extra="forbid" rejects spoofed user_role / user_department)
        candidate_args = dict(raw_arguments or {})

        try:
            validated = policy.args_schema.model_validate(candidate_args)
        except ValidationError as exc:
            record_audit(
                action="MCP_TOOL_INVALID_ARGS",
                resource_type="MCP_TOOL",
                user_role=effective_role,
                user_id=user_id,
                resource_id=tool_name,
                status="FAILED",
                details={"tool": tool_name, "error": str(exc)[:300]},
            )
            return {
                "status": "invalid_arguments",
                "authorized": True,
                "tool": tool_name,
                "error": "Tool arguments failed schema validation.",
            }

        exec_args = validated.model_dump()
        if policy.inject_identity:
            identity_map = {
                "user_role": effective_role,
                "user_department": ctx["department"],
                "user_district": ctx.get("district"),
                "user_id": user_id,
            }
            for field in policy.identity_fields:
                exec_args[field] = identity_map.get(field)

        try:
            async with create_client_server_memory_streams() as (client_streams, server_streams):
                async with anyio.create_task_group() as tg:
                    tg.start_soon(
                        mcp_server._lowlevel_server.run,
                        server_streams[0],
                        server_streams[1],
                        mcp_server._lowlevel_server.create_initialization_options(),
                    )
                    async with ClientSession(client_streams[0], client_streams[1]) as session:
                        await session.initialize()
                        mcp_result = await session.call_tool(tool_name, exec_args)
                    tg.cancel_scope.cancel()
        except Exception as exc:
            record_audit(
                action="MCP_TOOL_ERROR",
                resource_type="MCP_TOOL",
                user_role=effective_role,
                user_id=user_id,
                resource_id=tool_name,
                status="FAILED",
                details={"tool": tool_name, "error": str(exc)[:300]},
            )
            return {
                "status": "execution_error",
                "authorized": True,
                "tool": tool_name,
                "error": f"MCP execution failed: {exc}",
            }

        elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
        payload = _parse_tool_result(mcp_result)

        record_audit(
            action="MCP_TOOL_EXECUTED",
            resource_type="MCP_TOOL",
            user_role=effective_role,
            user_id=user_id,
            resource_id=tool_name,
            status="ERROR" if getattr(mcp_result, "is_error", False) else "SUCCESS",
            details={
                "tool": tool_name,
                "domain": policy.domain,
                "result_status": payload.get("status", "ok"),
                "latency_ms": elapsed_ms,
            },
        )

        return {
            "status": "ok" if not getattr(mcp_result, "is_error", False) else "tool_error",
            "authorized": True,
            "tool": tool_name,
            "domain": policy.domain,
            "effective_role": effective_role,
            "latency_ms": elapsed_ms,
            "data": payload,
        }


mcp_gateway = MCPPolicyGateway()
