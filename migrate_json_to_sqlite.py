import argparse
import json
import os
import sys

from db import export_v2_compatible_state, get_conn, import_v2_dataset_transactional, init_db


def main() -> None:
    parser = argparse.ArgumentParser(description="Safely migrate Zuzu Beauty Studio JSON dataset to SQLite.")
    parser.add_argument("--json", dest="json_path", default="/data/zuzu_dataset.json", help="Source JSON file path")
    parser.add_argument("--db", dest="db_path", default="/data/zuzu_studio.db", help="Target SQLite DB path")
    parser.add_argument("--backup-dir", dest="backup_dir", default="/data/backups", help="Backup folder path")
    args = parser.parse_args()

    if not os.path.exists(args.json_path):
        print(f"No JSON source file found at {args.json_path}; initializing empty SQLite schema only.")
        conn = get_conn(args.db_path)
        init_db(conn)
        conn.close()
        return

    with open(args.json_path, "r", encoding="utf-8") as f:
        raw_data = json.load(f)

    if not isinstance(raw_data, dict) or not isinstance(raw_data.get("orders"), list):
        print("Validation failed: dataset must contain an 'orders' list.", file=sys.stderr)
        sys.exit(1)

    conn = get_conn(args.db_path)
    init_db(conn)
    summary = import_v2_dataset_transactional(conn, raw_data, backup_dir=args.backup_dir)
    exported = export_v2_compatible_state(conn)
    conn.close()

    print(f"Migration complete. Bookings in SQLite: {summary['bookings_in_db']} (source: {len(raw_data['orders'])}), "
          f"Total payments (paise): {summary['total_payments_paise']}, Exported orders: {len(exported['orders'])}.")


if __name__ == "__main__":
    main()
