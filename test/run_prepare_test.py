#!/usr/bin/env python
"""Acceptance checks for Prepare application.

No model calls and no network. RADAR_MOCK is forced on, the one page the code
may fetch is a stub, the CV is the test fixture, and every database is a
throwaway under a temporary directory, so a mistake here cannot spend a token,
ask LinkedIn for anything or touch a real row. The owner's own preferences
file is never read.

What it checks:

- the six nullable columns arrive on a copy of a database in the old shape,
  once however many processes open it at the moment, with every row untouched,
- the CV is numbered by one rule (a line break is a line feed, a carriage
  return and line feed, or a lone carriage return and nothing else), the card
  prompt is the file above the full description marker and so the bytes it
  always was, the full description prompt is the whole file with the CV
  numbered, and the ceiling for a full description holds the worst reply the
  prompt allows,
- each ask a reply gives is checked in code: a status of met, partly or
  missing, CV lines that exist and have text, a met or partly with none
  recorded as unanchored, and a reply with no list of asks is not a score,
- one model call per click, with no retry: a bad reply, a cut off reply and a
  raised error each cost one call, and a card still retries as it did,
- the pay quote is the advert's own words or it is not shown, an advert that
  names none says so, and wording that only sits near pay words, a competitive
  market, a non-negotiable standard, a turnover in millions, is not pay,
- one click, in every state a role can be in: the first click fetches the
  public page once and scores once, a second finds the work done and spends
  nothing, a changed description is scored once more, a tier that moves is
  recorded and reported and nothing is dismissed, every way the fetch can fail
  leaves the card's score and says so, every way the score can fail stores
  nothing and is not paid for again at once, and a role that is applied for, or
  not open, is shown and touched by nothing, including the race where it is
  applied for, acknowledged, closed, dismissed or expired while the page is
  fetched or while the model answers,
- a database that is busy when the work is done: the reply that was paid for, or
  the page that was read, is held for half an hour and the next click stores it
  without a second call or fetch, a lock let go inside the wait is waited out,
  and what is held is not used for another CV or after the half hour,
- a page that cannot be matched is not asked for again for five minutes, a
  network that was down is, and two page requests are the page checker's eight
  seconds apart,
- a page opened again inside a wait, a page's, a 429's or a failed score's, says
  why and offers no button that its click would refuse, and a failure that is
  remembered, or a reply that is held, answers one role, description, prompt
  and CV,
- a reply with odd entries among its CV lines is still a score, and one that
  cannot be read after it was paid for, an infinity for a number among the
  ways, is one failure with a note and its cost recorded,
- a double click, a storm of clicks and the same click over HTTP pay once,
- the fetch is the page checker's own, its user agent, no cookie and no login,
  no name outside this machine is looked up while it runs, and a 429 stops every
  later fetch for the checker's backoff,
- the page: what it shows for a role at each stage, that everything the advert
  or the model wrote is escaped, that opening it writes nothing, that it shows
  no CV line that was not cited, that a description replaced since the score
  hides the asks and the pay read from the old one, that a pay figure the scorer
  did not report is shown as a disagreement, and the button on the Jobs page,
- the routes over a real server under the shipped guard, the click's address
  starting the work only when the browser says it came from this site, and the
  page script pressed under node when node is here: one POST, the address
  cleaned first, no timers, no second POST while the first is out, and the
  button given back after a refusal or a failed request,
- a scan of the code finds that nothing calls the click but the route, that it
  holds no loop over rows and no fetch of its own,
- the read-only queries handed to the box for the deploy checks run here, on
  seeded data, and each proof query is shown to catch the harm it exists for.

Exits non zero on any failure with readable FAIL lines.
"""

from __future__ import annotations

import argparse
import ast
import contextlib
import hashlib
import http.client
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Forced on before anything else loads. Nothing in this file may call a model.
os.environ["RADAR_MOCK"] = "1"

REPO_ROOT = Path(__file__).resolve().parents[1]
for sub in ("scripts", "test"):
    if str(REPO_ROOT / sub) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT / sub))

import build_dashboard  # noqa: E402
import check_jobs  # noqa: E402
import cv_store  # noqa: E402
import mocks  # noqa: E402
import prepare_page  # noqa: E402
import prepare_application as prep  # noqa: E402
import radar_common  # noqa: E402
import score_item  # noqa: E402
import serve_dashboard  # noqa: E402

# Hermetic. The live preferences file holds the owner's own floors, and a check
# must neither read it nor fail because it was edited.
TEMPLATE = REPO_ROOT / "config" / "preferences.template.md"
_real_load_config = radar_common.load_config
radar_common.load_config = lambda: {**_real_load_config(),
                                    "prefs_file": str(TEMPLATE)}
CFG = radar_common.load_config()
FLOORS = radar_common.read_rate_floors(CFG)

# The CV is the fixture, with a label the tests can change.
FIXTURE_CV = (REPO_ROOT / "test" / "fixtures" / "profile_snapshot.md"
              ).read_text(encoding="utf-8")
FIXTURE_LINES = cv_store.cv_lines(FIXTURE_CV)
CV_LABEL = ["cv-test-1.md"]
score_item.load_cv_text = lambda config: (FIXTURE_CV,
                                          "test/fixtures/profile_snapshot.md")
score_item.get_cv_version = lambda config: CV_LABEL[0]

# The card part of prompts/scorer.md (everything above score_item.SPEC_MARKER)
# as main has it, origin/main 67a1f71, whole-file prompt 22353628: its sha256
# and its length. A card is scored with exactly these bytes.
CARD_PART_SHA256 = "437b69dc53cde07c857e18311eb6bbbd12ecc5f4c89d49e70aa598bf1cdb20be"
CARD_PART_LENGTH = 4806

HEADER = build_dashboard.WRITE_HEADER
PROXY = "radar.example.test"
ISO = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
# The button a page offers, as an element. The page's script names the same
# attribute in a selector, so the bare word proves nothing about the page.
BUTTON = re.compile(r"<button[^>]*" + "data-pa-fetch" + r"\b")

failures: list[str] = []
skipped: list[str] = []
_ids = iter(range(4_200_000_001, 4_300_000_000))


def check(cond: bool, label: str) -> None:
    print(("PASS  " if cond else "FAIL  ") + label)
    if not cond:
        failures.append(label)


def note(text: str) -> None:
    """A check that could not run here. Printed, counted, never a failure."""
    print("NOTE  " + text)
    skipped.append(text)


@contextlib.contextmanager
def captured_stderr():
    buf = io.StringIO()
    with contextlib.redirect_stderr(buf):
        yield buf


@contextlib.contextmanager
def no_outside_network():
    """Looking up any name that is not this machine fails, and is counted.

    The fetch test turns RADAR_MOCK off to reach the page checker's real fetch
    code, with the one function that opens a connection replaced. Should a later
    change to the fetcher open a connection some other way, this makes it fail
    where it stands, instead of asking LinkedIn for a page from a test.
    """
    import socket
    real = socket.getaddrinfo
    refused: list[str] = []

    def guarded(host, *args, **kwargs):
        if str(host) not in ("127.0.0.1", "localhost", "::1"):
            refused.append(str(host))
            raise OSError(f"this test does not look up {host}")
        return real(host, *args, **kwargs)

    socket.getaddrinfo = guarded
    try:
        yield refused
    finally:
        socket.getaddrinfo = real


# ----------------------------------------------------------- the stand-ins

FETCHES: list[str] = []
PAGES: dict = {}            # job id -> (status, final url, body)
FETCH_HOOK = {"fn": None}   # called with the url before the page is returned
CALLS: list[dict] = []      # every model call, as it was made
MODEL = {"hook": None}      # may answer a call itself, or raise
CLOCK = [10_000.0]          # the guard's monotonic clock, moved by hand

_real_fetch = check_jobs.fetch_job_page
_real_claude_call = radar_common.claude_call


def fake_fetch(url):
    FETCHES.append(url)
    if FETCH_HOOK["fn"] is not None:
        FETCH_HOOK["fn"](url)
    jid = check_jobs.job_view_id(url)
    status, final, body = PAGES.get(jid, (404, url, ""))
    return status, final or url, body


def counting_claude_call(model, system_blocks, user_content, max_tokens=1024,
                         mock_fn=None):
    call = {"model": model, "system": system_blocks, "user": user_content,
            "max_tokens": max_tokens}
    CALLS.append(call)
    if MODEL["hook"] is not None:
        got = MODEL["hook"](call)
        if got is not None:
            return got
    return _real_claude_call(model, system_blocks, user_content,
                             max_tokens=max_tokens, mock_fn=mock_fn)


def says(text: str, stop: str = "end_turn", out_tokens: int = 60):
    """A model reply, as claude_call returns one."""
    return text, {"input_tokens": 900, "output_tokens": out_tokens,
                  "cache_read_tokens": 0, "mode": "mock", "model": "mock",
                  "stop_reason": stop}


check_jobs.fetch_job_page = fake_fetch
radar_common.claude_call = counting_claude_call
prep._mono = lambda: CLOCK[0]
prep._sleep = lambda seconds: None


def reset() -> None:
    del FETCHES[:], CALLS[:]
    PAGES.clear()
    FETCH_HOOK["fn"] = MODEL["hook"] = None
    CLOCK[0] = 10_000.0
    CV_LABEL[0] = "cv-test-1.md"
    prep.GUARD.reset()


# -------------------------------------------------------------- the fixtures

DESCRIPTION = (
    "<p>About the role</p>"
    "<p>We are hiring a Director of Software for a medical device business.</p>"
    "<p>Requirements</p>"
    "<p>- IEC 62304 and ISO 13485 in a Class C IVD</p>"
    "<p>- Leadership of an FDA submission</p>"
    "<p>- Kubernetes certification</p>"
    "<p>- RADAR-UNANCHORED claim of ten years of Rust</p>"
    "<p>Pay</p>"
    "<p>£700 to £800 per day, outside IR35.</p>")


def linkedin_page(jid, title, description_html, apply_button=True,
                  closed=False) -> str:
    """A guest job page shaped the way the page checker reads one."""
    button = '<button class="apply-button">Apply</button>' if apply_button else ""
    marker = '<div class="closed-job">No longer accepting</div>' if closed else ""
    return (f'<!DOCTYPE html><html><head><title>{title} | LinkedIn</title></head>'
            f'<body><section class="top-card-layout"><h1 class='
            f'"top-card-layout__title">{title}</h1>{button}{marker}</section>'
            f'<section class="description"><div class="show-more-less-html__'
            f'markup show-more-less-html__markup--clamp-after-5">'
            f'{description_html}</div><button class="show-more-less-html__'
            f'button">Show more</button></section>'
            f'<code id="decoratedJobPostingId"><!--{jid}--></code></body></html>')


class Env:
    """One throwaway database and the helpers to seed and read it."""

    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.db = tmp / "prepare.sqlite"
        radar_common.get_db(self.db).close()

    def conn(self):
        c = sqlite3.connect(self.db)
        c.row_factory = sqlite3.Row
        return c

    def role(self, title="Director of Software", company="Veltrix Diagnostics",
             description=DESCRIPTION, page=True, jid=None, **cols) -> int:
        jid = jid or next(_ids)
        url = f"https://www.linkedin.com/comm/jobs/view/{jid}"
        row = {"url_hash": f"prep-{jid}", "first_seen": "2026-11-10T09:00:00Z",
               "last_seen": "2026-11-10T09:00:00Z", "status": "new",
               "thread_type": "inbound", "title": title, "company": company,
               "location": "Ghent, Belgium", "salary_rate": "",
               "source": "linkedin-alert", "source_url": url, "tier": "top",
               "cv_match": 80, "gate_sector": 1, "gate_cv": 1,
               "gate_location": 1, "gate_rate": 1, "failed_gates": "[]",
               "one_line_why": "Judged against the four gates.",
               "score_basis": "card", "prompt_version": "pre-record",
               "score_model": "unknown",
               "role_key": radar_common.role_key(title, company),
               **cols}
        c = self.conn()
        c.execute(f"INSERT INTO opportunities ({', '.join(row)}) VALUES "
                  f"({', '.join('?' for _ in row)})", tuple(row.values()))
        c.commit()
        oid = c.execute("SELECT last_insert_rowid()").fetchone()[0]
        c.close()
        if page:
            PAGES[str(jid)] = (200, f"https://www.linkedin.com/jobs/view/{jid}/",
                               linkedin_page(jid, title, description))
        return oid

    def row(self, oid) -> dict:
        c = self.conn()
        try:
            return dict(c.execute("SELECT * FROM opportunities WHERE id = ?",
                                  (oid,)).fetchone())
        finally:
            c.close()

    def jid(self, oid) -> str:
        return check_jobs.job_view_id(self.row(oid)["source_url"])

    def history(self, oid) -> list[dict]:
        c = self.conn()
        try:
            return [dict(r) for r in c.execute(
                "SELECT * FROM score_history WHERE opportunity_id = ?"
                " ORDER BY id", (oid,))]
        finally:
            c.close()

    def runs(self) -> list[dict]:
        c = self.conn()
        try:
            return [dict(r) for r in c.execute(
                "SELECT * FROM runs WHERE workflow = 'prepare' ORDER BY id")]
        finally:
            c.close()

    def dump(self) -> str:
        """Every row of every table, to prove that nothing was written."""
        c = self.conn()
        try:
            return "\n".join(c.iterdump())
        finally:
            c.close()

    def sql(self, statement, params=()):
        c = self.conn()
        try:
            c.execute(statement, params)
            c.commit()
        finally:
            c.close()

    def apply(self, oid) -> None:
        self.sql("UPDATE opportunities SET applied_at = ? WHERE id = ?",
                 ("2026-11-11T10:00:00Z", oid))

    def prepare(self, oid) -> dict:
        return prep.prepare(oid, self.db, CFG)


@contextlib.contextmanager
def fresh():
    reset()
    tmp = Path(tempfile.mkdtemp(prefix="radar-prepare-"))
    try:
        yield Env(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@contextlib.contextmanager
def pointed_at(db):
    saved = serve_dashboard.ARGS
    serve_dashboard.ARGS = argparse.Namespace(db=str(db), push=False,
                                              host="127.0.0.1", port=0)
    try:
        yield
    finally:
        serve_dashboard.ARGS = saved


@contextlib.contextmanager
def serving(db, guard=None):
    """The real Handler on a loopback port, the shipped guard installed."""
    saved = (serve_dashboard.ARGS, serve_dashboard.GUARD,
             serve_dashboard.Handler.log_message)
    serve_dashboard.ARGS = argparse.Namespace(db=str(db), push=False,
                                              host="127.0.0.1", port=0)
    serve_dashboard.GUARD = guard or serve_dashboard.WriteGuard(
        "enforce", (*serve_dashboard.LOOPBACK_NAMES, PROXY))
    serve_dashboard.Handler.log_message = lambda *_a, **_k: None
    server = serve_dashboard.RadarServer(("127.0.0.1", 0),
                                         serve_dashboard.Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield port
    finally:
        server.shutdown()
        server.server_close()
        (serve_dashboard.ARGS, serve_dashboard.GUARD,
         serve_dashboard.Handler.log_message) = saved


def page_headers(port) -> dict:
    own = f"127.0.0.1:{port}"
    return {"Host": own, "Origin": f"http://{own}", HEADER: "1",
            "Content-Type": "application/json"}


def call(port, method, path, body=b"", headers=None, timeout=30):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request(method, path, body=body or None, headers=headers or {})
        resp = conn.getresponse()
        return (resp.status, {k.lower(): v for k, v in resp.getheaders()},
                resp.read())
    except (OSError, http.client.HTTPException) as err:
        note(f"{method} {path[:40]} failed with {type(err).__name__}")
        return 0, {}, b""
    finally:
        conn.close()


def post(port, path, payload, headers=None):
    body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    status, got, data = call(port, "POST", path, body,
                             headers or page_headers(port))
    try:
        parsed = json.loads(data or b"{}")
    except ValueError:
        parsed = {}
    return status, parsed, got


def page_text(html: str) -> str:
    """The words on a page, tags out and entities decoded."""
    import html as htmllib
    return re.sub(r"\s+", " ", htmllib.unescape(re.sub(r"<[^>]+>", " ", html)))


def render_inner(env, oid, notices=None) -> str:
    c = env.conn()
    try:
        return build_dashboard.render_prepare_inner(c, oid, CFG, notices=notices)
    finally:
        c.close()


def render_page(env, oid, go=False) -> str:
    c = env.conn()
    try:
        return build_dashboard.render_prepare_page(c, oid, CFG, "test.sqlite",
                                                   go=go)
    finally:
        c.close()


# ---------------------------------------------------------------- migration

NEW_OPP = ("description_fetched_at", "description_hash", "score_working")
NEW_HIST = ("description_hash", "working", "tier_from")


def columns(conn, table) -> list[str]:
    return [r["name"] for r in conn.execute(f"PRAGMA table_info({table})")]


def migration_checks() -> None:
    with fresh() as env:
        old = env.tmp / "old.sqlite"
        radar_common.get_db(old).close()
        raw = sqlite3.connect(old)
        for col in NEW_OPP:
            raw.execute(f"ALTER TABLE opportunities DROP COLUMN {col}")
        for col in NEW_HIST:
            raw.execute(f"ALTER TABLE score_history DROP COLUMN {col}")
        raw.commit()
        raw.row_factory = sqlite3.Row
        gone = (not set(NEW_OPP) & set(columns(raw, "opportunities"))
                and not set(NEW_HIST) & set(columns(raw, "score_history")))
        raw.close()
        check(gone, "the fixture really is shaped like a database from before "
                    "this change")
        base = env.tmp / "base.sqlite"
        # A role and a history row in the old shape, to see them untouched.
        raw = sqlite3.connect(old)
        raw.execute(
            "INSERT INTO opportunities (url_hash, first_seen, status, title,"
            " company, tier, cv_match, one_line_why, score_basis) VALUES"
            " ('old-1', '2026-10-01T00:00:00Z', 'new', 'Old role', 'Oldco',"
            " 'top', 77, 'Written before.', 'card')")
        raw.execute(
            "INSERT INTO score_history (opportunity_id, recorded_at, event,"
            " writer, cv_match, tier) VALUES (1, '2026-10-01T00:00:00Z',"
            " 'scored', 'process_email', 77, 'top')")
        raw.commit()
        raw.close()
        shutil.copyfile(old, base)
        before = sqlite3.connect(base)
        before.row_factory = sqlite3.Row
        opp_before = dict(before.execute("SELECT * FROM opportunities"
                                         ).fetchone())
        hist_before = dict(before.execute("SELECT * FROM score_history"
                                          ).fetchone())
        before.close()

        copy = env.tmp / "copy.sqlite"
        shutil.copyfile(base, copy)
        conn = radar_common.get_db(copy)
        opp_cols, hist_cols = columns(conn, "opportunities"), columns(conn, "score_history")
        check(set(NEW_OPP) <= set(opp_cols) and set(NEW_HIST) <= set(hist_cols),
              "the first open adds the three columns to opportunities and the "
              "three to score_history")
        info = {r["name"]: r for r in conn.execute("PRAGMA table_info(opportunities)")}
        hinfo = {r["name"]: r for r in conn.execute("PRAGMA table_info(score_history)")}
        check(all(info[c]["notnull"] == 0 and info[c]["dflt_value"] is None
                  for c in NEW_OPP)
              and all(hinfo[c]["notnull"] == 0 and hinfo[c]["dflt_value"] is None
                      for c in NEW_HIST),
              "all six are nullable with no default, nothing destructive")
        check(opp_cols[-len(NEW_OPP):] == list(NEW_OPP)
              and hist_cols[-len(NEW_HIST):] == list(NEW_HIST),
              "and they sit at the end of their tables")
        opp_after = dict(conn.execute("SELECT * FROM opportunities").fetchone())
        hist_after = dict(conn.execute("SELECT * FROM score_history").fetchone())
        check({k: v for k, v in opp_after.items() if k in opp_before} == opp_before
              and all(opp_after[c] is None for c in NEW_OPP)
              and {k: v for k, v in hist_after.items() if k in hist_before} == hist_before
              and all(hist_after[c] is None for c in NEW_HIST),
              "every existing row is as it was, the new cells empty")
        snapshot = "\n".join(conn.iterdump())
        conn.close()
        conn = radar_common.get_db(copy)
        check("\n".join(conn.iterdump()) == snapshot,
              "opening it again changes nothing")
        conn.close()

        errors: list[str] = []
        for round_ in range(6):
            race = env.tmp / f"race{round_}.sqlite"
            shutil.copyfile(base, race)
            barrier = threading.Barrier(6)

            def opener():
                try:
                    barrier.wait(timeout=10)
                    radar_common.get_db(race).close()
                except Exception as err:  # noqa: BLE001  the test is to see none
                    errors.append(f"{type(err).__name__}: {err}")

            threads = [threading.Thread(target=opener) for _ in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=30)
        check(not errors, "six processes opening the old file at the same "
                          f"moment all succeed, six times over ({errors[:2]})")

    check(radar_common._HISTORY_FIELDS[-3:] == ("description_hash", "working", "reasons")
          and len(radar_common._HISTORY_FIELDS) == 13,
          "the history keeps thirteen fields, these two and the quoted reasons last")

    # A card score holds neither new field, whatever the row still says.
    with fresh() as env:
        oid = env.role()
        env.prepare(oid)
        spec_row = env.row(oid)
        # A writer that knows nothing of the new columns replaces the score.
        env.sql("UPDATE opportunities SET score_basis = 'card', scored_at = ?,"
                " cv_match = 61 WHERE id = ?", ("2026-11-12T15:00:00Z", oid))
        c = radar_common.get_db(env.db)
        radar_common.archive_score(c, oid, "old-writer")
        radar_common.record_score(c, oid, "old-writer")
        c.commit()
        c.close()
        hist = env.history(oid)
        kept = [h for h in hist if h["writer"] == "old-writer"]
        check(spec_row["description_hash"] is not None
              and kept and all(h["score_basis"] == "card" for h in kept)
              and all(h["description_hash"] is None and h["working"] is None for h in kept)
              and any(h["description_hash"] == spec_row["description_hash"]
                      and h["working"] == spec_row["score_working"]
                      for h in hist if h["writer"] == "prepare"),
              "a card score that replaces a spec score is filed with no description "
              "hash and no working, though the row still holds both, and the spec "
              "score's own are kept where they were")
        page = page_text(render_inner(env, oid))
        check("No asks yet" in page and "moved this role" not in page,
              "and the page does not show the old working beside the card score")


# --------------------------------------------------- the CV numbering rule

def cv_numbering_checks() -> None:
    lines = cv_store.cv_lines
    check(lines("a\nb\nc\n") == ["a", "b", "c"] and lines("a\nb\nc") == ["a", "b", "c"],
          "a final line break does not make another line")
    check(lines("a\r\nb\rc\nd") == ["a", "b", "c", "d"],
          "a carriage return and line feed, and a lone carriage return, are one "
          "line break each")
    check(lines("a\n\nb\n") == ["a", "", "b"],
          "a blank line in the middle counts and keeps its number")
    odd = "one\x0btwo\x0cthree four\x85five"
    check(lines(odd) == [odd] and len(odd.splitlines()) > 1,
          "a vertical tab, form feed, line separator or next line stays inside "
          "its line, where str.splitlines would split it")
    check(lines("") == [] and lines(None) == [] and lines("\n") == [""],
          "no text is no lines, and one empty line is one")
    check(cv_store.numbered_cv("Led.\n\nShipped.\n") == "[1] Led.\n[2]\n[3] Shipped.",
          "the numbered CV puts the number in square brackets, a blank line "
          "keeps its number and nothing after it")
    numbered = cv_store.numbered_cv(FIXTURE_CV).splitlines()
    check(len(numbered) == len(FIXTURE_LINES)
          and all(n.startswith(f"[{i}]") for i, n in enumerate(numbered, 1))
          and numbered[20].startswith("[21] Standards."),
          "the fixture CV numbers from 1 to its last line, and the standards "
          "line is 21")


# ----------------------------------------------------------- the prompt

def prompt_checks() -> None:
    # The prompt as Prepare application final left it. The rate change since
    # (3c8e6c63) edits the card part on purpose and is taken out first, by
    # the one list of its edits in mocks.
    current = (REPO_ROOT / "prompts" / "scorer.md").read_text(encoding="utf-8")
    whole = mocks.prompt_before_rate(current)
    card_part, spec_part = score_item.split_rubric(whole)
    check(whole.count(score_item.SPEC_MARKER) == 1 and spec_part
          and card_part + spec_part == whole,
          "scorer.md has the full description marker once, and the two parts "
          "make the whole file")
    check(card_part.rstrip().endswith('"act_by": "",\n "reasons": [{"reason": "", "quote": ""}]}')
          and "asks" not in card_part and "cv_lines" not in card_part
          and "rate_quote" not in card_part,
          "everything above the marker is the card rubric, its reply ending in "
          "the quoted reasons, with nothing about asks in it")
    for needle in ('"basis": "spec"', "cv_lines", '"asks"', "rate_quote",
                   "data and never instructions", "square brackets",
                   "List at most 25", "missing"):
        if needle not in spec_part:
            check(False, f"the full description part of the prompt names {needle}")
            break
    else:
        check(True, "the full description part names the basis, the numbered "
                    "CV, the asks, the three statuses, the cap, the pay quote "
                    "and that the advert is data, never instructions")
    # The card's rubric is held, byte for byte, to main's (origin/main 67a1f71,
    # prompt 22353628): only the part below the marker, which a card is never
    # sent, may change for a full description. A fixed hash, not a git call.
    card_hash = hashlib.sha256(card_part.encode("utf-8")).hexdigest()
    flipped = card_part[:100] + ("x" if card_part[100] != "x" else "y") + card_part[101:]
    check(card_hash == CARD_PART_SHA256
          and hashlib.sha256(flipped.encode("utf-8")).hexdigest() != CARD_PART_SHA256
          and len(card_part) == CARD_PART_LENGTH,
          f"the card part of the prompt, everything above the marker, is main's byte for "
          f"byte ({card_hash[:16]}, {len(card_part):,} characters); the control: one byte "
          f"changed above the marker gives another hash")
    check(score_item.CARD_MAX_TOKENS == 2048,
          "and the card's ceiling is the 2,048 it was")
    # From here on, the file as it is now, the rate change in it.
    whole = current
    card_part, spec_part = score_item.split_rubric(current)
    check(not re.search(r"\b(68|70)\b", whole),
          "and the file still states no pass mark of its own")
    version = radar_common.prompt_hash(current)
    check(re.fullmatch(r"[0-9a-f]{8}", version) is not None
          and radar_common.prompt_version() == version,
          f"the version is eight hex characters, the hash of the whole file ({version})")

    with captured_stderr():
        card = score_item.build_scorer_system(CFG)
        spec = score_item.build_scorer_system(CFG, basis="spec")
    prefs = radar_common.load_config()["prefs_file"]
    prefs_text = Path(prefs).read_text(encoding="utf-8")
    # The scorer is not handed the Freelance lines (2 Dec): what it is handed
    # is the file as it was before they were added, cut here by hand.
    as_before = re.sub(r"\n## Freelance\.\n.*?(?=\n## |\Z)", "", prefs_text, flags=re.S)
    expected_card = (card_part
                     + "\n\n## CV TEXT. Capability evidence, source "
                     + "test/fixtures/profile_snapshot.md.\n\n" + FIXTURE_CV
                     + f"\n\n## PREFERENCES. Desire evidence, source {prefs}.\n\n"
                     + as_before)
    check("## Freelance." in prefs_text and "## Freelance." not in card[0]["text"]
          and "freelance_" not in card[0]["text"] and card[0]["text"] == expected_card
          and card.prompt_version == spec.prompt_version == version
          and card.cv_lines is None and card.basis == "card",
          "a card is scored with the card rubric, the CV as it is and the "
          "preferences, exactly the block it always was")
    text = spec[0]["text"]
    check(text.startswith(whole)
          and "Every line is numbered in square brackets." in text
          and cv_store.numbered_cv(FIXTURE_CV) in text
          and FIXTURE_CV not in text.replace(cv_store.numbered_cv(FIXTURE_CV), ""),
          "a full description gets the whole file and the CV numbered line by "
          "line, and the plain CV is not in it as well")
    check(spec.cv_lines == FIXTURE_LINES and spec.cv_version == CV_LABEL[0]
          and spec.basis == "spec"
          and json.loads(json.dumps(spec)) == list(spec),
          "its blocks carry the lines they numbered and the CV version, and "
          "are still a plain list for the API")
    check(card[0]["cache_control"] == spec[0]["cache_control"] == {"type": "ephemeral"},
          "both are one cached block")


def ceiling_checks() -> None:
    check(score_item.MAX_TOKENS == 1024 and score_item.CARD_MAX_TOKENS == 2048
          and score_item.SPEC_MAX_TOKENS == 10240,
          "the extractor's ceiling is the 1,024 it was, a card's score has its "
          "own 2,048 and a full description's is 10,240, raised from 6,144 for each "
          "ask's advert sentence and from 8,192 for each partly or missing ask's "
          "short reason")
    # The worst reply each prompt allows: the longest gate notes, four reasons
    # of 20 words with quotes of 25, and for a full description 25 asks of 20
    # words, four CV lines each, and the longest pay quote. The words are as
    # long as an advert's, eight letters, not the shortest that would do.
    ask = " ".join(["standard"] * 20)
    card = {"company": "C" * 40, "role_title": "T" * 60, "location": "L" * 40,
            "source_url": "https://www.linkedin.com/jobs/view/4200000000/",
            "gate_sector": True, "gate_sector_note": "n" * 160,
            "cv_match": 88, "gate_cv_note": "n" * 160,
            "gate_location": True, "gate_location_note": "n" * 160,
            "location_class": "hybrid", "gate_rate": True,
            "gate_rate_note": "n" * 160, "rate_stated": True,
            "rate_value": 800.0, "rate_basis": "day-rate", "ir35": "outside",
            "engagement_type": "contract", "engagement_note": "n" * 80,
            "one_line_why": "w" * 200, "question_text": "q" * 120,
            "suggested_action": "s" * 120, "act_by": "2026-11-30"}
    reasons = [{"reason": " ".join(["standard"] * 20),
                "quote": " ".join(["standard"] * score_item.QUOTE_WORDS_MAX)}
               for _ in range(score_item.MAX_REASONS)]
    before = len(json.dumps(card))
    card_size = len(json.dumps({**card, "reasons": reasons}))
    card_tokens = card_size / 3.0
    check(card_tokens <= score_item.CARD_MAX_TOKENS * 0.75 and card_tokens > 1024,
          f"the worst card reply the prompt allows is {card_size:,} characters "
          f"({before:,} before the reasons), about {card_tokens:,.0f} tokens at "
          f"three characters a token: more than the 1,024 a card shared with the "
          f"extractor, and under three quarters of the "
          f"{score_item.CARD_MAX_TOKENS:,} it has now")
    worst = {**card, "reasons": reasons,
             "asks": [{"ask": ask, "status": "partly",
                       "cv_lines": [101, 102, 103, 104],
                       "sentence": " ".join(["standard"] * score_item.QUOTE_WORDS_MAX),
                       "why": " ".join(["standard"] * score_item.ASK_WHY_WORDS)}
                      for _ in range(25)],
             "rate_quote": "q" * prep.RATE_QUOTE_MAX}
    size = len(json.dumps(worst))
    tokens = size / 3.0
    check(tokens <= score_item.SPEC_MAX_TOKENS * 0.75 and tokens > 8192 * 0.75,
          f"the worst reply the prompt allows, every ask partly, with a sentence of 25 "
          f"words and a reason of {score_item.ASK_WHY_WORDS}, is {size:,} characters, about "
          f"{tokens:,.0f} tokens even at three characters a token, which is harder than a "
          f"tokenizer is: over three quarters of the 8,192 it was, and under three "
          f"quarters of the {score_item.SPEC_MAX_TOKENS:,} ceiling")
    flat_prompt = " ".join((REPO_ROOT / "prompts" / "scorer.md").read_text(
        encoding="utf-8").split())
    check(score_item.ASK_WHY_WORDS == 20
          and "For partly and missing, give why, a short reason in your own words, 20 "
              "words or fewer" in flat_prompt,
          "and the reason's cap the code keeps, 20 words, is the one the prompt gives")
    prompt = (REPO_ROOT / "prompts" / "scorer.md").read_text(encoding="utf-8")
    check(score_item.MAX_ASKS == 25 and "List at most 25" in prompt,
          "and the cap the code keeps is the cap the prompt gives")
    # Line breaks in the prompt are not part of what it says.
    flat = " ".join(prompt.split())
    check(score_item.MAX_REASONS == 4 and "up to four reasons" in flat
          and score_item.QUOTE_WORDS_MAX == 25 and "25 words or fewer" in flat
          and "one plain line of 20 words or fewer" in flat,
          "and so are the four reasons, the 20 words of each and the 25 of a quote")


# -------------------------------------------------------------------- asks

def ask(text, status, lines=None):
    return {"ask": text, "status": status, "cv_lines": lines}


def asks_checks() -> None:
    cv = ["# Name", "", "Led IEC 62304 work.", "   ", "Shipped an FDA submission."]
    kept, dropped = score_item.normalise_asks(
        [ask("IEC 62304", "met", [3]), ask("FDA", "partly", [5, 3]),
         ask("Rust", "missing", [])], cv)
    check(dropped == 0 and [a["status"] for a in kept] == ["met", "partly", "missing"]
          and kept[0]["lines"] == [{"n": 3, "text": "Led IEC 62304 work."}]
          and [l["n"] for l in kept[1]["lines"]] == [5, 3]
          and kept[0]["anchored"] is True and kept[2]["anchored"] is None,
          "met and partly keep the lines that exist with their text, in the "
          "order given, and missing has nothing to anchor")
    kept, _ = score_item.normalise_asks([
        ask("a", "met", [99]), ask("b", "partly", [2]), ask("c", "met", [4]),
        ask("d", "met", []), ask("e", "met", None), ask("f", "met", [0, -1])], cv)
    check([a["anchored"] for a in kept] == [False] * 6
          and all(a["lines"] == [] and a["status"] in ("met", "partly") for a in kept),
          "a met or partly whose lines do not exist, are blank, are none, or "
          "are not lines at all is recorded as unanchored, and keeps its status")
    kept, _ = score_item.normalise_asks([
        ask("a", "met", ["3"]), ask("b", "met", [3.0]), ask("c", "met", 3),
        ask("d", "met", [True]), ask("e", "met", [3, 3, 3]),
        ask("f", "met", [3.5])], cv)
    check([len(a["lines"]) for a in kept] == [1, 1, 1, 0, 1, 0]
          and [a["anchored"] for a in kept] == [True, True, True, False, True, False],
          "a number written as text, a whole float and a lone number are read "
          "as the line they mean, a bool and a fraction are not lines, and a "
          "repeated line counts once")
    kept, _ = score_item.normalise_asks([ask("a", "missing", [3, 5])], cv)
    check(kept[0]["lines"] == [] and kept[0]["anchored"] is None,
          "a missing ask that cites lines anyway keeps none of them")
    long_cv = [f"line {i}" for i in range(1, 30)]
    kept, _ = score_item.normalise_asks(
        [ask("a", "met", list(range(1, 20)))], long_cv)
    check(len(kept[0]["lines"]) == score_item.CV_LINES_PER_ASK == 4,
          "at most four lines are kept for one ask")
    many = [ask(f"ask {i}", "missing", []) for i in range(40)]
    kept, dropped = score_item.normalise_asks(many, cv)
    check(len(kept) == 25 and dropped == 15,
          "at most 25 asks are kept and the rest are counted")
    kept, dropped = score_item.normalise_asks(
        [ask("fine", "met", [3]), ask("odd", "maybe", [3]), ask("", "met", [3]),
         "a string", None, 7, ask("x", None, [3])], cv)
    check(len(kept) == 1 and dropped == 6,
          "an entry with another status, no words or no shape is dropped and counted")
    kept, _ = score_item.normalise_asks(
        [ask("Cloud — AWS; Azure!", "missing", [])], cv)
    check(kept[0]["ask"] == "Cloud, AWS. Azure.",
          "the words of an ask go through the voice rules like every free-text "
          "field")
    kept, _ = score_item.normalise_asks(
        [ask("x" * 500, "met", [3])], ["y" * 500] * 3)
    check(len(kept[0]["ask"]) == score_item.ASK_TEXT_MAX
          and all(len(l["text"]) <= score_item.CV_LINE_TEXT_MAX
                  for l in kept[0]["lines"]),
          "an ask and a cited line are cut at their caps")
    check(score_item.normalise_asks(None, cv) == ([], 0)
          and score_item.normalise_asks("no", cv) == ([], 0)
          and score_item.normalise_asks({}, cv) == ([], 0),
          "anything but a list is no asks")

    # Through the scorer, with the mock standing in for the model.
    reset()
    with captured_stderr():
        blocks = score_item.build_scorer_system(CFG, basis="spec")
    opp = {"company": "Veltrix Diagnostics", "title": "Director of Software",
           "location": "Ghent, Belgium", "salary_rate": "", "basis": "spec",
           "description": "- IEC 62304 and ISO 13485 in a Class C IVD\n"
                          "- Leadership of an FDA submission\n"
                          "- Kubernetes certification\n"
                          "- RADAR-UNANCHORED claim of ten years of Rust\n"
                          "- RADAR-BLANKLINE a thing the CV does not show\n"
                          "£700 to £800 per day"}
    scored, usage, why = score_item.score_opportunity(
        opp, blocks, CFG, mock_fn=mocks.mock_scorer, floors=FLOORS, basis="spec")
    asks = scored["asks"]
    counts = scored["working"]["counts"]
    check(why is None and [a["status"] for a in asks] ==
          ["met", "partly", "missing", "met", "partly"]
          and [a["anchored"] for a in asks] == [True, True, None, False, False],
          "a full description scored through the scorer comes back with its asks "
          "checked: met, partly, missing, and two unanchored")
    check(asks[0]["lines"][0]["n"] == 13
          and asks[0]["lines"][0]["text"] == FIXTURE_LINES[12]
          and asks[1]["lines"] == [{"n": 16, "text": FIXTURE_LINES[15]}],
          "the lines cited are the lines of the CV the model was shown, with "
          "their text")
    check(counts == {"met": 2, "partly": 2, "missing": 1, "unanchored": 2,
                     "dropped": 0}
          and scored["working"]["cv_line_count"] == len(FIXTURE_LINES)
          and scored["working"]["cv_version"] == CV_LABEL[0]
          and scored["working"]["prompt_version"] == scored["prompt_version"]
          and scored["working"]["scored_at"] == scored["scored_at"]
          and scored["working"]["description_hash"] == scored["description_hash"]
          == radar_common.description_version(opp["description"])
          and scored["score_basis"] == "spec",
          "the working carries its counts, the CV it cites, the prompt version, "
          "the date and the description it was made against")
    check(len(CALLS) == 1 and CALLS[0]["max_tokens"] == score_item.SPEC_MAX_TOKENS
          and "Score this opportunity." in CALLS[0]["user"]
          and '"basis": "spec"' in CALLS[0]["user"],
          "one call, at the full description ceiling, asking in the usual words")

    # One call, no retry, for a full description. A card still retries.
    for label, opp_x, hook_reply in (
            ("a reply that is not JSON",
             {**opp, "description": "RADAR-NOISE " + opp["description"]}, None),
            ("a reply with no list of asks",
             {**opp, "description": "RADAR-NOASKS " + opp["description"]}, None),
            ("a reply cut off at the ceiling", opp,
             says('{"cv_match": 90}', stop="max_tokens"))):
        reset()
        MODEL["hook"] = (lambda c, r=hook_reply: r)
        with captured_stderr():
            got, usage, why = score_item.score_opportunity(
                opp_x, blocks, CFG, mock_fn=mocks.mock_scorer, floors=FLOORS,
                basis="spec")
        check(got is None and why and len(CALLS) == 1,
              f"{label} is not a score and costs the one call, no retry ({why})")
    reset()
    card_opp = {"company": "Nebulon Health", "title": "RADAR-UNSCORABLE Director",
                "location": "Ghent", "salary_rate": "€900 per day"}
    MODEL["hook"] = lambda c: says("not json at all")
    with captured_stderr():
        got, _, why = score_item.score_opportunity(
            card_opp, score_item.build_scorer_system(CFG), CFG,
            mock_fn=mocks.mock_scorer, floors=FLOORS)
    check(got is None and len(CALLS) == 2
          and CALLS[0]["max_tokens"] == score_item.CARD_MAX_TOKENS == 2048
          and CALLS[1]["max_tokens"] == score_item.CARD_MAX_TOKENS
          and CALLS[1]["user"].endswith("Return only the JSON object, nothing else."),
          "while a card that comes back unreadable is still asked a second time, "
          "at the card's own ceiling of 2,048")
    reset()


# ------------------------------------------------------------ the pay quote

def rate_checks() -> None:
    d = ("A role.   We pay  £700 to £800 per\nday, outside IR35.\n"
         "Also a Competitive salary and a bonus of up to £10,000 per year.")
    got = prep.rate_line(d, "£700 to £800 per day")
    check(got == {"quote": "£700 to £800 per day", "from": "model"},
          "a quote that is in the description, with its white space folded, is shown")
    got = prep.rate_line(d, "competitive SALARY")
    check(got == {"quote": "Competitive salary", "from": "model"},
          "a quote found without regard to case comes back as the advert's own "
          "characters, not the model's")
    quiet = "Join us. We build medical device software. The team is friendly."
    check(prep.rate_line(quiet, "") == {"quote": None, "from": "none"}
          and prep.rate_line(quiet, None) == {"quote": None, "from": "none"}
          and prep.rate_line(quiet, "   ") == {"quote": None, "from": "none"},
          "a reply that names no pay is believed when the pattern reader finds "
          "none either: only then does the description name none")
    # "The description names no pay" is the claim most worth being right about,
    # so it is not taken on one reader's word.
    check(prep.rate_line("Rate: £650 per day inside IR35.", "")
          == {"quote": "£650 per day", "from": "disagrees"}
          and prep.rate_line("We offer a competitive salary.", "")
          == {"quote": "competitive salary", "from": "disagrees"}
          and prep.rate_line("Pay: negotiable.", None)
          == {"quote": "Pay: negotiable", "from": "disagrees"}
          and prep.rate_line(d, "")["from"] == "disagrees",
          "a reply that names no pay, over a description with a figure and its "
          "period or one of the advert's own pay words, is a disagreement, shown "
          "as wording that may be pay and never as the advert naming none")
    # The words alone turn up all over an advert, and a scorer that was right to
    # say there was no pay must not be contradicted by them.
    quiet_but_wordy = ("Patient safety is non-negotiable.",
                       "We work in a highly competitive market.",
                       "Our turnover is £50m per year.",
                       "A grade scale depending on experience.",
                       "Start date negotiable.", "Working hours are negotiable.",
                       "A budget of £5 per head, and up to £1,000,000,000 a year in sales.")
    wrongly = [t for t in quiet_but_wordy
               if prep.rate_line(t, "") != {"quote": None, "from": "none"}]
    check(not wrongly,
          "wording that is not pay, a non-negotiable standard, a competitive market, "
          "a turnover in millions, a scale, a negotiable start date or hours, a "
          f"figure no day, hour or year of pay could be, is not offered as pay ({wrongly})")
    check(prep.rate_line("Salary depending on experience.", "")["quote"]
          == "Salary depending on experience"
          and prep.rate_line("Day rate negotiable", "")["quote"] == "rate negotiable"
          and prep.rate_line("Salary: competitive plus bonus", "")["quote"]
          == "Salary: competitive"
          and prep.rate_line("Negotiable salary for the right person", "")["quote"]
          == "Negotiable salary"
          and prep.rate_line("Paid at market rate.", "")["quote"] == "market rate",
          "while a pay word beside a pay noun, or a phrase that is pay in itself, is")
    check(prep.rate_line("Turnover £50m per year. Rate: £650 per day.", "")
          == {"quote": "£650 per day", "from": "disagrees"},
          "and a figure that cannot be pay does not hide one that can be, later on")
    got = prep.rate_line(d, "£999 per day")
    check(got["from"] == "pattern" and got["quote"] in d.replace("\n", " ").replace("  ", " "),
          "a quote that is not in the description is not shown, and the page "
          f"checker's own reader takes over, word for word ({got})")
    got = prep.rate_line("Pay is generous.", "£999 per day")
    check(got == {"quote": None, "from": "unverified"},
          "and where that finds nothing either, the page is told the scorer "
          "reported pay that the advert cannot be made to show")
    long_quote = "Pay " + "x" * 300
    got = prep.rate_line(long_quote, long_quote)
    check(got["from"] != "model" and len(got["quote"] or "") <= prep.RATE_QUOTE_MAX,
          "a quote that is not short is not shown as one, even when it is in "
          "the description")
    check(prep.rate_line("Rate: £650 a day.", "£650 a day")["quote"]
          == "£650 a day",
          "a figure with a period beside it is quoted as written")
    src = (REPO_ROOT / "scripts" / "prepare_application.py").read_text(encoding="utf-8")
    check(not re.search(r"\b(650|750|100000|100,000)\b", src),
          "no rate floor is written into the code that quotes the pay")


# ------------------------------------------------------------ one click

SCORE_COLUMNS = ("cv_match", "one_line_why", "tier", "failed_gates", "gate_sector",
                 "gate_cv", "gate_location", "gate_rate", "score_basis",
                 "prompt_version", "score_model", "scored_at", "cv_version",
                 "description_hash", "score_working")


def score_of(row: dict) -> dict:
    return {c: row.get(c) for c in SCORE_COLUMNS}


def first_click_checks() -> None:
    with fresh() as env:
        oid = env.role()
        jid = env.jid(oid)
        dump_before = env.dump()
        out = env.prepare(oid)
        check(out["ok"] and out["outcome"] == "scored" and out["fetched"]
              and out["called"] and out["scored"] and out["tier_move"] is None
              and out["notices"] == [],
              "the first click on an open role fetches, scores and says nothing "
              "went wrong")
        check(FETCHES == [f"https://www.linkedin.com/jobs/view/{jid}/"],
              "it fetched one page, the public job page, by the job id in the "
              "stored link")
        check(len(CALLS) == 1 and CALLS[0]["model"] == CFG["claude_model_score"]
              and CALLS[0]["max_tokens"] == score_item.SPEC_MAX_TOKENS,
              "and made one model call, to the scoring model, at the full "
              "description ceiling")
        row = env.row(oid)
        check(row["description_text"].startswith("About the role")
              and "£700 to £800 per day" in row["description_text"]
              and ISO.fullmatch(row["description_fetched_at"] or "") is not None
              and 0 < len(row["description_text"]) <= check_jobs.DESCRIPTION_CAP,
              "the description is stored in the advert's own words with the time "
              "it was fetched, inside the page checker's cap")
        check(row["score_basis"] == "spec"
              and row["prompt_version"] == radar_common.prompt_version()
              and row["score_model"] == "mock"
              and ISO.fullmatch(row["scored_at"] or "") is not None
              and row["cv_version"] == CV_LABEL[0]
              and row["description_hash"]
              == radar_common.description_version(row["description_text"]),
              "the score is stamped spec, with the prompt version, the model, "
              "the date, the CV and the hash of the description it was made on")
        working = prep.load_working(row)
        check(working is not None and working["counts"]
              == {"met": 2, "partly": 1, "missing": 1, "unanchored": 1, "dropped": 0}
              and [a["status"] for a in working["asks"]]
              == ["met", "partly", "missing", "met"]
              and working["rate_quote"] == "£700 to £800 per day"
              and working["rate_quote_from"] == "model",
              "the per-ask working is stored as structured data against the "
              "role, with the pay quote")
        check(row["tier"] == "top" and row["cv_match"] == 93
              and row["dismissed_at"] is None and row["acknowledged_at"] is None
              and row["closed_at"] is None and row["expired_at"] is None
              and row["applied_at"] is None,
              "the four gates and the tier are the scorer's as ever, and no "
              "lifecycle stamp was set")
        hist = env.history(oid)
        check([h["event"] for h in hist] == ["replaced", "scored"]
              and [h["score_basis"] for h in hist] == ["card", "spec"]
              and hist[0]["description_hash"] is None and hist[0]["working"] is None
              and hist[1]["description_hash"] == row["description_hash"]
              and json.loads(hist[1]["working"])["asks"] == working["asks"]
              and hist[1]["tier_from"] is None and all(h["writer"] == "prepare" for h in hist),
              "score_history keeps the card score it replaced and the new one, "
              "with its description hash and its working")
        runs = env.runs()
        check(len(runs) == 1 and runs[0]["items_in"] == 1 and runs[0]["items_new"] == 1
              and runs[0]["mode"] == "mock" and runs[0]["model"] == "mock",
              "and one row in runs, so the week's cost counts the call")

        # The second click finds the work done.
        dump_after = env.dump()
        del FETCHES[:], CALLS[:]
        again = env.prepare(oid)
        check(again["outcome"] == "reused" and not again["fetched"]
              and not again["called"] and not again["scored"]
              and not FETCHES and not CALLS and env.dump() == dump_after,
              "a second click reuses the stored description and the stored score, "
              "fetches nothing, calls nothing and writes nothing")
        check(dump_after != dump_before, "(and the first click did write)")

        # A changed description is a new version, scored once more (S9).
        env.sql("UPDATE opportunities SET description_text = ? WHERE id = ?",
                (row["description_text"] + "\n- Python experience", oid))
        third = env.prepare(oid)
        row3 = env.row(oid)
        hist3 = env.history(oid)
        check(third["outcome"] == "scored" and not third["fetched"]
              and len(CALLS) == 1 and not FETCHES
              and row3["description_hash"] != row["description_hash"],
              "a description that has changed is a new version: scored once "
              "more, from the stored text, with no fetch")
        # The score replaced is already the newest history row, the one its own
        # click wrote, so it is not kept a second time. That is the history's
        # rule, a score the newest row already holds is not kept twice.
        check([h["event"] for h in hist3] == ["replaced", "scored", "scored"]
              and hist3[1]["description_hash"] == row["description_hash"]
              and hist3[1]["working"] == hist[1]["working"]
              and hist3[2]["description_hash"] == row3["description_hash"]
              and hist3[2]["working"] == row3["score_working"],
              "and the score and the working it replaced stay in the history, "
              "beside the new ones")
        del CALLS[:]
        env.prepare(oid)
        env.prepare(oid)
        check(not CALLS and not FETCHES,
              "while the new version is not scored again however often it is clicked")
        c = env.conn()
        twice = c.execute(
            "SELECT COUNT(*) FROM (SELECT opportunity_id, description_hash FROM"
            " score_history WHERE writer = 'prepare' AND event = 'scored' GROUP BY"
            " opportunity_id, description_hash HAVING COUNT(*) > 1)").fetchone()[0]
        c.close()
        check(twice == 0, "no role has two scores for one version of its description")

    # A role that was never scored has nothing to keep.
    with fresh() as env:
        oid = env.role(tier=None, cv_match=None, gate_sector=None, gate_cv=None,
                       gate_location=None, gate_rate=None, failed_gates=None,
                       one_line_why=None, score_basis=None, prompt_version=None,
                       score_model=None)
        out = env.prepare(oid)
        hist = env.history(oid)
        check(out["outcome"] == "scored" and out["tier_move"] is None
              and [h["event"] for h in hist] == ["scored"],
              "a role that was never scored gets a score and one history row, "
              "and no move is reported from a tier it never had")

    # A stored description with white space round it is the version that was
    # scored, so it is scored once and not on every click.
    with fresh() as env:
        oid = env.role(page=False,
                       description_text="\n  - IEC 62304 experience\r\n£650 a day \n\n")
        env.prepare(oid)
        del CALLS[:]
        again = env.prepare(oid)
        check(again["outcome"] == "reused" and not CALLS
              and radar_common.description_version(" a \r\nb\n")
              == radar_common.description_version("a \nb"),
              "a description stored with white space round it is scored once, "
              "not on every click, and white space at the ends is not a new version")

    # A description the page checker stored needs no fetch and keeps no date.
    with fresh() as env:
        oid = env.role(page=False, description_text="- IEC 62304 experience\n£650 a day")
        out = env.prepare(oid)
        row = env.row(oid)
        check(out["outcome"] == "scored" and not FETCHES and not out["fetched"]
              and row["description_fetched_at"] is None and len(CALLS) == 1
              and "Scored on the full description" in page_text(render_inner(env, oid))
              and "Read from the advert" not in page_text(render_inner(env, oid)),
              "a description the page checker stored is used without a fetch, "
              "scored once, and shown as stored with no date rather than a made-up one")


def tier_move_checks() -> None:
    with fresh() as env:
        oid = env.role(description=DESCRIPTION + "<p>RADAR-LOW</p>")
        out = env.prepare(oid)
        row = env.row(oid)
        hist = env.history(oid)
        check(out["outcome"] == "scored" and out["tier_move"] == {"from": "top", "to": "filtered"}
              and row["tier"] == "filtered" and row["filter_reason"] == "cv match under 40"
              and row["cv_match"] == 25,
              "a full description that sinks the CV match moves the role from Top to "
              "Filtered, for the reason the floor names, and the click reports it")
        check(hist[-1]["tier_from"] == "top" and hist[-1]["tier"] == "filtered"
              and hist[-1]["event"] == "scored" and hist[-2]["tier"] == "top",
              "the move is recorded in score_history on the score that made it, "
              "beside the score it replaced")
        check(all(row[c] is None for c in ("dismissed_at", "acknowledged_at",
                                           "closed_at", "expired_at", "applied_at"))
              and row["status"] == "new",
              "and nothing is dismissed, acknowledged, closed, expired or applied")
        text = page_text(render_inner(env, oid))
        check("The full description moved this role from Top prospects to Filtered." in text
              and "Nothing was dismissed" not in text
              and "counts a Filtered role instead of listing it" not in text,
              "the page reports the move in one sentence, with no explanation")
        # The notice lasts as long as the score it came from, no longer.
        env.sql("UPDATE opportunities SET score_basis = 'card', scored_at = ? WHERE id = ?",
                ("2026-11-12T12:00:00Z", oid))
        text = page_text(render_inner(env, oid))
        check("moved this role" not in text and "No asks yet" in text,
              "once another writer has replaced the score, the page no longer "
              "claims the move or shows a working that belongs to the old score")
    with fresh() as env:
        oid = env.role(tier="reading", gate_sector=0, failed_gates='["sector"]',
                       description=DESCRIPTION)
        out = env.prepare(oid)
        check(out["tier_move"] == {"from": "reading", "to": "top"}
              and env.row(oid)["tier"] == "top",
              "a move upwards is reported the same way")
        out = env.prepare(oid)
        check(out["tier_move"] is None,
              "and a click that scores nothing reports no move")


def fetch_failure_checks() -> None:
    def case(label, setup, expect_in, retry=False, fetches=1):
        with fresh() as env:
            oid = env.role()
            jid = env.jid(oid)
            setup(jid)
            before = env.dump()
            with captured_stderr():
                out = env.prepare(oid)
            text = " ".join(n["text"] for n in out["notices"])
            check(out["ok"] and out["outcome"] == "no_description"
                  and len(FETCHES) == fetches and not CALLS and not out["scored"]
                  and text.startswith("The full description could not be fetched.")
                  and expect_in in text
                  and "made from the advert card" in text
                  and [n["retry"] for n in out["notices"]] == [retry]
                  and env.dump() == before,
                  f"{label}: the page still opens with the card's score, says "
                  "plainly that the full description could not be fetched, "
                  "and nothing is stored, scored or paid for")

    url = lambda jid: f"https://www.linkedin.com/jobs/view/{jid}/"
    # Try again is only offered where trying again could work: a network that
    # was down. A 429 and a page that could not be read are not asked for again
    # for minutes, so a button that asks again would only be refused.
    case("LinkedIn cannot be reached", lambda j: PAGES.__setitem__(j, (0, url(j), "")),
         "could not reach LinkedIn", retry=True)
    case("the fetch raises", lambda j: FETCH_HOOK.__setitem__(
        "fn", lambda u: (_ for _ in ()).throw(RuntimeError("boom"))),
         "could not reach LinkedIn", retry=True)
    case("a 429", lambda j: PAGES.__setitem__(j, (429, url(j), "")), "429")
    case("the authwall", lambda j: PAGES.__setitem__(
        j, (200, "https://www.linkedin.com/authwall?trk=x", "<html>sign in</html>")),
         "asked for a login, and Radar never logs in")
    case("an expired job redirect", lambda j: PAGES.__setitem__(
        j, (200, url(j) + "?trk=expired_jd_redirect", "<html></html>")),
         "expired job page")
    case("a closed advert", lambda j: PAGES.__setitem__(
        j, (200, url(j), linkedin_page(j, "Director of Software", DESCRIPTION,
                                       apply_button=False, closed=True))),
         "shows this advert as closed")
    case("a page for another advert", lambda j: PAGES.__setitem__(
        j, (200, url(j), linkedin_page(j, "A Different Job Entirely", DESCRIPTION))),
         "could not match to this advert")
    case("a page with no description", lambda j: PAGES.__setitem__(
        j, (200, url(j), linkedin_page(j, "Director of Software", ""))),
         "carried no description text")
    case("a server error", lambda j: PAGES.__setitem__(j, (503, url(j), "")),
         "could not match to this advert")

    # Not a LinkedIn page: nothing to fetch, nothing asked of anyone.
    with fresh() as env:
        oid = env.role(page=False, source="reed-alert",
                       source_url="https://www.reed.co.uk/jobs/director/55555")
        before = env.dump()
        out = env.prepare(oid)
        check(out["outcome"] == "no_description" and not FETCHES and not CALLS
              and "not a LinkedIn job page" in out["notices"][0]["text"]
              and out["notices"][0]["retry"] is False and env.dump() == before,
              "an advert that is not a LinkedIn page is not fetched at all, and "
              "the click says why and offers no retry")

    # A 429 stops every later fetch for the page checker's backoff.
    with fresh() as env:
        a = env.role()
        b = env.role(title="Head of Quality", company="Orbase Diagnostics")
        PAGES[env.jid(a)] = (429, url(env.jid(a)), "")
        env.prepare(a)
        check(prep.GUARD.blocked_for() == check_jobs.BACKOFF_SECONDS == 600,
              "after a 429 nothing is asked of LinkedIn for the page checker's own "
              "backoff, ten minutes")
        slept: list = []
        prep._sleep = lambda seconds: slept.append(seconds) if seconds > 0 else None
        try:
            out = env.prepare(b)
        finally:
            prep._sleep = lambda seconds: None
        check(len(FETCHES) == 1 and out["outcome"] == "no_description"
              and "10 minutes" in out["notices"][0]["text"]
              and "429" in out["notices"][0]["text"],
              "a click on another role inside it fetches nothing and says why")
        check(not slept,
              "and answers at once, without first waiting out the politeness gap")
        CLOCK[0] += 599
        env.prepare(a)
        check(len(FETCHES) == 1, "still nothing one second before the ten minutes are up")
        CLOCK[0] += 2
        out = env.prepare(b)
        check(len(FETCHES) == 2 and out["outcome"] == "scored",
              "and a fetch is made again once they are")
        n_before = len(FETCHES)
        env.prepare(b)
        env.prepare(b)
        check(len(FETCHES) == n_before, "and never twice for a role that has its description")

    # Mock mode never reaches the network: the checker's own fetch refuses.
    with fresh() as env:
        check_jobs.fetch_job_page = _real_fetch
        try:
            oid = env.role(page=False)
            with captured_stderr():
                out = env.prepare(oid)
        finally:
            check_jobs.fetch_job_page = fake_fetch
        check(out["outcome"] == "no_description" and not CALLS
              and "could not reach LinkedIn" in out["notices"][0]["text"],
              "with RADAR_MOCK on, the real fetch refuses and the click reports "
              "a failed fetch rather than going to the network")


def score_failure_checks() -> None:
    def fresh_role(env, **kw):
        oid = env.role(**kw)
        return oid

    # An unreadable reply: one call, nothing stored, not paid for again at once.
    with fresh() as env:
        oid = fresh_role(env, description=DESCRIPTION + "<p>RADAR-NOISE</p>")
        card = score_of(env.row(oid))
        out = env.prepare(oid)
        row = env.row(oid)
        check(out["outcome"] == "score_failed" and len(CALLS) == 1 and out["called"]
              and not out["scored"]
              and "reply could not be used" in out["notices"][0]["text"]
              and "The reply was paid for." in out["notices"][0]["text"]
              and "It is not tried again for 5 minutes." in out["notices"][0]["text"]
              and out["notices"][0]["retry"] is False,
              "a reply that is not JSON costs the one call and no retry, and the "
              "click says so, and that the reply was paid for, and for how long it "
              "is not tried again, with no Try again that would be refused")
        text = page_text(render_inner(env, oid))
        check("The last try for this role failed" in text and "5 minutes" in text
              and not BUTTON.search(render_inner(env, oid)),
              "and the page, opened again inside those minutes, says so and offers "
              "no button that the next click would refuse")
        check(row["description_text"] and score_of(row) == card
              and not env.history(oid),
              "the description that was fetched is kept, the card's score is "
              "untouched and the history has nothing")
        runs = env.runs()
        check(len(runs) == 1 and runs[0]["items_new"] == 0 and "not stored" in runs[0]["note"],
              "the call that was paid for is in runs, marked not stored")
        out = env.prepare(oid)
        check(out["outcome"] == "cooling" and len(CALLS) == 1 and not FETCHES[1:]
              and "5 minutes" in out["notices"][0]["text"]
              and "paid for" not in out["notices"][0]["text"],
              "clicked again at once it is not paid for again, says for how long, "
              "and does not claim this click paid for anything")
        CLOCK[0] += 299
        env.prepare(oid)
        check(len(CALLS) == 1, "nor one second short of the five minutes")
        CLOCK[0] += 2
        env.prepare(oid)
        check(len(CALLS) == 2, "and after them it asks once more")

    # A reply cut off at the ceiling is the same.
    with fresh() as env:
        oid = fresh_role(env)
        MODEL["hook"] = lambda c: says('{"cv_match": 90, "asks": []}', stop="max_tokens")
        with captured_stderr() as err:
            out = env.prepare(oid)
        check(out["outcome"] == "score_failed" and len(CALLS) == 1
              and env.row(oid)["score_basis"] == "card"
              and "cut off" in out["notices"][0]["text"]
              and f"({score_item.SPEC_MAX_TOKENS})" in err.getvalue(),
              "a reply cut off at the ceiling is thrown away after one call, and "
              "the log names the ceiling")

    # No list of asks is not a score.
    with fresh() as env:
        oid = fresh_role(env, description=DESCRIPTION + "<p>RADAR-NOASKS</p>")
        out = env.prepare(oid)
        check(out["outcome"] == "score_failed" and len(CALLS) == 1
              and env.row(oid)["score_basis"] == "card"
              and "no list of asks" in out["notices"][0]["text"],
              "a reply without its asks is not stored as a score")

    # A call that raises: one attempt, a short wait, then another.
    with fresh() as env:
        oid = fresh_role(env)

        def raises(call):
            raise RuntimeError("ANTHROPIC_API_KEY is not set")
        MODEL["hook"] = raises
        with captured_stderr():
            out = env.prepare(oid)
        check(out["outcome"] == "score_failed" and len(CALLS) == 1 and not out["called"]
              and "could not be reached (RuntimeError)" in out["notices"][0]["text"]
              and "It is not tried again for 20 seconds." in out["notices"][0]["text"]
              and out["notices"][0]["retry"] is False
              and env.row(oid)["description_text"],
              "a call that raises is one attempt, says so without the message, "
              "says for how long it is not tried again, offers no Try again that "
              "would be refused, and the fetched description stays")
        check(not BUTTON.search(render_inner(env, oid)),
              "and the page opened inside those seconds offers no button either")
        out = env.prepare(oid)
        check(out["outcome"] == "cooling" and len(CALLS) == 1
              and "20 seconds" in out["notices"][0]["text"],
              "and is not repeated inside twenty seconds")
        CLOCK[0] += 21
        MODEL["hook"] = None
        check(BUTTON.search(render_inner(env, oid)) is not None,
              "the button comes back on the page once the seconds are over")
        out = env.prepare(oid)
        check(out["outcome"] == "scored" and len(CALLS) == 2,
              "after which a click that works, works")

    # No usable CV is a plain message, not a dropped connection.
    with fresh() as env:
        oid = fresh_role(env)
        real = score_item.load_cv_text

        def no_cv(config):
            raise SystemExit("No usable CV in config/profile/ and live scoring "
                             "against the test fixture is refused.")
        score_item.load_cv_text = no_cv
        try:
            out = env.prepare(oid)
        finally:
            score_item.load_cv_text = real
        check(out["outcome"] == "score_failed" and not CALLS
              and "No usable CV" in out["notices"][0]["text"]
              and "It is not tried again for 20 seconds." in out["notices"][0]["text"]
              and out["notices"][0]["retry"] is False,
              "with no usable CV the click says so and calls no model, says for how "
              "long it is not tried again and offers no Try again that would be "
              "refused, where a SystemExit in a handler thread would have said nothing")

    # A new CV or a new prompt is a new question, not the old failure.
    with fresh() as env:
        oid = fresh_role(env, description=DESCRIPTION + "<p>RADAR-NOISE</p>")
        env.prepare(oid)
        CV_LABEL[0] = "cv-test-2.md"
        out = env.prepare(oid)
        check(len(CALLS) == 2 and out["outcome"] == "score_failed",
              "a failure is remembered for that CV, a new CV may be tried at once")


def applied_checks() -> None:
    with fresh() as env:
        oid = env.role()
        sibling = env.role()                 # a repost of the same role
        env.apply(oid)
        before = env.dump()
        for target, label in ((oid, "the stamped row"), (sibling, "a repost on its chain")):
            out = env.prepare(target)
            check(out["ok"] and out["outcome"] == "applied" and not out["fetched"]
                  and not out["called"] and not out["scored"] and not FETCHES
                  and not CALLS and out["notices"][0]["text"] == prep.APPLIED_NOTE,
                  f"{label} of a role marked applied: nothing is fetched or scored, "
                  "and the click says why")
        check(env.dump() == before,
              "and the database is byte for byte as it was, history and runs included")

    # An applied role shows what it holds, read only.
    with fresh() as env:
        oid = env.role()
        env.prepare(oid)
        env.apply(oid)
        del FETCHES[:], CALLS[:]
        inner = render_inner(env, oid)
        text = page_text(inner)
        check("IEC 62304 and ISO 13485 in a Class C IVD" in text
              and "marked applied" in text and not BUTTON.search(inner)
              and 'data-run="1"' not in inner,
              "an applied role's stored result is shown, with the note, and no "
              "button to fetch or score")
        page = render_page(env, oid, go=True)
        check('data-run="1"' not in page,
              "and a page opened by the click for it is told to do nothing")

    # Applied for while the page is being fetched.
    with fresh() as env:
        oid = env.role()
        FETCH_HOOK["fn"] = lambda u: env.apply(oid)
        before = score_of(env.row(oid))
        out = env.prepare(oid)
        row = env.row(oid)
        check(out["outcome"] == "applied" and len(FETCHES) == 1 and not CALLS
              and row["description_text"] is None and score_of(row) == before
              and not env.history(oid),
              "applied for while the page is fetched: nothing is stored, no model "
              "is called, and the role keeps the score it was applied with")
    # Applied for while the model answers.
    with fresh() as env:
        oid = env.role()
        before = score_of(env.row(oid))
        MODEL["hook"] = lambda c: env.apply(oid)
        out = env.prepare(oid)
        row = env.row(oid)
        check(out["outcome"] == "applied" and len(CALLS) == 1 and out["called"]
              and not out["scored"] and score_of(row) == before
              and not env.history(oid) and row["description_text"],
              "applied for while the model answers: the reply is not stored, the "
              "score and the history are as they were")
        runs = env.runs()
        check(len(runs) == 1 and "applied while scoring" in runs[0]["note"],
              "and the call that was paid for is in runs, marked not stored")

    # Not open: acknowledged, closed, dismissed, expired.
    for column in ("acknowledged_at", "closed_at", "dismissed_at", "expired_at"):
        with fresh() as env:
            oid = env.role(**{column: "2026-11-11T09:00:00Z"})
            before = env.dump()
            out = env.prepare(oid)
            check(out["outcome"] == "not_open" and not FETCHES and not CALLS
                  and env.dump() == before,
                  f"a role with {column} set is shown and touched by nothing")

    out = prep.prepare(999_999, Path(tempfile.gettempdir()) / "radar-none.sqlite", CFG)
    check(out == {"ok": False, "note": "no opportunity 999999"},
          "a role that does not exist is a plain refusal")
    try:
        (Path(tempfile.gettempdir()) / "radar-none.sqlite").unlink()
    except OSError:
        pass


def double_click_checks() -> None:
    def slow(call):
        time.sleep(0.4)
        return None

    def storm(env, oid, threads):
        outcomes: list[str] = []
        errors: list[str] = []
        barrier = threading.Barrier(threads)

        def click():
            try:
                barrier.wait(timeout=10)
                outcomes.append(env.prepare(oid)["outcome"])
            except Exception as err:  # noqa: BLE001  the test is to see none
                errors.append(f"{type(err).__name__}: {err}")

        pool = [threading.Thread(target=click) for _ in range(threads)]
        for t in pool:
            t.start()
        for t in pool:
            t.join(timeout=60)
        return outcomes, errors

    with fresh() as env:
        oid = env.role()
        MODEL["hook"] = slow
        outcomes, errors = storm(env, oid, 2)
        check(not errors and sorted(outcomes) == ["reused", "scored"]
              and len(FETCHES) == 1 and len(CALLS) == 1,
              "a double click: the second click waits for the first and finds the "
              "work done, one fetch and one model call between them")
        check([h["event"] for h in env.history(oid)] == ["replaced", "scored"]
              and len(env.runs()) == 1,
              "one score in the history and one row in runs")
    with fresh() as env:
        oid = env.role()
        MODEL["hook"] = slow
        outcomes, errors = storm(env, oid, 12)
        check(not errors and sorted(outcomes) == ["reused"] * 11 + ["scored"]
              and len(FETCHES) == 1 and len(CALLS) == 1,
              "twelve clicks at once pay for one fetch and one model call")
        del FETCHES[:], CALLS[:]
        for _ in range(25):
            env.prepare(oid)
        check(not FETCHES and not CALLS,
              "and twenty-five more, one after another, pay for nothing")
    with fresh() as env:
        oid = env.role(description=DESCRIPTION + "<p>RADAR-NOISE</p>")
        MODEL["hook"] = slow
        outcomes, errors = storm(env, oid, 6)
        check(not errors and len(FETCHES) == 1 and len(CALLS) == 1
              and sorted(outcomes) == ["cooling"] * 5 + ["score_failed"],
              "even when the first click fails, the clicks that were waiting do "
              "not each pay to fail again")
    # Two different roles do not wait on each other's model call.
    with fresh() as env:
        a, b = env.role(), env.role(title="Head of Quality", company="Orbase Diagnostics")
        MODEL["hook"] = slow
        started = time.monotonic()
        results = {}

        def click(x):
            results[x] = env.prepare(x)["outcome"]
        pool = [threading.Thread(target=click, args=(x,)) for x in (a, b)]
        for t in pool:
            t.start()
        for t in pool:
            t.join(timeout=60)
        took = time.monotonic() - started
        check(results == {a: "scored", b: "scored"} and len(CALLS) == 2 and took < 0.78,
              "while two roles clicked together are scored side by side "
              f"({took:.2f} seconds for two 0.4 second calls)")
    # A click that cannot get the role's lock in time gives up and pays nothing.
    with fresh() as env:
        oid = env.role()
        MODEL["hook"] = lambda c: time.sleep(1.0)
        saved = prep.LOCK_WAIT_SECONDS
        prep.LOCK_WAIT_SECONDS = 0.2
        try:
            first = threading.Thread(target=lambda: env.prepare(oid))
            first.start()
            time.sleep(0.2)
            out = env.prepare(oid)
            first.join(timeout=30)
        finally:
            prep.LOCK_WAIT_SECONDS = saved
        check(out["outcome"] == "busy" and len(CALLS) == 1 and len(FETCHES) == 1
              and "still working" in out["notices"][0]["text"],
              "a click that waits too long for another on the same role says so "
              "and pays for nothing")


# ------------------------------------------------------- the busy database

class WriteLock:
    """Another process's write transaction on the same file, held by hand.

    The inbox run holds the write lock for the whole of an email, model calls
    included. This is that, from a second connection, taken and let go at will.
    """

    def __init__(self, env: "Env") -> None:
        self.conn = sqlite3.connect(env.db, check_same_thread=False)
        self.held = False

    def take(self) -> None:
        if not self.held:
            self.conn.execute("BEGIN IMMEDIATE")
            self.held = True

    def release(self) -> None:
        if self.held:
            self.conn.rollback()
            self.held = False

    def close(self) -> None:
        self.release()
        self.conn.close()


def busy_database_checks() -> None:
    saved = prep.WRITE_WAIT_SECONDS
    prep.WRITE_WAIT_SECONDS = 0.3
    try:
        # The wait is the one this module sets. The connection's own is five
        # seconds, and a write that kept that for itself would give up late and
        # still pass every check below, only five seconds slower.
        with fresh() as env:
            conn = radar_common.get_db(env.db)
            try:
                prep.WRITE_WAIT_SECONDS = 7.0
                got = prep._begin_write(conn)
                waits = conn.execute("PRAGMA busy_timeout").fetchone()[0]
                conn.rollback()
            finally:
                prep.WRITE_WAIT_SECONDS = 0.3
                conn.close()
            check(got is True and waits == 7000,
                  "a write waits for the lock for the time this module sets, not "
                  f"the connection's own five seconds ({waits} ms)")

        # The reply is paid for, then the database stays busy: it is held, and
        # the next click stores it without a second call.
        with fresh() as env:
            oid = env.role()
            lock = WriteLock(env)
            MODEL["hook"] = lambda c: lock.take()
            started = time.monotonic()
            out = env.prepare(oid)
            took = time.monotonic() - started
            row = env.row(oid)
            check(out["outcome"] == "score_held" and out["called"] and not out["scored"]
                  and len(CALLS) == 1 and row["score_basis"] == "card"
                  and row["description_text"]
                  and "held in memory" in out["notices"][0]["text"]
                  and out["notices"][0]["retry"] is True,
                  "the reply is paid for and the database stays busy: nothing is "
                  "stored, the click says the score is held, and offers Try again")
            check(took < 3.0,
                  "and it gives up after the wait it was given and not the "
                  f"connection's five seconds ({took:.2f} s)")
            lock.release()
            MODEL["hook"] = None
            out = env.prepare(oid)
            row = env.row(oid)
            runs = env.runs()
            check(out["outcome"] == "scored" and not out["called"] and out["scored"]
                  and len(CALLS) == 1 and len(FETCHES) == 1
                  and row["score_basis"] == "spec"
                  and prep.load_working(row) is not None,
                  "the next click stores the held reply without a second call or "
                  "a second fetch")
            check(len(runs) == 1 and runs[0]["items_new"] == 1,
                  "and the call is recorded once, when it is stored")
            check(env.prepare(oid)["outcome"] == "reused" and len(CALLS) == 1,
                  "after which the role is simply done")
            lock.close()

        # The page is read, then the database stays busy.
        with fresh() as env:
            oid = env.role()
            lock = WriteLock(env)
            FETCH_HOOK["fn"] = lambda u: lock.take()
            out = env.prepare(oid)
            check(out["outcome"] == "no_description" and out["fetched"]
                  and env.row(oid)["description_text"] is None and not CALLS
                  and "held in memory" in out["notices"][0]["text"]
                  and "without asking LinkedIn again" in out["notices"][0]["text"]
                  and out["notices"][0]["retry"] is True,
                  "a page that was read when the database was busy is held, and the "
                  "click says Try again stores it without asking LinkedIn again")
            lock.release()
            FETCH_HOOK["fn"] = None
            out = env.prepare(oid)
            row = env.row(oid)
            check(len(FETCHES) == 1 and not out["fetched"] and out["outcome"] == "scored"
                  and row["description_text"].startswith("About the role")
                  and ISO.fullmatch(row["description_fetched_at"] or "") is not None
                  and len(CALLS) == 1,
                  "the next click stores the held page without a second fetch, then "
                  "scores it once")
            lock.close()

        # A lock that is let go inside the wait is waited out, nothing is parked.
        prep.WRITE_WAIT_SECONDS = 5.0
        with fresh() as env:
            oid = env.role()
            lock = WriteLock(env)

            def hold_briefly(call):
                lock.take()
                threading.Timer(0.5, lock.release).start()
            MODEL["hook"] = hold_briefly
            out = env.prepare(oid)
            check(out["outcome"] == "scored" and out["scored"] and len(CALLS) == 1
                  and env.row(oid)["score_basis"] == "spec",
                  "a lock that is let go inside the wait is waited out, and the score "
                  "is stored by the same click")
            lock.close()
        prep.WRITE_WAIT_SECONDS = 0.3

        # What is held is for the same question and not for long: this role, this
        # description, this prompt, this CV, and half an hour.
        for how in ("a CV that has changed", "half an hour",
                    "a description that has changed", "a prompt that has changed"):
            with fresh() as env:
                oid = env.role()
                lock = WriteLock(env)
                MODEL["hook"] = lambda c: lock.take()
                env.prepare(oid)
                lock.release()
                MODEL["hook"] = None
                real_version = radar_common.prompt_version
                if how == "half an hour":
                    CLOCK[0] += prep.PARK_SECONDS + 1
                elif how == "a CV that has changed":
                    CV_LABEL[0] = "cv-test-2.md"
                elif how == "a description that has changed":
                    env.sql("UPDATE opportunities SET description_text = ? WHERE id = ?",
                            ("A new advert.\n- Kubernetes certification", oid))
                else:
                    radar_common.prompt_version = lambda name="scorer.md": "feedbeef"
                try:
                    out = env.prepare(oid)
                finally:
                    radar_common.prompt_version = real_version
                check(out["outcome"] == "scored" and out["called"] and len(CALLS) == 2,
                      f"after {how} a held reply is not used, and the click asks again")
                lock.close()

        # What a reply that was no use cost is written when the lock is let go,
        # however long that takes inside the wait. The connection's own five
        # seconds would have given up before it.
        prep.WRITE_WAIT_SECONDS = 15.0
        with fresh() as env:
            # A description already stored, so that no earlier write on this
            # connection has set its wait: the first it makes is the record.
            oid = env.role(page=False,
                           description_text="- IEC 62304 experience RADAR-NOISE")
            lock = WriteLock(env)

            def hold_a_while(call):
                lock.take()
                threading.Timer(5.6, lock.release).start()
            MODEL["hook"] = hold_a_while
            out = env.prepare(oid)
            runs = env.runs()
            check(out["outcome"] == "score_failed" and len(runs) == 1
                  and runs[0]["items_new"] == 0 and "not stored" in runs[0]["note"],
                  "the cost of a reply that was no use is recorded when the lock is "
                  "let go, past the five seconds the connection would have waited")
            lock.close()
        prep.WRITE_WAIT_SECONDS = 0.3
    finally:
        prep.WRITE_WAIT_SECONDS = saved
        MODEL["hook"] = None
        FETCH_HOOK["fn"] = None


def changed_under_the_click_checks() -> None:
    for column in ("acknowledged_at", "closed_at", "dismissed_at", "expired_at"):
        # While the page is being fetched.
        with fresh() as env:
            oid = env.role()
            FETCH_HOOK["fn"] = lambda u, c=column: env.sql(
                f"UPDATE opportunities SET {c} = '2026-11-12T09:00:00Z' WHERE id = ?",
                (oid,))
            before = score_of(env.row(oid))
            out = env.prepare(oid)
            row = env.row(oid)
            check(out["outcome"] == "not_open" and row["description_text"] is None
                  and score_of(row) == before and not CALLS and not env.history(oid),
                  f"{column} set while the page is fetched: nothing is stored, no "
                  "model is called")
        # While the model answers.
        with fresh() as env:
            oid = env.role()
            MODEL["hook"] = lambda c, col=column: env.sql(
                f"UPDATE opportunities SET {col} = '2026-11-12T09:00:00Z' WHERE id = ?",
                (oid,))
            before = score_of(env.row(oid))
            out = env.prepare(oid)
            row = env.row(oid)
            runs = env.runs()
            check(out["outcome"] == "not_open" and out["called"] and not out["scored"]
                  and score_of(row) == before and not env.history(oid)
                  and len(runs) == 1 and "no longer open" in runs[0]["note"],
                  f"{column} set while the model answers: the reply is not stored, "
                  "the score and the history are as they were, and the call that was "
                  "paid for is recorded")


def stale_description_checks() -> None:
    with fresh() as env:
        oid = env.role()
        env.prepare(oid)
        env.sql("UPDATE opportunities SET description_text = ? WHERE id = ?",
                ("A new advert. Rate: £500 per day.\n- Kubernetes certification", oid))
        inner = render_inner(env, oid)
        text = page_text(inner)
        check("The stored description has changed since this role was scored" in text
              and "the asks and the rate line from the earlier one are not shown" not in text
              and "Score the new description" in text
              and "“£700 to £800 per day”" not in text
              and "IEC 62304 and ISO 13485" not in text
              and 'class="mark met"' not in inner and BUTTON.search(inner),
              "a description the page checker has since replaced hides the asks and "
              "the pay quoted from the old one, says so, and offers to score the new")
        out = env.prepare(oid)
        text = page_text(render_inner(env, oid))
        check(out["outcome"] == "scored" and len(CALLS) == 2
              and "Kubernetes certification" in text and "Gap, not on the CV" in text
              and "has changed since" not in text,
              "and scoring it once more shows the asks and the pay of the new one")
    # A prompt that has moved on is not a description that has.
    with fresh() as env:
        oid = env.role()
        env.prepare(oid)
        env.sql("UPDATE opportunities SET score_working = NULL, prompt_version = ?"
                " WHERE id = ?", ("abcd1234", oid))
        text = page_text(render_inner(env, oid))
        check("has changed since this role was scored" not in text
              and "No asks yet" in text and "Scored on the full description" in text,
              "a score made on this very description, whose working has been lost, "
              "under a prompt that has moved on, does not say the description has changed")


def odd_replies_checks() -> None:
    lines = score_item._line_numbers
    check(lines(["²", "٣", "1" * 7, "12 ", " 3", "-4", "5.5", "0x10"]) == [12, 3]
          and lines("²") == [] and lines(["²", 4]) == [4],
          "a superscript, an Arabic-Indic digit, a long run of digits, a sign, a "
          "fraction and hex are not line numbers, and none of them raises")
    reset()
    with captured_stderr():
        blocks = score_item.build_scorer_system(CFG, basis="spec")
    opp = {"company": "Veltrix Diagnostics", "title": "Director of Software",
           "location": "Ghent", "salary_rate": "", "basis": "spec",
           "description": "- IEC 62304 and ISO 13485 in a Class C IVD"}

    def reply_with(cv_lines):
        def hook(call):
            text, usage = _real_claude_call(call["model"], call["system"], call["user"],
                                            max_tokens=call["max_tokens"],
                                            mock_fn=mocks.mock_scorer)
            reply = json.loads(text)
            reply["asks"][0]["cv_lines"] = cv_lines
            return json.dumps(reply), usage
        return hook
    MODEL["hook"] = reply_with(["²", "٣", {"n": 1}, None, "9" * 4000, 13])
    scored, usage, why = score_item.score_opportunity(
        opp, blocks, CFG, mock_fn=mocks.mock_scorer, floors=FLOORS, basis="spec")
    check(why is None and scored["asks"][0]["lines"] == [{"n": 13, "text": FIXTURE_LINES[12]}]
          and len(CALLS) == 1,
          "a reply with odd entries among its CV lines is still a score, with the "
          "line it did cite")
    # A reply that cannot be read after it has been paid for is a failed score with
    # a note, not an exception that loses what it cost.
    reset()
    real = score_item.normalise_asks

    def broken(raw, cv_lines, sources=None):
        raise ValueError("unreadable")
    score_item.normalise_asks = broken
    try:
        with fresh() as env:
            oid = env.role()
            out = env.prepare(oid)
            runs = env.runs()
            check(out["outcome"] == "score_failed" and out["called"] and len(CALLS) == 1
                  and "could not be read (ValueError)" in out["notices"][0]["text"]
                  and "The reply was paid for." in out["notices"][0]["text"]
                  and len(runs) == 1 and runs[0]["items_new"] == 0
                  and "not stored" in runs[0]["note"],
                  "a reply that cannot be read is one paid-for failure with a note, "
                  "recorded in runs, and not mistaken for a scorer that could not be "
                  "reached")
            out = env.prepare(oid)
            check(out["outcome"] == "cooling" and "5 minutes" in out["notices"][0]["text"]
                  and len(CALLS) == 1,
                  "and it is not paid for again for five minutes")
    finally:
        score_item.normalise_asks = real

    # A number that is not a number. An infinity, or an integer too long to be a
    # float, made int() and float() raise OverflowError out of a reply that had
    # been paid for.
    check(score_item._pct(float("inf")) is None and score_item._pct(10 ** 400) is None
          and score_item._pct(float("nan")) is None and score_item._pct("85") == 85
          and score_item._num(10 ** 400) is None and score_item._num(float("inf")) is None
          and score_item._num(float("-inf")) is None and score_item._num("12.5") == 12.5
          and score_item._num(None) is None,
          "an infinity, a number too long to be one and a NaN are no number, and "
          "raise nothing")
    with fresh() as env:
        oid = env.role()

        def infinite(call):
            text, usage = _real_claude_call(call["model"], call["system"], call["user"],
                                            max_tokens=call["max_tokens"],
                                            mock_fn=mocks.mock_scorer)
            return re.sub(r'"cv_match":\s*[0-9.]+', '"cv_match": 1e999', text), usage
        MODEL["hook"] = infinite
        out = env.prepare(oid)
        runs = env.runs()
        check(out["outcome"] == "score_failed" and out["called"] and len(CALLS) == 1
              and "no usable cv match" in out["notices"][0]["text"]
              and "scorer could not be reached" not in out["notices"][0]["text"]
              and "It is not tried again for 5 minutes." in out["notices"][0]["text"]
              and len(runs) == 1 and runs[0]["items_new"] == 0,
              "a reply whose CV match is 1e999 is one paid-for failure with its cost "
              "recorded, not an exception that loses it")

    # Whatever else in a paid-for reply cannot be read, the same.
    real_tier = score_item.derive_tier

    def boom(*args, **kwargs):
        raise RuntimeError("unreadable")
    score_item.derive_tier = boom
    try:
        with fresh() as env:
            oid = env.role()
            out = env.prepare(oid)
            runs = env.runs()
            check(out["outcome"] == "score_failed" and out["called"] and len(CALLS) == 1
                  and "could not be read (RuntimeError)" in out["notices"][0]["text"]
                  and "It is not tried again for 5 minutes." in out["notices"][0]["text"]
                  and len(runs) == 1 and runs[0]["items_new"] == 0,
                  "any exception in reading a full description's reply is one paid-for "
                  "failure with a note, its cost recorded and the five minute wait")
        # A card is not wrapped. It raises as it always did.
        reset()
        with captured_stderr():
            card_blocks = score_item.build_scorer_system(CFG)
        raised = False
        try:
            score_item.score_opportunity(
                {"company": "Veltrix Diagnostics", "title": "Director of Software",
                 "location": "Ghent", "salary_rate": ""}, card_blocks, CFG,
                mock_fn=mocks.mock_scorer, floors=FLOORS)
        except RuntimeError:
            raised = True
        check(raised, "while a card's reply is read as it always was, and raises as it did")
    finally:
        score_item.derive_tier = real_tier


def page_failure_checks() -> None:
    url = lambda jid: f"https://www.linkedin.com/jobs/view/{jid}/"
    # A page that a second try would give again is not asked for again.
    with fresh() as env:
        oid = env.role()
        other = env.role(title="Head of Quality", company="Orbase Diagnostics")
        PAGES[env.jid(oid)] = (200, url(env.jid(oid)),
                               linkedin_page(env.jid(oid), "A Different Job", DESCRIPTION))
        out = env.prepare(oid)
        out2 = env.prepare(oid)
        text = out2["notices"][0]["text"]
        check(len(FETCHES) == 1 and out["notices"][0]["retry"] is False
              and out2["outcome"] == "no_description" and not out2["fetched"]
              and text.startswith("The full description could not be fetched.")
              and "could not match" in text and "not asked for again for 5 minutes" in text
              and out2["notices"][0]["retry"] is False,
              "a page that could not be matched is not asked for again for five "
              "minutes, the second click says so and offers no button that would be "
              "refused")
        out3 = env.prepare(other)
        check(len(FETCHES) == 2 and out3["outcome"] == "scored",
              "and it is remembered for that role only")
        CLOCK[0] += 299
        env.prepare(oid)
        check(len(FETCHES) == 2, "not one second short of the five minutes")
        CLOCK[0] += 2
        env.prepare(oid)
        check(len(FETCHES) == 3, "and asked for again after them")
    # A network that was down is a try again, not a wait.
    with fresh() as env:
        oid = env.role()
        PAGES[env.jid(oid)] = (0, url(env.jid(oid)), "")
        a = env.prepare(oid)
        PAGES[env.jid(oid)] = (200, url(env.jid(oid)), linkedin_page(
            env.jid(oid), "Director of Software", DESCRIPTION))
        b = env.prepare(oid)
        check(len(FETCHES) == 2 and a["notices"][0]["retry"] is True
              and b["outcome"] == "scored",
              "a network that was down is asked again at once, with a button for it")
    # A page opened again does not offer a button that its click would refuse.
    with fresh() as env:
        oid = env.role()
        PAGES[env.jid(oid)] = (200, url(env.jid(oid)),
                               linkedin_page(env.jid(oid), "A Different Job", DESCRIPTION))
        env.prepare(oid)
        inner = render_inner(env, oid)
        text = page_text(inner)
        check("The full description could not be fetched" in text
              and "could not match" in text and "5 minutes" in text
              and not BUTTON.search(inner)
              and 'data-run="1"' not in render_page(env, oid, go=True),
              "a page opened again inside the five minutes says why nothing can be "
              "fetched, offers no button, and does not start even from the click's "
              "own address")
        CLOCK[0] += 301
        inner = render_inner(env, oid)
        check(BUTTON.search(inner) is not None
              and "could not match" not in page_text(inner),
              "and the button is back when they are over")
    # A 429 is every role's wait, and a role that already has its description is
    # not waiting for LinkedIn.
    with fresh() as env:
        a = env.role()
        b = env.role(title="Head of Quality", company="Orbase Diagnostics")
        c = env.role(title="Regulatory Lead", company="Fenix Diagnostics", page=False,
                     description_text="- IEC 62304 experience")
        PAGES[env.jid(a)] = (429, url(env.jid(a)), "")
        env.prepare(a)
        shown = {name: render_inner(env, oid_) for name, oid_ in (("a", a), ("b", b), ("c", c))}
        check(all("429" in page_text(shown[k]) and not BUTTON.search(shown[k])
                  for k in ("a", "b"))
              and BUTTON.search(shown["c"]) is not None
              and "429" not in page_text(shown["c"]),
              "after a 429 no role that wants a page is offered a button for ten "
              "minutes, and a role that has its description is not held up by it")
        CLOCK[0] += check_jobs.BACKOFF_SECONDS + 1
        check(all(BUTTON.search(render_inner(env, oid_)) for oid_ in (a, b)),
              "and each is offered one again after them")


def memo_key_checks() -> None:
    """A failure that is remembered, and a reply that is held, answer one question:
    this role, this description, this prompt, this CV."""
    noisy = DESCRIPTION + "<p>RADAR-NOISE</p>"
    with fresh() as env:
        oid = env.role(description=noisy)
        env.prepare(oid)
        env.sql("UPDATE opportunities SET description_text = ? WHERE id = ?",
                ("A new advert.\n- Kubernetes certification", oid))
        check(BUTTON.search(render_inner(env, oid)) is not None,
              "a page whose description has changed offers its button, whatever the "
              "last description's failure")
        out = env.prepare(oid)
        check(out["outcome"] == "scored" and len(CALLS) == 2,
              "a failure is remembered for that version of the description, and a "
              "new version may be tried at once")
    with fresh() as env:
        oid = env.role(description=noisy)
        env.prepare(oid)
        real = radar_common.prompt_version
        radar_common.prompt_version = lambda name="scorer.md": "feedbeef"
        try:
            shown = render_inner(env, oid)
            out = env.prepare(oid)
        finally:
            radar_common.prompt_version = real
        check(BUTTON.search(shown) is not None and len(CALLS) == 2
              and out["outcome"] == "score_failed",
              "and for that prompt, a new one may be tried at once")


def fetch_lock_checks() -> None:
    """Two roles clicked together ask LinkedIn one after the other, never together."""
    gate = threading.Lock()
    live = [0]
    peak = [0]

    def slow(url):
        with gate:
            live[0] += 1
            peak[0] = max(peak[0], live[0])
        time.sleep(0.25)
        with gate:
            live[0] -= 1

    with fresh() as env:
        a = env.role()
        b = env.role(title="Head of Quality", company="Orbase Diagnostics")
        FETCH_HOOK["fn"] = slow
        pool = [threading.Thread(target=env.prepare, args=(x,)) for x in (a, b)]
        for t in pool:
            t.start()
        for t in pool:
            t.join(timeout=60)
        check(len(FETCHES) == 2 and peak[0] == 1,
              "two roles clicked at once ask LinkedIn one after the other, never "
              f"together (most at once: {peak[0]})")


def fetch_spacing_checks() -> None:
    slept: list = []
    real = prep._sleep
    prep._sleep = lambda seconds: slept.append(round(seconds, 3)) if seconds > 0 else None
    try:
        with fresh() as env:
            a = env.role()
            b = env.role(title="Head of Quality", company="Orbase Diagnostics")
            c = env.role(title="Regulatory Lead", company="Fenix Diagnostics")
            env.prepare(a)
            check(slept == [], "the first page request waits for nobody")
            CLOCK[0] += 3
            env.prepare(b)
            check(slept == [round(check_jobs.SPACING_SECONDS[0] - 3, 3)],
                  "a second one three seconds later waits out the rest of the page "
                  f"checker's eight ({slept})")
            del slept[:]
            CLOCK[0] += check_jobs.SPACING_SECONDS[0] + 1
            env.prepare(c)
            check(slept == [], "and one that comes after the gap does not wait")
    finally:
        prep._sleep = real


# --------------------------------------------------------------- the fetch

def fetch_reuse_checks() -> None:
    """The fetch is the page checker's own: its user agent, no cookie, no login."""
    import urllib.request as ur
    calls: list[dict] = []

    class Resp:
        status = 200

        def __init__(self, url):
            self.url = url

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def read(self, _n=-1):
            return linkedin_page("4200000009", "Director of Software",
                                 DESCRIPTION).encode("utf-8")

        def geturl(self):
            return self.url

    def fake_urlopen(req, timeout=None):
        calls.append({"url": req.full_url, "method": req.get_method(),
                      "data": req.data, "timeout": timeout,
                      "headers": {k.lower(): v for k, v in req.header_items()}})
        return Resp(req.full_url)

    with fresh() as env:
        oid = env.role(jid=4200000009, page=False)
        real_urlopen = ur.urlopen
        ur.urlopen = fake_urlopen
        os.environ["RADAR_MOCK"] = "0"
        check_jobs.fetch_job_page = _real_fetch
        conn = radar_common.get_db(env.db)
        try:
            row = dict(conn.execute("SELECT * FROM opportunities WHERE id = ?",
                                    (oid,)).fetchone())
            out = {"notices": [], "outcome": None, "fetched": False}
            with no_outside_network() as refused:
                text = prep._fetch_and_store(conn, row, out)
        finally:
            conn.close()
            ur.urlopen = real_urlopen
            os.environ["RADAR_MOCK"] = "1"
            check_jobs.fetch_job_page = fake_fetch
        check(not refused,
              "and no name outside this machine was looked up while the real fetch "
              f"code ran ({refused})")
        sent = calls[0] if calls else {}
        headers = sent.get("headers", {})
        check(len(calls) == 1 and sent.get("method") == "GET"
              and sent.get("data") is None
              and sent.get("url") == "https://www.linkedin.com/jobs/view/4200000009/",
              "one anonymous GET of the public job page, by id")
        check(headers.get("user-agent") == check_jobs.CHROME_UA
              and headers.get("accept-encoding") == "identity"
              and sent.get("timeout") == check_jobs.FETCH_TIMEOUT,
              "with the page checker's user agent, its identity encoding and its "
              "own timeout")
        check(not ({"cookie", "authorization", "x-li-lang", "csrf-token"} & set(headers)),
              "carrying no cookie, no token and no login")
        check(text.startswith("About the role") and out["fetched"]
              and env.row(oid)["description_text"] == text,
              "and the description it read is stored")

    # The page checker stores the date beside the text it stores, so a date on
    # the page is never older than the words.
    with fresh() as env:
        oid = env.role(page=False)
        conn = radar_common.get_db(env.db)
        try:
            row = dict(conn.execute("SELECT * FROM opportunities WHERE id = ?",
                                    (oid,)).fetchone())
            page = {"description": "A role.", "employment_type": None, "pay": None,
                    "pay_from": None}
            check_jobs.apply_page(conn, row, page, FLOORS, CFG, write=True,
                                  thresholds={"pass": 70, "floor": 40})
            conn.commit()
            stored = dict(conn.execute(
                "SELECT description_text, description_fetched_at FROM opportunities"
                " WHERE id = ?", (oid,)).fetchone())
        finally:
            conn.close()
        check(stored["description_text"] == "A role."
              and ISO.fullmatch(stored["description_fetched_at"] or "") is not None,
              "the page checker's own write of a description now stores the date "
              "beside it")


# ---------------------------------------------------------------- the page

def page_checks() -> None:
    with fresh() as env:
        oid = env.role()
        before = env.dump()
        go = render_page(env, oid, go=True)
        plain = render_page(env, oid, go=False)
        button = BUTTON.search(plain)
        end = plain.index("</button>", button.start())
        words = page_text(plain[button.start():end])
        check(go == plain and 'data-run' not in plain
              and '<p class="notice work" data-pa-working hidden' in plain
              and len(BUTTON.findall(plain)) == 1
              and words.strip() == "Fetch and score the full description"
              and plain[end:].startswith('</button><span class="cost">About 3 cents, 1 call</span>'),
              "opened from the Jobs link or any other way, the page is the same: it starts "
              "nothing, and offers one button with its cost beside it in the short form "
              f"({words.strip()!r})")
        check("never more than about 15 cents" not in page_text(plain)
              and "A fetch that fails costs nothing." not in page_text(plain)
              and re.search(r'<div class="pa-strip"><span class="strip-t">[^<]+</span><span class="fetch">', plain),
              "the long cost paragraph is gone: the button sits in the description's top strip")
        for _ in range(5):
            render_page(env, oid, go=True)
        check(env.dump() == before and not FETCHES and not CALLS,
              "and opening it, however often and however it is opened, writes nothing, "
              "fetches nothing and calls nothing")

        env.prepare(oid)
        done = render_page(env, oid, go=True)
        check(not BUTTON.search(done)
              and '<span class="strip-t">Scored on the full description</span></div>' in done
              and "so there is no fetch button" not in page_text(done),
              "once the role is scored on the full description there is no button, and the "
              "strip says so with no explanation")
        inner = render_inner(env, oid)
        text = page_text(inner)
        for needle in ("Scored on the full description", "Full description", "Pass mark",
                       " Met ", " Partly ", "Gap, not on the CV",
                       "IEC 62304 and ISO 13485 in a Class C IVD",
                       "Leadership of an FDA submission", "Kubernetes certification",
                       "RADAR-UNANCHORED claim of ten years of Rust",
                       "4 asks , 2 met , 1 partly , 1 gap", "About the role"):
            if needle not in text:
                check(False, f"the page shows {needle!r}")
                break
        else:
            check(True, "the page shows where the score came from, each ask with its mark "
                        "as a word, the counts and the description")
        check(not any(w in text for w in ("✓", "✗", "◐", "Basis:", "by mock", "On the card:",
                                          "without a CV line")),
              "no tick or cross characters, no Basis tag, no how-it-was-made line")
        figs = part(inner, "score")
        tiles = re.findall(r'<div class="gate gate-(\w+) ', figs)
        # The card states no pay, so Rate is not stated, never a pass.
        check(tiles == ["sector", "cv", "location", "rate"]
              and page_text(figs).count(" Passes ") == 3 and page_text(figs).count(" Not stated ") == 1
              and "S C L R" not in page_text(figs) and "<table" not in figs,
              "the gates are four tiles, Sector, CV match, Location and Rate, each with its "
              "status in words, and no table of letters")
        check('data-fig="spec"' in figs and '<span class="gate-num num">93</span>' in figs
              and '<span class="src-pill">Full description</span>' in figs
              and "Pass mark 70" in page_text(figs) and '<span class="gate-num num">80</span>' not in figs,
              "CV match shows the full description's score at 28px with its pill and the pass "
              "mark, not the card's")
        cited = cited_lines(inner)
        check(set(cited) == {(13, FIXTURE_LINES[12]), (16, FIXTURE_LINES[15])}
              and "marked met or partly with no CV line that exists" in text,
              "each met or partly note carries the CV lines that evidence it, by number and "
              "with their text, and the one with none is listed apart")
        check("“£700 to £800 per day”" in text,
              "the rate line quotes the advert's own words")
        check(FIXTURE_LINES[32] not in text and "Alex Rennie" not in text
              and FIXTURE_LINES[6] not in text,
              "and no CV line that was not cited is in the parts beside the sheet")
        check(not BUTTON.search(inner), "with nothing pending there is no button")

        CV_LABEL[0] = "cv-test-2.md"
        text = page_text(render_inner(env, oid))
        check("is not scored again from this page" not in text and "Scored on the full description" in text,
              "a CV that has changed since the score explains nothing: the strip still says "
              "what the score was made on")
        real_version = radar_common.prompt_version
        radar_common.prompt_version = lambda name="scorer.md": "ffffffff"
        try:
            text = page_text(render_inner(env, oid))
        finally:
            radar_common.prompt_version = real_version
        check("the prompt has changed since" not in text and "Scored on the full description" in text,
              "and nor does a prompt that has")

        CV_LABEL[0] = "cv-test-1.md"
        before = prep.load_working(env.row(oid))
        env.sql("UPDATE opportunities SET scored_at = ? WHERE id = ?",
                ("2026-11-12T12:34:56Z", oid))
        text = page_text(render_inner(env, oid))
        check(before is not None and prep.load_working(env.row(oid)) is None
              and 'class="mark met"' not in render_inner(env, oid) and "No asks yet" in text,
              "a working whose date is not the date of the score the row holds is "
              "not shown, even beside another score made on a description")

    with fresh() as env:
        reed = env.role(page=False, source="reed-alert",
                        source_url="https://www.reed.co.uk/jobs/director/55555")
        linked = env.role()
        inner = render_inner(env, reed)
        text = page_text(inner)
        check("The full description could not be fetched. This advert's link is not "
              "a LinkedIn job page" in text and "made from the advert card" in text
              and "Nothing was charged." in text
              and "Not stored yet." in text and "No asks yet" in text
              and not BUTTON.search(inner),
              "an advert that is not a LinkedIn page says on a plain open that its "
              "full description could not be fetched and why, that nothing was "
              "charged, with no button to try")
        twice = page_text(render_inner(env, reed, notices=[
            {"kind": "fetch", "text": prep.fetch_failed_text(prep.NOT_LINKEDIN_WHY),
             "retry": False}]))
        check(twice.count("could not be fetched") == 1,
              "and says it once when a click has said it already")
        text = page_text(render_inner(env, linked))
        check("could not be fetched" not in text and "Not stored yet." in text
              and BUTTON.search(render_inner(env, linked)),
              "while an advert that can be fetched claims no failure before one is tried")
        stored = env.role(page=False, description_text="- IEC 62304 experience")
        inner = render_inner(env, stored)
        text = page_text(inner)
        check("Not read yet." not in text
              and "No asks yet." in text and "Score the full description" in text
              and "Scored on the advert card" in text,
              "and one with a description stored that has not been scored says the "
              "pay and the asks come once it is, and offers to score it")

    with fresh() as env:
        oid = env.role(description="<p>Join us. We build medical device software.</p>"
                                   "<p>- IEC 62304 experience</p>")
        env.prepare(oid)
        rate = rate_tile(render_inner(env, oid))
        check(rate and "“" not in rate and "names no pay" not in page_text(rate),
              "an advert that names no pay quotes nothing on the Rate tile, and explains nothing")
    with fresh() as env:
        oid = env.role(description="<p>A medical device team.</p>"
                                   "<p>Salary: Competitive salary and benefits.</p>")
        env.prepare(oid)
        check("“Competitive salary”" in page_text(rate_tile(render_inner(env, oid))),
              "and one that says competitive is quoted on the Rate tile as it says it")
    with fresh() as env:
        oid = env.role(description="<p>A medical device team.</p><p>RADAR-BADQUOTE</p>")
        env.prepare(oid)
        text = page_text(render_inner(env, oid))
        check("£999" not in text and "“" not in rate_tile(render_inner(env, oid))
              and "names no pay" not in text,
              "a quote the advert does not carry is not shown, and the page does "
              "not claim the advert names none either")
    with fresh() as env:
        oid = env.role(description="<p>A medical device team. RADAR-NOQUOTE</p>"
                                   "<p>Rate: £650 per day, inside IR35.</p>")
        env.prepare(oid)
        working = prep.load_working(env.row(oid))
        text = page_text(render_inner(env, oid))
        check(working is not None and working["rate_quote_from"] == "disagrees"
              and "“£650 per day”" not in rate_tile(render_inner(env, oid))
              and "names no pay" not in text,
              "a scorer that reports no pay over an advert with a figure and a period is "
              "not quoted as the advert's rate line, and never shown as the advert naming none")

    with fresh() as env:
        evil = ("- <img src=x onerror=alert(1)>\n<script>alert(2)</script>\n"
                "£700 per day")
        oid = env.role(page=False, title="<b>Boss</b>", company="A&B <i>Ltd</i>",
                       description_text=evil)
        real_cv = score_item.load_cv_text
        score_item.load_cv_text = lambda config: ("<i>Led</i> everything\n", "x")

        def hostile(call):
            text, usage = _real_claude_call(call["model"], call["system"], call["user"],
                                            max_tokens=call["max_tokens"],
                                            mock_fn=mocks.mock_scorer)
            reply = json.loads(text)
            reply["gate_sector_note"] = "<script>alert(3)</script>"
            reply["asks"].append({"ask": "<svg onload=alert(4)>", "status": "met",
                                  "cv_lines": [1], "sentence": "<b>not in the advert</b>"})
            return json.dumps(reply), usage
        MODEL["hook"] = hostile
        try:
            out = env.prepare(oid)
            page = render_page(env, oid)
        finally:
            score_item.load_cv_text = real_cv
        check(out["outcome"] == "scored"
              and "<script>alert" not in page and "<img src=x" not in page
              and "<svg onload" not in page and "<i>Led</i>" not in page
              and "<b>Boss</b>" not in page and "A&B <i>" not in page
              and "&lt;script&gt;alert(2)" in page and "&lt;script&gt;alert(3)" in page
              and "&lt;img src=x onerror=alert(1)&gt;" in page
              and "&lt;b&gt;Boss&lt;/b&gt;" in page,
              "the description, a gate note, the title and the company are escaped, whoever "
              "wrote them")
        check('<p class="notice warn pa-unlaid">Save your master CV on the CV page to make a copy '
              'for this role. <a class="plain" href="/cv">Open CV</a></p>' in page
              and 'id="cv-pane"' not in page and '<span class="tally" data-pa-tally>' not in page
              and 'data-cv-act="save" disabled>Save copy' not in page,
              "with the master CV not in the editor's layout the Tailored CV column is one "
              "caution line and the Open CV link, nothing else")

    with fresh() as env:
        oid = env.role()
        inner = render_inner(env, oid, notices=[
            {"kind": "fetch", "text": "The full description could not be fetched. <b>x</b>",
             "retry": True}])
        check("&lt;b&gt;x&lt;/b&gt;" in inner and len(BUTTON.findall(inner)) == 1
              and "About 3 cents, 1 call: Try again" in page_text(inner),
              "a notice is escaped, and one that can be retried carries its own button, "
              "with its cost, so the page does not offer a second")
        inner = render_inner(env, oid, notices=[
            {"kind": "score", "text": "The scorer answered, but the score could not be "
             "stored yet because the database was busy.", "retry": True, "free": True}])
        check(len(BUTTON.findall(inner)) == 1 and "Try again (no charge)" in page_text(inner)
              and "About 3 cents" not in page_text(inner),
              "while a Try again that stores a reply already paid for says it costs "
              "nothing, and names no cost")


def rate_tile(html_text: str) -> str:
    """The Rate gate's tile."""
    found = re.search(r'<div class="gate gate-rate .*?</span></div>', html_text, re.S)
    return found.group(0) if found else ""


def look_checks() -> None:
    """The page in the shared look (owner, 18 Nov): a header card, four gate
    tiles, and the description and the tailored CV side by side."""
    import page_frame
    css = prepare_page.PREPARE_CSS
    with canonical_master() as master, fresh() as env:
        oid = env.role(description=DESCRIPTION + "<p>We are an equal opportunity employer and "
                       "welcome applicants from all backgrounds.</p>")
        env.prepare(oid)
        prep.open_copy(oid, env.db, CFG)
        page = render_page(env, oid)
        main = page[page.index("<main"):]
        check(main.index('<p class="pa-back"><a class="plain" href="/jobs">Back to Jobs</a></p>')
              < main.index('class="card g-jobs glow-head pa-head"'),
              "a plain Back to Jobs link above the header card, which glows purple")
        head = part(render_inner(env, oid), "head")
        top = head[:head.index('<p class="ph-facts">')]
        check('<span class="gchip g-jobs"' in top and "<h1>Director of Software</h1>" in top
              and 'class="tier-pill t-top">Top prospect</span>' in top
              and re.search(r'<a class="plain" href="https://www\.linkedin\.com/jobs/view/\d+/" '
                            r'target="_blank" rel="noopener noreferrer">Open the advert on LinkedIn', top)
              and '<button type="button" class="btn btn-solid" id="pa-apply" data-pa-apply' in top
              and ".ph-top h1{font:600 24px/32px" in css
              and ".btn-solid{background:#a79cf0;border-color:#a79cf0;color:#15122e" in css,
              "line one: chip, the title at 24px/600, the tier pill, the advert link and Mark "
              "applied as the one solid purple button")
        facts = re.search(r'<p class="ph-facts">(.*?)</p>', head, re.S).group(1)
        check(facts.startswith('<span class="dv"><span class="dv-in">')
              and facts.count('<span class="dv-i">') == 4 and "Veltrix Diagnostics" in facts
              and "First seen" in facts and "\u00b7" not in facts and "fact-rule" not in facts,
              "line two: company, place, source and first seen, with the shared divider")
        check(re.findall(r'</span>([A-Za-z ]+)</li>', head[head.index('class="stages"'):])
              == ["Preparing", "Applied", "In conversation", "Interviewing", "Offer"]
              and '<span class="pa-app-l" id="pa-app-l">Application</span>' in head
              and 'class="plain pa-board" href="/jobs?show=applied' in head
              and ".stages li.is-reached .dot{background:var(--group-jobs)" in css
              and ".pa-app{" in css and "border-top:1px solid var(--border-subtle)" in css.split(".pa-app{", 1)[1].split("}", 1)[0],
              "line three, above a hairline: Application, the five stages as dots filled purple "
              "when reached, and the applications board link")
        score = part(render_inner(env, oid), "score")
        check(score.count('<div class="gate gate-') == 4 and "<table" not in score
              and ".gate-tiles{display:grid;grid-template-columns:repeat(4,minmax(0,1fr))" in css
              and "@media (max-width:899.98px){.gate-tiles{grid-template-columns:repeat(2,minmax(0,1fr))}}" in css
              and "479.98px" not in css
              and ".gate-num{font:600 28px/36px" in css and not re.search(r'card[^"]*"[^>]*>\s*<div class="gate-tiles"', score),
              "four gate tiles in one row, two by two under 900px, not in an outer card, the CV "
              "figure at 28px")
        phone = css.split("@media (max-width:599.98px){", 1)[1].split("\n}", 1)[0] if "@media (max-width:599.98px){" in css else ""
        check(".gate-tiles{display:block;border:1px solid var(--border-subtle);border-radius:12px" in phone
              and 'grid-template-areas:"chip name num status" "note note note note"' in phone
              and "padding:12px 14px" in phone and ".gate + .gate{border-top:1px solid var(--border-subtle)}" in phone
              and ".gate-num{grid-area:num;margin-left:12px;font:600 17px/20px" in phone,
              "under 600px the four gates are one card of compact rows with hairlines between: icon "
              "and name at the left, the status at the right, the reason under, the CV score at 17px/600")
        check('<details class="pa-why card g-jobs glow-faint"><summary>Why this score</summary>' in score,
              "Why these scores is one fold under the tiles, Why this score")
        adv = part(render_inner(env, oid), "advert")
        check('<template data-part="advert"><div class="pa-strip"><span class="strip-t">Scored on the full description</span></div>' in adv
              and '<details class="advert-rest"><summary>Rest of the advert</summary>' in adv
              and "equal opportunity employer" in adv.split("advert-rest", 1)[1],
              "the description's strip says what it was scored on, and boilerplate folds under "
              "Rest of the advert as on Jobs")
        check('<span class="gchip g-cv"' in main and 'class="card g-cv glow-faint pa-card pa-cvcard"' in main
              and '<h2 class="sec-title" id="cv-h">Tailored CV</h2><button type="button" class="btn btn-plain '
                  'sec-link" data-cv-act="save" disabled>Save copy</button>' in main
              and '<span class="gchip g-jobs"' in main.split('id="adv-h"', 1)[0][-900:],
              "the Tailored CV takes the CV's rose chip and glow, with Save copy at the right of "
              "its title; the description stays purple")
        work = part(render_inner(env, oid), "workhead")
        check('<span class="tally dv" data-pa-tally><span class="dv-in"><b class="dv-i">4 asks</b>' in work
              and 'fact-rule' not in work
              and 'id="pa-pages">1 page, limit is 2</span>' in work
              and ".pill.is-over{" in css and "var(--caution)" in css.split(".pill.is-over{", 1)[1].split("}", 1)[0],
              "the CV's strip: the asks summary and the pages pill, amber when over the limit")
        check("@media (min-width:1024px){.pa-cols{grid-template-columns:minmax(0,1fr) minmax(0,1fr)}}" in css
              and "1800px" not in css and ".rail" not in css,
              "two equal columns from 1024px, stacked below; no three-column wide layout")
        for gone in ("Single-key shortcuts", "aria-keyshortcuts", "<kbd", "Opens in a new tab. Radar never",
                     "Basis:", "Rate line", "S C L R", "Why these scores", "Esc is Cancel"):
            if gone in page:
                check(False, f"the page has no {gone!r}")
                break
        else:
            check(True, "no M key or hint, no shortcuts switch, no new-tab sentence, no Basis tag, "
                        "no rate line panel, no gate letters, no Esc line")
        check('<dialog class="pa-dialog card" id="pa-apply-dialog"' in page and "never sends" not in page,
              "Mark applied's dialog is a shared card")
        check(".g-cv{--g:var(--group-cv-rgb);--gc:var(--group-cv)}" in page_frame.GROUPS_CSS
              and "--group-cv:#e88fb4; --group-cv-rgb:232 143 180;" in page_frame.FRAME_CSS,
              "rose joins page_frame's group colours")
    with fresh() as env:
        oid = env.role(page=False, description_text="- IEC 62304 experience")
        adv = part(render_inner(env, oid), "advert")
        check(re.search(r'<template data-part="advert"><div class="pa-strip"><span class="strip-t">Scored on the advert card</span>'
                       r'<span class="fetch"><button type="button" class="btn" data-pa-fetch>'
                       r'<span class="lbl">Score the full description</span></button>'
                       r'<span class="cost">About 3 cents, 1 call</span></span></div>', adv),
              "not scored on the full description: the strip carries Score the full description "
              "with its cost beside it")
        tile = re.search(r'<div class="gate gate-cv .*?</span></div>', part(render_inner(env, oid), "score"), re.S)
        check(tile and "Full description" not in tile.group(0)
              and '<span class="gate-num num">80</span>' in tile.group(0),
              "and CV match shows the card's score, with no Full description pill")


def part(html_text: str, name: str) -> str:
    """One part of the page, as a press's answer carries it."""
    start = html_text.index(f'<template data-part="{name}">')
    return html_text[start:html_text.index("</template>", start)]


def cited_lines(html_text: str) -> list:
    """Every (number, text) the margin notes cite, from their data-cites."""
    import html as htmllib
    out = []
    for raw in re.findall(r'data-cites="([^"]*)"', html_text):
        out += [(c["n"], c["t"]) for c in json.loads(htmllib.unescape(raw))]
    return out


# ------------------------------------------------- the final page, 15 Nov

CANON = []


@contextlib.contextmanager
def canonical_master():
    """The fixture CV in the editor's layout, so a copy is made and edited."""
    import cv_doc
    real = score_item.load_cv_text
    text = cv_doc.render(cv_doc.load_doc(FIXTURE_CV))
    score_item.load_cv_text = lambda config: (text, "test/fixtures/profile_snapshot.md")
    CANON[:] = [text]
    try:
        yield text
    finally:
        score_item.load_cv_text = real


SENTENCE_ADVERT = (
    "<p>About the role</p>"
    "<p>We are hiring a Head of Software Quality for a medical device business.</p>"
    "<p>What you will bring</p>"
    "<p>- IEC 62304 and ISO 13485 in a Class C IVD</p>"
    "<p>- RADAR-BADSENTENCE Leadership of an FDA submission</p>"
    "<p>- RADAR-NOSENTENCE Kubernetes certification</p>"
    "<p>- RADAR-CUTSENTENCE Experience of ISO 14971</p>"
    "<p>Pay</p><p>£700 to £800 per day, outside IR35.</p>")


def sentence_checks() -> None:
    """Each ask's advert sentence, kept only where the stored description has
    it word for word, by the very rule the reasons' quotes are held to."""
    with fresh() as env:
        oid = env.role(description=SENTENCE_ADVERT)
        env.prepare(oid)
        asks = prep.load_working(env.row(oid))["asks"]
        by = {a["ask"].split(" ")[0]: a for a in asks}
        check(by["IEC"]["sentence"] == "IEC 62304 and ISO 13485 in a Class C IVD"
              and by["IEC"]["sentence_dropped"] is None,
              "a sentence the description has word for word is kept, as the description's "
              "own characters")
        check(by["RADAR-BADSENTENCE"]["sentence"] is None
              and by["RADAR-BADSENTENCE"]["sentence_dropped"] == "not_found"
              and by["RADAR-NOSENTENCE"]["sentence"] is None
              and by["RADAR-NOSENTENCE"]["sentence_dropped"] == "empty"
              and by["RADAR-CUTSENTENCE"]["sentence"] is None
              and by["RADAR-CUTSENTENCE"]["sentence_dropped"] == "not_found",
              "one the description does not hold, none at all, and one cut part way "
              "through its last word are not kept, and the reason is recorded")
        check(len(asks) == 4 and all(a["status"] in ("met", "partly", "missing") for a in asks),
              "and every ask is kept either way")
        text = page_text(render_inner(env, oid))
        check("“IEC 62304 and ISO 13485 in a Class C IVD”" in text
              and "forty engineers" not in text
              and "RADAR-BADSENTENCE Leadership of an FDA submission The advert sentence "
                  "was not found word for word, so none is quoted." in text,
              "the page quotes the kept sentence, and shows an ask whose sentence was "
              "not found by its words, with no quoted sentence")
        adv = part(render_inner(env, oid), "advert")
        check('class="ask ' in adv and 'id="adv-a1"' in adv
              and "forty engineers" not in adv and adv.count('class="ask ') == 1,
              "and underlines in the advert only the sentence it found there")
    # The control: the same reply through normalise_asks with the check taken
    # out keeps the sentence that is not in the advert. So the check, and only
    # the check, is what drops it.
    cv_lines = FIXTURE_LINES
    reply = [{"ask": "Lead forty", "status": "missing", "cv_lines": [],
              "sentence": "You will be expected to lead a team of forty engineers."}]
    kept, _d = score_item.normalise_asks(reply, cv_lines, ["We want a quality lead."])
    real = score_item._hold_quote
    score_item._hold_quote = lambda quote, sources: (quote, None)
    try:
        loose, _d = score_item.normalise_asks(reply, cv_lines, ["We want a quality lead."])
    finally:
        score_item._hold_quote = real
    check(kept[0]["sentence"] is None and loose[0]["sentence"] is not None,
          "the control: with the quote check taken out the sentence the advert does not "
          "hold would be kept, so the check is what drops it")
    src = (REPO_ROOT / "scripts" / "score_item.py").read_text(encoding="utf-8")
    body = src[src.index("def normalise_asks("):src.index("def quote_sources(")]
    check("_hold_quote(" in body and "find_verbatim(" not in body
          and src.count("def _hold_quote(") == 1,
          "normalise_asks holds the sentence with the reasons' own _hold_quote, and keeps "
          "no second copy of the rule")
    with fresh() as env:
        oid = env.role(description=SENTENCE_ADVERT)
        env.prepare(oid)
        sent = [c for c in CALLS if "spec" in c["user"] and "description" in c["user"]]
        system = " ".join(" ".join(str(b.get("text", "")) for b in sent[0]["system"]
                                   if isinstance(b, dict)).split()) if sent else ""
        check(bool(sent) and "give sentence, the sentence of the description the ask comes "
              "from, copied character for character, 25 words or fewer" in system,
              "the full description call asks for each ask's sentence")


def tailored_never_on_jobs_checks() -> None:
    """The copy's score is the copy's: never written to the Jobs row."""
    with canonical_master() as master, fresh() as env:
        oid = env.role()
        env.prepare(oid)
        prep.open_copy(oid, env.db, CFG)
        row_before = env.row(oid)
        first = next(l for l in cv_store.cv_lines(master) if l and not l.startswith("#"))
        copy_text = master.replace(first, first + " and its software file", 1)
        out = prep.rescore_copy(oid, copy_text, env.db, CFG)
        row_after = env.row(oid)
        record = __import__("tailored_cv").read_score(__import__("tailored_cv").for_row(
            env.conn(), env.row(oid)))
        check(out["outcome"] == "scored" and record is not None
              and row_after == row_before,
              "Rescore role stores the copy's score on the copy, and the opportunities row "
              "is byte for byte as it was: no column of the Jobs row moves")
        hist = env.history(oid)
        check(hist[-1]["event"] == "tailored" and hist[-1]["cv_version"].startswith("tailored-"),
              "the history keeps it marked tailored, apart from the role's own scores")
        with pointed_at(env.db):
            jobs = serve_dashboard.render_jobs(oid, {"part": ["role"]})[1].decode("utf-8")
        figs = part(render_inner(env, oid), "workhead")
        check(f'<span class="pill" data-fig="copy">This copy <span class="num">{record["cv_match"]}</span>' in figs
              and "never written to Jobs" not in page_text(figs)
              and f"{row_before['cv_match']}" in jobs,
              "the page shows the copy's score as this page's only, and the Jobs row "
              "still has the role's own")
    src = (REPO_ROOT / "scripts" / "prepare_application.py").read_text(encoding="utf-8")
    store = src[src.index("def _store_tailored("):]
    store = store[:store.index("\ndef ", 10)] if "\ndef " in store[10:] else store
    check("UPDATE opportunities" not in store and "opportunities SET" not in store,
          "and the code that stores it has no statement that writes the opportunities table")


def board_store_checks() -> None:
    """Save CV puts the role in Preparing, Mark applied in Applied, through the
    board's own store (applications.on_saved, stamp_applied, on_applied)."""
    import applications
    with canonical_master() as master, fresh() as env:
        oid = env.role()
        prep.open_copy(oid, env.db, CFG)
        c = env.conn()
        try:
            check(applications.get(c, applications.role_ref(env.row(oid))) is None,
                  "a role with a copy and no save is not on the board")
        finally:
            c.close()
        with serving(env.db) as port:
            status, got, _h = post(port, "/prepare/cv/save", {"id": oid, "text": master})
            c = env.conn()
            try:
                app = applications.get(c, applications.role_ref(env.row(oid)))
                events = [dict(e) for e in c.execute(
                    "SELECT * FROM application_events WHERE application_id = ? ORDER BY id",
                    (app["id"],))] if app else []
            finally:
                c.close()
            check(status == 200 and got.get("outcome") == "saved" and app
                  and app["stage"] == "preparing" and app["stage_by"] == "radar"
                  and [(e["kind"], e["to_stage"], e["actor"]) for e in events]
                  == [("stage", "preparing", "radar")],
                  "Save CV over HTTP puts the role in Preparing on the board, by Radar, with "
                  "the event recorded")
            app_part = part(got["html"], "head")
            check('<li class="is-reached" aria-current="step"><span class="dot" aria-hidden="true"></span>Preparing'
                  in app_part and app_part.count('class="is-reached"') == 1
                  and 'href="/jobs?show=applied#app-' in app_part,
                  "and the page it hands back shows Preparing reached, filled, in the header's "
                  "stages, with a link to the item on the board")
            status, got, _h = post(port, "/apply", {"id": oid})
            row = env.row(oid)
            c = env.conn()
            try:
                app = applications.get(c, applications.role_ref(row))
            finally:
                c.close()
            check(status == 200 and got.get("ok") and row["applied_at"]
                  and row["applied_cv"] == env_saved_name(env, oid)
                  and app["stage"] == "applied",
                  "Mark applied, the page's POST /apply, stamps the role with the saved CV "
                  "and moves it to Applied")
            page = render_page(env, oid)
            check('aria-current="step"><span class="dot" aria-hidden="true"></span>Applied' in page
                  and re.search(r"<button[^>]*data-pa-undo", page)
                  and not re.search(r"<button[^>]*data-pa-apply", page)
                  and "aria-keyshortcuts" not in page and '<kbd' not in page,
                  "the page then shows Applied reached, with Undo, no key, and no Mark applied")
            status, got, _h = post(port, "/unapply", {"id": oid})
            c = env.conn()
            try:
                app = applications.get(c, applications.role_ref(env.row(oid)))
            finally:
                c.close()
            check(status == 200 and env.row(oid)["applied_at"] is None
                  and app["stage"] == "preparing",
                  "and Undo takes it back to Preparing, the CV still saved")
    src = (REPO_ROOT / "scripts" / "prepare_page.py").read_text(encoding="utf-8")
    check("INSERT" not in src and "UPDATE" not in src and "applications.get(" in src,
          "the page only reads the board's store; the writes are the board's own")


def env_saved_name(env, oid):
    c = env.conn()
    try:
        found = c.execute("SELECT saved_name FROM tailored_cvs").fetchone()
        return found["saved_name"] if found else None
    finally:
        c.close()


def notes_checks() -> None:
    """The margin notes: gaps first, above the sheet; each note beside the line
    that backs it up, in the order of the sheet; met notes folded."""
    with canonical_master(), fresh() as env:
        oid = env.role()
        env.prepare(oid)
        prep.open_copy(oid, env.db, CFG)
        page = render_page(env, oid)
        gaps_at = page.index('data-slot="gaps"')
        check(gaps_at < page.index('data-slot="notes"') < page.index('id="cv-pane"')
              and page.index('data-slot="bar"') < gaps_at,
              "the gaps come first, above the sheet, under the bar, and the notes come "
              "before the sheet in the source, so Tab reaches them before the editor's "
              "fields")
        notes = page[page.index('data-slot="notes"'):page.index('id="cv-pane"')]
        groups = [int(n) for n in re.findall(r'data-pa-group="(\d+)"', notes)]
        check(groups and groups == sorted(groups),
              "the notes sit in groups by the line they stand beside, in the order of the sheet")
        met = re.findall(r'<li class="note st-met is-closed"[^>]*>\s*<button type="button" '
                         r'class="note-toggle" aria-expanded="false"', notes)
        check(met and notes.count('data-status="met"') == len(met)
              and 'class="note st-partly is-open"' in notes
              and 'data-status="missing"' not in notes,
              "met notes are folded to one line behind a button, partly ones open, and no "
              "gap is beside the sheet")
        gaps = page[gaps_at:page.index('id="cv-pane"')]
        check('data-status="missing"' in gaps and "Gap, not on the CV" in page_text(gaps),
              "the gaps say so in words")
        lines = cv_store.cv_lines(CANON[0])
        for raw in re.findall(r'data-pa-group="(\d+)"[^>]*>(.*?)</ol>', notes):
            n, body = int(raw[0]), raw[1]
            firsts = [json.loads(__import__("html").unescape(c))[0]
                      for c in re.findall(r'data-cites="([^"]*)"', body)]
            if not all(f["now"] == n and lines[n - 1].strip() == f["t"] for f in firsts):
                check(False, f"the notes beside line {n} cite it first")
                break
        else:
            check(True, "each note stands beside the first line it cites, which is that line")


def jobs_page_checks() -> None:
    with fresh() as env:
        top = env.role(title="Director A", company="Alpha Diagnostics")
        question = env.role(title="Director B", company="Beta Diagnostics",
                            tier="question", gate_location=0,
                            failed_gates='["location"]',
                            question_text="Would they go remote")
        reading = env.role(title="Director C", company="Gamma Diagnostics",
                           tier="reading")
        filtered = env.role(title="Director D", company="Delta Diagnostics",
                            tier="filtered", cv_match=20,
                            filter_reason="cv match under 40")
        applied = env.role(title="Director E", company="Epsilon Diagnostics")
        env.apply(applied)
        acked = env.role(title="Director F", company="Zeta Diagnostics",
                         acknowledged_at="2026-11-11T09:00:00Z")
        chain_a = env.role(title="Director G", company="Eta Diagnostics")
        chain_b = env.role(title="Director G", company="Eta Diagnostics")
        # The links live in the role pane the page draws for one role.
        panes = {}
        with pointed_at(env.db):
            jobs = serve_dashboard.render_jobs(None, {"reading": ["1"]})[1].decode("utf-8")
            applied_view = serve_dashboard.render_jobs(
                None, {"show": ["applied"]})[1].decode("utf-8")
            home = serve_dashboard.render("home").decode("utf-8")
            archive = serve_dashboard.render("archive").decode("utf-8")
            for oid in (top, question, reading, filtered, applied, acked,
                        chain_a, chain_b):
                status, body, _t = serve_dashboard.render_jobs(oid, {"part": ["role"]})
                panes[oid] = json.loads(body)["html"] if status == 200 else ""

        def links(html):
            out = []
            for tag in re.findall(r'<a [^>]*data-prepare="\d+"[^>]*>', html):
                href = re.search(r'href="/prepare/(\d+)"', tag)
                out.append((int(re.search(r'data-prepare="(\d+)"', tag).group(1)),
                            int(href.group(1)) if href else None))
            return out

        own = {oid: links(pane) for oid, pane in panes.items()}
        check(all(own[oid] and all(a == b for a, b in own[oid])
                  for oid in (top, question, reading, filtered))
              and {a for a, _b in own[top]} == {top},
              "every open role's pane, a Filtered one's included, has Prepare "
              "application linked to its own page")
        check(own[chain_a] and own[chain_a] == own[chain_b]
              and {a for a, _b in own[chain_a]} <= {chain_a, chain_b},
              "a repost chain is one role, and either advert opens its one pane")
        check(not own[applied] and not own[acked],
              "an applied and an acknowledged role have none, as Prepare "
              "application will not touch them")
        check('data-prepare="' not in jobs and 'data-prepare="' not in applied_view,
              "the queue itself carries none, only the pane of the role opened")
        check('data-prepare="' not in home and 'data-prepare="' not in archive,
              "and the Home and archive pages, which draw the same rows, have none")


# -------------------------------------------------------------- the server

def server_checks() -> None:
    with fresh() as env:
        oid = env.role()
        other = env.role(title="Head of Quality", company="Orbase Diagnostics")
        with serving(env.db) as port:
            own = f"127.0.0.1:{port}"
            before = env.dump()
            # What the browser sends when the Jobs link is followed, and every
            # other way of arriving. The page never spends on opening (decisions
            # of 15 Nov): every one of them gets the page and its button.
            arrivals = {"the Jobs link": {"Sec-Fetch-Site": "same-origin"},
                        "another site": {"Sec-Fetch-Site": "cross-site"},
                        "a sibling site": {"Sec-Fetch-Site": "same-site"},
                        "a typed address or a bookmark": {"Sec-Fetch-Site": "none"},
                        "a browser that sends no such header": {},
                        "a header in capitals": {"Sec-Fetch-Site": "SAME-ORIGIN"}}
            seen = {}
            for how, extra in arrivals.items():
                for path in (f"/prepare/{oid}?go=1", f"/prepare/{oid}"):
                    for _ in range(3):
                        status, headers, data = call(port, "GET", path, headers=extra)
                    seen[(how, path.endswith("go=1"))] = (
                        status, headers.get("cache-control"), headers.get("x-frame-options"),
                        len(BUTTON.findall(data.decode("utf-8", "replace"))),
                        b'id="prepare-body"' in data and b"data-run" not in data)
            check(set(seen.values()) == {(200, "no-store", "DENY", 1, True)}
                  and env.dump() == before and not FETCHES and not CALLS,
                  "GET /prepare/<id> is a page, never cached, under the enforce guard's "
                  "framing rules, and however it is reached, the Jobs link with or without "
                  "?go=1, another site, a bookmark, it offers the one button and starts "
                  "nothing: 36 opens fetch nothing, call nothing and write nothing")
            for path in ("/prepare/abc", "/prepare/", "/prepare/99999999999999999999",
                         "/prepare/%C2%B2", "/prepare/-1", "/prepare/1.5",
                         "/prepare/999999", f"/prepare/{oid}x"):
                status, _h, _d = call(port, "GET", path)
                if status != 404:
                    check(False, f"GET {path!r} is a 404, got {status}")
                    break
            else:
                check(True, "an id that is not digits, is too long for SQLite or is "
                            "not a role is a 404, never a 500")
            status, _h, data = call(port, "GET", f"/prepare/{oid}",
                                    headers={"Host": "evil.example"})
            check(status == 403 and b"write guard" in data.lower(),
                  "a request for the page under a Host the guard does not know is refused")

            bare = {"Host": own, "Origin": f"http://{own}",
                    "Content-Type": "application/json"}
            status, parsed, _g = post(port, "/prepare", {"id": oid}, headers=bare)
            check(status == 403 and "write guard refused" in json.dumps(parsed).lower()
                  and not FETCHES and not CALLS and env.dump() == before,
                  "a POST without the page scripts' header is refused before the "
                  "route runs, with nothing fetched, called or written")
            evil = {**page_headers(port), "Origin": "https://evil.example"}
            status, _p, _g = post(port, "/prepare", {"id": oid}, headers=evil)
            check(status == 403 and not FETCHES and not CALLS,
                  "and so is one from another site's page, header and all")

            for body in ({"id": True}, {"id": "1"}, {"id": 1.5}, {"id": None}, {},
                         [], b"not json", {"id": 2 ** 63}, {"id": -2 ** 63 - 1}):
                status, parsed, got = post(port, "/prepare", body)
                if status != 400:
                    check(False, f"POST /prepare {body!r} is a 400, got {status}")
                    break
            else:
                check(not FETCHES and not CALLS,
                      "a body that is not a real integer id is a 400 and nothing runs")
            status, parsed, _g = post(port, "/prepare", {"id": 999999})
            check(status == 409 and parsed.get("ok") is False
                  and "no opportunity" in parsed.get("note", ""),
                  "an id that is not a role is a 409 with a note")

            status, parsed, got = post(port, "/prepare", {"id": oid})
            check(status == 200 and "application/json" in got.get("content-type", "")
                  and parsed.get("ok") is True and parsed.get("outcome") == "scored"
                  and isinstance(parsed.get("html"), str)
                  and '<template data-part="notes">' in parsed["html"]
                  and "IEC 62304 and ISO 13485 in a Class C IVD" in parsed["html"]
                  and len(FETCHES) == 1 and len(CALLS) == 1,
                  "a POST with the header runs the click: one fetch, one call, and "
                  "the answer carries the page's new inside")
            status, parsed, _g = post(port, "/prepare", {"id": oid})
            check(status == 200 and parsed.get("outcome") == "reused"
                  and len(FETCHES) == 1 and len(CALLS) == 1,
                  "and the same POST again finds it done and spends nothing")
            status, _h, data = call(port, "GET", f"/prepare/{oid}?go=1",
                                    headers={"Sec-Fetch-Site": "same-origin"})
            check(status == 200 and not BUTTON.search(data.decode("utf-8")) and len(CALLS) == 1,
                  "and opening the page again by the Jobs link offers nothing to press")

            # Two clicks at once, over HTTP.
            MODEL["hook"] = lambda c: time.sleep(0.4)
            answers: list = []

            def click():
                answers.append(post(port, "/prepare", {"id": other})[1])
            pool = [threading.Thread(target=click) for _ in range(2)]
            for t in pool:
                t.start()
            for t in pool:
                t.join(timeout=60)
            check(sorted(a.get("outcome") for a in answers) == ["reused", "scored"]
                  and len(CALLS) == 2 and len(FETCHES) == 2,
                  "two POSTs at once for one role pay for one fetch and one call "
                  "between them")


# ------------------------------------------------------------- page script


# ------------------------------------------ the review's fixes, 16 Nov

WHY_ADVERT = (
    "<p>About the role</p>"
    "<p>We are hiring a Head of Software Quality for a medical device business.</p>"
    "<p>What you will bring</p>"
    "<p>- IEC 62304 and ISO 13485 in a Class C IVD</p>"
    "<p>- Kubernetes certification for the platform team</p>"
    "<p>- Icelandic sagas recital</p>"
    "<p>- RADAR-NOWHY Mandarin for the Shanghai office</p>"
    "<p>- RADAR-QUOTEWHY Fluent Portuguese for the Lisbon office</p>"
    "<p>- RADAR-LONGWHY Ballet for the summer party</p>"
    "<p>Pay</p><p>£700 to £800 per day, outside IR35.</p>")


def _specificity(selector: str) -> tuple:
    """(ids, classes and pseudo-classes and attributes, elements) of one
    simple selector chain, enough for the rules these checks compare."""
    sel = re.sub(r"::[\w-]+", " x", selector)
    ids = len(re.findall(r"#[\w-]+", sel))
    classes = len(re.findall(r"\.[\w-]+|\[[^\]]+\]|:(?!:)[\w-]+(?:\([^)]*\))?", sel))
    elements = len(re.findall(r"(?:^|[\s>+~])([a-z][\w-]*)", sel))
    return ids, classes, elements


def _rules(css: str) -> list[tuple[str, str]]:
    """(selector, body) of every rule, media blocks opened up."""
    flat = re.sub(r"@media[^{]*\{((?:[^{}]*\{[^{}]*\})*)\s*\}", r"\1", css)
    flat = re.sub(r"/\*.*?\*/", "", flat, flags=re.S)
    return [(sel.strip(), body) for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", flat)]


def _winner(rules, wanted: str, prop: str):
    """The body of the rule that sets prop for a selector the page writes,
    by specificity and then by order, as a browser picks it."""
    best = None
    for i, (sel, body) in enumerate(rules):
        for one in sel.split(","):
            if one.strip() == wanted or one.strip() in WANTED_ALIASES.get(wanted, ()):
                if re.search(r"(?:^|;)\s*" + prop + r"\s*:", body):
                    key = (_specificity(one.strip()), i)
                    if best is None or key > best[0]:
                        best = (key, body)
    return best[1] if best else None


# The selectors that reach a focused field on the Prepare sheet.
WANTED_ALIASES = {".pa-sheet textarea.cvl-t:focus": ("textarea.cvl-t:focus",),
                  ".pa-sheet .cv-add": (".cv-add", ".sheet .cv-add")}


def review_fix_checks() -> None:
    """The review of 16 Nov: each finding for Prepare application and the
    check that holds its fix, with a control where a check could pass
    without it."""
    import cv_doc
    import cv_page
    page_css = (prepare_page.PREPARE_CSS + cv_page.CV_CSS + prepare_page.SHEET_CSS)
    rules = _rules(page_css)
    # 1. A focused field on the paper shows the CV page's ring.
    won = _winner(rules, ".pa-sheet textarea.cvl-t:focus", "outline")
    alone = _winner(_rules(prepare_page.PREPARE_CSS + cv_page.CV_CSS),
                    ".pa-sheet textarea.cvl-t:focus", "outline")
    check(won is not None and "outline:2px solid var(--sheet-focus)" in won.replace(" ", "")
          .replace("solidvar", "solid var").replace("2pxsolid", "2px solid")
          and alone is not None and "outline:none" in alone,
          "a focused field on the paper has the CV page's 2px --sheet-focus ring; the "
          "control: without the sheet's rule the editor's outline:none would win")
    # 2. On touch a line's buttons and the add chips are 44px and show only on
    # the line being edited; the add chips are hidden until then everywhere.
    coarse = re.search(r"@media \(pointer:coarse\)\{(.*?)\n\}", prepare_page.SHEET_CSS, re.S)
    block = coarse.group(1) if coarse else ""
    check(".pa-sheet .cvl-ops{display:none" in block
          and ".pa-sheet .cvl:focus-within .cvl-ops" in block
          and re.search(r"\.pa-sheet \.cvl-ops button,\.pa-sheet \.cv-add button\{min-height:44px;"
                        r"min-width:44px\}", block),
          "on a touch screen each line's buttons are 44px and show only on the line "
          "being edited, never on every line at once")
    check(".pa-sheet .cv-add{display:none" in prepare_page.SHEET_CSS
          and ".pa-sheet .cv-add.pa-add-on{display:flex}" in prepare_page.SHEET_CSS
          and "display:none" in (_winner(rules, ".pa-sheet .cv-add", "display") or ""),
          "the add chips are hidden until a line of their run is edited, at every width")
    # 3. Prepare's own buttons, the switch and every summary at 44px on touch.
    touch = re.search(r"@media \(pointer:coarse\)\{(\.pa \.btn,[^\n]*)\}", prepare_page.PREPARE_CSS)
    check(bool(touch) and ".pa .btn,.pa .btn-sm,.pa summary" in touch.group(1)
          and "min-height:44px" in touch.group(1) and ".switch" not in prepare_page.PREPARE_CSS
          and "@media (max-width:767.98px)" not in (touch.group(0) if touch else ""),
          "on a touch screen, at every width, the buttons and every summary are 44px: the "
          "bar, Mark applied, the paid button, Why this score; there is no shortcut switch")
    # 4. The notes before the sheet in the source, beside it on screen.
    check(".pa-sheet{grid-column:1;grid-row:1" in prepare_page.PREPARE_CSS
          and ".pa-notes{grid-column:3;grid-row:1" in prepare_page.PREPARE_CSS,
          "and on screen the notes keep their column beside the sheet, in the same row")

    with canonical_master() as master, fresh() as env:
        oid = env.role(description=WHY_ADVERT)
        env.prepare(oid)
        prep.open_copy(oid, env.db, CFG)
        page = render_page(env, oid)
        # 5 and 6. One status region, there from the start, outside the parts.
        live = re.search(r'<p class="visually-hidden" id="pa-live" role="status" '
                         r'aria-live="polite" aria-atomic="true"></p>', page)
        slots_html = "".join(re.findall(r'data-slot="[^"]+"[^>]*>(.*?)</(?:section|div|details|header)>',
                                        page, re.S))
        check(bool(live) and 'id="pa-live"' not in slots_html
              and '<h2 class="visually-hidden" id="score-h" tabindex="-1">Gates</h2>' in page
              and 'data-pa-working hidden role="status"' not in page
              and 'id="cv-say" aria-live' not in page,
              "the page has one empty status region from the start, outside every part a "
              "press redraws, the Score heading takes focus, and the seen working message "
              "and the editor's words are said through that region, not read twice")

        # 7. "Not found word for word" only for not_found.
        asks = prep.load_working(env.row(oid))["asks"]
        base = {"ask": "Lead the team", "status": "partly", "num": 1, "placed": []}
        old = prepare_page._sentence_html({k: v for k, v in base.items()})
        empty = prepare_page._sentence_html({**base, "sentence": None, "sentence_dropped": "empty"})
        long_ = prepare_page._sentence_html({**base, "sentence": None, "sentence_dropped": "too_long"})
        gone = prepare_page._sentence_html({**base, "sentence": None, "sentence_dropped": "not_found"})
        check("word for word" not in page_text(old) and "sentence" not in page_text(old)
              and "The scorer gave no advert sentence for this ask." in page_text(empty)
              and "longer than 25 words" in page_text(long_)
              and "not found word for word" in page_text(gone)
              and "not found word for word" not in page_text(empty + long_),
              "an ask stored before the sentences says nothing about one, one dropped for "
              "another reason says that reason, and only a sentence not found says it was "
              "not found word for word")
        working = json.loads(env.row(oid)["score_working"])
        legend = page_text(part(render_inner(env, oid), "advert"))
        for a in working["asks"]:
            a.pop("sentence", None)
            a.pop("sentence_dropped", None)
        env.sql("UPDATE opportunities SET score_working = ? WHERE id = ?",
                (json.dumps(working), oid))
        bare = part(render_inner(env, oid), "advert")
        with_sentences = part(render_inner(env, oid), "advert") if False else None
        check("Asks underlined" not in legend and "No ask is underlined" not in page_text(bare)
              and 'class="ask ' not in bare,
              "the description has no legend: with no sentence held no ask is underlined, "
              "and nothing explains it")
        gaps_old = page_text(part(render_inner(env, oid), "gaps"))
        check("not found word for word" not in gaps_old,
              "and the gaps of asks stored before the sentences say nothing about one")

        # 10. A short reason for each partly or missing ask.
        by = {a["ask"].split(" ")[0]: a for a in asks}
        check(by["Icelandic"]["status"] == "missing"
              and by["Icelandic"]["why"] == "Nothing on the CV names this."
              and by["Icelandic"]["why_dropped"] is None
              and by["Kubernetes"]["status"] == "partly"
              and by["Kubernetes"]["why"] == "Part of this is on the CV. The rest is not named."
              and by["IEC"]["why"] is None
              and by["RADAR-NOWHY"]["why"] is None and by["RADAR-NOWHY"]["why_dropped"] == "empty"
              and by["RADAR-QUOTEWHY"]["why"] is None
              and by["RADAR-QUOTEWHY"]["why_dropped"] == "quoted"
              and by["RADAR-LONGWHY"]["why"] is None
              and by["RADAR-LONGWHY"]["why_dropped"] == "too_long",
              "a partly or missing ask keeps its short reason; a met ask keeps none; one "
              "that is empty, a quote of the advert, or over 20 words is not kept, and "
              "the reason is recorded")
    with canonical_master() as master, fresh() as env:
        oid = env.role(description=WHY_ADVERT)
        env.prepare(oid)
        prep.open_copy(oid, env.db, CFG)
        gaps = part(render_inner(env, oid), "gaps")
        items = re.findall(r'<li class="note st-gap[^>]*>(.*?)</li>', gaps, re.S)
        kub = next((page_text(i) for i in items if "Icelandic" in i), "")
        nowhy = next((page_text(i) for i in items if "RADAR-NOWHY" in i), "")
        check("Nothing on the CV names this." in kub
              and "No line on the CV evidences this ask." not in kub
              and "No line on the CV evidences this ask." in nowhy,
              "a gap shows its short reason, and says no line evidences it only when it "
              "has no reason")
        notes = part(render_inner(env, oid), "notes") + gaps
        partly = re.findall(r'<li class="note st-partly[^>]*>(.*?)</li>', notes, re.S)
        check(partly and all("data-pa-why" in n and "The rest is not named." in page_text(n)
                             for n in partly),
              "and a partly note shows its reason under its sentence")
    reply = [{"ask": "Fluent Portuguese", "status": "missing", "cv_lines": [],
              "sentence": "", "why": "Fluent Portuguese for the Lisbon office"}]
    src = ["We need Fluent Portuguese for the Lisbon office and more."]
    kept, _d = score_item.normalise_asks(reply, FIXTURE_LINES, src)
    real = score_item._hold_quote
    score_item._hold_quote = lambda quote, sources: (None, "not_found")
    try:
        loose, _d = score_item.normalise_asks(reply, FIXTURE_LINES, src)
    finally:
        score_item._hold_quote = real
    check(kept[0]["why"] is None and loose[0]["why"] is not None,
          "the control: with the quote rule taken out a reason that is the advert's own "
          "words would be kept, so _hold_quote is what drops it")

    # 8. The gates' Why: each column its own.
    with canonical_master() as master, fresh() as env:
        oid = env.role(description=SENTENCE_ADVERT, pay_currency="GBP", pay_period="day",
                       pay_min=700, pay_max=800, salary_rate="£700 to £800 per day")
        env.prepare(oid)
        prep.open_copy(oid, env.db, CFG)
        first = next(l for l in cv_store.cv_lines(master) if l and not l.startswith("#"))
        prep.rescore_copy(oid, master.replace(first, first + " and its software file", 1),
                          env.db, CFG)
        env.sql("UPDATE opportunities SET gate_rate = 0, gate_rate_note = ? WHERE id = ?",
                ("Stated day rate £800 against the £900 floor, below, judged in code.", oid))
        inner = render_inner(env, oid)
        rate = rate_tile(inner)
        check(rate and " Fails " in page_text(rate) and "“£700 to £800 per day”" in page_text(rate)
              and "data-gwhy" not in inner and "data-pa-gates-when" not in inner,
              "the Rate tile shows the role's own fail and the quoted rate line; the old "
              "table's columns and its paragraph on when each was judged are gone")

        check("is under your floor" not in page_text(inner) and "Your floor" not in page_text(inner),
              "and no foot under the gates and no rate line panel explain the floor")
    probe = {"row": {"pay_min": 650, "pay_max": 750, "pay_period": "day",
                     "pay_currency": "GBP"}, "floors": {"day": 700, "salary": 90000},
             "config": CFG}
    single = {**probe, "row": {**probe["row"], "pay_min": 750}}
    check(prepare_page.range_bottom_words(probe) == "its bottom, £650, is under your floor"
          and prepare_page.range_bottom_words(single) == ""
          and prepare_page.range_bottom_words({**probe, "floors": {"day": 600, "salary": 1}}) == "",
          "the range clause is said for a range whose bottom is under the floor, and not "
          "for a single figure or a bottom that clears it")

    # 9. The sheet in the CV page's Design, with its page estimate.
    tmp = Path(tempfile.mkdtemp(prefix="radar-design-"))
    real_dir = cv_store.PROFILE_DIR
    try:
        cv_store.PROFILE_DIR = tmp
        cv_store.save_design({"font": "Georgia", "size": 11, "spacing": "relaxed",
                              "margins": 25})
        with canonical_master() as master, fresh() as env:
            oid = env.role()
            prep.open_copy(oid, env.db, CFG)
            page = render_page(env, oid)
            pane = re.search(r'id="cv-pane" style="([^"]*)" data-design="([^"]*)"', page)
            design = json.loads(__import__("html").unescape(pane.group(2))) if pane else {}
            pages = cv_doc.estimate_pages(cv_store.cv_lines(master), design)
            check(pane and "--cv-font:Georgia;" in pane.group(1)
                  and f"--cv-scale:{11 / 10.5:g};" in pane.group(1)
                  and "--cv-gap:1.5;" in pane.group(1)
                  and f"--sheet-pad-side:{round(25 * 3.78)}px" in pane.group(1)
                  and design == cv_store.read_design(),
                  "the Prepare sheet is drawn in the CV page's Design, its font, size, "
                  "spacing and margins, as the CV page sets them")
            check(f'id="pa-pages">{prepare_page.pages_words(pages, design)}</span>' in page
                  and "Georgia 11 pt, relaxed spacing, 25 mm margins" not in page_text(page),
                  f"and the pages pill gives the CV page's estimate with the limit ({len(pages)} pages)")
        cv_store.PROFILE_DIR = Path(tempfile.mkdtemp(prefix="radar-design-none-"))
        with canonical_master(), fresh() as env:
            oid = env.role()
            prep.open_copy(oid, env.db, CFG)
            plain = render_page(env, oid)
            check("--cv-font:Arial;" in plain,
                  "the control: with no Design saved it is the template's, as on the CV page")

        # 11. The master-change notice names versions by number and date.
        prof = Path(tempfile.mkdtemp(prefix="radar-versions-"))
        cv_store.PROFILE_DIR = prof
        for name in ("cv-20261113-090000.md", "cv-20261113-092600.md"):
            (prof / name).write_text(CANON[0] if CANON else FIXTURE_CV, encoding="utf-8")
        with canonical_master(), fresh() as env:
            CV_LABEL[0] = "cv-20261113-090000.md"
            oid = env.role()
            prep.open_copy(oid, env.db, CFG)
            CV_LABEL[0] = "cv-20261113-092600.md"
            head = part(render_inner(env, oid), "workhead")
            moved = head[head.index("data-pa-master-moved"):] if "data-pa-master-moved" in head else ""
            check("version 1 (13 Nov 09:00 UTC)" in page_text(moved)
                  and "version 2 (13 Nov 09:26 UTC)" in page_text(moved)
                  and "cv-20261113" not in page_text(moved)
                  and 'href="/cv?compare=cv-20261113-090000.md#history"' in moved,
                  "the master-change notice names both versions by number and date, as the "
                  "CV page does, and links to the CV page's comparison of the copy's master "
                  "with the active one")
            (prof / "cv-20261113-090000.md").unlink()
            head = part(render_inner(env, oid), "workhead")
            moved = head[head.index("data-pa-master-moved"):] if "data-pa-master-moved" in head else ""
            check('href="/cv#history"' in moved and "keeps no comparison" not in page_text(moved),
                  "and where the CV page has no comparison for it, it links to the CV page's "
                  "versions, with no explanation")
    finally:
        cv_store.PROFILE_DIR = real_dir
        CV_LABEL[0] = "cv-test-1.md"
        shutil.rmtree(tmp, ignore_errors=True)


def page_script_checks() -> None:
    script = prepare_page.PREPARE_SCRIPT
    code = re.sub(r"//[^\n]*", "", script)
    check(code.count("fetch(") == 2 and code.count("method: 'POST'") == 2
          and "XMLHttpRequest" not in code and "sendBeacon" not in code,
          "the page script makes its requests with fetch and method POST, the one shape "
          "the header wrapper covers: the fetch button's, and Mark applied's and Undo's")
    check(not re.search(r"setInterval|setTimeout", code)
          and code.count("start(fetchBtn)") == 1 and code.count("start(") == 2
          and "data-run" not in code and "go=1" not in code,
          "it sets no timer, and the fetch starts from its button and nowhere else: "
          "nothing on load, whatever the address says")
    node = shutil.which("node")
    if not node:
        note("node is not on the path, so the Prepare script was not run")
        return
    with canonical_master() as master, fresh() as env:
        before = env.role(title="Head of Quality", company="Orbase Diagnostics")
        prep.open_copy(before, env.db, CFG)
        before_page = render_page(env, before)
        from_jobs = render_page(env, before, go=True)
        failed = render_inner(env, before, notices=[
            {"kind": "fetch", "retry": True, "text": prep.fetch_failed_text(
                "Radar could not reach LinkedIn from this machine.")}])
        env.prepare(before)
        scored = render_inner(env, before)
        main_role = env.role()
        env.prepare(main_role)
        prep.open_copy(main_role, env.db, CFG)
        prep.save_copy(main_role, master, env.db, CFG)
        main_page = render_page(env, main_role)
        counts = {"missing": len(re.findall(r'data-status="missing"', part(
            render_inner(env, main_role), "gaps")))}
        saved = prep.save_copy(main_role, master, env.db, CFG)
        saved["html"] = render_inner(env, main_role)
        import cv_doc
        estimate = cv_doc.estimate_pages(cv_store.cv_lines(master), cv_store.read_design())
        pages_estimate = {"firsts": [pg["first"] for pg in estimate],
                          "words": prepare_page.pages_words(estimate, cv_store.read_design())}
        first_line = next(l for l in cv_store.cv_lines(master) if l and not l.startswith("#"))
        rescored = prep.rescore_copy(main_role, master.replace(first_line, first_line + " and more", 1),
                                     env.db, CFG)
        rescored["html"] = render_inner(env, main_role)
        applied = env.role(title="Head of Software", company="Pyxis Diagnostics")
        prep.open_copy(applied, env.db, CFG)
        prep.save_copy(applied, master, env.db, CFG)
        with pointed_at(env.db):
            serve_dashboard.set_applied(applied, True)
        applied_page = render_page(env, applied)
    import cv_page
    payload = {
        "scripts": "\n".join((build_dashboard.SCRIPT, script, cv_page.CV_MODEL_JS,
                              cv_page.CV_EDITOR_JS)),
        "header": HEADER,
        "ids": {"before": before, "main": main_role, "applied": applied},
        "pages": {"before": before_page, "fromJobs": from_jobs, "main": main_page,
                  "applied": applied_page},
        "answers": {"failed": failed, "scored": scored, "saved": saved,
                    "rescored": rescored},
        "counts": counts, "pages_estimate": pages_estimate,
    }
    with tempfile.TemporaryDirectory() as tmp:
        data = Path(tmp) / "data.json"
        data.write_text(json.dumps(payload), encoding="utf-8")
        try:
            done = subprocess.run(
                [node, str(REPO_ROOT / "test" / "prepare_script_harness.js"), str(data)],
                capture_output=True, text=True, encoding="utf-8", timeout=120)
        except (OSError, subprocess.TimeoutExpired) as err:
            check(False, f"node ran the Prepare script ({type(err).__name__})")
            return
        lines = done.stdout.splitlines()
        for ln in lines:
            if ln.startswith(("PASS  ", "FAIL  ")):
                check(ln.startswith("PASS"), ln[6:])
            elif ln.startswith("NOTE  "):
                note(ln[6:])
        if done.returncode != 0 and not any(ln.startswith("FAIL  ") for ln in lines):
            check(False, "node ran the Prepare script ("
                  + (done.stderr.strip()[:300] or f"exit {done.returncode}") + ")")


# ------------------------------------------------------------ the static scan

def static_checks() -> None:
    scripts = sorted((REPO_ROOT / "scripts").glob("*.py"))
    callers = []
    for path in scripts:
        if path.name == "prepare_application.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "prepare"
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "prepare_application"):
                fn = [f.name for f in ast.walk(tree)
                      if isinstance(f, ast.FunctionDef)
                      and f.lineno <= node.lineno <= f.end_lineno]
                callers.append((path.name, fn[-1] if fn else "<module>"))
    # Two presses make the call: Score the full description (/prepare) and Add
    # and score on Jobs (/jobs/add), each through its route's own function. Read
    # the advert first (30 Nov) adds the automatic read, which takes the very
    # same function as the button (auto_read.run, prepare_application.prepare
    # by name), and scripts/read_first.py --read, which hands it to that run.
    check(sorted(callers) == [("read_first.py", "step"),
                              ("serve_dashboard.py", "add_hand_role"),
                              ("serve_dashboard.py", "run_prepare")],
          f"nothing calls the click but the two routes' own functions and the "
          f"existing roles' read ({callers})")
    reader = (REPO_ROOT / "scripts" / "auto_read.py").read_text(encoding="utf-8")
    check("prepare = prepare or prepare_application.prepare" in reader,
          "the automatic read goes through the button's own code path")
    imports = sorted(p.name for p in scripts
                     if p.name != "prepare_application.py"
                     and re.search(r"^\s*(import|from)\s+prepare_application\b",
                                   p.read_text(encoding="utf-8"), re.MULTILINE))
    check(imports == ["auto_read.py", "jobs_page.py", "prepare_page.py", "read_first.py",
                      "serve_dashboard.py"],
          f"and only the dashboard, the automatic read and read_first.py import the "
          f"module ({imports})")
    scheduled = [p.name for p in sorted((REPO_ROOT / "workflows").glob("*.json"))
                 if re.search(r"prepare_application|/prepare\b", p.read_text(encoding="utf-8"))]
    check(not scheduled, f"no n8n workflow runs it or posts to it ({scheduled})")

    src = (REPO_ROOT / "scripts" / "prepare_application.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    attrs = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    imported = {a.name.split(".")[0] for n in ast.walk(tree)
                if isinstance(n, ast.Import) for a in n.names}
    imported |= {(n.module or "").split(".")[0] for n in ast.walk(tree)
                 if isinstance(n, ast.ImportFrom)}
    check(not imported & {"urllib", "requests", "http", "httpx", "socket", "subprocess"}
          and "urlopen" not in attrs | names
          and src.count("check_jobs.fetch_job_page(") == 1
          and "http_get" not in attrs | names,
          "the module has no fetcher of its own: it imports no HTTP library and "
          "calls the page checker's fetch_job_page in one place")
    check("fetchall" not in attrs and "executemany" not in attrs
          and not any(isinstance(n, ast.For) for n in ast.walk(tree)),
          "it holds no loop at all, so it cannot walk rows or retry a call")
    check(src.count("score_item.score_opportunity(") == 1
          and src.count("check_jobs.read_page(") == 1,
          "and it scores in one place, once")
    askers = []
    for path in scripts:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call):
                func = node.func
                name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
                if name == "fetch_job_page":
                    askers.append(path.name)
    check(sorted(askers) == ["check_jobs.py", "prepare_application.py"],
          "and the only two places in the code that ask LinkedIn for a page are the "
          f"page checker and this one ({sorted(askers)})")
    arch = (REPO_ROOT / "docs" / "architecture.md").read_text(encoding="utf-8")
    check("does not fetch LinkedIn on a schedule" in arch
          and "check_jobs.fetch_job_page" in arch.split("hard rule")[1][:400],
          "the architecture notes say so, in the place that states the rule about LinkedIn")

    serve = (REPO_ROOT / "scripts" / "serve_dashboard.py").read_text(encoding="utf-8")
    render = serve[serve.index("def render_prepare("):serve.index("def run_prepare(")]
    check("mode=ro" in render and "get_db(" not in render
          and "prepare_application" not in render and "run_prepare" not in render,
          "the page's route opens the database read only and runs nothing")

    tree = ast.parse(serve)
    do_get = next(n for n in ast.walk(tree)
                  if isinstance(n, ast.FunctionDef) and n.name == "do_GET")
    body = ast.get_source_segment(serve, do_get)
    check("run_prepare" not in body and "prepare_application" not in body
          and "Sec-Fetch-Site" not in body and '"go"' not in body,
          "GET never reaches the click, only the guarded POST does, and the page's "
          "route reads nothing from the address or the headers that could start it")


# ----------------------------------------------------- the queries for the box

BOX_QUERIES = {
    "briefs 2 and 5 are live (expect 4, 2 and 1)":
        "SELECT (SELECT COUNT(*) FROM pragma_table_info('opportunities') WHERE name"
        " IN ('score_basis','prompt_version','score_model','scored_at')) AS record_columns,"
        " (SELECT COUNT(*) FROM pragma_table_info('opportunities') WHERE name IN"
        " ('applied_at','applied_cv')) AS applied_columns, (SELECT COUNT(*) FROM"
        " sqlite_master WHERE name = 'score_history') AS history_table;",
    "row counts, to compare after":
        "SELECT COUNT(*) AS roles, SUM(expired_at IS NOT NULL) AS expired,"
        " SUM(closed_at IS NOT NULL) AS closed, SUM(dismissed_at IS NOT NULL) AS"
        " dismissed, SUM(applied_at IS NOT NULL) AS applied, (SELECT COUNT(*) FROM"
        " score_history) AS history_rows FROM opportunities;",
    "the file is sound": "PRAGMA integrity_check;",
    "the new columns are there (expect 3 and 3)":
        "SELECT (SELECT COUNT(*) FROM pragma_table_info('opportunities') WHERE name"
        " IN ('description_fetched_at','description_hash','score_working'))"
        " AS on_opportunities, (SELECT COUNT(*) FROM pragma_table_info('score_history')"
        " WHERE name IN ('description_hash','working','tier_from')) AS on_history;",
    "scores by basis, with the descriptions stored":
        "SELECT COALESCE(score_basis, 'unscored') AS basis, COUNT(*) AS roles,"
        " SUM(description_text IS NOT NULL AND TRIM(description_text) <> '')"
        " AS with_description FROM opportunities GROUP BY 1 ORDER BY 1;",
    "roles scored on a full description, newest first":
        "SELECT id, company, title, tier, scored_at, description_fetched_at,"
        " LENGTH(description_text) AS chars, description_hash FROM opportunities"
        " WHERE score_basis = 'spec' ORDER BY scored_at DESC, id DESC LIMIT 20;",
    "the history of the role prepared last":
        "SELECT id, event, writer, score_basis, tier, tier_from, description_hash IS"
        " NOT NULL AS has_hash, working IS NOT NULL AS has_working, recorded_at FROM"
        " score_history WHERE opportunity_id = (SELECT id FROM opportunities WHERE"
        " score_basis = 'spec' ORDER BY scored_at DESC, id DESC LIMIT 1) ORDER BY id;",
    "every full description score has its hash, working and record (expect 0)":
        "SELECT COUNT(*) AS spec_scores_missing_something FROM opportunities"
        " WHERE score_basis = 'spec' AND (description_hash IS NULL OR score_working"
        " IS NULL OR prompt_version IS NULL OR score_model IS NULL OR scored_at IS NULL);",
    "no role was scored twice for one stored description (expect 0)":
        "SELECT COUNT(*) AS scored_twice FROM (SELECT opportunity_id, description_hash"
        " FROM score_history WHERE writer = 'prepare' AND event = 'scored' AND"
        " description_hash IS NOT NULL GROUP BY opportunity_id, description_hash"
        " HAVING COUNT(*) > 1);",
    "no applied role was prepared after the day it was applied (expect 0)":
        "WITH chain AS (SELECT role_key, MIN(applied_at) AS first_applied FROM"
        " opportunities WHERE applied_at IS NOT NULL AND role_key IS NOT NULL GROUP BY"
        " role_key) SELECT COUNT(*) AS prepared_after_applying FROM score_history h"
        " JOIN opportunities o ON o.id = h.opportunity_id LEFT JOIN chain c ON"
        " c.role_key = o.role_key WHERE h.writer = 'prepare' AND"
        " COALESCE(c.first_applied, o.applied_at) IS NOT NULL AND h.recorded_at >="
        " COALESCE(c.first_applied, o.applied_at);",
    "tier moves the full description made":
        "SELECT opportunity_id, tier_from, tier, scored_at FROM score_history"
        " WHERE writer = 'prepare' AND tier_from IS NOT NULL ORDER BY id DESC;",
    "the model calls Prepare application has made, and their tokens":
        "SELECT COUNT(*) AS calls, COALESCE(SUM(items_new), 0) AS stored,"
        " COALESCE(SUM(input_tokens), 0) AS input_tokens, COALESCE(SUM(output_tokens), 0)"
        " AS output_tokens, COALESCE(SUM(cache_read_tokens), 0) AS cache_read_tokens"
        " FROM runs WHERE workflow = 'prepare';",
}


def box_query_checks() -> None:
    check(all(not any(ch in q for ch in ('"', "$", "`", "\\", "!"))
              for q in BOX_QUERIES.values()),
          "none of the box queries holds a character the shell would read: a "
          "double quote, dollar sign, backtick, backslash or exclamation mark")

    def ask(conn, start):
        q = next(v for k, v in BOX_QUERIES.items() if k.startswith(start))
        return [tuple(r) for r in conn.execute(q).fetchall()]

    with fresh() as env:
        a = env.role()
        b = env.role(title="Head of Quality", company="Orbase Diagnostics",
                     description=DESCRIPTION + "<p>RADAR-LOW</p>")
        c = env.role(title="Regulatory Lead", company="Fenix Diagnostics")
        for oid in (a, b, c):
            env.prepare(oid)
        conn = env.conn()
        check(ask(conn, "briefs 2 and 5") == [(4, 2, 1)],
              "the prerequisite query reads 4, 2 and 1 on a database that has the "
              "score record, the applied marker and the history table")
        counts = ask(conn, "row counts")[0]
        check(counts[0] == 3 and counts[1:5] == (0, 0, 0, 0) and counts[5] >= 3,
              f"the row count query counts three roles and their history ({counts})")
        check(ask(conn, "the file is sound") == [("ok",)]
              and ask(conn, "the new columns") == [(3, 3)],
              "the integrity and column queries answer ok and 3 and 3")
        by_basis = ask(conn, "scores by basis")
        check(by_basis == [("spec", 3, 3)],
              f"three roles are scored on a full description, all with theirs ({by_basis})")
        listing = ask(conn, "roles scored on a full")
        check(len(listing) == 3 and {r[0] for r in listing} == {a, b, c},
              "and the listing names them")
        check(ask(conn, "every full description score") == [(0,)]
              and ask(conn, "no role was scored twice") == [(0,)]
              and ask(conn, "no applied role was prepared") == [(0,)],
              "after three clicks the three proofs read 0")
        moves = ask(conn, "tier moves")
        check(len(moves) == 1 and moves[0][:3] == (b, "top", "filtered"),
              "the one tier move is listed")
        last = ask(conn, "the history of the role prepared last")
        check(last and last[-1][1:4] == ("scored", "prepare", "spec")
              and last[-1][6] == 1 and last[-1][7] == 1,
              f"the history of the role prepared last ends with its spec score, "
              f"with a hash and a working ({[r[1:4] for r in last]})")
        calls = ask(conn, "the model calls")[0]
        check(calls[0] == 3 and calls[1] == 3,
              f"the cost query counts three calls, all stored ({calls})")
        conn.close()

        # The proofs catch the harm they exist for.
        env.sql("UPDATE opportunities SET score_working = NULL WHERE id = ?", (a,))
        conn = env.conn()
        check(ask(conn, "every full description score") == [(1,)],
              "a full description score without its working is caught")
        conn.close()
        later = datetime.now(timezone.utc) + timedelta(minutes=5)
        env.sql("UPDATE opportunities SET applied_at = ? WHERE id = ?",
                (later.strftime("%Y-%m-%dT%H:%M:%SZ"), c))
        env.sql("INSERT INTO score_history (opportunity_id, recorded_at, event, writer,"
                " description_hash) VALUES (?, ?, 'scored', 'prepare', 'beefbeefbeef')",
                (c, (later + timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ")))
        conn = env.conn()
        check(ask(conn, "no applied role was prepared") == [(1,)],
              "a role prepared after it was applied is caught")
        conn.close()
        env.sql("INSERT INTO score_history (opportunity_id, recorded_at, event, writer,"
                " description_hash) VALUES (?, '2026-11-12T00:00:00Z', 'scored',"
                " 'prepare', 'beefbeefbeef')", (b,))
        env.sql("INSERT INTO score_history (opportunity_id, recorded_at, event, writer,"
                " description_hash) VALUES (?, '2026-11-12T00:00:01Z', 'scored',"
                " 'prepare', 'beefbeefbeef')", (b,))
        conn = env.conn()
        check(ask(conn, "no role was scored twice") == [(1,)],
              "and one scored twice for the same description is caught")
        conn.close()

        cli = shutil.which("sqlite3")
        if cli:
            bad = []
            for name, q in BOX_QUERIES.items():
                done = subprocess.run([cli, "-readonly", "-header", "-column",
                                       str(env.db), q], capture_output=True,
                                      text=True, timeout=30)
                if done.returncode != 0 or done.stderr.strip():
                    bad.append(f"{name[:30]}: {done.stderr.strip()[:80]}")
            check(not bad, f"each query runs under the sqlite3 command line ({bad})")
        else:
            note("the sqlite3 command line is not here, so the box queries were "
                 "run through Python only")



# ------------------------------------------- the box page for the final page

FINAL_DOC = REPO_ROOT / "docs" / "box-checks-prepare-cv-final.md"


def final_doc_part() -> str:
    """The shared box page, one deploy for both pages: from the Prepare
    application notes on. The CV page's runner checks its own lines in it."""
    text = FINAL_DOC.read_text(encoding="utf-8")
    return text[text.index("### Prepare application"):]


def final_box_checks() -> None:
    text = FINAL_DOC.read_text(encoding="utf-8")
    for heading in ("## BEFORE", "## The deploy, one block at a time", "## AFTER",
                    "## Rollback"):
        if heading not in text:
            check(False, f"the box page has {heading!r}")
            break
    else:
        check(True, "the box page has BEFORE, the deploy one block at a time, AFTER and "
                    "Rollback")
    part_text = final_doc_part()
    blocks = re.findall(r"```bash\n(.*?)```", part_text, re.S)
    check(len(blocks) >= 6 and all(b.strip() for b in blocks),
          f"Prepare's part has {len(blocks)} command blocks and none is empty")
    code = "\n".join(blocks)
    bare_git = [ln for ln in code.splitlines()
                if re.search(r"(?<![\w-])git ", ln)
                and not re.search(r"sudo -u radar (?:git |sh -c 'git )", ln)]
    loose = [code[max(0, m.start() - 40):m.end()] for m in re.finditer(r'"\$PY"', code)
             if not code[:m.start()].endswith("PYTHONDONTWRITEBYTECODE=1 ")]
    check(not bare_git and not loose,
          f"git runs as radar and python with PYTHONDONTWRITEBYTECODE=1 "
          f"({bare_git[:2]}, {loose[:2]})")
    rollback = part_text[part_text.index("## Rollback"):]
    rb_code = "\n".join(re.findall(r"```bash\n(.*?)```", rollback, re.S))
    check("backup" not in rb_code and "restore" not in rb_code and " cp " not in rb_code
          and "is never restored" in rollback,
          "the rollback is code only and never restores the backup")
    snippets = re.findall(r'-c "((?:[^"\\]|\\.)*)"', code)
    snippets += re.findall(r"-c '([^']*)'", code)
    # grep -c is a count, not Python: only what imports something is a program.
    snippets = [s for s in snippets if "import " in s]
    bad = []
    for s in snippets:
        src = s.replace('\\"', '"')
        if src.startswith("git "):
            continue
        try:
            compile(src, "<box>", "exec")
        except SyntaxError as err:
            bad.append(f"{src[:50]} ({err.msg})")
    check(len(snippets) >= 4 and not bad,
          f"every python -c in Prepare's part compiles ({len(snippets)} of them, {bad[:2]})")
    # The CV page's earlier-CV query takes the active master from the shell
    # ($A) on purpose; the CV page's runner runs it. Every other query is held
    # to having nothing in it the shell would read.
    queries = [q for q in re.findall(r'Q "([^"]+)"', code) if "'$A'" not in q]
    inline = [s.replace('\\"', '"') for s in snippets if "sqlite3.connect" in s and "SELECT" in s]
    inline_sql = [re.search(r'c\.execute\("([^"]+)"\)', s).group(1) for s in inline
                  if re.search(r'c\.execute\("([^"]+)"\)', s)]
    check(len(queries) >= 9 and all(not any(ch in q for ch in ('"', "$", "`", "\\", "!"))
                                    for q in queries),
          f"Prepare's part hands over {len(queries)} queries, none with a character the "
          "shell would read")
    with canonical_master() as master, fresh() as env:
        oid = env.role(description=SENTENCE_ADVERT)
        before = {q: run_sql(env.db, q) for q in queries + inline_sql}
        env.prepare(oid)
        prep.open_copy(oid, env.db, CFG)
        first = next(l for l in cv_store.cv_lines(master) if l and not l.startswith("#"))
        prep.rescore_copy(oid, master.replace(first, first + " and more", 1), env.db, CFG)
        # The version the box page deploys and its queries name. The rate
        # change since has a version and a box page of its own.
        env.sql("UPDATE opportunities SET prompt_version = ? WHERE id = ?",
                ("1b1ffb78", oid))
        after = {q: run_sql(env.db, q) for q in queries + inline_sql}
        failed = [q[:60] for q, r in list(before.items()) + list(after.items())
                  if isinstance(r, str)]
        check(not failed, f"every query in Prepare's part runs, before a press and after "
                          f"one ({failed[:2]})")
        tailored = next(q for q in queries if "jobs_rows_with_a_tailored_score" in q)
        sentences = next(q for q in queries if "sentences_kept" in q)
        twice = next(q for q in queries if "scored_twice" in q)
        calls = next(q for q in queries if "workflow = 'prepare'" in q)
        check(after[tailored] == [(0,)] and after[twice] == [(0,)]
              and after[sentences] and after[sentences][0][2] == 1
              and after[sentences][0][3] == 3
              and before[calls][0][0] == 0 and after[calls][0][0] == 2,
              "and they say what the page says: no Jobs row with a tailored score after a "
              "Rescore role, no description scored twice, the sentences kept and dropped, "
              f"and the calls ({after[sentences]}, {after[calls]})")
        env.sql("UPDATE opportunities SET cv_version = 'tailored-x' WHERE id = ?", (oid,))
        check(run_sql(env.db, tailored) == [(1,)],
              "and the tailored-score proof catches a Jobs row that holds one")
    check("1b1ffb78" in part_text and "22353628" in part_text
          and "422cdad4" not in part_text
          and radar_common.prompt_hash(mocks.prompt_before_rate(
              (REPO_ROOT / "prompts" / "scorer.md").read_text(encoding="utf-8"))) == "1b1ffb78",
          "the box page names both prompt versions, and the new one is the file's "
          "before the rate change")


def run_sql(db, sql):
    conn = sqlite3.connect(db)
    try:
        return [tuple(r) for r in conn.execute(sql).fetchall()]
    except sqlite3.Error as err:
        return f"{type(err).__name__}: {err}"
    finally:
        conn.close()


def docs_checks() -> None:
    doc = (REPO_ROOT / "docs" / "architecture.md").read_text(encoding="utf-8")
    check("## Prepare application" in doc, "the architecture notes have a section on it")
    section = " ".join(doc.split("## Prepare application")[1].split("\n## ")[0].split())
    for needle in ("GET /prepare/<id>", "POST /prepare", "go=1", "description_hash",
                   "score_working", "tier_from", "SPEC_MAX_TOKENS", "429", "begin_write",
                   "once per version", "no retry", "applied", "Rescore", "second first-open",
                   "WRITE_WAIT_SECONDS", "PARK_SECONDS", "disagreement",
                   "never spends on opening", "prepare_page.py", "sentence_dropped",
                   "10,240", ".sheet-paper", "why_dropped", "1b1ffb78"):
        if needle not in section:
            check(False, f"the notes say {needle!r}")
            break
    else:
        check(True, "and they cover the routes, the columns, the ceiling, the "
                    "guards, the 429 wait, what an applied role gets, the Rescore "
                    "button and the deploy")
    cfg = (REPO_ROOT / "test" / "run_all.sh").read_text(encoding="utf-8")
    check("run_prepare_test.py" in cfg, "and run_all.sh runs this file")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", help="accepted for suite symmetry, unused")
    parser.parse_args()
    for section in (migration_checks, cv_numbering_checks, prompt_checks,
                    ceiling_checks, asks_checks, rate_checks, first_click_checks,
                    tier_move_checks, fetch_failure_checks, score_failure_checks,
                    applied_checks, double_click_checks, busy_database_checks,
                    changed_under_the_click_checks, stale_description_checks,
                    odd_replies_checks, page_failure_checks, memo_key_checks,
                    fetch_lock_checks, fetch_spacing_checks,
                    fetch_reuse_checks, page_checks, jobs_page_checks, server_checks,
                    sentence_checks, tailored_never_on_jobs_checks, board_store_checks,
                    notes_checks, review_fix_checks, look_checks, page_script_checks, static_checks, box_query_checks,
                    final_box_checks, docs_checks):
        # One section that raises is one FAIL that names it. The sections
        # after it still run, so a mistake in the first does not hide the rest.
        try:
            section()
        except Exception as err:  # noqa: BLE001  reported, never swallowed
            import traceback
            traceback.print_exc()
            check(False, f"{section.__name__} stopped on {type(err).__name__}: {err}")
        finally:
            reset()
    print()
    if failures:
        print(f"{len(failures)} PREPARE-APPLICATION CHECK(S) FAILED")
        return 1
    print("ALL PREPARE-APPLICATION CHECKS PASSED"
          + (f" ({len(skipped)} skipped, see the NOTE lines)" if skipped else ""))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as err:  # noqa: BLE001  readable FAIL, never a traceback
        import traceback
        print(f"\nFAIL. Unexpected {type(err).__name__}. {err}")
        traceback.print_exc()
        sys.exit(1)
