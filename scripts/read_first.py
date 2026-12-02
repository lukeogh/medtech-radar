#!/usr/bin/env python
"""Roles already on file, under read the advert first (owner's brief, 30 Nov).

A dry run unless told otherwise. The dry run opens the database read only and
writes nothing, not even the new columns, and prints:

- reset: what the free re-sort would do. Every open role scored on its card
  alone, with no full description stored or with one stored that was never
  scored, has its stored Location and Rate verdicts cleared to not read yet,
  and every open role is re-tiered by the rules of 30 Nov (regate_rates): no
  role whose advert has not been read stays in Top prospects. No model call.
- would_read: the open roles the automatic read would take, the card passing
  Sector and CV match, no description stored and a LinkedIn job page to read,
  with a count and the cost at about 3 cents a role.
- judge_again: the open roles with a full description stored whose Location
  and Rate need judging again under the new rules, a description stored and
  never scored, or scored before the rules kept the working pattern, with a
  count and the cost at about 3 cents a role (no fetch: the description is on
  file). Those passing Sector and CV are counted apart, because only they can
  move to Top prospects.

  python scripts/read_first.py            dry run, read only, nothing written
  python scripts/read_first.py --write    the reset and the re-sort, free
  python scripts/read_first.py --read     read would_read, then judge_again
                                          for the roles passing Sector and CV,
                                          within the day's cap and spaced like
                                          the page checker (auto_read), paid
  --db PATH                               another database

--write and --read may go together, the reset first. Under RADAR_MOCK no
network call and no API call is made. Roles marked applied are left alone.
Roles added by hand are never fetched or read here; the re-sort judges them
again in code with every other open role, as Save and re-sort does.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import radar_common as rc  # noqa: E402
import advert_rules  # noqa: E402
import check_jobs  # noqa: E402
import regate_rates  # noqa: E402

COST_CENTS = 3           # about one full read, a fetch and one score (prepare_page.COST)
SAMPLE = 50              # rows listed under each heading

OPEN_SQL = ("closed_at IS NULL AND dismissed_at IS NULL AND expired_at IS NULL"
            " AND acknowledged_at IS NULL")


def open_read_only(db_path: Path) -> sqlite3.Connection:
    """The database, read only, as the pages open it. Nothing is written,
    the columns this change adds included."""
    conn = sqlite3.connect(f"file:{Path(db_path).as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _cost(count: int) -> str:
    return f"about ${count * COST_CENTS / 100:,.2f}, at about {COST_CENTS} cents a role"


def _brief(row: dict) -> dict:
    return {"id": row["id"], "title": row.get("title"), "company": row.get("company"),
            "tier": row.get("tier"), "first_seen": row.get("first_seen")}


def _open_rows(conn) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT * FROM opportunities WHERE tier IS NOT NULL AND " + OPEN_SQL
        + " AND added_at IS NULL AND " + rc.NOT_APPLIED_SQL
        + " AND " + rc.not_lane_sql(conn)
        + " ORDER BY first_seen DESC, id DESC")]


def _has_description(row: dict) -> bool:
    return bool((row.get("description_text") or "").strip())


def _card_passes(row: dict) -> bool:
    return row.get("gate_sector") == 1 and row.get("gate_cv") == 1


def would_read(rows: list[dict]) -> list[dict]:
    """Open roles the automatic read would take: scored on the card, passing
    Sector and CV match, no description stored, a LinkedIn job page to read,
    and never taken by the reader."""
    return [r for r in rows if not rc.advert_read(r) and _card_passes(r)
            and not _has_description(r) and r.get("auto_read") in (None, "waiting")
            and check_jobs.job_view_id(r.get("source_url") or "")]


def judge_again(rows: list[dict]) -> list[dict]:
    """Open roles with a full description stored whose Location and Rate are
    not judged under the rules of 30 Nov: never scored on the description, or
    scored before the working pattern was kept beside the score. Those never
    scored on it come first, because until they are no tier above One
    question away is open to them."""
    unread, older = [], []
    for r in rows:
        if not _has_description(r) or r.get("auto_read") not in (None, "waiting"):
            continue
        working = advert_rules.stored_working(r)
        if not rc.advert_read(r):
            unread.append(r)
        elif not isinstance((working or {}).get("work_pattern"), dict):
            older.append(r)
    return unread + older


def plan(conn, config: dict, floors: dict, thresholds: dict) -> dict:
    """What the script would do, from a read of the database. No write."""
    rows = _open_rows(conn)
    reset = regate_rates.regate(conn, config, floors, write=False,
                                thresholds=thresholds, writer="read_first")
    unread = [r for r in rows if not rc.advert_read(r)]
    reading = would_read(rows)
    again = judge_again(rows)
    again_passing = [r for r in again if _card_passes(r)]
    prefs = rc.read_read_prefs(config)
    return {
        "not_read": {"open": len(unread),
                     "no_description": sum(1 for r in unread if not _has_description(r)),
                     "description_not_scored": sum(1 for r in unread if _has_description(r))},
        "reset": {key: reset[key] for key in (
            "open_rows", "rows_changed", "location_before", "location_after",
            "rate_before", "rate_after", "tiers_before", "tiers_after",
            "tier_moves", "tier_moves_total", "sample")},
        "would_read": {"count": len(reading), "cost": _cost(len(reading)),
                       "sample": [_brief(r) for r in reading[:SAMPLE]]},
        "judge_again": {"count": len(again), "passing_sector_and_cv": len(again_passing),
                        "cost": _cost(len(again)),
                        "cost_passing_sector_and_cv": _cost(len(again_passing)),
                        "sample": [_brief(r) for r in again[:SAMPLE]]},
        "auto_read_daily_cap": prefs["auto_read_daily_cap"],
        "london_office_days_max": prefs["london_office_days_max"],
        "floors": floors,
        "ids": {"would_read": [r["id"] for r in reading],
                "judge_again": [r["id"] for r in again_passing]},
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--write", action="store_true",
                    help="reset Location and Rate on roles not read and re-tier, free")
    ap.add_argument("--read", action="store_true",
                    help="read would_read and judge judge_again again, paid, within the cap")
    ap.add_argument("--db", metavar="PATH", help="alternate database path")
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    rc.load_env()
    config = rc.load_config()
    floors = rc.read_rate_floors(config)          # loud failure before anything else
    thresholds = rc.read_score_thresholds(config)
    db_path = Path(args.db).resolve() if args.db else rc.DB_PATH

    if not args.write and not args.read:
        conn = open_read_only(db_path)
        try:
            result = plan(conn, config, floors, thresholds)
        finally:
            conn.close()
        result["mode"] = "dry-run"
        result.pop("ids")
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0

    result: dict = {"mode": " and ".join(m for m, on in (("write", args.write),
                                                        ("read", args.read)) if on)}
    conn = rc.get_db(db_path)
    try:
        if args.write:
            done = regate_rates.regate(conn, config, floors, write=True,
                                       thresholds=thresholds, writer="read_first")
            result["reset"] = {key: done[key] for key in (
                "open_rows", "rows_changed", "history_rows_written",
                "location_after", "rate_after", "tiers_before", "tiers_after",
                "tier_moves", "tier_moves_total")}
        todo = plan(conn, config, floors, thresholds)["ids"]
    finally:
        conn.close()
    if args.read:
        import auto_read
        import prepare_application
        again = set(todo["judge_again"])

        def step(item_id, path, cfg, **kw):
            # A role read before the rules of 30 Nov is scored again on its
            # stored description; any other goes through the button's own step.
            return prepare_application.prepare(item_id, path, cfg,
                                               again=item_id in again, **kw)

        result["read"] = auto_read.run(db_path, config, prepare=step,
                                       ids=todo["would_read"] + todo["judge_again"],
                                       workflow="read_first")
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
