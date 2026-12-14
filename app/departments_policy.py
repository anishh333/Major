"""
HYBO-CityInsideOut: Department Responsibility, Jurisdiction & RBAC Policy Matrix
Enforces strict departmental and territorial isolation across:
- CivicConnect triage categories
- Telangana district jurisdictions (e.g., TSSPDCL vs TSNPDCL)
- Urban Digital Twin domains
- Official SLA guidance
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, FrozenSet, Optional, Tuple


TSSPDCL_DISTRICTS: FrozenSet[str] = frozenset({
    "Hyderabad",
    "Rangareddy",
    "Medchal-Malkajgiri",
    "Vikarabad",
    "Mahabubnagar",
    "Nalgonda",
    "Nagarkurnool",
    "Wanaparthy",
    "Jogulamba Gadwal",
    "Suryapet",
    "Yadadri Bhuvanagiri",
    "Sangareddy",
    "Medak",
    "Siddipet",
    "Narayanpet",
})

TSNPDCL_DISTRICTS: FrozenSet[str] = frozenset({
    "Adilabad",
    "Bhadradri Kothagudem",
    "Hanumakonda",
    "Jagtial",
    "Jangaon",
    "Jayashankar Bhupalpally",
    "Kamareddy",
    "Karimnagar",
    "Khammam",
    "Kumuram Bheem Asifabad",
    "Mahabubabad",
    "Mancherial",
    "Mulugu",
    "Nirmal",
    "Nizamabad",
    "Peddapalli",
    "Rajanna Sircilla",
    "Warangal",
})

GHMC_DISTRICTS: FrozenSet[str] = frozenset({
    "Hyderabad",
    "Rangareddy",
    "Medchal-Malkajgiri",
    "Sangareddy",
})


@dataclass(frozen=True)
class DepartmentPolicy:
    code: str
    name: str
    civic_categories: Tuple[str, ...]
    allowed_districts: Optional[FrozenSet[str]]  # None means all 33 districts
    twin_domains: Tuple[str, ...]
    helpline: str
    sla_guidance: str
    allowed_scenarios: Tuple[str, ...]


DEPARTMENT_POLICIES: Dict[str, DepartmentPolicy] = {
    "Southern Power Distribution Company of Telangana": DepartmentPolicy(
        code="TSSPDCL",
        name="Southern Power Distribution Company of Telangana",
        civic_categories=("electricity", "streetlights"),
        allowed_districts=TSSPDCL_DISTRICTS,
        twin_domains=("power", "environment"),
        helpline="1912",
        sla_guidance=(
            "TSSPDCL Service SLAs: Fuse-off calls 4h (urban) / 8h (rural); "
            "distribution transformer replacement 24h (urban); faulty meter replacement 7 working days. "
            "Life-safety hazards (fallen wires/sparking) require immediate isolation via 1912."
        ),
        allowed_scenarios=(
            "heavy_monsoon_feeder_trip",
            "peak_summer_transformer_load",
            "substation_fault_cascade",
        ),
    ),
    "Northern Power Distribution Company of Telangana": DepartmentPolicy(
        code="TSNPDCL",
        name="Northern Power Distribution Company of Telangana",
        civic_categories=("electricity",),
        allowed_districts=TSNPDCL_DISTRICTS,
        twin_domains=("power", "environment"),
        helpline="1800-425-0028",
        sla_guidance=(
            "TSNPDCL Operations: Northern Telangana 33/11kV feeder monitoring and "
            "consumer restoral dispatch. Escalate live-wire hazards to 1800-425-0028 / 1912."
        ),
        allowed_scenarios=(
            "heavy_monsoon_feeder_trip",
            "peak_summer_transformer_load",
        ),
    ),
    "Hyderabad Metropolitan Water Supply & Sewerage Board": DepartmentPolicy(
        code="HMWSSB",
        name="Hyderabad Metropolitan Water Supply & Sewerage Board",
        civic_categories=("water", "drainage"),
        allowed_districts=GHMC_DISTRICTS,
        twin_domains=("water", "environment"),
        helpline="155313",
        sla_guidance=(
            "HMWSSB Service SLAs: Dial-a-Tanker delivery within 12 hours; "
            "emergency sewerage & pipeline leak dispatch via 155313 / 155304."
        ),
        allowed_scenarios=(
            "supply_main_burst",
            "reservoir_low_level",
        ),
    ),
    "Greater Hyderabad Municipal Corporation": DepartmentPolicy(
        code="GHMC",
        name="Greater Hyderabad Municipal Corporation",
        civic_categories=("roads", "streetlights", "garbage", "drainage"),
        allowed_districts=GHMC_DISTRICTS,
        twin_domains=("environment", "civic_hotspots"),
        helpline="040-21111111",
        sla_guidance=(
            "GHMC Municipal Operations & DREMC-2026: Monsoon nala/underpass dewatering, "
            "pothole & streetlight repair, and solid waste clearance (040-21111111)."
        ),
        allowed_scenarios=(
            "urban_flash_flood_50mm",
            "drainage_choke_monsoon",
        ),
    ),
    "Telangana Transport Department": DepartmentPolicy(
        code="TRANSPORT",
        name="Telangana Transport Department",
        civic_categories=("roads",),
        allowed_districts=None,
        twin_domains=("transport", "environment"),
        helpline="040-23370081",
        sla_guidance=(
            "Telangana RTA Enforcement SOP (RTA-ENF-2026): School bus fitness & 60 kmph "
            "speed-governor checks, border checkpost weighbridge alerts (040-23370081)."
        ),
        allowed_scenarios=(
            "highway_fog_monsoon_diversion",
        ),
    ),
}


def get_department_policy(department: Optional[str]) -> Optional[DepartmentPolicy]:
    if not department:
        return None
    clean = department.strip()
    if clean in DEPARTMENT_POLICIES:
        return DEPARTMENT_POLICIES[clean]
    for policy in DEPARTMENT_POLICIES.values():
        if policy.code.lower() == clean.lower() or policy.name.lower() == clean.lower():
            return policy
    return None


def is_district_authorized(
    user_role: str,
    department: Optional[str],
    assigned_district: Optional[str],
    target_district: str,
) -> Tuple[bool, str]:
    """
    Verify both utility territory (e.g. TSSPDCL vs TSNPDCL) and the official's
    assigned jurisdiction district. Admins can access any Telangana district.
    """
    if user_role == "ADMIN":
        return True, "Admin statewide clearance"

    if user_role != "OFFICIAL":
        return False, "Verified official or admin role required."

    policy = get_department_policy(department)
    if not policy:
        return False, f"Department '{department or 'Unassigned'}' has no configured operational policy."

    target_clean = target_district.strip()
    if policy.allowed_districts is not None:
        if not any(d.lower() == target_clean.lower() for d in policy.allowed_districts):
            return (
                False,
                f"District '{target_clean}' is outside {policy.code} territorial jurisdiction.",
            )

    if assigned_district and assigned_district.strip().lower() not in ("all telangana", "all"):
        if assigned_district.strip().lower() != target_clean.lower():
            return (
                False,
                f"Official account is scoped to '{assigned_district}', not '{target_clean}'.",
            )

    return True, "Authorized"
