#!/usr/bin/env python
"""Print every rating on file, each with what Radar showed when it was made.

    python scripts/feedback_export.py             plain text
    python scripts/feedback_export.py --json      the same as JSON, one list
    python scripts/feedback_export.py --db PATH   another database

The ratings are the owner's own, made on the Jobs role pane (Placed right,
Placed wrong), and the implied ones that Mark applied and Dismiss leave
(role_ratings.py). Each is printed with the role's title, company and place,
whether it was implied, and its snapshot: the tier, the four gates with their
states and reasons, card or full description, the scorer prompt version and
the CV version.

A role with no rating is not listed, and nothing here counts one. No rating
means unknown, never right.

Read only. The database is opened with mode=ro, so nothing in it is created,
migrated or written, and the script can run beside the inbox. SQLite may leave
its own -wal and -shm files beside a database that no other program has open,
as it does for every read-only page the dashboard draws. It makes no model
call and touches no network. Oldest entry first.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import radar_common as rc
import role_ratings as rr

TIER_WORDS = {"top": "Top prospects", "question": "One question away",
              "reading": "Reading", "filtered": "Filtered"}
BASIS_WORDS = {rc.SCORE_BASIS_CARD: "the card", rc.SCORE_BASIS_SPEC: "the full description"}
GATE_NAMES = (("sector", "Sector"), ("cv", "CV match"), ("location", "Location"),
              ("rate", "Rate"))
ACTION_WORDS = {rr.APPLIED: "Mark applied", rr.DISMISSED: "Dismiss"}


def open_read_only(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{Path(db_path).as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def when(iso) -> str:
    """A stored moment as a person reads it, 30 Nov 2026 18:04 UTC."""
    try:
        moment = datetime.strptime(str(iso)[:19], "%Y-%m-%dT%H:%M:%S")
    except (TypeError, ValueError):
        return str(iso or "")
    return f"{moment.day} {moment:%b %Y %H:%M} UTC"


def record(entry: dict) -> dict:
    """One entry as the export gives it, the same in text and in JSON."""
    return {
        "id": entry["id"],
        "rated_at": entry["rated_at"],
        "role": {"id": entry["opportunity_id"], "title": entry.get("title"),
                 "company": entry.get("company"), "place": entry.get("location")},
        "implied": entry["implied"],
        "action": entry["action"],
        "undone_at": entry.get("undone_at"),
        "verdict": entry.get("verdict"),
        "wrong": entry["wrong"],
        "belongs": entry.get("belongs"),
        "words": entry.get("note"),
        "snapshot": rr.snapshot_of(entry),
    }


def text_of(rec: dict) -> str:
    """One entry as plain text, a labelled line for each thing it holds."""
    role = rec["role"]
    lines = [f"Rating {rec['id']}, {when(rec['rated_at'])}"]

    def put(label: str, value) -> None:
        if value not in (None, "", []):
            lines.append(f"  {label:<11}{value}")

    named = ", ".join(str(part) for part in (role["title"] or "Untitled role",
                                              role["company"], role["place"]) if part)
    put("Role", f"{named} (role {role['id']})")
    if rec["implied"]:
        said = f"yes, by {ACTION_WORDS.get(rec['action'], rec['action'])}"
        if rec["undone_at"]:
            said += f", undone {when(rec['undone_at'])}"
        put("Implied", said)
    else:
        put("Implied", "no")
        put("Rating", rr.VERDICT_WORDS.get(rec["verdict"], rec["verdict"]))
        put("Wrong", ", ".join(rr.WRONG_WORDS.get(w, w) for w in rec["wrong"]))
        put("Belongs", rr.BELONGS_WORDS.get(rec["belongs"], rec["belongs"]))
    if rec["words"]:
        first, *rest = str(rec["words"]).split("\n")
        put("Words", first)
        lines.extend(" " * 13 + line for line in rest)
    snap = rec["snapshot"]
    tier = TIER_WORDS.get(snap["tier"], snap["tier"]) if snap["tier"] else "Not scored"
    basis = BASIS_WORDS.get(snap["score_basis"])
    put("Shown", tier + (f", scored on {basis}" if basis else ""))
    put("Filtered", snap["filter_reason"])
    gates = snap["gates"] if isinstance(snap["gates"], dict) else {}
    for key, name in GATE_NAMES:
        gate = gates.get(key)
        if not isinstance(gate, dict):
            continue
        said = str(gate.get("word") or gate.get("state") or "")
        if gate.get("figure") is not None:
            said += f", {gate['figure']}%"
        reason = str(gate.get("reason") or "").strip()
        put(name, said + (f". {reason}" if reason else ""))
    put("Prompt", snap["prompt_version"])
    put("CV", snap["cv_version"])
    put("Score of", snap["scored_at"])
    return "\n".join(lines)


def export(conn) -> list:
    """Every entry on file as records, oldest first."""
    return [record(entry) for entry in rr.entries(conn)]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", help="database path, the live one by default")
    ap.add_argument("--json", action="store_true", help="print JSON, not text")
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    db_path = Path(args.db).resolve() if args.db else rc.DB_PATH
    if not db_path.exists():
        print(f"No database at {db_path}.", file=sys.stderr)
        return 1
    conn = open_read_only(db_path)
    try:
        records = export(conn)
    finally:
        conn.close()
    if args.json:
        print(json.dumps(records, ensure_ascii=False, indent=2))
        return 0
    if not records:
        print("No ratings on file.")
        return 0
    own = sum(1 for r in records if not r["implied"])
    print(f"{len(records)} {'entry' if len(records) == 1 else 'entries'} on file, "
          f"{own} your own and {len(records) - own} implied.")
    for rec in records:
        print()
        print(text_of(rec))
    return 0


if __name__ == "__main__":
    sys.exit(main())
