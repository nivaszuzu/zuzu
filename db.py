import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import time
import uuid
from datetime import datetime, timedelta, timezone

SCHEMA_VERSION = 1

FINANCE_ARRAY_SETTINGS = {
    "expenses": "expenses",
    "expenseCategories": "expense_categories",
    "freelancers": "freelancers",
}

REPLACEABLE_COLLECTIONS = {
    "orders": "bookings",
    "staff": "staff",
    "inventory": "inventory_items",
    "freelancePayments": "freelance_payments",
    "appointments": "appointments",
    "reminders": "reminders",
    "campaigns": "campaigns",
}

SYNC_TABLES = (
    *REPLACEABLE_COLLECTIONS.values(), "studio_settings", "customers", "booking_events",
    "booking_packages", "payments", "attendance", "inventory_groups", "vanity_checklists",
    "application_settings", "booking_invoice_numbers",
)


class DatasetRevisionConflict(ValueError):
    pass


def now_ts() -> int:
    return int(time.time())


def get_conn(db_path: str) -> sqlite3.Connection:
    parent = os.path.dirname(os.path.abspath(db_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    conn.execute("PRAGMA busy_timeout = 30000;")
    return conn


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 200_000)
    return f"pbkdf2_sha256$200000${salt}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    if not password or not stored_hash:
        return False
    parts = stored_hash.split("$")
    if len(parts) != 4 or parts[0] != "pbkdf2_sha256":
        return False
    iters = int(parts[1])
    salt = parts[2]
    expected_hex = parts[3]
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), iters)
    return hmac.compare_digest(dk.hex(), expected_hex)


def init_db(conn: sqlite3.Connection, admin_user: str = "admin", admin_pass: str = "") -> None:
    ts = now_ts()
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS schema_migrations (
        version INTEGER PRIMARY KEY,
        applied_at INTEGER NOT NULL
    );

    CREATE TABLE IF NOT EXISTS users (
        id TEXT PRIMARY KEY,
        username TEXT NOT NULL UNIQUE,
        password_hash TEXT NOT NULL,
        role TEXT NOT NULL DEFAULT 'administrator',
        must_change_password INTEGER NOT NULL DEFAULT 0,
        created_at INTEGER NOT NULL,
        updated_at INTEGER NOT NULL
    );

    CREATE TABLE IF NOT EXISTS sessions (
        token_hash TEXT PRIMARY KEY,
        user_id TEXT NOT NULL,
        csrf_token TEXT NOT NULL,
        expires_at INTEGER NOT NULL,
        created_at INTEGER NOT NULL,
        last_seen_at INTEGER NOT NULL,
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
    );

    CREATE TABLE IF NOT EXISTS immich_settings (id TEXT PRIMARY KEY CHECK(id='default'), api_key TEXT NOT NULL, updated_at INTEGER NOT NULL);

    CREATE TABLE IF NOT EXISTS carddav_settings (
        id TEXT PRIMARY KEY CHECK(id='default'),
        url TEXT NOT NULL,
        username TEXT NOT NULL DEFAULT '',
        password TEXT NOT NULL DEFAULT '',
        updated_at INTEGER NOT NULL
    );

    CREATE TABLE IF NOT EXISTS studio_settings (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        address TEXT NOT NULL DEFAULT '',
        phone TEXT NOT NULL DEFAULT '',
        hours TEXT NOT NULL DEFAULT '',
        upi TEXT NOT NULL DEFAULT '',
        gstin TEXT NOT NULL DEFAULT '',
        logo TEXT NOT NULL DEFAULT '',
        extra_json TEXT NOT NULL DEFAULT '{}',
        version INTEGER NOT NULL DEFAULT 1,
        updated_at INTEGER NOT NULL
    );

    CREATE TABLE IF NOT EXISTS customers (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        phone TEXT NOT NULL DEFAULT '',
        normalized_phone TEXT NOT NULL DEFAULT '',
        photo TEXT NOT NULL DEFAULT '',
        notes TEXT NOT NULL DEFAULT '',
        personal_details_json TEXT NOT NULL DEFAULT '{}',
        extra_json TEXT NOT NULL DEFAULT '{}',
        version INTEGER NOT NULL DEFAULT 1,
        created_at INTEGER NOT NULL,
        updated_at INTEGER NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_customers_norm_phone ON customers(normalized_phone);

    CREATE TABLE IF NOT EXISTS bookings (
        id TEXT PRIMARY KEY,
        legacy_id TEXT,
        customer_id TEXT,
        name TEXT NOT NULL,
        phone TEXT NOT NULL DEFAULT '',
        photo TEXT NOT NULL DEFAULT '',
        notes TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'confirmed',
        date TEXT NOT NULL DEFAULT '',
        package_name TEXT NOT NULL DEFAULT '',
        base_package_name TEXT NOT NULL DEFAULT '',
        package_notes TEXT NOT NULL DEFAULT '',
        package_price_paise INTEGER NOT NULL DEFAULT 0,
        gst_enabled INTEGER NOT NULL DEFAULT 0,
        gstin TEXT NOT NULL DEFAULT '',
        gst_rate REAL NOT NULL DEFAULT 18.0,
        gst_type TEXT NOT NULL DEFAULT 'cgst_sgst',
        blocked INTEGER NOT NULL DEFAULT 0,
        synced_to_radicale INTEGER NOT NULL DEFAULT 0,
        extra_json TEXT NOT NULL DEFAULT '{}',
        version INTEGER NOT NULL DEFAULT 1,
        created_at INTEGER NOT NULL,
        updated_at INTEGER NOT NULL,
        FOREIGN KEY (customer_id) REFERENCES customers(id) ON DELETE SET NULL
    );
    CREATE INDEX IF NOT EXISTS idx_bookings_date ON bookings(date);

    CREATE TABLE IF NOT EXISTS booking_invoice_numbers (
        booking_id TEXT PRIMARY KEY,
        invoice_year INTEGER NOT NULL,
        sequence INTEGER NOT NULL CHECK(sequence > 0),
        UNIQUE(invoice_year, sequence)
    );

    CREATE TABLE IF NOT EXISTS booking_events (
        id TEXT PRIMARY KEY,
        booking_id TEXT NOT NULL,
        event_index INTEGER NOT NULL DEFAULT 0,
        date TEXT NOT NULL DEFAULT '',
        time TEXT NOT NULL DEFAULT '',
        location TEXT NOT NULL DEFAULT '',
        package_name TEXT NOT NULL DEFAULT '',
        price_paise INTEGER NOT NULL DEFAULT 0,
        extra_json TEXT NOT NULL DEFAULT '{}',
        FOREIGN KEY (booking_id) REFERENCES bookings(id) ON DELETE CASCADE
    );
    CREATE INDEX IF NOT EXISTS idx_booking_events_booking ON booking_events(booking_id);

    CREATE TABLE IF NOT EXISTS booking_packages (
        id TEXT PRIMARY KEY,
        booking_id TEXT NOT NULL,
        pkg_index INTEGER NOT NULL DEFAULT 0,
        label TEXT NOT NULL DEFAULT '',
        items_json TEXT NOT NULL DEFAULT '[]',
        price_paise INTEGER NOT NULL DEFAULT 0,
        notes TEXT NOT NULL DEFAULT '',
        extra_json TEXT NOT NULL DEFAULT '{}',
        FOREIGN KEY (booking_id) REFERENCES bookings(id) ON DELETE CASCADE
    );

    CREATE TABLE IF NOT EXISTS payments (
        id TEXT PRIMARY KEY,
        booking_id TEXT NOT NULL,
        party TEXT NOT NULL DEFAULT '',
        amount_paise INTEGER NOT NULL DEFAULT 0,
        mode TEXT NOT NULL DEFAULT 'UPI',
        date TEXT NOT NULL DEFAULT '',
        extra_json TEXT NOT NULL DEFAULT '{}',
        created_at INTEGER NOT NULL,
        FOREIGN KEY (booking_id) REFERENCES bookings(id) ON DELETE CASCADE
    );
    CREATE INDEX IF NOT EXISTS idx_payments_booking ON payments(booking_id);

    CREATE TABLE IF NOT EXISTS staff (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        role TEXT NOT NULL DEFAULT '',
        daily_rate_paise INTEGER NOT NULL DEFAULT 0,
        extra_json TEXT NOT NULL DEFAULT '{}',
        created_at INTEGER NOT NULL,
        updated_at INTEGER NOT NULL
    );

    CREATE TABLE IF NOT EXISTS attendance (
        att_date TEXT NOT NULL,
        staff_id TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT '',
        PRIMARY KEY (att_date, staff_id)
    );

    CREATE TABLE IF NOT EXISTS freelance_payments (
        id TEXT PRIMARY KEY,
        worker TEXT NOT NULL,
        work_date TEXT NOT NULL DEFAULT '',
        description TEXT NOT NULL DEFAULT '',
        amount_paise INTEGER NOT NULL DEFAULT 0,
        paid INTEGER NOT NULL DEFAULT 0,
        extra_json TEXT NOT NULL DEFAULT '{}',
        created_at INTEGER NOT NULL
    );

    CREATE TABLE IF NOT EXISTS inventory_groups (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL UNIQUE,
        sort_order INTEGER NOT NULL DEFAULT 0
    );

    CREATE TABLE IF NOT EXISTS inventory_items (
        id TEXT PRIMARY KEY,
        group_name TEXT NOT NULL,
        name TEXT NOT NULL,
        qty INTEGER NOT NULL DEFAULT 0,
        min_qty INTEGER NOT NULL DEFAULT 1,
        expiry_date TEXT NOT NULL DEFAULT '',
        extra_json TEXT NOT NULL DEFAULT '{}',
        updated_at INTEGER NOT NULL
    );

    CREATE TABLE IF NOT EXISTS vanity_checklists (
        pack_key TEXT PRIMARY KEY,
        order_ref TEXT NOT NULL,
        party_name TEXT NOT NULL,
        packed_ids_json TEXT NOT NULL DEFAULT '[]',
        updated_at INTEGER NOT NULL
    );

    CREATE TABLE IF NOT EXISTS appointments (
        id TEXT PRIMARY KEY,
        title TEXT NOT NULL,
        appt_date TEXT NOT NULL DEFAULT '',
        appt_time TEXT NOT NULL DEFAULT '',
        notes TEXT NOT NULL DEFAULT '',
        extra_json TEXT NOT NULL DEFAULT '{}',
        created_at INTEGER NOT NULL
    );

    CREATE TABLE IF NOT EXISTS reminders (
        id TEXT PRIMARY KEY,
        uid TEXT NOT NULL,
        summary TEXT NOT NULL,
        rem_date TEXT NOT NULL DEFAULT '',
        rem_time TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'NEEDS-ACTION',
        extra_json TEXT NOT NULL DEFAULT '{}',
        created_at INTEGER NOT NULL
    );

    CREATE TABLE IF NOT EXISTS campaigns (
        id TEXT PRIMARY KEY,
        title TEXT NOT NULL,
        channel TEXT NOT NULL DEFAULT '',
        recurrence TEXT NOT NULL DEFAULT 'One-Time',
        caption TEXT NOT NULL DEFAULT '',
        media_url TEXT NOT NULL DEFAULT '',
        media_type TEXT NOT NULL DEFAULT '',
        media_name TEXT NOT NULL DEFAULT '',
        extra_json TEXT NOT NULL DEFAULT '{}',
        created_at INTEGER NOT NULL
    );

    CREATE TABLE IF NOT EXISTS application_settings (
        key TEXT PRIMARY KEY,
        value_json TEXT NOT NULL,
        updated_at INTEGER NOT NULL
    );

    CREATE TABLE IF NOT EXISTS dataset_sync (
        id INTEGER PRIMARY KEY CHECK(id = 1),
        revision INTEGER NOT NULL DEFAULT 0,
        initialized INTEGER NOT NULL DEFAULT 0
    );

    CREATE TABLE IF NOT EXISTS audit_logs (
        id TEXT PRIMARY KEY,
        actor_user_id TEXT,
        action TEXT NOT NULL,
        resource_type TEXT NOT NULL,
        resource_id TEXT,
        detail_json TEXT NOT NULL DEFAULT '{}',
        created_at INTEGER NOT NULL
    );
    """)

    # Seed default studio settings if empty
    row = conn.execute("SELECT id FROM studio_settings WHERE id = 'default'").fetchone()
    if not row:
        conn.execute(
            """INSERT INTO studio_settings (id, name, address, phone, hours, upi, gstin, logo, extra_json, version, updated_at)
               VALUES ('default', 'Zuzu Beauty Studio', '11, Ammankovilpatti South Street, Senayapuram Colony, Sivakasi, Tamil Nadu - 626123',
                       '+91 75986 31207', 'Mon-Sat: 10:30 AM - 2:30 PM, 3:30 PM - 6:00 PM | Sun: Closed', '', '', '', '{}', 1, ?)""",
            (ts,),
        )

    # Seed initial administrator if configured and users table is empty
    user_count = conn.execute("SELECT COUNT(*) AS cnt FROM users").fetchone()["cnt"]
    if user_count == 0 and admin_pass:
        conn.execute(
            """INSERT INTO users (id, username, password_hash, role, must_change_password, created_at, updated_at)
               VALUES (?, ?, ?, 'administrator', 0, ?, ?)""",
            (str(uuid.uuid4()), admin_user.strip() or "admin", hash_password(admin_pass), ts, ts),
        )

    conn.execute(
        "INSERT OR IGNORE INTO schema_migrations (version, applied_at) VALUES (?, ?)",
        (SCHEMA_VERSION, ts),
    )
    previous_data = " OR ".join(
        f"EXISTS (SELECT 1 FROM {table})" for table in SYNC_TABLES if table != "studio_settings"
    )
    conn.execute(
        f"""INSERT OR IGNORE INTO dataset_sync (id, initialized)
            VALUES (1, CASE WHEN {previous_data}
                OR EXISTS (SELECT 1 FROM studio_settings WHERE version > 1) THEN 1 ELSE 0 END)"""
    )
    # Invalidate the revision for both snapshot sync and the existing individual record API.
    conn.executescript("\n".join(
        f"""CREATE TRIGGER IF NOT EXISTS dataset_sync_{table}_{action.lower()}
            AFTER {action} ON {table} BEGIN
                UPDATE dataset_sync SET revision = revision + 1, initialized = 1 WHERE id = 1;
            END;"""
        for table in SYNC_TABLES for action in ("INSERT", "UPDATE", "DELETE")
    ))
    conn.commit()


def get_dataset_sync(conn: sqlite3.Connection) -> dict:
    row = conn.execute("SELECT revision, initialized FROM dataset_sync WHERE id = 1").fetchone()
    return {"syncRevision": str(row["revision"]), "syncInitialized": bool(row["initialized"])}


def normalize_phone(phone: str) -> str:
    return "".join(ch for ch in str(phone or "") if ch.isdigit())


def _load_json_object(value: str) -> dict:
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _format_invoice_number(year: int, sequence: int) -> str:
    return f"{year % 100:02d}{sequence:02d}"


def _reserve_booking_invoice(conn: sqlite3.Connection, booking_id: str, year: int, number: str = "") -> dict:
    # The caller holds the SQLite write transaction. Keep reservations after booking deletion.
    saved = conn.execute(
        "SELECT invoice_year, sequence FROM booking_invoice_numbers WHERE booking_id = ?", (booking_id,)
    ).fetchone()
    if saved:
        year, sequence = saved["invoice_year"], saved["sequence"]
    else:
        if number:
            suffix = number[2:]
            if len(suffix) < 2 or len(suffix) > 15 or not suffix.isascii() or not suffix.isdecimal():
                raise ValueError("Invalid saved invoice number")
            sequence = int(suffix)
            if sequence < 1 or number != _format_invoice_number(year, sequence):
                raise ValueError("Invalid saved invoice number")
        else:
            sequence = conn.execute(
                "SELECT COALESCE(MAX(sequence), 0) + 1 FROM booking_invoice_numbers WHERE invoice_year = ?", (year,)
            ).fetchone()[0]
        try:
            conn.execute(
                "INSERT INTO booking_invoice_numbers (booking_id, invoice_year, sequence) VALUES (?, ?, ?)",
                (booking_id, year, sequence),
            )
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"Invoice number {number} is already reserved") from exc
    return {"invoiceNumber": _format_invoice_number(year, sequence), "invoiceYear": year}


def _snapshot_record_ids(records: list, field: str) -> list[str]:
    if not isinstance(records, list):
        raise ValueError(f"{field} must be a list")
    ids = []
    for item in records:
        record_id = item.get("id") if isinstance(item, dict) else None
        if type(record_id) not in (int, str) or not str(record_id).strip():
            raise ValueError(f"Each {field} entry must have an ID")
        ids.append(str(record_id))
    if len(ids) != len(set(ids)):
        raise ValueError(f"{field} contains duplicate IDs")
    return ids


def _remove_missing_snapshot_records(conn: sqlite3.Connection, payload: dict) -> None:
    for field, table in REPLACEABLE_COLLECTIONS.items():
        if field not in payload:
            continue
        ids = _snapshot_record_ids(payload[field], field)
        # Table names come exclusively from REPLACEABLE_COLLECTIONS.
        conn.execute(f"DELETE FROM {table} WHERE id NOT IN (SELECT value FROM json_each(?))", (json.dumps(ids),))

    if "inventoryGroups" in payload:
        names = payload["inventoryGroups"]
        if not isinstance(names, list) or any(not isinstance(name, str) for name in names):
            raise ValueError("inventoryGroups must be a list of names")
        conn.execute("DELETE FROM inventory_groups WHERE name NOT IN (SELECT value FROM json_each(?))", (json.dumps(names),))

    if "vanityPacks" in payload:
        packs = payload["vanityPacks"]
        if not isinstance(packs, dict) or any(not isinstance(items, list) for items in packs.values()):
            raise ValueError("vanityPacks must map pack IDs to lists")
        conn.execute("DELETE FROM vanity_checklists WHERE pack_key NOT IN (SELECT key FROM json_each(?))", (json.dumps(packs),))

    if "attendance" in payload:
        days = payload["attendance"]
        if not isinstance(days, dict) or any(not isinstance(staff, dict) for staff in days.values()):
            raise ValueError("attendance must map dates to staff entries")
        conn.execute("""DELETE FROM attendance WHERE NOT EXISTS (
            SELECT 1 FROM json_each(?) AS day JOIN json_each(day.value) AS staff
            WHERE day.key = attendance.att_date AND staff.key = attendance.staff_id
        )""", (json.dumps(days),))


def import_v2_dataset_transactional(
    conn: sqlite3.Connection, payload: dict, backup_dir: str = "", *, base_revision: str | None = None
) -> dict:
    if not isinstance(payload, dict) or not isinstance(payload.get("orders"), list):
        raise ValueError("Invalid dataset structure: orders list required")

    ts = now_ts()
    invoice_numbers = {}
    if backup_dir:
        os.makedirs(backup_dir, exist_ok=True)
        bak_path = os.path.join(backup_dir, f"pre_migration_backup_{ts}.json")
        with open(bak_path, "w", encoding="utf-8") as bf:
            json.dump(payload, bf, indent=2)

    with conn:
        if base_revision is not None:
            conn.execute("BEGIN IMMEDIATE")
            if get_dataset_sync(conn)["syncRevision"] != base_revision:
                raise DatasetRevisionConflict("The shared dataset changed before this update")
            if "studio" in payload and not isinstance(payload["studio"], dict):
                raise ValueError("studio must be an object")
            for field in ("enquiries", "customFields", "packageOptions", *FINANCE_ARRAY_SETTINGS):
                if field in payload:
                    _snapshot_record_ids(payload[field], field)
            _remove_missing_snapshot_records(conn, payload)
            for order in payload["orders"]:
                for field in ("events", "extraPackages", "payments"):
                    if field in order and (not isinstance(order[field], list) or any(not isinstance(item, dict) for item in order[field])):
                        raise ValueError(f"Booking {field} must be a list of objects")

        studio = payload.get("studio") if isinstance(payload.get("studio"), dict) else {}
        studio_known = {"name", "address", "phone", "hours", "upi", "gstin", "logo"}
        studio_extra = {k: v for k, v in studio.items() if k not in studio_known}
        if "studio" in payload or base_revision is None:
            conn.execute(
                """INSERT INTO studio_settings (id, name, address, phone, hours, upi, gstin, logo, extra_json, version, updated_at)
                   VALUES ('default', ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
                   ON CONFLICT(id) DO UPDATE SET
                     name=excluded.name, address=excluded.address, phone=excluded.phone, hours=excluded.hours,
                     upi=excluded.upi, gstin=excluded.gstin, logo=excluded.logo, extra_json=excluded.extra_json,
                     version=studio_settings.version + 1, updated_at=excluded.updated_at""",
                (
                    str(studio.get("name") or "Zuzu Beauty Studio"),
                    str(studio.get("address") or ""),
                    str(studio.get("phone") or ""),
                    str(studio.get("hours") or ""),
                    str(studio.get("upi") or ""),
                    str(studio.get("gstin") or ""),
                    str(studio.get("logo") or ""),
                    json.dumps(studio_extra),
                    ts,
                ),
            )

        for field, setting_key in {
            "customFields": "custom_fields", "workflows": "workflows", "enquiries": "enquiries",
            "packageOptions": "package_options",
        }.items():
            if field in payload:
                conn.execute(
                    """INSERT INTO application_settings (key, value_json, updated_at) VALUES (?, ?, ?)
                       ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at""",
                    (setting_key, json.dumps(payload[field]), ts),
                )

        booking_known = {
            "id", "name", "phone", "photo", "notes", "personalDetails", "date", "events",
            "packageName", "basePackageName", "packageNotes", "packagePrice", "extraPackages",
            "payments", "blocked", "syncedToRadicale", "gstEnabled", "gstin", "gstRate", "gstType",
            "invoiceYear", "invoiceNumber", "version",
        }

        invoices = [
            order for order in payload["orders"]
            if isinstance(order, dict) and order.get("id")
            and type(order.get("invoiceYear")) is int and 2000 <= order["invoiceYear"] <= 9999
        ]
        # Reserve imported numbers first and assign queued bookings in creation order.
        invoices.sort(key=lambda order: (not bool(order.get("invoiceNumber")), str(order["id"]).zfill(20)))
        for order in invoices:
            booking_id = str(order["id"])
            number = str(order.get("invoiceNumber") or "")
            invoice = _reserve_booking_invoice(conn, booking_id, order["invoiceYear"], number)
            if (number, order["invoiceYear"]) != (invoice["invoiceNumber"], invoice["invoiceYear"]):
                invoice_numbers[booking_id] = invoice

        for order in payload.get("orders", []):
            if not isinstance(order, dict):
                continue
            oid_str = str(order.get("id") or uuid.uuid4())
            norm_ph = normalize_phone(order.get("phone", ""))
            cust_id = f"cust-{oid_str}"
            p_details = order.get("personalDetails") if isinstance(order.get("personalDetails"), dict) else {}

            conn.execute(
                """INSERT INTO customers (id, name, phone, normalized_phone, photo, notes, personal_details_json, extra_json, version, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, '{}', 1, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET
                     name=excluded.name, phone=excluded.phone, normalized_phone=excluded.normalized_phone,
                     photo=excluded.photo, notes=excluded.notes, personal_details_json=excluded.personal_details_json,
                     updated_at=excluded.updated_at""",
                (
                    cust_id,
                    str(order.get("name") or "Client"),
                    str(order.get("phone") or ""),
                    norm_ph,
                    str(order.get("photo") or ""),
                    str(order.get("notes") or ""),
                    json.dumps(p_details),
                    ts,
                    ts,
                ),
            )

            extra_fields = {k: v for k, v in order.items() if k not in booking_known}
            price_paise = int(round(float(order.get("packagePrice") or 0) * 100))

            conn.execute(
                """INSERT INTO bookings (
                     id, legacy_id, customer_id, name, phone, photo, notes, status, date,
                     package_name, base_package_name, package_notes, package_price_paise,
                     gst_enabled, gstin, gst_rate, gst_type, blocked, synced_to_radicale,
                     extra_json, version, created_at, updated_at
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, 'confirmed', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET
                     customer_id=excluded.customer_id, name=excluded.name, phone=excluded.phone,
                     photo=excluded.photo, notes=excluded.notes, date=excluded.date,
                     package_name=excluded.package_name, base_package_name=excluded.base_package_name,
                     package_notes=excluded.package_notes, package_price_paise=excluded.package_price_paise,
                     gst_enabled=excluded.gst_enabled, gstin=excluded.gstin, gst_rate=excluded.gst_rate,
                     gst_type=excluded.gst_type, blocked=excluded.blocked, synced_to_radicale=excluded.synced_to_radicale,
                     extra_json=excluded.extra_json, version=bookings.version + 1, updated_at=excluded.updated_at""",
                (
                    oid_str,
                    oid_str,
                    cust_id,
                    str(order.get("name") or "Client"),
                    str(order.get("phone") or ""),
                    str(order.get("photo") or ""),
                    str(order.get("notes") or ""),
                    str(order.get("date") or ""),
                    str(order.get("packageName") or ""),
                    str(order.get("basePackageName") or ""),
                    str(order.get("packageNotes") or ""),
                    price_paise,
                    1 if order.get("gstEnabled") else 0,
                    str(order.get("gstin") or ""),
                    float(order.get("gstRate") if order.get("gstRate") is not None else 18.0),
                    str(order.get("gstType") or "cgst_sgst"),
                    1 if order.get("blocked") else 0,
                    1 if order.get("syncedToRadicale") else 0,
                    json.dumps(extra_fields),
                    ts,
                    ts,
                ),
            )

            if "events" in order or base_revision is None:
                conn.execute("DELETE FROM booking_events WHERE booking_id = ?", (oid_str,))
            events = order.get("events") if isinstance(order.get("events"), list) else []
            for idx, ev in enumerate(events):
                if not isinstance(ev, dict):
                    continue
                ev_known = {"date", "time", "location", "packageName", "price"}
                ev_extra = {k: v for k, v in ev.items() if k not in ev_known}
                ev_paise = int(round(float(ev.get("price") or 0) * 100))
                conn.execute(
                    """INSERT INTO booking_events (id, booking_id, event_index, date, time, location, package_name, price_paise, extra_json)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        f"{oid_str}-ev-{idx}",
                        oid_str,
                        idx,
                        str(ev.get("date") or ""),
                        str(ev.get("time") or ""),
                        str(ev.get("location") or ""),
                        str(ev.get("packageName") or ""),
                        ev_paise,
                        json.dumps(ev_extra),
                    ),
                )

            if "extraPackages" in order or base_revision is None:
                conn.execute("DELETE FROM booking_packages WHERE booking_id = ?", (oid_str,))
            extras = order.get("extraPackages") if isinstance(order.get("extraPackages"), list) else []
            for idx, ex in enumerate(extras):
                if not isinstance(ex, dict):
                    continue
                ex_known = {"label", "items", "price", "notes"}
                ex_extra = {k: v for k, v in ex.items() if k not in ex_known}
                ex_paise = int(round(float(ex.get("price") or 0) * 100))
                conn.execute(
                    """INSERT INTO booking_packages (id, booking_id, pkg_index, label, items_json, price_paise, notes, extra_json)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        f"{oid_str}-pkg-{idx}",
                        oid_str,
                        idx,
                        str(ex.get("label") or ""),
                        json.dumps(ex.get("items") if isinstance(ex.get("items"), list) else []),
                        ex_paise,
                        str(ex.get("notes") or ""),
                        json.dumps(ex_extra),
                    ),
                )

            if "payments" in order or base_revision is None:
                conn.execute("DELETE FROM payments WHERE booking_id = ?", (oid_str,))
            pays = order.get("payments") if isinstance(order.get("payments"), list) else []
            for idx, p in enumerate(pays):
                if not isinstance(p, dict):
                    continue
                pid = str(p.get("id") or f"{oid_str}-pay-{idx}")
                p_known = {"id", "party", "amount", "mode", "date"}
                p_extra = {k: v for k, v in p.items() if k not in p_known}
                p_paise = int(round(float(p.get("amount") or 0) * 100))
                conn.execute(
                    """INSERT INTO payments (id, booking_id, party, amount_paise, mode, date, extra_json, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        pid,
                        oid_str,
                        str(p.get("party") or ""),
                        p_paise,
                        str(p.get("mode") or "UPI"),
                        str(p.get("date") or ""),
                        json.dumps(p_extra),
                        ts,
                    ),
                )

        # Staff & attendance
        for emp in payload.get("staff") or []:
            if not isinstance(emp, dict):
                continue
            eid = str(emp.get("id") or uuid.uuid4())
            conn.execute(
                """INSERT INTO staff (id, name, role, daily_rate_paise, extra_json, created_at, updated_at)
                   VALUES (?, ?, ?, ?, '{}', ?, ?)
                   ON CONFLICT(id) DO UPDATE SET
                     name=excluded.name, role=excluded.role, daily_rate_paise=excluded.daily_rate_paise, updated_at=excluded.updated_at""",
                (eid, str(emp.get("name") or ""), str(emp.get("role") or ""), int(round(float(emp.get("dailyRate") or 0) * 100)), ts, ts),
            )

        att_map = payload.get("attendance") if isinstance(payload.get("attendance"), dict) else {}
        staff_ids = {row["id"] for row in conn.execute("SELECT id FROM staff")} if base_revision is not None else None
        for att_date, emp_map in att_map.items():
            if not isinstance(emp_map, dict):
                continue
            for staff_id, st in emp_map.items():
                if staff_ids is not None and staff_id not in staff_ids:
                    continue
                conn.execute(
                    """INSERT INTO attendance (att_date, staff_id, status) VALUES (?, ?, ?)
                       ON CONFLICT(att_date, staff_id) DO UPDATE SET status=excluded.status""",
                    (str(att_date), str(staff_id), str(st or "")),
                )

        # Inventory groups & items
        for idx, gname in enumerate(payload.get("inventoryGroups") or []):
            conn.execute(
                """INSERT INTO inventory_groups (id, name, sort_order) VALUES (?, ?, ?)
                   ON CONFLICT(name) DO UPDATE SET sort_order=excluded.sort_order""",
                (f"grp-{uuid.uuid4().hex}", str(gname), idx),
            )

        for it in payload.get("inventory") or []:
            if not isinstance(it, dict):
                continue
            iid = str(it.get("id") or uuid.uuid4())
            conn.execute(
                """INSERT INTO inventory_items (id, group_name, name, qty, min_qty, expiry_date, extra_json, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, '{}', ?)
                   ON CONFLICT(id) DO UPDATE SET
                     group_name=excluded.group_name, name=excluded.name, qty=excluded.qty,
                     min_qty=excluded.min_qty, expiry_date=excluded.expiry_date, updated_at=excluded.updated_at""",
                (
                    iid,
                    str(it.get("group") or "General"),
                    str(it.get("name") or ""),
                    int(it.get("qty") or 0),
                    int(it.get("minQty") if it.get("minQty") is not None else 1),
                    str(it.get("expiryDate") or ""),
                    ts,
                ),
            )

        # Vanity checklists
        vpacks = payload.get("vanityPacks") if isinstance(payload.get("vanityPacks"), dict) else {}
        for vkey, ids_list in vpacks.items():
            parts = str(vkey).split("__", 1)
            ord_ref = parts[0]
            party_ref = parts[1] if len(parts) > 1 else "Bride"
            conn.execute(
                """INSERT INTO vanity_checklists (pack_key, order_ref, party_name, packed_ids_json, updated_at)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(pack_key) DO UPDATE SET packed_ids_json=excluded.packed_ids_json, updated_at=excluded.updated_at""",
                (str(vkey), ord_ref, party_ref, json.dumps(ids_list if isinstance(ids_list, list) else []), ts),
            )

        # Freelance payments
        for fr in payload.get("freelancePayments") or []:
            if not isinstance(fr, dict):
                continue
            frid = str(fr.get("id") or uuid.uuid4())
            conn.execute(
                """INSERT INTO freelance_payments (id, worker, work_date, description, amount_paise, paid, extra_json, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, '{}', ?)
                   ON CONFLICT(id) DO UPDATE SET
                     worker=excluded.worker, work_date=excluded.work_date, description=excluded.description,
                     amount_paise=excluded.amount_paise, paid=excluded.paid""",
                (
                    frid,
                    str(fr.get("worker") or ""),
                    str(fr.get("date") or ""),
                    str(fr.get("desc") or ""),
                    int(round(float(fr.get("amount") or 0) * 100)),
                    1 if fr.get("paid") else 0,
                    ts,
                ),
            )

        # Store only the task collection and notification preference. The existing
        # Radicale login is kept separately by the client.
        task_settings = payload.get("radicaleTaskSettings")
        if isinstance(task_settings, dict):
            alarm_minutes = task_settings.get("alarmMinutes", 60)
            if type(alarm_minutes) is not int or alarm_minutes not in {-1, 0, 5, 15, 30, 60, 120, 1440, 2880}:
                alarm_minutes = 60
            task_url = str(task_settings.get("url") or "").strip()
            from urllib.parse import urlsplit
            try:
                parsed = urlsplit(task_url)
                if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None or parsed.query or parsed.fragment:
                    task_url = ""
            except ValueError:
                task_url = ""
            conn.execute(
                """INSERT INTO application_settings (key, value_json, updated_at) VALUES ('radicale_task_settings', ?, ?)
                   ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at""",
                (json.dumps({"url": task_url, "alarmMinutes": alarm_minutes}), ts),
            )

        # Appointments & reminders
        for ap in payload.get("appointments") or []:
            if not isinstance(ap, dict):
                continue
            aid = str(ap.get("id") or uuid.uuid4())
            ap_extra = {"closed": ap["closed"]} if isinstance(ap.get("closed"), bool) else {}
            conn.execute(
                """INSERT INTO appointments (id, title, appt_date, appt_time, notes, extra_json, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET
                     title=excluded.title, appt_date=excluded.appt_date, appt_time=excluded.appt_time,
                     notes=excluded.notes, extra_json=json_patch(appointments.extra_json, excluded.extra_json)""",
                (aid, str(ap.get("title") or ""), str(ap.get("date") or ""), str(ap.get("time") or ""), str(ap.get("notes") or ""), json.dumps(ap_extra), ts),
            )

        for rm in payload.get("reminders") or []:
            if not isinstance(rm, dict):
                continue
            rid = str(rm.get("id") or uuid.uuid4())
            rm_extra = {"completedAt": str(rm["completedAt"] or "")} if "completedAt" in rm else {}
            conn.execute(
                """INSERT INTO reminders (id, uid, summary, rem_date, rem_time, status, extra_json, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET
                     summary=excluded.summary, rem_date=excluded.rem_date, rem_time=excluded.rem_time,
                     status=excluded.status, extra_json=json_patch(reminders.extra_json, excluded.extra_json)""",
                (
                    rid,
                    str(rm.get("uid") or f"zuzu-rem-{rid}@zuzubeautystudio.local"),
                    str(rm.get("summary") or ""),
                    str(rm.get("date") or ""),
                    str(rm.get("time") or ""),
                    str(rm.get("status") or "NEEDS-ACTION"),
                    json.dumps(rm_extra),
                    ts,
                ),
            )

        # Campaigns
        for cmp in payload.get("campaigns") or []:
            if not isinstance(cmp, dict):
                continue
            cid = str(cmp.get("id") or uuid.uuid4())
            conn.execute(
                """INSERT INTO campaigns (id, title, channel, recurrence, caption, media_url, media_type, media_name, extra_json, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, '{}', ?)
                   ON CONFLICT(id) DO UPDATE SET
                     title=excluded.title, channel=excluded.channel, recurrence=excluded.recurrence,
                     caption=excluded.caption, media_url=excluded.media_url, media_type=excluded.media_type, media_name=excluded.media_name""",
                (
                    cid,
                    str(cmp.get("title") or ""),
                    str(cmp.get("channel") or ""),
                    str(cmp.get("recurrence") or "One-Time"),
                    str(cmp.get("caption") or ""),
                    str(cmp.get("mediaUrl") or ""),
                    str(cmp.get("mediaType") or ""),
                    str(cmp.get("mediaName") or ""),
                    ts,
                ),
            )

        for field, setting_key in FINANCE_ARRAY_SETTINGS.items():
            value = payload.get(field)
            if isinstance(value, list):
                conn.execute(
                    """INSERT INTO application_settings (key, value_json, updated_at) VALUES (?, ?, ?)
                       ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at""",
                    (setting_key, json.dumps(value), ts),
                )

        if base_revision is not None:
            conn.execute("UPDATE dataset_sync SET revision = revision + 1, initialized = 1 WHERE id = 1")

    b_cnt = conn.execute("SELECT COUNT(*) AS c FROM bookings").fetchone()["c"]
    p_sum_paise = conn.execute("SELECT COALESCE(SUM(amount_paise), 0) AS s FROM payments").fetchone()["s"]
    return {"bookings_in_db": b_cnt, "total_payments_paise": p_sum_paise, "invoiceNumbers": invoice_numbers}


def export_v2_compatible_state(conn: sqlite3.Connection) -> dict:
    st_row = conn.execute("SELECT * FROM studio_settings WHERE id = 'default'").fetchone()
    studio = {
        "name": st_row["name"] if st_row else "Zuzu Beauty Studio",
        "address": st_row["address"] if st_row else "",
        "phone": st_row["phone"] if st_row else "",
        "hours": st_row["hours"] if st_row else "",
        "upi": st_row["upi"] if st_row else "",
        "gstin": st_row["gstin"] if st_row else "",
        "logo": st_row["logo"] if st_row else "",
    }
    if st_row and st_row["extra_json"]:
        try:
            studio.update(json.loads(st_row["extra_json"]))
        except Exception:
            pass

    app_settings = {}
    for r in conn.execute("SELECT key, value_json FROM application_settings").fetchall():
        try:
            app_settings[r["key"]] = json.loads(r["value_json"])
        except Exception:
            pass

    orders = []
    for b in conn.execute(
        """SELECT bookings.*, invoices.invoice_year, invoices.sequence AS invoice_sequence
           FROM bookings LEFT JOIN booking_invoice_numbers AS invoices ON invoices.booking_id = bookings.id
           ORDER BY bookings.created_at DESC"""
    ).fetchall():
        bid = b["id"]
        evs = []
        for e in conn.execute("SELECT * FROM booking_events WHERE booking_id = ? ORDER BY event_index ASC", (bid,)).fetchall():
            try:
                saved_fields = json.loads(e["extra_json"] or "{}")
            except (TypeError, ValueError):
                saved_fields = {}
            evs.append({
                **(saved_fields if isinstance(saved_fields, dict) else {}),
                "date": e["date"],
                "time": e["time"],
                "location": e["location"],
                "packageName": e["package_name"],
                "price": round(e["price_paise"] / 100.0, 2),
            })
        extras = []
        for ex in conn.execute("SELECT * FROM booking_packages WHERE booking_id = ? ORDER BY pkg_index ASC", (bid,)).fetchall():
            try:
                items_list = json.loads(ex["items_json"])
            except Exception:
                items_list = []
            extras.append({
                "label": ex["label"],
                "items": items_list,
                "price": round(ex["price_paise"] / 100.0, 2),
                "notes": ex["notes"],
            })
        pays = [
            {
                "id": p["id"],
                "party": p["party"],
                "amount": round(p["amount_paise"] / 100.0, 2),
                "mode": p["mode"],
                "date": p["date"],
            }
            for p in conn.execute("SELECT * FROM payments WHERE booking_id = ? ORDER BY created_at ASC", (bid,)).fetchall()
        ]
        cust = conn.execute("SELECT personal_details_json FROM customers WHERE id = ?", (b["customer_id"],)).fetchone()
        p_details = {}
        if cust and cust["personal_details_json"]:
            try:
                p_details = json.loads(cust["personal_details_json"])
            except Exception:
                p_details = {}

        try:
            oid_val = int(b["legacy_id"] or bid)
        except Exception:
            oid_val = bid

        order_obj = {
            "id": oid_val,
            "name": b["name"],
            "phone": b["phone"],
            "photo": b["photo"],
            "notes": b["notes"],
            "personalDetails": p_details,
            "date": b["date"],
            "events": evs,
            "packageName": b["package_name"],
            "basePackageName": b["base_package_name"],
            "packageNotes": b["package_notes"],
            "packagePrice": round(b["package_price_paise"] / 100.0, 2),
            "extraPackages": extras,
            "payments": pays,
            "blocked": bool(b["blocked"]),
            "syncedToRadicale": bool(b["synced_to_radicale"]),
            "gstEnabled": bool(b["gst_enabled"]),
            "gstin": b["gstin"],
            "gstRate": b["gst_rate"],
            "gstType": b["gst_type"],
            "version": b["version"],
        }
        if b["extra_json"]:
            try:
                order_obj.update(json.loads(b["extra_json"]))
            except Exception:
                pass
        if b["invoice_year"] is not None:
            order_obj["invoiceNumber"] = _format_invoice_number(b["invoice_year"], b["invoice_sequence"])
            order_obj["invoiceYear"] = b["invoice_year"]
        orders.append(order_obj)

    staff = [
        {
            "id": s["id"],
            "name": s["name"],
            "role": s["role"],
            "dailyRate": round(s["daily_rate_paise"] / 100.0, 2),
        }
        for s in conn.execute("SELECT * FROM staff ORDER BY created_at ASC").fetchall()
    ]

    attendance = {}
    for a in conn.execute("SELECT att_date, staff_id, status FROM attendance").fetchall():
        attendance.setdefault(a["att_date"], {})[a["staff_id"]] = a["status"]

    inv_groups = [g["name"] for g in conn.execute("SELECT name FROM inventory_groups ORDER BY sort_order ASC").fetchall()]
    inventory = [
        {
            "id": i["id"],
            "group": i["group_name"],
            "name": i["name"],
            "qty": i["qty"],
            "minQty": i["min_qty"],
            "expiryDate": i["expiry_date"],
        }
        for i in conn.execute("SELECT * FROM inventory_items ORDER BY updated_at ASC").fetchall()
    ]

    vanity_packs = {}
    for v in conn.execute("SELECT pack_key, packed_ids_json FROM vanity_checklists").fetchall():
        try:
            vanity_packs[v["pack_key"]] = json.loads(v["packed_ids_json"])
        except Exception:
            vanity_packs[v["pack_key"]] = []

    freelance = [
        {
            "id": f["id"],
            "worker": f["worker"],
            "date": f["work_date"],
            "desc": f["description"],
            "amount": round(f["amount_paise"] / 100.0, 2),
            "paid": bool(f["paid"]),
        }
        for f in conn.execute("SELECT * FROM freelance_payments ORDER BY created_at DESC").fetchall()
    ]

    appointments = [
        {
            "id": a["id"],
            "title": a["title"],
            "date": a["appt_date"],
            "time": a["appt_time"],
            "notes": a["notes"],
            "closed": _load_json_object(a["extra_json"]).get("closed") is True,
        }
        for a in conn.execute("SELECT * FROM appointments ORDER BY created_at DESC").fetchall()
    ]

    reminders = [
        {
            "id": r["id"],
            "uid": r["uid"],
            "summary": r["summary"],
            "date": r["rem_date"],
            "time": r["rem_time"],
            "status": r["status"],
            "completedAt": _load_json_object(r["extra_json"]).get("completedAt", ""),
        }
        for r in conn.execute("SELECT * FROM reminders ORDER BY created_at DESC").fetchall()
    ]

    campaigns = [
        {
            "id": c["id"],
            "title": c["title"],
            "channel": c["channel"],
            "recurrence": c["recurrence"],
            "caption": c["caption"],
            "mediaUrl": c["media_url"],
            "mediaType": c["media_type"],
            "mediaName": c["media_name"],
        }
        for c in conn.execute("SELECT * FROM campaigns ORDER BY created_at DESC").fetchall()
    ]

    result = {
        "studio": studio,
        "customFields": app_settings.get("custom_fields", []),
        "workflows": app_settings.get("workflows", {"n8nWebhookUrl": "", "autoFollowUp": True, "autoConfirm": True}),
        "enquiries": app_settings.get("enquiries", []),
        "orders": orders,
        "activeOrderId": orders[0]["id"] if orders else None,
        "staff": staff,
        "attendance": attendance,
        "inventoryGroups": inv_groups,
        "inventory": inventory,
        "vanityPacks": vanity_packs,
        "freelancePayments": freelance,
        **{
            field: app_settings[setting_key]
            for field, setting_key in FINANCE_ARRAY_SETTINGS.items()
            if isinstance(app_settings.get(setting_key), list)
        },
        "appointments": appointments,
        "reminders": reminders,
        "campaigns": campaigns,
    }
    if "radicale_task_settings" in app_settings:
        result["radicaleTaskSettings"] = app_settings["radicale_task_settings"]
    if isinstance(app_settings.get("package_options"), list):
        result["packageOptions"] = app_settings["package_options"]
    return result


def _write_audit_log(conn: sqlite3.Connection, actor_user_id: str | None, action: str, resource_type: str, resource_id: str | None, detail: dict | None = None) -> None:
    conn.execute(
        """INSERT INTO audit_logs (id, actor_user_id, action, resource_type, resource_id, detail_json, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (str(uuid.uuid4()), actor_user_id, action, resource_type, resource_id, json.dumps(detail or {}), now_ts()),
    )


def list_customers_db(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute("SELECT * FROM customers ORDER BY updated_at DESC").fetchall()
    out = []
    for r in rows:
        try:
            pdetails = json.loads(r["personal_details_json"] or "{}")
        except Exception:
            pdetails = {}
        out.append({
            "id": r["id"],
            "name": r["name"],
            "phone": r["phone"],
            "normalizedPhone": r["normalized_phone"],
            "photo": r["photo"],
            "notes": r["notes"],
            "personalDetails": pdetails,
            "version": r["version"],
            "createdAt": r["created_at"],
            "updatedAt": r["updated_at"],
        })
    return out


def create_or_update_customer_db(conn: sqlite3.Connection, payload: dict, customer_id: str | None = None, expected_version: int | None = None, actor_id: str | None = None) -> tuple[str, dict | None]:
    ts = now_ts()
    name = str(payload.get("name") or "").strip()
    if not name:
        raise ValueError("Customer name is required")
    phone = str(payload.get("phone") or "").strip()
    norm_ph = normalize_phone(phone)
    photo = str(payload.get("photo") or "")
    notes = str(payload.get("notes") or "")
    pdetails = payload.get("personalDetails") if isinstance(payload.get("personalDetails"), dict) else {}

    with conn:
        if customer_id:
            existing = conn.execute("SELECT * FROM customers WHERE id = ?", (customer_id,)).fetchone()
            if not existing:
                return "not_found", None
            if expected_version is not None and int(existing["version"]) != int(expected_version):
                return "conflict", {"currentVersion": existing["version"]}
            new_ver = int(existing["version"]) + 1
            conn.execute(
                """UPDATE customers
                   SET name = ?, phone = ?, normalized_phone = ?, photo = ?, notes = ?,
                       personal_details_json = ?, version = ?, updated_at = ?
                   WHERE id = ?""",
                (name, phone, norm_ph, photo or existing["photo"], notes, json.dumps(pdetails), new_ver, ts, customer_id),
            )
            _write_audit_log(conn, actor_id, "update", "customer", customer_id, {"name": name})
            row = conn.execute("SELECT * FROM customers WHERE id = ?", (customer_id,)).fetchone()
            return "ok", dict(row)
        else:
            cid = str(payload.get("id") or f"cust-{uuid.uuid4()}")
            conn.execute(
                """INSERT INTO customers (id, name, phone, normalized_phone, photo, notes, personal_details_json, extra_json, version, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, '{}', 1, ?, ?)""",
                (cid, name, phone, norm_ph, photo, notes, json.dumps(pdetails), ts, ts),
            )
            _write_audit_log(conn, actor_id, "create", "customer", cid, {"name": name})
            row = conn.execute("SELECT * FROM customers WHERE id = ?", (cid,)).fetchone()
            return "created", dict(row)


def delete_customer_db(conn: sqlite3.Connection, customer_id: str, actor_id: str | None = None) -> str:
    with conn:
        cur = conn.execute("DELETE FROM customers WHERE id = ?", (customer_id,))
        if cur.rowcount == 0:
            return "not_found"
        _write_audit_log(conn, actor_id, "delete", "customer", customer_id, {})
    return "deleted"


def create_booking_db(conn: sqlite3.Connection, payload: dict, actor_id: str | None = None) -> dict:
    ts = now_ts()
    name = str(payload.get("name") or "").strip()
    if not name:
        raise ValueError("Booking name is required")
    bid = str(payload.get("id") or int(time.time() * 1000))
    phone = str(payload.get("phone") or "").strip()
    norm_ph = normalize_phone(phone)
    cust_id = str(payload.get("customerId") or payload.get("customer_id") or f"cust-{bid}")
    photo = str(payload.get("photo") or "")
    notes = str(payload.get("notes") or "")
    status = str(payload.get("status") or "confirmed")
    events = payload.get("events") if isinstance(payload.get("events"), list) else []
    first_date = str(payload.get("date") or (events[0].get("date") if events and isinstance(events[0], dict) else "") or "")
    pkg_name = str(payload.get("packageName") or payload.get("package_name") or "Custom Package")
    base_pkg_name = str(payload.get("basePackageName") or pkg_name)
    pkg_notes = str(payload.get("packageNotes") or payload.get("package_notes") or "")
    pkg_paise = int(round(float(payload.get("packagePrice") if payload.get("packagePrice") is not None else (payload.get("package_price_paise", 0) / 100.0)) * 100))
    blocked = 1 if payload.get("blocked") else 0
    synced = 1 if payload.get("syncedToRadicale") else 0

    with conn:
        conn.execute(
            """INSERT INTO customers (id, name, phone, normalized_phone, photo, notes, personal_details_json, extra_json, version, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, '', '{}', '{}', 1, ?, ?)
               ON CONFLICT(id) DO NOTHING""",
            (cust_id, name, phone, norm_ph, photo, ts, ts),
        )
        conn.execute(
            """INSERT INTO bookings (
                 id, legacy_id, customer_id, name, phone, photo, notes, status, date,
                 package_name, base_package_name, package_notes, package_price_paise,
                 gst_enabled, gstin, gst_rate, gst_type, blocked, synced_to_radicale,
                 extra_json, version, created_at, updated_at
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '{}', 1, ?, ?)""",
            (
                bid, bid, cust_id, name, phone, photo, notes, status, first_date,
                pkg_name, base_pkg_name, pkg_notes, pkg_paise,
                1 if payload.get("gstEnabled") else 0,
                str(payload.get("gstin") or ""),
                float(payload.get("gstRate") if payload.get("gstRate") is not None else 18.0),
                str(payload.get("gstType") or "cgst_sgst"),
                blocked, synced, ts, ts,
            ),
        )
        studio_year = datetime.fromtimestamp(ts, timezone(timedelta(hours=5, minutes=30))).year
        _reserve_booking_invoice(conn, bid, studio_year)
        for idx, ev in enumerate(events):
            if not isinstance(ev, dict):
                continue
            ev_paise = int(round(float(ev.get("price") or 0) * 100))
            conn.execute(
                """INSERT INTO booking_events (id, booking_id, event_index, date, time, location, package_name, price_paise, extra_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, '{}')""",
                (f"{bid}-ev-{idx}", bid, idx, str(ev.get("date") or ""), str(ev.get("time") or ""), str(ev.get("location") or ""), str(ev.get("packageName") or ""), ev_paise),
            )
        _write_audit_log(conn, actor_id, "create", "booking", bid, {"name": name})

    state_obj = export_v2_compatible_state(conn)
    for o in state_obj["orders"]:
        if str(o["id"]) == bid:
            return o
    return {"id": bid, "name": name}


def patch_booking_db(conn: sqlite3.Connection, booking_id: str, patch: dict, expected_version: int | None = None, actor_id: str | None = None) -> tuple[str, dict | None]:
    ts = now_ts()
    with conn:
        row = conn.execute("SELECT * FROM bookings WHERE id = ? OR legacy_id = ?", (booking_id, booking_id)).fetchone()
        if not row:
            return "not_found", None
        bid = row["id"]
        if expected_version is not None and int(row["version"]) != int(expected_version):
            return "conflict", {"id": bid, "currentVersion": row["version"]}

        new_name = str(patch["name"]).strip() if "name" in patch and str(patch["name"]).strip() else row["name"]
        new_phone = str(patch["phone"]).strip() if "phone" in patch else row["phone"]
        new_notes = str(patch["notes"]) if "notes" in patch else row["notes"]
        new_status = str(patch["status"]) if "status" in patch and str(patch["status"]).strip() else row["status"]
        new_pkg = str(patch["packageName"]) if "packageName" in patch else row["package_name"]
        new_pkg_notes = str(patch["packageNotes"]) if "packageNotes" in patch else row["package_notes"]
        if "packagePrice" in patch:
            new_paise = int(round(float(patch["packagePrice"] or 0) * 100))
        else:
            new_paise = int(row["package_price_paise"])
        new_blocked = (1 if patch["blocked"] else 0) if "blocked" in patch else int(row["blocked"])
        new_synced = (1 if patch["syncedToRadicale"] else 0) if "syncedToRadicale" in patch else int(row["synced_to_radicale"])
        new_date = str(patch["date"]) if "date" in patch else row["date"]
        new_ver = int(row["version"]) + 1

        if "events" in patch and isinstance(patch["events"], list):
            conn.execute("DELETE FROM booking_events WHERE booking_id = ?", (bid,))
            for idx, ev in enumerate(patch["events"]):
                if not isinstance(ev, dict):
                    continue
                ev_paise = int(round(float(ev.get("price") or 0) * 100))
                conn.execute(
                    """INSERT INTO booking_events (id, booking_id, event_index, date, time, location, package_name, price_paise, extra_json)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, '{}')""",
                    (f"{bid}-ev-{idx}", bid, idx, str(ev.get("date") or ""), str(ev.get("time") or ""), str(ev.get("location") or ""), str(ev.get("packageName") or ""), ev_paise),
                )
            if patch["events"] and isinstance(patch["events"][0], dict) and patch["events"][0].get("date"):
                new_date = str(patch["events"][0]["date"])

        conn.execute(
            """UPDATE bookings
               SET name = ?, phone = ?, notes = ?, status = ?, date = ?,
                   package_name = ?, package_notes = ?, package_price_paise = ?,
                   blocked = ?, synced_to_radicale = ?, version = ?, updated_at = ?
               WHERE id = ?""",
            (new_name, new_phone, new_notes, new_status, new_date, new_pkg, new_pkg_notes, new_paise, new_blocked, new_synced, new_ver, ts, bid),
        )
        _write_audit_log(conn, actor_id, "patch", "booking", bid, {"fields": sorted(list(patch.keys()))})

    state_obj = export_v2_compatible_state(conn)
    for o in state_obj["orders"]:
        if str(o["id"]) == str(bid) or str(o["id"]) == str(booking_id):
            return "ok", o
    return "ok", {"id": bid, "version": new_ver}


def delete_booking_db(conn: sqlite3.Connection, booking_id: str, actor_id: str | None = None) -> str:
    with conn:
        row = conn.execute("SELECT id FROM bookings WHERE id = ? OR legacy_id = ?", (booking_id, booking_id)).fetchone()
        if not row:
            return "not_found"
        bid = row["id"]
        conn.execute("DELETE FROM bookings WHERE id = ?", (bid,))
        _write_audit_log(conn, actor_id, "delete", "booking", bid, {})
    return "deleted"


def add_booking_payment_db(conn: sqlite3.Connection, booking_id: str, payload: dict, actor_id: str | None = None) -> tuple[str, dict | None]:
    ts = now_ts()
    party = str(payload.get("party") or "").strip()
    amount = float(payload.get("amount") or 0)
    if not party or amount <= 0:
        raise ValueError("Valid party name and positive amount are required")
    mode = str(payload.get("mode") or "UPI").strip() or "UPI"
    pay_date = str(payload.get("date") or time.strftime("%Y-%m-%d"))
    amount_paise = int(round(amount * 100))
    pid = str(payload.get("id") or int(time.time() * 1000))

    with conn:
        row = conn.execute("SELECT id FROM bookings WHERE id = ? OR legacy_id = ?", (booking_id, booking_id)).fetchone()
        if not row:
            return "not_found", None
        bid = row["id"]
        conn.execute(
            """INSERT INTO payments (id, booking_id, party, amount_paise, mode, date, extra_json, created_at)
               VALUES (?, ?, ?, ?, ?, ?, '{}', ?)""",
            (pid, bid, party, amount_paise, mode, pay_date, ts),
        )
        _write_audit_log(conn, actor_id, "create", "payment", pid, {"bookingId": bid, "amountPaise": amount_paise})
    return "created", {"id": pid, "bookingId": bid, "party": party, "amount": round(amount_paise / 100.0, 2), "mode": mode, "date": pay_date}


def patch_payment_db(conn: sqlite3.Connection, payment_id: str, patch: dict, actor_id: str | None = None) -> tuple[str, dict | None]:
    with conn:
        row = conn.execute("SELECT * FROM payments WHERE id = ?", (payment_id,)).fetchone()
        if not row:
            return "not_found", None
        new_party = str(patch["party"]).strip() if "party" in patch and str(patch["party"]).strip() else row["party"]
        new_mode = str(patch["mode"]).strip() if "mode" in patch and str(patch["mode"]).strip() else row["mode"]
        new_date = str(patch["date"]).strip() if "date" in patch else row["date"]
        if "amount" in patch:
            amt = float(patch["amount"] or 0)
            if amt <= 0:
                raise ValueError("Payment amount must be positive")
            new_paise = int(round(amt * 100))
        else:
            new_paise = int(row["amount_paise"])
        conn.execute(
            "UPDATE payments SET party = ?, amount_paise = ?, mode = ?, date = ? WHERE id = ?",
            (new_party, new_paise, new_mode, new_date, payment_id),
        )
        _write_audit_log(conn, actor_id, "patch", "payment", payment_id, {"amountPaise": new_paise})
        updated = conn.execute("SELECT * FROM payments WHERE id = ?", (payment_id,)).fetchone()
        return "ok", {
            "id": updated["id"],
            "bookingId": updated["booking_id"],
            "party": updated["party"],
            "amount": round(updated["amount_paise"] / 100.0, 2),
            "mode": updated["mode"],
            "date": updated["date"],
        }


def delete_payment_db(conn: sqlite3.Connection, payment_id: str, actor_id: str | None = None) -> str:
    with conn:
        cur = conn.execute("DELETE FROM payments WHERE id = ?", (payment_id,))
        if cur.rowcount == 0:
            return "not_found"
        _write_audit_log(conn, actor_id, "delete", "payment", payment_id, {})
    return "deleted"


def list_inventory_db(conn: sqlite3.Connection) -> dict:
    groups = [g["name"] for g in conn.execute("SELECT name FROM inventory_groups ORDER BY sort_order ASC").fetchall()]
    items = [
        {
            "id": i["id"],
            "group": i["group_name"],
            "name": i["name"],
            "qty": i["qty"],
            "minQty": i["min_qty"],
            "expiryDate": i["expiry_date"],
        }
        for i in conn.execute("SELECT * FROM inventory_items ORDER BY updated_at ASC").fetchall()
    ]
    return {"groups": groups, "items": items}


def create_inventory_item_db(conn: sqlite3.Connection, payload: dict, actor_id: str | None = None) -> dict:
    ts = now_ts()
    name = str(payload.get("name") or "").strip()
    if not name:
        raise ValueError("Inventory item name is required")
    group_name = str(payload.get("group") or payload.get("group_name") or "General").strip() or "General"
    qty = int(payload.get("qty") or 0)
    min_qty = int(payload.get("minQty") if payload.get("minQty") is not None else payload.get("min_qty", 1))
    expiry = str(payload.get("expiryDate") or payload.get("expiry_date") or "")
    iid = str(payload.get("id") or f"inv-{int(time.time() * 1000)}")

    with conn:
        conn.execute(
            "INSERT INTO inventory_groups (id, name, sort_order) VALUES (?, ?, 99) ON CONFLICT(name) DO NOTHING",
            (f"grp-{hashlib.sha256(group_name.encode()).hexdigest()[:8]}", group_name),
        )
        conn.execute(
            """INSERT INTO inventory_items (id, group_name, name, qty, min_qty, expiry_date, extra_json, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, '{}', ?)""",
            (iid, group_name, name, qty, min_qty, expiry, ts),
        )
        _write_audit_log(conn, actor_id, "create", "inventory_item", iid, {"name": name, "qty": qty})
    return {"id": iid, "group": group_name, "name": name, "qty": qty, "minQty": min_qty, "expiryDate": expiry}


def patch_inventory_item_db(conn: sqlite3.Connection, item_id: str, patch: dict, actor_id: str | None = None) -> tuple[str, dict | None]:
    ts = now_ts()
    with conn:
        row = conn.execute("SELECT * FROM inventory_items WHERE id = ?", (item_id,)).fetchone()
        if not row:
            return "not_found", None
        new_group = str(patch["group"]).strip() if "group" in patch and str(patch["group"]).strip() else row["group_name"]
        new_name = str(patch["name"]).strip() if "name" in patch and str(patch["name"]).strip() else row["name"]
        new_qty = int(patch["qty"]) if "qty" in patch else int(row["qty"])
        new_min = int(patch["minQty"]) if "minQty" in patch else int(row["min_qty"])
        new_exp = str(patch["expiryDate"]) if "expiryDate" in patch else row["expiry_date"]
        conn.execute(
            """UPDATE inventory_items
               SET group_name = ?, name = ?, qty = ?, min_qty = ?, expiry_date = ?, updated_at = ?
               WHERE id = ?""",
            (new_group, new_name, new_qty, new_min, new_exp, ts, item_id),
        )
        _write_audit_log(conn, actor_id, "patch", "inventory_item", item_id, {"qty": new_qty})
        return "ok", {"id": item_id, "group": new_group, "name": new_name, "qty": new_qty, "minQty": new_min, "expiryDate": new_exp}


def delete_inventory_item_db(conn: sqlite3.Connection, item_id: str, actor_id: str | None = None) -> str:
    with conn:
        cur = conn.execute("DELETE FROM inventory_items WHERE id = ?", (item_id,))
        if cur.rowcount == 0:
            return "not_found"
        _write_audit_log(conn, actor_id, "delete", "inventory_item", item_id, {})
    return "deleted"
