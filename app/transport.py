"""
Transportation intelligence provider tools for HYBO.

Providers are intentionally separated from the LLM and RAG pipeline.  Live
provider calls require explicit configuration and every result carries source
and freshness metadata.
"""

from __future__ import annotations

import math
import threading
import time
from datetime import datetime, timezone
from typing import Dict, List, Tuple

import httpx

from app.config import settings


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


TRANSPORT_OFFICIAL_SOURCES = {
    "transport_department": "https://transport.telangana.gov.in",
    "tgsrtc": "https://www.tgsrtc.telangana.gov.in",
    "metro": "https://www.ltmetro.com",
    "railways": "https://www.irctc.co.in",
    "nhai": "https://nhai.gov.in",
    "morth": "https://morth.nic.in",
    "fuel": "https://ppac.gov.in",
}


TRANSPORT_DEPARTMENTS = [
    {
        "code": "TGSRTC",
        "name": "Telangana State Road Transport Corporation",
        "category": "bus",
        "portal_url": TRANSPORT_OFFICIAL_SOURCES["tgsrtc"],
        "helpline": "040-69440000",
    },
    {
        "code": "HMRL",
        "name": "Hyderabad Metro Rail Limited",
        "category": "metro",
        "portal_url": TRANSPORT_OFFICIAL_SOURCES["metro"],
        "helpline": "040-23332555",
    },
    {
        "code": "TRANSPORT",
        "name": "Telangana Transport Department",
        "category": "rta",
        "portal_url": TRANSPORT_OFFICIAL_SOURCES["transport_department"],
        "helpline": "040-23370081",
    },
]


# Representative public interchange and terminal locations.  These coordinates
# are suitable for map presentation but should not be described as a complete
# station inventory or used for authoritative route geometry.
HYDERABAD_TRANSPORT_POINTS = [
    {"id": "hmrl-miyapur", "name": "Miyapur Metro Station", "type": "metro_station",
     "latitude": 17.4965, "longitude": 78.3578, "source": "Hyderabad Metro Rail",
     "source_url": TRANSPORT_OFFICIAL_SOURCES["metro"], "layer": "metro"},
    {"id": "hmrl-ameerpet", "name": "Ameerpet Metro Station", "type": "metro_interchange",
     "latitude": 17.4375, "longitude": 78.4482, "source": "Hyderabad Metro Rail",
     "source_url": TRANSPORT_OFFICIAL_SOURCES["metro"], "layer": "metro"},
    {"id": "hmrl-mgbs", "name": "Mahathma Gandhi Bus Station Metro", "type": "metro_station",
     "latitude": 17.3825, "longitude": 78.4841, "source": "Hyderabad Metro Rail",
     "source_url": TRANSPORT_OFFICIAL_SOURCES["metro"], "layer": "metro"},
    {"id": "hmrl-lbnagar", "name": "LB Nagar Metro Station", "type": "metro_station",
     "latitude": 17.3514, "longitude": 78.5502, "source": "Hyderabad Metro Rail",
     "source_url": TRANSPORT_OFFICIAL_SOURCES["metro"], "layer": "metro"},
    {"id": "hmrl-raidurg", "name": "Raidurg Metro Station", "type": "metro_station",
     "latitude": 17.4295, "longitude": 78.3897, "source": "Hyderabad Metro Rail",
     "source_url": TRANSPORT_OFFICIAL_SOURCES["metro"], "layer": "metro"},
    {"id": "hmrl-jbs", "name": "JBS Parade Ground Metro", "type": "metro_interchange",
     "latitude": 17.4435, "longitude": 78.5019, "source": "Hyderabad Metro Rail",
     "source_url": TRANSPORT_OFFICIAL_SOURCES["metro"], "layer": "metro"},
    {"id": "rgia", "name": "Rajiv Gandhi International Airport", "type": "airport",
     "latitude": 17.2403, "longitude": 78.4294, "source": "AAI / airport operator",
     "source_url": "https://www.hyderabad.aero", "layer": "airport"},
    {"id": "tgsrtc-mgbs", "name": "Mahathma Gandhi Bus Station", "type": "bus_terminal",
     "latitude": 17.3799, "longitude": 78.4847, "source": "TGSRTC",
     "source_url": TRANSPORT_OFFICIAL_SOURCES["tgsrtc"], "layer": "bus"},
    {"id": "tgsrtc-jbs", "name": "Jubilee Bus Station", "type": "bus_terminal",
     "latitude": 17.4436, "longitude": 78.5008, "source": "TGSRTC",
     "source_url": TRANSPORT_OFFICIAL_SOURCES["tgsrtc"], "layer": "bus"},
]


class TransportationTools:
    """Small MCP-style tool registry with typed names and source metadata."""

    def __init__(self) -> None:
        self._station_cache: Dict[Tuple[float, float, int], Tuple[float, Dict[str, object]]] = {}
        self._station_cache_lock = threading.Lock()

    def list_tools(self) -> List[Dict[str, object]]:
        return [
            {"name": "get_fuel_prices", "status": "provider_required",
             "description": "Retrieve authorized petrol, diesel, CNG or LPG prices."},
            {"name": "get_nearby_fuel_stations", "status": "osm_configured",
             "description": "Find mapped fuel stations near coordinates through OpenStreetMap Overpass."},
            {"name": "get_ev_charging_stations", "status": "osm_or_provider_configured",
             "description": "Find EV charging stations from an authorized provider or OpenStreetMap Overpass."},
            {"name": "get_transport_routes", "status": "static_or_provider",
             "description": "Retrieve transit or road route information."},
            {"name": "get_bus_information", "status": "static",
             "description": "Retrieve TGSRTC agency and terminal information."},
            {"name": "get_metro_information", "status": "representative_static",
             "description": "Retrieve representative Hyderabad Metro locations."},
            {"name": "get_railway_information", "status": "official_link_only",
             "description": "Return official Indian Railways/IRCTC source guidance."},
            {"name": "get_traffic_conditions", "status": "provider_required",
             "description": "Retrieve authorized traffic incidents or advisories."},
            {"name": "get_route_distance_and_duration", "status": "configured",
             "description": "Calculate a road route using a configured routing provider."},
            {"name": "get_toll_information", "status": "provider_required",
             "description": "Retrieve toll rates from an authorized toll/road provider."},
            {"name": "get_transport_department_services", "status": "implemented",
             "description": "Retrieve RTA, SARATHI and transport department guidance."},
            {"name": "search_transport_government_orders", "status": "ingestion_required",
             "description": "Search indexed official transport documents and orders."},
            {"name": "get_transport_budget_data", "status": "ingestion_required",
             "description": "Search indexed transport budget and expenditure records."},
            {"name": "search_transport_projects", "status": "ingestion_required",
             "description": "Search indexed transport infrastructure projects."},
            {"name": "get_transport_statistics", "status": "ingestion_required",
             "description": "Search indexed official transport statistics."},
        ]

    def get_fuel_prices(self, location: str = "Hyderabad") -> Dict[str, object]:
        provider_url = settings.FUEL_PRICE_PROVIDER_URL.strip()
        if provider_url:
            try:
                with httpx.Client(timeout=8.0) as client:
                    response = client.get(provider_url, params={"location": location})
                    response.raise_for_status()
                    payload = response.json()
                if not isinstance(payload, dict):
                    raise ValueError("Fuel provider must return a JSON object.")
                prices = payload.get("prices")
                if not isinstance(prices, list):
                    raise ValueError("Fuel provider must return a 'prices' list.")
                return {
                    "status": "ok",
                    "location": payload.get("location", location),
                    "prices": prices,
                    "source": payload.get("source", {"url": provider_url}),
                    "retrieved_at": utc_now(),
                    "effective_at": payload.get("effective_at"),
                    "freshness": "provider data; verify effective_at",
                }
            except (httpx.HTTPError, ValueError, TypeError) as exc:
                return {
                    "status": "provider_error",
                    "reason": f"Configured fuel-price provider returned invalid or unavailable data: {exc}",
                    "location": location,
                    "source": {"url": provider_url},
                    "retrieved_at": utc_now(),
                    "freshness": "unavailable",
                }
        return {
            "status": "unavailable",
            "reason": "No authorized live fuel-price provider is configured.",
            "location": location,
            "data": [],
            "source": {"name": "Petroleum Planning and Analysis Cell",
                       "url": TRANSPORT_OFFICIAL_SOURCES["fuel"]},
            "retrieved_at": utc_now(),
            "freshness": "live unavailable",
        }

    def _query_overpass_amenities(
        self,
        amenity: str,
        default_name: str,
        latitude: float,
        longitude: float,
        radius_m: int = 5000,
        disclaimer: str = "OSM listings may be incomplete or outdated. Confirm availability before travelling.",
    ) -> Dict[str, object]:
        radius_m = max(100, min(int(radius_m), 5000))
        cache_key = (amenity, round(latitude, 4), round(longitude, 4), radius_m)
        with self._station_cache_lock:
            cached = self._station_cache.get(cache_key)
            if cached and time.monotonic() - cached[0] < 120:
                return dict(cached[1])

        query = (
            "[out:json][timeout:10];("
            f"node(around:{radius_m},{latitude},{longitude})[amenity={amenity}];"
            f"way(around:{radius_m},{latitude},{longitude})[amenity={amenity}];"
            f"relation(around:{radius_m},{latitude},{longitude})[amenity={amenity}];"
            ");out center tags 50;"
        )
        try:
            with httpx.Client(
                timeout=12.0,
                headers={"User-Agent": "HYBO-CityInsideOut/1.0 (Telangana public transport information)"},
            ) as client:
                response = client.post(settings.OVERPASS_API_URL, data={"data": query})
                response.raise_for_status()
                payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            return {
                "status": "provider_error",
                "reason": f"OpenStreetMap {amenity} lookup is temporarily unavailable: {exc}",
                "latitude": latitude,
                "longitude": longitude,
                "radius_m": radius_m,
                "stations": [],
                "source": {"name": "OpenStreetMap contributors",
                           "url": "https://www.openstreetmap.org/copyright"},
                "retrieved_at": utc_now(),
                "freshness": "lookup unavailable",
            }

        if not isinstance(payload, dict) or not isinstance(payload.get("elements"), list):
            return {
                "status": "provider_error",
                "reason": "OpenStreetMap returned an unexpected response format.",
                "latitude": latitude,
                "longitude": longitude,
                "radius_m": radius_m,
                "stations": [],
                "source": {"name": "OpenStreetMap contributors",
                           "url": "https://www.openstreetmap.org/copyright"},
                "retrieved_at": utc_now(),
                "freshness": "lookup unavailable",
            }

        stations = []
        for element in payload.get("elements", []):
            if not isinstance(element, dict):
                continue
            tags = element.get("tags", {})
            if not isinstance(tags, dict):
                tags = {}
            center = element.get("center", {})
            if not isinstance(center, dict):
                center = {}
            station_lat = element.get("lat", center.get("lat"))
            station_lon = element.get("lon", center.get("lon"))
            if station_lat is None or station_lon is None:
                continue
            try:
                station_lat = float(station_lat)
                station_lon = float(station_lon)
            except (TypeError, ValueError):
                continue
            station = {
                "name": tags.get("name") or tags.get("brand") or tags.get("operator") or default_name,
                "brand": tags.get("brand"),
                "operator": tags.get("operator"),
                "address": ", ".join(filter(None, [
                    tags.get("addr:street"),
                    tags.get("addr:suburb"),
                    tags.get("addr:city"),
                ])) or None,
                "latitude": station_lat,
                "longitude": station_lon,
                "distance_meters": round(self._distance_meters(
                    latitude, longitude, station_lat, station_lon
                )),
                "osm_url": f"https://www.openstreetmap.org/{element.get('type')}/{element.get('id')}",
            }
            stations.append(station)

        stations.sort(key=lambda station: station["distance_meters"])
        result = {
            "status": "ok" if stations else "no_results",
            "latitude": latitude,
            "longitude": longitude,
            "radius_m": radius_m,
            "stations": stations[:10],
            "source": {"name": "OpenStreetMap contributors",
                       "url": "https://www.openstreetmap.org/copyright"},
            "retrieved_at": utc_now(),
            "freshness": "retrieved from OSM; completeness and operating status not guaranteed",
            "disclaimer": disclaimer,
        }
        with self._station_cache_lock:
            self._station_cache[cache_key] = (time.monotonic(), result)
        return result

    def get_nearby_fuel_stations(self, latitude: float, longitude: float,
                                 radius_m: int = 5000) -> Dict[str, object]:
        return self._query_overpass_amenities(
            amenity="fuel",
            default_name="Fuel station",
            latitude=latitude,
            longitude=longitude,
            radius_m=radius_m,
            disclaimer="OSM listings may be incomplete or outdated. Confirm the station is open and sells the required fuel before travelling.",
        )

    @staticmethod
    def _distance_meters(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
        earth_radius = 6_371_000
        phi1, phi2 = math.radians(lat1), math.radians(lat2)
        d_phi = math.radians(lat2 - lat1)
        d_lambda = math.radians(lon2 - lon1)
        haversine = (
            math.sin(d_phi / 2) ** 2
            + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
        )
        return earth_radius * 2 * math.atan2(math.sqrt(haversine), math.sqrt(1 - haversine))

    def get_ev_charging_stations(self, latitude: float, longitude: float,
                                 radius_m: int = 5000) -> Dict[str, object]:
        provider_url = getattr(settings, "EV_CHARGING_PROVIDER_URL", "").strip()
        if provider_url:
            try:
                with httpx.Client(timeout=8.0) as client:
                    response = client.get(
                        provider_url,
                        params={"latitude": latitude, "longitude": longitude, "radius_m": radius_m},
                    )
                    response.raise_for_status()
                    payload = response.json()
                if isinstance(payload, dict):
                    payload.setdefault("retrieved_at", utc_now())
                    payload.setdefault("source", {"url": provider_url})
                    return payload
            except (httpx.HTTPError, ValueError, TypeError) as exc:
                return {
                    "status": "provider_error",
                    "reason": f"Configured EV charging provider failed: {exc}",
                    "latitude": latitude,
                    "longitude": longitude,
                    "radius_m": radius_m,
                    "stations": [],
                    "source": {"url": provider_url},
                    "retrieved_at": utc_now(),
                    "freshness": "unavailable",
                }
        return self._query_overpass_amenities(
            amenity="charging_station",
            default_name="EV charging station",
            latitude=latitude,
            longitude=longitude,
            radius_m=radius_m,
            disclaimer="OSM EV charging listings may be incomplete or outdated. Verify connector compatibility and operational status before travelling.",
        )

    def get_bus_information(self) -> Dict[str, object]:
        terminals = [p for p in HYDERABAD_TRANSPORT_POINTS if p["type"] == "bus_terminal"]
        return {
            "status": "partial_static",
            "agency": "Telangana State Road Transport Corporation",
            "source_url": TRANSPORT_OFFICIAL_SOURCES["tgsrtc"],
            "terminals": terminals,
            "retrieved_at": utc_now(),
            "freshness": "static/representative",
        }

    def get_metro_information(self) -> Dict[str, object]:
        stations = [p for p in HYDERABAD_TRANSPORT_POINTS if p["type"].startswith("metro")]
        return {
            "status": "representative_static",
            "agency": "Hyderabad Metro Rail Limited",
            "source_url": TRANSPORT_OFFICIAL_SOURCES["metro"],
            "stations": stations,
            "disclaimer": "Representative map locations only; verify fares, routes and service changes officially.",
            "retrieved_at": utc_now(),
            "freshness": "static/representative",
        }

    def get_transport_department_services(self) -> Dict[str, object]:
        return {
            "status": "static",
            "services": [
                {"name": "Learner's Licence", "portal": "https://sarathi.parivahan.gov.in"},
                {"name": "Driving Licence", "portal": "https://sarathi.parivahan.gov.in"},
                {"name": "Vehicle Registration and related RTA services",
                 "portal": "https://transport.telangana.gov.in"},
                {"name": "VAHAN services",
                 "portal": "https://vahan.parivahan.gov.in"},
            ],
            "source_url": TRANSPORT_OFFICIAL_SOURCES["transport_department"],
            "retrieved_at": utc_now(),
            "freshness": "official portal reference",
        }

    def get_transport_map(self) -> Dict[str, object]:
        return {
            "status": "representative_static",
            "center": [17.3850, 78.4867],
            "zoom": 10,
            "points": HYDERABAD_TRANSPORT_POINTS,
            "providers": {
                "basemap": "OpenStreetMap",
                "map_engine": "MapLibre GL JS",
                "attribution": "Map data contributors",
            },
            "retrieved_at": utc_now(),
        }

    async def get_route_distance_and_duration(
        self, origin_latitude: float, origin_longitude: float,
        destination_latitude: float, destination_longitude: float
    ) -> Dict[str, object]:
        provider_url = getattr(settings, "ROUTE_PROVIDER_URL", "").strip()
        if not provider_url:
            return {
                "status": "unavailable",
                "reason": "No configured route provider. Configure ROUTE_PROVIDER_URL.",
                "provider": "none",
                "retrieved_at": utc_now(),
                "freshness": "live unavailable",
            }

        url = (
            f"{provider_url.rstrip('/')}/route/v1/driving/"
            f"{origin_longitude},{origin_latitude};{destination_longitude},{destination_latitude}"
            "?overview=full&geometries=geojson&steps=true"
        )
        try:
            async with httpx.AsyncClient(timeout=12.0) as client:
                response = await client.get(url)
                response.raise_for_status()
                payload = response.json()
        except Exception as exc:
            return {
                "status": "provider_error",
                "reason": "Route provider request failed.",
                "error": str(exc),
                "provider": provider_url,
                "retrieved_at": utc_now(),
            }

        routes = payload.get("routes", [])
        if not routes:
            return {"status": "no_route", "provider": provider_url,
                    "retrieved_at": utc_now()}

        route = routes[0]
        return {
            "status": "ok",
            "provider": provider_url,
            "distance_meters": route.get("distance"),
            "duration_seconds": route.get("duration"),
            "geometry": route.get("geometry"),
            "retrieved_at": utc_now(),
            "freshness": "live",
        }


transport_tools = TransportationTools()
