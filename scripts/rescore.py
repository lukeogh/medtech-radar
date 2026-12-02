#!/usr/bin/env python
"""Re-score the rows the scorer previously failed on.

An opportunity whose scoring came back unparseable is stored with a null
combined score, and an unparseable signal with a null relevance. Both land in
the digest's Needs review section and on the dashboard rather than
disappearing. This script clears that list. It re-scores every null row in
place and reports what it managed.

  python scripts/rescore.py
  python scripts/rescore.py --mock --db test/test_radar.sqlite

Rescoring never pushes to ntfy. A freshly scored signal simply appears in the
next digest like any other. Flags mirror the rest of the pipeline, --mock
forces RADAR_MOCK and the deterministic test mocks, --db isolates tests,
--quiet suppresses the stdout JSON.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import radar_common
import score_item as scoring
import check_signals


# A score made against the role's full description. Nothing here makes one,
# and nothing here replaces one: every pass below scores the advert card.
NOT_SPEC_SQL = ("COALESCE(score_basis, '') <> '"
                + radar_common.SCORE_BASIS_SPEC + "'")


def _now_spec(conn, opportunity_id) -> bool:
    return conn.execute("SELECT 1 FROM opportunities WHERE id = ? AND NOT "
                        + NOT_SPEC_SQL, (opportunity_id,)).fetchone() is not None


# A reply the model has been paid for is never thrown away because the
# database is busy. Another writer (an inbox run holds the write lock for a
# whole email, model calls and all) can hold the lock past the connection's
# five seconds; the reply is then held, and its write tried again after a
# pause, BUSY_TRIES times in all. One that still cannot be written is counted
# as not stored, said so, and the run goes on to the next role.
BUSY_TRIES = 3
BUSY_PAUSE = 10.0      # seconds between tries


def _is_busy(err: Exception) -> bool:
    words = str(err).lower()
    return "locked" in words or "busy" in words


def _rescore_rows(conn, config, usage_total, rows,
                  progress=None, tally: dict | None = None) -> tuple[int, int]:
    """Score each row's advert card again, one commit a row. progress, when
    given, is called after each row with (done, failed, left alone, row id,
    what happened): rescored, failed, left or unstored. tally, when given, is
    filled as the run goes with left and unstored, the paid replies that could
    not be written because the database stayed busy (BUSY_TRIES). Returns
    (rescored, failed)."""
    if tally is None:
        tally = {}
    tally.setdefault("left", 0)
    tally.setdefault("unstored", 0)
    if not rows:
        return 0, 0
    left = 0

    def told(what, oid):
        tally["left"] = left
        if progress is not None:
            progress(fixed, failed, left, oid, what)
    _, score_fn = scoring.get_mock_fns()
    system_blocks = scoring.build_scorer_system(config)
    cv_version = scoring.get_cv_version(config)
    thresholds = radar_common.read_score_thresholds(config)
    fixed = failed = 0
    for row in rows:
        # A role applied for while this pass was running keeps the score it
        # was applied with, and no tokens are spent on it.
        if radar_common.role_is_applied(conn, row["id"]):
            left += 1
            told("left", row["id"])
            continue
        opp = {
            "company": row["company"] or "",
            "title": row["title"] or "",
            "location": row["location"] or "",
            "salary_rate": row["salary_rate"] or "",
            "source_url": row["source_url"] or "",
            # The stored pay columns ride along so the code gate judges
            # the figure against its floor, exactly as on first arrival.
            "pay_currency": row["pay_currency"], "pay_period": row["pay_period"],
            "pay_min": row["pay_min"], "pay_max": row["pay_max"],
            "rescore": True,
        }
        scored, usage, note = scoring.score_opportunity(
            opp, system_blocks, config, mock_fn=score_fn,
            thresholds=thresholds)
        radar_common.add_usage(usage_total, usage)
        # Phase three. A row is scored when it has a tier. Gating on
        # combined here marked every row failed and left tier null, so the
        # backlog never shrank and a live run would have looped for ever
        # spending money on the same hundred rows.
        #
        # A failed score, including a reply cut off at max_tokens, writes
        # nothing. The row keeps whatever score it had, no history row is
        # made and no record of a score is stamped on it. The log says why.
        if scored is None or scored.get("tier") is None:
            failed += 1
            held = any(row[c] is not None for c in (
                "cv_match", "want_match", "combined", "tier", "one_line_why"))
            print(f"rescore: id {row['id']} was not rescored, "
                  f"{note or 'no tier came back'}. "
                  + ("Its previous score is kept." if held
                     else "It still has no score."), file=sys.stderr)
            told("failed", row["id"])
            continue
        gate_cols = ("gate_sector", "gate_sector_note", "gate_cv", "gate_cv_note",
                     "gate_location", "gate_location_note", "location_stated",
                     "gate_rate", "gate_rate_note", "tier", "failed_gates", "question_text",
                     "filter_reason", "rate_stated", "rate_value", "rate_basis",
                     "ir35", "location_class", "engagement_type", "engagement_note",
                     "rate_band")
        # A role's first score that passes Sector and CV match waits for its
        # advert to be read, as a new role's does in the inbox. A re-score of
        # a role scored before is not queued: roles already stored are read
        # only through scripts/read_first.py.
        import auto_read
        queued = (auto_read.queued_state(scored, row["source_url"])
                  if row["tier"] is None else None)
        # How the new score was made, stored beside it.
        record_cols = ("score_basis", "prompt_version", "score_model", "scored_at")
        outcome = None
        for attempt in range(max(1, BUSY_TRIES)):
            try:
                # Applied for while the model was answering. The write lock
                # first, then look again, so that nothing can be applied for
                # between this look and the commit below. The role keeps the
                # score it was applied with, and nothing is written or kept
                # for it. The same look keeps a score made on the full
                # description in the meantime, by a Prepare application
                # click, from being replaced by this card score.
                radar_common.begin_write(conn)
                if (radar_common.role_is_applied(conn, row["id"])
                        or _now_spec(conn, row["id"])):
                    conn.rollback()
                    outcome = "left"
                    break
                # The score being replaced goes to the history first, in the
                # same transaction, then the new one is written and recorded.
                radar_common.archive_score(conn, row["id"], "rescore")
                # The reasons go with the new score, their quotes held to the
                # card it was made on, so the reasons of the score it replaces
                # never stay.
                conn.execute(
                    "UPDATE opportunities SET cv_match = ?, one_line_why = ?,"
                    " red_flags = ?, suggested_action = ?, act_by = ?, thread_type = ?,"
                    " notes = NULL, cv_version = ?, score_reasons = ?, "
                    + ", ".join(f"{c} = ?" for c in gate_cols + record_cols)
                    + " WHERE id = ?",
                    (scored["cv_match"], scored["one_line_why"],
                     json.dumps(scored["red_flags"]), scored["suggested_action"],
                     scored["act_by"], scored["thread_type"], cv_version,
                     scored.get("score_reasons"))
                    + tuple(scored.get(c) for c in gate_cols + record_cols)
                    + (row["id"],))
                if queued:
                    conn.execute("UPDATE opportunities SET auto_read = ?"
                                 " WHERE id = ? AND auto_read IS NULL AND "
                                 + radar_common.NOT_APPLIED_SQL, (queued, row["id"]))
                radar_common.record_score(conn, row["id"], "rescore")
                # Commit per row. Python's sqlite3 opens an implicit write
                # transaction at the first UPDATE, and holding it across the
                # next live model call would starve every other writer past
                # the busy timeout. One row, one commit, the lock is held for
                # microseconds.
                conn.commit()
                outcome = "rescored"
                break
            except sqlite3.OperationalError as err:
                if not _is_busy(err):
                    raise
                try:
                    conn.rollback()
                except sqlite3.Error:
                    pass
                if attempt + 1 < BUSY_TRIES:
                    # The reply is held, paid for, and tried again.
                    time.sleep(BUSY_PAUSE)
        if outcome == "left":
            left += 1
            told("left", row["id"])
        elif outcome == "rescored":
            fixed += 1
            told("rescored", row["id"])
        else:
            tally["unstored"] += 1
            print(f"rescore: id {row['id']} was scored but not stored, the "
                  f"database stayed busy over {BUSY_TRIES} tries. Its previous "
                  "score is kept.", file=sys.stderr)
            told("unstored", row["id"])
    return fixed, failed


def rescore_opportunities(conn, config, usage_total) -> tuple[int, int]:
    # A role added by hand is scored on its pasted advert when Luke says so,
    # never on a card here (hand_roles).
    # Acknowledged rows are dismissed, re-scoring them would spend tokens
    # on something a human already waved past.
    # Phase three. An unscored row is one with no tier, not one with no
    # combined, because combined is history now and nothing new writes it.
    rows = conn.execute(
        "SELECT * FROM opportunities WHERE tier IS NULL"
        " AND acknowledged_at IS NULL AND added_at IS NULL"
        " AND closed_at IS NULL AND dismissed_at IS NULL"
        " AND expired_at IS NULL AND " + radar_common.NOT_APPLIED_SQL
        # A Freelance alert has no tier and is never scored.
        + " AND " + radar_common.NOT_LANE_SQL
    ).fetchall()
    return _rescore_rows(conn, config, usage_total, rows)


def regate_backlog(conn, config, usage_total, cap: int, dry_run: bool = False):
    """Re-score the back catalogue against the four gates.

    The whole point of phase three is that the additive score guaranteed its
    own bar could never be cleared, so every row scored under it needs
    judging again. Capped per run like every other model call here, and it
    refuses to touch a row a human already acknowledged.

    dry_run scores nothing and writes nothing. It reports what would change,
    which is the review gate the spec asks for, because 211 rows of the
    stronger model is a real bill and a tiering change nobody has eyeballed
    is a bad thing to spend it on.
    """
    rows = conn.execute(
        "SELECT * FROM opportunities WHERE tier IS NULL"
        " AND acknowledged_at IS NULL AND added_at IS NULL"
        " AND closed_at IS NULL AND dismissed_at IS NULL AND expired_at IS NULL"
        " AND " + radar_common.NOT_APPLIED_SQL + " AND " + radar_common.NOT_LANE_SQL +
        " ORDER BY id LIMIT ?", (cap,)).fetchall()
    remaining = conn.execute(
        "SELECT COUNT(*) FROM opportunities WHERE tier IS NULL"
        " AND acknowledged_at IS NULL AND added_at IS NULL"
        " AND closed_at IS NULL AND dismissed_at IS NULL"
        " AND expired_at IS NULL AND " + radar_common.NOT_APPLIED_SQL
        + " AND " + radar_common.NOT_LANE_SQL
    ).fetchone()[0] - len(rows)
    if dry_run:
        return {"examined": len(rows), "rescored": 0, "failed": 0,
                "remaining": max(0, remaining + len(rows)), "dry_run": True,
                "would_examine": [dict(r) for r in rows]}
    fixed, failed = _rescore_rows(conn, config, usage_total, rows)
    return {"examined": len(rows), "rescored": fixed, "failed": failed,
            "remaining": max(0, remaining), "dry_run": False}


def rescore_stale_cv(conn, config, usage_total, cap: int) -> tuple[int, int, int]:
    """Re-score scored rows whose stamp predates the active CV.

    The stretch goal from the 29 July brief. Unacknowledged rows only,
    capped per run, so a CV change never triggers an unbounded spend. The
    caller confirms before invoking, and the cap plus the runs-table
    logging are the cost guardrails.

    A role scored against its full description is left alone, neither picked
    nor counted, because this pass scores the advert card and would quietly
    swap a full description's score for a card's.
    """
    current = scoring.get_cv_version(config)
    rows = conn.execute(
        "SELECT * FROM opportunities WHERE combined IS NOT NULL"
        " AND acknowledged_at IS NULL"
        " AND closed_at IS NULL AND dismissed_at IS NULL AND expired_at IS NULL"
        " AND " + radar_common.NOT_APPLIED_SQL + " AND " + NOT_SPEC_SQL +
        " AND " + radar_common.NOT_LANE_SQL +
        " AND COALESCE(cv_version, '') <> ?"
        " ORDER BY combined DESC LIMIT ?", (current, cap)).fetchall()
    remaining = conn.execute(
        "SELECT COUNT(*) FROM opportunities WHERE combined IS NOT NULL"
        " AND acknowledged_at IS NULL AND COALESCE(cv_version, '') <> ?"
        " AND closed_at IS NULL AND dismissed_at IS NULL AND expired_at IS NULL"
        " AND " + radar_common.NOT_APPLIED_SQL + " AND " + NOT_SPEC_SQL
        + " AND " + radar_common.NOT_LANE_SQL,
        (current,)).fetchone()[0] - len(rows)
    fixed, failed = _rescore_rows(conn, config, usage_total, rows)
    return fixed, failed, max(0, remaining)


# The CV page's Rescore affected. Which open roles a change on that page
# reaches, and the ones it leaves out and why. Unlike --stale-cv there is no
# cap of 25 a press: the page states the count and the cost first and the
# owner confirms that count, and the run reaches every one of them.
AFFECTED_SCOPES = ("stale", "open")

_OPEN_SCORED = ("tier IS NOT NULL"
                " AND closed_at IS NULL AND dismissed_at IS NULL"
                " AND expired_at IS NULL")


def ids_hash(ids) -> str:
    """Which roles a confirm was shown, as 16 hex characters: the same set of
    ids gives the same hash in any order, and another set of the same size
    does not."""
    return hashlib.sha256(",".join(str(int(i)) for i in sorted(ids))
                          .encode("ascii")).hexdigest()[:16]


def affected(conn, config, scope: str) -> dict:
    """The rows one Rescore affected run would score, and the rows left out.

    scope stale: open roles scored on another CV than the active one, which is
    what a master change leaves behind. scope open: every open role, which is
    what a location or sector change asks about, since the scorer judged those
    gates and nothing stored says how it would judge them now. Either way an
    acknowledged role, a role applied for (any advert on its chain) and a role
    scored on its full description are left out: the first was waved past,
    the second keeps the score it was applied with, and the third would have
    its full description's score swapped for a card's. Returns {"ids",
    "spec", "applied", "acknowledged", "cv_version"}, the three counts being
    roles that the scope would otherwise reach.
    """
    if scope not in AFFECTED_SCOPES:
        raise ValueError(f"scope must be one of {', '.join(AFFECTED_SCOPES)}")
    current = scoring.get_cv_version(config)
    # A Freelance alert is not a role, whatever a row moved into the lane
    # still holds of an old score. The Settings page asks on a read-only
    # connection, which may open a database from before the lane's columns.
    reach = _OPEN_SCORED + " AND " + radar_common.not_lane_sql(conn)
    args: tuple = ()
    if scope == "stale":
        reach += " AND COALESCE(cv_version, '') <> ?"
        args = (current,)

    def count(extra):
        return conn.execute("SELECT COUNT(*) FROM opportunities WHERE "
                            + reach + " AND " + extra, args).fetchone()[0]

    ids = [r[0] for r in conn.execute(
        "SELECT id FROM opportunities WHERE " + reach
        + " AND acknowledged_at IS NULL AND " + radar_common.NOT_APPLIED_SQL
        + " AND " + NOT_SPEC_SQL + " ORDER BY id", args)]
    return {"ids": ids, "ids_hash": ids_hash(ids), "cv_version": current,
            "applied": count(radar_common.APPLIED_SQL),
            "spec": count("NOT " + NOT_SPEC_SQL + " AND " + radar_common.NOT_APPLIED_SQL),
            "acknowledged": count("acknowledged_at IS NOT NULL AND " + NOT_SPEC_SQL
                                  + " AND " + radar_common.NOT_APPLIED_SQL)}


def _log_run_held(conn, **kwargs) -> bool:
    """log_run, tried again after a pause while the database is busy, as a
    row's score is. True when the row was written."""
    for attempt in range(max(1, BUSY_TRIES)):
        try:
            radar_common.log_run(conn, "rescore", **kwargs)
            return True
        except sqlite3.OperationalError as err:
            if not _is_busy(err):
                raise
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
            if attempt + 1 < BUSY_TRIES:
                time.sleep(BUSY_PAUSE)
    print("rescore: the run's row in runs could not be written, the database "
          "stayed busy. Its tokens are not in the week's cost.", file=sys.stderr)
    return False


def rescore_affected(conn, config, usage_total, scope: str, expect: int,
                     progress=None, confirmed_hash: str | None = None,
                     tally: dict | None = None) -> dict:
    """One confirmed run over every row affected() names for the scope.

    expect is the count the owner was shown and confirmed, and confirmed_hash
    the ids_hash of the roles that count was of. If more rows are affected now
    than that, or (with a hash) any other set of rows, nothing is scored and
    the new count comes back, so a confirm never pays for more than it said or
    for roles it did not name. Each row is scored and stored as --stale-cv
    stores one, history and all. A paid reply the database is too busy to take
    is held and tried again, then counted as not stored (_rescore_rows). The
    run is one row in runs with its tokens, written however the run ends, so
    what was paid for is always in the week's cost.
    """
    found = affected(conn, config, scope)
    ids = found["ids"]
    if len(ids) > expect:
        return {"ok": False, "outcome": "count_changed", "count": len(ids),
                "note": f"{len(ids)} roles are affected now, more than the "
                        f"{expect} you confirmed, so nothing was rescored."}
    if confirmed_hash is not None and confirmed_hash != found["ids_hash"]:
        return {"ok": False, "outcome": "set_changed", "count": len(ids),
                "note": f"The roles affected have changed since you confirmed: "
                        f"{len(ids)} now, not the same {expect} you were shown, "
                        "so nothing was rescored."}
    rows = [conn.execute("SELECT * FROM opportunities WHERE id = ?", (oid,)).fetchone()
            for oid in ids]
    rows = [r for r in rows if r is not None]
    tiers = {r["id"]: r["tier"] for r in rows}
    tally = {} if tally is None else tally
    fixed = failed = 0
    done = {"fixed": 0, "failed": 0}

    def counted(f, fl, lft, oid, what):
        done.update(fixed=f, failed=fl)
        if progress is not None:
            progress(f, fl, lft, oid, what)
    mode = "mock" if radar_common.mock_mode_active() else "live"
    stopped = None
    try:
        fixed, failed = _rescore_rows(conn, config, usage_total, rows, counted, tally)
    except BaseException as err:
        stopped = err
        fixed, failed = done["fixed"], done["failed"]
        try:
            conn.rollback()
        except sqlite3.Error:
            pass
        raise
    finally:
        unstored = tally.get("unstored", 0)
        # Whatever happened, the tokens spent so far are recorded.
        _log_run_held(conn, mode=mode, items_in=len(rows), items_new=fixed,
                      model=config.get("claude_model_score"), usage=usage_total,
                      note=(f"CV page, rescore {scope}, {fixed} of {len(rows)}"
                            + (f", {unstored} scored but not stored, the database busy"
                               if unstored else "")
                            + (f", stopped: {type(stopped).__name__}" if stopped else "")),
                      outcome=("failed" if stopped else "partial" if unstored else None))
    after = {oid: tier for oid, tier in conn.execute(
        "SELECT id, tier FROM opportunities WHERE id IN (%s)"
        % ",".join("?" * len(ids)), ids)} if ids else {}
    rank = {"filtered": 0, "reading": 1, "question": 2, "top": 3}
    rose = sum(1 for oid, was in tiers.items()
               if rank.get(after.get(oid), -1) > rank.get(was, -1))
    fell = sum(1 for oid, was in tiers.items()
               if rank.get(after.get(oid), -1) < rank.get(was, -1))
    unstored = tally.get("unstored", 0)
    return {"ok": True, "outcome": "done", "scope": scope, "count": len(rows),
            "rescored": fixed, "failed": failed, "unstored": unstored,
            "left": len(rows) - fixed - failed - unstored, "rose": rose, "fell": fell,
            "mode": mode, "cv_version": found["cv_version"]}


def rescore_signals(conn, config, usage_total) -> tuple[int, int]:
    rows = conn.execute(
        "SELECT * FROM signals WHERE relevance IS NULL"
        " AND acknowledged_at IS NULL").fetchall()
    if not rows:
        return 0, 0
    mock_fn = None
    if radar_common.mock_mode_active():
        test_dir = str(radar_common.REPO_ROOT / "test")
        if test_dir not in sys.path:
            sys.path.insert(0, test_dir)
        import mocks_signals
        mock_fn = mocks_signals.mock_signal_scorer
    rubric = check_signals.RUBRIC_PATH.read_text(encoding="utf-8")
    system_blocks = [{"type": "text", "text": rubric,
                      "cache_control": {"type": "ephemeral"}}]
    fixed = failed = 0
    for row in rows:
        item = {
            "source_id": row["source_id"] or "rescore",
            "source_name": "rescore pass",
            "url": row["source_url"] or "",
            "headline": row["headline"] or "",
            "date": None,
            "text": row["summary"] or "",
        }
        parsed, usage = check_signals.score_item(item, system_blocks, config,
                                                 mock_fn)
        radar_common.add_usage(usage_total, usage)
        if parsed is None:
            failed += 1
            continue
        try:
            relevance = max(0, min(100, int(parsed.get("relevance", 0))))
        except (TypeError, ValueError):
            failed += 1
            continue
        company = str(parsed.get("company") or row["company"] or "Unknown company").strip()
        if radar_common.is_placeholder_company(company):
            company = "Unknown company"
        company_id = radar_common.resolve_company(conn, company)
        conn.execute(
            "UPDATE signals SET company = ?, headline = ?, relevance = ?,"
            " why = ?, playbook_step = ?, company_id = ?, story_type = ?,"
            " card_summary = ?, event_key = NULL WHERE id = ?",
            (company,
             radar_common.clean_headline(parsed.get("headline") or row["headline"] or ""),
             relevance,
             radar_common.sanitise_free_text(
                 str(parsed.get("why") or "").strip()),
             radar_common.sanitise_free_text(
                 str(parsed.get("playbook_step") or "").strip()),
             company_id, radar_common.clean_story_type(parsed.get("type")),
             radar_common.clean_card_summary(parsed.get("card_summary")),
             row["id"]))
        # The Insights page groups reports by event; a row scored late joins
        # its event now, by the same rule as a row scored on arrival.
        radar_common.assign_event_key(conn, row["id"])
        fixed += 1
    conn.commit()
    return fixed, failed


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(
        description="Re-score rows with null scores, in place.")
    parser.add_argument("--regate", action="store_true",
                        help="re-score the back catalogue against the four gates")
    parser.add_argument("--dry-run", action="store_true",
                        help="with --regate, report what would change and spend nothing")
    parser.add_argument("--stale-cv", action="store_true",
                        help="instead re-score scored rows whose stamp "
                             "predates the active CV, capped")
    def positive_cap(value: str) -> int:
        cap = int(value)
        if cap < 1:
            # SQLite reads a negative LIMIT as no limit at all, which
            # would turn the cost cap inside out.
            raise argparse.ArgumentTypeError("--cap must be at least 1")
        return cap

    parser.add_argument("--cap", type=positive_cap, default=25,
                        help="most rows per --stale-cv run, default 25")
    parser.add_argument("--mock", action="store_true",
                        help="force RADAR_MOCK, deterministic offline mocks")
    parser.add_argument("--quiet", action="store_true", help="no stdout JSON")
    parser.add_argument("--db", help="database path override for tests")
    args = parser.parse_args(argv)

    if args.mock:
        os.environ["RADAR_MOCK"] = "1"
    radar_common.load_env()
    config = radar_common.load_config()
    conn = radar_common.get_db(Path(args.db).resolve() if args.db else None)

    usage_total: dict = {}
    mode = "mock" if radar_common.mock_mode_active() else "live"

    if args.regate:
        res = regate_backlog(conn, config, usage_total, args.cap, args.dry_run)
        if res["dry_run"]:
            # Nothing scored, nothing written, nothing logged to runs. A dry
            # run that left a trace would be a run.
            rows = res.pop("would_examine")
            conn.close()
            if not args.quiet:
                print(json.dumps({**res, "sample": [
                    {"id": r["id"], "company": r["company"], "title": r["title"],
                     "old_combined": r["combined"], "old_cv": r["cv_match"],
                     "salary_rate": r["salary_rate"], "location": r["location"]}
                    for r in rows[:5]]}))
            return 0
        radar_common.log_run(conn, "rescore", mode=mode,
                             items_in=res["examined"], items_new=res["rescored"],
                             model=config.get("claude_model_score"),
                             usage=usage_total,
                             note=f"regate, {res['remaining']} still ungated")
        conn.close()
        if not args.quiet:
            print(json.dumps({**res, "prompt_version": radar_common.prompt_version()}))
        return 0

    if args.stale_cv:
        fixed, failed, remaining = rescore_stale_cv(conn, config, usage_total,
                                                    args.cap)
        radar_common.log_run(conn, "rescore", mode=mode,
                             items_in=fixed + failed, items_new=fixed,
                             model=config.get("claude_model_score"),
                             usage=usage_total,
                             note=f"stale-cv pass, {remaining} still stale")
        conn.close()
        if not args.quiet:
            print(json.dumps({"stale_rescored": fixed,
                              "still_failing": failed,
                              "remaining_stale": remaining,
                              "cv_version": scoring.get_cv_version(config),
                              "prompt_version": radar_common.prompt_version()}))
        return 0

    opp_fixed, opp_failed = rescore_opportunities(conn, config, usage_total)
    sig_fixed, sig_failed = rescore_signals(conn, config, usage_total)
    still = opp_failed + sig_failed

    radar_common.log_run(conn, "rescore", mode=mode,
                         items_in=opp_fixed + sig_fixed + still,
                         items_new=opp_fixed + sig_fixed,
                         model=config.get("claude_model_score"),
                         usage=usage_total,
                         note=f"{still} still failing" if still else "clear")
    conn.close()

    if not args.quiet:
        print(json.dumps({"opportunities_rescored": opp_fixed,
                          "signals_rescored": sig_fixed,
                          "still_failing": still,
                          "prompt_version": radar_common.prompt_version()}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
