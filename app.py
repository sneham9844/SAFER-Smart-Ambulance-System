
import os
import uuid
import math
import json
import hashlib
import functools
import http.client
import ipaddress
import re
import socket
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from html import unescape
from html.parser import HTMLParser
from urllib.parse import parse_qs, unquote, urlencode, urlsplit

from dotenv import load_dotenv
from flask import Flask, jsonify, redirect, request, send_from_directory, session
from flask_cors import CORS
from pymongo import MongoClient, DESCENDING
from pymongo.errors import PyMongoError, DuplicateKeyError
from bson import ObjectId
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.exceptions import RequestEntityTooLarge
from travel_time_model import (
    TravelTimeModelError,
    predict_travel_time,
)
from predict_demo_travel_time import predict_demo_travel_time

load_dotenv(override=True)

app = Flask(__name__)

app.config["SECRET_KEY"] = os.getenv("FLASK_SECRET_KEY", "change-this-development-secret")
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024 + 64 * 1024
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

CORS(
    app,
    supports_credentials=True,
    resources={
        r"/*": {
            "origins": [
                re.compile(r"^https?://(?:localhost|127\.0\.0\.1)(?::\d+)?$"),
            ]
        }
    },
)

MAX_PHOTO_SIZE = 5 * 1024 * 1024
MAX_HOSPITAL_SOURCE_BYTES = 2 * 1024 * 1024
app.config["UPLOAD_FOLDER"] = os.path.join(app.root_path, "uploads")
OSRM_ROUTE_URL = "https://router.project-osrm.org/route/v1/driving"
OSRM_TABLE_URL = "https://router.project-osrm.org/table/v1/driving"
NOMINATIM_SEARCH_URL = "https://nominatim.openstreetmap.org/search"
OVERPASS_API_URLS = (
    "https://overpass.private.coffee/api/interpreter",
    "https://overpass-api.de/api/interpreter",
)
DAVANAGERE_BOUNDS = ((14.35, 75.80), (14.58, 76.05))
GOOGLE_MAPS_HOSTS = {
    "google.com",
    "google.co.in",
    "goo.gl",
    "maps.app.goo.gl",
    "maps.google.com",
    "maps.google.co.in",
    "www.google.com",
    "www.google.co.in",
}
DAVANAGERE_CENTER = (
    (DAVANAGERE_BOUNDS[0][0] + DAVANAGERE_BOUNDS[1][0]) / 2,
    (DAVANAGERE_BOUNDS[0][1] + DAVANAGERE_BOUNDS[1][1]) / 2,
)
ACTIVE_ASSIGNMENT_STATUSES = [
    "Assigned", "Accepted", "En Route", "Arrived", "Picked Up",
    "On the Way", "Reached Location", "Patient Picked Up",
]

mongo_uri = os.getenv("MONGO_URI")
if not mongo_uri:
    raise RuntimeError("MONGO_URI is not set. Add it to your .env file.")

client = MongoClient(mongo_uri, serverSelectionTimeoutMS=10000)
db = client["safer_db"]

reports = db["emergency_reports"]
ambulances = db["ambulances"]
assignments = db["assignments"]
hospitals = db["hospitals"]


def now():
    return datetime.now(timezone.utc).isoformat()


def now_datetime():
    return datetime.fromisoformat(now())


def assignment_event_datetime(value):
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def serialize(document):
    if not document:
        return None

    result = dict(document)
    result["id"] = str(result.pop("_id"))
    return result


def ml_prediction_for_record(record):
    try:
        return predict_travel_time(record)
    except TravelTimeModelError:
        app.logger.exception("Could not provide the ML travel-time prediction.")
        return {
            "available": False,
            "status": "unavailable",
            "reason": "The saved Random Forest model is unavailable.",
        }


def demo_ml_prediction_for_record(record):
    try:
        predicted_seconds, feature_names = predict_demo_travel_time(
            road_distance_meters=record.get("roadDistanceMeters"),
            estimated_travel_seconds=record.get("estimatedTravelSeconds"),
            straight_line_km=record.get("straightLineKm"),
        )
        return {
            "available": True,
            "status": "prototype-synthetic",
            "predictedTravelSeconds": round(predicted_seconds, 2),
            "featureNames": feature_names,
            "isRealWorldData": False,
            "message": "Synthetic demonstration only. Not real-world accurate.",
        }
    except (FileNotFoundError, ValueError):
        return {
            "available": False,
            "status": "unavailable",
            "isRealWorldData": False,
            "reason": "Demo model unavailable or route features are invalid.",
        }
    except Exception:
        app.logger.exception("Could not provide the demo ML prediction.")
        return {
            "available": False,
            "status": "unavailable",
            "isRealWorldData": False,
            "reason": "Demo prediction could not be generated.",
        }


def serialize_assignment(document):
    result = serialize(document)
    if result:
        result["mlTravelTimePrediction"] = ml_prediction_for_record(document)
        result["demoMlTravelTimePrediction"] = demo_ml_prediction_for_record(document)
    return result


def serialize_hospital(document):
    result = serialize(document)
    if result:
        result["hospitalId"] = result.pop("id")
        point = coordinates(document)
        result["latitude"] = point[0] if point else None
        result["longitude"] = point[1] if point else None
    return result


def hospital_facilities(document):
    raw_facilities = document.get("facilities")
    if not isinstance(raw_facilities, list):
        return []
    facilities = []
    for item in raw_facilities:
        if isinstance(item, str):
            name = item.strip()
            source_url = None
        elif isinstance(item, dict):
            name = item.get("name")
            name = name.strip() if isinstance(name, str) else ""
            source_url = item.get("sourceUrl")
        else:
            continue
        if not name:
            continue
        facility = {"name": name}
        if isinstance(source_url, str) and source_url.strip():
            facility["sourceUrl"] = source_url.strip()
        facilities.append(facility)
    return facilities


def hospital_capacity(document):
    value = document.get("capacity")
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value if math.isfinite(value) and value >= 0 else None
    return value.strip() if isinstance(value, str) and value.strip() else None


def hospital_snapshot(document):
    if not document:
        return None
    hospital_id = str(document.get("_id", document.get("hospitalId", "")))
    point = coordinates(document)
    return {
        "hospitalId": hospital_id,
        "name": document.get("officialName") or document.get("name", ""),
        "address": document.get("address", ""),
        "latitude": point[0] if point else None,
        "longitude": point[1] if point else None,
        "hospitalType": document.get("hospitalType"),
        "contactNumber": document.get("contactNumber"),
        "facilities": hospital_facilities(document),
        "capacity": hospital_capacity(document),
    }


def hospital_identity(value):
    if not isinstance(value, dict):
        return ""
    hospital_id = str(value.get("hospitalId") or "").strip()
    if hospital_id:
        return hospital_id
    osm_type = value.get("osmType")
    osm_id = str(value.get("osmId") or "").strip()
    if osm_type in {"node", "way", "relation"} and osm_id.isdigit():
        return f"{osm_type}/{osm_id}"
    return ""


def hospital_directory_snapshots(records=None):
    records = list(hospitals.find({})) if records is None else records
    directory = []
    for record in records:
        snapshot = hospital_snapshot(record)
        if snapshot:
            snapshot["officialName"] = snapshot["name"]
            snapshot["active"] = record.get("active") is not False
            point = coordinates(record)
            route_reasons = []
            if not snapshot["active"]:
                route_reasons.append("Inactive in the directory.")
            if not point:
                route_reasons.append(
                    "Location not added or invalid; add valid coordinates before route calculation."
                )
            elif not in_davanagere(point):
                route_reasons.append(
                    "Location is outside the supported Davanagere routing area."
                )
            snapshot["routeUnavailableReason"] = " ".join(route_reasons) or None
            directory.append(snapshot)
    return directory


def patient_pickup_complete(assignment):
    return str(assignment.get("status", "")).strip().casefold() in {
        "picked up",
        "patient picked up",
    }


def is_active_assignment(assignment):
    return str(assignment.get("status", "")).strip().casefold() not in {
        "completed",
        "cancelled",
    }


def active_assignment_documents():
    items = assignments.find({
        "status": {"$nin": ["Completed", "Cancelled"]},
    }).sort("createdAt", DESCENDING)
    return [item for item in items if is_active_assignment(item)]


def ambulance_status_fields(item, active_assignment=None):
    if active_assignment:
        return "Assigned / Busy", "On Duty", "Assigned / Busy"
    if item.get("active", True) is False:
        return "Inactive", "Out of Service", "Inactive"
    status_fold = str(item.get("status") or "").strip().casefold()
    if status_fold in {"maintenance", "out of service"}:
        return "Maintenance", "Out of Service", "Maintenance"
    return "Available", "On Duty", "Available"


def validate_saved_hospital(value):
    if not isinstance(value, dict):
        return None, "A saved destination hospital is required."
    name = value.get("name") or value.get("officialName")
    address = value.get("address")
    try:
        latitude = float(value.get("latitude"))
        longitude = float(value.get("longitude"))
    except (TypeError, ValueError):
        return None, "The selected hospital has no valid saved coordinates."
    if (
        not isinstance(name, str)
        or not name.strip()
        or not math.isfinite(latitude)
        or not math.isfinite(longitude)
        or not in_davanagere((latitude, longitude))
    ):
        return None, "The selected hospital details or Davanagere coordinates are invalid."
    return {
        "hospitalId": str(value.get("hospitalId", "")) or None,
        "name": name.strip(),
        "address": address.strip() if isinstance(address, str) else "",
        "latitude": latitude,
        "longitude": longitude,
        "hospitalType": value.get("hospitalType"),
        "contactNumber": value.get("contactNumber"),
        "facilities": hospital_facilities(value),
        "capacity": hospital_capacity(value),
    }, None


def reporter_selected_hospital(emergency):
    hospital_id = str(emergency.get("preferredHospitalId") or "").strip()
    value = emergency.get("preferredHospital")
    if hospital_id:
        if not valid_object_id(hospital_id):
            return None, "The reporter-selected hospital ID is invalid.", 422
        record = hospitals.find_one({"_id": ObjectId(hospital_id)})
        if not record:
            return None, "The reporter-selected hospital is no longer available.", 404
        value = hospital_snapshot(record)
    if value is None:
        return None, None, None

    if hospital_id or (
        isinstance(value, dict) and value.get("hospitalId")
    ):
        hospital, hospital_error = validate_saved_hospital(value)
    else:
        hospital, hospital_error = validate_hospital(value)
    if hospital_error:
        return None, hospital_error, 422
    if hospital_id and hospital.get("hospitalId") != hospital_id:
        return None, "The reporter-selected hospital ID does not match its saved details.", 409
    return hospital, None, None


def assignment_emergency_context(assignment):
    emergency_id = assignment.get("emergencyId", "")
    if valid_object_id(emergency_id):
        emergency = reports.find_one({"_id": ObjectId(emergency_id)})
        if emergency:
            return emergency

    return {
        "emergencyType": assignment.get("emergencyType"),
        "name": assignment.get("emergencyName"),
        "location": assignment.get("pickupLocation"),
        "latitude": assignment.get("emergencyLatitude"),
        "longitude": assignment.get("emergencyLongitude"),
        "preferredHospitalId": assignment.get("preferredHospitalId"),
        "preferredHospital": assignment.get("preferredHospital"),
    }


def matching_emergency_facilities(hospital, emergency_type):
    facility_names = [
        facility["name"]
        for facility in hospital_facilities(hospital)
    ]
    emergency_keywords = {
        "accident": (
            "trauma", "emergency", "casualty", "orthop", "critical care",
            "icu", "surgery",
        ),
        "medical": (
            "medical", "emergency", "casualty", "critical care", "icu",
            "cardiology", "general medicine", "internal medicine",
        ),
        "other": ("emergency", "casualty"),
    }.get(str(emergency_type or "").strip().casefold(), ())
    return [
        name for name in facility_names
        if any(keyword in name.casefold() for keyword in emergency_keywords)
    ]


def hospital_payload(data, existing=None):
    if not isinstance(data, dict):
        return None, "Hospital details must be sent as an object."
    if data.get("importedFromUrl") is True and data.get("sourceReviewed") is not True:
        return None, "Review the imported details and confirm the source before saving."
    official_name = data.get("officialName")
    address = data.get("address")
    hospital_type = str(data.get("hospitalType", "")).strip().lower()
    source_url = data.get("sourceUrl")
    if not isinstance(official_name, str) or not official_name.strip():
        return None, "Enter the hospital's verified official name."
    if not isinstance(address, str) or not address.strip():
        return None, "Enter the hospital's complete address."
    if hospital_type not in {"government", "private"}:
        return None, "Hospital type must be Government or Private."
    if not isinstance(source_url, str) or not valid_http_url(source_url.strip()):
        return None, "Provide an official or authoritative verification source URL."
    raw_latitude = data.get(
        "latitude",
        existing.get("latitude") if existing else None,
    )
    raw_longitude = data.get(
        "longitude",
        existing.get("longitude") if existing else None,
    )
    latitude_missing = raw_latitude in (None, "")
    longitude_missing = raw_longitude in (None, "")
    if latitude_missing and longitude_missing:
        latitude = longitude = None
    elif latitude_missing or longitude_missing:
        return None, "Provide both latitude and longitude, or leave both blank."
    else:
        if isinstance(raw_latitude, bool) or isinstance(raw_longitude, bool):
            return None, "Hospital latitude and longitude must be valid numbers."
        try:
            latitude = float(raw_latitude)
            longitude = float(raw_longitude)
        except (TypeError, ValueError):
            return None, "Hospital latitude and longitude must be valid numbers."
        if (
            not math.isfinite(latitude)
            or not math.isfinite(longitude)
            or not -90 <= latitude <= 90
            or not -180 <= longitude <= 180
        ):
            return None, "Hospital latitude must be between -90 and 90 and longitude between -180 and 180."
        if latitude is not None and (
            latitude == longitude or not in_davanagere((latitude, longitude))
        ):
            return None, "Hospital coordinates must be distinct and within the supported Davanagere routing area."

    contact_number = data.get("contactNumber")
    if contact_number is not None:
        contact_number = str(contact_number).strip() or None
        if contact_number and len(contact_number) > 40:
            return None, "Hospital contact number is too long."

    raw_facilities = data.get("facilities", [])
    if not isinstance(raw_facilities, list):
        return None, "Facilities must be provided as a list."
    facilities = []
    seen_facilities = set()
    for raw_facility in raw_facilities:
        if isinstance(raw_facility, str):
            facility_name = raw_facility.strip()
            facility_source = data.get("facilitiesSourceUrl")
        elif isinstance(raw_facility, dict):
            facility_name = raw_facility.get("name")
            facility_source = raw_facility.get("sourceUrl")
            facility_name = facility_name.strip() if isinstance(facility_name, str) else ""
        else:
            return None, "Each facility must have a name and a verification source."
        if not facility_name:
            continue
        if not isinstance(facility_source, str) or not valid_http_url(facility_source.strip()):
            return None, "Provide a verification source for every listed facility."
        normalized_facility = facility_name.casefold()
        if normalized_facility in seen_facilities:
            continue
        seen_facilities.add(normalized_facility)
        facilities.append({
            "name": facility_name,
            "sourceUrl": facility_source.strip(),
            "verifiedAt": now(),
        })

    active = data.get("active", existing.get("active", True) if existing else True)
    if not isinstance(active, bool):
        return None, "Hospital active state must be true or false."
    record = {
        "officialName": official_name.strip(),
        "nameKey": official_name.strip().casefold(),
        "address": address.strip(),
        "latitude": latitude,
        "longitude": longitude,
        "contactNumber": contact_number,
        "hospitalType": "Government" if hospital_type == "government" else "Private",
        "facilities": facilities,
        "sourceUrl": source_url.strip(),
        "verifiedAt": now(),
        "active": active,
        "updatedAt": now(),
    }
    if existing:
        record["createdAt"] = existing.get("createdAt", now())
    else:
        record["createdAt"] = now()
    return record, None


def valid_http_url(value):
    try:
        parsed = urlsplit(value)
    except ValueError:
        return False
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def valid_google_maps_url(value):
    try:
        parsed = urlsplit(value)
    except ValueError:
        return False
    hostname = (parsed.hostname or "").lower()
    return (
        parsed.scheme in {"http", "https"}
        and hostname in GOOGLE_MAPS_HOSTS
        and (
            hostname in {"maps.google.com", "maps.google.co.in", "maps.app.goo.gl"}
            or "maps" in parsed.path.lower()
        )
        and not parsed.username
        and not parsed.password
    )


class GoogleMapsRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request_object, response, code, message, headers, new_url):
        try:
            target_scheme = urlsplit(new_url).scheme
        except ValueError:
            target_scheme = ""
        if (
            not valid_google_maps_url(new_url)
            or not is_public_http_url(new_url)
            or request_object.type == "https" and target_scheme != "https"
            or len(getattr(request_object, "redirect_dict", {}) or {}) >= 5
        ):
            raise urllib.error.HTTPError(
                new_url, code, "Google Maps redirected to an unsupported host.", headers, response,
            )
        return super().redirect_request(
            request_object, response, code, message, headers, new_url,
        )


def expand_google_maps_url(value):
    if not valid_google_maps_url(value):
        return None, "Enter a valid Google Maps link."
    if not is_public_http_url(value):
        return None, "The Google Maps link does not resolve to a public internet host."
    try:
        request_object = urllib.request.Request(
            value,
            headers={"User-Agent": "SAFER-hospital-location/1.0"},
        )
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            PublicHTTPHandler(),
            PublicHTTPSHandler(),
            GoogleMapsRedirectHandler(),
        )
        with opener.open(request_object, timeout=8) as response:
            expanded_url = response.geturl()
        if not valid_google_maps_url(expanded_url) or not is_public_http_url(expanded_url):
            return None, "Google Maps redirected to an unsupported location link."
        return expanded_url, None
    except urllib.error.HTTPError as fetch_error:
        return None, (
            f"Google Maps could not resolve this link (HTTP {fetch_error.code}). "
            "Select the location manually on the map."
        )
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as fetch_error:
        reason = getattr(fetch_error, "reason", fetch_error)
        if isinstance(reason, (TimeoutError, socket.timeout)):
            message = "The Google Maps request timed out."
        else:
            detail = str(reason).strip()
            message = (
                f"Could not resolve this Google Maps link: {detail[:180]}"
                if detail else "Could not resolve this Google Maps link."
            )
        return None, f"{message} Select the location manually on the map."


def _public_address_for_url(value):
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        return None
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or port not in (None, 80, 443)
    ):
        return None

    hostname = parsed.hostname.rstrip(".")
    try:
        addresses = [ipaddress.ip_address(hostname)]
    except ValueError:
        if hostname.casefold() == "localhost" or hostname.casefold().endswith(".localhost"):
            return None
        try:
            resolved = socket.getaddrinfo(
                hostname,
                port or (443 if parsed.scheme == "https" else 80),
                type=socket.SOCK_STREAM,
            )
        except OSError:
            return None
        addresses = []
        for result in resolved:
            try:
                addresses.append(ipaddress.ip_address(result[4][0].split("%", 1)[0]))
            except ValueError:
                return None
    if not addresses or not all(
        address.is_global
        and not (
            address.ipv4_mapped is not None
            and not address.ipv4_mapped.is_global
        )
        for address in addresses
    ):
        return None
    return addresses[0].compressed


def is_public_http_url(value):
    return _public_address_for_url(value) is not None


class PublicHTTPConnection(http.client.HTTPConnection):
    def __init__(self, host, resolved_address, **kwargs):
        super().__init__(host, **kwargs)
        self.resolved_address = resolved_address

    def connect(self):
        self.sock = socket.create_connection(
            (self.resolved_address, self.port),
            self.timeout,
            self.source_address,
        )


class PublicHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host, resolved_address, **kwargs):
        super().__init__(host, **kwargs)
        self.resolved_address = resolved_address

    def connect(self):
        sock = socket.create_connection(
            (self.resolved_address, self.port),
            self.timeout,
            self.source_address,
        )
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


class PublicHTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, request_object):
        address = _public_address_for_url(request_object.full_url)
        if not address:
            raise urllib.error.URLError("Unsafe or non-public URL host.")
        connection_factory = functools.partial(
            PublicHTTPConnection,
            resolved_address=address,
        )
        return self.do_open(connection_factory, request_object)


class PublicHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, request_object):
        address = _public_address_for_url(request_object.full_url)
        if not address:
            raise urllib.error.URLError("Unsafe or non-public URL host.")
        connection_factory = functools.partial(
            PublicHTTPSConnection,
            resolved_address=address,
        )
        connection_args = {}
        if getattr(self, "_context", None) is not None:
            connection_args["context"] = self._context
        return self.do_open(connection_factory, request_object, **connection_args)


class PublicUrlRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request_object, response, code, message, headers, new_url):
        try:
            target_scheme = urlsplit(new_url).scheme
        except ValueError:
            target_scheme = ""
        if (
            not is_public_http_url(new_url)
            or request_object.type == "https" and target_scheme != "https"
            or len(getattr(request_object, "redirect_dict", {}) or {}) >= 5
        ):
            raise urllib.error.HTTPError(
                new_url, code, "Redirect to an unsafe or unsupported URL was blocked.",
                headers, response,
            )
        return super().redirect_request(
            request_object, response, code, message, headers, new_url,
        )


def fetch_public_hospital_page(value):
    if not is_public_http_url(value):
        return None, "Use a public HTTP or HTTPS hospital information URL."
    request_object = urllib.request.Request(
        value,
        headers={
            "User-Agent": "SAFER-hospital-directory/1.0",
            "Accept": "text/html,application/xhtml+xml,application/ld+json,application/json",
        },
    )
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        PublicHTTPHandler(),
        PublicHTTPSHandler(),
        PublicUrlRedirectHandler(),
    )
    try:
        with opener.open(request_object, timeout=8) as response:
            final_url = response.geturl()
            if not is_public_http_url(final_url):
                return None, "The hospital source redirected to an unsafe URL and was blocked."
            content_type = response.headers.get_content_type().lower()
            if content_type not in {
                "text/html", "application/xhtml+xml",
                "application/ld+json", "application/json",
            }:
                return None, "The hospital source is not a supported HTML or JSON page."
            body = response.read(MAX_HOSPITAL_SOURCE_BYTES + 1)
            if len(body) > MAX_HOSPITAL_SOURCE_BYTES:
                return None, "The hospital source page is too large to process safely."
            charset = response.headers.get_content_charset() or "utf-8"
        return (final_url, body.decode(charset, errors="replace")), None
    except urllib.error.HTTPError as fetch_error:
        if "unsafe" in str(fetch_error.msg).casefold():
            return None, "The hospital source redirected to an unsafe URL and was blocked."
        return None, f"The hospital source could not be accessed (HTTP {fetch_error.code})."
    except (urllib.error.URLError, TimeoutError, OSError, LookupError) as fetch_error:
        reason = getattr(fetch_error, "reason", fetch_error)
        if isinstance(reason, (TimeoutError, socket.timeout)):
            return None, "The hospital source request timed out after 8 seconds."
        detail = str(reason).strip()
        if detail:
            return None, f"The hospital source could not be accessed: {detail[:180]}"
        return None, "The hospital source could not be accessed. Enter the details manually."


class HospitalPageParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.metadata = {}
        self.json_ld = []
        self.title_parts = []
        self.address_parts = []
        self.phone_links = []
        self._in_title = False
        self._in_address = False
        self._in_json_ld = False
        self._json_ld_parts = []

    def handle_starttag(self, tag, attributes):
        attributes = {key.lower(): value or "" for key, value in attributes}
        tag = tag.lower()
        if tag == "meta":
            key = (attributes.get("property") or attributes.get("name") or "").lower()
            if key and attributes.get("content"):
                self.metadata[key] = unescape(attributes["content"]).strip()
        elif tag == "title":
            self._in_title = True
        elif tag == "address":
            self._in_address = True
        elif tag == "script" and "ld+json" in attributes.get("type", "").lower():
            self._in_json_ld = True
            self._json_ld_parts = []
        elif tag == "a" and attributes.get("href", "").lower().startswith("tel:"):
            phone = unquote(attributes["href"][4:]).strip()
            if phone:
                self.phone_links.append(phone)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag == "title":
            self._in_title = False
        elif tag == "address":
            self._in_address = False
        elif tag == "script" and self._in_json_ld:
            self.json_ld.append("".join(self._json_ld_parts))
            self._in_json_ld = False
            self._json_ld_parts = []

    def handle_data(self, data):
        if self._in_title:
            self.title_parts.append(data)
        if self._in_address:
            self.address_parts.append(data)
        if self._in_json_ld:
            self._json_ld_parts.append(data)


def _schema_values(value):
    pending = [(value, 0, False)]
    visited = 0
    while pending and visited < 5000:
        current, depth, hospital_context = pending.pop()
        visited += 1
        if depth > 40:
            continue
        if isinstance(current, list):
            pending.extend(
                (item, depth + 1, hospital_context) for item in current[:5000]
            )
        elif isinstance(current, dict):
            yield current, hospital_context
            for key in (
                "@graph", "mainEntity", "mainEntityOfPage",
                "hospital", "hospitals", "results", "data", "items",
            ):
                if key in current:
                    pending.append((
                        current[key],
                        depth + 1,
                        hospital_context or key in {"hospital", "hospitals"},
                    ))


def _schema_text(value):
    if isinstance(value, str):
        return " ".join(value.split())
    if isinstance(value, dict):
        name = value.get("name")
        if isinstance(name, str):
            return name.strip()
    return ""


def _schema_address(value):
    if isinstance(value, str):
        return " ".join(value.split())
    if not isinstance(value, dict):
        return ""
    fields = (
        value.get("streetAddress"),
        value.get("addressLocality"),
        value.get("addressRegion"),
        value.get("postalCode"),
        value.get("addressCountry"),
    )
    return ", ".join(
        part.strip() for part in fields if isinstance(part, str) and part.strip()
    )


def _schema_hospital_type(value):
    if not isinstance(value, dict):
        return ""
    types = value.get("@type", [])
    if isinstance(types, str):
        types = [types]
    normalized_types = {
        str(item).rsplit("/", 1)[-1].casefold() for item in types
    } if isinstance(types, list) else set()
    explicit_type = " ".join(str(value.get(key, "")) for key in (
        "hospitalType", "hospitalOwnership", "ownership",
    )).casefold()
    if value.get("governmentOwned") is True or "governmentorganization" in normalized_types:
        return "Government"
    if any(term in explicit_type for term in ("government", "public", "state-run")):
        return "Government"
    if "private" in explicit_type or "privatehospital" in normalized_types:
        return "Private"
    return ""


def extract_hospital_page_fields(page):
    parser = HospitalPageParser()
    stripped_page = page.lstrip()
    if stripped_page.startswith(("{", "[")):
        try:
            json.loads(page)
            parser.json_ld.append(page)
        except (json.JSONDecodeError, RecursionError):
            try:
                parser.feed(page)
                parser.close()
            except (ValueError, AssertionError):
                return None, "The hospital source page could not be parsed."
    else:
        try:
            parser.feed(page)
            parser.close()
        except (ValueError, AssertionError):
            return None, "The hospital source page could not be parsed."

    hospital_entities = []
    for raw_json in parser.json_ld:
        try:
            data = json.loads(raw_json)
        except (json.JSONDecodeError, TypeError, RecursionError):
            continue
        for entity, hospital_context in _schema_values(data):
            entity_types = entity.get("@type", [])
            if isinstance(entity_types, str):
                entity_types = [entity_types]
            has_hospital_type = isinstance(entity_types, list) and any(
                str(item).rsplit("/", 1)[-1].casefold() == "hospital"
                for item in entity_types
            )
            has_explicit_hospital_fields = (
                any(key in entity for key in ("hospitalName", "officialName", "hospitalType"))
                and ("address" in entity or "latitude" in entity or "longitude" in entity)
            )
            if has_hospital_type or has_explicit_hospital_fields or hospital_context:
                hospital_entities.append(entity)
    if len(hospital_entities) > 1:
        return None, "The page describes multiple hospitals; select a specific hospital source."

    fields = {}
    entity = hospital_entities[0] if hospital_entities else None
    if entity:
        name = _schema_text(
            entity.get("name")
            or entity.get("hospitalName")
            or entity.get("officialName")
        )
        address = _schema_address(entity.get("address"))
        phone = _schema_text(
            entity.get("telephone")
            or entity.get("contactNumber")
            or entity.get("phone")
        )
        hospital_type = _schema_hospital_type(entity)
        if name:
            fields["officialName"] = name
        if address:
            fields["address"] = address
        if phone:
            fields["contactNumber"] = phone
        if hospital_type:
            fields["hospitalType"] = hospital_type
        facilities = []
        for key in (
            "amenityFeature", "availableService", "medicalSpecialty", "facilities",
        ):
            raw_items = entity.get(key, [])
            if not isinstance(raw_items, list):
                raw_items = [raw_items]
            for item in raw_items:
                name = _schema_text(item)
                name = re.sub(r"[|\r\n]+", " ", name).strip()
                if name and name.casefold() not in {value.casefold() for value in facilities}:
                    facilities.append(name)
        if facilities:
            fields["facilities"] = facilities[:30]
        geo = entity.get("geo")
        if isinstance(geo, dict):
            try:
                fields["latitude"] = float(geo.get("latitude"))
                fields["longitude"] = float(geo.get("longitude"))
            except (TypeError, ValueError):
                pass
        if "latitude" not in fields or "longitude" not in fields:
            try:
                fields["latitude"] = float(entity.get("latitude"))
                fields["longitude"] = float(entity.get("longitude"))
            except (TypeError, ValueError):
                pass

    metadata = parser.metadata
    title = " ".join(" ".join(parser.title_parts).split())
    page_name = metadata.get("og:title") or metadata.get("hospital:name") or title
    description = metadata.get("description", "").casefold()
    if not fields.get("officialName") and page_name and (
        "hospital" in page_name.casefold() or "hospital" in description
    ):
        fields["officialName"] = page_name

    if not fields.get("address"):
        address = " ".join(" ".join(parser.address_parts).split())
        address = address or metadata.get("og:street-address", "")
        if address:
            fields["address"] = address
    if not fields.get("contactNumber"):
        phone = (
            metadata.get("og:phone_number")
            or metadata.get("telephone")
            or metadata.get("phone")
            or (parser.phone_links[0] if parser.phone_links else "")
        )
        if phone:
            fields["contactNumber"] = phone[:40]
    if not fields.get("hospitalType"):
        explicit_type = (
            metadata.get("hospital:type")
            or metadata.get("hospital_type")
            or ""
        ).casefold()
        if any(term in explicit_type for term in ("government", "public", "state-run")):
            fields["hospitalType"] = "Government"
        elif "private" in explicit_type:
            fields["hospitalType"] = "Private"
    if "latitude" not in fields or "longitude" not in fields:
        coordinate_text = (
            metadata.get("geo.position")
            or metadata.get("icbm")
            or metadata.get("og:latitude", "")
        )
        if coordinate_text:
            coordinates_match = re.fullmatch(
                r"\s*(-?\d+(?:\.\d+)?)\s*[,;]\s*(-?\d+(?:\.\d+)?)\s*",
                coordinate_text,
            )
            if coordinates_match:
                fields["latitude"] = float(coordinates_match.group(1))
                fields["longitude"] = float(coordinates_match.group(2))
        if "latitude" not in fields or "longitude" not in fields:
            try:
                latitude = float(metadata.get("og:latitude"))
                longitude = float(metadata.get("og:longitude"))
                fields["latitude"] = latitude
                fields["longitude"] = longitude
            except (TypeError, ValueError):
                pass

    if not fields:
        return None, "No structured hospital details were found on this page."
    return fields, None


def maps_url_coordinate_pair(value):
    try:
        value = unquote(value)
        parsed = urlsplit(value)
    except ValueError:
        return None

    marker = re.search(
        r"!3d(-?\d+(?:\.\d+)?)!4d(-?\d+(?:\.\d+)?)",
        value,
        flags=re.IGNORECASE,
    )
    if marker:
        return float(marker.group(1)), float(marker.group(2))
    embedded_marker = re.search(
        r"!2d(-?\d+(?:\.\d+)?)!3d(-?\d+(?:\.\d+)?)",
        value,
        flags=re.IGNORECASE,
    )
    if embedded_marker:
        return float(embedded_marker.group(2)), float(embedded_marker.group(1))

    for key in ("q", "query", "destination"):
        for candidate in parse_qs(parsed.query).get(key, []):
            coordinate = re.fullmatch(
                r"\s*(?:loc:)?(-?\d+(?:\.\d+)?)\s*[, ]\s*(-?\d+(?:\.\d+)?)\s*",
                candidate,
                flags=re.IGNORECASE,
            )
            if coordinate:
                return float(coordinate.group(1)), float(coordinate.group(2))
    return None


def maps_url_place_query(value):
    parsed = urlsplit(value)
    segments = [unquote(segment).replace("+", " ") for segment in parsed.path.split("/")]
    for index, segment in enumerate(segments[:-1]):
        if segment.casefold() == "place" and segments[index + 1].strip():
            return segments[index + 1].replace("-", " ").strip()
    for key in ("q", "query"):
        for candidate in parse_qs(parsed.query).get(key, []):
            if candidate.strip() and not maps_url_coordinate_pair(
                f"https://www.google.com/maps/?q={candidate}"
            ):
                return candidate.strip()
    return ""


def hospital_name_matches(place_name, hospital_name):
    generic_terms = {
        "hospital", "medical", "college", "centre", "center", "clinic",
        "the", "general", "government", "govt", "davanagere", "karnataka",
        "india",
    }
    place_tokens = {
        token for token in re.findall(r"[a-z0-9]+", place_name.casefold())
        if token not in generic_terms
    }
    hospital_tokens = {
        token for token in re.findall(r"[a-z0-9]+", hospital_name.casefold())
        if token not in generic_terms
    }
    return bool(place_tokens and place_tokens.intersection(hospital_tokens))


def resolve_google_maps_location(value):
    expanded_url, expansion_error = expand_google_maps_url(value)
    if expansion_error:
        return None, expansion_error

    return resolve_expanded_google_maps_location(expanded_url)


def resolve_expanded_google_maps_location(expanded_url):
    point = maps_url_coordinate_pair(expanded_url)
    if point:
        if point[0] == point[1]:
            return None, "The Google Maps link does not contain a valid latitude/longitude pair."
        if not in_davanagere(point):
            return None, "The mapped location is outside the supported Davanagere routing area."
        location = {
            "latitude": point[0],
            "longitude": point[1],
            "source": "Google Maps link",
        }
        place_query = maps_url_place_query(expanded_url)
        if place_query and not maps_url_coordinate_pair(
            f"https://www.google.com/maps/?q={place_query}"
        ):
            location["officialName"] = place_query
        return location, None

    place_query = maps_url_place_query(expanded_url)
    if not place_query:
        return None, "Could not identify a hospital location from this link. Select it manually on the map."
    parameters = urlencode({
        "format": "jsonv2",
        "addressdetails": "1",
        "extratags": "1",
        "limit": "10",
        "countrycodes": "in",
        "viewbox": "75.80,14.58,76.05,14.35",
        "bounded": "1",
        "q": f"{place_query}, Davanagere, Karnataka, India",
    })
    request_object = urllib.request.Request(
        f"{NOMINATIM_SEARCH_URL}?{parameters}",
        headers={
            "User-Agent": "SAFER-hospital-location/1.0",
            "Accept-Language": "en",
        },
    )
    results, service_error = external_json(request_object, timeout=10)
    if service_error:
        return None, f"Could not geocode this hospital link: {service_error}"
    if not isinstance(results, list):
        return None, "The geocoding service returned an invalid response."

    hospital_results = []
    for item in results:
        if not isinstance(item, dict):
            continue
        tags = item.get("extratags") or {}
        if not isinstance(tags, dict):
            tags = {}
        if not (
            str(item.get("type", "")).casefold() == "hospital"
            or str(item.get("category", "")).casefold() == "healthcare"
            and str(item.get("type", "")).casefold() == "hospital"
            or str(tags.get("amenity", "")).casefold() == "hospital"
            or str(tags.get("healthcare", "")).casefold() == "hospital"
        ):
            continue
        try:
            latitude = float(item.get("lat"))
            longitude = float(item.get("lon"))
        except (TypeError, ValueError):
            continue
        hospital_name = item.get("name")
        if not isinstance(hospital_name, str):
            address_fields = item.get("address")
            hospital_name = (
                address_fields.get("hospital")
                if isinstance(address_fields, dict)
                else ""
            )
        if not isinstance(hospital_name, str) or not hospital_name_matches(
            place_query, hospital_name,
        ):
            continue
        if latitude == longitude or not in_davanagere((latitude, longitude)):
            continue
        hospital_results.append((item, latitude, longitude))

    if len(hospital_results) != 1:
        return None, "Could not identify one matching hospital in Davanagere from this link. Select it manually on the map."
    item, latitude, longitude = hospital_results[0]
    location = {
        "latitude": latitude,
        "longitude": longitude,
        "source": "OpenStreetMap Nominatim",
    }
    name = item.get("name")
    address = item.get("display_name")
    if isinstance(name, str) and name.strip():
        location["officialName"] = name.strip()
    if isinstance(address, str) and address.strip():
        location["address"] = address.strip()
    return location, None


def location_url_coordinate_pair(value):
    try:
        parsed = urlsplit(value)
    except ValueError:
        return None
    query = parse_qs(parsed.query)
    for latitude_key, longitude_key in (
        ("mlat", "mlon"),
        ("latitude", "longitude"),
        ("lat", "lon"),
        ("lat", "lng"),
    ):
        latitude_values = query.get(latitude_key, [])
        longitude_values = query.get(longitude_key, [])
        if latitude_values and longitude_values:
            try:
                return float(latitude_values[0]), float(longitude_values[0])
            except ValueError:
                return None
    for key in ("q", "query", "ll"):
        for candidate in query.get(key, []):
            coordinates_match = re.fullmatch(
                r"\s*(-?\d+(?:\.\d+)?)\s*[, ]\s*(-?\d+(?:\.\d+)?)\s*",
                candidate,
            )
            if coordinates_match:
                return float(coordinates_match.group(1)), float(coordinates_match.group(2))
    fragment_match = re.fullmatch(
        r"(?:map=)?\d+(?:\.\d+)?/(-?\d+(?:\.\d+)?)/(-?\d+(?:\.\d+)?)",
        parsed.fragment,
    )
    if fragment_match:
        return float(fragment_match.group(1)), float(fragment_match.group(2))
    return None


def import_hospital_source(value):
    if valid_google_maps_url(value):
        expanded_url, expansion_error = expand_google_maps_url(value)
        if expansion_error:
            return None, expansion_error
        location, resolution_error = resolve_expanded_google_maps_location(expanded_url)
        if resolution_error:
            return None, resolution_error
        suggestions = {
            key: location[key]
            for key in ("officialName", "address", "latitude", "longitude")
            if key in location
        }
        return {
            "sourceUrl": value,
            "suggestions": suggestions,
            "locationSource": location.get("source"),
            "warnings": [
                "Google Maps suggestions are not verified; confirm the hospital name and address before saving."
            ],
        }, None

    if not is_public_http_url(value):
        return None, "Use a public HTTP or HTTPS hospital information URL."
    url_point = location_url_coordinate_pair(value)
    if url_point and (
        url_point[0] == url_point[1]
        or not all(math.isfinite(coordinate) for coordinate in url_point)
        or not in_davanagere(url_point)
    ):
        return None, "The URL location is invalid or outside the supported Davanagere area."

    fetched_page, fetch_error = fetch_public_hospital_page(value)
    if fetch_error:
        if url_point:
            return {
                "sourceUrl": value,
                "suggestions": {
                    "latitude": url_point[0],
                    "longitude": url_point[1],
                },
                "locationSource": "Coordinates in source URL",
                "warnings": [
                    "The page could not be accessed, but coordinates were present in its URL. Verify the location manually before saving."
                ],
            }, None
        return None, fetch_error
    _, page = fetched_page
    fields, extraction_error = extract_hospital_page_fields(page)
    if extraction_error:
        if url_point:
            return {
                "sourceUrl": value,
                "suggestions": {
                    "latitude": url_point[0],
                    "longitude": url_point[1],
                },
                "locationSource": "Coordinates in source URL",
                "warnings": [
                    "Hospital details could not be extracted from the page. Verify the location manually and enter the remaining details."
                ],
            }, None
        return None, extraction_error

    if url_point:
        fields["latitude"], fields["longitude"] = url_point
    warnings = [
        "Extracted details are unverified suggestions. Verify each value and confirm the source is authoritative before saving."
    ]
    for key, maximum_length in (
        ("officialName", 160),
        ("address", 500),
        ("contactNumber", 40),
    ):
        value_text = fields.get(key)
        if isinstance(value_text, str) and len(value_text) > maximum_length:
            fields.pop(key)
            warnings.append(f"The extracted {key} exceeded the form limit and was omitted.")

    location_source = "Coordinates in source URL" if url_point else "Source page coordinates"
    has_latitude = "latitude" in fields
    has_longitude = "longitude" in fields
    explicit_location = has_latitude or has_longitude
    if has_latitude and has_longitude:
        try:
            point = (float(fields["latitude"]), float(fields["longitude"]))
        except (TypeError, ValueError):
            point = None
        if (
            point is None
            or not all(math.isfinite(coordinate) for coordinate in point)
            or point[0] == point[1]
            or not in_davanagere(point)
        ):
            fields.pop("latitude", None)
            fields.pop("longitude", None)
            warnings.append(
                "The source page coordinates are invalid or outside the supported Davanagere area; select a valid location manually."
            )
        else:
            fields["latitude"], fields["longitude"] = point
    elif explicit_location:
        fields.pop("latitude", None)
        fields.pop("longitude", None)
        warnings.append("The source page did not provide a complete coordinate pair.")

    if not explicit_location and (
        fields.get("officialName") or fields.get("address")
    ):
        search_terms = ", ".join(
            value for value in (fields.get("officialName"), fields.get("address"))
            if isinstance(value, str) and value.strip()
        )
        matches, geocoding_error = search_nominatim_hospitals(search_terms)
        if geocoding_error:
            warnings.append(
                "The page details were extracted, but location lookup failed. Select coordinates manually."
            )
        elif len(matches) == 1:
            matched_name = matches[0].get("name", "")
            can_confirm_name = (
                fields.get("address")
                or isinstance(matched_name, str)
                and hospital_name_matches(fields.get("officialName", ""), matched_name)
            )
            if can_confirm_name:
                fields["latitude"] = matches[0]["latitude"]
                fields["longitude"] = matches[0]["longitude"]
                location_source = "OpenStreetMap Nominatim"
            else:
                warnings.append(
                    "The geocoding result did not match the hospital name; select coordinates manually."
                )
        elif len(matches) > 1:
            warnings.append(
                "The hospital location was ambiguous; select coordinates manually."
            )
        else:
            warnings.append(
                "The hospital location could not be verified; select coordinates manually."
            )

    return {
        "sourceUrl": value,
        "suggestions": fields,
        "locationSource": location_source if "latitude" in fields else None,
        "warnings": warnings,
    }, None


def ensure_hospital_directory():
    hospitals.create_index("officialName")


def valid_object_id(value):
    return ObjectId.is_valid(value)


def coordinates(document, allow_location_text=False):
    latitude = document.get("latitude")
    longitude = document.get("longitude")

    if allow_location_text and (latitude in (None, "") or longitude in (None, "")):
        location_parts = str(document.get("location", "")).split(",")
        if len(location_parts) == 2:
            try:
                latitude, longitude = map(float, location_parts)
            except ValueError:
                pass

    try:
        latitude = float(latitude)
        longitude = float(longitude)
    except (TypeError, ValueError):
        return None

    if (
        not math.isfinite(latitude)
        or not math.isfinite(longitude)
        or not -90 <= latitude <= 90
        or not -180 <= longitude <= 180
    ):
        return None
    return latitude, longitude


def in_davanagere(point):
    if point is None:
        return False
    (min_latitude, min_longitude), (max_latitude, max_longitude) = DAVANAGERE_BOUNDS
    return (
        min_latitude <= point[0] <= max_latitude
        and min_longitude <= point[1] <= max_longitude
    )


def haversine_km(origin, destination):
    earth_radius_km = 6371.0088
    latitude1, longitude1 = map(math.radians, origin)
    latitude2, longitude2 = map(math.radians, destination)
    latitude_delta = latitude2 - latitude1
    longitude_delta = longitude2 - longitude1
    haversine = (
        math.sin(latitude_delta / 2) ** 2
        + math.cos(latitude1) * math.cos(latitude2)
        * math.sin(longitude_delta / 2) ** 2
    )
    return 2 * earth_radius_km * math.asin(math.sqrt(haversine))


def external_json(request_object, timeout):
    try:
        with urllib.request.urlopen(request_object, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8")), None
    except urllib.error.HTTPError as service_error:
        return None, f"Mapping service returned HTTP {service_error.code}."
    except (
        urllib.error.URLError,
        TimeoutError,
        OSError,
        json.JSONDecodeError,
        UnicodeDecodeError,
    ):
        return None, "Mapping service is temporarily unavailable."


def compass_direction(bearing):
    directions = (
        "Northbound", "Northeastbound", "Eastbound", "Southeastbound",
        "Southbound", "Southwestbound", "Westbound", "Northwestbound",
    )
    index = int((float(bearing) % 360 + 22.5) // 45) % len(directions)
    return directions[index]


def route_intersections(route):
    intersections = []
    legs = route.get("legs")
    if not isinstance(legs, list):
        return intersections
    for leg in legs:
        if not isinstance(leg, dict):
            continue
        steps = leg.get("steps")
        if not isinstance(steps, list):
            continue
        for step in steps:
            if not isinstance(step, dict):
                continue
            step_intersections = step.get("intersections")
            if not isinstance(step_intersections, list):
                continue
            for intersection in step_intersections:
                if not isinstance(intersection, dict):
                    continue
                location = intersection.get("location")
                bearings = intersection.get("bearings")
                outgoing = intersection.get("out")
                if (
                    not isinstance(location, list)
                    or len(location) < 2
                    or not isinstance(bearings, list)
                    or len(bearings) < 3
                    or not isinstance(outgoing, int)
                    or outgoing < 0
                    or outgoing >= len(bearings)
                ):
                    continue
                try:
                    longitude, latitude = map(float, location[:2])
                    bearing = float(bearings[outgoing])
                except (TypeError, ValueError):
                    continue
                point = (latitude, longitude)
                if not in_davanagere(point):
                    continue
                if any(haversine_km(point, (item["latitude"], item["longitude"])) < 0.02
                       for item in intersections):
                    continue
                intersections.append({
                    "latitude": latitude,
                    "longitude": longitude,
                    "bearing": bearing,
                    "direction": compass_direction(bearing),
                })
    return intersections


def valid_osrm_route(route):
    if not isinstance(route, dict):
        return False
    for field in ("distanceMeters", "durationSeconds"):
        value = route.get(field)
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or value < 0
        ):
            return False
    geometry = route.get("geometry")
    if not isinstance(geometry, list) or len(geometry) < 2:
        return False
    for point in geometry:
        if not isinstance(point, list) or len(point) != 2:
            return False
        longitude, latitude = point
        if (
            isinstance(longitude, bool)
            or isinstance(latitude, bool)
            or not isinstance(longitude, (int, float))
            or not isinstance(latitude, (int, float))
            or not math.isfinite(longitude)
            or not math.isfinite(latitude)
            or not -180 <= longitude <= 180
            or not -90 <= latitude <= 90
        ):
            return False
    return True


def osrm_route(origin, destination):
    coordinates_path = (
        f"{origin[1]},{origin[0]};{destination[1]},{destination[0]}"
    )
    url = (
        f"{OSRM_ROUTE_URL}/{coordinates_path}"
        "?overview=full&geometries=geojson&steps=true"
    )
    request_object = urllib.request.Request(
        url,
        headers={"User-Agent": "SAFER-ambulance-navigation/1.0"},
    )

    try:
        with urllib.request.urlopen(request_object, timeout=8) as response:
            result = json.loads(response.read().decode("utf-8"))
    except (
        urllib.error.URLError,
        TimeoutError,
        OSError,
        json.JSONDecodeError,
        UnicodeDecodeError,
    ):
        return None, "OSRM road routing is temporarily unavailable."

    if not isinstance(result, dict):
        return None, "OSRM returned an invalid routing response."
    routes = result.get("routes", [])
    if result.get("code") != "Ok" or not routes:
        return None, "OSRM could not find a drivable route for these locations."

    route = routes[0]
    if (
        not isinstance(route, dict)
        or not isinstance(route.get("distance"), (int, float))
        or not isinstance(route.get("duration"), (int, float))
        or not math.isfinite(route.get("distance"))
        or not math.isfinite(route.get("duration"))
        or route.get("distance") < 0
        or route.get("duration") < 0
    ):
        return None, "OSRM returned an invalid routing response."
    geometry = route.get("geometry")
    if not isinstance(geometry, dict) or not isinstance(geometry.get("coordinates"), list):
        return None, "OSRM did not provide route geometry."
    result = {
        "distanceMeters": route.get("distance"),
        "durationSeconds": route.get("duration"),
        "geometry": geometry["coordinates"],
        "intersections": route_intersections(route),
    }
    if not valid_osrm_route(result):
        return None, "OSRM did not provide a valid road route."
    return result, None


def route_identifier(geometry):
    encoded = json.dumps(
        geometry,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:20]


def osrm_alternative_routes(origin, destination):
    coordinates_path = (
        f"{origin[1]},{origin[0]};{destination[1]},{destination[0]}"
    )
    query = urlencode({
        "alternatives": "true",
        "overview": "full",
        "geometries": "geojson",
        "steps": "true",
    })
    request_object = urllib.request.Request(
        f"{OSRM_ROUTE_URL}/{coordinates_path}?{query}",
        headers={"User-Agent": "SAFER-ambulance-navigation/1.0"},
    )
    result, service_error = external_json(request_object, timeout=12)
    if service_error:
        return None, "OSRM alternative road routing is temporarily unavailable."
    if (
        not isinstance(result, dict)
        or result.get("code") != "Ok"
        or not isinstance(result.get("routes"), list)
    ):
        return None, "OSRM returned an invalid alternative-route response."

    routes = []
    seen_route_ids = set()
    for route in result["routes"]:
        if not isinstance(route, dict):
            continue
        distance = route.get("distance")
        duration = route.get("duration")
        geometry_data = route.get("geometry")
        geometry = (
            geometry_data.get("coordinates")
            if isinstance(geometry_data, dict)
            else None
        )
        if (
            not isinstance(distance, (int, float))
            or not math.isfinite(distance)
            or distance < 0
            or not isinstance(duration, (int, float))
            or not math.isfinite(duration)
            or duration < 0
            or not isinstance(geometry, list)
            or len(geometry) < 2
            or any(
                not isinstance(point, list)
                or len(point) < 2
                or not isinstance(point[0], (int, float))
                or not isinstance(point[1], (int, float))
                or not math.isfinite(point[0])
                or not math.isfinite(point[1])
                for point in geometry
            )
        ):
            continue

        route_id = route_identifier(geometry)
        if route_id in seen_route_ids:
            continue
        seen_route_ids.add(route_id)

        descriptions = []
        legs = route.get("legs")
        if not isinstance(legs, list):
            legs = []
        for leg in legs:
            if not isinstance(leg, dict):
                continue
            summary = leg.get("summary")
            if isinstance(summary, str) and summary.strip():
                descriptions.append(summary.strip())
                continue
            names = []
            steps = leg.get("steps")
            if not isinstance(steps, list):
                continue
            for step in steps:
                if not isinstance(step, dict):
                    continue
                name = step.get("name")
                if isinstance(name, str) and name.strip() and name.strip() not in names:
                    names.append(name.strip())
            if names:
                descriptions.append(" → ".join(names[:5]))

        routes.append({
            "routeId": route_id,
            "distanceMeters": float(distance),
            "durationSeconds": float(duration),
            "geometry": geometry,
            "intersections": route_intersections(route),
            "description": " · ".join(descriptions) or "Road route returned by OSRM.",
        })

    if not routes:
        return None, "OSRM did not return any valid road routes with geometry."

    shortest = min(routes, key=lambda route: route["distanceMeters"])
    fastest = min(routes, key=lambda route: route["durationSeconds"])
    for index, route in enumerate(routes, start=1):
        route["routeNumber"] = index
        route["isShortestDistance"] = route is shortest
        route["isFastestTime"] = route is fastest
    return routes, None


def osrm_hospital_route_options(origin, destination):
    routes, route_error = osrm_alternative_routes(origin, destination)
    if not route_error:
        return routes, None, None

    route, fallback_error = osrm_route(origin, destination)
    if fallback_error:
        return None, None, f"{route_error} {fallback_error}"

    fallback_route = {
        "routeId": route_identifier(route["geometry"]),
        "routeNumber": 1,
        "distanceMeters": float(route["distanceMeters"]),
        "durationSeconds": float(route["durationSeconds"]),
        "geometry": route["geometry"],
        "intersections": route["intersections"],
        "description": "Single OSRM route; alternatives are unavailable.",
        "isShortestDistance": False,
        "isFastestTime": False,
        "isFallback": True,
    }
    return (
        [fallback_route],
        "OSRM alternatives are unavailable; showing the single OSRM route instead.",
        None,
    )


def osrm_table(origin, destinations):
    coordinates_path = ";".join(
        [f"{origin[1]},{origin[0]}"] +
        [f"{point[1]},{point[0]}" for point in destinations]
    )
    query = urlencode({
        "sources": "0",
        "destinations": ";".join(str(index) for index in range(1, len(destinations) + 1)),
        "annotations": "distance,duration",
    })
    request_object = urllib.request.Request(
        f"{OSRM_TABLE_URL}/{coordinates_path}?{query}",
        headers={"User-Agent": "SAFER-ambulance-navigation/1.0"},
    )
    result, service_error = external_json(request_object, timeout=12)
    if service_error:
        return None, "OSRM hospital travel-time lookup is temporarily unavailable."
    if (
        not isinstance(result, dict)
        or result.get("code") != "Ok"
        or not isinstance(result.get("distances"), list)
        or not isinstance(result.get("durations"), list)
        or not result["distances"]
        or not result["durations"]
    ):
        return None, "OSRM did not return usable hospital road distances and ETAs."

    distances = result["distances"][0]
    durations = result["durations"][0]
    if (
        not isinstance(distances, list)
        or not isinstance(durations, list)
        or len(distances) != len(destinations)
        or len(durations) != len(destinations)
    ):
        return None, "OSRM returned an invalid hospital travel-time table."
    return [
        {
            "distanceMeters": distance,
            "durationSeconds": duration,
        } if (
            isinstance(distance, (int, float))
            and math.isfinite(distance)
            and distance >= 0
            and isinstance(duration, (int, float))
            and math.isfinite(duration)
            and duration >= 0
        ) else None
        for distance, duration in zip(distances, durations)
    ], None


def osrm_table_many_to_one(origins, destination):
    if not origins:
        return [], None
    points = list(origins) + [destination]
    coordinates_path = ";".join(
        f"{longitude},{latitude}" for latitude, longitude in points
    )
    query = urlencode({
        "sources": ";".join(str(index) for index in range(len(origins))),
        "destinations": str(len(origins)),
        "annotations": "distance,duration",
    })
    request_object = urllib.request.Request(
        f"{OSRM_TABLE_URL}/{coordinates_path}?{query}",
        headers={"User-Agent": "SAFER-ambulance-navigation/1.0"},
    )
    result, service_error = external_json(request_object, timeout=12)
    if service_error:
        return None, "OSRM ambulance travel-time lookup is temporarily unavailable."
    if (
        not isinstance(result, dict)
        or result.get("code") != "Ok"
        or not isinstance(result.get("distances"), list)
        or not isinstance(result.get("durations"), list)
        or len(result["distances"]) != len(origins)
        or len(result["durations"]) != len(origins)
    ):
        return None, "OSRM returned an invalid ambulance travel-time table."

    travel = []
    for distance_row, duration_row in zip(
        result["distances"],
        result["durations"],
    ):
        if (
            not isinstance(distance_row, list)
            or len(distance_row) != 1
            or not isinstance(duration_row, list)
            or len(duration_row) != 1
        ):
            return None, "OSRM returned an invalid ambulance travel-time table."
        distance = distance_row[0]
        duration = duration_row[0]
        travel.append({
            "distanceMeters": distance,
            "durationSeconds": duration,
        } if (
            isinstance(distance, (int, float))
            and math.isfinite(distance)
            and distance >= 0
            and isinstance(duration, (int, float))
            and math.isfinite(duration)
            and duration >= 0
        ) else None)
    return travel, None


def validate_hospital(value):
    if not isinstance(value, dict):
        return None, "Select a hospital from OpenStreetMap results."
    name = value.get("name")
    address = value.get("address")
    osm_type = value.get("osmType")
    osm_id = value.get("osmId")
    if (
        not isinstance(name, str)
        or not name.strip()
        or not isinstance(osm_type, str)
        or osm_type not in {"node", "way", "relation"}
        or not str(osm_id or "").isdigit()
    ):
        return None, "The selected hospital details are incomplete."
    try:
        latitude = float(value.get("latitude"))
        longitude = float(value.get("longitude"))
    except (TypeError, ValueError):
        return None, "The selected hospital has no valid saved coordinates."
    if (
        not math.isfinite(latitude)
        or not math.isfinite(longitude)
        or not in_davanagere((latitude, longitude))
    ):
        return None, "The selected hospital coordinates must be within Davanagere."
    return {
        "osmType": osm_type,
        "osmId": str(osm_id),
        "name": name.strip(),
        "address": address.strip() if isinstance(address, str) and address.strip()
            else "Address not available in OpenStreetMap.",
        "latitude": latitude,
        "longitude": longitude,
        "source": "OpenStreetMap",
    }, None


def hospital_from_nominatim(item):
    if not isinstance(item, dict):
        return None
    extra_tags = item.get("extratags") or {}
    if not isinstance(extra_tags, dict):
        extra_tags = {}
    is_hospital = (
        str(item.get("type", "")).lower() == "hospital"
        or str(extra_tags.get("amenity", "")).lower() == "hospital"
        or str(extra_tags.get("healthcare", "")).lower() == "hospital"
    )
    if not is_hospital:
        return None
    try:
        latitude = float(item.get("lat"))
        longitude = float(item.get("lon"))
    except (TypeError, ValueError):
        return None
    if not in_davanagere((latitude, longitude)):
        return None
    name = item.get("name")
    if not isinstance(name, str) or not name.strip():
        address_fields = item.get("address")
        name = address_fields.get("hospital") if isinstance(address_fields, dict) else None
    osm_type = item.get("osm_type")
    osm_id = item.get("osm_id")
    if (
        not isinstance(name, str)
        or not name.strip()
        or not isinstance(osm_type, str)
        or osm_type not in {"node", "way", "relation"}
        or not str(osm_id or "").isdigit()
    ):
        return None
    address = item.get("display_name")
    return {
        "osmType": osm_type,
        "osmId": str(osm_id),
        "name": name.strip(),
        "address": address.strip() if isinstance(address, str) and address.strip()
            else "Address not available in OpenStreetMap.",
        "latitude": latitude,
        "longitude": longitude,
        "source": "OpenStreetMap",
    }


def search_nominatim_hospitals(query):
    parameters = urlencode({
        "format": "jsonv2",
        "addressdetails": "1",
        "extratags": "1",
        "limit": "10",
        "countrycodes": "in",
        "viewbox": "75.80,14.58,76.05,14.35",
        "bounded": "1",
        "q": f"{query}, Davanagere, Karnataka, India",
    })
    request_object = urllib.request.Request(
        f"{NOMINATIM_SEARCH_URL}?{parameters}",
        headers={
            "User-Agent": "SAFER-ambulance-navigation/1.0",
            "Accept-Language": "en",
        },
    )
    results, service_error = external_json(request_object, timeout=10)
    if service_error:
        return None, service_error
    if not isinstance(results, list):
        return None, "OpenStreetMap returned an invalid hospital search response."
    hospitals = []
    seen = set()
    for item in results:
        hospital = hospital_from_nominatim(item)
        if not hospital:
            continue
        key = (hospital["osmType"], hospital["osmId"])
        normalized_name = hospital["name"].casefold()
        if key in seen or any(
            existing["name"].casefold() == normalized_name
            and haversine_km(
                (existing["latitude"], existing["longitude"]),
                (hospital["latitude"], hospital["longitude"]),
            ) < 0.1
            for existing in hospitals
        ):
            continue
        seen.add(key)
        hospitals.append(hospital)
    return hospitals, None


def preferred_hospital_from_form(form):
    hospital_id = form.get("preferredHospitalId", "").strip()
    if hospital_id:
        if not valid_object_id(hospital_id):
            return None, "Select a hospital from the saved directory."
        try:
            hospital = hospitals.find_one({
                "_id": ObjectId(hospital_id),
                "active": {"$ne": False},
            })
        except PyMongoError:
            app.logger.exception("Could not verify the selected destination hospital.")
            return None, "The hospital directory could not be checked. Try again."
        if not hospital:
            return None, "The selected hospital is no longer active in the directory."
        return hospital_snapshot(hospital), None

    fields = {
        "name": form.get("preferredHospitalName", "").strip(),
        "address": form.get("preferredHospitalAddress", "").strip(),
        "latitude": form.get("preferredHospitalLatitude", "").strip(),
        "longitude": form.get("preferredHospitalLongitude", "").strip(),
        "osmType": form.get("preferredHospitalOsmType", "").strip(),
        "osmId": form.get("preferredHospitalOsmId", "").strip(),
    }
    if not any(fields.values()):
        return None, None
    fields["source"] = "OpenStreetMap"
    return validate_hospital(fields)


def search_osm_hospitals(query):
    hospitals, nominatim_error = search_nominatim_hospitals(query)
    if hospitals:
        return hospitals, None
    nearby, overpass_error = nearby_osm_hospitals(
        DAVANAGERE_CENTER,
        radius_meters=20000,
    )
    terms = query.casefold().split()
    fallback_matches = [
        hospital for hospital in (nearby or [])
        if all(term in hospital["name"].casefold() for term in terms)
    ]
    if fallback_matches or not (nominatim_error and overpass_error):
        return fallback_matches, None
    return None, "OpenStreetMap hospital search is temporarily unavailable."


def address_from_osm_tags(tags):
    full_address = tags.get("addr:full")
    if isinstance(full_address, str) and full_address.strip():
        return full_address.strip()
    parts = [
        tags.get("addr:housenumber"),
        tags.get("addr:street"),
        tags.get("addr:suburb") or tags.get("addr:place"),
        tags.get("addr:city"),
        tags.get("addr:postcode"),
    ]
    address = ", ".join(str(part).strip() for part in parts if part)
    return address or "Address not available in OpenStreetMap."


def nearby_osm_hospitals(point, radius_meters=12000):
    latitude, longitude = point
    query = (
        "[out:json][timeout:20];("
        f'nwr["amenity"="hospital"](around:{radius_meters},{latitude},{longitude});'
        f'nwr["healthcare"="hospital"](around:{radius_meters},{latitude},{longitude});'
        ");out center tags;"
    )
    result = None
    valid_response = False
    received_response = False
    for service_url in OVERPASS_API_URLS:
        request_object = urllib.request.Request(
            service_url,
            data=urlencode({"data": query}).encode("utf-8"),
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "User-Agent": "SAFER-ambulance-navigation/1.0",
            },
            method="POST",
        )
        response_data, service_error = external_json(request_object, timeout=25)
        if service_error:
            continue
        received_response = True
        if isinstance(response_data, dict) and isinstance(response_data.get("elements"), list):
            result = response_data
            valid_response = True
            break
    if not valid_response:
        if not received_response:
            return None, "OpenStreetMap nearby hospital search is temporarily unavailable."
        return None, "OpenStreetMap returned an invalid nearby hospital response."

    hospitals = []
    seen = set()
    for element in result["elements"]:
        if not isinstance(element, dict):
            continue
        tags = element.get("tags") or {}
        if not isinstance(tags, dict):
            continue
        if tags.get("amenity") != "hospital" and tags.get("healthcare") != "hospital":
            continue
        name = tags.get("name")
        center = element.get("center") or element
        if not isinstance(center, dict):
            continue
        try:
            hospital_point = (float(center.get("lat")), float(center.get("lon")))
        except (TypeError, ValueError):
            continue
        if (
            not isinstance(name, str)
            or not name.strip()
            or not in_davanagere(hospital_point)
        ):
            continue
        osm_type = element.get("type")
        osm_id = element.get("id")
        if (
            not isinstance(osm_type, str)
            or osm_type not in {"node", "way", "relation"}
            or not osm_id
        ):
            continue
        key = (osm_type, str(osm_id))
        if key in seen:
            continue
        seen.add(key)
        hospitals.append({
            "osmType": osm_type,
            "osmId": str(osm_id),
            "name": name.strip(),
            "address": address_from_osm_tags(tags),
            "latitude": hospital_point[0],
            "longitude": hospital_point[1],
            "source": "OpenStreetMap",
        })
    return hospitals, None


def admin_required():
    return session.get("role") == "admin"


def driver_required():
    return session.get("role") == "driver"


def login_required():
    return session.get("role") in {"admin", "driver"}


def error(message, status=400):
    return jsonify({"message": message}), status


class AssignmentConflict(Exception):
    def __init__(self, message, status_code=409):
        super().__init__(message)
        self.status_code = status_code


@app.errorhandler(RequestEntityTooLarge)
def handle_request_too_large(_error):
    return error("The uploaded photo must be no larger than 5 MB.", 413)


@app.route("/")
def home():
    return send_from_directory(app.root_path, "index.html")


@app.route("/<path:filename>")
def frontend_file(filename):
    frontend_files = {
        "index.html",
        "admin-login.html",
        "admin-dashboard.html",
        "ambulance.html",
        "hospital-navigation.html",
        "hospital-management.html",
        "style.css",
        "ambulance.css",
        "hospital-navigation.css",
        "hospital-management.css",
        "script.js",
        "admin-login.js",
        "admin-dashboard.js",
        "ambulance.js",
        "hospital-navigation.js",
        "hospital-management.js",
    }
    if filename not in frontend_files:
        return error("Not found.", 404)
    if filename in {
        "admin-dashboard.html",
        "ambulance.html",
        "hospital-navigation.html",
        "hospital-management.html",
    } and not admin_required() and not (
        filename == "ambulance.html" and driver_required()
    ):
        role = request.args.get("role")
        login_role = "driver" if role == "driver" else "admin"
        login_url = f"/admin-login.html?role={login_role}"
        return redirect(login_url)
    return send_from_directory(app.root_path, filename)


# --------------------------------------------------
# EXISTING EMERGENCY REPORTING APIs
# --------------------------------------------------

@app.route("/emergency-reports", methods=["GET"])
def get_emergency_reports():
    if not admin_required():
        return error("Admin login required.", 401)

    try:
        items = list(reports.find().sort("createdAt", DESCENDING))
        serialized = []
        for item in items:
            result = serialize(item)
            point = coordinates(item, allow_location_text=True)
            if point:
                result["latitude"], result["longitude"] = point
            serialized.append(result)
        return jsonify(serialized)
    except PyMongoError:
        app.logger.exception("Could not retrieve emergency reports.")
        return error("Could not retrieve emergency reports.", 503)


@app.route("/api/emergency-reports/<emergency_id>/location", methods=["PATCH"])
def update_emergency_location(emergency_id):
    if not admin_required():
        return error("Admin login required.", 401)
    if not valid_object_id(emergency_id):
        return error("Invalid emergency report ID.")

    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return error("Invalid emergency location.")
    try:
        latitude = float(data.get("latitude"))
        longitude = float(data.get("longitude"))
    except (TypeError, ValueError):
        return error("Latitude and longitude are required.")
    if (
        not math.isfinite(latitude)
        or not math.isfinite(longitude)
        or not -90 <= latitude <= 90
        or not -180 <= longitude <= 180
    ):
        return error("Latitude and longitude are outside valid ranges.")
    if not in_davanagere((latitude, longitude)):
        return error("Choose an emergency location within Davanagere.")

    try:
        report_id = ObjectId(emergency_id)
        emergency = reports.find_one({"_id": report_id})
        if not emergency or str(emergency.get("status", "")).strip().lower() != "pending":
            return error("Pending emergency report not found.", 404)
        result = reports.update_one(
            {"_id": report_id, "status": emergency.get("status")},
            {"$set": {"latitude": latitude, "longitude": longitude}},
        )
        if result.matched_count == 0:
            return error("Pending emergency report not found.", 404)
        return jsonify({"message": "Emergency location saved successfully."})
    except PyMongoError:
        app.logger.exception("Could not update emergency location.")
        return error("Could not update emergency location.", 500)


@app.route("/submit-emergency", methods=["POST"])
def submit_emergency():
    required = ["name", "phone", "emergencyType", "location"]
    data = {key: request.form.get(key, "").strip() for key in required}

    if any(not data[key] for key in required):
        return error("Please fill in all required fields.")

    reporter_role = request.form.get("reporterRole", "").strip()
    if reporter_role not in {"affected", "witness"}:
        return error("Please select affected person or witness.")

    preferred_hospital, hospital_error = preferred_hospital_from_form(request.form)
    if hospital_error:
        return error(hospital_error)

    photo = request.files.get("photo")
    photo_filename = ""
    saved_photo_path = None

    if photo and photo.filename:
        extension = os.path.splitext(photo.filename)[1].lower()
        if extension not in {".jpg", ".jpeg", ".png", ".webp"}:
            return error("Photo must be JPG, JPEG, PNG, or WebP.")

        contents = photo.stream.read(MAX_PHOTO_SIZE + 1)
        if len(contents) > MAX_PHOTO_SIZE:
            return error("The uploaded photo must be no larger than 5 MB.", 413)

        photo.stream.seek(0)
        signature = photo.stream.read(12)
        photo.stream.seek(0)

        is_jpeg = signature.startswith(b"\xff\xd8\xff")
        is_png = signature.startswith(b"\x89PNG\r\n\x1a\n")
        is_webp = signature.startswith(b"RIFF") and signature[8:12] == b"WEBP"

        valid = (
            (extension in {".jpg", ".jpeg"} and is_jpeg)
            or (extension == ".png" and is_png)
            or (extension == ".webp" and is_webp)
        )

        if not valid:
            return error("The photo content does not match its file type.")

        photo_filename = f"{uuid.uuid4().hex}{extension}"
        saved_photo_path = os.path.join(
            app.config["UPLOAD_FOLDER"], photo_filename
        )

        try:
            os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)
            photo.save(saved_photo_path)
        except OSError:
            return error("The photo could not be saved.", 500)

    report = {
        "reporterRole": reporter_role,
        "name": data["name"],
        "phone": data["phone"],
        "email": request.form.get("email", "").strip(),
        "emergencyType": data["emergencyType"],
        "location": data["location"],
        "description": request.form.get("description", "").strip(),
        "photo": photo_filename,
        "preferredHospitalId": (
            preferred_hospital.get("hospitalId") if preferred_hospital else None
        ),
        "preferredHospital": preferred_hospital,
        "status": "Pending",
        "createdAt": now(),
    }
    point = coordinates(report, allow_location_text=True)
    if point:
        report["latitude"], report["longitude"] = point

    try:
        result = reports.insert_one(report)
    except PyMongoError:
        if saved_photo_path:
            try:
                os.remove(saved_photo_path)
            except OSError:
                pass
        return error("The report could not be saved.", 500)

    return jsonify({
        "message": "Report saved successfully!",
        "id": str(result.inserted_id),
        "dispatch": {
            "status": "pending-allocation",
            "reason": "Pending administrator allocation; no ambulance has been assigned.",
        },
    }), 201


@app.route("/api/hospitals/search", methods=["GET"])
def search_hospitals():
    query = request.args.get("q", "").strip()
    if query and len(query) > 100:
        return error("Hospital search text is too long.")
    try:
        filters = {"active": {"$ne": False}}
        if query:
            search_pattern = re.escape(query)
            filters["$or"] = [
                {"officialName": {"$regex": search_pattern, "$options": "i"}},
                {"address": {"$regex": search_pattern, "$options": "i"}},
            ]
        items = list(hospitals.find(filters).sort("officialName", 1).limit(250))
        return jsonify({"hospitals": [serialize_hospital(item) for item in items]})
    except PyMongoError:
        app.logger.exception("Could not search the hospital directory.")
        return error("Could not search the hospital directory.", 503)


@app.route("/api/admin/hospitals", methods=["GET"])
def admin_hospitals():
    if not admin_required():
        return error("Admin login required.", 401)
    query = request.args.get("q", "").strip()
    include_inactive = request.args.get("includeInactive") == "true"
    filters = {} if include_inactive else {"active": {"$ne": False}}
    if query:
        search_pattern = re.escape(query)
        filters["$or"] = [
            {"officialName": {"$regex": search_pattern, "$options": "i"}},
            {"address": {"$regex": search_pattern, "$options": "i"}},
        ]
    try:
        ensure_hospital_directory()
        items = list(hospitals.find(filters).sort("officialName", 1))
        return jsonify([serialize_hospital(item) for item in items])
    except PyMongoError:
        app.logger.exception("Could not retrieve hospital directory records.")
        return error("Could not retrieve hospital directory records.", 503)


@app.route("/api/admin/hospitals/resolve-location", methods=["POST"])
def resolve_admin_hospital_location():
    if not admin_required():
        return error("Admin login required.", 401)
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return error("Provide a Google Maps URL to resolve.")
    map_url = data.get("mapUrl")
    if not isinstance(map_url, str) or len(map_url) > 2048:
        return error("Provide a valid Google Maps URL.")
    location, resolution_error = resolve_google_maps_location(map_url.strip())
    if resolution_error:
        return error(resolution_error, 422)
    return jsonify(location)


@app.route("/api/admin/hospitals/import-source", methods=["POST"])
def import_admin_hospital_source():
    if not admin_required():
        return error("Admin login required.", 401)
    data = request.get_json(silent=True)
    source_url = data.get("sourceUrl") if isinstance(data, dict) else None
    if not isinstance(source_url, str) or len(source_url) > 2048:
        return error("Provide a valid hospital information URL.")
    imported, import_error = import_hospital_source(source_url.strip())
    if import_error:
        return error(import_error, 422)
    return jsonify(imported)


@app.route("/api/admin/hospitals/<hospital_id>", methods=["GET"])
def admin_hospital_details(hospital_id):
    if not admin_required():
        return error("Admin login required.", 401)
    if not valid_object_id(hospital_id):
        return error("Invalid hospital ID.")
    try:
        item = hospitals.find_one({"_id": ObjectId(hospital_id)})
        if not item:
            return error("Hospital record not found.", 404)
        return jsonify(serialize_hospital(item))
    except PyMongoError:
        app.logger.exception("Could not retrieve hospital details.")
        return error("Could not retrieve hospital details.", 503)


@app.route("/api/admin/hospitals", methods=["POST"])
def add_hospital():
    if not admin_required():
        return error("Admin login required.", 401)
    data = request.get_json(silent=True)
    record, validation_error = hospital_payload(data)
    if validation_error:
        return error(validation_error)
    try:
        ensure_hospital_directory()
        duplicate = hospitals.find_one({
            "$or": [
                {"nameKey": record["nameKey"]},
                {
                    "officialName": {
                        "$regex": f"^{re.escape(record['officialName'])}$",
                        "$options": "i",
                    },
                },
            ],
        })
        if duplicate:
            return error(
                "A hospital with this official name is already in the directory. Edit the existing record instead.",
                409,
            )
        result = hospitals.insert_one(record)
        record["_id"] = result.inserted_id
        return jsonify({
            "message": "Hospital added to the directory.",
            "hospital": serialize_hospital(record),
        }), 201
    except DuplicateKeyError:
        return error("A hospital record with these details already exists.", 409)
    except PyMongoError:
        app.logger.exception("Could not add hospital to the directory.")
        return error("Could not add hospital to the directory.", 503)


@app.route("/api/admin/hospitals/<hospital_id>", methods=["PATCH"])
def update_hospital(hospital_id):
    if not admin_required():
        return error("Admin login required.", 401)
    if not valid_object_id(hospital_id):
        return error("Invalid hospital ID.")
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return error("Hospital details must be sent as an object.")
    try:
        hospital_object_id = ObjectId(hospital_id)
        existing = hospitals.find_one({"_id": hospital_object_id})
        if not existing:
            return error("Hospital record not found.", 404)
        record, validation_error = hospital_payload(data, existing)
        if validation_error:
            return error(validation_error)
        duplicate = hospitals.find_one({
            "_id": {"$ne": hospital_object_id},
            "$or": [
                {"nameKey": record["nameKey"]},
                {
                    "officialName": {
                        "$regex": f"^{re.escape(record['officialName'])}$",
                        "$options": "i",
                    },
                },
            ],
        })
        if duplicate:
            return error(
                "Another hospital already uses this official name.",
                409,
            )
        result = hospitals.update_one(
            {"_id": hospital_object_id},
            {"$set": record},
        )
        if result.matched_count != 1:
            return error("Hospital record changed while saving. Refresh and retry.", 409)
        return jsonify({"message": "Hospital record updated successfully."})
    except PyMongoError:
        app.logger.exception("Could not update hospital directory record.")
        return error("Could not update hospital directory record.", 503)


# --------------------------------------------------
# LOGIN, LOGOUT AND SESSION APIs
# --------------------------------------------------

@app.route("/api/login", methods=["POST"])
def api_login():
    data = request.get_json(silent=True) or {}
    role = data.get("role", "")

    if role == "admin":
        username = data.get("username", "").strip()
        password = data.get("password", "")

        admin_username = os.getenv("ADMIN_USERNAME", "admin")
        admin_password = os.getenv("ADMIN_PASSWORD", "SaferAdmin123!")

        if username != admin_username or password != admin_password:
            return error("Incorrect admin username or password.", 401)

        session.clear()
        session["role"] = "admin"
        session["username"] = username

        return jsonify({"message": "Admin login successful.", "role": "admin"})

    if role == "driver":
        driver_id = data.get("driverId", "").strip()
        pin = data.get("pin", "")

        driver = ambulances.find_one({
            "driverId": driver_id,
            "active": True,
        })

        if not driver or not check_password_hash(
            driver.get("pinHash", ""), pin
        ):
            return error("Incorrect driver ID or PIN.", 401)

        session.clear()
        session["role"] = "driver"
        session["driverId"] = driver_id
        session["driverName"] = driver.get("driverName", "Driver")
        session["ambulanceId"] = str(driver["_id"])

        return jsonify({
            "message": "Driver login successful.",
            "role": "driver",
            "name": driver.get("driverName", "Driver"),
        })

    return error("Please select Admin or Ambulance Driver.")


@app.route("/api/logout", methods=["POST"])
def api_logout():
    session.clear()
    return jsonify({"message": "Logged out successfully."})


@app.route("/api/session", methods=["GET"])
def api_session():
    role = session.get("role")

    if role == "admin":
        return jsonify({"loggedIn": True, "role": "admin"})

    if role == "driver":
        return jsonify({
            "loggedIn": True,
            "role": "driver",
            "name": session.get("driverName", "Driver"),
        })

    return jsonify({"loggedIn": False})


# --------------------------------------------------
# AMBULANCE MANAGEMENT APIs
# --------------------------------------------------

@app.route("/api/dashboard", methods=["GET"])
def dashboard():
    if not admin_required():
        return error("Admin login required.", 401)

    try:
        all_items = list(ambulances.find({}))
        active_assignments = active_assignment_documents()
        assignments_by_ambulance = {}
        for assignment in active_assignments:
            assignments_by_ambulance.setdefault(
                str(assignment.get("ambulanceId", "")),
                assignment,
            )
        total = len(all_items)
        states = [
            (
                item,
                ambulance_status_fields(
                    item,
                    assignments_by_ambulance.get(str(item.get("_id", ""))),
                ),
            )
            for item in all_items
        ]
        available = sum(
            item.get("active", True) is not False and state[2] == "Available"
            for item, state in states
        )
        on_duty = sum(state[2] == "Assigned / Busy" for _, state in states)
        active = sum(item.get("active", True) is not False for item in all_items)

        response = jsonify({
            "total": total,
            "active": active,
            "available": available,
            "onDuty": on_duty,
            "activeAssignments": len(active_assignments),
        })
        response.headers["Cache-Control"] = "no-store"
        return response
    except PyMongoError:
        app.logger.exception("Could not load dashboard from MongoDB.")
        return error("Could not load dashboard from MongoDB. Check the Flask logs for details.", 503)


@app.route("/api/ambulances", methods=["GET"])
def get_ambulances():
    if not admin_required():
        return error("Admin login required.", 401)

    try:
        items = list(ambulances.find({}).sort("createdAt", DESCENDING))
        active_assignments = active_assignment_documents()
        assignments_by_ambulance = {}
        for assignment in active_assignments:
            assignments_by_ambulance.setdefault(
                str(assignment.get("ambulanceId", "")),
                assignment,
            )
        result = []
        for item in items:
            record = serialize(item)
            active_assignment = assignments_by_ambulance.get(record["id"])
            status, duty_status, availability_status = ambulance_status_fields(
                item,
                active_assignment,
            )
            record["status"] = status
            record["assignmentStatus"] = (
                active_assignment.get("status") if active_assignment else None
            )
            record["dutyStatus"] = duty_status
            record["availabilityStatus"] = availability_status
            result.append(record)
        response = jsonify(result)
        response.headers["Cache-Control"] = "no-store"
        return response
    except PyMongoError:
        app.logger.exception("Could not retrieve ambulances from MongoDB.")
        return error("Could not retrieve ambulances from MongoDB. Check the Flask logs for details.", 503)


@app.route("/api/ambulances", methods=["POST"])
def add_ambulance():
    if not admin_required():
        return error("Admin login required.", 401)

    data = request.get_json(silent=True) or {}

    required = [
        "vehicleNumber", "driverName", "driverPhone",
        "currentLocation", "driverId", "pin",
    ]

    if any(not str(data.get(key, "")).strip() for key in required):
        return error("Please fill in all required ambulance and driver details.")

    vehicle_number = data["vehicleNumber"].strip().upper()
    driver_id = data["driverId"].strip()

    if len(data["pin"]) < 4:
        return error("Driver PIN must contain at least 4 characters.")

    if ambulances.find_one({
        "$or": [
            {"vehicleNumber": vehicle_number},
            {"driverId": driver_id},
        ],
        "active": True,
    }):
        return error("That vehicle number or driver ID is already registered.")

    latitude = None
    longitude = None

    if (data.get("latitude") in (None, "")) != (data.get("longitude") in (None, "")):
        return error("Latitude and longitude must be provided together.")

    try:
        if data.get("latitude") not in (None, ""):
            latitude = float(data["latitude"])
        if data.get("longitude") not in (None, ""):
            longitude = float(data["longitude"])
    except (TypeError, ValueError):
        return error("Latitude and longitude must be valid numbers.")

    if latitude is not None and (
        not math.isfinite(latitude)
        or not math.isfinite(longitude)
        or not in_davanagere((latitude, longitude))
    ):
        return error("Ambulance coordinates must be within the Davanagere map area.")

    item = {
        "ambulanceCode": f"AMB-{uuid.uuid4().hex[:6].upper()}",
        "vehicleNumber": vehicle_number,
        "driverName": data["driverName"].strip(),
        "driverPhone": data["driverPhone"].strip(),
        "currentLocation": data["currentLocation"].strip(),
        "driverId": driver_id,
        "pinHash": generate_password_hash(data["pin"]),
        "latitude": latitude,
        "longitude": longitude,
        "status": "Available",
        "active": True,
        "createdAt": now(),
    }

    try:
        result = ambulances.insert_one(item)
        return jsonify({
            "message": "Ambulance registered successfully.",
            "id": str(result.inserted_id),
        }), 201
    except PyMongoError:
        return error("Could not register the ambulance.", 500)


@app.route("/api/ambulances/<ambulance_id>", methods=["PATCH"])
def update_ambulance(ambulance_id):
    if not admin_required():
        return error("Admin login required.", 401)

    if not valid_object_id(ambulance_id):
        return error("Invalid ambulance ID.")

    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return error("Invalid ambulance details.")

    allowed_fields = {
        "vehicleNumber", "driverName", "driverPhone", "currentLocation",
        "latitude", "longitude", "status",
    }
    if not data or set(data) - allowed_fields:
        return error("Invalid ambulance details.")

    try:
        item_id = ObjectId(ambulance_id)
        existing_item = ambulances.find_one({"_id": item_id, "active": True})
        if not existing_item:
            return error("Ambulance not found.", 404)

        updates = {}
        if "vehicleNumber" in data:
            vehicle_number = str(data["vehicleNumber"] or "").strip().upper()
            if not vehicle_number:
                return error("Registration number is required.")
            if ambulances.find_one({
                "_id": {"$ne": item_id},
                "vehicleNumber": vehicle_number,
                "active": True,
            }, {"_id": 1}):
                return error("That vehicle number is already registered.")
            updates["vehicleNumber"] = vehicle_number

        for field in ("driverName", "driverPhone"):
            if field in data:
                value = str(data[field] or "").strip()
                if not value:
                    return error(f"{field} is required.")
                updates[field] = value

        if "currentLocation" in data:
            location = str(data["currentLocation"] or "").strip()
            if not location:
                return error("Registered location is required.")
            updates["currentLocation"] = location

        if "status" in data:
            allowed_statuses = {
                "Available", "Maintenance", "Assigned", "Accepted",
                "En Route", "Arrived", "Picked Up",
            }
            if not isinstance(data["status"], str) or data["status"] not in allowed_statuses:
                return error("Invalid ambulance status.")
            active_assignment = assignments.find_one({
                "ambulanceId": ambulance_id,
                "status": {"$nin": ["Completed", "Cancelled"]},
            }, {"_id": 1, "status": 1})
            if active_assignment and data["status"] != active_assignment.get("status"):
                return error("Update an assigned ambulance's duty status from the driver dashboard.", 409)
            if data["status"] not in ACTIVE_ASSIGNMENT_STATUSES and active_assignment:
                return error("An ambulance with an active assignment cannot be marked available or under maintenance.", 409)
            updates["status"] = data["status"]
            _, duty_status, availability_status = ambulance_status_fields(
                {"status": data["status"]},
                active_assignment,
            )
            updates.update({
                "dutyStatus": duty_status,
                "availabilityStatus": availability_status,
                "updatedAt": now(),
            })

        for field, minimum, maximum in (
            ("latitude", -90, 90),
            ("longitude", -180, 180),
        ):
            if field in data:
                value = data[field]
                try:
                    coordinate = None if value in (None, "") else float(value)
                except (TypeError, ValueError):
                    return error("Latitude and longitude must be valid numbers.")
                if coordinate is not None and (
                    not math.isfinite(coordinate) or not minimum <= coordinate <= maximum
                ):
                    return error("Latitude and longitude are outside valid ranges.")
                updates[field] = coordinate

        if ("latitude" in data) != ("longitude" in data):
            return error("Latitude and longitude must be updated together.")
        if (
            "latitude" in updates
            and updates["latitude"] is not None
            and (
                updates["longitude"] is None
                or not in_davanagere((updates["latitude"], updates["longitude"]))
            )
        ):
            return error("Ambulance coordinates must be within the Davanagere map area.")

        if not updates:
            return error("No ambulance details were provided.")

        update_filter = {"_id": item_id, "active": True}
        if "status" in updates:
            update_filter["status"] = existing_item.get("status")
        result = ambulances.update_one(
            update_filter,
            {"$set": updates},
        )

        if result.matched_count == 0:
            return error("Ambulance changed while saving. Refresh and try again.", 409)

        return jsonify({"message": "Ambulance updated successfully."})
    except DuplicateKeyError:
        return error("That vehicle number is already registered.", 409)
    except PyMongoError:
        return error("Could not update ambulance.", 500)


# --------------------------------------------------
# EMERGENCY ALLOCATION AND ASSIGNMENT APIs
# --------------------------------------------------

@app.route("/api/assignments", methods=["GET"])
def get_assignments():
    if not admin_required():
        return error("Admin login required.", 401)

    try:
        items = list(assignments.find().sort("createdAt", DESCENDING))
        response = jsonify([serialize_assignment(item) for item in items])
        response.headers["Cache-Control"] = "no-store"
        return response
    except PyMongoError:
        return error("Could not retrieve assignments.", 503)


def ambulance_allocation_directory(emergency_point, emergency_type="Emergency"):
    vehicles = list(ambulances.find({}).sort("createdAt", DESCENDING))
    active_assignments = active_assignment_documents()
    assignments_by_ambulance = {}
    for existing in active_assignments:
        ambulance_id = str(existing.get("ambulanceId", ""))
        if not ambulance_id:
            continue
        summary = {
            "id": str(existing.get("_id", "")),
            "status": existing.get("status", "Unknown"),
            "emergencyType": existing.get("emergencyType", "Emergency"),
            "emergencyName": existing.get("emergencyName", "Not provided"),
            "pickupLocation": existing.get("pickupLocation", "Not provided"),
            "createdAt": existing.get("createdAt"),
        }
        assignments_by_ambulance.setdefault(ambulance_id, []).append(summary)

    directory = []
    valid_points = []
    valid_directory_indexes = []
    for vehicle in vehicles:
        vehicle_id = str(vehicle.get("_id", ""))
        active = vehicle.get("active", True) is not False
        current_assignments = assignments_by_ambulance.get(vehicle_id, [])
        status, duty_status, availability_status = ambulance_status_fields(
            vehicle,
            current_assignments[0] if current_assignments else None,
        )
        point = coordinates(vehicle)
        eligible = (
            active
            and duty_status.casefold() == "on duty"
            and availability_status.casefold() in {"available", "available for assignment"}
            and not current_assignments
        )
        item = {
            "id": vehicle_id,
            "vehicleNumber": vehicle.get("vehicleNumber", "Unknown"),
            "driverName": vehicle.get("driverName", "Unknown"),
            "currentLocation": vehicle.get("currentLocation", ""),
            "latitude": point[0] if point else None,
            "longitude": point[1] if point else None,
            "active": active,
            "status": status,
            "dutyStatus": duty_status,
            "availabilityStatus": availability_status,
            "eligibleForAssignment": eligible,
            "existingAssignments": current_assignments,
            "straightLineKm": None,
            "roadDistanceMeters": None,
            "estimatedTravelSeconds": None,
            "route": [],
            "routeError": None,
        }
        directory.append(item)
        if not point:
            item["routeError"] = "Saved ambulance coordinates are missing."
        elif not in_davanagere(point):
            item["routeError"] = "Saved ambulance coordinates are outside Davanagere."
        elif not emergency_point:
            item["routeError"] = (
                "Emergency coordinates are missing or outside Davanagere."
            )
        else:
            item["straightLineKm"] = round(
                haversine_km(point, emergency_point),
                2,
            )
            valid_points.append(point)
            valid_directory_indexes.append(len(directory) - 1)

    if valid_points:
        travel_times, table_error = osrm_table_many_to_one(
            valid_points,
            emergency_point,
        )
        for index, travel in zip(valid_directory_indexes, travel_times or []):
            if travel:
                directory[index]["roadDistanceMeters"] = travel["distanceMeters"]
                directory[index]["estimatedTravelSeconds"] = travel["durationSeconds"]
            else:
                directory[index]["routeError"] = (
                    "OSRM could not find a drivable route to this emergency."
                )
        if table_error:
            for index in valid_directory_indexes:
                directory[index]["routeError"] = table_error

    candidates = []
    for item in directory:
        if not item["eligibleForAssignment"]:
            continue
        candidate = dict(item)
        if (
            emergency_point
            and candidate["latitude"] is not None
            and in_davanagere((candidate["latitude"], candidate["longitude"]))
        ):
            route, route_error = osrm_route(
                (candidate["latitude"], candidate["longitude"]),
                emergency_point,
            )
            if route:
                candidate["route"] = route["geometry"]
                candidate["roadDistanceMeters"] = route["distanceMeters"]
                candidate["estimatedTravelSeconds"] = route["durationSeconds"]
                candidate["routeError"] = None
            elif not candidate["routeError"]:
                candidate["routeError"] = route_error
        candidate["emergencyType"] = emergency_type
        candidate["mlTravelTimePrediction"] = ml_prediction_for_record(candidate)
        candidate["demoMlTravelTimePrediction"] = demo_ml_prediction_for_record(candidate)
        candidates.append(candidate)

    candidates.sort(key=lambda item: (
        item["estimatedTravelSeconds"] is None,
        item["estimatedTravelSeconds"]
        if item["estimatedTravelSeconds"] is not None
        else math.inf,
        item["roadDistanceMeters"]
        if item["roadDistanceMeters"] is not None
        else math.inf,
    ))
    routable = [
        item for item in candidates
        if item["routeError"] is None
        and valid_osrm_route({
            "geometry": item["route"],
            "distanceMeters": item["roadDistanceMeters"],
            "durationSeconds": item["estimatedTravelSeconds"],
        })
    ]
    recommended_id = routable[0]["id"] if routable else None
    return directory, candidates, recommended_id


@app.route("/api/emergency-reports/<emergency_id>/recommendation", methods=["GET"])
def recommend_ambulance(emergency_id):
    if not admin_required():
        return error("Admin login required.", 401)
    if not valid_object_id(emergency_id):
        return error("Invalid emergency report ID.")

    try:
        emergency = reports.find_one({"_id": ObjectId(emergency_id)})
        if not emergency:
            return error("Emergency report not found.", 404)
        if str(emergency.get("status", "")).strip().lower() != "pending":
            return error("This emergency is no longer pending.", 409)

        emergency_point = coordinates(emergency, allow_location_text=True)
        if emergency_point and not in_davanagere(emergency_point):
            emergency_point = None
        emergency_data = serialize(emergency)
        if emergency_point:
            emergency_data["latitude"], emergency_data["longitude"] = emergency_point
        directory, candidates, recommended_id = ambulance_allocation_directory(
            emergency_point,
            emergency.get("emergencyType", "Emergency"),
        )
        return jsonify({
            "routingService": "OSRM (Open Source Routing Machine)",
            "emergency": emergency_data,
            "emergencyLocationError": (
                None if emergency_point
                else "Emergency coordinates are missing or outside Davanagere. Select the correct location on the map."
            ),
            "directory": directory,
            "candidates": candidates,
            "recommendedAmbulanceId": recommended_id,
        })
    except PyMongoError:
        app.logger.exception("Could not calculate ambulance recommendations.")
        return error("Could not calculate ambulance recommendations.", 503)


@app.route("/api/assignments", methods=["POST"])
def create_assignment():
    if not admin_required():
        return error("Admin login required.", 401)

    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return error("Invalid assignment details.")
    emergency_id = data.get("emergencyId", "")
    ambulance_id = data.get("ambulanceId", "")
    hospital_location = str(data.get("hospitalLocation", "") or "").strip()

    if not valid_object_id(emergency_id) or not valid_object_id(ambulance_id):
        return error("Please select a valid emergency and ambulance.")

    try:
        report_id = ObjectId(emergency_id)
        vehicle_id = ObjectId(ambulance_id)
        emergency_snapshot = reports.find_one({"_id": report_id})
        vehicle_snapshot = ambulances.find_one({
            "_id": vehicle_id,
            "active": True,
            "status": "Available",
        })
        if not emergency_snapshot:
            return error("Emergency report not found.", 404)
        if str(emergency_snapshot.get("status", "")).strip().lower() != "pending":
            return error("This emergency is no longer pending.", 409)
        if not vehicle_snapshot:
            return error("Selected ambulance is not available.", 409)
        if not in_davanagere(coordinates(emergency_snapshot, allow_location_text=True)):
            return error("Save a valid Davanagere emergency location before assigning.", 422)

        preferred_hospital = emergency_snapshot.get("preferredHospital")
        preferred_hospital_id = emergency_snapshot.get("preferredHospitalId")
        if preferred_hospital_id and not preferred_hospital:
            if not valid_object_id(preferred_hospital_id):
                return error("The selected destination hospital ID is invalid.", 422)
            saved_hospital = hospitals.find_one({
                "_id": ObjectId(preferred_hospital_id),
            })
            if not saved_hospital:
                return error("The selected destination hospital could not be found.", 422)
            preferred_hospital = hospital_snapshot(saved_hospital)
        if preferred_hospital is not None and not preferred_hospital_id:
            preferred_hospital, hospital_error = validate_hospital(preferred_hospital)
            if hospital_error:
                return error(hospital_error, 422)
        if preferred_hospital_id and (
            not isinstance(preferred_hospital, dict)
            or preferred_hospital.get("hospitalId") != preferred_hospital_id
            or not in_davanagere(coordinates(preferred_hospital))
        ):
            return error("The saved destination hospital details are invalid.", 422)

        emergency_point = coordinates(emergency_snapshot, allow_location_text=True)
        ambulance_point = coordinates(vehicle_snapshot)
        road_route = None
        route_error = "Saved ambulance coordinates are missing."
        if ambulance_point and in_davanagere(ambulance_point):
            road_route, route_error = osrm_route(ambulance_point, emergency_point)
        elif ambulance_point:
            route_error = "Saved ambulance coordinates are outside Davanagere."
        if not valid_osrm_route(road_route):
            return error(
                route_error or "OSRM did not provide a valid road route.",
                503,
            )

        def allocate(mongo_session):
            emergency = reports.find_one({"_id": report_id}, session=mongo_session)
            if not emergency:
                raise AssignmentConflict("Emergency report not found.", 404)
            current_status = str(emergency.get("status", "")).strip().lower()
            if current_status != "pending":
                raise AssignmentConflict("This emergency is no longer pending.")
            if assignments.find_one({
                "emergencyId": emergency_id,
                "status": {"$nin": ["Completed", "Cancelled"]},
            }, session=mongo_session):
                raise AssignmentConflict("This emergency already has an active assignment.")

            ambulance = ambulances.find_one({
                "_id": vehicle_id,
                "active": True,
                "status": "Available",
            }, session=mongo_session)
            if not ambulance:
                raise AssignmentConflict("Selected ambulance is no longer available.")
            if assignments.find_one({
                "ambulanceId": ambulance_id,
                "status": {"$nin": ["Completed", "Cancelled"]},
            }, session=mongo_session):
                raise AssignmentConflict("This ambulance already has an active assignment.")

            current_emergency_point = coordinates(emergency, allow_location_text=True)
            current_ambulance_point = coordinates(ambulance)
            if (
                current_emergency_point != emergency_point
                or current_ambulance_point != ambulance_point
                or emergency.get("preferredHospital") != emergency_snapshot.get("preferredHospital")
                or emergency.get("preferredHospitalId") != emergency_snapshot.get("preferredHospitalId")
            ):
                raise AssignmentConflict("A saved emergency, ambulance, or hospital preference changed. Refresh recommendations and try again.")

            report_update = reports.update_one(
                {"_id": report_id, "status": emergency.get("status")},
                {"$set": {"status": "Assigned"}},
                session=mongo_session,
            )
            if report_update.matched_count != 1:
                raise AssignmentConflict("This emergency is no longer pending.")
            ambulance_update = ambulances.update_one(
                {"_id": vehicle_id, "active": True, "status": "Available"},
                {"$set": {
                    "status": "Assigned",
                    "dutyStatus": "On Duty",
                    "availabilityStatus": "Assigned / Busy",
                    "updatedAt": now(),
                }},
                session=mongo_session,
            )
            if ambulance_update.matched_count != 1:
                raise AssignmentConflict("Selected ambulance is no longer available.")

            assignment = {
                "emergencyId": emergency_id,
                "ambulanceId": ambulance_id,
                "driverId": ambulance["driverId"],
                "vehicleNumber": ambulance["vehicleNumber"],
                "driverName": ambulance["driverName"],
                "emergencyType": emergency.get("emergencyType", "Emergency"),
                "emergencyName": emergency.get("name", "Not provided"),
                "pickupLocation": emergency.get("location", "Not provided"),
                "emergencyLatitude": emergency_point[0],
                "emergencyLongitude": emergency_point[1],
                "ambulanceLatitude": ambulance_point[0] if ambulance_point else None,
                "ambulanceLongitude": ambulance_point[1] if ambulance_point else None,
                "straightLineKm": (
                    round(haversine_km(ambulance_point, emergency_point), 2)
                    if ambulance_point else None
                ),
                "roadDistanceMeters": road_route["distanceMeters"] if road_route else None,
                "estimatedTravelSeconds": road_route["durationSeconds"] if road_route else None,
                "route": road_route["geometry"] if road_route else [],
                "routeProvider": "OSRM (Open Source Routing Machine)",
                "routeError": route_error,
                "hospitalLocation": hospital_location,
                "preferredHospitalId": preferred_hospital_id,
                "preferredHospital": preferred_hospital,
                "status": "Assigned",
                "createdAt": now(),
                "updatedAt": now(),
            }
            result = assignments.insert_one(assignment, session=mongo_session)
            assignment.pop("_id", None)
            assignment["id"] = str(result.inserted_id)
            return assignment

        with client.start_session() as mongo_session:
            assignment = mongo_session.with_transaction(allocate)
        return jsonify({
            "message": "Ambulance allocated successfully.",
            "assignment": assignment,
        }), 201
    except AssignmentConflict as conflict:
        return error(str(conflict), conflict.status_code)
    except PyMongoError:
        app.logger.exception("Could not create ambulance assignment.")
        return error(
            "Could not atomically create assignment. Check that MongoDB transactions are available and review Flask logs.",
            503,
        )


@app.route("/api/assignments/<assignment_id>/hospitals", methods=["GET"])
def get_assignment_hospitals(assignment_id):
    if not admin_required():
        return error("Admin login required.", 401)
    if not valid_object_id(assignment_id):
        return error("Invalid assignment ID.")

    try:
        assignment = assignments.find_one({
            "_id": ObjectId(assignment_id),
            "status": {"$nin": ["Completed", "Cancelled"]},
        })
        if not assignment:
            return error("Active assignment not found.", 404)
        if not patient_pickup_complete(assignment):
            return error(
                "The hospital directory is available after the driver marks the patient as picked up.",
                409,
            )
        hospital_directory = hospital_directory_snapshots()
        if assignment.get("destinationHospital"):
            saved_hospital = assignment["destinationHospital"]
            saved_hospital_id = (
                assignment.get("destinationHospitalId")
                or hospital_identity(saved_hospital)
            )
            if valid_object_id(saved_hospital_id):
                hospital_record = hospitals.find_one({
                    "_id": ObjectId(saved_hospital_id),
                })
                if not hospital_record:
                    return error(
                        "The confirmed destination hospital is no longer available.",
                        404,
                    )
                saved_hospital = hospital_snapshot(hospital_record)
            if valid_object_id(saved_hospital_id):
                saved_hospital["hospitalId"] = saved_hospital_id
            saved_route = assignment.get("hospitalRoute")
            saved_route = dict(saved_route) if saved_route else None
            if saved_route and saved_route.get("geometry"):
                saved_route.setdefault(
                    "routeId",
                    route_identifier(saved_route["geometry"]),
                )
            return jsonify({
                "preferredHospital": None,
                "confirmedHospital": saved_hospital,
                "destinationHospital": saved_hospital,
                "destinationHospitalId": saved_hospital_id,
                "hospitalRoute": saved_route,
                "hospitalDirectory": hospital_directory,
                "candidates": [],
                "routingService": "OSRM (Open Source Routing Machine)",
            })
        if assignment.get("hospitalRoute"):
            return error(
                "The saved hospital route has no confirmed destination. Confirm a hospital before comparing routes.",
                409,
            )

        emergency = assignment_emergency_context(assignment)

        emergency_point = coordinates(emergency, allow_location_text=True)
        emergency_location_error = None
        if not emergency_point or not in_davanagere(emergency_point):
            emergency_point = None
            emergency_location_error = (
                "The saved emergency pickup coordinates are missing or outside Davanagere. "
                "Correct the pickup location before calculating hospital routes."
            )

        preferred_hospital, hospital_error, hospital_error_status = (
            reporter_selected_hospital(emergency)
        )
        if hospital_error:
            return error(hospital_error, hospital_error_status)
        if preferred_hospital:
            return jsonify({
                "preferredHospital": preferred_hospital,
                "hospitalDirectory": hospital_directory,
                "candidates": [],
                "emergencyLocationError": emergency_location_error,
                "routingService": "OSRM (Open Source Routing Machine)",
            })

        if not emergency_point:
            return jsonify({
                "preferredHospital": None,
                "hospitalDirectory": hospital_directory,
                "candidates": [],
                "emergencyLocationError": emergency_location_error,
                "message": emergency_location_error,
                "routingService": "OSRM (Open Source Routing Machine)",
            })

        directory_candidates = [
            item for item in hospital_directory
            if item["active"]
            and coordinates(item)
            and in_davanagere(coordinates(item))
        ]
        if not directory_candidates:
            return jsonify({
                "preferredHospital": None,
                "hospitalDirectory": hospital_directory,
                "candidates": [],
                "message": "No active hospitals with verified saved coordinates are in the directory. Add or activate a hospital in Hospital Management.",
                "routingService": "OSRM (Open Source Routing Machine)",
            })

        travel_times, route_error = osrm_table(
            emergency_point,
            [
                (hospital["latitude"], hospital["longitude"])
                for hospital in directory_candidates
            ],
        )
        candidates = []
        emergency_type = emergency.get("emergencyType", "")
        for index, hospital in enumerate(directory_candidates):
            travel = travel_times[index] if travel_times else None
            candidate = dict(hospital)
            matching_facilities = matching_emergency_facilities(
                candidate,
                emergency_type,
            )
            has_facilities = bool(hospital_facilities(candidate))
            candidate["matchingFacilities"] = matching_facilities
            candidate["supportsEmergency"] = bool(matching_facilities)
            candidate["emergencySupport"] = (
                "Supported by recorded facilities"
                if matching_facilities
                else "No matching facility recorded"
                if has_facilities
                else "Facility support not recorded"
            )
            candidate["roadDistanceMeters"] = (
                travel["distanceMeters"] if travel else None
            )
            candidate["estimatedTravelSeconds"] = (
                travel["durationSeconds"] if travel else None
            )
            candidate["routeError"] = (
                route_error if route_error
                else None if travel
                else "OSRM could not find a drivable route to this hospital."
            )
            candidates.append(candidate)

        candidates.sort(key=lambda item: (
            not item["supportsEmergency"],
            item["estimatedTravelSeconds"] is None,
            item["estimatedTravelSeconds"] if item["estimatedTravelSeconds"] is not None else math.inf,
            item["roadDistanceMeters"] if item["roadDistanceMeters"] is not None else math.inf,
        ))
        routable = [
            item for item in candidates
            if item["estimatedTravelSeconds"] is not None
        ]
        recommended_id = routable[0]["hospitalId"] if routable else None
        return jsonify({
            "preferredHospital": None,
            "hospitalDirectory": hospital_directory,
            "candidates": candidates,
            "recommendedHospitalId": recommended_id,
            "routeError": route_error,
            "routingService": "OSRM (Open Source Routing Machine)",
        })
    except PyMongoError:
        app.logger.exception("Could not retrieve hospital options for assignment.")
        return error("Could not retrieve hospital options.", 503)


@app.route("/api/assignments/<assignment_id>/hospital-destination", methods=["POST"])
def confirm_assignment_hospital_destination(assignment_id):
    if not admin_required():
        return error("Admin login required.", 401)
    if not valid_object_id(assignment_id):
        return error("Invalid assignment ID.")
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return error("Select a hospital destination.")
    requested_hospital_id = str(data.get("hospitalId", "")).strip()
    if not requested_hospital_id:
        return error("Select a hospital destination.")

    try:
        assignment_object_id = ObjectId(assignment_id)
        assignment = assignments.find_one({
            "_id": assignment_object_id,
            "status": {"$nin": ["Completed", "Cancelled"]},
        })
        if not assignment:
            return error("Active assignment not found.", 404)
        if assignment.get("hospitalNotification"):
            return error(
                "The hospital journey has started; its destination cannot be changed.",
                409,
            )
        if not patient_pickup_complete(assignment):
            return error(
                "Confirm a hospital destination after the driver marks the patient as picked up.",
                409,
            )
        emergency = assignment_emergency_context(assignment)
        hospital, hospital_error, hospital_error_status = (
            reporter_selected_hospital(emergency)
        )
        if hospital_error:
            return error(hospital_error, hospital_error_status)

        if hospital:
            if hospital_identity(hospital) != requested_hospital_id:
                return error(
                    "The reporter-selected hospital must remain the destination.",
                    409,
                )
        else:
            if not valid_object_id(requested_hospital_id):
                return error("Select an active hospital from the saved directory.")
            saved_hospital = hospitals.find_one({
                "_id": ObjectId(requested_hospital_id),
                "active": {"$ne": False},
            })
            if not saved_hospital:
                return error(
                    "The selected hospital is no longer active in the directory.",
                    409,
                )
            hospital, hospital_error = validate_saved_hospital(
                hospital_snapshot(saved_hospital)
            )
            if hospital_error:
                return error(hospital_error, 422)

        destination_id = hospital_identity(hospital)
        if not destination_id:
            return error("The selected hospital has no stable directory identity.", 422)
        same_destination = (
            assignment.get("destinationHospitalId") == destination_id
            and bool(assignment.get("destinationHospital"))
        )
        update = {
            "$set": {
                "destinationHospitalId": destination_id,
                "destinationHospital": hospital,
                "hospitalDestinationConfirmedAt": now(),
                "updatedAt": now(),
            },
        }
        if not same_destination:
            update["$unset"] = {"hospitalRoute": ""}
        result = assignments.update_one(
            {
                "_id": assignment_object_id,
                "status": assignment.get("status"),
            },
            update,
        )
        if result.matched_count != 1:
            return error(
                "The assignment changed while confirming the destination. Refresh and retry.",
                409,
            )
        return jsonify({
            "message": "Hospital destination confirmed. Compare and confirm a road route next.",
            "destinationHospital": hospital,
            "hospitalRoute": (
                assignment.get("hospitalRoute") if same_destination else None
            ),
        })
    except PyMongoError:
        app.logger.exception("Could not confirm the hospital destination.")
        return error("Could not confirm the hospital destination.", 503)


@app.route("/api/assignments/<assignment_id>/hospital-routes", methods=["GET"])
def get_assignment_hospital_routes(assignment_id):
    if not admin_required():
        return error("Admin login required.", 401)
    if not valid_object_id(assignment_id):
        return error("Invalid assignment ID.")

    requested_hospital_id = request.args.get("hospitalId", "").strip()

    try:
        assignment = assignments.find_one({
            "_id": ObjectId(assignment_id),
            "status": {"$nin": ["Completed", "Cancelled"]},
        })
        if not assignment:
            return error("Active assignment not found.", 404)
        if not patient_pickup_complete(assignment):
            return error(
                "Compare hospital routes after the driver marks the patient as picked up.",
                409,
            )
        destination = assignment.get("destinationHospital")
        destination_id = (
            assignment.get("destinationHospitalId")
            or hospital_identity(destination)
        )
        if not destination or not destination_id:
            return error(
                "Confirm the hospital destination before comparing road routes.",
                409,
            )
        if requested_hospital_id != destination_id:
            return error(
                "The route destination must match the administrator-confirmed hospital.",
                409,
            )
        emergency = assignment_emergency_context(assignment)

        pickup_point = coordinates(emergency, allow_location_text=True)
        if not pickup_point or not in_davanagere(pickup_point):
            return error(
                "The saved emergency pickup coordinates are missing or outside Davanagere.",
                422,
            )

        hospital, hospital_error, hospital_error_status = (
            reporter_selected_hospital(emergency)
        )
        if hospital_error:
            return error(hospital_error, hospital_error_status)
        if hospital:
            if hospital_identity(hospital) != destination_id:
                return error(
                    "The reporter-selected hospital must remain the confirmed destination.",
                    409,
                )
            reporter_selected = True
        else:
            reporter_selected = False
            if not valid_object_id(destination_id):
                return error("The confirmed hospital is no longer in the saved directory.", 409)
            saved_hospital = hospitals.find_one({
                "_id": ObjectId(destination_id),
                "active": {"$ne": False},
            })
            if not saved_hospital:
                return error(
                    "The confirmed hospital is no longer active in the directory.",
                    409,
                )
            hospital, hospital_error = validate_saved_hospital(
                hospital_snapshot(saved_hospital)
            )
            if hospital_error:
                return error(hospital_error, 422)

        saved_route = None
        if (
            hospital_identity(destination) == hospital_identity(hospital)
            and assignment.get("hospitalRoute")
        ):
            saved_route = dict(assignment["hospitalRoute"])
            if saved_route.get("geometry"):
                saved_route.setdefault(
                    "routeId",
                    route_identifier(saved_route["geometry"]),
                )
                saved_route.setdefault(
                    "description",
                    "Previously confirmed route saved from OSRM.",
                )
                saved_route["isSavedRoute"] = True

        routes, fallback_message, route_error = osrm_hospital_route_options(
            pickup_point,
            (hospital["latitude"], hospital["longitude"]),
        )
        if route_error:
            if not saved_route:
                return error(route_error, 503)
            routes = [saved_route]
            fallback_message = (
                "OSRM is unavailable; showing the previously confirmed OSRM route."
            )
        osrm_route_count = len(routes)

        if saved_route and saved_route.get("routeId") not in {
            route["routeId"] for route in routes
        }:
            saved_route["routeNumber"] = len(routes) + 1
            saved_route.setdefault("isShortestDistance", False)
            saved_route.setdefault("isFastestTime", False)
            routes.append(saved_route)

        return jsonify({
            "hospital": hospital,
            "reporterSelected": reporter_selected,
            "routes": routes,
            "savedRouteId": (
                saved_route.get("routeId") if saved_route else None
            ),
            "message": fallback_message or (
                "OSRM returned one route; no alternatives are currently available."
                if osrm_route_count == 1
                else None
            ),
            "routingService": "OSRM (Open Source Routing Machine)",
        })
    except PyMongoError:
        app.logger.exception("Could not retrieve alternative hospital routes.")
        return error("Could not retrieve alternative hospital routes.", 503)


@app.route("/api/assignments/<assignment_id>/hospital-route", methods=["POST"])
def confirm_assignment_hospital(assignment_id):
    if not admin_required():
        return error("Admin login required.", 401)
    if not valid_object_id(assignment_id):
        return error("Invalid assignment ID.")
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return error("Select a hospital destination.")

    try:
        assignment_object_id = ObjectId(assignment_id)
        assignment = assignments.find_one({
            "_id": assignment_object_id,
            "status": {"$nin": ["Completed", "Cancelled"]},
        })
        if not assignment:
            return error("Active assignment not found.", 404)
        if assignment.get("hospitalNotification"):
            return error(
                "The hospital journey has started; its route cannot be changed.",
                409,
            )
        if not patient_pickup_complete(assignment):
            return error(
                "Confirm a hospital route only after the driver marks the patient as picked up.",
                409,
            )
        destination = assignment.get("destinationHospital")
        destination_id = (
            assignment.get("destinationHospitalId")
            or hospital_identity(destination)
        )
        selected_route_id = str(data.get("routeId", "")).strip()
        if not destination or not destination_id:
            return error(
                "Confirm the hospital destination before confirming a route.",
                409,
            )
        if not selected_route_id:
            return error("Select a route returned by OSRM before confirming it.")
        emergency = assignment_emergency_context(assignment)

        emergency_point = coordinates(emergency, allow_location_text=True)
        if not emergency_point or not in_davanagere(emergency_point):
            return error(
                "The saved emergency location is missing or outside Davanagere.",
                422,
            )
        hospital, hospital_error, hospital_error_status = (
            reporter_selected_hospital(emergency)
        )
        if hospital_error:
            return error(hospital_error, hospital_error_status)
        if hospital:
            hospital_id = hospital_identity(hospital)
        else:
            hospital_id = destination_id
            if not valid_object_id(hospital_id):
                return error("The confirmed hospital is no longer in the saved directory.", 409)
            hospital_record = hospitals.find_one({
                "_id": ObjectId(hospital_id),
                "active": {"$ne": False},
            })
            if not hospital_record:
                return error("The selected hospital is no longer active in the directory.", 409)
            hospital, hospital_error = validate_saved_hospital(
                hospital_snapshot(hospital_record)
            )
            if hospital_error:
                return error(hospital_error)

        if hospital_id != destination_id:
            return error(
                "The route destination must match the administrator-confirmed hospital.",
                409,
            )
        available_routes, fallback_message, route_error = osrm_hospital_route_options(
            emergency_point,
            (hospital["latitude"], hospital["longitude"]),
        )
        if route_error:
            return error(route_error, 503)
        route = next(
            (
                item for item in available_routes
                if item["routeId"] == selected_route_id
            ),
            None,
        )
        if not route:
            return error(
                "The selected OSRM route is no longer available. Compare routes again before confirming.",
                409,
            )
        hospital_route = {
            "routeId": route["routeId"],
            "routeNumber": route.get("routeNumber"),
            "description": route.get("description"),
            "isShortestDistance": route.get("isShortestDistance", False),
            "isFastestTime": route.get("isFastestTime", False),
            "geometry": route["geometry"],
            "distanceMeters": route["distanceMeters"],
            "durationSeconds": route["durationSeconds"],
            "intersections": route["intersections"],
            "routeProvider": "OSRM (Open Source Routing Machine)",
            "isFallback": route.get("isFallback", False),
        }
        updated = assignments.update_one(
            {
                "_id": assignment_object_id,
                "status": assignment.get("status"),
                "destinationHospitalId": destination_id,
            },
            {"$set": {
                "hospitalRoute": hospital_route,
                "updatedAt": now(),
            }},
        )
        if updated.matched_count != 1:
            return error("The assignment is no longer active.", 409)
        return jsonify({
            "destinationHospital": hospital,
            "hospitalRoute": hospital_route,
            "message": fallback_message,
        })
    except PyMongoError:
        app.logger.exception("Could not save the confirmed OSRM hospital route.")
        return error("Could not save the confirmed OSRM hospital route.", 503)


@app.route(
    "/api/assignments/<assignment_id>/hospital-notification",
    methods=["POST"],
)
def start_hospital_journey_notification(assignment_id):
    if not admin_required():
        return error("Admin login required.", 401)
    if not valid_object_id(assignment_id):
        return error("Invalid assignment ID.")

    try:
        assignment_object_id = ObjectId(assignment_id)
        assignment = assignments.find_one({"_id": assignment_object_id})
        if not assignment:
            return error("Active assignment not found.", 404)
        assignment_status = str(assignment.get("status", "")).strip().casefold()
        if assignment_status == "cancelled":
            return error("Active assignment not found.", 404)
        existing_notification = assignment.get("hospitalNotification")
        if assignment_status == "completed":
            if (
                isinstance(existing_notification, dict)
                and existing_notification.get("hospitalId")
                == str(assignment.get("destinationHospitalId") or "")
            ):
                return jsonify({
                    "message": "The in-system hospital notification already exists.",
                    "notification": existing_notification,
                    "alreadySent": True,
                })
            return error("A completed assignment cannot start a hospital journey.", 409)
        if not patient_pickup_complete(assignment):
            return error(
                "The hospital notification can be sent only after patient pickup.",
                409,
            )

        destination_id = str(assignment.get("destinationHospitalId") or "")
        destination, destination_error = validate_saved_hospital(
            assignment.get("destinationHospital")
        )
        if destination_error:
            return error("Confirm a valid hospital destination before starting the journey.", 409)
        if destination.get("hospitalId") != destination_id:
            return error(
                "The saved hospital destination does not match the confirmed hospital.",
                409,
            )

        route = assignment.get("hospitalRoute")
        if (
            not isinstance(route, dict)
            or not route.get("routeId")
            or not isinstance(route.get("geometry"), list)
            or not route["geometry"]
        ):
            return error(
                "Confirm an OSRM hospital route before starting the journey.",
                409,
            )
        duration_value = route.get("durationSeconds")
        if (
            isinstance(duration_value, bool)
            or not isinstance(duration_value, (int, float))
        ):
            return error("The confirmed OSRM route has no valid arrival estimate.", 409)
        try:
            duration_seconds = float(duration_value)
        except (TypeError, ValueError, OverflowError):
            return error("The confirmed OSRM route has no valid arrival estimate.", 409)
        if not math.isfinite(duration_seconds) or duration_seconds < 0:
            return error("The confirmed OSRM route has no valid arrival estimate.", 409)

        if existing_notification:
            if (
                not isinstance(existing_notification, dict)
                or existing_notification.get("hospitalId") != destination_id
            ):
                return error(
                    "A notification already exists for a different hospital destination.",
                    409,
                )
            return jsonify({
                "message": "The in-system hospital notification already exists.",
                "notification": existing_notification,
                "alreadySent": True,
            })

        started_at = datetime.now(timezone.utc)
        started_at_text = started_at.isoformat()
        try:
            estimated_arrival = (
                started_at + timedelta(seconds=duration_seconds)
            ).isoformat()
        except OverflowError:
            return error("The confirmed OSRM route has no valid arrival estimate.", 409)
        notification = {
            "notificationId": str(assignment_object_id),
            "assignmentId": str(assignment_object_id),
            "hospitalId": destination_id,
            "hospitalName": destination["name"],
            "emergencyType": assignment.get("emergencyType") or "Emergency",
            "ambulanceRegistration": (
                assignment.get("vehicleNumber") or "Registration unavailable"
            ),
            "estimatedArrivalAt": estimated_arrival,
            "estimatedTravelSecondsRemaining": duration_seconds,
            "status": "En Route",
            "createdAt": started_at_text,
            "updatedAt": started_at_text,
        }
        result = assignments.update_one(
            {
                "_id": assignment_object_id,
                "status": assignment.get("status"),
                "destinationHospitalId": destination_id,
                "hospitalRoute.routeId": route.get("routeId"),
                "hospitalNotification": {"$exists": False},
            },
            {"$set": {
                "hospitalNotification": notification,
                "updatedAt": started_at_text,
            }},
        )
        if result.matched_count != 1:
            latest = assignments.find_one({"_id": assignment_object_id})
            saved_notification = (latest or {}).get("hospitalNotification")
            if (
                isinstance(saved_notification, dict)
                and saved_notification.get("hospitalId") == destination_id
            ):
                return jsonify({
                    "message": "The in-system hospital notification already exists.",
                    "notification": saved_notification,
                    "alreadySent": True,
                })
            return error(
                "The assignment changed while starting the hospital journey. Refresh and retry.",
                409,
            )

        return jsonify({
            "message": "In-system hospital notification created.",
            "notification": notification,
            "alreadySent": False,
        })
    except PyMongoError:
        app.logger.exception("Could not save the hospital journey notification.")
        return error("Could not save the hospital journey notification.", 503)


@app.route(
    "/api/assignments/<assignment_id>/hospital-notification",
    methods=["PATCH"],
)
def update_hospital_journey_notification_eta(assignment_id):
    if not admin_required():
        return error("Admin login required.", 401)
    if not valid_object_id(assignment_id):
        return error("Invalid assignment ID.")

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return error("Provide the remaining OSRM travel time.")
    remaining_value = data.get("remainingSeconds")
    if (
        isinstance(remaining_value, bool)
        or not isinstance(remaining_value, (int, float))
    ):
        return error("Remaining OSRM travel time must be a non-negative number.")
    arrived_at_hospital = data.get("arrivedAtHospital", False)
    if not isinstance(arrived_at_hospital, bool):
        return error("Hospital arrival confirmation must be a boolean.")
    try:
        remaining_seconds = float(remaining_value)
    except (TypeError, ValueError, OverflowError):
        return error("Remaining OSRM travel time must be a non-negative number.")
    if not math.isfinite(remaining_seconds) or remaining_seconds < 0:
        return error("Remaining OSRM travel time must be a non-negative number.")
    if arrived_at_hospital and remaining_seconds != 0:
        return error("Hospital arrival confirmation requires zero remaining travel time.")

    try:
        assignment_object_id = ObjectId(assignment_id)
        assignment = assignments.find_one({
            "_id": assignment_object_id,
            "status": {"$nin": ["Completed", "Cancelled"]},
        })
        if not assignment:
            return error("Active assignment not found.", 404)
        notification = assignment.get("hospitalNotification")
        if not isinstance(notification, dict):
            return error("No in-system hospital notification exists for this journey.", 409)
        hospital_id = str(notification.get("hospitalId") or "")
        if (
            not hospital_id
            or hospital_id != str(assignment.get("destinationHospitalId") or "")
        ):
            return error("The hospital notification is no longer updateable.", 409)
        if arrived_at_hospital and notification.get("status") == "Arrived":
            if not assignment_event_datetime(notification.get("arrivedAt")):
                return error("The saved hospital arrival time is invalid.", 409)
            return jsonify({
                "message": "Hospital arrival was already saved.",
                "notification": notification,
                "alreadyArrived": True,
            })
        if notification.get("status") != "En Route":
            return error("The hospital notification is no longer updateable.", 409)

        updated_at = datetime.now(timezone.utc)
        updated_at_text = updated_at.isoformat()
        if arrived_at_hospital:
            estimated_arrival = updated_at_text
        else:
            try:
                estimated_arrival = (
                    updated_at + timedelta(seconds=remaining_seconds)
                ).isoformat()
            except OverflowError:
                return error("Remaining OSRM travel time is outside the supported range.")
        notification_updates = {
            "hospitalNotification.estimatedArrivalAt": estimated_arrival,
            "hospitalNotification.estimatedTravelSecondsRemaining": remaining_seconds,
            "hospitalNotification.updatedAt": updated_at_text,
            "updatedAt": updated_at_text,
        }
        if arrived_at_hospital:
            notification_updates.update({
                "hospitalNotification.status": "Arrived",
                "hospitalNotification.arrivedAt": updated_at_text,
            })
        result = assignments.update_one(
            {
                "_id": assignment_object_id,
                "status": assignment.get("status"),
                "destinationHospitalId": hospital_id,
                "hospitalNotification.hospitalId": hospital_id,
                "hospitalNotification.status": "En Route",
            },
            {"$set": notification_updates},
        )
        if result.matched_count != 1:
            return error(
                "The hospital notification changed before its ETA could be updated.",
                409,
            )

        updated_notification = {
            **notification,
            "estimatedArrivalAt": estimated_arrival,
            "estimatedTravelSecondsRemaining": remaining_seconds,
            "updatedAt": updated_at_text,
        }
        if arrived_at_hospital:
            updated_notification.update({
                "status": "Arrived",
                "arrivedAt": updated_at_text,
            })
        response_data = {
            "message": (
                "Hospital arrival saved."
                if arrived_at_hospital
                else "Hospital arrival estimate updated."
            ),
            "notification": updated_notification,
        }
        if arrived_at_hospital:
            response_data["alreadyArrived"] = False
        return jsonify(response_data)
    except PyMongoError:
        app.logger.exception("Could not update the hospital notification ETA.")
        return error("Could not update the hospital notification ETA.", 503)


# --------------------------------------------------
# DRIVER APIs
# --------------------------------------------------

@app.route("/api/assignments/<assignment_id>/complete", methods=["POST"])
def complete_hospital_assignment(assignment_id):
    if not admin_required():
        return error("Admin login required.", 401)
    if not valid_object_id(assignment_id):
        return error("Invalid assignment ID.")

    try:
        assignment_object_id = ObjectId(assignment_id)

        def complete(mongo_session):
            item = assignments.find_one(
                {"_id": assignment_object_id},
                session=mongo_session,
            )
            if not item:
                raise AssignmentConflict("Active assignment not found.", 404)
            if str(item.get("status", "")).strip().casefold() == "completed":
                if item.get("arrivalConfirmed") is True:
                    return {
                        "alreadyCompleted": True,
                        "hospitalNotification": item.get("hospitalNotification"),
                    }
                raise AssignmentConflict("Assignment is already completed.", 409)
            if str(item.get("status", "")).strip().casefold() == "cancelled":
                raise AssignmentConflict("Active assignment not found.", 404)
            if not patient_pickup_complete(item):
                raise AssignmentConflict(
                    "Patient pickup must be complete before the hospital journey can finish.",
                    409,
                )
            if not item.get("destinationHospitalId") or not item.get("destinationHospital"):
                raise AssignmentConflict("The hospital destination is not confirmed.", 409)
            if not item.get("hospitalRoute"):
                raise AssignmentConflict("The hospital route is not confirmed.", 409)
            destination, destination_error = validate_saved_hospital(
                item["destinationHospital"]
            )
            if destination_error:
                raise AssignmentConflict(destination_error, 409)
            if destination.get("hospitalId") != str(item["destinationHospitalId"]):
                raise AssignmentConflict(
                    "The saved hospital destination does not match the confirmed hospital.",
                    409,
                )

            notification = item.get("hospitalNotification")
            if (
                not isinstance(notification, dict)
                or notification.get("hospitalId")
                != str(item.get("destinationHospitalId") or "")
                or notification.get("status") != "Arrived"
            ):
                raise AssignmentConflict(
                    "The ambulance must arrive at the hospital before the assignment can be completed.",
                    409,
                )
            hospital_arrived_at = assignment_event_datetime(
                notification.get("arrivedAt")
            )
            if not hospital_arrived_at:
                raise AssignmentConflict(
                    "A valid hospital arrival time is required before completion.",
                    409,
                )
            completed_datetime = now_datetime()
            remaining_arrival_hold = timedelta(seconds=10) - (
                completed_datetime - hospital_arrived_at
            )
            if remaining_arrival_hold.total_seconds() > 0:
                remaining_seconds = math.ceil(
                    remaining_arrival_hold.total_seconds()
                )
                raise AssignmentConflict(
                    "Keep the ambulance at the hospital for 10 seconds before completing the assignment. "
                    f"{remaining_seconds} second(s) remain.",
                    409,
                )
            completed_at = completed_datetime.isoformat()
            assignment_updates = {
                "status": "Completed",
                "completedAt": completed_at,
                "arrivalConfirmed": True,
                "updatedAt": completed_at,
            }
            completed_notification = {
                **notification,
                "estimatedArrivalAt": (
                    notification.get("estimatedArrivalAt")
                    or notification.get("arrivedAt")
                ),
                "status": "Arrived",
                "updatedAt": completed_at,
            }
            assignment_updates["hospitalNotification"] = completed_notification

            assignment_result = assignments.update_one(
                {"_id": assignment_object_id, "status": item["status"]},
                {"$set": assignment_updates},
                session=mongo_session,
            )
            if assignment_result.matched_count != 1:
                raise AssignmentConflict("Assignment changed while confirming arrival.", 409)

            ambulance_id = item.get("ambulanceId")
            if not valid_object_id(ambulance_id):
                raise AssignmentConflict("The assignment has no valid ambulance.", 409)
            ambulance_result = ambulances.update_one(
                {"_id": ObjectId(ambulance_id), "active": True},
                {"$set": {
                    "status": "Available",
                    "availabilityStatus": "Available",
                    "dutyStatus": "On Duty",
                    "currentLocation": destination["address"] or destination["name"],
                    "latitude": destination["latitude"],
                    "longitude": destination["longitude"],
                    "updatedAt": completed_at,
                }},
                session=mongo_session,
            )
            if ambulance_result.matched_count != 1:
                raise AssignmentConflict("Assigned ambulance could not be released.", 409)

            emergency_id = item.get("emergencyId")
            if valid_object_id(emergency_id):
                reports.update_one(
                    {"_id": ObjectId(emergency_id)},
                    {"$set": {"status": "Completed", "updatedAt": completed_at}},
                    session=mongo_session,
                )
            return {
                "alreadyCompleted": False,
                "hospitalNotification": completed_notification,
            }

        with client.start_session() as mongo_session:
            outcome = mongo_session.with_transaction(complete)
        return jsonify({
            "message": (
                "Hospital arrival was already confirmed."
                if outcome["alreadyCompleted"]
                else "Hospital arrival confirmed. Assignment completed and ambulance returned to Available."
            ),
            **outcome,
        })
    except AssignmentConflict as conflict:
        return error(str(conflict), conflict.status_code)
    except PyMongoError:
        app.logger.exception("Could not complete hospital assignment.")
        return error("Could not confirm hospital arrival and complete the assignment.", 503)


@app.route(
    "/api/assignments/<assignment_id>/pickup-simulation/start",
    methods=["POST"],
)
def start_admin_pickup_simulation(assignment_id):
    if not admin_required():
        return error("Admin login required.", 401)
    if not valid_object_id(assignment_id):
        return error("Invalid assignment ID.")

    try:
        assignment_object_id = ObjectId(assignment_id)
        simulation_id = uuid.uuid4().hex
        simulation_started_at = now_datetime()

        def start_simulation(mongo_session):
            assignment = assignments.find_one(
                {
                    "_id": assignment_object_id,
                    "status": {"$nin": ["Completed", "Cancelled"]},
                },
                session=mongo_session,
            )
            if not assignment:
                raise AssignmentConflict("Active assignment not found.", 404)
            if patient_pickup_complete(assignment):
                raise AssignmentConflict(
                    "The patient is already marked as picked up.",
                    409,
                )
            if assignment.get("status") not in {"Assigned", "Accepted"}:
                raise AssignmentConflict(
                    "Demo Simulation can start only before the driver journey begins.",
                    409,
                )
            if (
                assignment.get("pickupSimulationId")
                or assignment_event_datetime(
                    assignment.get("simulationEnRouteAt")
                )
            ):
                raise AssignmentConflict(
                    "Demo Simulation has already started for this assignment.",
                    409,
                )
            route = assignment.get("route")
            if not isinstance(route, list) or len(route) < 2:
                raise AssignmentConflict(
                    "A saved road route is required for pickup simulation.",
                    409,
                )
            ambulance_id = assignment.get("ambulanceId")
            if not valid_object_id(ambulance_id):
                raise AssignmentConflict(
                    "The assignment has no valid ambulance.",
                    409,
                )

            result = assignments.update_one(
                {
                    "_id": assignment_object_id,
                    "status": assignment.get("status"),
                    "pickupSimulationId": {"$exists": False},
                },
                {"$set": {
                    "status": "En Route",
                    "simulationEnRouteAt": simulation_started_at,
                    "pickupSimulationId": simulation_id,
                    "pickupSource": "admin-simulation",
                    "updatedAt": now(),
                }, "$unset": {
                    "simulationArrivedAt": "",
                    "simulationPickedUpAt": "",
                }},
                session=mongo_session,
            )
            if result.matched_count != 1:
                raise AssignmentConflict(
                    "The assignment changed before its simulation started.",
                    409,
                )

            _, duty_status, availability_status = ambulance_status_fields(
                {"status": "En Route"},
                assignment,
            )
            ambulance_result = ambulances.update_one(
                {
                    "_id": ObjectId(ambulance_id),
                    "active": True,
                    "status": {
                        "$in": [*ACTIVE_ASSIGNMENT_STATUSES, "Available"],
                    },
                },
                {"$set": {
                    "status": "En Route",
                    "dutyStatus": duty_status,
                    "availabilityStatus": availability_status,
                    "updatedAt": now(),
                }},
                session=mongo_session,
            )
            if ambulance_result.matched_count != 1:
                raise AssignmentConflict("Ambulance status changed. Refresh and try again.")
            return {
                "simulationId": simulation_id,
                "simulationEnRouteAt": simulation_started_at.isoformat(),
            }

        with client.start_session() as mongo_session:
            outcome = mongo_session.with_transaction(start_simulation)
        return jsonify(outcome)
    except AssignmentConflict as conflict:
        return error(str(conflict), conflict.status_code)
    except PyMongoError:
        app.logger.exception("Could not start the admin pickup simulation.")
        return error("Could not start the pickup simulation.", 503)


@app.route(
    "/api/assignments/<assignment_id>/pickup-simulation/arrived",
    methods=["POST"],
)
def confirm_admin_pickup_simulation_arrival(assignment_id):
    if not admin_required():
        return error("Admin login required.", 401)
    if not valid_object_id(assignment_id):
        return error("Invalid assignment ID.")

    data = request.get_json(silent=True) or {}
    simulation_id = data.get("simulationId") if isinstance(data, dict) else None
    if not isinstance(simulation_id, str) or not simulation_id.strip():
        return error("A valid admin simulation ID is required.")

    try:
        assignment_object_id = ObjectId(assignment_id)

        def mark_arrived(mongo_session):
            item = assignments.find_one(
                {
                    "_id": assignment_object_id,
                    "status": {"$nin": ["Completed", "Cancelled"]},
                },
                session=mongo_session,
            )
            if not item:
                raise AssignmentConflict("Active assignment not found.", 404)
            if item.get("pickupSimulationId") != simulation_id:
                raise AssignmentConflict(
                    "Start this admin simulation before confirming arrival.",
                    409,
                )
            simulation_started_at = assignment_event_datetime(
                item.get("simulationEnRouteAt")
            )
            if simulation_started_at is None:
                raise AssignmentConflict(
                    "The admin simulation start time is missing or invalid.",
                    409,
                )
            existing_arrival = assignment_event_datetime(
                item.get("simulationArrivedAt")
            )
            if existing_arrival is not None:
                return {
                    "status": item["status"],
                    "alreadySaved": True,
                    "simulationArrivedAt": existing_arrival.isoformat(),
                }

            simulation_arrived_at = now_datetime()
            if simulation_arrived_at <= simulation_started_at:
                raise AssignmentConflict(
                    "The simulation arrival time must follow its start time.",
                    409,
                )
            result = assignments.update_one(
                {
                    "_id": assignment_object_id,
                    "status": item["status"],
                    "pickupSimulationId": simulation_id,
                },
                {"$set": {
                    "status": "Arrived",
                    "simulationArrivedAt": simulation_arrived_at,
                    "pickupSource": "admin-simulation",
                    "updatedAt": now(),
                }},
                session=mongo_session,
            )
            if result.matched_count != 1:
                raise AssignmentConflict(
                    "Assignment changed before simulated arrival was saved.",
                    409,
                )

            _, duty_status, availability_status = ambulance_status_fields(
                {"status": "Arrived"},
                item,
            )
            ambulance_result = ambulances.update_one(
                {
                    "_id": ObjectId(item["ambulanceId"]),
                    "active": True,
                    "status": {
                        "$in": [*ACTIVE_ASSIGNMENT_STATUSES, "Available"],
                    },
                },
                {"$set": {
                    "status": "Arrived",
                    "dutyStatus": duty_status,
                    "availabilityStatus": availability_status,
                    "updatedAt": now(),
                }},
                session=mongo_session,
            )
            if ambulance_result.matched_count != 1:
                raise AssignmentConflict("Ambulance status changed. Refresh and try again.")
            return {
                "status": "Arrived",
                "alreadySaved": False,
                "simulationArrivedAt": simulation_arrived_at.isoformat(),
            }

        with client.start_session() as mongo_session:
            outcome = mongo_session.with_transaction(mark_arrived)
        return jsonify(outcome)
    except AssignmentConflict as conflict:
        return error(str(conflict), conflict.status_code)
    except PyMongoError:
        app.logger.exception("Could not save simulated pickup arrival.")
        return error("Could not confirm simulated arrival.", 503)


@app.route("/api/driver/assignment", methods=["GET"])
def driver_assignment():
    if not driver_required():
        return error("Driver login required.", 401)

    try:
        item = assignments.find_one(
            {
                "driverId": session["driverId"],
                "status": {"$nin": ["Completed", "Cancelled"]},
            },
            sort=[("createdAt", DESCENDING)],
        )

        response = jsonify(serialize_assignment(item))
        response.headers["Cache-Control"] = "no-store"
        return response
    except PyMongoError:
        return error("Could not retrieve driver assignment.", 503)


@app.route("/api/driver/status", methods=["PATCH"])
def update_driver_status():
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return error("Invalid duty status.")
    if set(data) - {"status", "assignmentId", "source", "simulationId"}:
        return error("Invalid duty status.")
    status = data.get("status")

    if status == "Completed":
        return error(
            "Assignment completion is saved automatically after hospital arrival.",
            409,
        )

    allowed = {"Accepted", "En Route", "Arrived", "Picked Up"}

    if not isinstance(status, str) or status not in allowed:
        return error("Invalid duty status.")

    pickup_simulation = (
        status == "Picked Up"
        and data.get("source") == "pickup-simulation"
    )
    driver_route_simulation = (
        status == "Arrived"
        and data.get("source") == "route-simulation"
    )
    admin_pickup_simulation = (
        pickup_simulation and session.get("role") == "admin"
    )
    if driver_route_simulation and not driver_required():
        return error("Driver login required.", 401)
    if data.get("simulationId") is not None and not admin_pickup_simulation:
        return error("A simulation ID is valid only for an admin pickup simulation.")
    if status == "Picked Up" and not pickup_simulation and not driver_required():
        return error("Driver login required.", 401)
    if pickup_simulation:
        assignment_id = data.get("assignmentId")
        if not valid_object_id(assignment_id):
            return error("A valid assignment ID is required for pickup confirmation.")
        if session.get("role") not in {"admin", "driver"}:
            return error("Admin or driver login required.", 401)
        if admin_pickup_simulation and (
            not isinstance(data.get("simulationId"), str)
            or not data["simulationId"].strip()
        ):
            return error("A valid admin simulation ID is required.")
    else:
        assignment_id = data.get("assignmentId")
        if data.get("source") and not driver_route_simulation:
            return error("Invalid duty status.")
        if not driver_required():
            return error("Driver login required.", 401)
        if not valid_object_id(assignment_id):
            return error("A valid assignment ID is required.")

    try:
        def update_status(mongo_session):
            assignment_query = {
                "_id": ObjectId(assignment_id),
                "status": {"$nin": ["Completed", "Cancelled"]},
            }
            if not pickup_simulation or driver_required():
                assignment_query["driverId"] = session["driverId"]
            item = assignments.find_one(
                assignment_query,
                session=mongo_session,
            )
            if not item:
                raise AssignmentConflict("No active assignment found.", 404)

            if status == "Picked Up" and patient_pickup_complete(item):
                return {
                    "status": item["status"],
                    "alreadySaved": True,
                    "timestampRecorded": False,
                }

            if pickup_simulation and str(item.get("status", "")).strip().casefold() in {
                "picked up",
                "patient picked up",
            }:
                return {
                    "status": item["status"],
                    "alreadySaved": True,
                }

            en_route_at = assignment_event_datetime(item.get("enRouteAt"))
            arrived_at = assignment_event_datetime(item.get("arrivedAt"))
            if status == "Arrived":
                if driver_route_simulation and item.get("status") != "En Route":
                    raise AssignmentConflict(
                        "Start the En Route journey before simulating arrival.",
                        409,
                    )
                if driver_route_simulation and (
                    not isinstance(item.get("route"), list)
                    or len(item["route"]) < 2
                ):
                    raise AssignmentConflict(
                        "A saved OSRM route is required for simulated arrival.",
                        409,
                    )
                if en_route_at is None:
                    raise AssignmentConflict(
                        "Confirm En Route before confirming arrival at the pickup location.",
                        409,
                    )
                if item.get("status") not in {"En Route", "Arrived"}:
                    raise AssignmentConflict(
                        "Arrival can be confirmed only after the ambulance is En Route.",
                        409,
                    )
                if arrived_at is not None and arrived_at <= en_route_at:
                    raise AssignmentConflict(
                        "The saved arrival timestamp is not later than the departure timestamp.",
                        409,
                    )

            simulation_arrived_at = None
            if admin_pickup_simulation:
                simulation_en_route_at = assignment_event_datetime(
                    item.get("simulationEnRouteAt")
                )
                if (
                    not simulation_en_route_at
                    or item.get("pickupSimulationId") != data["simulationId"]
                ):
                    raise AssignmentConflict(
                        "Start this admin simulation before saving patient pickup.",
                        409,
                    )
                simulation_arrived_at = assignment_event_datetime(
                    item.get("simulationArrivedAt")
                )
                if (
                    item.get("status") != "Arrived"
                    or simulation_arrived_at is None
                ):
                    raise AssignmentConflict(
                        "The ambulance must reach the pickup location in the simulation first.",
                        409,
                    )
                if simulation_arrived_at <= simulation_en_route_at:
                    raise AssignmentConflict(
                        "The saved simulation arrival time must follow its start time.",
                        409,
                    )
            elif pickup_simulation and (
                en_route_at is None
                or arrived_at is None
                or arrived_at <= en_route_at
            ):
                raise AssignmentConflict(
                    "Confirm En Route and Arrived before saving patient pickup.",
                    409,
                )
            elif status == "Picked Up":
                simulation_started_at = assignment_event_datetime(
                    item.get("simulationEnRouteAt")
                )
                simulation_arrived_at = assignment_event_datetime(
                    item.get("simulationArrivedAt")
                )
                real_arrival_is_valid = bool(
                    en_route_at
                    and arrived_at
                    and arrived_at > en_route_at
                )
                simulated_arrival_is_valid = bool(
                    item.get("pickupSource") == "admin-simulation"
                    and simulation_started_at
                    and simulation_arrived_at
                    and simulation_arrived_at > simulation_started_at
                )
                if (
                    item.get("status") != "Arrived"
                    or not (real_arrival_is_valid or simulated_arrival_is_valid)
                ):
                    raise AssignmentConflict(
                        "Confirm arrival at the pickup location before confirming patient pickup.",
                        409,
                    )

            updated_at = now()
            assignment_updates = {
                "status": status,
                "updatedAt": updated_at,
            }
            if admin_pickup_simulation:
                simulation_picked_up_at = now_datetime()
                assignment_updates.update({
                    "simulationArrivedAt": simulation_arrived_at,
                    "simulationPickedUpAt": simulation_picked_up_at,
                    "pickupSource": "admin-simulation",
                })
            else:
                simulation_picked_up_at = None
            timestamp_recorded = False
            event_timestamp_field = {
                "En Route": "enRouteAt",
                "Arrived": "arrivedAt",
            }.get(status)
            if event_timestamp_field and not item.get(event_timestamp_field):
                event_time = now_datetime()
                if status == "Arrived" and event_time <= en_route_at:
                    raise AssignmentConflict(
                        "Arrival time must be later than the saved departure time.",
                        409,
                    )
                assignment_updates[event_timestamp_field] = event_time
                timestamp_recorded = True
                if driver_route_simulation:
                    assignment_updates["simulationArrivedAt"] = event_time
                    assignment_updates["pickupSource"] = "driver-simulation"

            assignment_update_query = {
                "_id": ObjectId(assignment_id),
                "status": item["status"],
            }
            if not pickup_simulation or driver_required():
                assignment_update_query["driverId"] = session["driverId"]
            result = assignments.update_one(
                assignment_update_query,
                {"$set": assignment_updates},
                session=mongo_session,
            )
            if result.matched_count != 1:
                raise AssignmentConflict("Assignment status changed. Refresh and try again.")

            ambulance_status = "Available" if status == "Completed" else status
            _, duty_status, availability_status = ambulance_status_fields(
                {"status": ambulance_status},
                item if status != "Completed" else None,
            )
            ambulance_result = ambulances.update_one(
                {
                    "_id": ObjectId(item["ambulanceId"]),
                    "active": True,
                    "status": {
                        "$in": [*ACTIVE_ASSIGNMENT_STATUSES, "Available"],
                    },
                },
                {"$set": {
                    "status": ambulance_status,
                    "dutyStatus": duty_status,
                    "availabilityStatus": availability_status,
                    "updatedAt": now(),
                }},
                session=mongo_session,
            )
            if ambulance_result.matched_count != 1:
                raise AssignmentConflict("Ambulance status changed. Refresh and try again.")

            if status == "Completed":
                reports.update_one(
                    {"_id": ObjectId(item["emergencyId"])},
                    {"$set": {"status": "Completed"}},
                    session=mongo_session,
                )
            return {
                "status": status,
                "alreadySaved": False,
                "timestampRecorded": timestamp_recorded,
                **(
                    {"simulationPickedUpAt": simulation_picked_up_at.isoformat()}
                    if simulation_picked_up_at
                    else {}
                ),
            }

        with client.start_session() as mongo_session:
            outcome = mongo_session.with_transaction(update_status)
        return jsonify({
            "message": (
                "Patient pickup was already saved."
                if outcome["alreadySaved"]
                else "Duty status updated successfully."
            ),
            **outcome,
        })

    except AssignmentConflict as conflict:
        return error(str(conflict), conflict.status_code)
    except PyMongoError:
        app.logger.exception("Could not atomically update driver assignment status.")
        return error("Could not update duty status.", 503)


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=True)
