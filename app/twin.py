"""
HYBO-CityInsideOut: Urban Digital Twin (UDT) Telemetry & Spatial Fusion Engine
Unifies four urban infrastructure domains (Paper Section IV-E):
1. Environment & Weather/AQI (live Open-Meteo API, zero API key required, with resilient fallback)
2. Water Supply Infrastructure (authorized feed or representative HMWSSB reservoir zones)
3. Electricity Grid Nodes (authorized feed or representative TSSPDCL substations)
4. CivicConnect Anonymized Complaint Hotspots (live SQLite aggregation, zero PII)
+ Transport & Mobility markers from app/transport.py
"""

from __future__ import annotations

import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import httpx

from app.config import settings
from app.database import db
from app.transport import HYDERABAD_TRANSPORT_POINTS, TRANSPORT_OFFICIAL_SOURCES


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


# Representative public infrastructure anchor nodes in Hyderabad metropolitan region.
# Coordinates & names are public landmarks; operational metrics are explicitly tagged
# as representative telemetry unless an authorized WATER_FEED_URL / POWER_FEED_URL is set.
WATER_INFRASTRUCTURE_NODES: List[Dict[str, Any]] = [
    {
        "id": "water-osmansagar",
        "name": "Osmansagar (Gandipet) Reservoir",
        "domain": "water",
        "agency": "HMWSSB",
        "latitude": 17.3756,
        "longitude": 78.2994,
        "capacity_tmc": 3.90,
        "status": "normal",
        "helpline": "155313",
        "source_url": "https://www.hyderabadwater.gov.in",
    },
    {
        "id": "water-himayatsagar",
        "name": "Himayatsagar Reservoir",
        "domain": "water",
        "agency": "HMWSSB",
        "latitude": 17.3264,
        "longitude": 78.3636,
        "capacity_tmc": 2.97,
        "status": "normal",
        "helpline": "155313",
        "source_url": "https://www.hyderabadwater.gov.in",
    },
    {
        "id": "water-manjeera-hub",
        "name": "Manjeera Water Treatment & Distribution Hub",
        "domain": "water",
        "agency": "HMWSSB",
        "latitude": 17.4932,
        "longitude": 78.3489,
        "capacity_tmc": 1.50,
        "status": "normal",
        "helpline": "155313",
        "source_url": "https://www.hyderabadwater.gov.in",
    },
    {
        "id": "water-asifnagar",
        "name": "Asifnagar Filter Beds",
        "domain": "water",
        "agency": "HMWSSB",
        "latitude": 17.3911,
        "longitude": 78.4423,
        "capacity_tmc": 0.45,
        "status": "normal",
        "helpline": "155313",
        "source_url": "https://www.hyderabadwater.gov.in",
    },
]

POWER_INFRASTRUCTURE_NODES: List[Dict[str, Any]] = [
    {
        "id": "power-mint-compound",
        "name": "TSSPDCL Mint Compound Control Hub",
        "domain": "power",
        "agency": "TSSPDCL",
        "latitude": 17.4052,
        "longitude": 78.4682,
        "voltage_kv": "132/33 kV",
        "status": "operational",
        "helpline": "1912",
        "source_url": "https://www.tgsouthernpower.org/",
    },
    {
        "id": "power-madhapur",
        "name": "Madhapur HITEC Grid Substation",
        "domain": "power",
        "agency": "TSSPDCL",
        "latitude": 17.4483,
        "longitude": 78.3915,
        "voltage_kv": "220/132 kV",
        "status": "operational",
        "helpline": "1912",
        "source_url": "https://www.tgsouthernpower.org/",
    },
    {
        "id": "power-erragadda",
        "name": "Erragadda EHT Substation",
        "domain": "power",
        "agency": "TSSPDCL",
        "latitude": 17.4526,
        "longitude": 78.4342,
        "voltage_kv": "220/132 kV",
        "status": "operational",
        "helpline": "1912",
        "source_url": "https://www.tgsouthernpower.org/",
    },
    {
        "id": "power-lbnagar",
        "name": "LB Nagar Distribution Substation",
        "domain": "power",
        "agency": "TSSPDCL",
        "latitude": 17.3457,
        "longitude": 78.5522,
        "voltage_kv": "132/33 kV",
        "status": "operational",
        "helpline": "1912",
        "source_url": "https://www.tgsouthernpower.org/",
    },
]

# Approximate centroids for mapping anonymized district civic hotspots
DISTRICT_CENTROIDS: Dict[str, tuple[float, float]] = {
    "Hyderabad": (17.3850, 78.4867),
    "Rangareddy": (17.2915, 78.3812),
    "Medchal-Malkajgiri": (17.5200, 78.5000),
    "Sangareddy": (17.6194, 78.0867),
    "Warangal": (17.9689, 79.5941),
    "Hanumakonda": (18.0000, 79.5500),
    "Karimnagar": (18.4386, 79.1288),
    "Nizamabad": (18.6725, 78.0941),
    "Khammam": (17.2473, 80.1514),
    "Nalgonda": (17.0575, 79.2684),
}


class UrbanDigitalTwinEngine:
    """Fuses live environmental APIs, infrastructure feeds, and anonymized civic hotspots."""

    def __init__(self) -> None:
        self._env_cache: Dict[tuple[float, float], tuple[float, Dict[str, Any]]] = {}
        self._cache_lock = threading.Lock()

    def get_environment_telemetry(
        self,
        latitude: float = 17.3850,
        longitude: float = 78.4867,
    ) -> Dict[str, Any]:
        """Fetch live weather + AQI from Open-Meteo (free, no API key) with 5-min cache."""
        cache_key = (round(latitude, 2), round(longitude, 2))
        with self._cache_lock:
            cached = self._env_cache.get(cache_key)
            if cached and time.monotonic() - cached[0] < 300:
                return dict(cached[1])

        weather_data: Dict[str, Any] = {}
        aqi_data: Dict[str, Any] = {}
        live_ok = False

        try:
            with httpx.Client(timeout=6.0) as client:
                w_resp = client.get(
                    "https://api.open-meteo.com/v1/forecast",
                    params={
                        "latitude": latitude,
                        "longitude": longitude,
                        "current": "temperature_2m,relative_humidity_2m,precipitation,wind_speed_10m",
                        "timezone": "Asia/Kolkata",
                    },
                )
                if w_resp.status_code == 200:
                    weather_data = w_resp.json().get("current", {})
                    live_ok = bool(weather_data)

                a_resp = client.get(
                    "https://air-quality-api.open-meteo.com/v1/air-quality",
                    params={
                        "latitude": latitude,
                        "longitude": longitude,
                        "current": "us_aqi,pm2_5,pm10",
                        "timezone": "Asia/Kolkata",
                    },
                )
                if a_resp.status_code == 200:
                    aqi_data = a_resp.json().get("current", {})
                    live_ok = live_ok or bool(aqi_data)
        except Exception:
            live_ok = False

        if live_ok:
            us_aqi = aqi_data.get("us_aqi")
            rain_mm = weather_data.get("precipitation", 0.0) or 0.0
            result = {
                "status": "ok",
                "source_type": "live_api",
                "provider": "Open-Meteo Weather & Air Quality",
                "source_url": "https://open-meteo.com",
                "latitude": latitude,
                "longitude": longitude,
                "temperature_c": weather_data.get("temperature_2m"),
                "humidity_pct": weather_data.get("relative_humidity_2m"),
                "precipitation_mm": rain_mm,
                "wind_kmh": weather_data.get("wind_speed_10m"),
                "us_aqi": us_aqi,
                "pm2_5": aqi_data.get("pm2_5"),
                "pm10": aqi_data.get("pm10"),
                "aqi_category": self._classify_aqi(us_aqi),
                "monsoon_alert": "Heavy rain alert" if rain_mm >= 10 else "Normal",
                "retrieved_at": _utc_now(),
                "freshness": "live Open-Meteo telemetry",
            }
        else:
            result = {
                "status": "unavailable",
                "source_type": "offline_fallback",
                "provider": "Open-Meteo Weather & Air Quality",
                "source_url": "https://open-meteo.com",
                "latitude": latitude,
                "longitude": longitude,
                "reason": "Live environmental telemetry could not be reached right now.",
                "aqi_category": "Unavailable",
                "monsoon_alert": "Unavailable",
                "retrieved_at": _utc_now(),
                "freshness": "live unavailable",
            }

        with self._cache_lock:
            self._env_cache[cache_key] = (time.monotonic(), result)
        return result

    @staticmethod
    def _classify_aqi(aqi: Optional[float]) -> str:
        if aqi is None:
            return "Unavailable"
        if aqi <= 50:
            return "Good"
        if aqi <= 100:
            return "Moderate"
        if aqi <= 150:
            return "Unhealthy for Sensitive Groups"
        if aqi <= 200:
            return "Unhealthy"
        return "Very Unhealthy"

    def get_water_twin_state(self) -> Dict[str, Any]:
        feed_url = getattr(settings, "WATER_FEED_URL", "").strip()
        if feed_url:
            try:
                with httpx.Client(timeout=6.0) as client:
                    resp = client.get(feed_url)
                    resp.raise_for_status()
                    payload = resp.json()
                if isinstance(payload, dict) and isinstance(payload.get("nodes"), list):
                    return {
                        "status": "ok",
                        "source_type": "live_api",
                        "source_url": feed_url,
                        "nodes": payload["nodes"],
                        "retrieved_at": _utc_now(),
                        "freshness": "authorized water feed",
                    }
            except Exception:
                pass

        return {
            "status": "ok",
            "source_type": "representative_telemetry",
            "agency": "HMWSSB",
            "helpline": "155313",
            "source_url": "https://www.hyderabadwater.gov.in",
            "nodes": WATER_INFRASTRUCTURE_NODES,
            "summary": f"{len(WATER_INFRASTRUCTURE_NODES)} HMWSSB supply anchors monitored (representative baseline).",
            "retrieved_at": _utc_now(),
            "freshness": "representative reference nodes (configure WATER_FEED_URL for live SCADA)",
        }

    def get_power_twin_state(self) -> Dict[str, Any]:
        feed_url = getattr(settings, "POWER_FEED_URL", "").strip()
        if feed_url:
            try:
                with httpx.Client(timeout=6.0) as client:
                    resp = client.get(feed_url)
                    resp.raise_for_status()
                    payload = resp.json()
                if isinstance(payload, dict) and isinstance(payload.get("nodes"), list):
                    return {
                        "status": "ok",
                        "source_type": "live_api",
                        "source_url": feed_url,
                        "nodes": payload["nodes"],
                        "retrieved_at": _utc_now(),
                        "freshness": "authorized power feed",
                    }
            except Exception:
                pass

        return {
            "status": "ok",
            "source_type": "representative_telemetry",
            "agency": "TSSPDCL",
            "helpline": "1912",
            "source_url": "https://www.tgsouthernpower.org/",
            "nodes": POWER_INFRASTRUCTURE_NODES,
            "summary": f"{len(POWER_INFRASTRUCTURE_NODES)} TSSPDCL grid hubs operational (representative baseline).",
            "retrieved_at": _utc_now(),
            "freshness": "representative reference nodes (configure POWER_FEED_URL for live SCADA)",
        }

    def get_civic_hotspots(
        self,
        district: Optional[str] = None,
        allowed_categories: Optional[Tuple[str, ...] | List[str]] = None,
        allowed_districts: Optional[frozenset[str] | set[str]] = None,
    ) -> Dict[str, Any]:
        """
        Aggregate anonymized CivicConnect draft counts by district and category.
        Privacy invariant: Never returns descriptions, user IDs, or exact street addresses.
        """
        all_categories = ("water", "electricity", "roads", "streetlights", "garbage", "drainage")
        visible_categories = tuple(
            c for c in all_categories
            if allowed_categories is None or c in allowed_categories
        )
        by_district: Dict[str, Dict[str, Any]] = {}
        total_reports = 0

        with db.get_connection() as conn:
            rows = conn.execute(
                """
                SELECT district_context, city,
                       water_json, electricity_json, roads_json,
                       streetlights_json, garbage_json, drainage_json
                FROM civicconnect_complaints
                """
            ).fetchall()

        for row in rows:
            dist_name = (row["district_context"] or row["city"] or "Hyderabad").strip() or "Hyderabad"
            if district and dist_name.lower() != district.strip().lower():
                continue
            if allowed_districts is not None and not any(d.lower() == dist_name.lower() for d in allowed_districts):
                continue

            matched_cat = None
            for cat in all_categories:
                if row[f"{cat}_json"]:
                    matched_cat = cat
                    break
            if allowed_categories is not None:
                if matched_cat is None or matched_cat not in visible_categories:
                    continue

            bucket = by_district.setdefault(
                dist_name,
                {
                    "district": dist_name,
                    "total": 0,
                    "categories": {cat: 0 for cat in visible_categories},
                    "latitude": DISTRICT_CENTROIDS.get(dist_name, (17.3850, 78.4867))[0],
                    "longitude": DISTRICT_CENTROIDS.get(dist_name, (17.3850, 78.4867))[1],
                },
            )
            if matched_cat:
                bucket["categories"][matched_cat] += 1
            else:
                bucket["categories"].setdefault("general", 0)
                bucket["categories"]["general"] += 1
            bucket["total"] += 1
            total_reports += 1

        hotspots = sorted(by_district.values(), key=lambda x: x["total"], reverse=True)
        return {
            "status": "ok",
            "total_reports": total_reports,
            "districts_count": len(hotspots),
            "hotspots": hotspots,
            "privacy_note": "Aggregated counts only; citizen text and personal identifiers are excluded.",
            "retrieved_at": _utc_now(),
            "freshness": "live anonymized CivicConnect aggregate",
        }

    def get_overview(
        self,
        latitude: float = 17.3850,
        longitude: float = 78.4867,
        district: str = "Hyderabad",
        domain: str = "all",
    ) -> Dict[str, Any]:
        env = self.get_environment_telemetry(latitude, longitude) if domain in ("all", "environment") else None
        water = self.get_water_twin_state() if domain in ("all", "water") else None
        power = self.get_power_twin_state() if domain in ("all", "power") else None
        hotspots = self.get_civic_hotspots(None if district.lower() == "all" else None) if domain in ("all", "civic_hotspots") else None

        transport = None
        if domain in ("all", "transport"):
            transport = {
                "status": "ok",
                "points": HYDERABAD_TRANSPORT_POINTS,
                "source_url": TRANSPORT_OFFICIAL_SOURCES["tgsrtc"],
                "freshness": "representative public transit nodes",
            }

        markers: List[Dict[str, Any]] = []
        if water:
            markers.extend(
                {
                    "id": n["id"],
                    "name": n["name"],
                    "layer": "water",
                    "type": "water_infrastructure",
                    "latitude": n["latitude"],
                    "longitude": n["longitude"],
                    "source": n["agency"],
                    "source_url": n["source_url"],
                    "detail": f"Capacity {n['capacity_tmc']} TMC • Helpline {n['helpline']}",
                }
                for n in water.get("nodes", [])
            )
        if power:
            markers.extend(
                {
                    "id": n["id"],
                    "name": n["name"],
                    "layer": "power",
                    "type": "power_substation",
                    "latitude": n["latitude"],
                    "longitude": n["longitude"],
                    "source": n["agency"],
                    "source_url": n["source_url"],
                    "detail": f"{n['voltage_kv']} • {n['status']} • Helpline {n['helpline']}",
                }
                for n in power.get("nodes", [])
            )
        if hotspots:
            markers.extend(
                {
                    "id": f"hotspot-{h['district'].lower().replace(' ', '-')}",
                    "name": f"{h['district']} Civic Pulse ({h['total']} drafts)",
                    "layer": "civic",
                    "type": "civic_hotspot",
                    "latitude": h["latitude"],
                    "longitude": h["longitude"],
                    "source": "CivicConnect Aggregate",
                    "source_url": "https://www.telangana.gov.in",
                    "detail": ", ".join(f"{k}: {v}" for k, v in h["categories"].items() if v > 0) or "General civic reports",
                }
                for h in hotspots.get("hotspots", [])
            )

        return {
            "status": "ok",
            "center": [latitude, longitude],
            "district": district,
            "domain": domain,
            "environment": env,
            "water": water,
            "power": power,
            "transport": transport,
            "civic_hotspots": hotspots,
            "twin_markers": markers,
            "retrieved_at": _utc_now(),
        }


twin_engine = UrbanDigitalTwinEngine()
