#!/usr/bin/env python
"""Checks for Your rating: the owner rates how well Radar placed a role
(owner's brief, 30 Nov 2026; scripts/role_ratings.py).

1. Storage. role_ratings arrives with the schema. A database from before it
   reads as no role rated, and the first writer makes the table.
2. The control on the Jobs role pane, for a role in any tier: Your rating,
   Placed right and Placed wrong, the two forms with the brief's labels and
   pills, and nothing else said. No section on a role Radar has not scored.
3. Saving, through the real server and its write guard. A thumbs up saves
   with and without words and shows on the pane. A thumbs down cannot save
   with nothing marked wrong. A changed rating adds an entry and keeps the
   earlier one. A rating leaves the role's tier, gates and score, and every
   other table, exactly as they were. A pane that no longer shows what Radar
   shows cannot be rated from.
4. A role with no rating has no entry and is never counted as right.
5. Mark applied and Dismiss each leave an implied entry and do what they did
   before, to the row and in their answer; their undos mark it undone.
   Acknowledge and Close role leave none.
6. Not yet rated on the Show menu lists the open roles with no rating of the
   owner's, under the usual tiers with no mark on a row, and loses a role when
   it is rated.
7. The snapshot is what the pane showed, for a role scored on its card and
   for one read in full, a repost chain's places included.
8. scripts/feedback_export.py prints every entry, implied ones included, as
   text and as JSON, and opens the database read only.
9. Wording and look: the brief's words, no middle dot, em dash, semicolon or
   exclamation mark, no key of its own, the icons in the Jobs colour, the
   existing styles, a phone's sizes.
10. A rating is of one placing. Once Radar scores or sorts the role again the
    role is not yet rated again, and its pane shows the rating as one of the
    placing it was made on. A change of words alone is no new judgement.
11. The lines of the page script that carry each behaviour of the control.
    The script itself is driven in a browser by hand, as the Jobs page's
    script always has been.

Fixture companies only. No network beyond a loopback server this runner
starts, no model, no n8n. Exits non-zero on any failure.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import html as html_lib
import http.client
import io
import json
import os
import re
import sqlite3
import sys
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ["RADAR_MOCK"] = "1"

TEST_DIR = Path(__file__).resolve().parent
REPO_ROOT = TEST_DIR.parent
SCRIPTS = REPO_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(TEST_DIR))

import applications  # noqa: E402
import build_dashboard  # noqa: E402
import feedback_export  # noqa: E402
import jobs_page  # noqa: E402
import page_frame  # noqa: E402
import radar_common as rc  # noqa: E402
import role_ratings as rr  # noqa: E402
import serve_dashboard  # noqa: E402

failures: list[str] = []
CFG = rc.load_config()
NOW = datetime.now(timezone.utc)


def check(cond: bool, label: str) -> None:
    print(("PASS  " if cond else "FAIL  ") + label)
    if not cond:
        failures.append(label)


def iso(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def ago(days: float) -> str:
    return iso(NOW - timedelta(days=days))


_n = 0


def put(conn, title="Head of Software", company="Alpha Medical", **cols) -> int:
    """One role read in full, a Top prospect, unless the columns say otherwise."""
    global _n
    _n += 1
    row = {"url_hash": f"feedback-{_n}", "first_seen": ago(3), "last_seen": ago(1),
           "source": "linkedin-alert", "title": title, "company": company,
           "location": "Guildford", "salary_rate": "£720/day", "tier": "top",
           "cv_match": 80, "failed_gates": "[]", "one_line_why": "A fit.",
           "gate_sector": 1, "gate_sector_note": "infusion pumps",
           "gate_cv": 1, "gate_cv_note": "80% clears the 70% pass mark",
           "gate_location": 1, "gate_location_note": "Guildford, two days on site",
           "gate_rate": 1, "gate_rate_note": "£720/day clears the £700 floor",
           "rate_band": "above", "engagement_type": "contract",
           "pay_currency": "GBP", "pay_period": "day", "pay_min": 720.0,
           "pay_max": 720.0, "rate_stated": 1,
           "source_url": f"https://www.linkedin.com/jobs/view/{7000000 + _n}/",
           "role_key": rc.role_key(title, company), "red_flags": "[]",
           "score_basis": "spec", "scored_at": ago(2),
           "prompt_version": "64692aa6", "cv_version": "cv-20261029-091500.md"}
    row.update(cols)
    conn.execute(f"INSERT INTO opportunities ({', '.join(row)}) VALUES"
                 f" ({', '.join('?' for _ in row)})", tuple(row.values()))
    conn.commit()
    return conn.execute("SELECT id FROM opportunities WHERE url_hash = ?",
                        (row["url_hash"],)).fetchone()[0]


def card(conn, title, company, **cols) -> int:
    """A role scored on its alert card alone, as an older score stored it: a
    Top prospect with a Location and a Rate verdict the card gave."""
    base = {"score_basis": "card", "gate_location_note": "London only, no hybrid stated",
            "gate_rate_note": "No figure in the advert", "prompt_version": "pre-record",
            "cv_version": None}
    base.update(cols)
    return put(conn, title, company, **base)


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
def serving(db):
    saved = (serve_dashboard.ARGS, serve_dashboard.GUARD, serve_dashboard.Handler.log_message)
    serve_dashboard.ARGS = argparse.Namespace(db=str(db), push=False, host="127.0.0.1", port=0)
    serve_dashboard.GUARD = serve_dashboard.WriteGuard("enforce", serve_dashboard.LOOPBACK_NAMES)
    serve_dashboard.Handler.log_message = lambda *_a, **_k: None
    server = serve_dashboard.RadarServer(("127.0.0.1", 0), serve_dashboard.Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()
        (serve_dashboard.ARGS, serve_dashboard.GUARD,
         serve_dashboard.Handler.log_message) = saved


def call(port, method, path, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        return resp.status, resp.read()
    finally:
        conn.close()


def write_headers(port) -> dict:
    own = f"127.0.0.1:{port}"
    return {"Host": own, "Origin": f"http://{own}", "X-Radar-Request": "1",
            "Content-Type": "application/json"}


def post(port, path, body: dict):
    status, data = call(port, "POST", path, json.dumps(body), write_headers(port))
    try:
        return status, json.loads(data)
    except ValueError:
        return status, {}


def fragment(port, item_id, query="") -> dict:
    status, data = call(port, "GET", f"/jobs/{item_id}?part=role{query}",
                        headers={"Host": f"127.0.0.1:{port}"})
    return json.loads(data) if status == 200 else {}


def collect(db) -> dict:
    conn = sqlite3.connect(f"file:{Path(db).as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        return build_dashboard.collect(conn, CFG)
    finally:
        conn.close()


def page(db, selected=None, view="open", reading=True) -> str:
    return build_dashboard.render_jobs_page(collect(db), CFG, "t", selected, view, reading)


def pane(db, item_id, view="open") -> dict:
    with pointed_at(db):
        query = {"part": ["role"]}
        if view != "open":
            query["show"] = [view]
        status, body, _t = serve_dashboard.render_jobs(item_id, query)
    return json.loads(body) if status == 200 else {}


def rows_of(text: str) -> list[int]:
    return [int(x) for x in re.findall(r'<div class="row [^"]*" data-id="(\d+)"', text)]


def row_html(text: str, item_id: int) -> str:
    m = re.search(r'<div class="row [^"]*" data-id="' + str(item_id) + r'".*?</div>', text, re.S)
    return m.group(0) if m else ""


def words(fragment_html: str) -> str:
    """The text a reader sees: tags dropped, entities read, spaces made one."""
    text = re.sub(r"<svg\b.*?</svg>", " ", fragment_html, flags=re.S)
    text = re.sub(r"<[^>]+>", " ", text)
    return " ".join(html_lib.unescape(text).split())


def section(pane_html: str) -> str:
    """The Your rating section of a role pane, or nothing."""
    m = re.search(r'<section class="psec rating".*?</section>', pane_html, re.S)
    return m.group(0) if m else ""


def mark_of(pane_html: str) -> str:
    m = re.search(r'data-shown="([^"]+)"', pane_html)
    return m.group(1) if m else ""


def table(db, name: str) -> list:
    conn = sqlite3.connect(db)
    try:
        return [tuple(r) for r in conn.execute(f"SELECT * FROM {name} ORDER BY rowid")]
    finally:
        conn.close()


def fingerprint(db, leave=("role_ratings",)) -> str:
    """Every table but the ones named, as one hash."""
    conn = sqlite3.connect(db)
    out = hashlib.sha256()
    try:
        names = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")]
        for name in names:
            if name in leave or name == "sqlite_sequence":
                continue
            out.update(name.encode())
            for row in conn.execute(f"SELECT * FROM {name} ORDER BY rowid"):
                out.update(repr(tuple(row)).encode())
    finally:
        conn.close()
    return out.hexdigest()


def ratings(db) -> list:
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM role_ratings ORDER BY id")]
    finally:
        conn.close()


def tiles(pane_html: str) -> dict:
    """The four gate tiles the pane's Score draws, as the words on them."""
    out = {}
    for gate, inner in re.findall(r'<div class="gate gate-(\w+)[^"]*">(.*?)</div>', pane_html, re.S):
        status = re.search(r'<span class="gate-status[^"]*">(.*?)</span><span class="gate-note">',
                           inner, re.S)
        note = re.search(r'<span class="gate-note">(.*?)</span>$', inner, re.S)
        figure = re.search(r'<span class="gate-figure">(\d+)%</span>', inner)
        status_html = re.sub(r'<span class="gate-figure">.*?</span>', "", status.group(1) if status else "")
        note_html = re.sub(r'<a class="link set-rate".*?</a>', "", note.group(1) if note else "")
        out[gate] = {"word": words(status_html).rstrip(" ,"), "reason": words(note_html),
                     "figure": int(figure.group(1)) if figure else None}
    return out


def pill_of(pane_html: str) -> str:
    m = re.search(r'id="score-heading">Score</h3><span class="tier-pill[^"]*">([^<]+)</span>',
                  pane_html)
    return html_lib.unescape(m.group(1)) if m else ""


# ------------------------------------------------------------------ 1. storage

def storage_checks(tmp: Path) -> None:
    db = tmp / "storage.sqlite"
    conn = rc.get_db(db)
    one = put(conn, "Storage Role", "Store Co")
    cols = [r[1] for r in conn.execute("PRAGMA table_info(role_ratings)")]
    conn.close()
    wanted = ["id", "opportunity_id", "rated_at", "verdict", "implied", "wrong", "belongs",
              "note", "tier", "filter_reason", "gates", "score_basis", "prompt_version",
              "cv_version", "scored_at", "undone_at"]
    check(cols == wanted,
          f"role_ratings arrives with the schema: the role, the time, up or down, what was "
          f"wrong, where it belongs, his words and the snapshot ({cols})")
    check(collect(db)["ratings"] == {},
          "a database with the table and no rating reads as no role rated")

    # The deployed shape, before any writer has opened the file since the deploy.
    raw = sqlite3.connect(db)
    raw.execute("DROP TABLE role_ratings")
    raw.commit()
    raw.close()
    data = collect(db)
    model = jobs_page.build_model(data)
    check(data["ratings"] is None and [o["id"] for o in model["lists"]["unrated"]] == [one]
          and 'class="psec rating"' in pane(db, one).get("html", ""),
          "before the table exists a read-only page still draws, every open role unrated, "
          "the control on its pane")
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = feedback_export.main(["--db", str(db)])
    still_none = sqlite3.connect(db).execute(
        "SELECT COUNT(*) FROM sqlite_master WHERE name = 'role_ratings'").fetchone()[0]
    check(code == 0 and "No ratings on file." in out.getvalue() and still_none == 0,
          "and the export says there are none and does not make the table")
    with serving(db) as port:
        shown = mark_of(fragment(port, one).get("html", ""))
        status, got = post(port, "/rate", {"id": one, "verdict": "up", "shown": shown})
    check(status == 200 and got.get("ok") and len(ratings(db)) == 1,
          "the first save opens the database for writing, which makes the table, and is kept")

    constraints = []
    conn = rc.get_db(db)
    for verdict, implied in ((None, None), ("up", "applied"), ("sideways", None),
                             (None, "closed")):
        try:
            conn.execute("INSERT INTO role_ratings (opportunity_id, rated_at, verdict, implied)"
                         " VALUES (?,?,?,?)", (one, ago(0), verdict, implied))
            constraints.append((verdict, implied))
        except sqlite3.IntegrityError:
            pass
    conn.rollback()
    conn.close()
    check(not constraints,
          "an entry is his own rating or an implied one, never both and never neither, and "
          f"only up, down, applied or dismissed (let in: {constraints})")


# ------------------------------------------------------------------ 2. the control

UNRATED_WORDS = ("Your rating Placed right Placed wrong Why it suits you Save "
                 "What was wrong Sector CV match Location Rate "
                 "Scored right, not a role I want Where it belongs Top prospects "
                 "One question away Reading Not for me Why Save")


def control_checks(tmp: Path) -> None:
    db = tmp / "control.sqlite"
    conn = rc.get_db(db)
    ids = {
        "top": put(conn, "Top Role", "T Co"),
        "question": put(conn, "Question Role", "Q Co", tier="question", gate_rate=0,
                        gate_rate_note="£400/day is under the £700 floor", rate_band="below"),
        "reading": put(conn, "Reading Role", "R Co", tier="reading", gate_cv=0, cv_match=40),
        "filtered": put(conn, "Filtered Role", "F Co", tier="filtered", gate_sector=0,
                        cv_match=10, filter_reason="Not medtech"),
        "acknowledged": put(conn, "Seen Role", "S Co", acknowledged_at=ago(1)),
        "applied": put(conn, "Applied Role", "A Co", applied_at=ago(1)),
        "dismissed": put(conn, "Gone Role", "G Co", dismissed_at=ago(1)),
    }
    unscored = put(conn, "Unscored Role", "U Co", tier=None, cv_match=None, one_line_why=None,
                   gate_sector=None, gate_cv=None, gate_location=None, gate_rate=None,
                   score_basis=None, rate_stated=None)
    conn.close()
    views = {"filtered": "filtered", "acknowledged": "acknowledged", "applied": "applied"}
    seen = {name: section(pane(db, oid, views.get(name, "open")).get("html", ""))
            for name, oid in ids.items()}
    check(all(seen.values()),
          "the pane of a role in any tier, Top prospects, One question away, Reading or "
          "Filtered, and of an acknowledged, applied or dismissed role, has Your rating "
          f"(missing: {[n for n, s in seen.items() if not s]})")
    check(all(words(s) == UNRATED_WORDS for s in seen.values()),
          "and it says the brief's words and no others: the title, Placed right, Placed "
          "wrong, Why it suits you, What was wrong with its five pills, Where it belongs "
          f"with its four, Why and Save ({words(seen['top'])!r})")
    one = seen["top"]
    check(one.count('data-rate="up"') == 1 and one.count('data-rate="down"') == 1
          and re.search(r'<button type="button" class="btn btn-secondary" data-rate="up"[^>]*>'
                        r'<svg[^>]*>.*?</svg>Placed right</button>', one, re.S) is not None
          and re.search(r'data-rate="down"[^>]*><svg[^>]*><g transform="translate\(0 20\) '
                        r'scale\(1 -1\)">.*?</svg>Placed wrong</button>', one, re.S) is not None,
          "two buttons, a thumb up labelled Placed right and the thumb turned down "
          "labelled Placed wrong")
    forms = re.findall(r'<form class="rate-form" id="rate-(up|down)" data-verdict="(up|down)" '
                       r'hidden novalidate>', one)
    check(forms == [("up", "up"), ("down", "down")]
          and one.count('<textarea class="ar-in rate-note"') == 2
          and one.count('<button type="submit" class="ar-go">Save</button>') == 2
          and re.findall(r'name="wrong" value="(\w+)"', one)
          == ["sector", "cv", "location", "rate", "not_wanted"]
          and re.findall(r'name="belongs" value="(\w+)"', one)
          == ["top", "question", "reading", "not_for_me"],
          "each thumb opens its own form, closed until then: one text box and Save, or "
          "the pills, a text box and Save")
    check('class="rate-saved"' not in one and "data-rate-change" not in one
          and "data-rated" not in one,
          "an unrated role shows no rating of any kind, only the two buttons")
    check(section(pane(db, unscored).get("html", "")) == "",
          "a role Radar has not scored has no placing, so its pane has no Your rating")
    html = pane(db, ids["top"]).get("html", "")
    order = [html.find('aria-labelledby="score-heading"'), html.find('class="psec rating"'),
             html.find('aria-labelledby="details-heading"')]
    check(-1 not in order and order == sorted(order),
          "the section sits in the pane under Score, before the rest")


# ------------------------------------------------------------------ 3. saving

def save_checks(tmp: Path) -> None:
    db = tmp / "save.sqlite"
    conn = rc.get_db(db)
    with_words = put(conn, "Words Role", "W Co")
    no_words = put(conn, "Quiet Role", "N Co", tier="reading", gate_cv=0, cv_match=45)
    down = put(conn, "Down Role", "D Co", tier="question", gate_location=0,
               gate_location_note="Leeds, five days on site")
    unscored = put(conn, "Unscored Role", "U Co", tier=None, cv_match=None, one_line_why=None,
                   gate_sector=None, gate_cv=None, gate_location=None, gate_rate=None,
                   score_basis=None, rate_stated=None)
    conn.execute("INSERT INTO score_history (opportunity_id, recorded_at, event, writer,"
                 " scored_at, score_basis, tier) VALUES (?,?,?,?,?,?,?)",
                 (down, ago(2), "scored", "test", ago(2), "spec", "question"))
    conn.commit()
    conn.close()
    before_roles = table(db, "opportunities")
    before_history = table(db, "score_history")
    before_all = fingerprint(db)
    typed = "Good scope — and the team; worth a call!\nSecond line with <b>tags</b> & more."

    with serving(db) as port:
        shown = {oid: mark_of(fragment(port, oid).get("html", ""))
                 for oid in (with_words, no_words, down)}
        s_up, r_up = post(port, "/rate", {"id": with_words, "verdict": "up",
                                          "note": typed, "shown": shown[with_words]})
        s_quiet, r_quiet = post(port, "/rate", {"id": no_words, "verdict": "up",
                                                "shown": shown[no_words]})
        # A thumbs down with nothing marked wrong, said three ways.
        refused = [post(port, "/rate", {"id": down, "verdict": "down", "shown": shown[down],
                                        **extra})
                   for extra in ({}, {"wrong": []}, {"wrong": [], "belongs": "reading",
                                                    "note": "Just wrong."})]
        count_refused = len(ratings(db))
        s_down, r_down = post(port, "/rate", {
            "id": down, "verdict": "down", "wrong": ["rate", "location"],
            "belongs": "reading", "note": "Too far for five days.", "shown": shown[down]})
        s_bare, r_bare = post(port, "/rate", {"id": down, "verdict": "down",
                                              "wrong": ["not_wanted"], "shown": shown[down]})
        pane_up = fragment(port, with_words).get("html", "")
        pane_quiet = fragment(port, no_words).get("html", "")
        pane_down = fragment(port, down).get("html", "")
        bad = {
            "no verdict": {"id": down, "shown": shown[down]},
            "a verdict that is neither": {"id": down, "verdict": "maybe", "shown": shown[down]},
            "an up with something marked wrong":
                {"id": down, "verdict": "up", "wrong": ["rate"], "shown": shown[down]},
            "an up with where it belongs":
                {"id": down, "verdict": "up", "belongs": "top", "shown": shown[down]},
            "a part that is not on the list":
                {"id": down, "verdict": "down", "wrong": ["salary"], "shown": shown[down]},
            "wrong that is not a list":
                {"id": down, "verdict": "down", "wrong": "rate", "shown": shown[down]},
            "a place that is not one of the four":
                {"id": down, "verdict": "down", "wrong": ["rate"], "belongs": "bin",
                 "shown": shown[down]},
            "a place that is a list":
                {"id": down, "verdict": "down", "wrong": ["rate"], "belongs": ["top"],
                 "shown": shown[down]},
            "words that are not text":
                {"id": down, "verdict": "up", "note": 7, "shown": shown[down]},
            "words past the cap":
                {"id": down, "verdict": "up", "note": "x" * (rr.NOTE_MAX + 1),
                 "shown": shown[down]},
            "no mark of what the pane showed": {"id": down, "verdict": "up"},
            "an id that is true": {"id": True, "verdict": "up", "shown": shown[down]},
            "an id that is text": {"id": str(down), "verdict": "up", "shown": shown[down]},
        }
        bad_status = {name: post(port, "/rate", body)[0] for name, body in bad.items()}
        own = f"127.0.0.1:{port}"
        body = json.dumps({"id": down, "verdict": "up", "shown": shown[down]})
        s_noheader, _b = call(port, "POST", "/rate", body,
                              {"Host": own, "Origin": f"http://{own}",
                               "Content-Type": "application/json"})
        s_foreign, _b = call(port, "POST", "/rate", body,
                             {**write_headers(port), "Origin": "https://evil.example"})
        s_unscored, r_unscored = post(port, "/rate", {"id": unscored, "verdict": "up",
                                                      "shown": "x"})
        s_missing, r_missing = post(port, "/rate", {"id": 999999, "verdict": "up",
                                                    "shown": "x"})
        count_after_bad = len(ratings(db))

    kept = ratings(db)
    check(s_up == 200 and r_up.get("ok") and s_quiet == 200 and r_quiet.get("ok")
          and kept[0]["verdict"] == "up" and kept[0]["note"] == typed
          and kept[1]["verdict"] == "up" and kept[1]["note"] is None
          and kept[0]["wrong"] is None and kept[0]["belongs"] is None
          and kept[0]["implied"] is None,
          "a thumbs up saves with words and without them, and his words are kept as he "
          "typed them, dash, semicolon, line break and all")
    sec_up, sec_quiet = section(pane_up), section(pane_quiet)
    day = jobs_page._day(kept[0]["rated_at"])
    check('class="rate-saved"' in sec_up and "Placed right" in words(sec_up)
          and day in words(sec_up) and "Good scope — and the team; worth a call!" in words(sec_up)
          and "&lt;b&gt;tags&lt;/b&gt; &amp; more." in sec_up and "<b>tags</b>" not in sec_up
          and "data-rate-change" in sec_up and "Why it suits you" in words(sec_up),
          "and shows on the pane: his rating, the date and his words, escaped, with Change")
    check('class="rate-saved"' in sec_quiet and "Placed right" in words(sec_quiet)
          and day in words(sec_quiet) and '<dl class="facts">' not in sec_quiet
          and "data-rate-change" in sec_quiet,
          "a thumbs up with no words shows the rating and the date alone, with Change")
    check(section(r_up.get("html", "")) == sec_up and "face" not in r_up and "entry" not in r_up,
          "the save answers with the section drawn again, the same as the pane then shows")
    check(all(status == 400 and not got.get("ok") and "marked wrong" in got.get("note", "")
              for status, got in refused) and count_refused == 2,
          "a thumbs down cannot save with nothing marked wrong: a 400 that says so, and "
          f"nothing kept ({[(s, g.get('note')) for s, g in refused]})")
    check(s_down == 200 and kept[2]["verdict"] == "down"
          and json.loads(kept[2]["wrong"]) == ["location", "rate"]
          and kept[2]["belongs"] == "reading" and kept[2]["note"] == "Too far for five days.",
          "a thumbs down saves what was wrong, in the pills' order, where it belongs and why")
    check(s_bare == 200 and kept[3]["opportunity_id"] == down
          and json.loads(kept[3]["wrong"]) == ["not_wanted"] and kept[3]["belongs"] is None
          and kept[3]["note"] is None,
          "and saves with one part marked, no place and no words, both being optional")
    check(len(kept) == 4 and kept[2]["opportunity_id"] == down and kept[2]["id"] != kept[3]["id"]
          and kept[2]["rated_at"] and json.loads(kept[2]["wrong"]) == ["location", "rate"],
          "a changed rating adds an entry and the earlier one stays on file, as it was")
    sec_down = section(pane_down)
    check("Scored right, not a role I want" in words(sec_down.split('class="rate-edit"')[0])
          and "Too far for five days." not in sec_down.split('class="rate-edit"')[0]
          and 'data-rated="down"' in sec_down,
          "and the pane shows the latest one")
    edit = sec_down.split('class="rate-edit"')[1] if 'class="rate-edit"' in sec_down else ""
    check('id="rate-edit" hidden' in sec_down
          and 'name="wrong" value="not_wanted" checked' in edit
          and edit.count(" checked") == 1
          and 'data-rate-change aria-expanded="false" aria-controls="rate-edit"' in sec_down,
          "Change opens the same two buttons, closed until pressed, the rating on file "
          "filled in")
    check(table(db, "opportunities") == before_roles
          and table(db, "score_history") == before_history and fingerprint(db) == before_all,
          "four ratings later every role's tier, gates and score are exactly as they were, "
          "and so is every table but role_ratings")
    check(all(s == 400 for s in bad_status.values()) and count_after_bad == 4,
          "a rating that is not one is a 400 and keeps nothing "
          f"({ {n: s for n, s in bad_status.items() if s != 400} })")
    check(s_noheader == 403 and s_foreign == 403,
          "the write guard refuses a rating without its header or from another origin")
    check(s_unscored == 409 and "not scored" in r_unscored.get("note", "")
          and s_missing == 409 and "no opportunity" in r_missing.get("note", "")
          and count_after_bad == 4,
          "a role Radar has not scored, and a row that is not there, cannot be rated")

    # A pane drawn before the role was sorted again cannot be rated from.
    with serving(db) as port:
        old = mark_of(fragment(port, with_words).get("html", ""))
        raw = sqlite3.connect(db)
        raw.execute("UPDATE opportunities SET tier = 'question', gate_rate = 0,"
                    " gate_rate_note = '£400/day is under the £700 floor',"
                    " rate_band = 'below', pay_min = 400, pay_max = 400 WHERE id = ?",
                    (with_words,))
        raw.commit()
        raw.close()
        s_stale, r_stale = post(port, "/rate", {"id": with_words, "verdict": "down",
                                                "wrong": ["rate"], "shown": old})
        count_stale = len(ratings(db))
        new = mark_of(fragment(port, with_words).get("html", ""))
        s_fresh, r_fresh = post(port, "/rate", {"id": with_words, "verdict": "down",
                                                "wrong": ["rate"], "shown": new})
    last = ratings(db)[-1]
    check(s_stale == 409 and r_stale.get("stale") is True and count_stale == 4
          and r_stale.get("note") == rr.STALE_NOTE and "has changed" in rr.STALE_NOTE,
          "a rating made on a pane that no longer shows what Radar shows is refused, "
          "says that what Radar shows has changed, and keeps nothing")
    check(old != new and s_fresh == 200 and last["tier"] == "question"
          and json.loads(last["gates"])["rate"]["state"] == rc.FAILS,
          "and from the pane drawn again it saves, with what that pane shows")

    # A rating saves from the pane of a role in any state, with what that pane shows.
    states = tmp / "states.sqlite"
    conn = rc.get_db(states)
    wanted = {
        "acknowledged": put(conn, "State Ack", "Sk Co", acknowledged_at=ago(1)),
        "applied": put(conn, "State Applied", "Sp Co", applied_at=ago(1),
                       tier="question", gate_rate=0),
        "applied on its card": card(conn, "State Card Applied", "Sc Co", applied_at=ago(1)),
        "dismissed": put(conn, "State Dismissed", "Sd Co", dismissed_at=ago(1)),
        "closed": put(conn, "State Closed", "Sl Co", closed_at=ago(1), closed_source="manual",
                      tier="reading", gate_cv=0, cv_match=40),
        "expired": put(conn, "State Expired", "Se Co", expired_at=ago(1)),
        "with no role key": put(conn, "State Keyless", "Sn Co", role_key=None),
        "filtered": put(conn, "State Filtered", "Sf Co", tier="filtered", gate_sector=0,
                        cv_match=9, filter_reason="Not medtech"),
    }
    conn.close()
    query = {"acknowledged": "&show=acknowledged", "applied": "&show=applied&layout=list",
             "applied on its card": "&show=applied&layout=list", "filtered": "&show=filtered"}
    saved_from = {}
    with serving(states) as port:
        for name, oid in wanted.items():
            html = fragment(port, oid, query.get(name, "")).get("html", "")
            status, got = post(port, "/rate", {"id": oid, "verdict": "down", "wrong": ["cv"],
                                               "shown": mark_of(html)})
            entry = ratings(states)[-1] if status == 200 else {}
            saved_from[name] = (status == 200 and got.get("ok")
                                and entry.get("opportunity_id") == oid
                                and jobs_page.TIER_WORDS.get(entry.get("tier")) == pill_of(html)
                                and 'class="rate-saved"' in got.get("html", ""))
    check(all(saved_from.values()) and len(ratings(states)) == len(wanted),
          "a rating saves first time from the pane of an acknowledged, applied, dismissed, "
          "closed, expired, filtered or keyless role, with the tier that pane shows "
          f"(failed: {[n for n, ok in saved_from.items() if not ok]})")
    card_applied = [r for r in ratings(states)
                    if r["opportunity_id"] == wanted["applied on its card"]][0]
    check(card_applied["tier"] == "top" and card_applied["score_basis"] == "card"
          and json.loads(card_applied["gates"])["location"]["state"] == rc.NOT_READ,
          "an applied role keeps the tier it was applied with, as its pane shows, card "
          "score or not")


# ------------------------------------------------------------------ 4. no rating is unknown

def unknown_checks(tmp: Path) -> None:
    db = tmp / "unknown.sqlite"
    conn = rc.get_db(db)
    rated = put(conn, "Rated Role", "R Co")
    left = [put(conn, f"Left Role {i}", f"L{i} Co") for i in range(3)]
    applied = put(conn, "Applied Unrated", "AU Co", tier="reading", gate_cv=0, cv_match=40)
    conn.close()
    with serving(db) as port:
        shown = mark_of(fragment(port, rated).get("html", ""))
        post(port, "/rate", {"id": rated, "verdict": "up", "shown": shown})
        post(port, "/apply", {"id": applied})
        panes = {oid: fragment(port, oid).get("html", "") for oid in left}
    kept = ratings(db)
    own = [r for r in kept if r["implied"] is None]
    check([r["opportunity_id"] for r in own] == [rated]
          and not any(r["opportunity_id"] in left for r in kept),
          "a role with no rating has no entry: one rating made, one entry of his own, "
          "and none for the roles he left alone")
    data = collect(db)
    check(set(data["ratings"]) == {jobs_page.role_key({"role_key": rc.role_key("Rated Role", "R Co")})},
          "the page reads one role as rated and every other as unrated")
    check(all('class="rate-saved"' not in section(p) and "data-rated" not in section(p)
              for p in panes.values()),
          "an unrated role's pane shows no rating, right or wrong")
    implied = [r for r in kept if r["implied"] is not None]
    check(len(implied) == 1 and implied[0]["verdict"] is None
          and implied[0]["implied"] == "applied" and implied[0]["tier"] == "reading",
          "an implied entry holds the action and no up or down: applying for a Reading "
          "role is not recorded as placed right")
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        feedback_export.main(["--db", str(db), "--json"])
    exported = json.loads(out.getvalue())
    check(sorted(r["role"]["id"] for r in exported) == sorted([rated, applied])
          and [r["verdict"] for r in exported if r["implied"]] == [None],
          "the export lists the entries on file and nothing for a role with none")
    text = io.StringIO()
    with contextlib.redirect_stdout(text):
        feedback_export.main(["--db", str(db)])
    head = text.getvalue().splitlines()[0]
    check(head == "2 entries on file, 1 your own and 1 implied."
          and not re.search(r"\b(right|correct)\b", head),
          f"and counts entries, never roles placed right ({head!r})")
    sources = "\n".join((SCRIPTS / name).read_text(encoding="utf-8")
                        for name in ("role_ratings.py", "feedback_export.py"))
    check(not re.search(r"COUNT\(|\bsum\(.*verdict|accuracy|percent", sources),
          "nothing in the ratings code or the export works out a share placed right")


# ------------------------------------------------------------------ 5. implied entries

FROZEN = "2026-11-30T12:00:00Z"


@contextlib.contextmanager
def frozen_clock():
    saved = rc.now_iso
    rc.now_iso = lambda: FROZEN
    try:
        yield
    finally:
        rc.now_iso = saved


@contextlib.contextmanager
def ratings_off():
    """The actions as they ran before ratings: nothing read, nothing kept."""
    saved = (rr.shown_quietly, rr.record_implied, rr.undo_implied)
    rr.shown_quietly = lambda *_a, **_k: None
    rr.record_implied = lambda *_a, **_k: False
    rr.undo_implied = lambda *_a, **_k: 0
    try:
        yield
    finally:
        rr.shown_quietly, rr.record_implied, rr.undo_implied = saved


def seed_actions(db) -> dict:
    global _n
    _n = 5000          # the same rows in both databases
    conn = rc.get_db(db)
    ids = {
        "apply": card(conn, "Apply Role", "Ap Co", location="London"),
        "dismiss": put(conn, "Dismiss Role", "Di Co"),
        "dismiss_repost": put(conn, "Dismiss Role", "Di Co", location="Leeds",
                              tier="reading", gate_cv=0, cv_match=40),
        "ack": put(conn, "Ack Role", "Ac Co"),
        "close": put(conn, "Close Role", "Cl Co"),
        "applied_already": put(conn, "Held Role", "He Co", applied_at=ago(2)),
    }
    conn.close()
    return ids


def run_actions(db, ids) -> dict:
    """Mark applied, Dismiss, Acknowledge and Close role, then the undos."""
    out = {}
    with pointed_at(db), frozen_clock():
        out["apply"] = serve_dashboard.set_applied(ids["apply"], True)
        out["apply_again"] = serve_dashboard.set_applied(ids["apply"], True)
        out["dismiss"] = serve_dashboard.set_lifecycle(ids["dismiss"], "dismiss")
        out["dismiss_again"] = serve_dashboard.set_lifecycle(ids["dismiss"], "dismiss")
        out["dismiss_applied"] = serve_dashboard.set_lifecycle(ids["applied_already"], "dismiss")
        out["ack"] = serve_dashboard.set_acknowledged(ids["ack"], True)
        out["close"] = serve_dashboard.set_lifecycle(ids["close"], "close")
    return out


def run_undos(db, ids) -> dict:
    out = {}
    with pointed_at(db), frozen_clock():
        out["unapply"] = serve_dashboard.set_applied(ids["apply"], False)
        out["undismiss"] = serve_dashboard.set_lifecycle(ids["dismiss"], "undismiss")
        out["unack"] = serve_dashboard.set_acknowledged(ids["ack"], False)
        out["unclose"] = serve_dashboard.set_lifecycle(ids["close"], "unclose")
    return out


def implied_checks(tmp: Path) -> None:
    db, twin = tmp / "implied.sqlite", tmp / "implied-before.sqlite"
    ids = seed_actions(db)
    twin_ids = seed_actions(twin)
    check(ids == twin_ids and fingerprint(db) == fingerprint(twin),
          "two databases seeded alike, one to run the actions with ratings and one "
          "without, as they ran before")
    shown_before = pane(db, ids["apply"]).get("html", "")
    answers = run_actions(db, ids)
    with ratings_off():
        twin_answers = run_actions(twin, twin_ids)
    check(answers == twin_answers and fingerprint(db) == fingerprint(twin),
          "Mark applied, Dismiss, Acknowledge and Close role answer as they did before, "
          "refusals included, and leave every other table exactly as they did before")
    check(answers["apply"] == {"ok": True, "id": ids["apply"], "applied": True}
          and answers["dismiss"] == {"ok": True, "id": ids["dismiss"], "action": "dismiss"}
          and not answers["apply_again"]["ok"] and not answers["dismiss_again"]["ok"]
          and "marked applied" in answers["dismiss_applied"]["note"],
          "their answers are the ones the page reads, and a second press and a dismiss "
          "of an applied role are refused as before")
    kept = ratings(db)
    by_action = {r["implied"]: r for r in kept}
    check(len(kept) == 2 and set(by_action) == {"applied", "dismissed"}
          and all(r["verdict"] is None and r["wrong"] is None and r["belongs"] is None
                  and r["note"] is None and r["undone_at"] is None for r in kept),
          "Mark applied and Dismiss each leave one implied entry, with no up or down "
          "and no reason, the actions collecting none; the refused presses leave none")
    check(by_action["applied"]["opportunity_id"] == ids["apply"]
          and by_action["applied"]["rated_at"] == FROZEN
          and by_action["dismissed"]["opportunity_id"] == ids["dismiss"]
          and by_action["dismissed"]["rated_at"] == FROZEN,
          "each on the role acted on, at the moment of the action")
    gates = json.loads(by_action["applied"]["gates"])
    check(by_action["applied"]["tier"] == "question"
          and pill_of(shown_before) == "One question away"
          and gates["location"]["state"] == rc.NOT_READ
          and gates["location"]["reason"] == "London"
          and by_action["applied"]["score_basis"] == "card",
          "the applied entry's snapshot is what the pane showed before the stamp: a "
          "role scored on its card, One question away, Location not read yet")
    check(by_action["dismissed"]["tier"] == "top"
          and json.loads(by_action["dismissed"]["gates"])["cv"]["figure"] == 80
          and by_action["dismissed"]["score_basis"] == "spec",
          "the dismissed entry is one entry for the role, on the face of its two "
          "adverts, with that face's score")
    check(not [r for r in kept if r["opportunity_id"] in (ids["ack"], ids["close"])],
          "Acknowledge and Close role are not ratings and leave no entry")

    undone = run_undos(db, ids)
    with ratings_off():
        twin_undone = run_undos(twin, twin_ids)
    after = {r["implied"]: r for r in ratings(db)}
    check(undone == twin_undone and fingerprint(db) == fingerprint(twin),
          "the undos answer and write as they did before")
    check(len(after) == 2 and all(r["undone_at"] == FROZEN for r in after.values())
          and all(after[k]["rated_at"] == FROZEN and after[k]["gates"] == by_action[k]["gates"]
                  for k in after),
          "Undo applied and Undo dismiss leave the implied entry on file, marked undone")
    model = jobs_page.build_model(collect(db))
    listed = {o["id"] for o in model["all_lists"]["unrated"]}
    check({ids["apply"], ids["dismiss"]} <= listed,
          "and a role with only an implied entry is still not yet rated by him")

    # Applying again after an undo is a new signal, and its undo marks only it.
    with pointed_at(db), frozen_clock():
        serve_dashboard.set_applied(ids["apply"], True)
    again = [r for r in ratings(db) if r["implied"] == "applied"]
    check(len(again) == 2 and again[0]["undone_at"] == FROZEN and again[1]["undone_at"] is None,
          "marking it applied again adds a second implied entry, and the first stays undone")

    # The actions never fail for the ratings.
    broken = tmp / "implied-broken.sqlite"
    broken_ids = seed_actions(broken)
    real = rr.shown
    err = io.StringIO()

    def boom(*_a, **_k):
        raise RuntimeError("the ratings are broken")

    rr.shown = boom
    try:
        with contextlib.redirect_stderr(err):
            got = run_actions(broken, broken_ids)
    finally:
        rr.shown = real
    check(broken_ids == ids and got == answers and not ratings(broken)
          and err.getvalue().count("no snapshot for role") >= 2,
          "with the snapshot failing, Mark applied and Dismiss still run as before, keep "
          "no entry and say so in one line each on stderr")
    raw = sqlite3.connect(broken)
    raw.execute("DROP TABLE role_ratings")
    raw.commit()
    raw.close()
    conn = sqlite3.connect(broken)
    conn.row_factory = sqlite3.Row
    state = {"id": broken_ids["ack"], "snapshot": rr.snapshot(
        dict(conn.execute("SELECT * FROM opportunities WHERE id = ?",
                          (broken_ids["ack"],)).fetchone()))}
    wrote = rr.record_implied(conn, rr.APPLIED, state)
    cleared = rr.undo_implied(conn, broken_ids["ack"], None, rr.APPLIED)
    conn.close()
    check(wrote is False and cleared == 0,
          "and on a connection whose database has no ratings table yet, keeping an "
          "implied entry and marking one undone both do nothing")

    # The Jobs pane says what it showed. Pressed on a pane Radar has since
    # scored or sorted the role out of, the action runs and leaves no entry.
    seen_db = tmp / "implied-seen.sqlite"
    conn = rc.get_db(seen_db)
    stale_dismiss = put(conn, "Stale Dismiss", "Sd Co")
    fresh_dismiss = put(conn, "Fresh Dismiss", "Fd Co")
    stale_apply = put(conn, "Stale Apply", "Sa Co")
    fresh_apply = put(conn, "Fresh Apply", "Fa Co")
    no_mark = put(conn, "No Mark", "Nm Co")
    junk_mark = put(conn, "Junk Mark", "Jm Co")
    conn.close()
    with serving(seen_db) as port:
        marks = {oid: mark_of(fragment(port, oid).get("html", ""))
                 for oid in (stale_dismiss, fresh_dismiss, stale_apply, fresh_apply)}
        raw = sqlite3.connect(seen_db)
        raw.execute("UPDATE opportunities SET tier = 'reading', gate_cv = 0, cv_match = 40"
                    " WHERE id IN (?, ?)", (stale_dismiss, stale_apply))
        raw.commit()
        raw.close()
        got = {
            "stale dismiss": post(port, "/dismiss", {"id": stale_dismiss,
                                                     "shown": marks[stale_dismiss]}),
            "fresh dismiss": post(port, "/dismiss", {"id": fresh_dismiss,
                                                     "shown": marks[fresh_dismiss]}),
            "stale apply": post(port, "/apply", {"id": stale_apply, "shown": marks[stale_apply]}),
            "fresh apply": post(port, "/apply", {"id": fresh_apply, "shown": marks[fresh_apply]}),
            "no mark": post(port, "/dismiss", {"id": no_mark}),
            "junk mark": post(port, "/apply", {"id": junk_mark, "shown": 12345}),
        }
    stamps = {r[0]: (r[1], r[2]) for r in sqlite3.connect(seen_db).execute(
        "SELECT id, dismissed_at, applied_at FROM opportunities")}
    kept_for = {r["opportunity_id"]: r for r in ratings(seen_db)}
    check(all(status == 200 and body.get("ok") for status, body in got.values())
          and stamps[stale_dismiss][0] and stamps[fresh_dismiss][0] and stamps[no_mark][0]
          and stamps[stale_apply][1] and stamps[fresh_apply][1] and stamps[junk_mark][1],
          "Dismiss and Mark applied run the same whatever the pane says it showed")
    check(set(kept_for) == {fresh_dismiss, fresh_apply, no_mark, junk_mark}
          and kept_for[fresh_dismiss]["tier"] == "top" and kept_for[fresh_apply]["tier"] == "top",
          "pressed on a pane that still shows what Radar shows, each leaves its implied "
          "entry; on a pane Radar has since sorted the role out of, none, because there "
          "is no snapshot of what he acted on; and a page that sends no mark, as the "
          f"archive and Prepare application do, leaves one as before ({sorted(kept_for)})")
    check(rr.pane_mark({"shown": "abc"}) == "abc" and rr.pane_mark({"shown": ""}) is None
          and rr.pane_mark({"shown": 5}) is None and rr.pane_mark({"shown": "x" * 65}) is None
          and rr.pane_mark(None) is None and rr.pane_mark({}) is None,
          "the mark a page sends is text of a sensible length or it is no mark")

    # The applications board: a move into Applied marks the role applied too.
    board = tmp / "implied-board.sqlite"
    conn = rc.get_db(board)
    role = put(conn, "Board Role", "Bo Co", tier="question", gate_rate=0, rate_band="below",
               gate_rate_note="£400/day is under the £700 floor", pay_min=400.0, pay_max=400.0)
    ref = applications.role_ref({"id": role, "role_key": rc.role_key("Board Role", "Bo Co")})
    conn.execute("INSERT INTO tailored_cvs (role_ref, opportunity_id, saved_text, saved_name,"
                 " saved_at) VALUES (?,?,?,?,?)", (ref, role, "# CV", "CV - Board", ago(1)))
    conn.commit()
    applications.on_saved(conn, {"id": role, "role_key": rc.role_key("Board Role", "Bo Co")})
    conn.commit()
    app_id = conn.execute("SELECT id FROM applications WHERE role_ref = ?", (ref,)).fetchone()[0]
    moved = applications.move(conn, app_id, "applied", expect="preparing", now=FROZEN)
    on_board = ratings(board)
    back = applications.move(conn, app_id, "preparing", expect="applied", now=FROZEN, undo=True)
    conn.close()
    after_back = ratings(board)
    check(moved.get("ok") and len(on_board) == 1 and on_board[0]["implied"] == "applied"
          and on_board[0]["opportunity_id"] == role and on_board[0]["tier"] == "question"
          and json.loads(on_board[0]["gates"])["rate"]["state"] == rc.FAILS,
          "a move to Applied on the applications board marks the role applied, and "
          "leaves the same implied entry, with what Jobs showed for the role")
    check(back.get("ok") and len(after_back) == 1 and after_back[0]["undone_at"] is not None,
          "and moving it back, which clears the stamp, marks the entry undone")


# ------------------------------------------------------------------ 6. Not yet rated

def unrated_checks(tmp: Path) -> None:
    db = tmp / "unrated.sqlite"
    conn = rc.get_db(db)
    top_a = put(conn, "Top A", "TA Co", cv_match=90)
    top_b = put(conn, "Top B", "TB Co", cv_match=85, region="uk")
    question = put(conn, "Question A", "QA Co", tier="question", gate_rate=0, cv_match=75,
                   gate_rate_note="£400/day is under the £700 floor", rate_band="below",
                   region="uk")
    reading = put(conn, "Reading A", "RA Co", tier="reading", gate_cv=0, cv_match=40)
    chain_a = put(conn, "Chain Role", "Ch Co", tier="question", gate_location=0, cv_match=70,
                  location="Leeds")
    chain_b = put(conn, "Chain Role", "Ch Co", tier="reading", gate_cv=0, cv_match=30,
                  location="York", first_seen=ago(9), last_seen=ago(8))
    filtered = put(conn, "Filtered A", "FA Co", tier="filtered", gate_sector=0, cv_match=5,
                   filter_reason="Not medtech")
    acked = put(conn, "Acked A", "AA Co", acknowledged_at=ago(1))
    applied = put(conn, "Applied A", "AP Co", applied_at=ago(1))
    dismissed = put(conn, "Dismissed A", "DA Co", dismissed_at=ago(1))
    closed = put(conn, "Closed A", "CA Co", closed_at=ago(1), closed_source="manual")
    conn.close()
    open_ids = [top_a, top_b, question, chain_a, reading]

    html = page(db, view="unrated")
    menu = re.search(r'<ul class="show-list".*?</ul>', html, re.S).group(0)
    labels = [words(x) for x in re.findall(r"<li>(.*?)</li>", menu, re.S)]
    check(labels[:4] == ["Open roles 5", "Not yet rated 5", "Acknowledged 1", "Filtered 1"]
          and len(labels) == 5 and labels[4].startswith("Applied ")
          and 'href="/jobs?show=unrated" aria-current="page"' in menu
          and "Show: Not yet rated" in words(html),
          f"the Show menu has Not yet rated, with how many are left to rate ({labels})")
    groups = re.findall(r'<section class="group" aria-labelledby="group-(\w+)" data-tier="(\w+)">',
                        html)
    check(groups == [("top", "top"), ("question", "question"), ("reading", "reading")]
          and rows_of(html) == open_ids,
          "it lists the open roles with no rating, under the usual tiers and in the open "
          f"view's order ({rows_of(html)})")
    check(not {filtered, acked, applied, dismissed, closed, chain_b} & set(rows_of(html)),
          "and no filtered, acknowledged, applied, dismissed or closed role, and one row "
          "for a repost chain")
    open_html = page(db, view="open")
    same = all(row_html(html, oid).replace("?show=unrated", "") == row_html(open_html, oid)
               and row_html(html, oid) for oid in open_ids)
    check(same, "its rows are the open view's rows with no mark added, only the address "
                "keeping the view")
    check("Back to the open roles" in html and "Filtered, 1 role" not in html,
          "and the view links back to the open roles")
    # The location chips narrow the view as they narrow the open roles.
    uk = build_dashboard.render_jobs_page(collect(db), CFG, "t", None, "unrated", True,
                                          loc=("uk",))
    check(rows_of(uk) == [top_b, question]
          and re.search(r'Top prospects</button><span class="group-count">1 of 2</span>', uk)
          and re.search(r'One question away</button><span class="group-count">1 of 2</span>', uk)
          and f'href="/jobs/{top_b}?show=unrated&loc=uk"' in uk
          and "Not yet rated 5" in words(uk),
          "the location chips narrow it too, each tier counting what it shows of its "
          "roles left to rate, and the menu still counting them all")

    with serving(db) as port:
        first = fragment(port, top_a, "&show=unrated")
        status, got = post(port, "/rate", {"id": top_a, "verdict": "up",
                                           "shown": mark_of(first.get("html", ""))})
        s_q, b_q = call(port, "GET",
                        f"/jobs?part=queue&show=unrated&reading=1&current={top_a}",
                        headers={"Host": f"127.0.0.1:{port}"})
        s_lazy, b_lazy = call(port, "GET", "/jobs?part=queue&show=unrated",
                              headers={"Host": f"127.0.0.1:{port}"})
        rated_pane = fragment(port, top_a, "&show=unrated")
        next_pane = fragment(port, top_b, "&show=unrated")
        s_r, b_r = call(port, "GET", "/jobs?part=reading&show=unrated",
                        headers={"Host": f"127.0.0.1:{port}"})
    check(first.get("listed") is True and first.get("url") == f"/jobs/{top_a}?show=unrated",
          "a role's pane in the view keeps the view in its address")
    after = page(db, view="unrated")
    check(status == 200 and rows_of(after) == open_ids[1:]
          and "Not yet rated 4" in words(after)
          and rows_of(json.loads(b_q)["html"]) == open_ids[1:]
          and json.loads(b_q)["unrated"] == 4
          and re.search(r'Not yet rated <span class="chip-count" data-unrated-count>4</span>',
                        after) is not None,
          "rating a role takes it out of the list and off the count, the page and the "
          "queue fragment alike, and the fragment carries the count for the Show menu")
    check(rated_pane.get("listed") is False
          and f'data-step="next" data-id="{top_b}"' in rated_pane.get("html", "")
          and 'pn-prev is-disabled' in rated_pane.get("html", "")
          and 'class="rate-saved"' in rated_pane.get("html", ""),
          "the role just rated stays on the pane with its rating, and its Next is the "
          "next role left to rate")
    check(f'data-step="next" data-id="{question}"' in next_pane.get("html", "")
          and 'pn-prev is-disabled' in next_pane.get("html", "")
          and f'href="/jobs/{question}?show=unrated"' in next_pane.get("html", ""),
          "Previous and Next step through the roles left to rate, skipping the rated one")
    lazy = json.loads(b_lazy)["html"] if s_lazy == 200 else ""
    check(s_r == 200 and rows_of(json.loads(b_r)["html"]) == [reading]
          and f'href="/jobs/{reading}?show=unrated"' in json.loads(b_r)["html"]
          and reading not in rows_of(lazy)
          and 'id="group-reading-rows" hidden data-lazy="1"' in lazy,
          "Reading folds here as it does in the open roles, and its rows load into the "
          "view when it is opened")

    # A rating made on one advert of a chain rates the role.
    with serving(db) as port:
        old_advert = fragment(port, chain_b)
        s_chain, r_chain = post(port, "/rate", {
            "id": chain_b, "verdict": "down", "wrong": ["location"],
            "shown": mark_of(old_advert.get("html", ""))})
    chain_entry = ratings(db)[-1]
    left = page(db, view="unrated")
    check(old_advert.get("id") == chain_a and s_chain == 200
          and chain_entry["opportunity_id"] == chain_a and chain_a not in rows_of(left)
          and 'class="rate-saved"' in pane(db, chain_b).get("html", ""),
          "a rating made from any advert of a repost chain goes on the role's face, shows "
          "on every advert of the chain, and takes the role off the list")

    # Everything rated: the view says so.
    with serving(db) as port:
        for oid in (top_b, question, reading):
            got_pane = fragment(port, oid)
            post(port, "/rate", {"id": oid, "verdict": "up",
                                 "shown": mark_of(got_pane.get("html", ""))})
    done = page(db, view="unrated")
    check(not rows_of(done) and "No open role is left to rate." in done
          and "Not yet rated 0" in words(done) and rows_of(page(db, view="open")) == open_ids,
          "with every open role rated the list is empty and says so, and the open roles "
          "are as they were")


# ------------------------------------------------------------------ 7. the snapshot

def snapshot_checks(tmp: Path) -> None:
    db = tmp / "snapshot.sqlite"
    conn = rc.get_db(db)
    full = put(conn, "Read In Full", "Full Co", location="London",
               gate_location_note="“three days a week in the office”. 3 office days a week "
                                  "in London, your most is 3.",
               gate_rate_note="“£100,000 to £150,000”. At or above your £90,000 a year "
                              "salary floor.",
               salary_rate="£100,000 to £150,000", pay_period="year", pay_min=100000.0,
               pay_max=150000.0, cv_match=72, gate_cv_note="72% clears the 70% pass mark",
               engagement_type="permanent", location_stated=1,
               description_text="Three days a week in the office. £100,000 to £150,000.",
               description_hash=rc.description_version(
                   "Three days a week in the office. £100,000 to £150,000."))
    silent = put(conn, "Read And Silent", "Silent Co", gate_rate=None, gate_rate_note=None,
                 salary_rate="Competitive", pay_currency=None, pay_period=None, pay_min=None,
                 pay_max=None, rate_stated=0, rate_band=None, gate_location=None,
                 gate_location_note=None, location_stated=0)
    on_card = card(conn, "On The Card", "Card Co", location="London", salary_rate="£95,000",
                   pay_period="year", pay_min=95000.0, pay_max=95000.0, cv_match=74)
    chain_a = card(conn, "Two Places", "Chain Co", location="Guildford", tier="question")
    chain_b = card(conn, "Two Places", "Chain Co", location="Reading", tier="question")
    filtered = put(conn, "Filtered Out", "Filter Co", tier="filtered", gate_sector=0,
                   gate_sector_note="Fintech", cv_match=12, filter_reason="Not medtech")
    conn.close()
    stored = {r[0]: r for r in sqlite3.connect(db).execute(
        "SELECT id, tier, score_basis, prompt_version, cv_version, scored_at FROM opportunities")}

    cases = {"read in full": full, "read with nothing stated": silent,
             "scored on the card": on_card, "a chain scored on its cards": chain_a,
             "filtered": filtered}
    panes, entries = {}, {}
    with serving(db) as port:
        for name, oid in cases.items():
            query = "&show=filtered" if name == "filtered" else ""
            panes[name] = fragment(port, oid, query).get("html", "")
            post(port, "/rate", {"id": oid, "verdict": "down", "wrong": ["sector"],
                                 "shown": mark_of(panes[name])})
            entries[name] = ratings(db)[-1]

    def matches(name: str) -> bool:
        shown, entry = tiles(panes[name]), entries[name]
        kept = json.loads(entry["gates"])
        same_gates = (set(kept) == {"sector", "cv", "location", "rate"} == set(shown)
                      and all(kept[g]["word"] == shown[g]["word"]
                              and kept[g]["reason"] == shown[g]["reason"]
                              and kept[g].get("figure") == shown[g]["figure"] for g in kept))
        tier_words = {**jobs_page.TIER_WORDS}
        return same_gates and tier_words.get(entry["tier"]) == pill_of(panes[name])

    for name in cases:
        check(matches(name) and len(tiles(panes[name])) == 4,
              f"the snapshot of a role {name} is the tier and the four tiles the pane "
              f"showed, word for word ({json.loads(entries[name]['gates'])})")

    e_full, e_card = entries["read in full"], entries["scored on the card"]
    g_full, g_card = json.loads(e_full["gates"]), json.loads(e_card["gates"])
    check(e_full["tier"] == "top" and e_full["score_basis"] == "spec"
          and [g_full[g]["state"] for g in ("sector", "cv", "location", "rate")]
          == [rc.PASSES] * 4 and g_full["cv"]["figure"] == 72
          and "three days a week in the office" in g_full["location"]["reason"]
          and "£90,000 a year salary floor" in g_full["rate"]["reason"],
          "read in full: Top prospects, the full description, four passes with their "
          "reasons and the CV figure")
    check(e_card["tier"] == "question" and stored[on_card][1] == "top"
          and e_card["score_basis"] == "card"
          and g_card["location"] == {"state": rc.NOT_READ, "word": "Not read yet",
                                     "reason": "London"}
          and g_card["rate"] == {"state": rc.NOT_READ, "word": "Not read yet",
                                 "reason": "£95,000"}
          and "no hybrid" not in e_card["gates"] and "No figure" not in e_card["gates"],
          "scored on the card: One question away as the pane had it, whatever tier is "
          "stored, Location and Rate not read yet with the card's place and pay, and "
          "nothing the card's score said of the advert")
    g_silent = json.loads(entries["read with nothing stated"]["gates"])
    check(g_silent["location"]["state"] == rc.NOT_STATED
          and g_silent["location"]["reason"] == rc.LOCATION_NOT_STATED_NOTE
          and g_silent["rate"]["state"] == rc.NOT_STATED
          and g_silent["rate"]["reason"] == rc.RATE_NOT_STATED_NOTE,
          "read with nothing stated: Location and Rate not stated, which the scoring "
          "record cannot tell from not judged")
    g_chain = json.loads(entries["a chain scored on its cards"]["gates"])
    check(g_chain["location"]["reason"] in ("Guildford / Reading", "Reading / Guildford")
          and tiles(panes["a chain scored on its cards"])["location"]["reason"]
          == g_chain["location"]["reason"] and chain_b,
          "a repost chain: the places of both adverts, as the pane said them")
    check(entries["filtered"]["tier"] == "filtered"
          and entries["filtered"]["filter_reason"] == "Not medtech"
          and all(entries[n]["filter_reason"] is None for n in cases if n != "filtered"),
          "a Filtered role's snapshot holds why it was filtered, as its pane says")
    check(all(entries[n]["prompt_version"] == stored[cases[n]][3]
              and entries[n]["cv_version"] == stored[cases[n]][4]
              and entries[n]["scored_at"] == stored[cases[n]][5]
              and entries[n]["score_basis"] == stored[cases[n]][2] for n in cases)
          and e_full["prompt_version"] == "64692aa6"
          and e_full["cv_version"] == "cv-20261029-091500.md"
          and e_card["prompt_version"] == "pre-record" and e_card["cv_version"] is None,
          "each holds card or full description, the scorer prompt version, the CV "
          "version and the date of the score, which finds it in the scoring record")
    with pointed_at(db):
        conn = rc.get_db(db)
        state = rr.shown(conn, full)
        conn.close()
    check(state["mark"] == mark_of(panes["read in full"])
          and rr.mark(rr.snapshot_of(rr._entry({**e_full, "role_key": None})))
          == state["mark"],
          "the mark the pane carries is the mark of the snapshot that is kept")


# ------------------------------------------------------------------ 8. the export

def export_checks(tmp: Path) -> None:
    db = tmp / "export.sqlite"
    conn = rc.get_db(db)
    up = put(conn, "Export Up", "Up Co", location="Leeds")
    down = card(conn, "Export Down", "Down Co", location="London")
    gone = put(conn, "Export Gone", "Gone Co", tier="reading", gate_cv=0, cv_match=41,
               location="York")
    put(conn, "Export Unrated", "Quiet Co")
    conn.close()
    with serving(db) as port:
        post(port, "/rate", {"id": up, "verdict": "up", "note": "Right team.\nRight kit.",
                             "shown": mark_of(fragment(port, up).get("html", ""))})
        post(port, "/rate", {"id": down, "verdict": "down", "wrong": ["cv", "not_wanted"],
                             "belongs": "not_for_me", "note": "Not my field.",
                             "shown": mark_of(fragment(port, down).get("html", ""))})
        post(port, "/dismiss", {"id": gone})
        post(port, "/apply", {"id": up})
        post(port, "/unapply", {"id": up})
    conn = rc.get_db(db)       # settle the journal, so the file is still while it is read
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()
    before_bytes = hashlib.sha256(Path(db).read_bytes()).hexdigest()
    before_rows = fingerprint(db, leave=())
    text, as_json = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(text):
        code_text = feedback_export.main(["--db", str(db)])
    with contextlib.redirect_stdout(as_json):
        code_json = feedback_export.main(["--db", str(db), "--json"])
    check(code_text == 0 and code_json == 0
          and hashlib.sha256(Path(db).read_bytes()).hexdigest() == before_bytes
          and fingerprint(db, leave=()) == before_rows,
          "the export runs, as text and as JSON, and the database is byte for byte as "
          "it was")
    source = (SCRIPTS / "feedback_export.py").read_text(encoding="utf-8")
    conn = feedback_export.open_read_only(db)
    try:
        conn.execute("INSERT INTO role_ratings (opportunity_id, rated_at, verdict)"
                     " VALUES (1, 'x', 'up')")
        wrote = True
    except sqlite3.OperationalError as err:
        wrote = "readonly" not in str(err)
    finally:
        conn.close()
    check(not wrote and "mode=ro" in source and "get_db" not in source
          and not re.search(r"\b(INSERT|UPDATE|DELETE|CREATE|ALTER|DROP)\b", source),
          "it opens the database read only: a write through its connection is refused, "
          "and its source holds no statement that writes")
    records = json.loads(as_json.getvalue())
    check([r["id"] for r in records] == [1, 2, 3, 4]
          and [r["implied"] for r in records] == [False, False, True, True]
          and [r["action"] for r in records] == [None, None, "dismissed", "applied"]
          and [r["verdict"] for r in records] == ["up", "down", None, None],
          "every entry is there, oldest first, each saying whether it was implied, the "
          "two implied ones included")
    r_up, r_down, r_gone, r_applied = records
    check(r_up["role"] == {"id": up, "title": "Export Up", "company": "Up Co", "place": "Leeds"}
          and r_down["role"]["place"] == "London" and r_gone["role"]["title"] == "Export Gone",
          "each with its role's title, company and place")
    check(r_down["wrong"] == ["cv", "not_wanted"] and r_down["belongs"] == "not_for_me"
          and r_down["words"] == "Not my field." and r_up["words"] == "Right team.\nRight kit."
          and r_applied["undone_at"] and not r_gone["undone_at"],
          "his rating, what was wrong, where it belongs and his words, and an implied "
          "entry whose action was undone says when")
    snap = r_down["snapshot"]
    check(set(snap) == {"tier", "filter_reason", "gates", "score_basis", "prompt_version",
                        "cv_version", "scored_at"}
          and snap["tier"] == "question" and snap["score_basis"] == "card"
          and snap["gates"]["location"] == {"state": rc.NOT_READ, "word": "Not read yet",
                                            "reason": "London"}
          and r_up["snapshot"]["gates"]["cv"]["figure"] == 80
          and r_gone["snapshot"]["tier"] == "reading",
          "and its snapshot: the tier, the four gates with their states and reasons, "
          "card or full description, the prompt version and the CV version")
    out = text.getvalue()
    blocks = out.split("\n\n")
    check(blocks[0] == "4 entries on file, 2 your own and 2 implied." and len(blocks) == 5
          and all(b.startswith(f"Rating {i}, ") for i, b in enumerate(blocks[1:], 1)),
          "the text is one block an entry under a line that counts them")
    check("  Role       Export Up, Up Co, Leeds (role %d)" % up in blocks[1]
          and "  Implied    no" in blocks[1] and "  Rating     Placed right" in blocks[1]
          and "  Words      Right team.\n             Right kit." in blocks[1]
          and "  Shown      Top prospects, scored on the full description" in blocks[1]
          and "  CV match   Passes, 80%. 80% clears the 70% pass mark" in blocks[1]
          and "  Prompt     64692aa6" in blocks[1]
          and "  CV         cv-20261029-091500.md" in blocks[1],
          "a rating of his own reads plainly, a labelled line for each thing it holds")
    check("  Wrong      CV match, Scored right, not a role I want" in blocks[2]
          and "  Belongs    Not for me" in blocks[2]
          and "  Shown      One question away, scored on the card" in blocks[2]
          and "  Location   Not read yet. London" in blocks[2],
          "a placed wrong says what was wrong and where it belongs, in the pills' words")
    check("  Implied    yes, by Dismiss" in blocks[3] and "Rating  " not in blocks[3]
          and "  Implied    yes, by Mark applied, undone " in blocks[4]
          and "Placed" not in blocks[3] + blocks[4],
          "an implied entry says which action left it and whether it was undone, and "
          "no up or down")
    check("Export Unrated" not in out and "Export Unrated" not in as_json.getvalue(),
          "a role with no rating is not in the export")
    # Rows a hand or an older build could leave do not stop the export.
    odd = tmp / "export-odd.sqlite"
    conn = rc.get_db(odd)
    role = put(conn, "Odd Role", "Odd Co")
    for values in ((role, "", "up", None, "{not json", None, "junk", "[1, 2", "mystery"),
                   (424242, ago(0), None, "dismissed", None, None, None, None, None),
                   (role, ago(0), "down", None, '"rate"', "top", None, '{"rate": 7}', "top")):
        conn.execute("INSERT INTO role_ratings (opportunity_id, rated_at, verdict, implied,"
                     " wrong, belongs, note, gates, tier) VALUES (?,?,?,?,?,?,?,?,?)", values)
    conn.commit()
    conn.close()
    odd_text, odd_json = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(odd_text):
        odd_code = feedback_export.main(["--db", str(odd)])
    with contextlib.redirect_stdout(odd_json):
        odd_code_json = feedback_export.main(["--db", str(odd), "--json"])
    odd_records = json.loads(odd_json.getvalue()) if odd_code_json == 0 else []
    check(odd_code == 0 and odd_code_json == 0 and len(odd_records) == 3
          and odd_records[0]["wrong"] == [] and odd_records[0]["snapshot"]["gates"] == {}
          and odd_records[1]["role"] == {"id": 424242, "title": None, "company": None,
                                         "place": None}
          and "Untitled role (role 424242)" in odd_text.getvalue()
          and "  Shown      mystery" in odd_text.getvalue(),
          "a column that is not the JSON it should be, a tier it does not know and an "
          "entry whose role is gone are printed as far as they can be read, and stop "
          "nothing")
    missing = io.StringIO()
    with contextlib.redirect_stderr(missing):
        code_missing = feedback_export.main(["--db", str(tmp / "nowhere.sqlite")])
    check(code_missing == 1 and "No database at" in missing.getvalue()
          and not (tmp / "nowhere.sqlite").exists(),
          "and a path with no database is an error that makes no file")


# ------------------------------------------------------------------ 9. wording and look

def wording_checks(tmp: Path) -> None:
    db = tmp / "wording.sqlite"
    conn = rc.get_db(db)
    one = put(conn, "Wording Role", "Word Co")
    conn.close()
    unrated = section(pane(db, one).get("html", ""))
    with serving(db) as port:
        post(port, "/rate", {"id": one, "verdict": "down", "wrong": ["rate"],
                             "belongs": "reading", "note": "Low.",
                             "shown": mark_of(fragment(port, one).get("html", ""))})
    rated = section(pane(db, one).get("html", ""))
    queue = page(db, view="unrated")
    script = jobs_page.JOBS_SCRIPT
    said = [words(unrated), words(rated), rr.STALE_NOTE, rr.UNSCORED_NOTE,
            words(jobs_page.rating_saved_html(rr._entry({**ratings(db)[-1], "role_key": None}),
                                              stands=False)),
            *rr.VERDICT_WORDS.values(), *rr.WRONG_WORDS.values(), *rr.BELONGS_WORDS.values(),
            *rr.NOTE_LABELS.values(), jobs_page.VIEW_WORDS["unrated"],
            "No open role is left to rate.", "No role left to rate here.",
            *re.findall(r"'((?:Rating saved|Nothing is marked|That did not save)[^']*)'", script)]
    marks = {"a middle dot": "·", "an em dash": "—", "an en dash": "–",
             "a semicolon": ";", "an exclamation mark": "!"}
    found = [f"{name} in {text[:40]!r}" for text in said for name, mark in marks.items()
             if mark in text]
    check(len(said) >= 20 and not found,
          f"nothing the control says holds a middle dot, a dash, a semicolon or an "
          f"exclamation mark ({found})")
    check(words(rated).startswith("Your rating Placed wrong")
          and jobs_page._day(ratings(db)[-1]["rated_at"]) in words(rated)
          and "What was wrong Rate Where it belongs Reading Why Low. Change" in words(rated),
          f"a saved rating reads: the rating, the date, what he marked and his words, "
          f"then Change ({words(rated)[:120]!r})")
    both = unrated + rated
    check("accesskey" not in both and "data-key" not in both and "<kbd" not in both
          and script.count("addEventListener('keydown'") == 1
          and "e.key === 'Escape'" in script,
          "the control has no key of its own: no access key, no key hint, and the page's "
          "one key handler is still Escape for the Show menu")
    css = jobs_page.JOBS_CSS
    block = css[css.find("/* Your rating"):css.find(".no-selection{")]
    check(".rate-choice .btn svg,.rate-verdict svg{flex:none;color:var(--group-jobs)}" in block
          and 'class="gchip g-jobs"' in unrated
          and re.search(r'<section class="psec rating"[^>]*><header class="sec-head">'
                        r'<span class="gchip g-jobs"', unrated) is not None,
          "the thumbs take the Jobs page colour, on the buttons, the saved rating and "
          "the section's chip")
    check(block and "border-left" not in block and "box-shadow" not in block
          and "inset" not in block,
          "no accent bar on the left edge of anything in the control")
    classes = set(re.findall(r'class="([^"]+)"', both))
    known = {"psec rating", "sec-head", "gchip g-jobs", "sec-title", "pcard g-jobs glow-faint",
             "btn btn-secondary", "ar-field", "ar-in rate-note", "ar-go", "seg-row", "seg",
             "ar-err", "facts", "dv", "dv-in", "dv-i", "visually-hidden"}
    own = {"rate-box", "rate-edit", "rate-choice", "rate-form", "rate-acts", "rate-saved",
           "rate-verdict", "rate-when", "rate-words"}
    check(classes <= known | own and known <= classes,
          "it is built from the page's own section, card, button, field and pill styles, "
          f"with layout classes of its own and no new look ({sorted(classes - known - own)})")
    frame = page_frame.FRAME_CSS + page_frame.GROUPS_CSS + page_frame.TITLES_CSS
    import add_role_page
    have = css + frame + add_role_page.CSS
    styled = {name for cls in known for name in cls.split()} - {"rating", "rate-note"}
    check(all(re.search(r"\." + re.escape(name) + r"(?![\w-])", have) for name in styled),
          "and every one of those styles is on the Jobs page "
          f"({sorted(n for n in styled if not re.search(chr(92) + '.' + re.escape(n) + r'(?![' + chr(92) + 'w-])', have))})")
    check("@media (pointer:coarse){.rate-form .rate-note{font-size:16px;line-height:24px}}" in block
          and ".rate-choice{display:flex;flex-wrap:wrap;gap:8px}" in block
          and "@media (pointer:coarse){.seg span,.ar-go" in add_role_page.CSS
          and re.search(r"@media \(max-width:767\.98px\)\{[^@]*\.btn,\.chip\{height:44px\}",
                        css, re.S) is not None
          and not re.search(r"\.rate-[a-z-]+\{[^}]*\b(?:min-)?width:\d{3,}px", block),
          "on a phone the buttons, the pills and Save are 44px targets, the buttons wrap, "
          "the text box does not zoom the page, and nothing has a fixed width")
    check("Show: Not yet rated" in words(queue),
          "the Show menu says Not yet rated")

    # Nothing reads a rating to change a role.
    readers = sorted(p.name for p in SCRIPTS.glob("*.py")
                     if "role_ratings" in p.read_text(encoding="utf-8"))
    check(readers == ["applications.py", "build_dashboard.py", "feedback_export.py",
                      "jobs_page.py", "role_ratings.py", "serve_dashboard.py"],
          "no scorer, re-sort or tier reads the ratings: only the pane, the page's read, "
          f"the two actions and the export name them ({readers})")
    source = (SCRIPTS / "role_ratings.py").read_text(encoding="utf-8")
    check(not re.search(r"(UPDATE|INSERT( OR \w+)? INTO|DELETE FROM|REPLACE INTO)\s+opportunities",
                        source)
          and not re.search(r"(UPDATE|DELETE FROM)\s+score_history", source)
          and "DELETE FROM role_ratings" not in source,
          "the ratings code writes to no table but its own, and deletes nothing")


# ------------------------------------------------------------------ a rating is of one placing

def placing_checks(tmp: Path) -> None:
    db = tmp / "placing.sqlite"
    conn = rc.get_db(db)
    moved = put(conn, "Moved Role", "Mo Co")
    steady = put(conn, "Steady Role", "St Co")
    read_later = card(conn, "Read Later", "Rl Co", location="Leeds")
    chain_a = card(conn, "Seen Again", "Sa Co", location="Guildford", tier="question",
                   last_seen=ago(1))
    chain_b = card(conn, "Seen Again", "Sa Co", location="Reading", tier="question",
                   last_seen=ago(2), source_url="https://www.linkedin.com/jobs/view/7999999/")
    conn.close()
    with serving(db) as port:
        for oid in (moved, steady, read_later, chain_a):
            post(port, "/rate", {"id": oid, "verdict": "up", "note": "Fits.",
                                 "shown": mark_of(fragment(port, oid).get("html", ""))})
    first = ratings(db)
    before = {oid: section(pane(db, oid).get("html", "")) for oid in (moved, steady, read_later)}
    check(len(first) == 4 and not jobs_page.build_model(collect(db))["lists"]["unrated"]
          and all("Was in" not in words(s) and 'class="rate-saved"' in s for s in before.values()),
          "a rating stands for the placing it was made on: the role is off Not yet rated "
          "and its pane shows the rating")

    raw = sqlite3.connect(db)
    # Radar sorts one role again: its Rate now fails and it drops a tier.
    raw.execute("UPDATE opportunities SET tier = 'question', gate_rate = 0,"
                " gate_rate_note = '£400/day is under the £700 floor', rate_band = 'below',"
                " pay_min = 400, pay_max = 400 WHERE id = ?", (moved,))
    # Another changes in words and figures only: the same tier, the same four states.
    raw.execute("UPDATE opportunities SET cv_match = 84, gate_cv_note = '84% clears the 70%"
                " pass mark', gate_sector_note = 'Class II infusion pumps', scored_at = ?"
                " WHERE id = ?", (ago(0), steady))
    # A third is read in full: Location and Rate leave Not read yet, the tier stays.
    raw.execute("UPDATE opportunities SET score_basis = 'spec', tier = 'question',"
                " gate_location = 0, gate_location_note = 'Leeds, five days on site',"
                " location_stated = 1 WHERE id = ?", (read_later,))
    # The chain's other advert is seen again, so its places are said in the other order.
    raw.execute("UPDATE opportunities SET last_seen = ? WHERE id = ?", (ago(0), chain_b))
    raw.commit()
    raw.close()

    model = jobs_page.build_model(collect(db))
    listed = [o["id"] for o in model["lists"]["unrated"]]
    after = {oid: section(pane(db, oid).get("html", "")) for oid in (moved, steady, read_later)}
    chain_pane = pane(db, chain_a)
    check(sorted(listed) == sorted([moved, read_later]) and model["totals"]["unrated"] == 2,
          "a role Radar has scored or sorted again, so that its tier or a gate's state is "
          "not the one he rated, is not yet rated again: the placing it shows has no "
          f"rating ({listed})")
    check("Was in Top prospects. Radar has scored or sorted it again since." in words(after[moved])
          and "Was in One question away. Radar has scored or sorted it again since."
          in words(after[read_later])
          and words(after[moved]).index("Was in") < words(after[moved]).index("Why it suits you"),
          "and its pane shows his rating as one of the placing it was made on, saying "
          "first where the role was, never as a rating of the placing above it")
    check("Was in" not in words(after[steady]) and steady not in listed
          and "Was in" not in words(section(chain_pane.get("html", "")))
          and chain_pane.get("id") not in listed and chain_a not in listed,
          "a change of words, of the CV figure or of the order a chain's places are said "
          "in is no new judgement: the rating still stands")
    check(ratings(db) == first,
          "none of which touches the entries on file")
    check('data-rate-change' in after[moved] and 'data-rated="up"' in after[moved]
          and '>Fits.</textarea>' in after[moved],
          "Change still opens on the rating on file")

    with serving(db) as port:
        again = fragment(port, moved).get("html", "")
        status, _got = post(port, "/rate", {"id": moved, "verdict": "down", "wrong": ["rate"],
                                            "shown": mark_of(again)})
        chain_html = fragment(port, chain_a).get("html", "")
        chain_status, chain_got = post(port, "/rate", {
            "id": chain_a, "verdict": "up", "shown": mark_of(chain_html)})
    now = jobs_page.build_model(collect(db))
    rated_again = section(pane(db, moved).get("html", ""))
    check(status == 200 and moved not in [o["id"] for o in now["lists"]["unrated"]]
          and "Was in" not in words(rated_again) and "Placed wrong" in words(rated_again)
          and len([r for r in ratings(db) if r["opportunity_id"] == moved]) == 2,
          "rating the placing it shows now takes it off the list again, and both "
          "entries are on file")
    check(chain_status == 200 and chain_got.get("ok") and mark_of(chain_html),
          "and a role whose rating still stands can be rated again from its pane, "
          "whichever advert of its chain is its face by then")

    entry = rr._entry({**first[0], "role_key": None})
    snap = rr.snapshot_of(entry)
    broken = {**entry, "gates": {}}
    other = {**snap, "gates": {**snap["gates"], "rate": {"state": rc.FAILS}}}
    check(rr.stands(entry, snap) and not rr.stands(entry, {**snap, "tier": "reading"})
          and not rr.stands(entry, other) and not rr.stands(broken, snap)
          and not rr.stands({**entry, "gates": "junk"}, snap),
          "stands compares the tier and the four gate states and nothing else, and an "
          "entry whose gates cannot be read stands for nothing")


# ------------------------------------------------------------------ the page script's wiring

def script_checks(tmp: Path) -> None:
    """What the rating control's script must keep doing. The script is not run
    here: like the rest of the Jobs page's script it is driven in a browser by
    hand, and these pin the lines that carry each behaviour."""
    del tmp
    script = jobs_page.JOBS_SCRIPT
    post_fn = script[script.find("  function post(kind, id) {"):script.find("  function say(")]
    check("if (kind === 'dismiss' || kind === 'apply') {" in post_fn
          and "body.shown = shownBox.dataset.shown;" in post_fn
          and "Number(shownBox.dataset.id) === id" in post_fn
          and "body: JSON.stringify(body)" in post_fn,
          "Dismiss and Mark applied send the mark of what the pane showed, and nothing "
          "else is added to any other action")
    save_fn = script[script.find("  function saveRating(form) {"):script.find("  // ---- clicks")]
    stale = save_fn[save_fn.find("if (j && j.stale && here) {"):save_fn.find("say('Rating saved'")]
    check("refreshQueue().catch(function () {})" in stale
          and "return select(id, { push: false });" in stale
          and "if (current && current.key === key) restoreRating(keep);" in stale
          and "function restoreRating(keep) {" in script
          and "form.querySelector('textarea').value = keep.note;" in script
          and "i.checked = keep.wrong.indexOf(i.value) >= 0;" in script
          and "i.checked = i.value === keep.belongs;" in script,
          "a save refused because the role changed draws the list and the pane again and "
          "puts what he had entered back, with the form open")
    check("if (btn.disabled) return;" in save_fn
          and save_fn.count("settle();") == 2
          and "say((j && j.note) || 'That did not save. Try again.', true);" in save_fn,
          "Save cannot be pressed twice, and any other refusal leaves the form as he left it")
    done = save_fn[save_fn.find("say('Rating saved'"):]
    check("var read = here ? markRead(current) : Promise.resolve();" in done
          and "read.then(function () { return refreshQueue(); })" in done
          and "return post('read', info.id).then(function (j) {" in script,
          "rating a role counts as reading it, through the page's own read, and the list "
          "is drawn again in every view")
    refresh = script[script.find("  function refreshQueue() {"):script.find("  // ---- a role opened")]
    check("var left = document.querySelector('[data-unrated-count]');" in refresh
          and "left.textContent = j.unrated;" in refresh,
          "the Show menu's count of roles left to rate follows each time the list is drawn")
    clear = script[script.find("  function clearNew(info) {"):script.find("  function markRead(info) {")]
    check("if (!row && view === 'unrated') return;" in clear
          and "if (row && !row.classList.contains('is-unread')) return;" in clear,
          "a role that has left Not yet rated takes nothing off its band's new count")
    check("var link = row ? row.querySelector('.r-link') : queue.querySelector('.r-link');" in script,
          "on a phone Back to Jobs lands on the list's first role when the rated role's "
          "row has gone")
    check(script.count("toast.textContent = '';") >= 3,
          "the last message makes way when a thumb or Change opens the forms")


def main() -> int:
    ap = argparse.ArgumentParser(description="Your rating checks")
    ap.add_argument("--db", help="accepted for suite symmetry, unused")
    ap.parse_args()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        tmp_path = Path(tmp)
        for part in (storage_checks, control_checks, save_checks, unknown_checks,
                     implied_checks, unrated_checks, snapshot_checks, export_checks,
                     wording_checks, placing_checks, script_checks):
            try:
                part(tmp_path)
            except Exception as err:  # noqa: BLE001  one section stopping is a failure
                import traceback
                traceback.print_exc()
                check(False, f"{part.__name__} stopped on {type(err).__name__}: {err}")
    print()
    if failures:
        print(f"FAIL. {len(failures)} check(s) failed.")
        for label in failures:
            print("  - " + label)
        return 1
    print("PASS. Every Your rating check passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
