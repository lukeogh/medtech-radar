#!/usr/bin/env python
"""The automatic read (read the advert first, owner's brief of 30 Nov).

A new role whose alert card passes Sector and CV match has its advert read by
itself: the inbox marks it waiting as it stores it (queued_state), and once
the email is stored this runs Prepare application's own step for each role
waiting, through the very code path the button uses
(prepare_application.prepare): one anonymous fetch of the public LinkedIn job
page when no description is stored, then one score of the description.

Owner's approval covers these roles and nothing wider. No search, no crawling,
no login, no other LinkedIn page. Roles the card puts in Reading or Filtered
are never queued, and neither is a role whose link is not a LinkedIn job page,
or a role already stored when this arrived: scripts/read_first.py reads those
only when told to.

- Once per role. A role is taken once, marked trying as it is taken, then
  read, failed or skipped, and never taken again. A description already
  stored is never fetched again (prepare_application).
- Spaced like the page checker: a fetch waits until 8 to 12 seconds
  (check_jobs.SPACING_SECONDS) have passed since the last automatic fetch,
  whichever inbox run made it. One reader works at a time (a lease in meta).
- A daily cap, auto_read_daily_cap in the preferences file, 50 by default.
  When it is reached the rest stay waiting for the next run, and the run
  record says so.
- A fetch that fails is logged, the role is failed and left not read yet, and
  the button still works for it. Nothing is tried again in a loop. A 429 or a
  network that is down stops the run, and the roles behind it wait.
- Under RADAR_MOCK no network call and no API call: the scorer is the mock,
  and a role that would need a fetch waits unless a test has put a fake
  fetch in place.

  python scripts/auto_read.py            run what is waiting, as the inbox does
  python scripts/auto_read.py --db PATH  against another database
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import radar_common as rc  # noqa: E402
import check_jobs  # noqa: E402

WAITING, TRYING, READ, FAILED, SKIPPED = "waiting", "trying", "read", "failed", "skipped"
LEASE_KEY = "auto_read_lease"
LAST_FETCH_KEY = "auto_read_last_fetch"
LEASE_SECONDS = 900              # a reader holds the lease this long, renewed per role
NOTE_MAX = 300

OPEN_SQL = ("acknowledged_at IS NULL AND closed_at IS NULL AND dismissed_at IS NULL"
            " AND expired_at IS NULL")


def queued_state(scored: dict | None, source_url: str | None) -> str | None:
    """waiting for a role just scored on its card that passed Sector and CV
    match and whose advert is a LinkedIn job page, else None. A card that
    passes both is One question away, the advert not read yet."""
    if not scored or scored.get("score_basis") != rc.SCORE_BASIS_CARD:
        return None
    if scored.get("gate_sector") != 1 or scored.get("gate_cv") != 1:
        return None
    if scored.get("tier") != "question":
        return None
    return WAITING if check_jobs.job_view_id(source_url or "") else None


def _now() -> str:
    return rc.now_iso()


def _day_start(now: str) -> str:
    return now[:10] + "T00:00:00Z"


def reads_today(conn, now: str | None = None) -> int:
    """How many roles the reader has taken today (UTC), read or failed."""
    now = now or _now()
    return conn.execute(
        "SELECT COUNT(*) FROM opportunities WHERE auto_read_at >= ?"
        " AND auto_read IN (?, ?, ?)", (_day_start(now), TRYING, READ, FAILED)).fetchone()[0]


def waiting_rows(conn) -> list[dict]:
    """The open, not applied roles waiting, oldest first."""
    return [dict(r) for r in conn.execute(
        "SELECT id, title, company, source_url, description_text, first_seen"
        " FROM opportunities WHERE auto_read = ? AND " + OPEN_SQL
        + " AND " + rc.NOT_APPLIED_SQL + " ORDER BY first_seen, id", (WAITING,))]


def listed_rows(conn, ids: list[int]) -> list[dict]:
    """The open, not applied roles of an explicit list, in its order, that the
    reader has never taken (scripts/read_first.py --read)."""
    out = []
    for item_id in ids:
        row = conn.execute(
            "SELECT id, title, company, source_url, description_text, first_seen"
            " FROM opportunities WHERE id = ? AND (auto_read IS NULL OR auto_read = ?)"
            " AND " + OPEN_SQL + " AND " + rc.NOT_APPLIED_SQL, (item_id, WAITING)).fetchone()
        if row is not None:
            out.append(dict(row))
    return out


def _real_fetch() -> bool:
    fn = check_jobs.fetch_job_page
    return (getattr(fn, "__module__", "") == "check_jobs"
            and getattr(fn, "__name__", "") == "fetch_job_page")


# ------------------------------------------------------------- the lease

def _parse(iso: str | None):
    try:
        return datetime.strptime(str(iso), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def _later(seconds: float) -> str:
    moment = datetime.now(timezone.utc).timestamp() + seconds
    return datetime.fromtimestamp(moment, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def take_lease(conn, owner: str) -> bool:
    """Take or renew the one reader's lease. False when another reader holds
    one that has not run out."""
    rc.begin_write(conn)
    held = conn.execute("SELECT value FROM meta WHERE key = ?", (LEASE_KEY,)).fetchone()
    if held:
        who, _sep, until = str(held["value"]).partition(" ")
        ends = _parse(until)
        if who != owner and ends is not None and ends > datetime.now(timezone.utc):
            conn.rollback()
            return False
    conn.execute("INSERT INTO meta (key, value) VALUES (?, ?)"
                 " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                 (LEASE_KEY, f"{owner} {_later(LEASE_SECONDS)}"))
    conn.commit()
    return True


def release_lease(conn, owner: str) -> None:
    try:
        rc.begin_write(conn)
        conn.execute("DELETE FROM meta WHERE key = ? AND value LIKE ?",
                     (LEASE_KEY, owner + " %"))
        conn.commit()
    except Exception:  # noqa: BLE001  a lease runs out by itself
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass


def _space(conn, sleep) -> None:
    """Wait until the gap the page checker keeps has passed since the last
    automatic fetch, whichever run made it. The time is kept to the
    millisecond, so the gap is never cut short by a rounded second."""
    held = conn.execute("SELECT value FROM meta WHERE key = ?", (LAST_FETCH_KEY,)).fetchone()
    try:
        last = float(held["value"]) if held else None
    except (TypeError, ValueError):
        last = None
    if last is None:
        return
    gap = random.uniform(*check_jobs.SPACING_SECONDS)
    since = time.time() - last
    if gap - since > 0:
        sleep(gap - since)


def _fetched(conn) -> None:
    rc.begin_write(conn)
    conn.execute("INSERT INTO meta (key, value) VALUES (?, ?)"
                 " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                 (LAST_FETCH_KEY, f"{time.time():.3f}"))
    conn.commit()


# ------------------------------------------------------------ one role

def _said(result: dict) -> str:
    notices = result.get("notices") or []
    text = " ".join(str(n.get("text") or "") for n in notices).strip()
    return text[:NOTE_MAX]


def outcome_of(result: dict) -> tuple[str, str | None, bool]:
    """(state, why, stop) for what one prepare() call did. stop is True for a
    429 and for a network that is down, which stop the run."""
    if not result.get("ok"):
        return SKIPPED, "the role is no longer on file", False
    outcome = result.get("outcome")
    said = _said(result)
    if outcome in ("scored", "reused"):
        return READ, None, False
    if outcome in ("applied", "not_open"):
        return SKIPPED, said or outcome, False
    if outcome == "busy":
        return WAITING, None, False
    stop = "429" in said or "could not reach LinkedIn" in said
    return FAILED, said or str(outcome or "nothing came back"), stop


def _mark(conn, item_id: int, state: str, why: str | None) -> None:
    rc.begin_write(conn)
    if state == WAITING:
        conn.execute("UPDATE opportunities SET auto_read = ?, auto_read_at = NULL,"
                     " auto_read_note = NULL WHERE id = ?", (WAITING, item_id))
    else:
        conn.execute("UPDATE opportunities SET auto_read = ?, auto_read_note = ?"
                     " WHERE id = ?", (state, why, item_id))
    conn.commit()


def _claim(conn, item_id: int) -> bool:
    """Take a role, once: one waiting, or one never queued on the script's
    list. A role already taken is never taken again."""
    rc.begin_write(conn)
    cur = conn.execute("UPDATE opportunities SET auto_read = ?, auto_read_at = ?"
                       " WHERE id = ? AND (auto_read = ? OR auto_read IS NULL) AND "
                       + rc.NOT_APPLIED_SQL, (TRYING, _now(), item_id, WAITING))
    conn.commit()
    return bool(cur.rowcount)


def _log(line: str) -> None:
    try:
        print(f"auto_read: {line}", file=sys.stderr, flush=True)
    except (OSError, ValueError):
        pass


# ------------------------------------------------------------- the run

def run(db_path: Path | None = None, config: dict | None = None,
        sleep=None, prepare=None, ids: list[int] | None = None,
        workflow: str = "autoread") -> dict:
    """Read what is waiting, within the day's cap. See the module note.

    ids is an explicit list of roles to read in its order, in place of those
    waiting, which only scripts/read_first.py --read gives; prepare is the
    step each role goes through, prepare_application.prepare unless given.

    Returns {"waiting", "taken", "read", "failed", "skipped", "left", "cap",
    "today", "stopped", "notes": [...], "items": [...]}. Never raises for a
    role: whatever one role does is its outcome, and the run goes on.
    """
    import prepare_application
    prepare = prepare or prepare_application.prepare
    config = config or rc.load_config()
    sleep = sleep or (lambda seconds: None if rc.mock_mode_active() else time.sleep(seconds))
    cap = rc.read_read_prefs(config)["auto_read_daily_cap"]
    out = {"waiting": 0, "taken": 0, "read": 0, "failed": 0, "skipped": 0,
           "left": 0, "cap": cap, "today": 0, "stopped": None, "notes": [],
           "items": []}
    conn = rc.get_db(db_path)
    owner = f"{os.getpid()}-{random.randrange(1 << 30)}"
    try:
        rows = waiting_rows(conn) if ids is None else listed_rows(conn, ids)
        out["waiting"] = len(rows)
        if not rows:
            return out
        if not take_lease(conn, owner):
            out["left"] = len(rows)
            out["notes"].append("another automatic read is working, the rest wait")
            return out
        try:
            for index, row in enumerate(rows):
                today = reads_today(conn)
                out["today"] = today
                if today >= cap:
                    out["left"] += len(rows) - index
                    note = (f"the day's cap of {cap} automatic reads was reached, "
                            f"{len(rows) - index} left waiting for the next run")
                    out["notes"].append(note)
                    out["stopped"] = "cap"
                    _log(note)
                    break
                needs_fetch = not (row.get("description_text") or "").strip()
                if needs_fetch and rc.mock_mode_active() and _real_fetch():
                    out["left"] += 1
                    continue
                if not _claim(conn, row["id"]):
                    continue
                take_lease(conn, owner)
                out["taken"] += 1
                if needs_fetch:
                    _space(conn, sleep)
                try:
                    result = prepare(row["id"], db_path, config)
                    if result.get("outcome") == "score_held":
                        # Paid for and parked in this process because the
                        # database was busy: one more call stores it free.
                        result = prepare(row["id"], db_path, config)
                except Exception as err:  # noqa: BLE001  one role never stops the rest
                    result = {"ok": True, "outcome": "score_failed", "notices": [
                        {"text": f"the read raised {type(err).__name__}"}]}
                if result.get("fetched"):
                    _fetched(conn)
                state, why, stop = outcome_of(result)
                if state == FAILED and result.get("outcome") == "score_held":
                    why = "the score was paid for but the database stayed busy"
                _mark(conn, row["id"], state, why)
                out[state if state in (READ, FAILED, SKIPPED) else "left"] += 1
                out["items"].append({"id": row["id"], "state": state, "why": why,
                                     "fetched": bool(result.get("fetched")),
                                     "tier_move": result.get("tier_move")})
                if state == FAILED:
                    _log(f"id {row['id']} not read: {why}")
                if stop:
                    out["left"] += len(rows) - index - 1
                    out["stopped"] = "429" if "429" in (why or "") else "network"
                    out["notes"].append(f"stopped after id {row['id']}: {why}")
                    break
        finally:
            release_lease(conn, owner)
        _record(conn, out, workflow)
        return out
    finally:
        conn.close()


def _record(conn, out: dict, workflow: str = "autoread") -> None:
    """One row in runs for a run that took a role or met the cap."""
    if not out["taken"] and not out["stopped"]:
        return
    bits = [f"{out['read']} read", f"{out['failed']} failed"]
    if out["skipped"]:
        bits.append(f"{out['skipped']} skipped")
    if out["left"]:
        bits.append(f"{out['left']} waiting")
    bits.append(f"cap {out['cap']}, {out['today'] + out['taken']} today")
    failed = [f"id {i['id']}: {i['why']}" for i in out["items"] if i["state"] == FAILED]
    note = ", ".join(bits) + (". " + " ".join(out["notes"]) if out["notes"] else "")
    if failed:
        note += ". " + ". ".join(failed)
    if rc.read_fell_back():
        note += ". A read-first line is missing or unreadable, its default used"
    try:
        rc.log_run(conn, workflow,
                   mode="mock" if rc.mock_mode_active() else "live",
                   items_in=out["taken"], items_new=out["read"], note=note[:1000],
                   outcome="partial" if out["failed"] or out["stopped"] in ("429", "network")
                   else "ok")
    except Exception as err:  # noqa: BLE001  a log line never costs a read
        _log(f"the run record was not written ({type(err).__name__})")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", metavar="PATH", help="alternate database path")
    args = ap.parse_args(argv)
    rc.load_env()
    result = run(Path(args.db).resolve() if args.db else None)
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
