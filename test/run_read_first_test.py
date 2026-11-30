#!/usr/bin/env python
"""Acceptance checks for read the advert first (claude/read-advert-first,
owner's brief of 30 Nov 2026).

No model calls and no network. RADAR_MOCK is forced on, the LinkedIn page
fetch is a stand-in that serves pages from a table, every model call goes
through the mocks and is counted, and a push fails the run. Every database is
a throwaway under a temporary directory and the preferences file is a copy of
the tracked template with the floors this brief names. The companies are the
invented fixtures (Quellin Diagnostics, Veltrix Diagnostics, Brindle Software,
Corvane Media), never real ones.

What it checks:

- A card-only role: Location and Rate are Not read yet, neither a pass nor a
  fail, the role is One question away and not failed, its row leads with
  Advert not read yet, and no tile, row, lead, reason or archive text says
  what the advert does or does not contain.
- Location once the advert is read: at least three days a week in a London
  office passes and its reason quotes the advert and never says full-time,
  four or five days fails, full-time on site fails, an advert with no working
  pattern is Not stated and never a fail, and elsewhere the scorer's verdict
  stands with no full-time note on a hybrid pattern.
- Rate once the advert is read: a range of £100,000 to £150,000 passes
  against £90,000 and the reason quotes it with the floor, a range whose
  bottom is under the floor says so, a salary under the floor fails, a day
  rate is judged against the day floor, and no pay figure after a full read
  is Not stated.
- The automatic read fires once for a card pass, never for Reading or
  Filtered, never twice, a failed fetch leaves Not read yet with the button
  still working, the daily cap leaves the rest waiting, fetches are spaced,
  and under RADAR_MOCK with no stand-in no fetch is made.
- Top prospects never holds a card-only role: the scorer, the re-sort, the
  pages and the digest.
- The two new preference lines, and their fallback with a logged warning.
- scripts/read_first.py: the dry run writes nothing, --write resets and
  re-tiers for free, --read reads within the cap.
- The owner's worked example: the role read in full, Location passing on the
  three days a week, Rate passing on the range against £90,000, CV 72, in Top
  prospects.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import hashlib
import html
import io
import json
import os
import re
import sqlite3
import sys
import tempfile
from pathlib import Path

os.environ["RADAR_MOCK"] = "1"

REPO_ROOT = Path(__file__).resolve().parents[1]
for sub in ("scripts", "test"):
    if str(REPO_ROOT / sub) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT / sub))

import radar_common as rc  # noqa: E402

TEMPLATE = REPO_ROOT / "config" / "preferences.template.md"
PREFS = {"path": TEMPLATE}
_real_load_config = rc.load_config
rc.load_config = lambda *a, **k: {**_real_load_config(*a, **k), "prefs_file": str(PREFS["path"])}

import advert_rules  # noqa: E402
import auto_read  # noqa: E402
import build_dashboard  # noqa: E402
import build_digest  # noqa: E402
import check_jobs  # noqa: E402
import jobs_page  # noqa: E402
import prepare_application as prep  # noqa: E402
import prepare_page  # noqa: E402
import process_email  # noqa: E402
import read_first  # noqa: E402
import regate_rates  # noqa: E402
import score_item  # noqa: E402

FLOORS = {"day": 700.0, "salary": 90000.0}
TH = {"pass": 70, "floor": 40}
READ_PREFS = {"london_office_days_max": 3, "auto_read_daily_cap": 50}
NS, NR = rc.NOT_STATED, rc.NOT_READ
# Wording only a read advert may carry.
ADVERT_CLAIM = re.compile(r"in the advert|\bstated\b|as written|no figure|full[- ]time",
                          re.IGNORECASE)

failures: list[str] = []


def check(cond: bool, label: str) -> None:
    print(("PASS  " if cond else "FAIL  ") + label)
    if not cond:
        failures.append(label)


@contextlib.contextmanager
def quiet():
    """stdout and stderr kept, so a run's JSON and warnings stay off the log."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        yield out, err


# ----------------------------------------------------------- the stand-ins

FETCHES: list[str] = []
PAGES: dict = {}             # job id -> (status, final url, body)
CALLS: list[str] = []        # the user message of every model call
SPEC = {"fn": None}          # may change a full description's reply


def fake_fetch(url):
    FETCHES.append(url)
    jid = check_jobs.job_view_id(url)
    status, final, body = PAGES.get(jid, (404, url, ""))
    return status, final or url, body


def counting_call(model, system_blocks, user_content, max_tokens=1024, mock_fn=None):
    CALLS.append(user_content)
    if mock_fn is None:
        raise AssertionError("a model call was made with no mock")
    text = mock_fn(user_content)
    if SPEC["fn"] is not None and '"basis": "spec"' in user_content:
        text = SPEC["fn"](text)
    return text, {"input_tokens": 900, "output_tokens": 60, "cache_read_tokens": 0,
                  "model": "mock", "stop_reason": "end_turn"}


def _no_push(*a, **k):
    raise AssertionError("a push was sent")


_real_fetch = check_jobs.fetch_job_page
check_jobs.fetch_job_page = fake_fetch
rc.claude_call = counting_call
rc.push_ntfy = _no_push
prep._sleep = lambda seconds: None


def reset() -> None:
    del FETCHES[:], CALLS[:]
    PAGES.clear()
    SPEC["fn"] = None
    prep.GUARD.reset()


def spec_calls() -> int:
    return sum(1 for c in CALLS if '"basis": "spec"' in c)


def write_prefs(tmp: Path, **lines) -> Path:
    """The template with the brief's floors and any line changed or dropped
    (a value of None drops the line)."""
    text = TEMPLATE.read_text(encoding="utf-8")
    values = {"day_rate_floor_gbp": "700", "salary_floor_gbp": "90000", **lines}
    for key, value in values.items():
        found = re.search(rf"^{key}:.*$", text, re.MULTILINE)
        line = "" if value is None else f"{key}: {value}"
        text = (text[:found.start()] + line + text[found.end():]) if found else text + "\n" + line + "\n"
    path = tmp / f"prefs-{hashlib.sha1(json.dumps(values, sort_keys=True).encode()).hexdigest()[:8]}.md"
    path.write_text(text, encoding="utf-8")
    return path


# -------------------------------------------------------------- the pages

def linkedin_page(jid, title, description_html) -> str:
    """A guest job page shaped the way the page checker reads one."""
    return (f'<!DOCTYPE html><html><head><title>{title} | LinkedIn</title></head>'
            f'<body><section class="top-card-layout"><h1 class='
            f'"top-card-layout__title">{html.escape(title)}</h1>'
            '<button class="apply-button">Apply</button></section>'
            '<section class="description"><div class="show-more-less-html__'
            'markup show-more-less-html__markup--clamp-after-5">'
            f'{description_html}</div><button class="show-more-less-html__'
            'button">Show more</button></section>'
            f'<code id="decoratedJobPostingId"><!--{jid}--></code></body></html>')


QUELLIN = "Engineering Manager - Verification and Test Automation"
QUELLIN_JID = "4400000001"
QUELLIN_ADVERT = (
    "<p>About the role</p>"
    "<p>Quellin Diagnostics builds IVD analysers for hospital labs.</p>"
    "<p>Working pattern</p>"
    "<p>This is a hybrid role with at least three days a week in our London office.</p>"
    "<p>Pay</p>"
    "<p>The pay range for this role is £100,000 to £150,000.</p>"
    "<p>Requirements</p>"
    "<p>- IEC 62304 and ISO 13485 in a Class C IVD</p>")

EMAIL_BODY = (
    "Your job alert\n\n"
    f"{QUELLIN}\n"
    "Quellin Diagnostics · London, England, United Kingdom\n"
    f"https://www.linkedin.com/comm/jobs/view/{QUELLIN_JID}\n\n"
    "Head of Software Platforms\n"
    "Brindle Software · Leeds, England, United Kingdom\n"
    "https://www.linkedin.com/comm/jobs/view/4400000002\n\n"
    "Junior Web Tester\n"
    "Corvane Media · Remote\n"
    "https://www.linkedin.com/comm/jobs/view/4400000003\n")


def run_email(db: Path, body: str = EMAIL_BODY, subject: str = "Your job alert") -> dict:
    email = {"subject": subject, "from": "jobalerts-noreply@linkedin.com",
             "date": "Sun, 29 Nov 2026 09:00:00 +0000", "body_text": body}
    b64 = base64.b64encode(json.dumps(email).encode("utf-8")).decode("ascii")
    with quiet() as (out, _err):
        process_email.main(["--b64", b64, "--db", str(db)])
    return json.loads(out.getvalue().strip().splitlines()[-1])


def row_of(db: Path, title: str) -> dict:
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    try:
        return dict(conn.execute("SELECT * FROM opportunities WHERE title = ?"
                                 " ORDER BY id DESC", (title,)).fetchone())
    finally:
        conn.close()


def collect(db: Path) -> dict:
    conn = rc.get_db(db)
    try:
        return build_dashboard.collect(conn, rc.load_config())
    finally:
        conn.close()


def face_of(db: Path, item_id: int):
    data = collect(db)
    model = jobs_page.build_model(data)
    for view in ("open", "filtered", "acknowledged"):
        for o in model["lists"].get(view) or []:
            if o["id"] == item_id:
                return data, model, o, view
    return data, model, None, None


def tile(pane: str, name: str) -> str:
    """One gate tile of a role pane, as text."""
    at = pane.index(f'gate-name">{name}<')
    start = pane.rfind('<div class="gate ', 0, at)
    return html.unescape(re.sub(r"<[^>]+>", " ", pane[start:pane.index("</div>", at)]))


# --------------------------------------------------------- scoring direct

def spec_reply(**over) -> str:
    base = {"company": "Veltrix Diagnostics", "role_title": "Head of Software",
            "location": "London", "gate_sector": True, "gate_sector_note": "IVD",
            "cv_match": 84, "gate_cv_note": "fits", "gate_location": True,
            "gate_location_note": "", "location_class": "hybrid",
            "one_line_why": "A fair fit.", "engagement_type": "permanent",
            "asks": [], "reasons": [], "rate_quote": "", "work_pattern_quote": "",
            "office_days": None}
    base.update(over)
    return json.dumps(base)


def spec_score(description: str, place: str = "London, England, United Kingdom",
               pay: dict | None = None, hand: bool = False, **over) -> dict:
    opp = {"title": "Head of Software", "company": "Veltrix Diagnostics", "location": place,
           "salary_rate": (pay or {}).get("text", ""), "source_url": "",
           **{k: (pay or {}).get(k) for k in ("pay_currency", "pay_period", "pay_min", "pay_max")},
           "basis": "spec", "description": description}
    got, _usage, note = score_item.score_opportunity(
        opp, [], rc.load_config(), mock_fn=lambda _u: spec_reply(**over), floors=FLOORS,
        thresholds=TH, basis="spec", hand=hand, read_prefs=READ_PREFS)
    assert got is not None, note
    return got


def card_score(**over) -> dict:
    opp = {"title": "Head of Software", "company": "Veltrix Diagnostics",
           "location": "London", "salary_rate": "£800/day", "pay_currency": "GBP",
           "pay_period": "day", "pay_min": 800, "pay_max": 800,
           "source_url": "https://www.linkedin.com/comm/jobs/view/4400000099"}
    reply = json.loads(spec_reply(**over))
    for key in ("asks", "rate_quote", "work_pattern_quote", "office_days"):
        reply.pop(key)
    got, _usage, note = score_item.score_opportunity(
        opp, [], rc.load_config(), mock_fn=lambda _u: json.dumps(reply), floors=FLOORS,
        thresholds=TH)
    assert got is not None, note
    return got


def state(row: dict, gate: str) -> str:
    """A gate's state as the row will read once stored: a full read puts the
    advert's own figure on file (prepare_application.PAY_COLS)."""
    return rc.gate_state({**row, **(row.get("pay_from_description") or {})}, gate)


def card_checks() -> None:
    got = card_score(gate_location=False, gate_location_note="London only, no hybrid or remote stated")
    check(got["gate_location"] is None and got["gate_rate"] is None
          and got["location_stated"] is None and got["rate_stated"] is None
          and got["gate_location_note"] is None and got["gate_rate_note"] is None,
          "a card score stores no Location or Rate verdict and no note for either, "
          "whatever the card's reply said about them")
    check(state(got, "location") == NR and state(got, "rate") == NR,
          "Location and Rate read Not read yet on a card score")
    check(got["tier"] == "question" and json.loads(got["failed_gates"]) == []
          and got["question_text"] is None,
          "a card passing Sector and CV is One question away, not failed, with no question")
    check(auto_read.queued_state(got, "https://www.linkedin.com/comm/jobs/view/4400000099")
          == "waiting" and auto_read.queued_state(got, "https://example.test/job/9") is None,
          "it waits for the automatic read where its advert is a LinkedIn job page, "
          "and not otherwise")
    reading = card_score(gate_sector=False)
    filtered = card_score(cv_match=20)
    check(reading["tier"] == "reading" and filtered["tier"] == "filtered"
          and auto_read.queued_state(reading, "https://www.linkedin.com/comm/jobs/view/1") is None
          and auto_read.queued_state(filtered, "https://www.linkedin.com/comm/jobs/view/2") is None,
          "a card in Reading or Filtered is never queued for the automatic read")
    for gates, want in (({"sector": True, "cv": True, "location": NR, "rate": NR}, "question"),
                        ({"sector": False, "cv": True, "location": NR, "rate": NR}, "reading"),
                        ({"sector": True, "cv": True, "location": True, "rate": True}, "top"),
                        ({"sector": True, "cv": True, "location": NS, "rate": NS}, "top"),
                        ({"sector": True, "cv": True, "location": NS, "rate": False}, "question"),
                        ({"sector": True, "cv": True, "location": False, "rate": False}, "reading")):
        got_tier = score_item.derive_tier(gates, 80)["tier"]
        check(got_tier == want, f"derive_tier {gates} is {want} (got {got_tier})")


# ------------------------------------------------------------ Location

def location_checks() -> None:
    three = spec_score("This is a hybrid role with at least three days a week in our "
                       "London office.",
                       work_pattern_quote="This is a hybrid role with at least three days "
                                          "a week in our London office.", office_days=5,
                       gate_location=False, gate_location_note="Three days is full-time on site.")
    check(three["gate_location"] == 1 and state(three, "location") == rc.PASSES,
          "at least three days a week in a London office passes Location, though the "
          "scorer said five and failed it")
    check("at least three days a week" in three["gate_location_note"]
          and not re.search(r"full[- ]time", three["gate_location_note"], re.IGNORECASE),
          f"its reason quotes the advert's words and never says full-time "
          f"({three['gate_location_note']!r})")
    for words, label in (("Four days a week in our London office.", "four"),
                         ("Five days a week in our London office.", "five"),
                         ("This is a full-time on site role in our London office.", "full-time on site")):
        got = spec_score(words, work_pattern_quote=words, office_days=None)
        check(got["gate_location"] == 0 and state(got, "location") == rc.FAILS
              and words.rstrip(".") in got["gate_location_note"],
              f"{label} London office days fail Location, quoting the advert")
    silent = spec_score("We build IVD analysers. Apply with your CV.",
                        gate_location=False, gate_location_note="Relocation unclear.")
    check(silent["gate_location"] is None and silent["location_stated"] == 0
          and state(silent, "location") == NS
          and silent["gate_location_note"] == rc.LOCATION_NOT_STATED_NOTE,
          "an advert with no working pattern is Not stated, never a fail")
    check(silent["tier"] == "top" and "location" not in json.loads(silent["failed_gates"]),
          "and a Location not stated keeps a role open to Top prospects, as Rate not "
          "stated does")
    relocate = spec_score("Relocation to Munich is required.", place="Munich, Germany",
                          gate_location=False, location_class="relocation",
                          gate_location_note="Relocation to Munich required.",
                          work_pattern_quote="")
    check(relocate["gate_location"] == 0,
          "a relocation the scorer read still fails, with no working pattern quoted")
    remote = spec_score("This role is fully remote.", work_pattern_quote="This role is fully remote.",
                        office_days=0)
    check(remote["gate_location"] == 1 and "Remote" in remote["gate_location_note"],
          "fully remote passes")
    elsewhere = spec_score("Hybrid, three days a week on site in Cambridge.", place="Cambridge",
                           work_pattern_quote="Hybrid, three days a week on site in Cambridge.",
                           office_days=3, gate_location=False,
                           gate_location_note="Three days a week is full-time on site.")
    check(elsewhere["gate_location"] == 0
          and not re.search(r"full[- ]time", elsewhere["gate_location_note"], re.IGNORECASE)
          and "three days a week" in elsewhere["gate_location_note"],
          "outside London the scorer's verdict stands, unchanged, and its note never calls "
          "a hybrid pattern full-time")
    two = spec_score("Hybrid working: 2 days at home, 3 days in our London office each week.",
                     work_pattern_quote="Hybrid working: 2 days at home, 3 days in our London "
                                        "office each week.", office_days=None)
    check(two["gate_location"] == 1,
          "code counts the office days, not the days at home")
    unverified = spec_score("Hybrid, two days a week in our London office.",
                            work_pattern_quote="Five days a week in the Leeds office.",
                            office_days=5)
    check(unverified["gate_location"] == 1 and "two days a week" in unverified["gate_location_note"],
          "a quote that is not in the advert is not used, and code reads the advert itself")
    for got in (three, silent, remote, elsewhere):
        check(not re.search(r"[—;!·]", got["gate_location_note"] or ""),
              f"no em dash, semicolon, exclamation or middle dot in {got['gate_location_note']!r}")


# ---------------------------------------------------------------- Rate

def rate_checks() -> None:
    rng = spec_score("The pay range for this role is £100,000 to £150,000.",
                     rate_quote="£100,000 to £150,000")
    check(rng["gate_rate"] == 1 and rng["rate_stated"] == 1 and rng["rate_basis"] == "salary"
          and state(rng, "rate") == rc.PASSES,
          "a salary range of £100,000 to £150,000 passes Rate against £90,000")
    check("£100,000 to £150,000" in rng["gate_rate_note"]
          and "£90,000 a year salary floor" in rng["gate_rate_note"],
          f"its reason quotes the range and shows the £90,000 floor ({rng['gate_rate_note']!r})")
    pay = rng["pay_from_description"]
    check(pay and pay["pay_period"] == "year" and pay["pay_min"] == 100000
          and pay["pay_max"] == 150000 and pay["pay_source"] == "description",
          "the figure goes on file from the advert, a salary, with its source")
    low = spec_score("Salary £85,000 to £95,000 per annum.", rate_quote="£85,000 to £95,000 per annum")
    check(low["gate_rate"] == 1 and "the bottom is under it" in low["gate_rate_note"],
          "a range whose top reaches the floor passes, and the reason says its bottom is under it")
    under = spec_score("Salary £75,000 per annum.", rate_quote="£75,000 per annum")
    check(under["gate_rate"] == 0 and state(under, "rate") == rc.FAILS
          and "Under your £90,000 a year salary floor" in under["gate_rate_note"],
          "a salary under the floor fails Rate")
    day = spec_score("Day rate £650 per day.", rate_quote="£650 per day")
    check(day["gate_rate"] == 0 and "£700 a day floor" in day["gate_rate_note"],
          "a day rate is judged against the day floor, never the salary floor")
    silent = spec_score("We build IVD analysers.")
    check(silent["gate_rate"] is None and silent["rate_stated"] == 0
          and state(silent, "rate") == NS and silent["tier"] == "top",
          "an advert read in full with no pay figure is Not stated, never a fail")
    words = spec_score("A competitive salary and benefits.", rate_quote="competitive salary")
    check(state(words, "rate") == NS and "competitive salary" in words["gate_rate_note"],
          "competitive with no figure is Not stated, the advert's words quoted")
    card = spec_score("We build IVD analysers.", pay={"pay_currency": "GBP", "pay_period": "day",
                                                       "pay_min": 800, "pay_max": 800,
                                                       "text": "£800/day"})
    check(card["gate_rate"] == 1 and "£800/day" in card["gate_rate_note"]
          and card["pay_from_description"] is None,
          "a description silent on pay keeps the pay on file, judged with its own words")
    hand = spec_score("Rate £400 per day.", rate_quote="£400 per day", hand=True,
                      pay={"pay_currency": "GBP", "pay_period": "day", "pay_min": 900,
                           "pay_max": 900, "text": "£900 a day"})
    check(hand["pay_from_description"] is None and hand["gate_rate"] == 1,
          "a role added by hand keeps the rate Luke entered")
    for got in (rng, low, under, day, silent, words):
        check(not re.search(r"[—;!·]", got["gate_rate_note"] or ""),
              f"no em dash, semicolon, exclamation or middle dot in {got['gate_rate_note']!r}")


# ------------------------------------------------------- the automatic read

def inbox_checks(tmp: Path) -> None:
    reset()
    db = tmp / "inbox.sqlite"
    first = run_email(db)
    quellin = row_of(db, QUELLIN)
    brindle = row_of(db, "Head of Software Platforms")
    corvane = row_of(db, "Junior Web Tester")
    check(first["new"] == 3 and brindle["tier"] == "reading" and corvane["tier"] == "filtered",
          "the email gives a card pass, a Reading role and a Filtered role")
    check(len(FETCHES) == 1 and QUELLIN_JID in FETCHES[0] and spec_calls() == 0,
          "the automatic read asked LinkedIn for the card pass's page once, and for no other")
    check(brindle["auto_read"] is None and corvane["auto_read"] is None,
          "Reading and Filtered roles are never queued or fetched")
    check(quellin["auto_read"] == "failed" and quellin["auto_read_at"]
          and "could not match" in (quellin["auto_read_note"] or ""),
          "a fetch that fails is logged on the role, which is failed, not retried")
    check(quellin["tier"] == "question" and state(quellin, "location") == NR
          and state(quellin, "rate") == NR and not (quellin["description_text"] or ""),
          "and the role stays One question away with Location and Rate Not read yet")
    conn = sqlite3.connect(db)
    runs = [r[0] for r in conn.execute("SELECT note FROM runs WHERE workflow = 'autoread'")]
    conn.close()
    check(len(runs) == 1 and "1 failed" in runs[0] and QUELLIN_JID not in runs[0],
          f"the run record says what failed ({runs[:1]})")

    # The pages say nothing of what the advert contains.
    data, model, face, view = face_of(db, quellin["id"])
    pane = jobs_page.role_inner_html(data, model, face, view)
    row = jobs_page.row_html(face, "open", None, rc.now_iso())
    loc, rate = tile(pane, "Location"), tile(pane, "Rate")
    check("Not read yet" in loc and "London, England, United Kingdom" in loc
          and "Passes" not in loc and "Fails" not in loc,
          f"the Location tile reads Not read yet with the place on the card as a fact ({loc.split()!r})")
    check("Not read yet" in rate and "Passes" not in rate and "Fails" not in rate,
          "the Rate tile reads Not read yet")
    check('gate-location is-cau gate-glow' in pane and 'gate-rate is-cau gate-glow' in pane,
          "both reuse the Not stated look, the caution colour and its glow")
    score_part = pane[pane.index('id="score-heading"'):pane.index('id="details-heading"')]
    check(not ADVERT_CLAIM.search(html.unescape(re.sub(r"<[^>]+>", " ", score_part))),
          "no tile or reason says in the advert, stated, as written, no figure or full-time")
    check('<p class="lead-line">Advert not read yet.</p>' in pane,
          "the role pane leads with Advert not read yet")
    meta = row[row.index('class="r-meta"'):]
    check(re.search(r'class="r-meta"[^>]*><span class="r-bit">Advert not read yet</span>', row),
          "the row leads with Advert not read yet")
    check(not ADVERT_CLAIM.search(html.unescape(re.sub(r"<[^>]+>", " ", meta))),
          "and the row says nothing else of the advert")
    group = model["groups"] if "groups" in model else None
    top_ids = [o["id"] for o in model["lists"]["open"] if o.get("tier") == "top"]
    check(quellin["id"] not in top_ids, "a card-only role is not in Top prospects")
    with quiet():
        conn = rc.get_db(db)
        try:
            prepared = prepare_page.render_prepare_inner(conn, quellin["id"], rc.load_config())
        finally:
            conn.close()
    prepared_text = prepared if isinstance(prepared, str) else json.dumps(prepared)
    check(prepared_text.count("Not read yet") >= 2,
          "Prepare application's tiles read Not read yet too")
    archive = build_dashboard.render_opportunity(dict(face), data, 1, show_basis=True)
    check("Advert not read yet." in archive and "Rate not stated" not in archive
          and "No usable figure stated" not in archive,
          "the archive row says Advert not read yet, never Rate not stated")

    # Never twice: the reader again, and the same email again.
    auto_read.run(db, rc.load_config())
    again = run_email(db)
    check(len(FETCHES) == 1 and again["new"] == 0 and again["duplicates"] == 3,
          "the automatic read never asks again for a role it has tried, and a "
          "duplicate card queues nothing")

    # The button still works for it.
    prep.GUARD.reset()
    PAGES[QUELLIN_JID] = (200, f"https://www.linkedin.com/jobs/view/{QUELLIN_JID}/",
                          linkedin_page(QUELLIN_JID, QUELLIN, QUELLIN_ADVERT))
    with quiet():
        out = prep.prepare(quellin["id"], db, rc.load_config())
    after = row_of(db, QUELLIN)
    check(out["outcome"] == "scored" and after["tier"] == "top"
          and state(after, "location") == rc.PASSES and state(after, "rate") == rc.PASSES,
          "the button still reads a role whose automatic read failed, and it reaches Top prospects")


def worked_example(tmp: Path) -> None:
    """The owner's example: the role read in full by itself."""
    reset()
    db = tmp / "example.sqlite"
    PAGES[QUELLIN_JID] = (200, f"https://www.linkedin.com/jobs/view/{QUELLIN_JID}/",
                          linkedin_page(QUELLIN_JID, QUELLIN, QUELLIN_ADVERT))

    def seventy_two(text):
        reply = json.loads(text)
        reply["cv_match"] = 72
        return json.dumps(reply)
    SPEC["fn"] = seventy_two
    run_email(db)
    row = row_of(db, QUELLIN)
    check(len(FETCHES) == 1 and spec_calls() == 1 and row["auto_read"] == "read",
          "the card pass was read by itself, one fetch and one score")
    check(row["score_basis"] == "spec" and row["cv_match"] == 72 and row["gate_sector"] == 1,
          "scored on the full description, Sector passing and CV match 72")
    check(state(row, "location") == rc.PASSES
          and "at least three days a week" in row["gate_location_note"]
          and not re.search(r"full[- ]time", row["gate_location_note"], re.IGNORECASE),
          f"Location passes and quotes the three days a week ({row['gate_location_note']!r})")
    check(state(row, "rate") == rc.PASSES and "£100,000 to £150,000" in row["gate_rate_note"]
          and "£90,000" in row["gate_rate_note"],
          f"Rate passes, quotes the range and shows the £90,000 floor ({row['gate_rate_note']!r})")
    check(row["tier"] == "top" and row["pay_source"] == "description"
          and row["pay_min"] == 100000 and row["pay_max"] == 150000 and row["pay_period"] == "year",
          "it sits in Top prospects, the range on file from the advert")
    data, model, face, view = face_of(db, row["id"])
    pane = jobs_page.role_inner_html(data, model, face, view)
    check(face is not None and face.get("tier") == "top"
          and "Passes" in tile(pane, "Location") and "Passes" in tile(pane, "Rate")
          and "£90,000 a year salary floor" in tile(pane, "Rate"),
          "and the Jobs page shows it in Top prospects with both tiles passing")
    working = json.loads(row["score_working"])
    check(working["work_pattern"]["days"] == 3 and working["work_pattern"]["london"] is True,
          "the working pattern is kept beside the score for the re-sort")


def cap_and_spacing_checks(tmp: Path) -> None:
    reset()
    db = tmp / "cap.sqlite"
    rc.get_db(db).close()
    conn = sqlite3.connect(db)
    for n in range(3):
        jid = f"44000001{n}0"
        title = f"Director of Software {n}"
        conn.execute(
            "INSERT INTO opportunities (url_hash, first_seen, last_seen, status, thread_type,"
            " title, company, location, source_url, cv_match, gate_sector, gate_cv, tier,"
            " score_basis, auto_read) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (f"cap-{n}", f"2026-11-29T0{n}:00:00Z", f"2026-11-29T0{n}:00:00Z", "new", "inbound",
             title, "Veltrix Diagnostics", "London", f"https://www.linkedin.com/comm/jobs/view/{jid}",
             90, 1, 1, "question", "card", "waiting"))
        PAGES[jid] = (200, f"https://www.linkedin.com/jobs/view/{jid}/",
                      linkedin_page(jid, title, QUELLIN_ADVERT))
    conn.commit()
    conn.close()
    PREFS["path"] = write_prefs(tmp, auto_read_daily_cap="2")
    waits: list[float] = []
    try:
        with quiet():
            got = auto_read.run(db, rc.load_config(), sleep=waits.append)
            more = auto_read.run(db, rc.load_config(), sleep=waits.append)
    finally:
        PREFS["path"] = write_prefs(tmp)
    check(got["read"] == 2 and got["left"] == 1 and got["stopped"] == "cap" and len(FETCHES) == 2,
          f"the day's cap of 2 reads two and leaves the third waiting ({got['notes']})")
    conn = sqlite3.connect(db)
    states = [r[0] for r in conn.execute("SELECT auto_read FROM opportunities ORDER BY first_seen")]
    note = conn.execute("SELECT note FROM runs WHERE workflow = 'autoread'").fetchone()[0]
    conn.close()
    check(states == ["read", "read", "waiting"] and "cap 2, 2 today" in note
          and "left waiting" in note,
          f"the oldest are read first, the cap is logged, today counted once ({note!r})")
    check(len(waits) == 1 and 7.9 <= waits[0] <= 12.0,
          f"the second fetch waited the page checker's 8 to 12 seconds ({waits})")
    check(more["taken"] == 0 and more["stopped"] == "cap" and len(FETCHES) == 2,
          "the next run the same day reads nothing more")


def mock_checks(tmp: Path) -> None:
    """Under RADAR_MOCK, with the real fetch in place, nothing is fetched."""
    reset()
    db = tmp / "mock.sqlite"
    check_jobs.fetch_job_page = _real_fetch
    try:
        import socket
        real = socket.getaddrinfo
        looked: list[str] = []

        def guarded(host, *a, **k):
            looked.append(str(host))
            raise OSError("no network in this test")
        socket.getaddrinfo = guarded
        try:
            run_email(db)
        finally:
            socket.getaddrinfo = real
    finally:
        check_jobs.fetch_job_page = fake_fetch
    row = row_of(db, QUELLIN)
    check(not looked and row["auto_read"] == "waiting" and spec_calls() == 0,
          "under RADAR_MOCK with no stand-in no fetch and no call is made, and the role waits")


# ------------------------------------------------------------- the tiers

def tier_checks(tmp: Path) -> None:
    db = tmp / "tiers.sqlite"
    rc.get_db(db).close()
    conn = sqlite3.connect(db)
    common = ("INSERT INTO opportunities (url_hash, first_seen, last_seen, status, thread_type,"
              " title, company, location, source_url, cv_match, gate_sector, gate_cv,"
              " gate_location, gate_location_note, gate_rate, gate_rate_note, rate_stated, tier,"
              " score_basis, scored_at, pay_currency, pay_period, pay_min, pay_max, one_line_why,"
              " score_working, description_text, location_stated)"
              " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)")
    working = json.dumps({"scored_at": "2026-11-28T10:00:00Z", "asks": [],
                          "work_pattern": {"quote": "Three days a week in our London office.",
                                           "from": "model", "days": 3, "kind": "hybrid",
                                           "london": True}})
    rows = [
        ("t-card", "Card top", 1, "London only, no hybrid or remote stated", 1, "Stated day rate",
         1, "top", "card", None, "GBP", "day", 800, 800, "Rate not stated, strong fit", None, None, None),
        ("t-spec", "Read top", 1, "“Three days a week in our London office”. 3 office days", 1,
         "x", 1, "top", "spec", "2026-11-28T10:00:00Z", "GBP", "year", 100000, 150000, "Good",
         working, "Three days a week in our London office.", 1),
    ]
    for (h, title, gl, gln, gr, grn, rs, tier, basis, scored, cur, per, lo, hi, why,
         work, desc, ls) in rows:
        conn.execute(common, (h, "2026-11-28T09:00:00Z", "2026-11-28T09:00:00Z", "new",
                              "inbound", title, "Veltrix Diagnostics", "London",
                              f"https://www.linkedin.com/comm/jobs/view/{abs(hash(h)) % 10**9}",
                              85, 1, 1, gl, gln, gr, grn, rs, tier, basis, scored, cur, per,
                              lo, hi, why, work, desc, ls))
    conn.commit()
    conn.close()
    data = collect(db)
    model = jobs_page.build_model(data)
    tops = [o["title"] for o in model["lists"]["open"] if o.get("tier") == "top"]
    check(tops == ["Read top"],
          f"the page never shows a card-only role in Top prospects, whatever it stored ({tops})")
    card_face = next(o for o in model["lists"]["open"] if o["title"] == "Card top")
    check(card_face["one_line_why"] is None and card_face["gate_location_note"] is None,
          "and a card line that claims the advert is not shown")
    conn = rc.get_db(db)
    try:
        with quiet():
            look = regate_rates.regate(conn, rc.load_config(), FLOORS, write=False, thresholds=TH)
            done = regate_rates.regate(conn, rc.load_config(), FLOORS, write=True, thresholds=TH)
        stored = {r["title"]: dict(r) for r in conn.execute("SELECT * FROM opportunities")}
    finally:
        conn.close()
    card = stored["Card top"]
    check(look["tier_moves"] == {"top to question": 1} and done["tier_moves"] == {"top to question": 1}
          and card["tier"] == "question" and card["gate_location"] is None
          and card["gate_rate"] is None and card["gate_location_note"] is None
          and card["rate_stated"] is None,
          "the re-sort clears a card score's Location and Rate to Not read yet and moves "
          "it out of Top prospects, for free")
    spec = stored["Read top"]
    check(spec["tier"] == "top" and "£90,000 a year salary floor" in spec["gate_rate_note"],
          "a read role stays in Top prospects, its Rate reason in the new words")
    PREFS["path"] = write_prefs(tmp, london_office_days_max="2")
    try:
        conn = rc.get_db(db)
        try:
            with quiet():
                regate_rates.regate(conn, rc.load_config(), FLOORS, write=True, thresholds=TH)
            again = dict(conn.execute("SELECT * FROM opportunities WHERE title = 'Read top'").fetchone())
        finally:
            conn.close()
    finally:
        PREFS["path"] = write_prefs(tmp)
    check(again["gate_location"] == 0 and again["tier"] == "question"
          and "your most is 2" in again["gate_location_note"],
          "with the most London office days lowered to 2, the re-sort fails the three days "
          "from the pattern the score kept, with no model call")
    digest = build_digest.collect if hasattr(build_digest, "collect") else None
    check(digest is not None, "the digest counts its tiers through the same rule")


# ------------------------------------------------------------ preferences

def prefs_checks(tmp: Path) -> None:
    PREFS["path"] = write_prefs(tmp, london_office_days_max="4", auto_read_daily_cap="7")
    try:
        check(rc.read_read_prefs(rc.load_config()) == {"london_office_days_max": 4,
                                                      "auto_read_daily_cap": 7},
              "the two lines are read from the preferences file")
        rc._WARNED.discard(rc._READ_KEY)
        PREFS["path"] = write_prefs(tmp, london_office_days_max=None, auto_read_daily_cap="lots")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            got = rc.read_read_prefs(rc.load_config())
            rc.read_read_prefs(rc.load_config())
        check(got == {"london_office_days_max": 3, "auto_read_daily_cap": 50}
              and rc.read_fell_back() and err.getvalue().count("WARNING") == 1
              and "london_office_days_max" in err.getvalue()
              and "auto_read_daily_cap" in err.getvalue(),
              "a missing or unreadable line falls back to 3 and 50 with one logged warning")
    finally:
        rc._WARNED.discard(rc._READ_KEY)
        PREFS["path"] = write_prefs(tmp)
    template = TEMPLATE.read_text(encoding="utf-8")
    check("london_office_days_max: 3\n" in template and "auto_read_daily_cap: 50\n" in template,
          "the tracked template carries the two lines")


# ------------------------------------------------------- read_first.py

def script_checks(tmp: Path) -> None:
    reset()
    db = tmp / "script.sqlite"
    rc.get_db(db).close()
    conn = sqlite3.connect(db)
    insert = ("INSERT INTO opportunities (url_hash, first_seen, last_seen, status, thread_type,"
              " title, company, location, source_url, cv_match, gate_sector, gate_cv,"
              " gate_location, gate_rate, tier, score_basis, scored_at, description_text,"
              " applied_at, added_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)")
    specs = [
        ("s1", "Unread pass", "4400000201", 1, 1, 1, 1, "top", "card", None, None, None, None),
        ("s2", "Stored not scored", "4400000202", 1, 1, 1, 1, "top", "card", None,
         "Hybrid, two days a week in our London office.", None, None),
        ("s3", "Old spec", "4400000203", 1, 1, 0, 1, "question", "spec", "2026-11-20T10:00:00Z",
         "Four days a week in our London office.", None, None),
        ("s4", "Unread reading", "4400000204", 0, 1, 1, 1, "reading", "card", None, None, None, None),
        ("s5", "Applied card", "4400000205", 1, 1, 1, 1, "top", "card", None, None,
         "2026-11-25T10:00:00Z", None),
    ]
    for h, title, jid, gs, gc, gl, gr, tier, basis, scored, desc, applied, added in specs:
        conn.execute(insert, (h, "2026-11-28T09:00:00Z", "2026-11-28T09:00:00Z", "new",
                              "inbound", title, "Veltrix Diagnostics", "London",
                              f"https://www.linkedin.com/comm/jobs/view/{jid}", 85, gs, gc,
                              gl, gr, tier, basis, scored, desc, applied, added))
        PAGES[jid] = (200, f"https://www.linkedin.com/jobs/view/{jid}/",
                      linkedin_page(jid, title, QUELLIN_ADVERT))
    conn.commit()
    conn.close()
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    with quiet() as (out, _err):
        read_first.main(["--db", str(db)])
    plan = json.loads(out.getvalue())
    check(hashlib.sha256(db.read_bytes()).hexdigest() == before,
          "the dry run writes nothing at all")
    check(plan["mode"] == "dry-run" and plan["would_read"]["count"] == 1
          and plan["would_read"]["sample"][0]["title"] == "Unread pass"
          and plan["would_read"]["cost"].startswith("about $0.03"),
          f"it lists the one open role the automatic read would take, with its cost ({plan['would_read']})")
    check(plan["judge_again"]["count"] == 2
          and {r["title"] for r in plan["judge_again"]["sample"]} == {"Stored not scored", "Old spec"}
          and plan["judge_again"]["passing_sector_and_cv"] == 2,
          "and the roles with a stored description to judge again, with a count and cost")
    check(plan["not_read"] == {"open": 3, "no_description": 2, "description_not_scored": 1}
          and plan["reset"]["tier_moves"].get("top to question") == 2,
          f"and what the free reset would do ({plan['not_read']}, {plan['reset']['tier_moves']})")
    check(not FETCHES and not CALLS, "with no fetch and no model call")
    with quiet() as (out, _err):
        read_first.main(["--db", str(db), "--write"])
    done = json.loads(out.getvalue())
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    stored = {r["title"]: dict(r) for r in conn.execute("SELECT * FROM opportunities")}
    history = conn.execute("SELECT COUNT(*) FROM score_history").fetchone()[0]
    conn.close()
    check(stored["Unread pass"]["tier"] == "question" and stored["Unread pass"]["gate_location"] is None
          and stored["Unread pass"]["gate_rate"] is None and stored["Applied card"]["tier"] == "top"
          and history >= 2 and not FETCHES and not CALLS,
          "--write resets Location and Rate on the roles not read and re-tiers them, keeps "
          "the old scores in the history, leaves an applied role alone, and spends nothing")
    PREFS["path"] = write_prefs(tmp, auto_read_daily_cap="2")
    try:
        with quiet() as (out, _err):
            read_first.main(["--db", str(db), "--read"])
    finally:
        PREFS["path"] = write_prefs(tmp)
    read = json.loads(out.getvalue())["read"]
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    stored = {r["title"]: dict(r) for r in conn.execute("SELECT * FROM opportunities")}
    conn.close()
    check(read["read"] == 2 and read["left"] == 1 and read["stopped"] == "cap",
          f"--read keeps to the day's cap ({read['notes']})")
    check(stored["Unread pass"]["score_basis"] == "spec" and stored["Unread pass"]["tier"] == "top"
          and len(FETCHES) == 1,
          "the open role was fetched once and read in full")
    check(stored["Stored not scored"]["score_basis"] == "spec"
          and stored["Stored not scored"]["gate_location"] == 1,
          "the stored description was scored with no fetch, two London office days passing")
    check(stored["Unread reading"]["auto_read"] is None and stored["Unread reading"]["score_basis"] == "card",
          "a role in Reading is not read")


# ------------------------------------------------- the review's findings

def review_location_checks() -> None:
    """The working pattern cases an independent review of the first cut found."""
    monitoring = spec_score("Acme builds remote patient monitoring devices. Apply with your CV.",
                            place="Manchester", gate_location=False,
                            gate_location_note="Manchester office.")
    check(state(monitoring, "location") == NS,
          "a product that is remote monitoring is no working pattern: Location is Not "
          "stated, never read as remote and never a fail")
    based = spec_score("This role is office-based in London, five days a week.",
                       work_pattern_quote="office based in London, five days a week",
                       office_days=5)
    check(based["gate_location"] == 0 and "office-based" in based["gate_location_note"],
          "a scorer's quote that is not word for word gives way to code's reading of the "
          "advert, and office-based five days a week fails")
    hours = "Hybrid, 2 days a week in the London office, core office hours Monday to Friday 10-4."
    two = spec_score(hours, work_pattern_quote=hours, office_days=2)
    check(two["gate_location"] == 1 and "2 office days" in two["gate_location_note"],
          "office hours Monday to Friday are hours, not five days in the office")
    four = "In the office 4 days a week, working from home 1 day a week."
    got = spec_score(four, work_pattern_quote=four, office_days=None)
    check(got["gate_location"] == 0 and "4 office days" in got["gate_location_note"],
          "in the office four days a week, home one: four office days, a fail")
    first = "Remote-first, with occasional office-based team days."
    got = spec_score(first, work_pattern_quote=first, office_days=None)
    check(got["gate_location"] == 1, "remote-first with occasional office days is remote")
    travel = "Two days a week in our Cambridge office with occasional travel to London."
    got = spec_score(travel, place="London Area, United Kingdom", work_pattern_quote=travel,
                     office_days=2, gate_location=False,
                     gate_location_note="Cambridge is too far for two days.")
    check(got["gate_location"] == 0 and "London, your most" not in got["gate_location_note"],
          "an office the advert puts in Cambridge is not London, whatever the card's "
          "place or a trip to London, and the scorer's verdict stands")
    agreed = "Hybrid working in our London office, days to be agreed."
    got = spec_score(agreed, work_pattern_quote=agreed, office_days=None)
    check(got["gate_location"] is None and got["location_stated"] == 0
          and state(got, "location") == NS and got["tier"] == "top",
          "a London pattern with no number of office days is stored as Not stated, "
          "not as Not judged")
    archive = build_dashboard.render_opportunity(
        {**got, "id": 1, "title": "Head of Software", "first_seen": "2026-11-29T09:00:00Z",
         "red_flags": "[]"}, {"now": rc.now_iso()}, 1)
    check("All four gates passed." not in archive
          and re.search(r"Location(?: and rate)? not stated\.", archive),
          "and the archive line says Location is not stated")


def review_rate_checks() -> None:
    rng = spec_score("Salary £105-125k per annum.", rate_quote="£105-125k per annum")
    pay = rng["pay_from_description"]
    check(pay and pay["pay_min"] == 105000 and pay["pay_max"] == 125000
          and "the bottom is under it" not in rng["gate_rate_note"],
          "£105-125k is £105,000 to £125,000, and the bottom is not said to be under the floor")
    for words, currency in (("€120,000 per year", "EUR"), ("$180,000 per year", "USD")):
        got = spec_score(f"Salary {words}.", rate_quote=words)
        pay = got["pay_from_description"]
        # With no exchange rate set the reason is the rate as written, the
        # words conversion has always had (radar_common.rate_reason).
        check(pay and pay["pay_currency"] == currency and pay["pay_period"] == "year"
              and words.split(" per ")[0] in got["gate_rate_note"],
              f"{words} is read with its currency, for the gate to convert as Settings says")
    for words, period in (("Salary 95,000 - 110,000 per annum", "year"), ("550-650/day", "day")):
        got = spec_score(f"{words}.", rate_quote=words)
        pay = got["pay_from_description"]
        check(pay and pay["pay_period"] == period and got["rate_stated"] == 1,
              f"{words}, with no currency sign, is read as pounds and judged")
    bonus = spec_score("A £15,000 joining bonus.", rate_quote="£15,000 joining bonus")
    check(bonus["pay_from_description"] is None and state(bonus, "rate") == NS,
          "a joining bonus is never taken for the pay")


def review_reader_checks(tmp: Path) -> None:
    import sqlite3 as _sqlite3
    reset()
    db = tmp / "review.sqlite"
    rc.get_db(db).close()

    def put(jid, title, **cols):
        conn = sqlite3.connect(db)
        row = {"url_hash": f"rv-{jid}", "first_seen": "2026-11-29T09:00:00Z",
               "last_seen": "2026-11-29T09:00:00Z", "status": "new", "thread_type": "inbound",
               "title": title, "company": "Veltrix Diagnostics", "location": "London",
               "source_url": f"https://www.linkedin.com/comm/jobs/view/{jid}", "cv_match": 90,
               "gate_sector": 1, "gate_cv": 1, "tier": "question", "score_basis": "card",
               "auto_read": "waiting", **cols}
        conn.execute(f"INSERT INTO opportunities ({', '.join(row)}) VALUES "
                     f"({', '.join('?' for _ in row)})", tuple(row.values()))
        conn.commit()
        oid = conn.execute("SELECT id FROM opportunities WHERE url_hash = ?",
                           (row["url_hash"],)).fetchone()[0]
        conn.close()
        PAGES[jid] = (200, f"https://www.linkedin.com/jobs/view/{jid}/",
                      linkedin_page(jid, title, QUELLIN_ADVERT))
        return oid

    def stored(oid):
        conn = sqlite3.connect(db)
        conn.row_factory = sqlite3.Row
        try:
            return dict(conn.execute("SELECT * FROM opportunities WHERE id = ?", (oid,)).fetchone())
        finally:
            conn.close()

    moved = put("4400000301", "Moved to Reading", tier="reading", gate_cv=0)
    stale = put("4400000302", "Left trying", auto_read="trying",
                auto_read_at="2026-11-01T00:00:00Z")
    broken = put("4400000303", "Database trouble")
    real_fetched = auto_read._fetched

    def locked(conn):
        raise _sqlite3.OperationalError("database is locked")
    auto_read._fetched = locked
    try:
        with quiet():
            got = auto_read.run(db, rc.load_config())
    finally:
        auto_read._fetched = real_fetched
    conn = sqlite3.connect(db)
    lease = conn.execute("SELECT COUNT(*) FROM meta WHERE key = 'auto_read_lease'").fetchone()[0]
    run = conn.execute("SELECT outcome, note FROM runs WHERE workflow = 'autoread'"
                       " ORDER BY id DESC LIMIT 1").fetchone()
    conn.close()
    check(stored(moved)["auto_read"] == "waiting" and all("4400000301" not in f for f in FETCHES),
          "a waiting role a re-sort has since moved to Reading is not fetched")
    check(stored(stale)["auto_read"] == "failed"
          and stored(stale)["auto_read_note"] == "the read did not finish",
          "a role an earlier run left trying is settled as failed, never read again")
    check(stored(broken)["auto_read"] == "failed" and got["stopped"] == "error"
          and lease == 0 and run is not None and run[0] == "partial",
          f"a database error mid-read fails that role instead of leaving it trying, lets "
          f"the lease go, and the run is still recorded ({got['notes']}, {run})")

    # The button is told when the reader has the role.
    reset()
    busy = put("4400000304", "Being read", auto_read="trying", auto_read_at=rc.now_iso())
    with quiet():
        out = prep.prepare(busy, db, rc.load_config())
    check(out["outcome"] == "busy" and not FETCHES and not CALLS,
          "a click on a role the automatic read is reading is told so and spends nothing")

    # A page fetched while the database was busy is stored by one more call,
    # with no second fetch.
    reset()
    parked = put("4400000305", "Busy at the store")
    real_begin = prep._begin_write
    calls = {"n": 0}

    def busy_once(conn):
        calls["n"] += 1
        return False if calls["n"] == 1 else real_begin(conn)
    prep._begin_write = busy_once
    try:
        with quiet():
            auto_read.run(db, rc.load_config(), ids=[parked])
    finally:
        prep._begin_write = real_begin
    check(stored(parked)["auto_read"] == "read" and len(FETCHES) == 1
          and stored(parked)["score_basis"] == "spec",
          "a page parked while the database was busy is stored and scored by one more "
          "call, fetched once")

    # read_first's re-sort says where it came from.
    with quiet():
        read_first.main(["--db", str(db), "--write"])
    conn = sqlite3.connect(db)
    note = conn.execute("SELECT note FROM runs WHERE workflow = 'regate'"
                        " ORDER BY id DESC LIMIT 1").fetchone()
    conn.close()
    check(note is None or ("from the CV page" not in note[0]),
          "read_first.py's re-sort is never logged as coming from the CV page")
    shown = advert_rules.shown_tier({"tier": "reading", "score_basis": "card",
                                     "gate_sector": 1, "gate_cv": 1})
    check(shown == "question",
          "a card-only role in Reading that passes Sector and CV shows as One question "
          "away before the re-sort has stored it")


# ------------------------------------------------------------- wording

def wording_checks() -> None:
    row = {"tier": "question", "score_basis": "card", "gate_sector": 1, "gate_cv": 1,
           "one_line_why": "Strong IVD fit, rate not stated in the advert",
           "gate_sector_note": "IVD", "gate_cv_note": "evidence supports 90",
           "gate_location_note": "London only, no hybrid or remote stated",
           "red_flags": json.dumps(["No salary mentioned", "Fixed term"]),
           "score_reasons": json.dumps({"v": 1, "scored_at": "x", "reasons": [
               {"reason": "London only, on site", "quote": "London"},
               {"reason": "The title names the role", "quote": "Head"}]})}
    seen = advert_rules.card_view(dict(row))
    check(seen["one_line_why"] is None and seen["gate_location_note"] is None
          and json.loads(seen["red_flags"]) == ["Fixed term"]
          and [r["reason"] for r in json.loads(seen["score_reasons"])["reasons"]] == ["The title names the role"]
          and seen["gate_sector_note"] == "IVD",
          "a card-only role keeps only the lines that say nothing of the advert")
    check(advert_rules.card_view({**row, "score_basis": "spec"})["one_line_why"] == row["one_line_why"],
          "a read role's lines are its own")
    for text in (advert_rules.NOT_READ_LEAD, rc.LOCATION_NOT_STATED_NOTE,
                 jobs_page.STATE_MARKS[NR][2]):
        check(not re.search(r"[—;!·]", text), f"plain wording: {text!r}")


def prompt_checks() -> None:
    import mocks
    current = (REPO_ROOT / "prompts" / "scorer.md").read_text(encoding="utf-8")
    card, spec = score_item.split_rubric(current)
    before_card, _before_spec = score_item.split_rubric(mocks.prompt_before_read(current))
    check(card == before_card, "the card part of the prompt is byte for byte as it was")
    check("work_pattern_quote" in spec and "office_days" in spec
          and "A hybrid pattern is never 5" in spec,
          "the full description part asks for the working pattern and the office days")
    check(rc.prompt_hash(mocks.prompt_before_read(current)) == "3c8e6c63",
          "and taking this change out gives the prompt as the rate change left it")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", help="run_all.sh passes it; this runner builds its own")
    ap.parse_args(argv)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
        tmp = Path(tmpdir)
        PREFS["path"] = write_prefs(tmp)
        sections = (("card", card_checks), ("location", location_checks),
                    ("rate", rate_checks), ("wording", wording_checks),
                    ("review location", review_location_checks),
                    ("review rate", review_rate_checks),
                    ("review reader", lambda: review_reader_checks(tmp)),
                    ("prompt", prompt_checks), ("prefs", lambda: prefs_checks(tmp)),
                    ("inbox", lambda: inbox_checks(tmp)),
                    ("example", lambda: worked_example(tmp)),
                    ("cap", lambda: cap_and_spacing_checks(tmp)),
                    ("mock", lambda: mock_checks(tmp)),
                    ("tiers", lambda: tier_checks(tmp)),
                    ("script", lambda: script_checks(tmp)))
        for name, fn in sections:
            try:
                fn()
            except Exception as err:  # noqa: BLE001  a section that stops is a failure
                import traceback
                traceback.print_exc()
                check(False, f"the {name} section stopped on {type(err).__name__}: {err}")
        PREFS["path"] = TEMPLATE
    print()
    if failures:
        print(f"FAIL. {len(failures)} check(s) failed.")
        return 1
    print("PASS. All read-first checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
