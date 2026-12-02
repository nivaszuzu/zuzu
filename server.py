import base64
import hashlib
import hmac
import http.server
import ipaddress
import re
import json
import os
import secrets
import socket
import socketserver
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
import xml.etree.ElementTree as ET

from db import (
    DatasetRevisionConflict,
    export_v2_compatible_state,
    get_conn,
    get_dataset_sync,
    hash_password,
    import_v2_dataset_transactional,
    init_db,
    add_booking_payment_db,
    create_booking_db,
    create_or_update_customer_db,
    create_inventory_item_db,
    delete_booking_db,
    delete_customer_db,
    delete_inventory_item_db,
    delete_payment_db,
    list_customers_db,
    list_inventory_db,
    normalize_phone,
    patch_booking_db,
    patch_inventory_item_db,
    patch_payment_db,
    now_ts,
    verify_password,
)

DATA_DIR = os.environ.get("DATA_DIR", "/data")
DATA_FILE = os.path.join(DATA_DIR, "zuzu_dataset.json")
DB_PATH = os.environ.get("DB_PATH", os.path.join(DATA_DIR, "zuzu_studio.db"))
BACKUP_DIR = os.path.join(DATA_DIR, "backups")
PORT = int(os.environ.get("PORT", "8080"))
MAX_BODY_BYTES = 12 * 1024 * 1024
SESSION_TTL_SECONDS = 7 * 24 * 3600
COOKIE_NAME = "zuzu_session"
COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "false").lower() in ("1", "true", "yes")
ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "admin")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
ALLOW_HOSTS = {
    h.strip().lower()
    for h in os.environ.get("RADICALE_ALLOW_HOSTS", "").split(",")
    if h.strip()
}

ALLOWED_STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/manifest.json": ("manifest.json", "application/manifest+json"),
    "/vendor/jsQR.js": ("vendor/jsQR.js", "text/javascript; charset=utf-8"),
    "/icon-192.png": ("icon-192.png", "image/png"),
}

IMMICH_BASE_URL = os.environ.get("IMMICH_BASE_URL", "http://192.168.0.169:9875").rstrip("/")
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl): return None
_IMMICH_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
def _immich_call(api_key, path, payload=None):
    if not path.startswith("/") or ".." in path or path.startswith("//"): raise ValueError("bad path")
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(IMMICH_BASE_URL + "/api" + path, data=data, method="POST" if data else "GET",
        headers={"Accept":"application/json, image/*, video/*", "x-api-key":api_key, **({"Content-Type":"application/json"} if data else {})})
    try:
        with _IMMICH_OPENER.open(req, timeout=15) as r: return r.status, r.read(8*1024*1024+1), r.headers.get("Content-Type","application/octet-stream")
    except urllib.error.HTTPError as e: return e.code, e.read(1024*1024), e.headers.get("Content-Type","application/json")

_IMMICH_VERSION_CACHE = {"checked_at": float("-inf"), "version": None}
_IMMICH_VERSION_LOCK = threading.Lock()

def _immich_server_version(api_key):
    now = time.monotonic()
    with _IMMICH_VERSION_LOCK:
        if now - _IMMICH_VERSION_CACHE["checked_at"] < 600:
            return _IMMICH_VERSION_CACHE["version"]
        version = None
        try:
            status, body, _ = _immich_call(api_key, "/server/version")
            if status < 400:
                data = json.loads(body)
                version = (int(data["major"]), int(data["minor"]), int(data.get("patch", 0)))
        except Exception:
            version = None
        _IMMICH_VERSION_CACHE["checked_at"] = now
        _IMMICH_VERSION_CACHE["version"] = version
        return version

_IMMICH_ID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
_IMMICH_IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp", "image/avif", "image/gif"}


_IMMICH_BUCKET_DATE = re.compile(r"([0-9]{4}-[0-9]{2}-[0-9]{2})(?:T00:00:00(?:\.0+)?Z)?")
_IMMICH_BUCKET_CURSOR = re.compile(r"b:([0-9]{4}-[0-9]{2}-[0-9]{2}):([0-9]{1,7})")
_IMMICH_VIDEO_TYPES = {"video/mp4", "video/webm", "video/quicktime", "video/ogg", "video/x-m4v"}
_IMMICH_MEDIA_LIMIT = 8 * 1024 * 1024


def _immich_asset_date(timestamp, offset=0):
    if not isinstance(timestamp, str) or not re.match(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", timestamp):
        return ""
    if isinstance(offset, (int, float)) and -24 <= offset <= 24 and offset:
        try:
            recorded = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
            return (recorded + timedelta(hours=offset)).date().isoformat()
        except (ValueError, OverflowError):
            pass
    return timestamp[:10]


def _immich_bucket_timeline(api_key, cursor, size, sort):
    position = _IMMICH_BUCKET_CURSOR.fullmatch(cursor) if cursor else None
    if cursor and not position:
        return 400, None
    params = {"visibility": "timeline", "withPartners": "true"}
    if sort == "added":
        params["orderBy"] = "createdAt"
    status, body, _ = _immich_call(api_key, "/timeline/buckets?" + urllib.parse.urlencode(params))
    if status != 200:
        return status, None
    buckets = json.loads(body)
    if not isinstance(buckets, list):
        return 422, None
    months = {}
    for bucket in buckets:
        value = bucket.get("timeBucket") if isinstance(bucket, dict) else None
        parsed = _IMMICH_BUCKET_DATE.fullmatch(value) if isinstance(value, str) else None
        if parsed:
            months.setdefault(parsed[1], value)
    months = sorted(months.items(), reverse=True)
    if position:
        months = [(day, value) for day, value in months if day <= position[1]]

    assets = []
    for bucket_index, (day, value) in enumerate(months):
        # Bound upstream work for a page if Immich has buckets with pending metadata.
        if bucket_index >= 6:
            return 200, {"assets": assets, "nextCursor": f"b:{day}:0", "hasMore": True}
        query = urllib.parse.urlencode({**params, "timeBucket": value})
        status, body, _ = _immich_call(api_key, "/timeline/bucket?" + query)
        if status != 200:
            return status, None
        bucket = json.loads(body)
        if not isinstance(bucket, dict):
            return 422, None
        ids = bucket.get("id")
        image_flags = bucket.get("isImage")
        date_key = "createdAt" if sort == "added" else "fileCreatedAt"
        timestamps = bucket.get(date_key)
        offsets = bucket.get("localOffsetHours")
        if not all(isinstance(column, list) for column in (ids, image_flags, timestamps)):
            return 422, None
        if len(image_flags) != len(ids) or len(timestamps) != len(ids):
            return 422, None
        start = int(position[2]) if position and day == position[1] else 0
        for index in range(start, len(ids)):
            asset_id = ids[index]
            if not isinstance(asset_id, str) or not _IMMICH_ID.fullmatch(asset_id):
                continue
            if len(assets) == size:
                return 200, {"assets": assets, "nextCursor": f"b:{day}:{index}", "hasMore": True}
            offset = offsets[index] if sort == "taken" and isinstance(offsets, list) and index < len(offsets) else 0
            assets.append({
                "id": asset_id,
                "date": _immich_asset_date(timestamps[index], offset),
                "type": "IMAGE" if image_flags[index] else "VIDEO",
            })
    return 200, {"assets": assets, "nextCursor": None, "hasMore": False}


def _immich_metadata_timeline(api_key, page, cursor, size):
    version = _immich_server_version(api_key)
    use_cursor = version is None or version >= (3, 2, 0)
    if use_cursor:
        payload = {
            "filter": {
                "type": {"in": ["IMAGE", "VIDEO"]},
                "visibility": {"eq": "timeline"},
                "trashedAt": {"eq": None},
            },
            "size": size,
            "orderBy": {"field": "localDateTime", "direction": "desc"},
        }
        if cursor:
            payload["cursor"] = cursor
        status, body, _ = _immich_call(api_key, "/search/metadata", payload)
        if status in (400, 422) and not cursor:
            use_cursor = False
    if not use_cursor:
        status, body, _ = _immich_call(api_key, "/search/metadata", {
            "visibility": "timeline",
            "withDeleted": False,
            "order": "desc",
            "page": page,
            "size": size,
        })
    if status != 200:
        return status, None

    result = json.loads(body)
    bucket = result.get("assets") if isinstance(result, dict) else None
    if not isinstance(bucket, dict) or not isinstance(bucket.get("items"), list):
        raise ValueError("Invalid timeline response from Immich")
    assets = []
    for item in bucket["items"]:
        if not isinstance(item, dict):
            continue
        asset_id = item.get("id")
        if not isinstance(asset_id, str) or not _IMMICH_ID.fullmatch(asset_id):
            continue
        kind = item.get("type")
        if kind not in ("IMAGE", "VIDEO"):
            continue
        assets.append({
            "id": asset_id,
            "date": _immich_asset_date(item.get("localDateTime") or item.get("fileCreatedAt")),
            "type": kind,
        })

    next_cursor = bucket.get("nextCursor") if use_cursor else None
    if not isinstance(next_cursor, str) or len(next_cursor) > 4096:
        next_cursor = None
    if not use_cursor and bucket.get("nextPage"):
        next_cursor = f"p:{page + 1}"
    return 200, {"assets": assets, "nextCursor": next_cursor, "hasMore": bool(next_cursor)}


def _immich_recent_uploads(api_key, page, cursor, size):
    # Immich v2 search can filter by upload time but only sorts by capture time.
    now_ms = int(time.time() * 1000)
    if cursor:
        token = re.fullmatch(r"r:([0-9]{13})", cursor)
        if not token:
            return 400, None
        now_ms = int(token[1])
    end = datetime.fromtimestamp(now_ms / 1000, timezone.utc)
    now = datetime.now(timezone.utc)
    if not now - timedelta(days=7) <= end <= now + timedelta(minutes=5):
        return 400, None

    # Narrow the date range when there was a large import so we still sort a
    # complete set by upload time. The regular timeline covers the full library.
    lookback_hours = (30 * 24, 7 * 24, 48, 12, 2)
    for hours in lookback_hours:
        assets = {}
        scanned_all = False
        for search_page in range(1, 4):
            status, body, _ = _immich_call(api_key, "/search/metadata", {
                "visibility": "timeline",
                "withDeleted": False,
                "createdAfter": (end - timedelta(hours=hours)).isoformat(),
                "createdBefore": end.isoformat(),
                "page": search_page,
                "size": 200,
            })
            if status != 200:
                return status, None
            result = json.loads(body)
            bucket = result.get("assets") if isinstance(result, dict) else None
            if not isinstance(bucket, dict) or not isinstance(bucket.get("items"), list):
                return 422, None
            for item in bucket["items"]:
                if not isinstance(item, dict):
                    continue
                asset_id = item.get("id")
                kind = item.get("type")
                added = item.get("createdAt")
                if (not isinstance(asset_id, str) or not _IMMICH_ID.fullmatch(asset_id)
                        or kind not in ("IMAGE", "VIDEO") or not _immich_asset_date(added)):
                    continue
                assets[asset_id] = (added, {"id": asset_id, "type": kind, "date": added[:10]})
            if not bucket.get("nextPage"):
                scanned_all = True
                break
        if scanned_all:
            ordered = [record for _, record in sorted(
                assets.values(), key=lambda entry: (entry[0], entry[1]["id"]), reverse=True
            )]
            start = (page - 1) * size
            has_more = start + size < len(ordered)
            return 200, {
                "assets": ordered[start:start + size],
                "nextCursor": f"r:{now_ms}" if has_more else None,
                "hasMore": has_more,
                "recentHours": hours,
            }
    return 413, None


def _immich_timeline(api_key, page, cursor, size, sort="taken"):
    if sort == "added":
        if cursor.startswith("r:"):
            return _immich_recent_uploads(api_key, page, cursor, size)
        version = _immich_server_version(api_key) if not cursor else None
        if not cursor and version and version[0] < 3:
            return _immich_recent_uploads(api_key, page, cursor, size)
        status, items = _immich_bucket_timeline(api_key, cursor, size, sort)
        if not cursor and status in (400, 403, 404, 405, 422):
            return _immich_recent_uploads(api_key, page, cursor, size)
        return status, items
    if not cursor or cursor.startswith("b:"):
        status, items = _immich_bucket_timeline(api_key, cursor, size, "taken")
        if status == 200 or cursor or status not in (400, 403, 404, 405, 422):
            return status, items
    if cursor.startswith("p:"):
        cursor = ""
    return _immich_metadata_timeline(api_key, page, cursor, size)


ALLOWED_CALDAV_METHODS = {"GET", "PUT", "DELETE", "REPORT", "PROPFIND"}
_RADICALE_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())

_CARDDAV_NS = {"dav": "DAV:", "card": "urn:ietf:params:xml:ns:carddav"}
_CARDDAV_PROPFIND = b"""<?xml version="1.0" encoding="utf-8" ?>
<D:propfind xmlns:D="DAV:"><D:prop><D:resourcetype /></D:prop></D:propfind>"""
_CARDDAV_REPORT = b"""<?xml version="1.0" encoding="utf-8" ?>
<C:addressbook-query xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:carddav">
  <D:prop><C:address-data>
    <C:prop name="VERSION" /><C:prop name="FN" /><C:prop name="N" /><C:prop name="TEL" />
  </C:address-data></D:prop>
  <C:filter><C:prop-filter name="TEL" /></C:filter>
</C:addressbook-query>"""
_CARDDAV_MAX_RESPONSE = 8 * 1024 * 1024


class _CardDavError(Exception):
    def __init__(self, code: str, status: int = 502):
        super().__init__(code)
        self.code = code
        self.status = status


def _carddav_target(value: str) -> str:
    if not value or len(value) > 2048 or re.search(r"[\x00-\x20\x7f\\]", value):
        raise _CardDavError("invalid_addressbook_url", 400)
    try:
        target = urllib.parse.urlsplit(value)
        port = target.port
    except ValueError:
        raise _CardDavError("invalid_addressbook_url", 400) from None
    if target.scheme not in ("http", "https") or not target.hostname or (port is not None and port < 1):
        raise _CardDavError("invalid_addressbook_url", 400)
    if target.username is not None or target.password is not None or target.query or target.fragment:
        raise _CardDavError("invalid_addressbook_url", 400)
    if target.hostname.lower() not in ALLOW_HOSTS:
        raise _CardDavError("addressbook_host_blocked", 400)
    path = urllib.parse.unquote(target.path)
    parts = path.strip("/").split("/")
    if not path.strip("/") or {".", "..", ".web", ".well-known"}.intersection(parts) or re.search(r"[\x00-\x1f\x7f\\]", path):
        raise _CardDavError("invalid_addressbook_url", 400)
    path = urllib.parse.quote(target.path.rstrip("/") + "/", safe="/:@-._~!$&'()*+,;=%")
    return urllib.parse.urlunsplit(target._replace(path=path))


def _carddav_origin(url: str) -> tuple[str, str | None, int]:
    target = urllib.parse.urlsplit(url)
    return target.scheme, target.hostname, target.port or (443 if target.scheme == "https" else 80)


def _prepare_carddav_config(payload, previous) -> tuple[str, str, str]:
    if not isinstance(payload, dict) or any(not isinstance(payload.get(key, ""), str) for key in ("url", "username", "password")):
        raise _CardDavError("invalid_settings", 400)
    url = _carddav_target(payload.get("url", "").strip())
    username = payload.get("username", "").strip()
    password = payload.get("password", "")
    if len(username) > 256 or ":" in username or len(password) > 2048 or (password and not username):
        raise _CardDavError("invalid_settings", 400)
    if not password and previous is not None and username == previous["username"] and _carddav_origin(url) == _carddav_origin(previous["url"]):
        password = previous["password"]
    return url, username, password


def _carddav_request(url: str, username: str, password: str, method: str) -> ET.Element:
    url = _carddav_target(url)
    xml, depth = {"PROPFIND": (_CARDDAV_PROPFIND, "0"), "REPORT": (_CARDDAV_REPORT, "1")}[method]
    headers = {"Depth": depth, "Content-Type": "application/xml; charset=utf-8", "Accept": "application/xml"}
    if username:
        headers["Authorization"] = "Basic " + base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
    request = urllib.request.Request(url, data=xml, method=method, headers=headers)
    try:
        with _RADICALE_OPENER.open(request, timeout=12) as response:
            status = response.status
            xml_bytes = response.read(_CARDDAV_MAX_RESPONSE + 1)
    except urllib.error.HTTPError as error:
        status = error.code
        xml_bytes = b""
        error.close()
    except OSError:
        raise _CardDavError("addressbook_unreachable") from None

    if status in (401, 403):
        raise _CardDavError("addressbook_access_denied")
    if status == 404:
        raise _CardDavError("addressbook_not_found")
    if 300 <= status < 400:
        raise _CardDavError("addressbook_redirect")
    if status != 207:
        raise _CardDavError("not_an_addressbook")
    if len(xml_bytes) > _CARDDAV_MAX_RESPONSE:
        raise _CardDavError("addressbook_response_too_large")
    try:
        xml_text = xml_bytes.decode("utf-8-sig")
        if "<!DOCTYPE" in xml_text or "<!ENTITY" in xml_text:
            raise ValueError("Unexpected XML declarations")
        result = ET.fromstring(xml_text)
    except (UnicodeError, ValueError, ET.ParseError):
        raise _CardDavError("invalid_addressbook_response") from None
    if result.tag != "{DAV:}multistatus":
        raise _CardDavError("invalid_addressbook_response")
    return result


def _carddav_props(root):
    for propstat in root.findall("dav:response/dav:propstat", _CARDDAV_NS):
        status = propstat.findtext("dav:status", default="", namespaces=_CARDDAV_NS).split()
        prop = propstat.find("dav:prop", _CARDDAV_NS)
        if len(status) > 1 and status[1].startswith("2") and prop is not None:
            yield prop


def _vcard_text(value: str) -> str:
    unescaped = re.sub(r"\\([,;nN\\])", lambda match: " " if match[1].lower() == "n" else match[1], value)
    return " ".join(unescaped.split())


def _carddav_card_contacts(card: str) -> list[dict]:
    name = ""
    fallback = ""
    numbers = []
    for line in re.sub(r"\r?\n[ \t]", "", card).splitlines():
        head, separator, value = line.partition(":")
        if not separator:
            continue
        key = head.split(";", 1)[0].rsplit(".", 1)[-1].upper()
        if key == "FN":
            name = _vcard_text(value)[:180]
        elif key == "N":
            parts = re.split(r"(?<!\\);", value)
            fallback = " ".join(_vcard_text(parts[index]) for index in (3, 1, 2, 0, 4) if index < len(parts) and parts[index])[:180]
        elif key == "TEL":
            if value.lower().startswith("tel:"):
                value = urllib.parse.unquote(value[4:].split(";", 1)[0])
            phone = _vcard_text(value)[:70]
            if not re.fullmatch(r"\+?[0-9(). \-]+", phone) or not any(char.isdigit() for char in phone):
                continue
            label = ""
            if re.search(r"(?:[;,=])(?:CELL|MOBILE)(?:[;,]|$)", head, re.I):
                label = "Mobile"
            elif re.search(r"(?:[;,=])HOME(?:[;,]|$)", head, re.I):
                label = "Home"
            elif re.search(r"(?:[;,=])WORK(?:[;,]|$)", head, re.I):
                label = "Work"
            numbers.append((phone, label))
    return [{"name": name or fallback, "phone": phone, "label": label} for phone, label in numbers]


def _carddav_contacts(url: str, username: str, password: str) -> list[dict]:
    result = _carddav_request(url, username, password, "REPORT")
    contacts = {}
    for prop in _carddav_props(result):
        for address in prop.findall("card:address-data", _CARDDAV_NS):
            for contact in _carddav_card_contacts(address.text or ""):
                identity = contact["name"].casefold(), normalize_phone(contact["phone"])
                contacts.setdefault(identity, contact)
    return sorted(contacts.values(), key=lambda contact: (contact["name"].casefold(), contact["phone"]))

_db_lock = threading.Lock()
_rate_lock = threading.Lock()
_login_attempts: dict[str, list[float]] = {}

os.makedirs(DATA_DIR, exist_ok=True)
_init_conn = get_conn(DB_PATH)
init_db(_init_conn, admin_user=ADMIN_USERNAME, admin_pass=ADMIN_PASSWORD)
if os.path.exists(DATA_FILE):
    b_cnt = _init_conn.execute("SELECT COUNT(*) AS c FROM bookings").fetchone()["c"]
    if b_cnt == 0:
        try:
            with open(DATA_FILE, "r", encoding="utf-8") as _df:
                _legacy_payload = json.load(_df)
            import_v2_dataset_transactional(_init_conn, _legacy_payload, backup_dir=BACKUP_DIR)
        except Exception:
            pass
_init_conn.close()


def _token_hash(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _is_rate_limited(ip: str) -> bool:
    now = time.monotonic()
    with _rate_lock:
        arr = [t for t in _login_attempts.get(ip, []) if now - t < 60.0]
        if len(arr) >= 8:
            _login_attempts[ip] = arr
            return True
        arr.append(now)
        _login_attempts[ip] = arr
        return False


def _is_safe_outbound_url(target_url: str) -> tuple[bool, str]:
    parsed = urllib.parse.urlsplit(target_url)
    if parsed.scheme not in ("http", "https"):
        return False, "Unsupported URL scheme"
    if parsed.username is not None or parsed.password is not None:
        return False, "Do not include credentials in the calendar URL"
    host = (parsed.hostname or "").lower()
    if not host:
        return False, "Missing hostname"
    if host in ("localhost", "127.0.0.1", "::1", "0.0.0.0", "169.254.169.254", "metadata.google.internal"):
        if host not in ALLOW_HOSTS:
            return False, "Blocked local/metadata host"
    try:
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
        resolved_ips = {info[4][0] for info in infos}
        if ALLOW_HOSTS and host not in ALLOW_HOSTS and not resolved_ips.issubset(ALLOW_HOSTS):
            return False, "Host is not listed in RADICALE_ALLOW_HOSTS"
        for ip_str in resolved_ips:
            ip_obj = ipaddress.ip_address(ip_str)
            if (ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_reserved or ip_obj.is_multicast):
                if host not in ALLOW_HOSTS and ip_str not in ALLOW_HOSTS:
                    return False, "Blocked private/internal IP address"
    except (socket.gaierror, ValueError):
        return False, "Hostname resolution failed"
    return True, ""


class ZuzuHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args) -> None:
        return

    def send_security_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        self.send_header("Content-Security-Policy", "default-src 'self' https://cdn.tailwindcss.com https://fonts.googleapis.com https://fonts.gstatic.com data: blob:; img-src 'self' data: blob: https:; media-src 'self' data: blob:; style-src 'self' 'unsafe-inline' https://cdn.tailwindcss.com https://fonts.googleapis.com; script-src 'self' 'unsafe-inline' https://cdn.tailwindcss.com;")

    def send_json(self, status_code: int, obj: dict, extra_headers: list[tuple[str, str]] | None = None) -> None:
        raw = json.dumps(obj).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_security_headers()
        if extra_headers:
            for k, v in extra_headers:
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def _get_cookies(self) -> dict[str, str]:
        cookie_hdr = self.headers.get("Cookie", "")
        out = {}
        for part in cookie_hdr.split(";"):
            if "=" in part:
                k, v = part.strip().split("=", 1)
                out[k.strip()] = v.strip()
        return out

    def _get_current_user(self, conn) -> dict | None:
        cookies = self._get_cookies()
        raw_tok = cookies.get(COOKIE_NAME, "")
        if not raw_tok:
            return None
        thash = _token_hash(raw_tok)
        ts = now_ts()
        row = conn.execute(
            """SELECT s.token_hash, s.csrf_token, s.expires_at, u.id, u.username, u.role
               FROM sessions s JOIN users u ON s.user_id = u.id
               WHERE s.token_hash = ? AND s.expires_at > ?""",
            (thash, ts),
        ).fetchone()
        if not row:
            return None
        conn.execute("UPDATE sessions SET last_seen_at = ? WHERE token_hash = ?", (ts, thash))
        conn.commit()
        return {
            "id": row["id"],
            "username": row["username"],
            "role": row["role"],
            "csrf_token": row["csrf_token"],
        }

    def _is_auth_required(self, conn) -> bool:
        cnt = conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]
        return cnt > 0

    def _authorize_request(self, conn, require_write: bool = False) -> tuple[bool, dict | None, str]:
        if not self._is_auth_required(conn):
            return True, None, ""
        user = self._get_current_user(conn)
        if not user:
            return False, None, "unauthorized"
        if require_write and user.get("role") == "viewer":
            return False, user, "forbidden_role"
        if require_write:
            sent_csrf = self.headers.get("X-CSRF-Token", "")
            if not sent_csrf or not hmac.compare_digest(sent_csrf, user.get("csrf_token", "")):
                return False, user, "invalid_csrf"
        return True, user, ""

    def _send_carddav_json(self, status, payload):
        self.send_json(status, payload, [("Cache-Control", "private, no-store")])

    def _handle_carddav_read(self, path):
        if path not in ("/api/carddav/config", "/api/carddav/contacts"):
            self._send_carddav_json(404, {"error": "not_found"})
            return
        with _db_lock:
            conn = get_conn(DB_PATH)
            try:
                ok, user, reason = self._authorize_request(conn)
                if not ok or user is None:
                    self._send_carddav_json(401, {"error": reason or "unauthorized"})
                    return
                if user["role"] == "viewer" or (path.endswith("/config") and user["role"] != "administrator"):
                    self._send_carddav_json(403, {"error": "forbidden_role"})
                    return
                row = conn.execute("SELECT url, username, password FROM carddav_settings WHERE id='default'").fetchone()
            finally:
                conn.close()
        if path.endswith("/config"):
            self._send_carddav_json(200, {
                "url": row["url"] if row else "",
                "username": row["username"] if row else "",
                "hasPassword": bool(row and row["password"]),
            })
            return
        if row is None:
            self._send_carddav_json(409, {"error": "carddav_not_configured"})
            return
        try:
            contacts = _carddav_contacts(row["url"], row["username"], row["password"])
        except _CardDavError as error:
            self._send_carddav_json(error.status, {"error": error.code})
            return
        self._send_carddav_json(200, {"contacts": contacts})

    def _handle_carddav_write(self, path, raw_body):
        try:
            with _db_lock:
                conn = get_conn(DB_PATH)
                try:
                    ok, user, reason = self._authorize_request(conn, require_write=True)
                    if not ok or user is None:
                        code = 403 if reason in ("forbidden_role", "invalid_csrf") else 401
                        self._send_carddav_json(code, {"error": reason or "unauthorized"})
                        return
                    if user["role"] != "administrator":
                        self._send_carddav_json(403, {"error": "forbidden_role"})
                        return
                    try:
                        payload = json.loads(raw_body)
                    except ValueError:
                        raise _CardDavError("invalid_settings", 400) from None
                    if path.endswith("/config") and isinstance(payload, dict) and payload.get("disconnect") is True:
                        conn.execute("DELETE FROM carddav_settings WHERE id='default'")
                        conn.commit()
                        self._send_carddav_json(200, {"configured": False})
                        return
                    row = conn.execute("SELECT url, username, password FROM carddav_settings WHERE id='default'").fetchone()
                    url, username, password = _prepare_carddav_config(payload, row)
                    if path.endswith("/config"):
                        conn.execute(
                            """INSERT INTO carddav_settings (id,url,username,password,updated_at)
                               VALUES ('default',?,?,?,?)
                               ON CONFLICT(id) DO UPDATE SET url=excluded.url, username=excluded.username,
                                   password=excluded.password, updated_at=excluded.updated_at""",
                            (url, username, password, now_ts()),
                        )
                        conn.commit()
                        self._send_carddav_json(200, {"configured": True, "hasPassword": bool(password)})
                        return
                finally:
                    conn.close()
            result = _carddav_request(url, username, password, "PROPFIND")
            if not any(prop.find("dav:resourcetype/card:addressbook", _CARDDAV_NS) is not None for prop in _carddav_props(result)):
                raise _CardDavError("not_an_addressbook")
            contacts = _carddav_contacts(url, username, password)
            self._send_carddav_json(200, {"connected": True, "phoneCount": len(contacts)})
        except _CardDavError as error:
            self._send_carddav_json(error.status, {"error": error.code})

    def _handle_immich_read(self, path, query):
        if path not in {"/api/immich/config", "/api/immich/test", "/api/immich/assets", "/api/immich/thumbnail", "/api/immich/video"}:
            self.send_json(404, {"error": "not_found"})
            return
        with _db_lock:
            conn = get_conn(DB_PATH)
            try:
                ok, user, reason = self._authorize_request(conn, require_write=False)
                if not ok or user is None:
                    self.send_json(401, {"error": reason or "unauthorized"})
                    return
                row = conn.execute("SELECT api_key FROM immich_settings WHERE id='default'").fetchone()
                key = row["api_key"] if row else ""
            finally:
                conn.close()

        if path == "/api/immich/config":
            self.send_json(200, {"baseUrl": IMMICH_BASE_URL, "configured": bool(key)})
            return
        if not key:
            self.send_json(409, {"error": "immich_not_configured"})
            return

        try:
            if path == "/api/immich/test":
                status, timeline = _immich_timeline(key, 1, "", 1)
                if status == 200 and timeline["assets"]:
                    status, _, _ = _immich_call(
                        key, "/assets/" + timeline["assets"][0]["id"] + "/thumbnail?size=thumbnail"
                    )
                self.send_json(200 if status == 200 else 502, {"connected": status == 200, "upstreamStatus": status})
                return

            params = urllib.parse.parse_qs(query)
            if path == "/api/immich/assets":
                try:
                    page = int(params.get("page", ["1"])[0])
                except ValueError:
                    page = 0
                cursor = params.get("cursor", [""])[0]
                sort = params.get("sort", ["taken"])[0]
                if not 1 <= page <= 100000 or len(cursor) > 4096 or sort not in ("taken", "added"):
                    self.send_json(400, {"error": "invalid_page"})
                    return
                status, timeline = _immich_timeline(key, page, cursor, 30, sort)
                if sort == "added" and status == 413:
                    self.send_json(413, {"error": "immich_recently_added_busy"})
                    return
                if sort == "added" and status in (400, 404, 405, 422):
                    self.send_json(422, {"error": "immich_recently_added_unavailable"})
                    return
                if status != 200:
                    self.send_json(502, {"error": "immich_request_failed", "upstreamStatus": status})
                    return
                self.send_json(200, timeline)
                return

            asset = params.get("id", [""])[0]
            if not _IMMICH_ID.fullmatch(asset):
                self.send_json(400, {"error": "invalid_asset_id"})
                return
            is_video = path == "/api/immich/video"
            media_path = "/video/playback" if is_video else "/thumbnail?size=thumbnail"
            status, body, ctype = _immich_call(key, "/assets/" + asset + media_path)
            mime_type = ctype.split(";", 1)[0].strip().lower()
            limit = _IMMICH_MEDIA_LIMIT
            if is_video and len(body) > limit:
                self.send_json(413, {"error": "immich_video_too_large"})
                return
            valid_types = _IMMICH_VIDEO_TYPES if is_video else _IMMICH_IMAGE_TYPES
            if status != 200 or len(body) > limit or mime_type not in valid_types:
                self.send_json(502, {"error": "video_unavailable" if is_video else "thumbnail_unavailable", "upstreamStatus": status})
                return
            self.send_response(200)
            self.send_header("Content-Type", mime_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "private, no-store")
            self.send_security_headers()
            self.end_headers()
            self.wfile.write(body)
        except (OSError, ValueError, TypeError):
            self.send_json(502, {"error": "immich_unavailable"})


    def do_GET(self) -> None:
        path = urllib.parse.urlsplit(self.path).path

        if path in ALLOWED_STATIC:
            filename, ctype = ALLOWED_STATIC[path]
            if os.path.exists(filename):
                with open(filename, "rb") as f:
                    content = f.read()
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(content)))
                if ctype.startswith("text/html"):
                    self.send_header("Cache-Control", "no-cache")
                self.send_security_headers()
                self.end_headers()
                self.wfile.write(content)
                return

        if path.startswith("/api/immich/"):
            self._handle_immich_read(path, urllib.parse.urlsplit(self.path).query)
            return
        if path.startswith("/api/carddav/"):
            self._handle_carddav_read(path)
            return

        with _db_lock:
            conn = get_conn(DB_PATH)
            try:
                if path == "/api/auth/session":
                    has_users = self._is_auth_required(conn)
                    user = self._get_current_user(conn)
                    self.send_json(200, {
                        "authEnabled": has_users,
                        "authenticated": bool(user) if has_users else True,
                        "user": {"username": user["username"], "role": user["role"]} if user else None,
                        "csrfToken": user["csrf_token"] if user else "",
                    })
                    return

                if path in ("/api/data", "/api/sync/revision"):
                    ok, _, reason = self._authorize_request(conn, require_write=False)
                    if not ok:
                        self.send_json(401, {"error": reason})
                        return
                    metadata = get_dataset_sync(conn)
                    result = {**export_v2_compatible_state(conn), **metadata} if path == "/api/data" else metadata
                    self.send_json(200, result, [("Cache-Control", "private, no-store")])
                    return

                if path == "/api/bookings":
                    ok, _, reason = self._authorize_request(conn, require_write=False)
                    if not ok:
                        self.send_json(401, {"error": reason})
                        return
                    state_obj = export_v2_compatible_state(conn)
                    self.send_json(200, {"orders": state_obj["orders"]})
                    return

                if path == "/api/customers":
                    ok, _, reason = self._authorize_request(conn, require_write=False)
                    if not ok:
                        self.send_json(401, {"error": reason})
                        return
                    self.send_json(200, {"customers": list_customers_db(conn)})
                    return

                if path == "/api/inventory":
                    ok, _, reason = self._authorize_request(conn, require_write=False)
                    if not ok:
                        self.send_json(401, {"error": reason})
                        return
                    self.send_json(200, list_inventory_db(conn))
                    return

                if path == "/api/sync/status":
                    ok, _, reason = self._authorize_request(conn, require_write=False)
                    if not ok:
                        self.send_json(401, {"error": reason})
                        return
                    b_cnt = conn.execute("SELECT COUNT(*) AS c FROM bookings").fetchone()["c"]
                    self.send_json(200, {"status": "ok", "storage": "sqlite", "bookings": b_cnt})
                    return
            finally:
                conn.close()

        self.send_json(404, {"error": "not_found"})

    def do_POST(self) -> None:
        path = urllib.parse.urlsplit(self.path).path
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0 or length > MAX_BODY_BYTES:
            self.send_json(413, {"error": "payload_too_large"})
            return

        raw_body = self.rfile.read(length).decode("utf-8", errors="replace")

        if path in ("/api/carddav/config", "/api/carddav/test"):
            self._handle_carddav_write(path, raw_body)
            return

        with _db_lock:
            conn = get_conn(DB_PATH)
            try:
                if path == "/api/auth/setup":
                    if self._is_auth_required(conn):
                        self.send_json(409, {"error": "already_initialized"})
                        return
                    try:
                        payload = json.loads(raw_body)
                    except Exception:
                        self.send_json(400, {"error": "invalid_json"})
                        return
                    uname = str(payload.get("username") or "admin").strip()
                    pw = str(payload.get("password") or "")
                    if len(pw) < 6:
                        self.send_json(400, {"error": "password_too_short"})
                        return
                    ts = now_ts()
                    uid = str(uuid.uuid4())
                    conn.execute(
                        "INSERT INTO users (id, username, password_hash, role, must_change_password, created_at, updated_at) VALUES (?, ?, ?, 'administrator', 0, ?, ?)",
                        (uid, uname, hash_password(pw), ts, ts),
                    )
                    raw_tok = secrets.token_urlsafe(32)
                    csrf = secrets.token_urlsafe(24)
                    conn.execute(
                        "INSERT INTO sessions (token_hash, user_id, csrf_token, expires_at, created_at, last_seen_at) VALUES (?, ?, ?, ?, ?, ?)",
                        (_token_hash(raw_tok), uid, csrf, ts + SESSION_TTL_SECONDS, ts, ts),
                    )
                    conn.commit()
                    cookie_flags = f"{COOKIE_NAME}={raw_tok}; HttpOnly; SameSite=Lax; Path=/; Max-Age={SESSION_TTL_SECONDS}"
                    if COOKIE_SECURE:
                        cookie_flags += "; Secure"
                    self.send_json(201, {"status": "initialized", "user": {"username": uname, "role": "administrator"}, "csrfToken": csrf}, [("Set-Cookie", cookie_flags)])
                    return

                if path == "/api/auth/login":
                    client_ip = (self.client_address[0] if self.client_address else "unknown")
                    if _is_rate_limited(client_ip):
                        self.send_json(429, {"error": "too_many_attempts"})
                        return
                    try:
                        payload = json.loads(raw_body)
                    except Exception:
                        self.send_json(400, {"error": "invalid_json"})
                        return
                    uname = str(payload.get("username") or "").strip()
                    pw = str(payload.get("password") or "")
                    user_row = conn.execute("SELECT id, username, password_hash, role FROM users WHERE username = ?", (uname,)).fetchone()
                    if not user_row or not verify_password(pw, user_row["password_hash"]):
                        self.send_json(401, {"error": "invalid_credentials"})
                        return
                    ts = now_ts()
                    raw_tok = secrets.token_urlsafe(32)
                    csrf = secrets.token_urlsafe(24)
                    conn.execute(
                        "INSERT INTO sessions (token_hash, user_id, csrf_token, expires_at, created_at, last_seen_at) VALUES (?, ?, ?, ?, ?, ?)",
                        (_token_hash(raw_tok), user_row["id"], csrf, ts + SESSION_TTL_SECONDS, ts, ts),
                    )
                    conn.commit()
                    cookie_flags = f"{COOKIE_NAME}={raw_tok}; HttpOnly; SameSite=Lax; Path=/; Max-Age={SESSION_TTL_SECONDS}"
                    if COOKIE_SECURE:
                        cookie_flags += "; Secure"
                    self.send_json(200, {"status": "authenticated", "user": {"username": user_row["username"], "role": user_row["role"]}, "csrfToken": csrf}, [("Set-Cookie", cookie_flags)])
                    return

                if path == "/api/auth/logout":
                    cookies = self._get_cookies()
                    raw_tok = cookies.get(COOKIE_NAME, "")
                    if raw_tok:
                        conn.execute("DELETE FROM sessions WHERE token_hash = ?", (_token_hash(raw_tok),))
                        conn.commit()
                    clear_cookie = f"{COOKIE_NAME}=; HttpOnly; SameSite=Lax; Path=/; Max-Age=0"
                    self.send_json(200, {"status": "logged_out"}, [("Set-Cookie", clear_cookie)])
                    return

                ok, user, reason = self._authorize_request(conn, require_write=True)
                if not ok:
                    code = 403 if reason in ("forbidden_role", "invalid_csrf") else 401
                    self.send_json(code, {"error": reason})
                    return

                if path == "/api/immich/config":
                    if user is None:
                        self.send_json(401, {"error": "unauthorized"})
                        return
                    try:
                        payload=json.loads(raw_body); url=str(payload.get("baseUrl") or "").rstrip("/"); key=str(payload.get("apiKey") or "").strip()
                        if url != IMMICH_BASE_URL: self.send_json(400,{"error":"server_url_not_operator_approved"}); return
                        if key:
                            if len(key)>512 or any(ord(c)<33 or ord(c)>126 for c in key): self.send_json(400,{"error":"invalid_api_key"}); return
                            conn.execute("INSERT INTO immich_settings(id,api_key,updated_at) VALUES('default',?,?) ON CONFLICT(id) DO UPDATE SET api_key=excluded.api_key,updated_at=excluded.updated_at",(key,int(time.time())))
                            conn.commit()
                        self.send_json(200,{"configured":bool(key) or bool(conn.execute("SELECT api_key FROM immich_settings WHERE id='default'").fetchone())})
                    except Exception: self.send_json(400,{"error":"invalid_immich_settings"})
                    return

                if path == "/api/data":
                    try:
                        parsed = json.loads(raw_body)
                        if not isinstance(parsed, dict):
                            raise ValueError("The shared dataset request must be an object")
                        if "dataset" in parsed or "baseRevision" in parsed:
                            revision = parsed.get("baseRevision")
                            if not isinstance(revision, str) or not revision.isascii() or not revision.isdecimal():
                                raise ValueError("A valid baseRevision is required")
                            result = import_v2_dataset_transactional(conn, parsed.get("dataset"), base_revision=revision)
                        else:
                            metadata = get_dataset_sync(conn)
                            if metadata["syncInitialized"]:
                                self.send_json(409, {"error": "stale_client", **metadata,
                                                    "detail": "Reload Zuzu before saving to this shared dataset."})
                                return
                            result = import_v2_dataset_transactional(conn, parsed)
                        self.send_json(200, {"status": "saved", "storage": "sqlite", "invoiceNumbers": result["invoiceNumbers"],
                                             **get_dataset_sync(conn)})
                    except DatasetRevisionConflict:
                        self.send_json(409, {"error": "revision_conflict", **get_dataset_sync(conn)})
                    except ValueError as ve:
                        self.send_json(400, {"error": "invalid_payload", "detail": str(ve)})
                    except Exception as exc:
                        self.send_json(500, {"error": "save_failed", "detail": str(exc)})
                    return

                if path == "/api/radicale-proxy":
                    try:
                        req_data = json.loads(raw_body)
                        method = str(req_data.get("method", "GET")).upper()
                        url = str(req_data.get("url", ""))
                        if method not in ALLOWED_CALDAV_METHODS:
                            self.send_json(400, {"error": "method_not_allowed"})
                            return
                        safe_ok, safe_err = _is_safe_outbound_url(url)
                        if not safe_ok:
                            self.send_json(403, {"error": "blocked_destination", "detail": safe_err})
                            return
                        headers = req_data.get("headers", {})
                        if not isinstance(headers, dict):
                            headers = {}
                        if not any(k.lower() == "user-agent" for k in headers):
                            headers["User-Agent"] = "ZuzuBeautyStudio-CalDAV/1.0"
                        body_str = str(req_data.get("body", ""))
                        data_bytes = body_str.encode("utf-8") if body_str else None
                        req = urllib.request.Request(url, data=data_bytes, headers=headers, method=method)
                        try:
                            with _RADICALE_OPENER.open(req, timeout=10) as resp:
                                resp_body = resp.read().decode("utf-8", errors="replace")
                                self.send_json(200, {"status": resp.status, "body": resp_body})
                        except urllib.error.HTTPError as he:
                            self.send_json(200, {"status": he.code, "body": he.read().decode("utf-8", errors="replace")})
                    except Exception as exc:
                        self.send_json(200, {"status": 502, "body": str(exc)})
                    return

                if path == "/api/bookings":
                    try:
                        payload = json.loads(raw_body)
                        created = create_booking_db(conn, payload, actor_id=(user["id"] if user else None))
                        self.send_json(201, {"status": "created", "booking": created})
                    except ValueError as ve:
                        self.send_json(400, {"error": "validation_error", "detail": str(ve)})
                    except Exception as exc:
                        self.send_json(500, {"error": "create_failed", "detail": str(exc)})
                    return

                if path.startswith("/api/bookings/") and path.endswith("/payments"):
                    parts = path.strip("/").split("/")
                    if len(parts) == 4 and parts[0] == "api" and parts[1] == "bookings" and parts[3] == "payments":
                        bid = urllib.parse.unquote(parts[2])
                        try:
                            payload = json.loads(raw_body)
                            status_res, pay_obj = add_booking_payment_db(conn, bid, payload, actor_id=(user["id"] if user else None))
                            if status_res == "not_found":
                                self.send_json(404, {"error": "booking_not_found"})
                            else:
                                self.send_json(201, {"status": "created", "payment": pay_obj})
                        except ValueError as ve:
                            self.send_json(400, {"error": "validation_error", "detail": str(ve)})
                        except Exception as exc:
                            self.send_json(500, {"error": "payment_failed", "detail": str(exc)})
                        return

                if path == "/api/customers":
                    try:
                        payload = json.loads(raw_body)
                        status_res, cust_obj = create_or_update_customer_db(conn, payload, actor_id=(user["id"] if user else None))
                        self.send_json(201, {"status": status_res, "customer": cust_obj})
                    except ValueError as ve:
                        self.send_json(400, {"error": "validation_error", "detail": str(ve)})
                    except Exception as exc:
                        self.send_json(500, {"error": "customer_save_failed", "detail": str(exc)})
                    return

                if path == "/api/inventory":
                    try:
                        payload = json.loads(raw_body)
                        item_obj = create_inventory_item_db(conn, payload, actor_id=(user["id"] if user else None))
                        self.send_json(201, {"status": "created", "item": item_obj})
                    except ValueError as ve:
                        self.send_json(400, {"error": "validation_error", "detail": str(ve)})
                    except Exception as exc:
                        self.send_json(500, {"error": "inventory_create_failed", "detail": str(exc)})
                    return

                self.send_json(404, {"error": "not_found"})
            finally:
                conn.close()



    def do_PATCH(self) -> None:
        path = urllib.parse.urlsplit(self.path).path
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0 or length > MAX_BODY_BYTES:
            self.send_json(413, {"error": "payload_too_large"})
            return

        raw_body = self.rfile.read(length).decode("utf-8", errors="replace")
        try:
            payload = json.loads(raw_body)
            if not isinstance(payload, dict):
                raise ValueError("JSON object required")
        except Exception as exc:
            self.send_json(400, {"error": "invalid_json", "detail": str(exc)})
            return

        expected_ver = payload.get("version")
        if expected_ver is not None:
            try:
                expected_ver = int(expected_ver)
            except Exception:
                expected_ver = None

        with _db_lock:
            conn = get_conn(DB_PATH)
            try:
                ok, user, reason = self._authorize_request(conn, require_write=True)
                if not ok:
                    code = 403 if reason in ("forbidden_role", "invalid_csrf") else 401
                    self.send_json(code, {"error": reason})
                    return

                parts = path.strip("/").split("/")
                if len(parts) == 3 and parts[0] == "api" and parts[1] == "bookings":
                    bid = urllib.parse.unquote(parts[2])
                    st, res_obj = patch_booking_db(conn, bid, payload, expected_version=expected_ver, actor_id=(user["id"] if user else None))
                    if st == "not_found":
                        self.send_json(404, {"error": "booking_not_found"})
                    elif st == "conflict":
                        self.send_json(409, {"error": "version_conflict", **(res_obj or {})})
                    else:
                        self.send_json(200, {"status": "updated", "booking": res_obj})
                    return

                if len(parts) == 3 and parts[0] == "api" and parts[1] == "customers":
                    cid = urllib.parse.unquote(parts[2])
                    st, res_obj = create_or_update_customer_db(conn, payload, customer_id=cid, expected_version=expected_ver, actor_id=(user["id"] if user else None))
                    if st == "not_found":
                        self.send_json(404, {"error": "customer_not_found"})
                    elif st == "conflict":
                        self.send_json(409, {"error": "version_conflict", **(res_obj or {})})
                    else:
                        self.send_json(200, {"status": "updated", "customer": res_obj})
                    return

                if len(parts) == 3 and parts[0] == "api" and parts[1] == "payments":
                    pid = urllib.parse.unquote(parts[2])
                    try:
                        st, res_obj = patch_payment_db(conn, pid, payload, actor_id=(user["id"] if user else None))
                        if st == "not_found":
                            self.send_json(404, {"error": "payment_not_found"})
                        else:
                            self.send_json(200, {"status": "updated", "payment": res_obj})
                    except ValueError as ve:
                        self.send_json(400, {"error": "validation_error", "detail": str(ve)})
                    return

                if len(parts) == 3 and parts[0] == "api" and parts[1] == "inventory":
                    iid = urllib.parse.unquote(parts[2])
                    st, res_obj = patch_inventory_item_db(conn, iid, payload, actor_id=(user["id"] if user else None))
                    if st == "not_found":
                        self.send_json(404, {"error": "inventory_item_not_found"})
                    else:
                        self.send_json(200, {"status": "updated", "item": res_obj})
                    return

                self.send_json(404, {"error": "not_found"})
            finally:
                conn.close()

    def do_DELETE(self) -> None:
        path = urllib.parse.urlsplit(self.path).path
        with _db_lock:
            conn = get_conn(DB_PATH)
            try:
                ok, user, reason = self._authorize_request(conn, require_write=True)
                if not ok:
                    code = 403 if reason in ("forbidden_role", "invalid_csrf") else 401
                    self.send_json(code, {"error": reason})
                    return

                parts = path.strip("/").split("/")
                if len(parts) == 3 and parts[0] == "api" and parts[1] == "bookings":
                    bid = urllib.parse.unquote(parts[2])
                    st = delete_booking_db(conn, bid, actor_id=(user["id"] if user else None))
                    if st == "not_found":
                        self.send_json(404, {"error": "booking_not_found"})
                    else:
                        self.send_json(200, {"status": "deleted", "id": bid})
                    return

                if len(parts) == 3 and parts[0] == "api" and parts[1] == "customers":
                    cid = urllib.parse.unquote(parts[2])
                    st = delete_customer_db(conn, cid, actor_id=(user["id"] if user else None))
                    if st == "not_found":
                        self.send_json(404, {"error": "customer_not_found"})
                    else:
                        self.send_json(200, {"status": "deleted", "id": cid})
                    return

                if len(parts) == 3 and parts[0] == "api" and parts[1] == "payments":
                    pid = urllib.parse.unquote(parts[2])
                    st = delete_payment_db(conn, pid, actor_id=(user["id"] if user else None))
                    if st == "not_found":
                        self.send_json(404, {"error": "payment_not_found"})
                    else:
                        self.send_json(200, {"status": "deleted", "id": pid})
                    return

                if len(parts) == 3 and parts[0] == "api" and parts[1] == "inventory":
                    iid = urllib.parse.unquote(parts[2])
                    st = delete_inventory_item_db(conn, iid, actor_id=(user["id"] if user else None))
                    if st == "not_found":
                        self.send_json(404, {"error": "inventory_item_not_found"})
                    else:
                        self.send_json(200, {"status": "deleted", "id": iid})
                    return

                self.send_json(404, {"error": "not_found"})
            finally:
                conn.close()


if __name__ == "__main__":
    with socketserver.ThreadingTCPServer(("0.0.0.0", PORT), ZuzuHandler) as httpd:
        print(f"Zuzu Beauty Studio SQLite server running on port {PORT}")
        httpd.serve_forever()
