#!/usr/bin/env python
"""Checks for the Freelance lane (freelance.py, freelance_page.py): Upwork job
alerts that arrive by email, kept apart from the roles.

  python test/run_freelance_test.py

What is checked: the lane's columns and their migration; how a link is
unwrapped and a job id read, with no request; what is recognised as an alert,
as other Upwork mail and as neither; the inbox path, which stores an alert
with no model call, no company and no signal, keeps one row a job however
often it arrives, and never drops an alert it cannot read; the keywords and
the two clocks that sort a row into New, Applied, Other alerts or Closed; the
owner's actions and their routes behind the write guard; every place that
walks the roles, one by one, with a database that holds Freelance rows beside
one that does not; the tab, the pane, Home's tile, Radar's health line and
the Settings group; the one-off move; and a scan of every script's syntax for
a statement that walks the roles without leaving the lane out.

The reader is held to six real alerts, scrubbed, in test/fixtures/upwork/
(its README says how one is made): real_fixture_checks reads each in its text
part, as Outlook forwards it and n8n hands it over, and in its HTML part
alone, compares both with what the owner read from the six himself, and sorts
the six as of 2 Dec 2026. The other emails this runner feeds the lane are
invented, in the real layout (test/seed_freelance_sample.py), and hold what no
real alert on file shows: several jobs in one email, links behind Safe Links,
a payment not verified, a price in pounds, an alert nothing can be read from.

RADAR_MOCK=1, no model and no network: a connection to anything but this
machine is refused and counted, and the count must be nought. The server runs
on a loopback port against throwaway databases.
"""

from __future__ import annotations

import argparse
import ast
import base64
import contextlib
import http.client
import io
import json
import os
import re
import shutil
import socket
import sqlite3
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ.setdefault("RADAR_MOCK", "1")

TEST_DIR = Path(__file__).resolve().parent
REPO_ROOT = TEST_DIR.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))
sys.path.insert(0, str(TEST_DIR))

# ---------------------------------------------------------------- no network
# Radar never requests anything from Upwork. Nothing in this run may open a
# connection to any host but this machine; one that tries is refused here and
# remembered, and the run fails on it at the end.
REFUSED: list[str] = []
_real_connect = socket.socket.connect
_real_connect_ex = socket.socket.connect_ex


def _loopback_only(address) -> None:
    host = address[0] if isinstance(address, tuple) else address
    if host not in ("127.0.0.1", "::1", "localhost"):
        REFUSED.append(str(host))
        raise ConnectionRefusedError(f"the Freelance runner allows no network; refused {host!r}")


def _connect(self, address):
    _loopback_only(address)
    return _real_connect(self, address)


def _connect_ex(self, address):
    _loopback_only(address)
    return _real_connect_ex(self, address)


socket.socket.connect = _connect
socket.socket.connect_ex = _connect_ex

import applications  # noqa: E402
import auto_read  # noqa: E402
import board_page  # noqa: E402
import build_dashboard as bd  # noqa: E402
import build_digest  # noqa: E402
import check_jobs  # noqa: E402
import cv_screen  # noqa: E402
import engagement  # noqa: E402
import enrich_company  # noqa: E402
import freelance as fl  # noqa: E402
import freelance_page as flp  # noqa: E402
import hand_roles  # noqa: E402
import home_page as hp  # noqa: E402
import jobs_page as jp  # noqa: E402
import prepare_application  # noqa: E402
import process_email  # noqa: E402
import radar_common as rc  # noqa: E402
import read_first  # noqa: E402
import regate_rates  # noqa: E402
import rescore  # noqa: E402
import score_item  # noqa: E402
import make_upwork_fixture  # noqa: E402
import serve_dashboard  # noqa: E402
import settings_page  # noqa: E402
import touch  # noqa: E402
import watchlist  # noqa: E402
import seed_freelance_sample as sample  # noqa: E402
import seed_jobs_sample  # noqa: E402

failures: list[str] = []
FIXTURES = TEST_DIR / "fixtures" / "upwork"
TEMPLATE = REPO_ROOT / "config" / "preferences.template.md"
HEADER = bd.WRITE_HEADER
NEW_COLS = {"lane": "TEXT", "freelance_job_id": "TEXT", "freelance_alert_at": "TEXT",
            "freelance_snippet": "TEXT", "freelance_skills": "TEXT",
            "freelance_client": "TEXT", "freelance_fault": "TEXT",
            "freelance_acted_at": "TEXT"}

# The preferences every check reads: a copy of the tracked template in a
# folder of its own, so a check can change a line without touching the repo.
_TMP = tempfile.TemporaryDirectory()
PREFS = Path(_TMP.name) / "preferences.md"
PREFS.write_text(TEMPLATE.read_text(encoding="utf-8"), encoding="utf-8", newline="\n")
_real_load_config = rc.load_config
rc.load_config = lambda *a, **k: {**_real_load_config(*a, **k), "prefs_file": str(PREFS)}
rc.JOB_SOURCES_PATH = Path(_TMP.name) / "job_sources.yaml"      # never written
CONFIG = rc.load_config()


def check(cond, label: str) -> None:
    print(("PASS  " if cond else "FAIL  ") + label)
    if not cond:
        failures.append(label)


def iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def now_dt() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def text(html: str) -> str:
    import html as _html
    html = re.sub(r"(?is)<(script|style|template|dialog)\b.*?</\1>", " ", html)
    return " ".join(_html.unescape(re.sub(r"<[^>]+>", " ", html)).split())


def set_prefs(**lines) -> None:
    """The template with each named line set, or dropped where its value is None."""
    body = TEMPLATE.read_text(encoding="utf-8")
    for key, value in lines.items():
        found = re.search(rf"^{key}:.*$", body, re.MULTILINE)
        line = "" if value is None else f"{key}: {value}"
        body = ((body[:found.start()] + line + body[found.end():]) if found
                else body + "\n" + line + "\n")
    PREFS.write_text(body, encoding="utf-8", newline="\n")
    rc._WARNED.discard(rc._FREELANCE_KEY)


@contextlib.contextmanager
def captured_stderr():
    saved, sys.stderr = sys.stderr, io.StringIO()
    try:
        yield sys.stderr
    finally:
        sys.stderr = saved


@contextlib.contextmanager
def no_models():
    """Every call that costs money, or reaches out, raises while this holds."""
    def refuse(name):
        def call(*_a, **_k):
            raise AssertionError(f"{name} was called for Upwork mail")
        return call
    saved = (score_item.extract_opportunities, score_item.score_opportunity,
             enrich_company.enrich_company, rc.claude_call, check_jobs.fetch_job_page,
             rc.http_get)
    score_item.extract_opportunities = refuse("the extractor")
    score_item.score_opportunity = refuse("the scorer")
    enrich_company.enrich_company = refuse("the company enricher")
    rc.claude_call = refuse("a model")
    check_jobs.fetch_job_page = refuse("the page fetch")
    rc.http_get = refuse("a fetch")
    try:
        yield
    finally:
        (score_item.extract_opportunities, score_item.score_opportunity,
         enrich_company.enrich_company, rc.claude_call, check_jobs.fetch_job_page,
         rc.http_get) = saved


def run_inbox(db: Path, email: dict) -> dict:
    """One email through scripts/process_email.py, the way n8n hands it over."""
    b64 = base64.b64encode(json.dumps(email).encode("utf-8")).decode("ascii")
    out = io.StringIO()
    with contextlib.redirect_stdout(out), captured_stderr():
        code = process_email.main(["--db", str(db), "--b64", b64])
    assert code == 0, out.getvalue()
    return json.loads(out.getvalue().strip().splitlines()[-1])


def fresh(tmp, name: str = "t.sqlite") -> Path:
    db = Path(tmp) / name
    rc.get_db(db).close()
    return db


def ro(db: Path):
    conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def rows_of(db: Path, where: str = "lane = 'freelance'", args: tuple = ()) -> list[dict]:
    with contextlib.closing(ro(db)) as conn:
        return [dict(r) for r in conn.execute(
            f"SELECT * FROM opportunities WHERE {where} ORDER BY id", args)]


def count(db: Path, table: str, where: str = "1 = 1") -> int:
    with contextlib.closing(ro(db)) as conn:
        return conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {where}").fetchone()[0]


@contextlib.contextmanager
def serving(db: Path):
    saved = (serve_dashboard.ARGS, serve_dashboard.GUARD, serve_dashboard.Handler.log_message,
             serve_dashboard._MIGRATED)
    serve_dashboard.ARGS = argparse.Namespace(db=str(db), push=False, host="127.0.0.1", port=0)
    serve_dashboard.GUARD = serve_dashboard.WriteGuard("enforce", serve_dashboard.LOOPBACK_NAMES)
    serve_dashboard.Handler.log_message = lambda *_a, **_k: None
    serve_dashboard._MIGRATED = False
    server = serve_dashboard.RadarServer(("127.0.0.1", 0), serve_dashboard.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()
        (serve_dashboard.ARGS, serve_dashboard.GUARD, serve_dashboard.Handler.log_message,
         serve_dashboard._MIGRATED) = saved


def call(port, method, path, data=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
    try:
        conn.request(method, path, body=data, headers=headers or {})
        resp = conn.getresponse()
        return resp.status, resp.read()
    finally:
        conn.close()


def get(port, path) -> tuple[int, str]:
    status, body = call(port, "GET", path, headers={"Host": f"127.0.0.1:{port}"})
    return status, body.decode("utf-8")


def post(port, path, payload, write: bool = True) -> tuple[int, dict]:
    headers = {"Host": f"127.0.0.1:{port}", "Origin": f"http://127.0.0.1:{port}",
               "Content-Type": "application/json"}
    if write:
        headers[HEADER] = "1"
    status, body = call(port, "POST", path, json.dumps(payload).encode(), headers)
    try:
        return status, json.loads(body or b"{}")
    except ValueError:
        return status, {"raw": body.decode("utf-8", "replace")[:200]}


# ------------------------------------------------------------ storage

def storage_checks() -> None:
    schema = (REPO_ROOT / "db" / "schema.sql").read_text(encoding="utf-8")
    start = schema.index("  upwork_fee        REAL,")
    end = schema.index(");", start)
    old = (schema[:start] + "  upwork_fee        REAL\n" + schema[end:])
    check(all(re.search(rf"^\s+{col}\s+TEXT", schema[start:end], re.M) for col in NEW_COLS),
          "the schema's opportunities table carries the lane's eight columns")
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "old.sqlite"
        conn = sqlite3.connect(db)
        conn.executescript(old)
        conn.execute("INSERT INTO opportunities (url_hash, first_seen, title) VALUES ('h1', ?, 'A role')",
                     ("2026-11-01T00:00:00Z",))
        conn.commit()
        cols = {r[1] for r in conn.execute("PRAGMA table_info(opportunities)")}
        check(not cols & set(NEW_COLS), "a database from before has none of them")
        check(rc.not_lane_sql(conn) == "1 = 1",
              "and a page that reads it asks for no column it lacks (not_lane_sql)")
        conn.close()
        for _ in range(2):
            rc.get_db(db).close()
        conn = sqlite3.connect(db)
        info = {r[1]: (r[2], r[3], r[4]) for r in conn.execute("PRAGMA table_info(opportunities)")
                if r[1] in NEW_COLS}
        row = conn.execute("SELECT " + ", ".join(NEW_COLS) + " FROM opportunities").fetchone()
        n = conn.execute("SELECT COUNT(*) FROM opportunities").fetchone()[0]
        check(rc.not_lane_sql(conn) == rc.NOT_LANE_SQL == "lane IS NULL",
              "once a writer has opened it the condition is lane IS NULL")
        conn.close()
        check(info == {c: (t, 0, None) for c, t in NEW_COLS.items()},
              f"get_db adds each once, nullable with no default, opened twice ({info})")
        check(row == (None,) * len(NEW_COLS) and n == 1,
              "the row on file reads NULL for each, so it is a role as before, and nothing else changed")
    mig = [m for m in rc._MIGRATIONS if m[1] in NEW_COLS]
    check(mig == [("opportunities", c, t) for c, t in NEW_COLS.items()],
          "the eight are in _MIGRATIONS once each, the way every column since the first schema was added")
    check(rc.LANE_FREELANCE == "freelance" and rc.in_lane({"lane": "freelance"})
          and not rc.in_lane({"lane": None}) and not rc.in_lane({}),
          "a row is in the lane when its lane is set, and a row without the column is not")


# ------------------------------------------------------------ links

SAFE_INNER = "https://www.upwork.com/jobs/~021000000000000001?source=email"


def link_checks() -> None:
    check(fl.unwrap(sample.SAFE) == SAFE_INNER,
          "a Safe Links wrapper gives back the link it wraps, from its own url parameter")
    twice = ("https://nam12.safelinks.protection.outlook.com/?url="
             + __import__("urllib.parse").parse.quote(sample.SAFE, safe="") + "&data=x&reserved=0")
    check(fl.unwrap(twice) == SAFE_INNER, "one wrapped twice is unwrapped twice")
    plain = "https://www.upwork.com/jobs/~01abcdef0123456789"
    odd = "https://eur03.safelinks.protection.outlook.com/?url=javascript%3Aalert(1)&data=x"
    check(fl.unwrap(plain) == plain and fl.unwrap(odd) == odd and fl.unwrap("") == "",
          "a link that is not wrapped stays as it is, and a wrapper round no web address is left alone")
    forms = {
        "https://www.upwork.com/jobs/~01ABCDEF0123456789": "01abcdef0123456789",
        "https://www.upwork.com/jobs/Senior-QA-lead_~01abcdef0123456789/?ref=x": "01abcdef0123456789",
        "https://www.upwork.com/jobs/%7E021234567890123456789": "021234567890123456789",
        "https://www.upwork.com/freelance-jobs/apply/A-title_~021234567890123456789/": "021234567890123456789",
        "https://www.upwork.com/ab/proposals/job/~01abcdef0123456789/apply/": "01abcdef0123456789",
    }
    got = {u: fl.job_id_of(u) for u in forms}
    check(got == forms, f"the job id is read from every shape of job link, lower case ({got})")
    check(all(fl.is_job_link(u) for u in forms) and fl.is_job_link("https://www.upwork.com/jobs/a-job-with-no-id"),
          "each is a job link, and so is a job's address that carries no id")
    not_jobs = ("https://www.upwork.com/nx/find-work/", "https://support.upwork.com/hc/en-us",
                "https://notupwork.com/jobs/~01abcdef0123456789",
                "https://www.upwork.com.evil.example/jobs/~01abcdef0123456789",
                "https://www.linkedin.com/comm/jobs/view/123", "not a link")
    check(not any(fl.is_job_link(u) for u in not_jobs) and not any(fl.job_id_of(u) for u in not_jobs),
          "Upwork's other pages, and another site's address made to look like Upwork's, are not")
    tricks = ("https://evil.example\\@www.upwork.com/jobs/~01abcdef0123456789",
              "https://www.upwork.com@evil.example/jobs/~01abcdef0123456789",
              "https://user:word@www.upwork.com/jobs/~01abcdef0123456789",
              "https://www.upwork.com\\.evil.example/jobs/~01abcdef0123456789",
              "https://www.upwork.com%2f@evil.example/jobs/~01abcdef0123456789")
    check(not any(fl.is_upwork_link(u) or fl.is_job_link(u) or fl.job_id_of(u) for u in tricks),
          "a link with a user part or a backslash before its path is nobody's: a browser may open "
          "another site than the one its text names")
    trick_mail = {"subject": "New job alert", "from": sample.UPWORK, "date": "",
                  "body_text": "A job title here " + tricks[0] + "\n"}
    check(fl.read_alert(trick_mail, "2026-12-02T10:00:00Z")["jobs"] == [{"fault": fl.FAULT_NO_LINK}],
          "and an alert whose only link is one of those keeps no link for Luke to open")
    check(fl.is_job_link("https://www.upwork.com:443/jobs/~01abcdef0123456789")
          and fl.job_link("HTTPS://WWW.UPWORK.COM/jobs/~01ABCDEF0123456789?x=1")
          == "https://www.upwork.com/jobs/~01abcdef0123456789",
          "a port, or capitals, change nothing about whose a link is")
    check(fl.job_link(SAFE_INNER) == "https://www.upwork.com/jobs/~021000000000000001"
          and fl.job_link("https://www.upwork.com/jobs/a-job-with-no-id?x=1")
          == "https://www.upwork.com/jobs/a-job-with-no-id?x=1",
          "the link kept is the job's own address, with no tracking tokens, or the link as it came where it has no id")
    check(fl.links_in(f"see <{sample.SAFE}>, and (https://www.upwork.com/jobs/~01abcdef0123456789).")
          == [SAFE_INNER, "https://www.upwork.com/jobs/~01abcdef0123456789"],
          "links are found in a line of text, unwrapped, without the punctuation round them")
    for name in ("freelance.py", "freelance_page.py"):
        tree = ast.parse((REPO_ROOT / "scripts" / name).read_text(encoding="utf-8"))
        names = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        names |= {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
        calls = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
        check(not names & {"urllib.request", "http.client", "socket", "requests", "ssl", "check_jobs"}
              and not calls & {"http_get", "urlopen", "fetch_job_page", "request_url"},
              f"{name} imports nothing that can open a connection and calls no fetch")


# ------------------------------------------------------------ recognising

def recognise_checks() -> None:
    got = {name: fl.recognise(getattr(sample, name)) for name in
           ("FORWARDED", "SEVERAL", "HTML_ONLY", "UNREADABLE", "DIGEST", "MEMBERSHIP", "OTHER_BOARD")}
    check(got["SEVERAL"] == "alert" and got["HTML_ONLY"] == "alert",
          "an alert from Upwork is an alert: the subject says New job alert and the sender is Upwork's")
    check(got["FORWARDED"] == "alert",
          "so is one forwarded and wrapped by another mailbox, whose sender is not Upwork")
    other = dict(sample.FORWARDED, **{"from": "Somebody Else <someone@another.example>"})
    check(fl.recognise(other) == "alert",
          "whoever forwarded it: no one address is asked for")
    source = (REPO_ROOT / "scripts" / "freelance.py").read_text(encoding="utf-8")
    check(not re.search(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", source),
          "and the code holds no email address at all, a forwarding mailbox's or an Upwork sender's")
    # ---- the subject, and one of three (owner's follow-up, 2 Dec)
    subject, stranger = "Fw: New job alert: a job", "Somebody Else <someone@another.example>"
    by_sender = {"subject": subject, "from": sample.UPWORK, "body_text": "Words, and no link.\n"}
    by_wrapper = {"subject": subject, "from": stranger,
                  "body_text": "________________________________\n"
                               "From: Upwork Notification <notices@sender.example>\n"
                               "Sent: Tuesday, December 1, 2026 9:12 AM\n\nWords, and no link.\n"}
    by_link = {"subject": subject, "from": stranger,
               "body_text": "A job <https://www.upwork.com/jobs/~01000000000000d001>\n"}
    check([fl.recognise(m) for m in (by_sender, by_wrapper, by_link)] == ["alert"] * 3,
          "an alert needs the subject and one of three: an Upwork sender, a wrapper's From line that "
          "names Upwork, or an Upwork job link")
    check([fl.recognise(dict(m, subject="Something else")) for m in (by_sender, by_wrapper, by_link)]
          == ["other"] * 3,
          "the same three under another subject are other Upwork mail, which never becomes a role")
    worded = {"subject": "Fw: New job alert", "from": stranger, "date": "",
              "body_text": "New jobs on Upwork match your saved search. Open the app to see them, or go to "
                           "https://www.upwork.com/nx/find-work/ or https://click.email.upwork.com/ls/click?upn=abc\n"}
    check(fl.recognise(worded) is None and got["OTHER_BOARD"] is None
          and "upwork" in sample.OTHER_BOARD["body_text"].lower(),
          "the word Upwork in a body is not enough, nor a link to Upwork that is no job's: another "
          "board's alert that mentions Upwork stays on the ordinary path")
    check(got["UNREADABLE"] == "alert",
          "an alert from Upwork with no job link in it is still known as an alert, so it is not dropped")
    check(got["DIGEST"] == "other" and got["MEMBERSHIP"] == "other",
          "other Upwork mail, a digest or a membership notice, is known as Upwork's and is no alert")
    linkedin = {"subject": "30+ new jobs for quality director",
                "from": "LinkedIn <jobalerts-noreply@linkedin.example>",
                "body_text": "Quality Director https://www.linkedin.com/comm/jobs/view/123"}
    check(fl.recognise(linkedin) is None and fl.recognise({}) is None and fl.recognise(None) is None,
          "mail that is not Upwork's is neither")


# ------------------------------------------------------------ the reader, on invented emails

def plumbing_reader_checks() -> None:
    """What the reader makes of the invented alerts, which are in the real
    layout and hold what no real alert on file shows: several jobs in one
    email, links behind Safe Links, a payment not verified, a price in pounds.
    The six real alerts are real_fixture_checks' business."""
    now = "2026-11-13T09:00:00Z"
    one = fl.read_alert(sample.FORWARDED, now)
    job = one["jobs"][0] if one["jobs"] else {}
    check(len(one["jobs"]) == 1 and job.get("title") == "IEC 62304 software documentation for a Class II infusion pump"
          and job.get("link") == "https://www.upwork.com/jobs/~021000000000000001"
          and job.get("job_id") == "021000000000000001",
          "one job in a forwarded copy whose every link is behind Safe Links: the link is recovered "
          "from the wrapper, and the title is the body's, which the subject clips sooner")
    check((job.get("pay_currency"), job.get("pay_period"), job.get("pay_min"), job.get("pay_max"))
          == ("USD", "hour", 60.0, 90.0) and job.get("pay_text") == "Hourly • $60.00 - $90.00",
          f"hourly, the range and its currency, and the words as written ({job.get('pay_text')})")
    check(job.get("client") == {"payment_verified": True, "rating": "4.9", "spend": "$10K+",
                                "country": "United States"}
          and job.get("skills") == ["IEC 62304", "Medical Device", "ISO 13485"],
          f"the client facts shown, and the skill tags from links that are wrapped too ({job.get('client')}, "
          f"{job.get('skills')})")
    check(str(job.get("snippet", "")).startswith("We need an experienced consultant")
          and str(job.get("snippet", "")).endswith("software development plan and…"),
          "the description as written and as clipped, without the word more or the footer under it")
    check(one["alert_at"] == "2026-11-11T16:05:00Z",
          f"the alert's own date is the wrapper's Sent line for the original ({one['alert_at']})")
    several = fl.read_alert(sample.SEVERAL, now)
    titles = [j.get("title") for j in several["jobs"]]
    check(titles == ["QMS consultant to prepare a wearable maker for its ISO 13485 stage one au…",
                     "Logo designer for a coffee shop", "Design controls lead for an IVD analyser"],
          f"three jobs in one email, in its order, a block a job ({titles})")
    check(titles[:1] == ["QMS consultant to prepare a wearable maker for its ISO 13485 stage one au…"],
          "a title the email clips is kept clipped, and is not completed from the link")
    fixed = several["jobs"][0] if several["jobs"] else {}
    check((fixed.get("pay_currency"), fixed.get("pay_period"), fixed.get("pay_min"), fixed.get("pay_max"))
          == ("USD", "fixed", 1000.0, 1000.0)
          and fixed.get("client") == {"payment_verified": False, "spend": "$400", "country": "Germany"},
          f"a fixed price, and a client whose payment is not verified ({fixed.get('client')})")
    check([j.get("job_id") for j in several["jobs"]]
          == ["01000000000000a002", "01000000000000a003", "01000000000000a004"]
          and several["jobs"][1].get("client", {}).get("country") == "United Kingdom"
          and several["jobs"][1].get("skills") == ["Logo Design", "Brand Identity"]
          and several["jobs"][2].get("skills") == ["Design Controls", "IVD", "Risk Management"]
          and several["jobs"][2].get("client") == {"payment_verified": True, "spend": "$50K+",
                                                    "country": "Ireland"}
          and [str(j.get("snippet"))[:9] for j in several["jobs"]] == ["Looking f", "A fresh l", "We are lo"],
          "each job keeps its own id, pay, description, tags and client, none another's, and a count "
          "of tags not shown (+3) is no tag")
    html = fl.read_alert(sample.HTML_ONLY, now)
    hjob = html["jobs"][0] if html["jobs"] else {}
    check(len(html["jobs"]) == 1 and hjob.get("title") == "SaMD regulatory strategy, FDA and MDR"
          and (hjob.get("pay_currency"), hjob.get("pay_period"), hjob.get("pay_min")) == ("GBP", "fixed", 4000.0)
          and hjob.get("client") == {"payment_verified": True, "rating": "4.8", "spend": "£20K+",
                                     "country": "United Kingdom"}
          and hjob.get("skills") == ["SaMD", "FDA", "MDR"]
          and str(hjob.get("snippet")).endswith("to define the…"),
          f"an email with only an HTML part, its words broken over lines of source, is read the same "
          f"way ({hjob.get('title')}, {hjob.get('client')})")
    flat = fl.body_text(sample.HTML_ONLY)
    check("[stars]" in flat and "[verified]" in flat and "tracking.scrubbed.example" not in flat
          and "upwork-white-logo" not in flat,
          "an image is read as its alt text, and no image's address is kept or asked for")
    bad = fl.read_alert(sample.UNREADABLE, now)
    check(bad["jobs"] == [{"fault": fl.FAULT_NO_LINK}] and bad["subject"] == "New job alert: 3 jobs for you",
          "an alert with no job link gives one job with the fault said, under its subject line")
    # ---- the title: the longer of the subject's and the body's (owner's follow-up, 2 Dec)
    long_subject = " Fw: New job alert: Internal Auditor – ISO 13485 &amp; IVDR (Software as a..."
    check(fl.subject_title(long_subject) == "Internal Auditor – ISO 13485 & IVDR (Software as a..."
          and fl.subject_title("RE: FW: new job alert") == "" and fl.subject_title("Your weekly digest") == "",
          "a subject gives the title it carries, unescaped, after whatever a forward put before it")
    check(fl.best_title("Internal Auditor – ISO 13485 & IVDR (Software a…", fl.subject_title(long_subject))
          == "Internal Auditor – ISO 13485 & IVDR (Software as a..."
          and fl.best_title("A full title in the body", "A full title in the bo...") == "A full title in the body"
          and fl.best_title("A job title", "Another job entirely...") == "A job title"
          and fl.best_title("IVDR &amp; MDSAP", "") == "IVDR & MDSAP",
          "the title is the longer of the two where they are one title clipped at two places, its "
          "clip mark kept, and a subject that names another job changes nothing")
    named = {"subject": "Fw: New job alert: Named only in the subject", "from": sample.UPWORK, "date": "",
             "body_text": "https://www.upwork.com/jobs/~01000000000000b003\n"}
    read = fl.read_alert(named, now)
    check(len(read["jobs"]) == 1 and read["jobs"][0].get("title") == "Named only in the subject"
          and "fault" not in read["jobs"][0],
          "a single job whose body gives no title takes the subject's")
    read = fl.read_alert(dict(named, subject="Fw: New job alert"), now)
    check(len(read["jobs"]) == 1 and read["jobs"][0].get("fault") == fl.FAULT_NO_TITLE
          and read["jobs"][0].get("link") == "https://www.upwork.com/jobs/~01000000000000b003",
          "a job link with no title in the body or the subject is kept with its link and the fault said")
    # ---- a rate the client did not set
    for words in ("Hourly  •  $0.00 - $0.00", "Fixed-price  •  $0.00", "Hourly: $0"):
        pay = fl.read_pay(words)
        check(pay.get("rate_not_set") is True and pay.get("pay_min") is None and pay.get("pay_max") is None
              and pay.get("pay_text") is None and pay.get("pay_period") in ("hour", "fixed"),
              f"a rate of nought is a rate the client did not set, and no nought is kept ({words})")
    unset = {"lane": "freelance", "pay_currency": "USD", "pay_period": "hour", "pay_min": None,
             "pay_max": None, "salary_rate": None}
    old = dict(unset, pay_currency="", pay_period="", salary_rate="$0.00 - $0.00")
    check(fl.money_words(unset) == "Rate not set" == fl.money_words(old)
          and fl.money_of(unset, CONFIG) == {"written": "", "about": "", "check": False, "text": "Rate not set"}
          and fl.money_of(old, CONFIG)["text"] == "Rate not set"
          and fl.money_words(dict(unset, pay_period=None)) == ""
          and fl.money_words(dict(unset, pay_min=40.0, pay_max=60.0)) == "$40 to $60 an hour",
          "it reads Rate not set, with no conversion and no pounds, on a row the reader made and on "
          "one the old path left its noughts on, and a row with no pay line at all says nothing")
    check(fl.read_pay("Hourly  •  $0.00 - $55.00").get("pay_min") == 55.0,
          "a nought beside a real figure is left out, and the figure is the pay")
    # ---- the client's line
    facts = fl.read_client(["Payment verified", "[verified]", "  •", "[stars]", "4.99  •  $36K spent  •  GBR"])
    check(facts == {"payment_verified": True, "rating": "4.99", "spend": "$36K", "country": "GBR"},
          f"the rating is the first figure on the line under [stars], and the country its last part ({facts})")
    check(fl.read_client(["[stars]", "5.0  •  $3K spent  •  Bosnia and Herzegovina"]).get("country")
          == "Bosnia and Herzegovina"
          and fl.read_client(["[stars]", "4.2  •  $900 spent  •  Wakanda"]).get("country") == "Wakanda"
          and not hasattr(fl, "COUNTRIES"),
          "the country is taken as the line writes it, whatever it is: no list of countries is kept")
    check(fl.read_client(["[stars]", "4.5"]) == {"rating": "4.5"}
          and fl.read_client(["[stars]", "$2K spent  •  Ireland"]) == {"spend": "$2K", "country": "Ireland"}
          and fl.read_client(["We spent $40K spent on this last year and rate it 4.5 of 5 " + "x" * 60]) == {},
          "a line with only some of the three gives those, and a description that names a figure is not read for them")
    # ---- the tags
    search = "https://www.upwork.com/nx/search/jobs/?frkscc=scrubbed0005"
    check(fl.read_skills([f"Medical Device<{search}> Regulatory Compliance<{search}> +2<{search}>"])
          == ["Medical Device", "Regulatory Compliance"]
          and fl.read_skills([f"Medical Device <{search}>  Technical  Writing <{search}> "])
          == ["Medical Device", "Technical Writing"]
          and fl.read_skills([f"More<https://www.upwork.com/jobs/~01000000000000b009> Tag<{search}>"]) == []
          and fl.read_skills(["Skills: IVD, QMS"]) == ["IVD", "QMS"],
          "the tags are the words before each search link on the line that is only such links, and "
          "+2 is a count and no tag")
    check(fl.read_pay("Hourly: $60.00-$90.00")["pay_max"] == 90.0
          and fl.read_pay("$45.00/hr")["pay_period"] == "hour"
          and fl.read_pay("Fixed-price: €1.5K")["pay_min"] == 1500.0
          and fl.read_pay("A budget tracking tool for our team") == {},
          "pay is read as hourly or fixed with its currency, and a word like budget alone is not pay")
    more = fl.read_pay("Hourly: $25.00-$50.00 More than 30 hrs/week")
    med = fl.read_pay("Est. Budget: $500 Medical device software")
    check((more.get("pay_min"), more.get("pay_max"), more.get("pay_period")) == (25.0, 50.0, "hour")
          and (med.get("pay_min"), med.get("pay_max"), med.get("pay_period")) == (500.0, 500.0, "fixed")
          and fl.read_pay("Fixed-price: $500 K-12 curriculum review").get("pay_min") == 500.0,
          f"a word after a figure that starts with K or M does not multiply it ({more.get('pay_max')}, "
          f"{med.get('pay_min')})")
    check(fl.read_pay("Fixed-price: $5K").get("pay_min") == 5000.0
          and fl.read_pay("Budget: $2k+ for the right person").get("pay_min") == 2000.0
          and fl.read_pay("Hourly: $1.5K-$2K").get("pay_max") == 2000.0,
          "a K or M that stands against the figure still does")
    months = fl.read_pay("Hourly: $45.00 - 3 to 6 months")
    est = fl.read_pay("Hourly: $15.00-$30.00 - Est. Time: 1 to 3 months, Less than 30 hrs/week")
    check((months.get("pay_min"), months.get("pay_max")) == (45.0, 45.0)
          and (est.get("pay_min"), est.get("pay_max")) == (15.0, 30.0),
          f"a figure after a spaced dash with no sign is not the top of a range: one rate, and the "
          f"three is months ({months.get('pay_min')} to {months.get('pay_max')})")
    check((fl.read_pay("Hourly: $25-50").get("pay_min"), fl.read_pay("Hourly: $25-50").get("pay_max")) == (25.0, 50.0)
          and fl.read_pay("$60 to $90 an hour").get("pay_max") == 90.0
          and fl.read_pay("Hourly: $25.00 - $50.00").get("pay_max") == 50.0,
          "a range's second figure is read where it carries its sign, or stands against the first with a dash")


# ------------------------------------------------------------ each thing by its place

def place_checks() -> None:
    """What a job's block shows is read by its place in the block and never by
    its look alone, the subject's title goes to one job at most, the wrapper's
    date is read as each mailbox writes it, and an email handed over in two
    forms is read HTML first (the independent review of the follow-up, 2 Dec)."""
    now = "2026-12-02T10:00:00Z"
    link = "https://www.upwork.com/jobs/~01000000000000c0"
    greeting = "Hi Alex,\nThis job was just posted and matches your alert settings.\n\n"
    plain = ("We make a wearable monitor and need its technical file brought up to date before the "
             "audit, and…")
    facts = "4.8  •  $12K spent  •  Ireland"
    client = {"payment_verified": True, "rating": "4.8", "spend": "$12K", "country": "Ireland"}

    def mail(body: str, subject: str = "New job alert") -> dict:
        return {"subject": subject, "from": sample.UPWORK, "date": "",
                "body_text": greeting + body + sample.FOOTER}

    def block(title: str, n: int, pay: str = "Hourly  •  $20.00 - $30.00", words: str = plain,
              line: str = facts, tags=("QMS",)) -> str:
        return sample.job_block(title, f"{link}{n:02d}", pay, words, tags, line)

    def one(*args, **kwargs) -> dict:
        jobs = fl.read_alert(mail(block(*args, **kwargs)), now)["jobs"]
        return jobs[0] if len(jobs) == 1 else {}

    # ---- the title is the words on the job's first link, whatever they look like
    odd = ["QA/RA consultant, $60/hr, FDA 510k", "5 star technical writer for IFUs", "QA",
           "Risk rating review for 3 Class II devices", "Budget: $500 for a gap analysis",
           "Payment verified clients only: an ISO 13485 auditor"]
    got = [one(title, n) for n, title in enumerate(odd, 1)]
    check([job.get("title") for job in got] == odd,
          "a title is the words on the job's first link by their place: one that reads like pay or "
          f"like client facts, or is two letters long, is the title all the same ({[j.get('title') for j in got]})")
    check(all((job.get("pay_period"), job.get("pay_min"), job.get("pay_max")) == ("hour", 20.0, 30.0)
              and job.get("snippet") == plain and job.get("client") == client
              and job.get("skills") == ["QMS"] for job in got),
          "and the block under such a title is read as any other: its pay line, its description, its "
          "tags and its client, with nothing taken from the greeting above it")
    # ---- the pay is the line above the description, never a rate the description names
    rated = ("The last freelancer was paid $40/hr and we would rather agree one price for the whole "
             "technical file, which…")
    job = one("Technical file update", 11, pay="Fixed-price  •  $1,000.00", words=rated)
    check((job.get("pay_period"), job.get("pay_min"), job.get("pay_max"), job.get("pay_text"))
          == ("fixed", 1000.0, 1000.0, "Fixed-price • $1,000.00") and job.get("snippet") == rated,
          "a fixed price above a description that names an hourly rate is a fixed price "
          f"({job.get('pay_period')}, {job.get('pay_text')})")
    job = one("Technical file update", 12, pay="", words=rated)
    check(job.get("title") == "Technical file update" and "pay_period" not in job
          and job.get("snippet") == rated and job.get("client") == client,
          "and a block with no pay line has no pay, whatever its description says")
    # ---- the client's facts are under the description, on the line under [stars]
    short = "Rated 4.2 of 5 by our last auditor, with $900 spent so far and…"
    job = one("Internal audit follow-up", 13, words=short, line="5.0  •  $3K spent  •  GBR")
    check(len(short) < 90 and job.get("snippet") == short
          and job.get("client") == {"payment_verified": True, "rating": "5.0", "spend": "$3K", "country": "GBR"},
          "a short description that names a rating and a sum spent is the description, and the "
          f"client's facts are still the client's ({job.get('client')})")
    check(fl.read_client(["Rated 4.2 of 5, $900 spent", "Payment verified", "[stars]",
                          "5.0  •  $3K spent  •  GBR"])
          == {"payment_verified": True, "rating": "5.0", "spend": "$3K", "country": "GBR"}
          and fl.read_client(["[stars] 4.6  •  $7K spent  •  Canada"])
          == {"rating": "4.6", "spend": "$7K", "country": "Canada"}
          and fl.read_client(["Payment verified • 4.9 of 5 • $10K+ spent • United States"])
          == {"payment_verified": True, "rating": "4.9", "spend": "$10K+", "country": "United States"},
          "where a block has the [stars] image the line under it, or beside it, is the only one read "
          "for the three, and a block without the image is read by what its short lines say")
    # ---- the subject's title goes to one job at most
    longer = "Regulatory consultant for a 510(k) submission, Class II wearable monitor"
    subject = "Fw: New job alert: " + longer
    two = fl.read_alert(mail(block("Regulatory consultant", 21) + block(longer[:50] + "…", 22), subject), now)
    check([job.get("title") for job in two["jobs"]] == ["Regulatory consultant", longer],
          "in an email of several jobs the subject's longer title goes to the job the body clips, "
          "and a job whose whole title merely begins the same way keeps its own "
          f"({[j.get('title') for j in two['jobs']]})")
    twins = fl.read_alert(mail(block(longer[:40] + "…", 23) + block(longer[:50] + "…", 24), subject), now)
    check([job.get("title") for job in twins["jobs"]] == [longer[:40] + "…", longer[:50] + "…"],
          "where two clipped titles could both be the subject's, neither is given it on a guess")
    alone = fl.read_alert(mail(block(longer[:50] + "…", 25), subject), now)
    check([job.get("title") for job in alone["jobs"]] == [longer],
          "and a single job the body clips still takes the subject's longer title")
    # ---- the wrapper's date, as Gmail and Apple Mail write it
    sender = "From: Upwork Notification <donotreply@upwork.example>\n"
    gmail = ("---------- Forwarded message ---------\n" + sender
             + "Date: {}\nSubject: New job alert: A job\nTo: <someone@another.example>\n")
    apple = ("Begin forwarded message:\n\n" + sender
             + "Subject: New job alert: A job\nDate: {}\nTo: someone@another.example\n")
    wrappers = {
        gmail.format("Tue, Oct 27, 2026 at 11:13 PM"): "2026-10-27T23:13:00Z",
        gmail.format("Tue, Oct 27, 2026 at 11:13 PM"): "2026-10-27T23:13:00Z",
        gmail.format("Tue, 27 Oct 2026 at 23:13"): "2026-10-27T23:13:00Z",
        apple.format("27 October 2026 at 23:13:05 GMT"): "2026-10-27T23:13:05Z",
        apple.format("27 August 2026 at 23:13:05 BST"): "2026-08-27T22:13:05Z",
        apple.format("October 27, 2026 at 11:13:05 PM GMT+1"): "2026-10-27T22:13:05Z",
        apple.format("October 27, 2026 at 11:13:05 PM EDT"): "2026-10-27T23:13:05Z",
    }
    dated = {}
    for wrapper in wrappers:
        email = {"subject": "Fwd: New job alert: A job", "from": "Somebody Else <someone@another.example>",
                 "date": "Wed, 02 Dec 2026 09:30:00 +0000",
                 "body_text": wrapper + f"\n\nA job<{link}31>\n"}
        dated[wrapper] = fl.read_alert(email, now)["alert_at"]
    check(dated == wrappers,
          "the alert's own date is read from a Gmail or an Apple Mail wrapper too, in the forms a UK "
          "and a US mailbox use: GMT and BST are known, and any other zone's time is read as UTC "
          f"({sorted(set(dated.values()))})")
    # ---- an email handed over in two forms is read HTML first
    def page(title: str, url: str, pay: str, words: str, line: str) -> str:
        return (f"<table><tr><td><h4><a href='{url}?link=title'>{title}</a></h4></td></tr>"
                f"<tr><td>{pay}</td></tr><tr><td>{words} <a href='{url}?link=more'>more</a></td></tr>"
                "<tr><td>Payment verified</td></tr><tr><td><img alt='stars' src='stars.png'></td></tr>"
                f"<tr><td>{line}</td></tr><tr><td><a href='{url}'>View job details</a></td></tr></table>")

    a, b, c, d = (f"{link}{n}" for n in (41, 42, 43, 44))
    told = ("The design history file for our infusion pump has gaps the notified body found, and we "
            "need them…")
    html_a = page("Design history file remediation", a, "Hourly • $50.00 - $70.00", told,
                  "4.7 • $2K spent • Spain")
    base = {"subject": "New job alert", "from": sample.UPWORK, "date": ""}
    # A text some tool made of the page, in a layout of its own: wrapped, the
    # heading in capitals, each link in square brackets on a line to itself.
    made = ("DESIGN HISTORY FILE REMEDIATION\n[" + a + "?link=title]\n\nHourly • $50.00 - $70.00\n\n"
            "The design history file for our infusion pump has gaps the notified body\nfound, and we "
            "need them… more\n[" + a + "?link=more]\n\nPayment verified\nstars [stars.png]\n"
            "4.7 • $2K spent • Spain\nView job details [" + a + "]\n")
    by_page = fl.read_alert(dict(base, body_html=html_a), now)
    by_both = fl.read_alert(dict(base, body_html=html_a, body_text=made), now)
    first = by_page["jobs"][0] if by_page["jobs"] else {}
    check(by_both == by_page and len(by_page["jobs"]) == 1
          and first.get("title") == "Design history file remediation" and first.get("snippet") == told
          and (first.get("pay_min"), first.get("pay_max")) == (50.0, 70.0)
          and first.get("client") == {"payment_verified": True, "rating": "4.7", "spend": "$2K",
                                      "country": "Spain"},
          "an email handed over with its HTML part and a text part both is read from the HTML, the "
          f"alert as Upwork laid it out, whatever layout the text is in ({first.get('title')})")
    check([text.strip() for text in fl.bodies({"body_text": "the text", "body_html": "<p>the page</p>"})]
          == ["the page", "the text"]
          and [text.strip() for text in fl.bodies({"body_text": "the text", "body_html": " "})] == ["the text"]
          and fl.bodies({}) == [""],
          "the bodies of an email are its HTML part and then its text part, each only where it has one")
    cut = (html_a + f"<table><tr><td><h4><a href='{b}?link=title'>Usability file, as the page writes it"
           "</a></h4></td></tr><tr><td>Fixed-pr")
    text = (sample.job_block("Design history file remediation", a, "Hourly  •  $1.00 - $2.00",
                             "Other words for the same job, which the page gave already, so these are not kept…",
                             ("QMS",), "3.1  •  $1 spent  •  Portugal")
            + sample.job_block("Usability file, as the text writes it", b, "Fixed-price  •  $900.00",
                               "A summative usability evaluation needs writing up to IEC 62366 for a Class IIa device, and…",
                               ("Usability",), "4.4  •  $6K spent  •  Norway")
            + sample.job_block("Only the text holds this one", c, "Hourly  •  $30.00 - $40.00",
                               "A third job the page was cut off before, which only the text part still holds in full, and…",
                               (), "4.0  •  $1K spent  •  Chile"))
    read = fl.read_alert(dict(base, body_html=cut, body_text=text), now)
    jobs = read["jobs"] + [{}, {}, {}]
    check(len(read["jobs"]) == 3
          and [job.get("title") for job in read["jobs"]] == [
              "Design history file remediation", "Usability file, as the page writes it",
              "Only the text holds this one"]
          and (jobs[0].get("pay_min"), jobs[0].get("client", {}).get("country"), jobs[0].get("snippet"))
          == (50.0, "Spain", told) and jobs[0].get("skills") == ["QMS"],
          "a page cut short loses nothing the text still holds: a job only the text has is read from "
          "it, and nothing the page says of a job is replaced "
          f"({[j.get('title') for j in read['jobs']]})")
    check((jobs[1].get("pay_period"), jobs[1].get("pay_min")) == ("fixed", 900.0)
          and jobs[1].get("client", {}).get("country") == "Norway"
          and str(jobs[1].get("snippet", "")).startswith("A summative usability evaluation")
          and jobs[1].get("skills") == ["Usability"] and "fault" not in jobs[1],
          "and what the page did not get to say of a job, its pay, description, tags and client, is "
          "taken from the text")
    nameless = html_a + f"<p><a href='{d}'><img alt='' src='x.png'></a></p>"
    text = sample.job_block("The job the page names only with a picture", d, "Hourly  •  $35.00 - $45.00",
                            "A process validation protocol and report for a packaging line, to be written and…",
                            (), "4.9  •  $8K spent  •  Denmark")
    read = fl.read_alert(dict(base, body_html=nameless, body_text=text), now)
    last = read["jobs"][-1] if read["jobs"] else {}
    check(len(read["jobs"]) == 2 and last.get("title") == "The job the page names only with a picture"
          and "fault" not in last and last.get("pay_min") == 35.0,
          "a job the page gives no title for is read from the text, which does")
    check(fl.recognise({"subject": "Fw: New job alert", "from": "Somebody Else <someone@another.example>",
                        "date": "", "body_text": "Words, and no link.", "body_html": html_a}) == "alert",
          "and an alert is known by a job link that only its HTML part holds")


# ------------------------------------------------------------ mail written to be slow

def hostile_checks() -> None:
    """Every email the inbox takes passes the recogniser, and an alert's words
    are somebody else's. None may take the reader longer than a moment. The
    first of these took minutes before the reader was made to read each
    character once."""
    job = "https://www.upwork.com/jobs/~01abcdef0123456789"

    def page(body: str) -> dict:
        return {"subject": "New job alert", "from": sample.UPWORK, "date": "", "body_text": "",
                "body_html": body[:60000]}

    def words(body: str) -> dict:
        return {"subject": "New job alert", "from": sample.UPWORK, "date": "",
                "body_text": body[:60000], "body_html": ""}

    cases = {
        "a page of tags left open": page("<a " * 20000),
        "a page of comments left open": page("<!--" * 15000),
        "a page of links left open": page(("<a href='" + job + "'>") * 900),
        "a facts line of wide spaces": words(f"A job title {job}\nPayment verified" + " " * 15900 + "x"),
        "a facts line of spaces": words(f"A job title {job}\nPayment verified" + " " * 50000 + "x"),
        "a line of links left open": words(f"A job title {job}\n" + "<http://a" * 6600),
        "a line of bracketed links left open": words(f"A job title {job}\n" + "[a](http://x" * 5000),
        "a line of brackets": words(f"A job title {job}\n" + "[" * 59000),
        "a figure sixty thousand digits long": words(f"A job title {job}\n$" + "1" * 59000),
        "a date line sixty thousand characters long":
            words("From: Upwork\nSent: " + "1 " * 29000 + f"\nA job title {job}"),
        "a thousand job links": words(" ".join(
            f"https://www.upwork.com/jobs/~01{n:016x}" for n in range(1200))),
        "a Skills line of thousands of tags, on a line with forty jobs": words(
            "Skills: " + ",".join(chr(0x4e00 + n) for n in range(20000)) + " " + " ".join(
                f"https://www.upwork.com/jobs/~01{n:016x}" for n in range(40))),
        "a Skills line of thousands of tags": words(
            f"A job title {job}\nSkills: " + ",".join(chr(0x4e00 + n) for n in range(25000))),
        "a tag line of a thousand tags": words(f"A job title {job}\n" + " ".join(
            f"T{n}<https://www.upwork.com/nx/search/jobs/?q={n}>" for n in range(1100))),
        "a client line of a thousand bullets": words(
            f"A job title {job}\n[stars]\n4.9" + " • x" * 20 + "\n[stars]\n" + "•" * 50000),
        "forty jobs whose links share the same lines": words("\n".join(" ".join(
            f"<https://www.upwork.com/jobs/~01{n:016x}?l={line}>" for n in range(40)) for line in range(25))),
    }
    slow = []
    for name, email in cases.items():
        began = time.perf_counter()
        kind = fl.recognise(email)
        read = fl.read_alert(email, "2026-12-02T10:00:00Z")
        took = time.perf_counter() - began
        if took > 5 or kind != "alert" or not read["jobs"]:
            slow.append(f"{name}: {took:.1f}s, {kind}")
    check(not slow, f"mail written to make the reader slow is read in a moment, each of {len(cases)} ({slow})")
    check(len(fl.read_alert(cases["a thousand job links"], "2026-12-02T10:00:00Z")["jobs"]) == fl.JOBS_MAX,
          "and an email of a thousand job links is read as far as the most one alert may hold")
    tagged = [fl.read_alert(cases[name], "2026-12-02T10:00:00Z")["jobs"]
              for name in ("a Skills line of thousands of tags", "a tag line of a thousand tags")]
    check(all(len(jobs) == 1 and len(jobs[0]["skills"]) == fl.SKILLS_MAX for jobs in tagged),
          "a line of thousands of tags gives a job the most tags one may hold, and no more")
    read_lines: list[int] = []
    real_client = fl.read_client
    fl.read_client = lambda lines: (read_lines.append(len(lines)), real_client(lines))[1]
    try:
        shared = fl.read_alert(cases["forty jobs whose links share the same lines"], "2026-12-02T10:00:00Z")
    finally:
        fl.read_client = real_client
    check(len(shared["jobs"]) == 40 and sum(read_lines) <= 25,
          "no two jobs' blocks hold the same line, so an email is read once however its links are "
          f"laid out ({sum(read_lines)} lines read of 25)")
    saved = fl.body_text
    fl.body_text = lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("the body was read"))
    try:
        quick = fl.recognise({"subject": "30+ new jobs for quality director",
                              "from": "LinkedIn <jobalerts-noreply@linkedin.example>",
                              "body_text": "", "body_html": "<a " * 20000})
    except AssertionError:
        quick = "read"
    finally:
        fl.body_text = saved
    check(quick is None, "mail that never says Upwork is answered at once, its body not read at all")


# ------------------------------------------------------------ what goes wrong

def failure_checks() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db = fresh(tmp)
        # ---- half a character, as the workflow's cut by length can leave one
        cut = {"subject": "New job alert \ud83d", "from": sample.UPWORK,
               "date": "Wed, 02 Dec 2026 09:00:00 +0000",
               "body_text": "A job whose alert was cut in two \ud83d <https://www.upwork.com/jobs/~01000000000000c001>\n"
                            "Hourly: $40-$50\nSkills: IVD \ud83d, QMS\n"
                            "Words about the job that run on for a good while, as a snippet does...\n\n"
                            "Another job here https://www.upwork.com/jobs/half-a-character-\ud83d\n"}
        with no_models():
            out = run_inbox(db, cut)
        rows = rows_of(db)
        check(out.get("new") == 2 and "extract_failed" not in out and len(rows) == 2
              and json.loads(rows[0]["freelance_skills"]) == ["IVD", "QMS"]
              and rows[1]["source_url"] == "https://www.upwork.com/jobs/half-a-character-"
              and all("\ud83d" not in str(v) for r in rows for v in r.values()),
              f"an alert with half a character in it, which the workflow's cut by length can leave, is "
              f"kept, and the half is not ({out.get('new')} new)")
        # ---- two alerts that cannot be read, whose subject holds a hash sign
        bare = {"from": sample.UPWORK, "body_text": "Nothing to follow here.\n",
                "subject": "New job alert: C# and IVD work"}
        with no_models():
            run_inbox(db, dict(bare, date="Wed, 02 Dec 2026 09:00:00 +0000"))
            run_inbox(db, dict(bare, date="Thu, 03 Dec 2026 09:00:00 +0000"))
            run_inbox(db, dict(bare, date="Thu, 03 Dec 2026 09:00:00 +0000"))
        unread = rows_of(db, "lane = 'freelance' AND title = 'New job alert: C# and IVD work'")
        check(len(unread) == 2 and sorted(r["seen_count"] for r in unread) == [1, 2],
              "two alerts that cannot be read are two rows whatever their subject line holds, "
              "and the same one run again is the same row")
        # ---- an alert that cannot be kept is counted, then given up on
        saved = fl.ingest
        fl.ingest = lambda *_a, **_k: (_ for _ in ()).throw(ValueError("it cannot be kept"))
        try:
            with no_models():
                tries = [run_inbox(db, sample.SEVERAL) for _ in range(3)]
        finally:
            fl.ingest = saved
        check([t.get("attempts") for t in tries] == [1, 2, 3]
              and [t.get("give_up") for t in tries] == [False, False, True]
              and all(t.get("extract_failed") is True and t.get("new") == 0 for t in tries)
              and count(db, "email_attempts", "attempts = 3") == 1 and len(rows_of(db)) == 4,
              "an alert that cannot be kept is counted as a failed email is, and given up on at the "
              f"third try, so it does not come round for ever ({[t.get('attempts') for t in tries]})")
        with contextlib.closing(ro(db)) as conn:
            note = conn.execute("SELECT note FROM runs ORDER BY id DESC LIMIT 1").fetchone()[0]
        check(note.startswith("upwork mail not kept, attempt 3 (ValueError)"),
              f"and the run's note says so ({note})")
        with no_models():
            kept = run_inbox(db, sample.SEVERAL)
        check("extract_failed" not in kept and kept.get("new") == 3 and count(db, "email_attempts") == 0,
              "keeping it on a later try clears the count")
        # ---- one job that cannot be stored does not cost the others
        second = fresh(tmp, "second.sqlite")
        real_store = fl._store

        def picky(conn, job, *a, **k):
            if "coffee" in str(job.get("title") or ""):
                raise ValueError("this one cannot be stored")
            return real_store(conn, job, *a, **k)

        fl._store = picky
        try:
            with no_models():
                part = run_inbox(second, sample.SEVERAL)
        finally:
            fl._store = real_store
        stored = rows_of(second)
        fault = [r for r in stored if r["freelance_fault"]]
        check(part.get("new") == 3 and "extract_failed" not in part and len(stored) == 3
              and len(fault) == 1 and fault[0]["title"] == sample.SEVERAL["subject"]
              and "could not be stored (ValueError)" in fault[0]["freelance_fault"]
              and part["freelance"]["faults"] == 1,
              "a job that cannot be stored does not cost the alert its other jobs, and is said on a row "
              "under the subject line")
        # ---- a database that is busy is not the email's fault
        fl.ingest = lambda *_a, **_k: (_ for _ in ()).throw(sqlite3.OperationalError("database is locked"))
        try:
            run_inbox(second, sample.FORWARDED)
            stopped = False
        except sqlite3.OperationalError:
            stopped = True
        finally:
            fl.ingest = saved
        check(stopped and count(second, "email_attempts") == 0,
              "a database that is busy stops the run, to be tried again, and is not counted against the email")
        # ---- a row kept with a fault is made good by a later alert that reads in full
        third = fresh(tmp, "third.sqlite")
        link = "https://www.upwork.com/jobs/~01000000000000c009"
        with no_models():
            first = run_inbox(third, {"subject": "Fw: New job alert", "from": sample.UPWORK,
                                      "date": "", "body_text": link + "\n"})
            later = run_inbox(third, {
                "subject": "New job alert", "from": sample.UPWORK, "date": "",
                "body_text": f"Risk management file review for an IVD assay <{link}>\nFixed-price: $800\n"
                             "We need the risk file for our assay reviewed against ISO 14971 before the audit...\n"})
        good = rows_of(third)
        check(first["freelance"]["faults"] == 1 and later.get("duplicates") == 1 and len(good) == 1
              and good[0]["title"] == "Risk management file review for an IVD assay"
              and good[0]["freelance_fault"] is None
              and (good[0]["pay_currency"], good[0]["pay_period"], good[0]["pay_min"]) == ("USD", "fixed", 800.0)
              and str(good[0]["freelance_snippet"]).startswith("We need the risk file"),
              "a job first kept with no title takes its title and its pay from a later alert that reads "
              "in full, and is a fault no more")
        # ---- the pay is taken whole: a row the old path left with an empty currency
        fourth = fresh(tmp, "fourth.sqlite")
        conn = rc.get_db(fourth)
        bare = _stray(conn, "https://www.upwork.com/jobs/~01000000000000c010", "A stray with no pay read",
                      "2026-12-02T10:00:00Z", salary_rate="", pay_currency="", pay_period="")
        conn.commit()
        fl.move_strays(conn, write=True, config=CONFIG)
        conn.close()
        with no_models():
            run_inbox(fourth, {"subject": "New job alert", "from": sample.UPWORK, "date": "",
                               "body_text": "A stray with no pay read <https://www.upwork.com/jobs/~01000000000000c010>\n"
                                            "Hourly: $40.00 - $60.00\n"})
        paid = rows_of(fourth, "id = ?", (bare,))[0]
        check((paid["pay_currency"], paid["pay_period"], paid["pay_min"], paid["pay_max"], paid["salary_rate"])
              == ("USD", "hour", 40.0, 60.0, "Hourly: $40.00 - $60.00")
              and fl.money_words(paid) == "$40 to $60 an hour",
              "a row with no pay figure takes a later alert's pay whole, its currency and period with it "
              f"({fl.money_words(paid)})")
        # ---- a Freelance line missing from the preferences file is said in the run's record
        set_prefs(freelance_keywords=None)
        try:
            with no_models():
                run_inbox(third, sample.MEMBERSHIP)
        finally:
            set_prefs()
        with contextlib.closing(ro(third)) as conn:
            note = conn.execute("SELECT note FROM runs ORDER BY id DESC LIMIT 1").fetchone()[0]
        check(note.endswith("Freelance line missing or unreadable"),
              f"a Freelance line missing from the preferences file is said in the run's note ({note})")
        # ---- mail the recogniser stops on is never sent on to be scored
        real = fl.recognise
        fl.recognise = lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("the recogniser stopped"))
        try:
            with no_models():
                unknown = run_inbox(third, sample.FORWARDED)
        finally:
            fl.recognise = real
        with contextlib.closing(ro(third)) as conn:
            note = conn.execute("SELECT note FROM runs ORDER BY id DESC LIMIT 1").fetchone()[0]
        check(unknown.get("extract_failed") is True and unknown.get("attempts") == 1
              and unknown.get("give_up") is False and unknown.get("new") == 0
              and unknown.get("freelance", {}).get("kind") == "unknown"
              and count(third, "email_attempts") == 1 and len(rows_of(third)) == 1
              and note.startswith("mail the Freelance recogniser stopped on, attempt 1 (RuntimeError)"),
              "mail the recogniser stops on is counted as a failed email, and is not sent on to be "
              f"scored ({note})")
        # ---- the automatic reader's own bookkeeping leaves a row with a lane alone
        conn = rc.get_db(third)
        today = rc.now_iso()
        conn.execute("UPDATE opportunities SET auto_read = 'trying', auto_read_at = '2026-11-01T00:00:00Z'"
                     " WHERE lane = 'freelance'")
        conn.commit()
        settled = {"notes": []}
        auto_read._settle_stale(conn, settled)
        state = tuple(conn.execute("SELECT auto_read, auto_read_note FROM opportunities"
                                   " WHERE lane = 'freelance'").fetchone())
        conn.execute("UPDATE opportunities SET auto_read_at = ? WHERE lane = 'freelance'", (today,))
        conn.commit()
        counted = auto_read.reads_today(conn, today)
        conn.close()
        check(state == ("trying", None) and "settled" not in settled and counted == 0,
              "the automatic reader neither settles nor counts a row with a lane, whatever a move left on it "
              f"({state}, {counted})")


# ------------------------------------------------------------ the two tabs' counts and memory

def tab_checks() -> None:
    head = flp.TABS_HEAD_SCRIPT
    check("back_forward" in head and head.index("back_forward") < head.index("location.replace")
          and "location.replace('/jobs?tab=freelance')" in head,
          "plain /jobs opens the tab last looked at, but not when it was reached with Back or Forward, "
          "so Back from Freelance reaches Roles")
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "tabs.sqlite"
        seed_jobs_sample.seed(db)
        with serving(db) as port:
            _status, page = get(port, "/jobs")
            queue = json.loads(get(port, "/jobs?part=queue")[1])
            board = json.loads(get(port, "/jobs?show=applied&part=board")[1])
        shown = re.search(r'data-tab-count="roles">(\d+)<', page)
        check(bool(shown) and int(shown.group(1)) > 0
              and queue.get("roles") == int(shown.group(1)) == board.get("roles"),
              f"the list and the board each send the open roles with every redraw, the figure on the Roles tab "
              f"({shown.group(1) if shown else None}, {queue.get('roles')}, {board.get('roles')})")
    check("@media (max-width:767.98px){.app[data-tab=\"freelance\"]{grid-template-rows:var(--bar-h) auto 1fr}}"
          in flp.FREELANCE_CSS,
          "on a phone a short list leaves its spare height under the list, and the page head's lines "
          "are not spread apart")
    mark = "[data-tab-count=\"roles\"]"
    check(mark in jp.JOBS_SCRIPT and "j.roles" in jp.JOBS_SCRIPT
          and mark in board_page.BOARD_SCRIPT and "j.roles" in board_page.BOARD_SCRIPT,
          "and each page's script writes it on the tab, so the count follows an action without a reload")


# ------------------------------------------------------------ the reader, on real alerts

REAL_NEEDED = ("one job", "fixed", "hourly", "rate not set", "forwarded", "clipped title", "tags",
               "no tags")
NO_REAL_FIXTURE = (
    "the reader is not checked against a real Upwork alert, because none is on file. Save the alerts "
    "as .eml files, run test/make_upwork_fixture.py on each, read what it wrote, and commit the "
    "scrubbed files in test/fixtures/upwork/. See its README.md")
# What the six say, as the owner read them himself (his follow-up of 2 Dec
# 2026), in the order they were posted: the title, how it pays, the day it was
# posted, the rating, the spend, the country and how many tags it shows.
THE_SIX = (
    ("IVDR & MDSAP Documentation Consultants", ("hour", 10.0, 15.0), "2026-10-27", "4.99", "$28K",
     "United States", 0),
    ("FDA Consultant for 510k Submission", ("hour", 20.0, 87.0), "2026-10-29", "4.99", "$36K", "GBR", 4),
    ("UK Medical Device Regulatory Consultant – Second O...", None, "2026-10-31", "5.0", "$3K", "GBR", 2),
    ("Internal Auditor – ISO 13485 & IVDR (Software as a...", ("hour", 40.0, 100.0), "2026-11-05", "5.0",
     "$4K", "Finland", 1),
    ("FDA 510(k) Regulatory Consultant", None, "2026-11-12", "4.99", "$44K", "United States", 1),
    ("Medical Device Regulatory Consultant – Class II Re...", ("fixed", 1000.0, 1000.0), "2026-11-29",
     "4.73", "$1K", "India", 4),
)
PINNED = "2026-12-02T12:00:00Z"
_FIXTURE_ADDRESS = re.compile(r"[A-Za-z0-9._%+=-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")


def _fixtures() -> list:
    out = []
    for path in sorted(FIXTURES.glob("*.json")) if FIXTURES.is_dir() else []:
        out.append((path.name, json.loads(path.read_text(encoding="utf-8"))))
    return out


def real_fixture_checks() -> None:
    """The reader held to the real alerts, scrubbed: each in its text part, as
    Outlook forwards it and n8n hands it over, and in its HTML part alone."""
    fixtures = _fixtures()
    check(len(fixtures) >= 6, f"real Upwork alerts, scrubbed, are on file ({len(fixtures)}). Where none is: "
          + NO_REAL_FIXTURE)
    covered: set = set()
    for name, fixture in fixtures:
        email, expect, page = fixture["email"], fixture["expect"], fixture.get("html_part") or ""
        whole = json.dumps(fixture, ensure_ascii=False)
        # ---- nothing of the owner's, and nothing that tracks, is in a public file
        addresses = sorted({a for a in _FIXTURE_ADDRESS.findall(whole)
                            if not a.lower().endswith((".example", ".png"))})
        ids = set(re.findall(r"~(0[0-9][0-9a-z]{6,40})", whole))
        tokens = set(re.findall(r"frkscc=([A-Za-z0-9_-]+)", whole))
        uids = set(re.findall(r"email_uid=([0-9]+)", whole))
        pictures = re.findall(r"<img\b[^>]*\bsrc=\"([^\"]+)\"", page)
        check(not addresses, f"{name}: every email address is an invented one ({addresses[:3]})")
        check(bool(ids) and all(re.fullmatch(r"0[0-9]10{12,}[0-9]{3}", i) for i in ids)
              and all(t.startswith("scrubbed") for t in tokens) and all(re.fullmatch(r"10+[0-9]{3}", u) for u in uids),
              f"{name}: its job id and its tracking values are invented ones, of the lengths the real ones had "
              f"({sorted(ids)}, {len(tokens)} values)")
        check(sum(1 for src in pictures if "tracking.scrubbed.example" in src) == 1
              and not any(re.search(r"[A-Za-z0-9_\-=%]{40,}", src) for src in pictures),
              f"{name}: the tracking image's address is an invented one")
        reasons = re.findall(r"You\s+received\s+this\s+email\s+because([^.]{0,200})\.",
                             str(email.get("body_text")) + "\n" + page)
        check(reasons == [" of your alert settings"] * 2,
              f"{name}: the sentence at its foot that says why it was sent says nothing of anyone's "
              f"account, in its text and in its HTML ({reasons})")
        check(fixture.get("confirmed") is True,
              f"{name}: its expected reading has been confirmed against the email "
              "(set \"confirmed\": true once it has)")
        # ---- as n8n hands it over: the text part
        now = fixture.get("now") or PINNED
        check(fl.recognise(email) == expect.get("kind") == "alert" and email.get("body_html") == ""
              and len(email.get("body_text") or "") > 2500,
              f"{name}: its text part is recognised as an alert")
        read = fl.read_alert(email, now)
        got = [{k: job.get(k) for k in want} for job, want in zip(read["jobs"], expect.get("jobs") or [])]
        check(len(read["jobs"]) == len(expect.get("jobs") or []) == 1 and got == expect["jobs"]
              and read["alert_at"] == expect.get("alert_at"),
              f"{name}: the reader gives what the email says ({got[0].get('title') if got else None})")
        # ---- the HTML part alone
        alone = dict(email, body_text="", body_html=page)
        again = fl.read_alert(alone, now)
        keys = make_upwork_fixture.JOB_KEYS
        check(fl.recognise(alone) == "alert" and again["alert_at"] == read["alert_at"]
              and [{k: j.get(k) for k in keys} for j in again["jobs"]]
              == [{k: j.get(k) for k in keys} for j in read["jobs"]],
              f"{name}: its HTML part, read alone, gives the same fields")
        # ---- both parts handed over together, the HTML read first
        both = dict(email, body_html=page)
        check(fl.recognise(both) == "alert" and fl.read_alert(both, now) == read,
              f"{name}: handed over with its HTML part and its text part both, it reads the same")
        job = read["jobs"][0] if read["jobs"] else {}
        check("You received this email" not in str(job.get("snippet")) and "View job" not in str(job.get("snippet"))
              and str(job.get("snippet")).endswith("…") and not str(job.get("snippet")).endswith("more"),
              f"{name}: the description is the alert's own line, as clipped, and not the footer")
        check(not any(tag.startswith("+") for tag in job.get("skills") or []),
              f"{name}: a count of tags not shown is not a tag")
        covered |= set(fixture.get("covers") or [])
    missing = [need for need in REAL_NEEDED if need not in covered]
    check(not missing, "the real alerts on file cover a fixed price, an hourly rate, a rate not set, a "
                       f"clipped title, tags and none, each forwarded by Outlook (missing: {missing})")
    # ---- what the six say, against the owner's own reading of them
    six = fixtures[:6]
    for (name, fixture), (title, pay, posted, rating, spend, country, tags) in zip(six, THE_SIX):
        job = fl.read_alert(fixture["email"], PINNED)["jobs"][0]
        money = ((job.get("pay_period"), job.get("pay_min"), job.get("pay_max")) if pay
                 else job.get("rate_not_set"))
        check(job.get("title") == title and money == (pay or True)
              and fl.read_alert(fixture["email"], PINNED)["alert_at"][:10] == posted
              and job.get("client") == {"payment_verified": True, "rating": rating, "spend": spend,
                                        "country": country}
              and len(job.get("skills") or []) == tags,
              f"{name}: {title}, as the owner read it")
    # ---- the six, on 2 Dec 2026 (owner's follow-up, point 8)
    set_prefs()
    with tempfile.TemporaryDirectory() as tmp:
        db = fresh(tmp)
        conn = rc.get_db(db)
        rc.begin_write(conn)
        with no_models():
            stored = [fl.ingest(conn, fixture["email"], PINNED, CONFIG) for _name, fixture in six]
        conn.commit()
        conn.close()
        rows = rows_of(db)
        prefs = rc.read_freelance_prefs(CONFIG)
        model = fl.build_model(rows, prefs, PINNED)
        check(len(rows) == 6 and all(out["new"] == 1 and not out["faults"] for out in stored)
              and all(fl.keyword_hit(r, prefs["keywords"]) for r in rows),
              "the six are six rows, each read whole, and all six match the keywords")
        closed = model["groups"]["closed"]
        check([r["title"] for r in model["groups"]["new"]] == [THE_SIX[5][0]]
              and len(closed) == 5 and {r["_state"]["why"] for r in closed} == {"expired"}
              and fl.counts(model) == {"new": 1, "applied": 0, "other": 0, "closed": 5},
              "on 2 Dec 2026 number six is New, the other five are in Closed as expired, and nothing "
              f"is under Other alerts ({fl.counts(model)})")
        unset = [r for r in rows if fl.rate_not_set(r)]
        check(sorted(r["title"] for r in unset) == sorted([THE_SIX[2][0], THE_SIX[4][0]])
              and all(fl.money_words(r) == "Rate not set" for r in unset)
              and all(fl.money_of(r, CONFIG) == {"written": "", "about": "", "check": False,
                                                 "text": "Rate not set"} for r in unset),
              "the two whose client set no rate read Rate not set, with no conversion")
        watch = fl.alert_watch(rows, prefs, PINNED)
        check(watch["words"] == "Last Upwork alert 29 Nov" and watch["late"] is False,
              f"and Radar's health says {watch['words']}")
        with serving(db) as port:
            s, listing = get(port, "/jobs?tab=freelance")
            panes = [get(port, f"/jobs/{r['id']}?tab=freelance")[1] for r in rows]
        shown = text(listing) + " " + " ".join(text(pane[pane.index('<section class="role'):pane.index("</main>")])
                                               for pane in panes)
        noughts = re.findall(r"[$£€]\s?0(?:\.0+)?(?![\d.,])", shown)
        check(s == 200 and shown.count("Rate not set") >= 4 and not noughts,
              f"the tab says Rate not set on their rows and their money cards, and shows no nought "
              f"anywhere ({noughts[:3]})")
        check("GBR" in shown and "4.99" in shown and "$36K" in shown and "Reputation Management" in shown
              and "Ashdown Diagnostics" in shown and "You received this email" not in shown,
              "with the rating, the spend, the country as written, the tags and the description of each")


# ------------------------------------------------------------ the fixture helper

HELPER_EML = """From: Jo Example <jo@forwarder-mailbox.test>
To: Radar Inbox <radar-inbox@some-mail.invalid>
Subject: Fw: New job alert: Risk file review for an IVD assay
Date: Wed, 02 Dec 2026 09:30:00 +0000
MIME-Version: 1.0
Content-Type: multipart/alternative; boundary="part"

--part
Content-Type: text/plain; charset="utf-8"

________________________________
From: donotreply=upwork.com@mg.upwork.com <donotreply=upwork.com@mg.upwork.com> on behalf of Upwork Notification <donotreply@upwork.com>
Sent: Tuesday, December 1, 2026 9:12 AM
To: Jo Example <jo@forwarder-mailbox.test>
Subject: New job alert: Risk file review for an IVD assay

Hi Jo,
Posted
Risk file review for an IVD assay<https://www.upwork.com/jobs/~022999999999999999999?link=title&email_uid=2999999999999999999&frkscc=SECRETTOKEN1>
Fixed-price  •  $800.00
Realname Devices needs the risk management file for its assay reviewed against ISO 14971 before the audit and… more<https://www.upwork.com/jobs/~022999999999999999999?link=more&frkscc=SECRETTOKEN2>
Payment verified
[verified]
  •
[stars]
4.9  •  $5K spent  •  GBR
View job details<https://www.upwork.com/jobs/~022999999999999999999?frkscc=SECRETTOKEN3>
You received this email because of something this test made up about the reader. It runs to a second sentence. If you no longer want to get these alerts via email, you can manage your alert preferences<https://www.upwork.com/ab/notifications/?tab=job_alerts>.

--part
Content-Type: text/html; charset="utf-8"

<html><body><div>Hi Jo,</div>
<h4><a href="https://www.upwork.com/jobs/~022999999999999999999?link=title&amp;email_uid=2999999999999999999&amp;frkscc=SECRETTOKEN1">Risk file review for an IVD assay</a></h4>
<img alt="Upwork" src="https://www.upwork.com/s/emails/upwork-white-logo@2x.png">
<img width="1" height="1" alt="" src="http://email.mg.upwork.com/o/eJwSECRETSECRETSECRETSECRETSECRETSECRETSECRETSECRETSECRET">
<span>You received this email because of something this test made up about the reader. It runs to a second sentence. If you no longer
 want to get these alerts via email, you can <a href="https://www.upwork.com/ab/notifications/?tab=job_alerts">
manage your alert preferences</a>.</span>
</body></html>
--part--
"""


def helper_checks() -> None:
    """test/make_upwork_fixture.py, which turns a saved alert into a fixture."""
    helper = make_upwork_fixture
    with tempfile.TemporaryDirectory() as tmp:
        eml = Path(tmp) / "alert.eml"
        eml.write_text(HELPER_EML, encoding="utf-8", newline="\r\n")
        args = [str(eml), "--name", "one-job-fixed", "--seq", "7", "--out", tmp,
                "--scrub", "Jo Example=Alex Rennie", "--scrub", "Jo=Alex",
                "--covers", "one job", "--covers", "fixed", "--covers", "forwarded"]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = helper.main(args + ["--scrub", "Realname Devices=Ashdown Diagnostics"])
        written = Path(tmp) / "one-job-fixed.json"
        fixture = json.loads(written.read_text(encoding="utf-8")) if written.exists() else {}
        body = json.dumps(fixture, ensure_ascii=False)
        check(code == 0 and "STILL IN IT" not in out.getvalue() and fixture.get("confirmed") is False
              and fixture.get("covers") == ["fixed", "forwarded", "one job"]
              and fixture.get("email", {}).get("body_html") == "" and "<h4>" in fixture.get("html_part", ""),
              "it writes a fixture that is not yet confirmed, with what it covers: the email as n8n "
              "hands it over, and the HTML part beside it to be read alone")
        check("Jo Example" not in body and "jo@" not in body.lower() and "forwarder-mailbox" not in body
              and "some-mail" not in body and "Alex Rennie" in body and "Hi Alex," in body
              and "person1@scrubbed.example" in body and "@upwork.com" not in body
              and "donotreply=upwork.example@mg.upwork.example" in body and "donotreply@upwork.example" in body
              and "upwork-white-logo@2x.png" in body,
              "the owner's name and every address are scrubbed, Upwork's own onto a domain that is not "
              "real, and a picture's file name is not taken for an address")
        ids = set(re.findall(r"~([0-9]+)", body))
        check("SECRET" not in body and "22999999999999999999" not in body and "2999999999999999999" not in body
              and ids == {"021000000000000000701"} and body.count("frkscc=scrubbed000") == 4
              and "email_uid=1000000000000000701" in body
              and "http://tracking.scrubbed.example/o/scrubbed" in body and "email.mg.upwork" not in body,
              f"the job id and each tracking value become invented ones of the same length, and the "
              f"tracking image's address an invented one ({sorted(ids)})")
        check("link=title&email_uid=" in body and "?link=more&frkscc=" in body and "Fixed-price  •  $800.00" in body
              and "\\r\\n[stars]\\r\\n4.9  •  $5K spent  •  GBR" in body,
              "the layout and its odd characters are left exactly as they were")
        check("Realname" not in body and "Ashdown Diagnostics needs the risk management file" in body,
              "a company a description names is changed to an invented one when the helper is told")
        # ---- the sentence that says why the alert was sent (owner, 2 Dec)
        check(body.count("You received this email because of your alert settings. If you no longer") == 2
              and "made up about the reader" not in body and "second sentence" not in body
              and "you can manage your alert preferences<https://www.upwork.com/ab/notifications/" in body
              and "reasons for sending: 2" in out.getvalue(),
              "the sentence at an alert's foot that says why it was sent, which says something of the "
              "recipient's account, becomes one that says nothing, in the text and in the HTML, and "
              "the line stays where it was")
        check(sample.FOOTER.startswith("You received this email because of your alert settings. If you no longer")
              and "You received this email because of your alert settings. If you no longer"
              in sample.HTML_ONLY["body_html"]
              and not make_upwork_fixture._REASON_LEFT.search(
                  sample.FORWARDED["body_text"] + sample.SEVERAL["body_text"] + sample.HTML_ONLY["body_html"]),
              "and the invented samples end the same way")
        jobs = fixture.get("expect", {}).get("jobs") or []
        check(fixture.get("expect", {}).get("kind") == "alert" and len(jobs) == 1
              and jobs[0].get("job_id") == "021000000000000000701"
              and jobs[0].get("title") == "Risk file review for an IVD assay"
              and jobs[0].get("pay_min") == 800.0 and jobs[0].get("client", {}).get("country") == "GBR"
              and fixture["expect"].get("alert_at") == "2026-12-01T09:12:00Z",
              "its expected reading is what the reader makes of the scrubbed email, for a person to confirm")
        check("READ THE WHOLE FILE BEFORE COMMITTING IT" in out.getvalue(),
              "and it says the file must be read before it is committed")
        # ---- what it could not scrub it says, and the run fails
        bare = Path(tmp) / "bare.eml"
        bare.write_text(HELPER_EML.replace("Hi Jo,", "Hi Jo, your reference is 022999999999999999999."),
                        encoding="utf-8", newline="\r\n")
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            left = helper.main([str(bare), "--name", "left-over", "--seq", "8", "--out", tmp])
        check(left == 1 and "STILL IN IT" in said.getvalue() and "job id 022999..." in said.getvalue(),
              "a job id that stands outside a link is not its to change, so it says the id is still "
              "in the file and the run fails")
        # ---- a link written out again, a picture fetched some other way (review, 2 Dec)
        secret = "eJwSECRETSECRETSECRETSECRETSECRETSECRETSECRET"
        again = (HELPER_EML
                 .replace("View job details<https://www.upwork.com/jobs/~022999999999999999999?frkscc=SECRETTOKEN3>",
                          "View job details<https://links.another.example/?url=https%3A%2F%2Fwww.upwork.com%2Fjobs"
                          "%2F%7E022999999999999999999%3Ffrkscc%3DSECRETTOKEN3%26email_uid%3D2999999999999999999"
                          "&to=jo%40forwarder-mailbox.test>")
                 .replace('<img alt="Upwork" src=',
                          f'<td background="http://email.mg.upwork.com/b/{secret}BG" '
                          f'style="background:url(http://email.mg.upwork.com/c/{secret}CSS)"></td>'
                          f'<img src=http://email.mg.upwork.com/u/{secret}UNQ alt="">'
                          '<img alt="Upwork" src='))
        wrapped = Path(tmp) / "wrapped.eml"
        wrapped.write_text(again, encoding="utf-8", newline="\r\n")
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            code = helper.main([str(wrapped), "--name", "written-again", "--seq", "9", "--out", tmp,
                                "--scrub", "Jo Example=Alex Rennie", "--scrub", "Jo=Alex",
                                "--scrub", "Realname Devices=Ashdown Diagnostics"])
        body = (Path(tmp) / "written-again.json").read_text(encoding="utf-8")
        check(again != HELPER_EML and code == 0 and "SECRET" not in body and "999999999999" not in body
              and "forwarder-mailbox" not in body and "%7E021000000000000000901" in body
              and "frkscc%3Dscrubbed" in body and "email_uid%3D1000000000000000901" in body
              and "%40scrubbed.example" in body,
              "a job id, a tracking value and an address inside a link that was written out again, "
              "its ~ as %7E and its @ as %40, are changed like any other")
        check("email.mg.upwork" not in body and body.count("tracking.scrubbed.example") == 4,
              "and a tracking picture is found wherever a page fetches one from: a background, a "
              f"url() in its styles, a src with no quotes ({body.count('tracking.scrubbed.example')} of 4)")
        # ---- what only a person can judge is said, and the run fails
        token = "AbCdEfGhIjKlMnOpQrStUvWxYz0123456789AbCdEfGh"
        loose = Path(tmp) / "loose.eml"
        loose.write_text(HELPER_EML.replace("Hi Jo,", f"Hi Jo, your reference is {token}."),
                         encoding="utf-8", newline="\r\n")
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            left = helper.main([str(loose), "--name", "loose", "--seq", "10", "--out", tmp,
                                "--scrub", "Jo Example=Alex Rennie"])
        check(left == 1 and f"a long value AbCdEf... of {len(token)} characters" in said.getvalue()
              and "a greeting that names Jo, which no --scrub replaced" in said.getvalue(),
              "a long value that came through as it was, and a greeting whose name no --scrub "
              "replaced, are each said, and the run fails until a person has dealt with them")
        reworded = Path(tmp) / "reworded.eml"
        reworded.write_text(HELPER_EML.replace("If you no longer want to get these alerts via email, you can",
                                               "To stop these alerts you can"),
                            encoding="utf-8", newline="\r\n")
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            left = helper.main([str(reworded), "--name", "reworded", "--seq", "11", "--out", tmp,
                                "--scrub", "Jo Example=Alex Rennie", "--scrub", "Jo=Alex",
                                "--scrub", "Realname Devices=Ashdown Diagnostics"])
        body = (Path(tmp) / "reworded.json").read_text(encoding="utf-8")
        check(left == 1 and "the sentence that says why the alert was sent" in said.getvalue()
              and "made up about the reader" in body,
              "a reason for sending worded so that the helper did not reach it is said to be still "
              "in the file, and the run fails")


# ------------------------------------------------------------ the inbox

def inbox_checks() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db = fresh(tmp)
        with no_models():
            first = run_inbox(db, sample.FORWARDED)
        rows = rows_of(db)
        row = rows[0] if rows else {}
        check(first.get("new") == 1 and first.get("freelance") == {"kind": "alert", "faults": 0}
              and len(rows) == 1, f"an Upwork alert is stored by the inbox script with no model called ({first})")
        check((row.get("lane"), row.get("source"), row.get("company"), row.get("location"))
              == ("freelance", "upwork-alert", "Client not named", "Remote"),
              "the row is in the lane: source Upwork, Client not named, Remote")
        check(row.get("title") == "IEC 62304 software documentation for a Class II infusion pump"
              and row.get("source_url") == "https://www.upwork.com/jobs/~021000000000000001"
              and row.get("freelance_job_id") == "021000000000000001"
              and row.get("freelance_alert_at") == "2026-11-11T16:05:00Z",
              "with its title, the job's own link for Luke to open, its job id and the date the alert arrived")
        check(row.get("salary_rate") == "Hourly • $60.00 - $90.00"
              and (row.get("pay_currency"), row.get("pay_period"), row.get("pay_min"), row.get("pay_max"))
              == ("USD", "hour", 60.0, 90.0),
              "hourly, the range as written and its currency")
        check(str(row.get("freelance_snippet") or "").endswith("plan and…")
              and json.loads(row.get("freelance_skills") or "[]") == ["IEC 62304", "Medical Device", "ISO 13485"]
              and json.loads(row.get("freelance_client") or "{}")
              == {"payment_verified": True, "rating": "4.9", "spend": "$10K+", "country": "United States"},
              "the snippet as clipped, the skill tags and the client facts shown")
        scored = [c for c in ("tier", "cv_match", "want_match", "combined", "gate_sector", "gate_cv",
                              "gate_location", "gate_rate", "score_basis", "prompt_version", "scored_at",
                              "one_line_why", "rate_band", "day_rate", "engagement_type", "auto_read",
                              "description_text", "company_id", "role_key", "added_at", "applied_at",
                              "read_at", "freelance_fault") if row.get(c) is not None]
        check(not scored, f"nothing is scored, gated, tiered, queued or linked to a company ({scored})")
        check(count(db, "signals") == 0 and count(db, "companies") == 0 and count(db, "score_history") == 0
              and count(db, "email_attempts") == 0,
              "no signal, no company record, no score history and no failed-email count come of it")
        # ---- the same job again: by a second alert, and after a hand forward
        with no_models():
            again = run_inbox(db, sample.FORWARDED)
            direct = {"subject": "New job alert", "from": sample.UPWORK, "date": "2026-11-12T10:00:00.000Z",
                      "body_text": "IEC 62304 software documentation for a Class II infusion pump "
                                   "<https://www.upwork.com/jobs/~021000000000000001?source=other>\n"
                                   "Hourly: $65.00-$95.00\nAnother wording of the same job, sent again a day later...\n"}
            third = run_inbox(db, direct)
        rows = rows_of(db)
        check(again.get("duplicates") == 1 and third.get("duplicates") == 1 and len(rows) == 1
              and rows[0]["seen_count"] == 3,
              "the same job arriving twice more, forwarded again and straight from Upwork, is one row, seen three times")
        check(rows[0]["salary_rate"] == "Hourly • $60.00 - $90.00"
              and str(rows[0]["freelance_snippet"]).startswith("We need an experienced consultant")
              and rows[0]["first_seen"] == row["first_seen"],
              "keyed on the Upwork job id, and what the first alert said is not replaced")
        # ---- several in one email
        with no_models():
            several = run_inbox(db, sample.SEVERAL)
        check(several.get("new") == 3 and len(rows_of(db)) == 4,
              "an email holding three jobs is three rows")
        # ---- an alert that cannot be read is kept, under its subject line
        with no_models():
            bad = run_inbox(db, sample.UNREADABLE)
            bad_again = run_inbox(db, sample.UNREADABLE)
        unread = rows_of(db, "lane = 'freelance' AND freelance_fault IS NOT NULL")
        check(bad.get("new") == 1 and bad.get("freelance", {}).get("faults") == 1 and len(unread) == 1
              and unread[0]["title"] == "New job alert: 3 jobs for you"
              and unread[0]["freelance_fault"] == fl.FAULT_NO_LINK and unread[0]["source_url"] == "",
              "an alert that cannot be read into a title and a link is kept as a row under its subject line, with the fault")
        check(bad_again.get("duplicates") == 1 and len(rows_of(db)) == 5 and rows_of(
            db, "lane = 'freelance' AND freelance_fault IS NOT NULL")[0]["seen_count"] == 2,
              "and the same unread email run again is the same row")
        # ---- a reader that fails outright still keeps the email
        saved = fl.read_alert
        fl.read_alert = lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("boom"))
        try:
            with no_models():
                broke = run_inbox(db, dict(sample.SEVERAL, subject="New job alert: the reader breaks"))
        finally:
            fl.read_alert = saved
        kept = rows_of(db, "title = 'New job alert: the reader breaks'")
        check(broke.get("new") == 1 and len(kept) == 1 and "RuntimeError" in (kept[0]["freelance_fault"] or ""),
              "a reader that stops on an alert keeps it as a row too, never a lost email")
        # ---- other Upwork mail never becomes a role
        before = count(db, "opportunities")
        with no_models():
            digest = run_inbox(db, sample.DIGEST)
            member = run_inbox(db, sample.MEMBERSHIP)
        check(digest.get("processed") == 0 and digest.get("freelance") == {"kind": "other", "faults": 0}
              and member.get("new") == 0 and count(db, "opportunities") == before,
              "other Upwork mail, a digest and a membership notice, stores nothing and reaches no model")
        with contextlib.closing(ro(db)) as conn:
            runs = [dict(r) for r in conn.execute("SELECT * FROM runs ORDER BY id")]
        check(runs and all(r["workflow"] == "inbox" and r["items_in"] == 0 and r["items_new"] == 0
                           and not r["input_tokens"] and not r["output_tokens"] and r["model"] is None
                           for r in runs),
              "each is one inbox run on record with no item counted and no token spent")
        notes = [r["note"] for r in runs]
        check(notes[0] == "upwork alert, 1 new" and "upwork alert, 0 new, 1 seen again" in notes
              and "upwork alert, 1 new, 1 not read" in notes
              and "upwork mail, not a job alert, nothing kept, 1 job link in it: "
                  "Your weekly Upwork digest" in notes
              and any(n.startswith("upwork mail, not a job alert, nothing kept: Your Upwork membership")
                      for n in notes),
              f"and its note says what the mail was and what was kept ({notes[:2]})")
        # ---- mail that is not Upwork's takes the ordinary path
        other = run_inbox(db, sample.OTHER_BOARD)
        check("freelance" not in other and not rows_of(db, "lane = 'freelance' AND source_url LIKE '%reed%'"),
              "a board's alert that is not Upwork's goes down the ordinary path, not into the lane")
        # ---- a role Luke added by hand stays exactly where it is
        conn = rc.get_db(db)
        hand = hand_roles.add_role(conn, {
            "link": "https://www.upwork.com/jobs/Hand-added_~01000000000000c001/", "title": "A role added by hand",
            "advert": "An advert pasted by hand.", "client": "", "location": "Remote", "type": "contract",
            "source": "upwork", "rate_min": "50", "rate_max": "", "currency": "USD", "period": "hour"},
            "2026-11-12T09:00:00Z", CONFIG)
        conn.commit()
        conn.close()
        was = rows_of(db, "id = ?", (hand["id"],))[0]
        same_job = {"subject": "New job alert", "from": sample.UPWORK, "date": "",
                    "body_text": "A role added by hand <https://www.upwork.com/jobs/~01000000000000c001>\nHourly: $50\n"}
        with no_models():
            dup = run_inbox(db, same_job)
        check(dup.get("duplicates") == 1 and dup.get("new") == 0
              and rows_of(db, "id = ?", (hand["id"],))[0] == was
              and not rows_of(db, "lane = 'freelance' AND freelance_job_id = '01000000000000c001'"),
              "an alert for a job Luke already added by hand makes no second row, and his role is untouched")
        conn = rc.get_db(db)
        lane_link = hand_roles.add_role(conn, {
            "link": "https://www.upwork.com/jobs/~021000000000000001", "title": "The alert's job, added by hand",
            "advert": "Pasted.", "client": "", "location": "Remote", "type": "contract", "source": "upwork",
            "rate_min": "", "rate_max": "", "currency": "USD", "period": "hour"}, "2026-11-12T09:30:00Z", CONFIG)
        conn.commit()
        conn.close()
        check(bool(lane_link.get("id")) and not lane_link.get("existing"),
              "and Add a role still takes the link of a job the lane holds, as a role of its own")


# ------------------------------------------------------------ keywords

def keyword_checks() -> None:
    set_prefs()
    with captured_stderr() as err:
        prefs = rc.read_freelance_prefs(CONFIG)
    defaults = {"keywords": list(rc.DEFAULT_FREELANCE_KEYWORDS), "expire_days": 14, "no_alert_days": 21}
    check(prefs == defaults and not err.getvalue(),
          "the template carries the three lines, the starting list, 14 days and 21 days, and warns of nothing")
    check(list(rc.DEFAULT_FREELANCE_KEYWORDS) == [
        "medical device", "medtech", "62304", "13485", "14971", "IVD", "IVDR", "MDR", "FDA", "510(k)",
        "510k", "SaMD", "QMS", "MDSAP", "design controls", "81001"],
          "the starting list is the brief's fourteen, and 510k and MDSAP from the follow-up")
    # ---- whole words only, hyphens and slashes read as spaces (owner's follow-up, 2 Dec)
    check(fl.keyword_hit({"title": "IVDR documentation"}, ["IVD"]) is None
          and fl.keyword_hit({"title": "IVDR documentation"}, ["IVD", "IVDR"]) == "IVDR"
          and fl.keyword_hit({"title": "A hamdrive firmware job"}, ["MDR"]) is None
          and fl.keyword_hit({"title": "An MDR gap assessment"}, ["MDR"]) == "MDR"
          and fl.keyword_hit({"title": "Medical devices"}, ["medical device"]) is None,
          "a keyword is found as whole words only: IVD is not in IVDR, and MDR is not in a longer word")
    check(fl.keyword_hit({"title": "Medical devices"}, ["medical device", "medical devices"]) == "medical devices"
          and fl.keyword_hit({"title": "IEC62304 lifecycle work"}, ["62304"]) is None
          and fl.keyword_hit({"title": "IEC62304 lifecycle work"}, ["62304", "IEC62304"]) == "IEC62304"
          and fl.keyword_hit({"title": "Two IVDs for one analyser"}, ["IVD"]) is None,
          "whole words means just that: a plural, or a number run into its standard's letters, is "
          "another word, and is found once it is on the list")
    check(fl.keyword_hit({"title": "ISO-13485 audit"}, ["13485"]) == "13485"
          and fl.keyword_hit({"title": "QMS/ISO work"}, ["QMS"]) == "QMS"
          and fl.keyword_hit({"title": "medical-device software"}, ["medical device"]) == "medical device"
          and fl.keyword_hit({"title": "Class II – medical device (SaMD)."}, ["SaMD"]) == "SaMD"
          and fl.keyword_hit({"title": "A design/controls role"}, ["design-controls"]) == "design-controls"
          and fl.keyword_hit({"title": "FDA Consultant for 510k Submission"}, ["510(k)", "510k"]) == "510k"
          and fl.keyword_hit({"title": "FDA 510(k) Regulatory Consultant"}, ["510(k)"]) == "510(k)",
          "hyphens and slashes are read as spaces, in the words and in the keyword, and what stands "
          "round a word does not hide it")
    row = {"title": "Regulatory lead", "freelance_snippet": "Our samd product needs a 510(K) plan",
           "freelance_skills": json.dumps(["Design Controls"])}
    check(fl.keyword_hit({"title": "MedTech QA consultant"}, prefs["keywords"]) == "medtech"
          and fl.keyword_hit({"title": "x", "freelance_snippet": "work to ISO 13485"}, prefs["keywords"]) == "13485"
          and fl.keyword_hit({"title": "x", "freelance_skills": json.dumps(["Design Controls"])},
                             prefs["keywords"]) == "design controls"
          and fl.keyword_hit(row, ["510(k)"]) == "510(k)" and fl.keyword_hit(row, ["SaMD"]) == "SaMD",
          "a keyword matches in the title, the snippet or the skill tags, whatever its capitals")
    check(fl.keyword_hit({"title": "Logo designer for a coffee shop"}, prefs["keywords"]) is None
          and fl.keyword_hit(row, []) is None, "and a row that holds none of them is a miss")
    set_prefs(freelance_keywords=None, freelance_expire_days=None, freelance_no_alert_days=None)
    with captured_stderr() as err:
        fallback = rc.read_freelance_prefs(CONFIG)
        rc.read_freelance_prefs(CONFIG)
    said = err.getvalue()
    check(fallback == defaults
          and said.count("WARNING") == 1 and "freelance_keywords" in said
          and "freelance_expire_days" in said and "freelance_no_alert_days" in said
          and rc.freelance_fell_back(),
          "a missing line falls back to the starting list, 14 days and 21 days, with one logged "
          "warning naming all three")
    for bad in ({"freelance_keywords": " , ,"}, {"freelance_expire_days": "0"},
                {"freelance_expire_days": "soon"}, {"freelance_expire_days": "400"},
                {"freelance_no_alert_days": "0"}, {"freelance_no_alert_days": "three weeks"}):
        set_prefs(**bad)
        with captured_stderr() as err:
            got = rc.read_freelance_prefs(CONFIG)
        check(got == defaults and "WARNING" in err.getvalue(),
              f"an empty or unreadable line falls back too ({bad})")
    set_prefs(freelance_keywords="  Logo ,  coffee shop, logo,QMS ", freelance_expire_days="7",
              freelance_no_alert_days="30")
    with captured_stderr() as err:
        custom = rc.read_freelance_prefs(CONFIG)
    check(custom == {"keywords": ["Logo", "coffee shop", "QMS"], "expire_days": 7, "no_alert_days": 30}
          and not err.getvalue(),
          "the lines are read: a comma-separated list, trimmed, a keyword said twice kept once, and two numbers")
    # ---- the scorer is not handed the Freelance lines (owner's follow-up, 2 Dec)
    set_prefs()
    template = TEMPLATE.read_text(encoding="utf-8")
    bare = re.sub(r"\n## Freelance\.\n.*?(?=\n## )", "", template, flags=re.S)
    handed, _source = score_item.load_prefs_text(CONFIG)
    check("## Freelance." in template and "freelance" not in handed.lower() and handed == bare
          and "## Title and keywords." in handed and "day_rate_floor_gbp" in handed,
          "the scorer is handed the preferences file without the Freelance lines, and byte for byte "
          "what it was handed before they were there")
    appended = (bare + "\n## Freelance.\n\nThree lines.\n\nfreelance_keywords: IVD, QMS\n"
                "freelance_expire_days: 14\nfreelance_no_alert_days: 21\n")
    stray = bare.replace("\n## Welcome.", "\nfreelance_keywords: IVD\n\n## Welcome.", 1)
    check(rc.without_freelance(appended) == bare and rc.without_freelance(bare) == bare
          and "freelance" not in rc.without_freelance(stray).lower()
          and rc.read_freelance_prefs(CONFIG) == defaults,
          "wherever the lines sit, at the file's end as the deploy appends them among them, and the "
          "lane still reads them")
    own = bare + ("\n## Freelance and fractional work.\n\nI would take freelance work beside a main role.\n"
                  "\n## Freelance.\n\nNotes of my own on freelance rates, with no line a machine reads.\n")
    check(rc.without_freelance(own) == own
          and rc.without_freelance(own + "\n## Freelance.\n\nfreelance_expire_days: 14\n") == own
          and rc.without_freelance(bare.replace("\n", "\r\n") + "\r\n## Freelance.\r\n\r\nfreelance_keywords: IVD\r\n")
          == bare.replace("\n", "\r\n"),
          "only the lane's own section goes: a section of the owner's own that speaks of freelance "
          "work is what he wants from a role, and the scorer is handed it as ever")
    titled = "# Preferences\n\nA line.\n\n## Freelance.\n\nfreelance_keywords: IVD\n\n# Another title\n\nKept.\n"
    noted = "## Freelance.\n\nfreelance_expire_days: 14\n\n### A note of my own\n\nKept too.\n"
    check(rc.without_freelance(titled) == "# Preferences\n\nA line.\n\n# Another title\n\nKept.\n"
          and rc.without_freelance(noted) == "### A note of my own\n\nKept too.\n",
          "the section ends at the next heading whatever its level, so nothing under a heading of "
          "its own goes with it")
    unended = bare.rstrip("\n")
    check(rc.without_freelance(unended + "\n\n## Freelance.\n\nfreelance_keywords: IVD\n") == unended + "\n",
          "a file that ended with no line end before the section was added comes back with one, "
          "which is the one byte that can differ")
    with captured_stderr():
        block = score_item.build_scorer_system(CONFIG)[0]["text"]
    check("freelance_" not in block and "## Freelance" not in block and "## PREFERENCES." in block,
          "so the block the scorer is sent holds none of them")
    # ---- changing the list re-sorts the rows on file, in code, with no write
    with tempfile.TemporaryDirectory() as tmp:
        db = fresh(tmp)
        set_prefs()
        with no_models():
            run_inbox(db, sample.SEVERAL)
        rows = rows_of(db)
        now = rows[0]["freelance_alert_at"]
        first = fl.build_model(rows, rc.read_freelance_prefs(CONFIG), now)
        set_prefs(freelance_keywords="logo")
        second = fl.build_model(rows, rc.read_freelance_prefs(CONFIG), now)
        titles = lambda m, g: sorted(r["title"][:4] for r in m["groups"][g])  # noqa: E731
        check(titles(first, "new") == ["Desi", "QMS "] and titles(first, "other") == ["Logo"]
              and titles(second, "new") == ["Logo"] and titles(second, "other") == ["Desi", "QMS "]
              and rows_of(db) == rows,
              "a match is New and a miss is Other alerts, nothing is thrown away, and a changed list "
              "re-sorts every row the next time it is read, with nothing written")
    # ---- the line is saved the way a labelled line is
    set_prefs()
    before = PREFS.read_text(encoding="utf-8")
    stored = rc.update_pref_line("freelance_keywords", "IVD,  SaMD , 62304", CONFIG)
    after = PREFS.read_text(encoding="utf-8")
    check(stored == "IVD, SaMD , 62304", "the saved line is returned, its spacing made single")
    check(after.replace("freelance_keywords: " + stored, "X") == re.sub(
        r"^freelance_keywords:.*$", "X", before, flags=re.M)
          and rc.read_freelance_prefs(CONFIG)["keywords"] == ["IVD", "SaMD", "62304"],
          "saving the keywords changes that one line of the preferences file and no other byte")
    set_prefs(freelance_keywords=None)
    bare = re.sub(r"\n## Freelance\.\n.*?(?=\n## )", "\n", PREFS.read_text(encoding="utf-8"), flags=re.S)
    PREFS.write_text(bare, encoding="utf-8", newline="\n")
    rc.update_pref_line("freelance_keywords", "IVD, QMS", CONFIG)
    grown = PREFS.read_text(encoding="utf-8")
    check("## Freelance." not in bare and grown.startswith(bare.rstrip())
          and grown.rstrip().endswith("freelance_keywords: IVD, QMS") and "\n## Freelance.\n" in grown,
          "a file with no such line gets it at its end, under a Freelance heading, the rest as it was")
    check("freelance_keywords" in rc.PREF_EDITABLE and "freelance_keywords" not in rc.SCORING_PREFS,
          "it is a line the dashboard edits one at a time, and saving it re-scores nothing")
    set_prefs()


# ------------------------------------------------------------ the groups and their clocks

def clock_checks() -> None:
    now = "2026-12-02T12:00:00Z"
    moment = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)
    words = list(rc.DEFAULT_FREELANCE_KEYWORDS)

    def row(**cols):
        base = {"id": 1, "lane": "freelance", "title": "IVD design controls", "first_seen": iso(moment)}
        base.update(cols)
        return base

    def ago(days: float) -> str:
        return iso(moment - timedelta(days=days))

    state = fl.state_of(row(first_seen=ago(13.9)), words, now, 14)
    check(state["group"] == "new" and state["hit"] == "IVD",
          "a row that matches a keyword is New until fourteen days have passed with no action")
    state = fl.state_of(row(first_seen=ago(14)), words, now, 14)
    check((state["group"], state["why"], state["at"]) == ("closed", "expired", now),
          "at fourteen days it moves to Closed by itself, marked expired, on the day it expired")
    check(fl.state_of(row(first_seen=ago(8)), words, now, 7)["why"] == "expired"
          and fl.state_of(row(first_seen=ago(6)), words, now, 7)["group"] == "new",
          "the fourteen is the preferences file's number, whatever it says")
    state = fl.state_of(row(title="Logo designer", first_seen=ago(2)), words, now, 14)
    check(state["group"] == "other" and state["hit"] is None,
          "a row that matches none is under Other alerts")
    check(fl.state_of(row(title="Logo designer", first_seen=ago(15)), words, now, 14)["why"] == "expired",
          "and it expires the same way")
    check(fl.state_of(row(first_seen=ago(20), freelance_acted_at=ago(1)), words, now, 14)["group"] == "new",
          "an action starts the fourteen days again")
    check(fl.state_of(row(freelance_fault="x", first_seen=ago(1)), words, now, 14)["group"] == "other",
          "an alert that was not read sits under Other alerts, whatever its subject says")
    # ---- an alert that was not read waits its days from the day Radar took it (review, 2 Dec)
    unread = row(title="New job alert: 3 jobs for you", freelance_fault="x", first_seen=ago(2),
                 freelance_alert_at=ago(40))
    state = fl.state_of(unread, words, now, 14)
    check((state["group"], state["at"]) == ("other", iso(moment + timedelta(days=12))),
          "an old alert that could not be read is not closed as expired the moment it arrives: it "
          f"waits its fourteen days from the day Radar took it ({state['group']}, {state['at']})")
    model = fl.build_model([unread], {"keywords": words, "expire_days": 14}, now)
    check(model["faults"] == 1 and fl.counts(model)["other"] == 1,
          "so Radar's health counts it, and it is there to be seen under Other alerts")
    check(fl.state_of(dict(unread, first_seen=ago(14)), words, now, 14)["why"] == "expired"
          and fl.state_of(dict(unread, freelance_fault=None, title="IVD work"), words, now, 14)["why"] == "expired",
          "it expires fourteen days after that, and an alert that was read counts from its own date as ever")
    # ---- the fourteen days count from the alert's own date (owner's follow-up, 2 Dec)
    old_alert = fl.state_of(row(first_seen=ago(0), freelance_alert_at=ago(30)), words, now, 14)
    check((old_alert["group"], old_alert["why"], old_alert["at"]) == ("closed", "expired", ago(16))
          and fl.state_of(row(first_seen=ago(30), freelance_alert_at=ago(3)), words, now, 14)["group"] == "new",
          "the fourteen days count from the alert's own date, not from the day Radar stored the row: "
          "an old alert forwarded today is as old as it was")
    check(fl.state_of(row(first_seen=ago(0), freelance_alert_at=ago(30), freelance_acted_at=ago(1)),
                      words, now, 14)["group"] == "new"
          and fl.state_of(row(first_seen=ago(60), freelance_alert_at=ago(60), applied_at=ago(5)),
                          words, now, 14)["group"] == "applied",
          "an action on it still starts them again, and the Applied clock is as it was, from the day applied")
    # ---- the health fact: the last alert, by its own date (owner's follow-up, 2 Dec)
    watched = [row(id=1, freelance_alert_at="2026-11-29T17:30:00Z"),
               row(id=2, freelance_alert_at="2026-10-27T23:13:00Z"), row(id=3, lane=None)]
    limits = {"keywords": words, "expire_days": 14, "no_alert_days": 21}
    watch = fl.alert_watch(watched, limits, now)
    check((watch["words"], watch["late"], watch["days"], watch["limit"])
          == ("Last Upwork alert 29 Nov", False, 2, 21),
          f"Radar's health is told the date of the last Upwork alert, as a fact ({watch['words']})")
    check(fl.alert_watch(watched, limits, "2026-12-20T17:29:00Z")["late"] is False
          and fl.alert_watch(watched, limits, "2026-12-20T17:30:00Z")["late"] is True
          and fl.alert_watch(watched, dict(limits, no_alert_days=30), "2026-12-25T00:00:00Z")["late"] is False
          and fl.alert_watch(watched, limits, "2027-01-05T00:00:00Z")["words"] == "Last Upwork alert 29 Nov 2026",
          "it is late once 21 days have passed with none, the 21 being the preferences file's number")
    none_yet = fl.alert_watch([row(id=3, lane=None)], limits, now)
    check((none_yet["words"], none_yet["late"], none_yet["last"]) == ("No Upwork alert yet", False, None),
          "and a lane no alert has reached is not late: nothing has stopped")
    check(fl.quiet_days() == applications.CLOSE_DAYS == 21,
          "the quiet days for an applied row are the applications board's own 21")
    state = fl.state_of(row(first_seen=ago(60), applied_at=ago(20.9)), words, now, 14)
    check(state["group"] == "applied", "an applied row stays Applied while fewer than 21 days have passed")
    state = fl.state_of(row(first_seen=ago(60), applied_at=ago(21)), words, now, 14)
    check((state["group"], state["why"], state["at"]) == ("closed", "no-reply", now),
          "after 21 quiet days it closes by itself as no reply, so the Applied count stays honest")
    check(fl.state_of(row(first_seen=ago(60), applied_at=ago(30), freelance_acted_at=ago(2)),
                      words, now, 14)["group"] == "applied",
          "and an action starts those 21 days again")
    check(fl.state_of(row(acknowledged_at=ago(1)), words, now, 14)["why"] == "acknowledged"
          and fl.state_of(row(applied_at=ago(3), closed_at=ago(1)), words, now, 14)["why"] == "closed",
          "Acknowledge and Close role put a row in Closed, each said as what it was")
    rows = [row(id=1, first_seen=ago(1), freelance_alert_at=ago(3)),
            row(id=2, first_seen=ago(2), freelance_alert_at=ago(1)),
            row(id=3, first_seen=ago(1), freelance_alert_at=ago(2)),
            row(id=4, title="Logo", first_seen=ago(1)), row(id=5, applied_at=ago(1)),
            row(id=6, acknowledged_at=ago(1)), row(id=7, lane=None)]
    model = fl.build_model(rows, {"keywords": words, "expire_days": 14}, now)
    check([r["id"] for r in model["groups"]["new"]] == [2, 3, 1],
          "each group lists the newest alert first")
    check(fl.counts(model) == {"new": 3, "applied": 1, "other": 1, "closed": 1}
          and all(r["id"] != 7 for g in model["groups"].values() for r in g),
          "the counts are of the lane's rows, and a role is in none of them")


# ------------------------------------------------------------ the actions

def action_checks() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "a.sqlite"
        role_ids = seed_jobs_sample.seed(db)
        set_prefs()
        ids = sample.seed(db, now_dt())
        # The sample's own applied roles get their applications first, so that
        # what is counted after is the Freelance rows' doing or nobody's.
        conn = rc.get_db(db)
        applications.sync(conn)
        conn.commit()
        conn.close()
        plain_board = count(db, "applications")
        with serving(db) as port:
            def state(oid):
                r = rows_of(db, "id = ?", (oid,))[0]
                return fl.state_of(r, rc.DEFAULT_FREELANCE_KEYWORDS, rc.now_iso(), 14)["group"], r

            s, _j = post(port, "/apply", {"id": ids["new"]}, write=False)
            check(s == 403 and state(ids["new"])[1]["applied_at"] is None,
                  "the lane's actions are behind the write guard: no header, a 403 and nothing written")
            s, j = post(port, "/apply", {"id": ids["new"]})
            group, r = state(ids["new"])
            today = rc.now_iso()[:10]
            check(s == 200 and j.get("ok") and j.get("freelance") and group == "applied"
                  and str(r["applied_at"])[:10] == today and r["freelance_acted_at"] == r["applied_at"],
                  "Mark applied moves a New row to Applied with today's date")
            s, j = post(port, "/apply", {"id": ids["new"]})
            check(s == 409 and "already marked applied" in j.get("note", ""),
                  "a second Mark applied is refused in words")
            s, j = post(port, "/ack", {"id": ids["new"]})
            check(s == 409 and state(ids["new"])[1]["acknowledged_at"] is None,
                  "an applied row is not acknowledged: Close role closes it")
            s, j = post(port, "/close", {"id": ids["new"]})
            group, r = state(ids["new"])
            check(s == 200 and group == "closed" and r["closed_source"] == "manual" and r["applied_at"],
                  "Close role closes an applied row, which the same route refuses for an applied role")
            s, j = post(port, "/unclose", {"id": ids["new"]})
            check(s == 200 and state(ids["new"])[0] == "applied", "and its undo puts it back in Applied")
            s, j = post(port, "/unapply", {"id": ids["new"]})
            group, r = state(ids["new"])
            check(s == 200 and group == "new" and r["applied_at"] is None,
                  "Mark applied can be undone, and the row is New again")
            s, j = post(port, "/close", {"id": ids["new"]})
            check(s == 409 and state(ids["new"])[1]["closed_at"] is None,
                  "Close role is refused on a row that is not applied")
            s, j = post(port, "/ack", {"id": ids["other"]})
            group, r = state(ids["other"])
            check(s == 200 and group == "closed" and r["acknowledged_at"],
                  "Acknowledge moves a row that is not applied to Closed")
            s, j = post(port, "/unack", {"id": ids["other"]})
            check(s == 200 and state(ids["other"])[0] == "other", "and its undo brings it back")
            check(state(ids["expired"])[0] == "closed", "a row twenty days old with no action is Closed, expired")
            s, j = post(port, "/unclose", {"id": ids["expired"]})
            group, r = state(ids["expired"])
            check(s == 200 and group == "new" and r["freelance_acted_at"] and r["expired_at"] is None,
                  "Reopen starts its fourteen days again, and writes no expiry stamp")
            s, j = post(port, "/unclose", {"id": ids["new"]})
            check(s == 409 and "not closed" in j.get("note", ""), "Reopen on a row that is not closed is refused")
            s, j = post(port, "/dismiss", {"id": ids["new"]})
            check(s == 409 and state(ids["new"])[1]["dismissed_at"] is None,
                  "Dismiss is not an action a Freelance alert takes")
            s, j = post(port, "/read", {"id": ids["new"]})
            check(s == 200 and j.get("stamped") == 0 and state(ids["new"])[1]["read_at"] is None,
                  "and the Roles tab's read stamp writes nothing on one")
            # ---- an applied Freelance row never reaches the board
            post(port, "/apply", {"id": ids["new"]})
            conn = rc.get_db(db)
            made = applications.sync(conn)
            rules = applications.run_rules(conn)
            conn.close()
            check(made == 0 and rules["made"] == 0 and count(db, "applications") == plain_board
                  and count(db, "applications", "opportunity_id IN (SELECT id FROM opportunities"
                                                " WHERE lane IS NOT NULL)") == 0,
                  "an applied Freelance row makes no application: not when it is marked, and not when "
                  "the board's own run looks for roles it has missed")
            s, board = get(port, "/jobs?show=applied")
            check(s == 200 and "QMS consultant to prepare" not in board,
                  "and it is not on the applications board")
            lane_ids = "(" + ",".join(str(i) for i in ids.values()) + ")"
            check(count(db, "role_ratings", f"opportunity_id IN {lane_ids}") == 0
                  and count(db, "tailored_cvs", f"opportunity_id IN {lane_ids}") == 0
                  and count(db, "score_history", f"opportunity_id IN {lane_ids}") == 0,
                  "its actions leave no rating, no tailored CV and no score history")
            # ---- a role's own actions are as they were
            s, j = post(port, "/ack", {"id": role_ids["R1"]})
            check(s == 200 and j.get("acknowledged") is True and "freelance" not in j,
                  "the same routes still act on a role as they did")
            post(port, "/unack", {"id": role_ids["R1"]})
        conn = rc.get_db(db)
        try:
            check(fl.act(conn, role_ids["R1"], "apply")["note"] == fl.NOT_FREELANCE
                  and fl.act(conn, 999999, "apply")["ok"] is False
                  and fl.act(conn, ids["new"], "score")["note"] == fl.NOT_FOR_LANE,
                  "freelance.act refuses a role, a row that is not there and an action that is not the lane's")
        finally:
            conn.rollback()
            conn.close()


# ------------------------------------------------------------ every place that walks the roles

def figures(db: Path) -> dict:
    """Everything a page, the digest or a count says of the roles in a database."""
    conn = ro(db)
    try:
        data = bd.collect(conn, CONFIG)
        jm = jp.build_model(data)
        hm = hp.build_model(conn, data, CONFIG)
        digest = build_digest.collect(conn, CONFIG)

        def ids(items):
            return [x.get("id", json.dumps(x, sort_keys=True, default=str)) if isinstance(x, dict) else x
                    for x in items]
        return {
            "jobs tier totals": jp.tier_totals(jm), "jobs totals": jm["totals"],
            "jobs open total": jm["open_total"], "jobs applied": jm["applied_open"],
            "jobs new": jm["new"], "jobs stamp": jm["stamp"],
            "jobs lists": {k: ids(v) for k, v in jm["all_lists"].items()},
            "jobs unscored": ids(jm["unscored"]), "filtered reasons": jm["filtered_reasons"],
            "location chips": {loc: len(jp.build_model(data, loc=(loc,))["lists"]["open"])
                               for loc in jp.LOCATION_KEYS},
            "home figures": hp.figure_counts(hm), "home groups": hm["counts"],
            "home week": json.dumps(hm["week"], sort_keys=True, default=str),
            "home follow-ups": hm["follow_ups_due"],
            "board totals": hm["bmodel"]["totals"], "board open": hm["bmodel"]["open"],
            "applications": len(data.get("applications") or []),
            "applied roles": ids(data["applied"]), "arrivals": sorted(ids(data["arrivals"])),
            "retired": sorted(ids(data["retired_roles"])), "ungated": ids(data["ungated"]),
            "flow": data["daily_arrivals"], "weekly prospects": data["weekly_prospects"],
            "month prospects": data["month_prospects"], "ageing": sorted(data["ageing_opp_ids"]),
            "market panel": data["rate_metrics"], "deaths by gate": data["deaths_by_gate"],
            "board lights": json.dumps(bd._job_sources(data), sort_keys=True, default=str),
            "digest": {k: (ids(v) if isinstance(v, list) else v) for k, v in digest.items()
                       if k not in ("stats", "last_ts")},
            "cv version counts": cv_screen.version_counts(conn),
            "watchlist roles": watchlist._role_counts(conn),
            "watchlist open roles": watchlist._open_roles(conn),
            "watchlist adverts": watchlist._company_counts(conn),
            "companies": conn.execute("SELECT COUNT(*) FROM companies").fetchone()[0],
            "signals": conn.execute("SELECT COUNT(*) FROM signals").fetchone()[0],
        }
    finally:
        conn.close()


def _stray(conn, url: str, title: str, when: str, **cols) -> int:
    """An ordinary role the inbox made out of an Upwork alert before the lane:
    scored, tiered, queued and tied to a company, as the worst case."""
    company = conn.execute("SELECT id FROM companies ORDER BY id LIMIT 1").fetchone()
    base = {
        "url_hash": rc.url_hash(url), "first_seen": when, "last_seen": when, "source": "email-other",
        "company": "Upwork", "title": title, "location": "Remote", "salary_rate": "$60-$90 an hour",
        "source_url": url, "thread_type": "inbound", "status": "new", "status_changed_at": when,
        "cv_match": 91, "combined": 80, "tier": "top", "gate_sector": 1, "gate_cv": 1,
        "gate_location": 1, "gate_rate": 1, "score_basis": "card", "prompt_version": "0000aaaa",
        "score_model": "claude-sonnet-4-6", "scored_at": when, "cv_version": "cv-old.md",
        "auto_read": "waiting", "company_id": company[0] if company else None,
        "role_key": rc.role_key(title, "Upwork"), "one_line_why": "A strong match."}
    base.update(cols)
    cur = conn.execute(
        f"INSERT INTO opportunities ({', '.join(base)}) VALUES ({', '.join('?' * len(base))})",
        tuple(base.values()))
    return int(cur.lastrowid)


def _extra_roles(conn, when: str) -> None:
    """Two roles no scorer has reached, so the scorer queues are not empty."""
    for n in (1, 2):
        url = f"https://www.linkedin.com/comm/jobs/view/99990{n}"
        conn.execute(
            "INSERT INTO opportunities (url_hash, first_seen, last_seen, source, company, title,"
            " location, source_url, thread_type, status, status_changed_at, role_key, salary_rate)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (rc.url_hash(url), when, when, "linkedin-alert", f"Unscored Co {n}", f"Unscored role {n}",
             "Leeds", url, "inbound", "new", when, rc.role_key(f"Unscored role {n}", f"Unscored Co {n}"),
             "£600 a day"))


def skip_checks() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        plain = Path(tmp) / "plain.sqlite"
        seed_jobs_sample.seed(plain)
        set_prefs()
        when = iso(now_dt() - timedelta(days=3))
        conn = rc.get_db(plain)
        _extra_roles(conn, when)
        applications.sync(conn)
        conn.commit()
        conn.close()
        lane = Path(tmp) / "lane.sqlite"
        shutil.copy(plain, lane)
        # ---- the Freelance rows: one in each state, an alert not read, and a
        # stray moved into the lane that still holds a Top score
        ids = sample.seed(lane, now_dt())
        conn = rc.get_db(lane)
        stray = _stray(conn, "https://www.upwork.com/jobs/~01000000000000d001", "A scored stray", when)
        old = _stray(conn, "https://www.upwork.com/jobs/~01000000000000d002", "An old scored stray",
                     iso(now_dt() - timedelta(days=90)))
        conn.commit()
        moved = fl.move_strays(conn, write=True, config=CONFIG)
        conn.close()
        lane_rows = rows_of(lane)
        lane_ids = [r["id"] for r in lane_rows]
        check(moved["moved"] == 2 and len(lane_rows) == 8
              and {r["id"]: r["tier"] for r in lane_rows}[stray] == "top",
              "the database under test holds eight Freelance rows, two of them moved in with a Top score still on them")

        def unchanged(label: str) -> None:
            check(rows_of(lane) == lane_rows, f"{label}: no Freelance row is touched")

        # ---- the pages, the counts and the digest
        a, b = figures(plain), figures(lane)
        for key in a:
            check(a[key] == b[key], f"with Freelance rows on file, {key} is as it was"
                  + ("" if a[key] == b[key] else f" ({a[key]!r} became {b[key]!r})"))
        with contextlib.closing(ro(lane)) as conn:
            data = bd.collect(conn, CONFIG)
            seen = {o["id"] for key in ("opportunities", "acknowledged", "applied", "arrivals",
                                        "retired_roles", "ungated") for o in data[key]}
            seen |= {o["id"] for tier in data["tiers"].values() for o in tier}
            check(not seen & set(lane_ids) and sorted(o["id"] for o in data["freelance"]) == sorted(lane_ids),
                  "the pages' one read keeps the Freelance rows in a list of their own and in no other")
        # ---- the scorer and its re-score passes
        picked: dict = {}
        real_rows = rescore._rescore_rows

        def capture(_conn, _config, _usage, rows, *a, **k):
            picked["ids"] = [r["id"] for r in rows]
            return 0, 0
        rescore._rescore_rows = capture
        try:
            queues = {}
            for name, path in (("plain", plain), ("lane", lane)):
                conn = rc.get_db(path)
                try:
                    rescore.rescore_opportunities(conn, CONFIG, {})
                    unscored = list(picked["ids"])
                    rescore.rescore_stale_cv(conn, CONFIG, {}, 500)
                    stale = list(picked["ids"])
                    backlog = [r["id"] for r in rescore.regate_backlog(
                        conn, CONFIG, {}, 500, dry_run=True)["would_examine"]]
                    affected = {scope: rescore.affected(conn, CONFIG, scope)["ids"]
                                for scope in rescore.AFFECTED_SCOPES}
                    queues[name] = (unscored, stale, backlog, affected)
                finally:
                    conn.close()
        finally:
            rescore._rescore_rows = real_rows
        check(len(queues["plain"][0]) == 2 and queues["plain"][0] == queues["lane"][0],
              f"the scorer's queue of unscored roles is the same two roles ({queues['lane'][0]})")
        check(queues["plain"][1] == queues["lane"][1] and stray not in queues["lane"][1],
              "the stale-CV re-score picks the same roles, and not the moved row scored on an old CV")
        check(queues["plain"][2] == queues["lane"][2], "the regate backlog is the same")
        check(queues["plain"][3] == queues["lane"][3] and stray not in queues["lane"][3]["open"],
              "Rescore affected reaches the same roles under both scopes")
        unchanged("the re-score selections")
        # ---- the pay backfill, the fast model's own pass
        outs = {}
        for name, path in (("plain", plain), ("lane", lane)):
            copy = Path(tmp) / f"pay-{name}.sqlite"
            shutil.copy(path, copy)
            import backfill_pay
            out = io.StringIO()
            with contextlib.redirect_stdout(out), captured_stderr():
                backfill_pay.main(["--db", str(copy), "--cap", "500"])
            outs[name] = json.loads(out.getvalue().strip().splitlines()[-1])
            if name == "lane":
                check(rows_of(copy) == lane_rows, "the pay backfill: no Freelance row is sent to the model or written")
        check(outs["plain"] == outs["lane"] and outs["lane"]["examined"] >= 2,
              f"the pay backfill examines the same roles ({outs['lane']})")
        # ---- the engagement backfill
        res = {}
        for name, path in (("plain", plain), ("lane", lane)):
            copy = Path(tmp) / f"eng-{name}.sqlite"
            shutil.copy(path, copy)
            conn = rc.get_db(copy)
            res[name] = engagement.backfill(conn, write=True)
            conn.close()
            if name == "lane":
                check(rows_of(copy) == lane_rows, "the engagement backfill: no Freelance row is read or written")
        check(res["plain"]["examined"] == res["lane"]["examined"] >= 2,
              "the engagement backfill examines the same roles")
        # ---- the re-sort and read-first
        floors = rc.read_rate_floors(CONFIG)
        marks = rc.read_score_thresholds(CONFIG)
        res = {}
        for name, path in (("plain", plain), ("lane", lane)):
            copy = Path(tmp) / f"regate-{name}.sqlite"
            shutil.copy(path, copy)
            conn = rc.get_db(copy)
            dry = regate_rates.regate(conn, CONFIG, floors, write=False, thresholds=marks)
            plan = read_first.plan(conn, CONFIG, floors, marks)
            wrote = regate_rates.regate(conn, CONFIG, floors, write=True, thresholds=marks)
            conn.close()
            res[name] = ({k: v for k, v in dry.items() if k != "sample"}, plan,
                         {k: wrote[k] for k in ("open_rows", "rows_changed", "tier_moves")})
            if name == "lane":
                check(rows_of(copy) == lane_rows, "the re-sort, written: no Freelance row is judged or moved")
        check(res["plain"][0] == res["lane"][0] and res["plain"][2] == res["lane"][2],
              f"the re-sort judges the same {res['lane'][0]['open_rows']} roles and moves the same ones")
        check(res["plain"][1] == res["lane"][1], "read-first's plan, what it would reset and read, is the same")
        # ---- the automatic full-description fetch
        with contextlib.closing(ro(lane)) as conn, contextlib.closing(ro(plain)) as base:
            waiting = [r["id"] for r in auto_read.waiting_rows(conn)]
            check(waiting == [r["id"] for r in auto_read.waiting_rows(base)] and stray not in waiting,
                  "the automatic read's queue is the same, and the moved row left waiting is not in it")
            check(auto_read.listed_rows(conn, lane_ids) == [],
                  "nor is any Freelance row taken from a list handed to the reader")
        conn = rc.get_db(lane)
        claimed = auto_read._claim(conn, stray)
        conn.close()
        check(claimed is False, "and the reader cannot claim one")
        unchanged("the automatic read")
        # ---- Prepare application, by the button or by the reader
        with no_models():
            done = prepare_application.prepare(ids["new"], lane, CONFIG)
            done2 = prepare_application.prepare(stray, lane, CONFIG)
        check(done.get("outcome") == "freelance" and done2.get("outcome") == "freelance"
              and not done.get("scored"),
              "Prepare application fetches nothing and scores nothing for a Freelance row")
        unchanged("Prepare application")
        # ---- the advert checker and its expiry pass
        future = iso(now_dt() + timedelta(days=200))
        exp_lane, exp_plain = Path(tmp) / "exp-lane.sqlite", Path(tmp) / "exp-plain.sqlite"
        shutil.copy(lane, exp_lane)
        shutil.copy(plain, exp_plain)
        with no_models():
            conn = rc.get_db(exp_lane)
            base = rc.get_db(exp_plain)
            try:
                due = [r["id"] for r in check_jobs.due_candidates(conn, future)]
                check(due == [r["id"] for r in check_jobs.due_candidates(base, future)]
                      and not set(due) & set(lane_ids),
                      "the advert checker's due list is the same, with no Freelance row in it")
                spot = check_jobs.run_checks(conn, only_id=ids["new"], write=True)
                check(spot["checked"] == 0 and any("a Freelance alert, left alone" in n for n in spot["notes"]),
                      "a spot check of a Freelance row fetches nothing and says so")
                expired = check_jobs.expire_stale(conn, write=True, now=future)
                base_expired = check_jobs.expire_stale(base, write=True, now=future)
                check(expired["expired"] == base_expired["expired"] > 0,
                      f"the forty-five day expiry retires the same {expired['expired']} roles")
            finally:
                conn.close()
                base.close()
        check(all(r["expired_at"] is None for r in rows_of(exp_lane)) and rows_of(exp_lane) == lane_rows
              and count(exp_lane, "opportunities", "expired_at IS NOT NULL")
              == count(exp_plain, "opportunities", "expired_at IS NOT NULL") > 0,
              "and it stamps no Freelance row, the one ninety days old among them")
        # ---- the board, the touch log and the new-arrivals notice
        conn = rc.get_db(lane)
        made = applications.sync(conn)
        conn.commit()
        conn.close()
        check(made == 0, "the board's sync makes no application for the applied Freelance row")
        touched = Path(tmp) / "touch-lane.sqlite"
        shutil.copy(lane, touched)
        with contextlib.redirect_stdout(io.StringIO()), captured_stderr():
            touch.main(["--db", str(touched), "mark", "Client not named", "--as", "actioned"])
            touch.main(["--db", str(touched), "mark", "--opportunity", str(ids["new"]), "--as", "actioned"])
        check(rows_of(touched) == lane_rows,
              "touch.py mark reaches no Freelance row, by its client's words or by its id")
        saved = serve_dashboard.ARGS
        try:
            serve_dashboard.ARGS = argparse.Namespace(db=str(plain))
            base_new = serve_dashboard.jobs_new_since(0)
            serve_dashboard.ARGS = argparse.Namespace(db=str(lane))
            lane_new = serve_dashboard.jobs_new_since(0)
        finally:
            serve_dashboard.ARGS = saved
        check(base_new == lane_new, f"the Jobs page's notice of new roles counts the same ({lane_new})")
        # ---- the inbox itself: no push, no company, no signal
        unchanged("after every pass above")
        fed = Path(tmp) / "inbox-lane.sqlite"
        shutil.copy(lane, fed)
        with no_models():
            more = run_inbox(fed, dict(sample.SEVERAL, body_text=sample.SEVERAL["body_text"].replace("a00", "e00")))
        b2 = figures(fed)
        check(more.get("new") == 3, "three more alerts are stored by the inbox")
        check(b2["signals"] == a["signals"] and b2["companies"] == a["companies"]
              and b2["digest"] == a["digest"] and b2["home figures"] == a["home figures"]
              and b2["jobs tier totals"] == a["jobs tier totals"],
              "three more alerts through the inbox raise no signal to push, make no company record, "
              "add no digest line and move no figure")


# ------------------------------------------------------------ the pages

def _tiles(html: str) -> list:
    return re.findall(r'id="figure-(\w+)"', html)


def page_checks() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "p.sqlite"
        role_ids = seed_jobs_sample.seed(db)
        set_prefs()
        ids = sample.seed(db, now_dt())
        with contextlib.closing(ro(db)) as conn:
            data = bd.collect(conn, CONFIG)
        model = flp.build_model(data)
        counts = fl.counts(model)
        roles_total = sum(jp.tier_totals(jp.build_model(data)).values())
        with serving(db) as port:
            # ---- the two tabs
            s, roles = get(port, "/jobs")
            tabs = re.search(r'<nav class="jobs-tabs".*?</nav>', roles, re.S)
            check(s == 200 and tabs is not None and 'data-tab="roles"' in roles
                  and '<div class="ph-title">' in roles
                  and roles.index('<h1>Jobs</h1>') < roles.index('<nav class="jobs-tabs"') < roles.index('<div class="ph-tools">'),
                  "Jobs has its tabs under the title")
            tab_text = text(tabs.group(0)) if tabs else ""
            check(tab_text == f"Roles , {roles_total} Freelance , {counts['new']}"
                  and re.search(r'<a href="/jobs" data-tab="roles" aria-current="page">', tabs.group(0))
                  and '<a href="/jobs?tab=freelance" data-tab="freelance">' in tabs.group(0),
                  f"Roles and Freelance, each with its count, Roles the one shown by default ({tab_text})")
            check(flp.TABS_HEAD_SCRIPT in roles and "sessionStorage" in flp.TABS_SCRIPT
                  and "location.pathname==='/jobs'&&!location.search&&!location.hash" in flp.TABS_HEAD_SCRIPT
                  and flp.TABS_SCRIPT in roles,
                  "the tab last chosen is remembered for the session, and only /jobs with nothing after it follows it")
            s, board = get(port, "/jobs?show=applied")
            check(s == 200 and '<nav class="jobs-tabs"' in board and 'data-tab="roles"' in board,
                  "the applications board, a view of Roles, carries the tabs too")
            # ---- the Freelance tab
            s, page = get(port, "/jobs?tab=freelance")
            check(s == 200 and 'data-tab="freelance"' in page and "Freelance, Jobs, MedTech Radar" in page
                  and re.search(r'<a href="/jobs\?tab=freelance" data-tab="freelance" aria-current="page">', page),
                  "the Freelance tab is the Jobs page with Freelance marked")
            groups = re.findall(r'<section class="group" aria-labelledby="group-fl-(\w+)" data-tier="fl-\w+">'
                                r'<div class="group-head"><h2 class="group-title" id="group-fl-\w+">'
                                r'<span class="tier-pill (t-\w+)">([^<]+)</span>.*?'
                                r'<span class="group-count" data-count="\w+">(\d+)</span></h2>'
                                r'<button type="button" class="fold" aria-expanded="(true|false)"', page, re.S)
            check([(g[0], g[2]) for g in groups] == [("new", "New"), ("applied", "Applied"),
                                                    ("other", "Other alerts"), ("closed", "Closed")],
                  "four groups, New, Applied, Other alerts and Closed, on the tiers' band with a pill")
            check([g[4] for g in groups] == ["true", "true", "false", "false"]
                  and re.search(r'id="group-fl-other-rows" hidden', page)
                  and re.search(r'id="group-fl-closed-rows" hidden', page)
                  and not re.search(r'id="group-fl-new-rows" hidden', page),
                  "each with a chevron: New and Applied open, Other alerts and Closed closed")
            check({g[0]: int(g[3]) for g in groups} == counts
                  and counts == {"new": 1, "applied": 1, "other": 2, "closed": 2},
                  f"and each with its count ({counts})")
            check([g[1] for g in groups] == ["t-top", "t-question", "t-reading", "t-reading"],
                  "the pills are the tiers' own three looks, all in the Jobs purple or grey")
            row = re.search(rf'<div class="row row-queue[^"]*" data-id="{ids["applied"]}".*?</div>', page, re.S)
            row_html = row.group(0) if row else ""
            bits = re.findall(r'<span class="r-bit">(.*?)</span>(?=<span class="visually-hidden">|</span>)', row_html)
            check(text(row_html).startswith("Design controls lead for an IVD analyser")
                  and [text(b) for b in bits] == ["$70 to $95 an hour", "Ireland", "$50K+ spent"],
                  f"a row is its title, then the money, the client's country and spend ({[text(b) for b in bits]})")
            check('<span class="tag tag-neutral">Upwork</span>' in row_html
                  and ".r-bit ~ .r-bit::before" in jp.ROW_CSS,
                  "split by the row's drawn rule, with an Upwork tag on the row")
            fixed = re.search(rf'data-id="{ids["new"]}".*?</div>', page, re.S).group(0)
            check("$1,000 fixed" in text(fixed), "a fixed price reads like $1,000 fixed")
            shown = text(page[page.index('<main'):page.index('</main>')])
            check(not re.search(r"[·•●▪✓✔]|&middot;|&bull;", page[page.index("<body"):])
                  and not re.search(r"[\U0001F300-\U0001FAFF☀-➿]", shown),
                  "no middle dot, no tick and no emoji anywhere on the tab")
            unread = re.search(rf'data-id="{ids["unread"]}".*?</div>', page, re.S).group(0)
            check("New job alert: 3 jobs for you" in unread and "Not read" in unread,
                  "an alert that was not read is listed under its subject line and says Not read")
            closed = re.search(rf'data-id="{ids["expired"]}".*?</div>', page, re.S).group(0)
            check(re.search(r"Expired \d+ \w+", text(closed)) is not None,
                  "a row closed by its fourteen days says Expired and the day")
            # ---- the pane
            s, pane = get(port, f"/jobs/{ids['new']}?tab=freelance")
            body = pane[pane.index('<section class="role'):pane.index("</main>")]
            words = text(body)
            heads = re.findall(r'<h3 class="sec-title" id="[\w-]+">([^<]+)</h3>', body)
            check(s == 200 and heads == ["Money", "Client", "From the alert"]
                  and 'class="detail-head g-jobs glow-head"' in body and 'class="pcard g-jobs glow-faint' in body,
                  f"the pane reuses the role pane's layout with fewer cards: {heads}")
            for gone in ("gate-tiles", "score-heading", "Reasons", "Prepare application", "Fetch and score",
                         "Your rating", "rate-box", "data-prepare", "Dismiss"):
                check(gone not in body, f"no {gone} on the pane")
            check('href="https://www.upwork.com/jobs/~01000000000000a002" target="_blank" '
                  'rel="noopener noreferrer"' in body and "Open the advert on Upwork" in words,
                  "Open the advert on Upwork opens the stored link in a new tab")
            check(re.findall(r'data-act="(\w+)"', body) == ["apply", "ack"]
                  and "Mark applied" in words and "Acknowledge" in words,
                  "a New row offers Mark applied and Acknowledge")
            check("Client not named" in words and "Payment Not verified" in words and "Spend $400" in words
                  and "Country Germany" in words,
                  "the client card says Client not named and the facts the alert showed")
            check("Looking for a QMS consultant to prepare us for our stage one audit. We make a wearable and…" in words
                  and "You received this email" not in words and re.search(r"From the alert Posted \d", words),
                  "From the alert holds the description as clipped, with the day the alert was posted")
            s, applied = get(port, f"/jobs/{ids['applied']}?tab=freelance")
            abody = applied[applied.index('<section class="role'):applied.index("</main>")]
            check(re.findall(r'data-act="(\w+)"', abody) == ["close", "unapply"]
                  and "Close role" in text(abody) and "Undo applied" in text(abody)
                  and re.search(r"Applied \d+ \w+", text(abody)),
                  "an Applied row offers Close role and the undo, and says the day applied")
            check('class="fl-skills"' in abody and all(
                f'<li class="tag tag-neutral">{s_}</li>' in abody for s_ in ("Design Controls", "IVD", "Risk Management")),
                  "and the skill tags the alert showed")
            s, closed_pane = get(port, f"/jobs/{ids['closed']}?tab=freelance")
            cbody = closed_pane[closed_pane.index('<section class="role'):closed_pane.index("</main>")]
            check(re.findall(r'data-act="(\w+)"', cbody) == ["unack"] and "Reopen" in text(cbody),
                  "a Closed row offers Reopen")
            s, fault = get(port, f"/jobs/{ids['unread']}?tab=freelance")
            fbody = fault[fault.index('<section class="role'):fault.index("</main>")]
            check(fl.FAULT_NO_LINK in text(fbody) and "Open the advert on Upwork" not in text(fbody),
                  "an alert that was not read says what was missing, and offers no link it does not have")
            # ---- the money card
            money = re.search(r'<section class="psec" aria-labelledby="fl-money-heading">.*?</section>',
                              abody, re.S).group(0)
            check("$70 to $95 an hour." in text(money) and "Check the rate" in text(money)
                  and 'href="/settings#scoring-h"' in money,
                  "with no dollar rate set the money card says Check the rate, with its Settings link")
            set_prefs(usd_to_gbp="0.753")
            _s, applied = get(port, f"/jobs/{ids['applied']}?tab=freelance")
            _s, fixed_pane = get(port, f"/jobs/{ids['new']}?tab=freelance")
            _s, pounds = get(port, f"/jobs/{ids['expired']}?tab=freelance")

            def card(html):
                return text(re.search(r'<section class="psec" aria-labelledby="fl-money-heading">.*?</section>',
                                      html, re.S).group(0))
            check(card(fixed_pane) == "Money $1,000 fixed. About £640 after Upwork's 15%.",
                  f"a fixed price: the amount as written, then what is left in pounds after Upwork's fee ({card(fixed_pane)})")
            check(card(applied) == "Money $70 to $95 an hour. About £360 to £485 a day after Upwork's 15%.",
                  f"an hourly rate also gets the day figure, to the nearest £5 ({card(applied)})")
            check(card(pounds) == "Money £4,000 fixed. About £3,400 after Upwork's 15%.",
                  f"pounds need no exchange rate ({card(pounds)})")
            set_prefs(usd_to_gbp="0.753", upwork_fee_percent="10")
            _s, fixed_pane = get(port, f"/jobs/{ids['new']}?tab=freelance")
            check(card(fixed_pane) == "Money $1,000 fixed. About £680 after Upwork's 10%.",
                  "the fee is the Settings figure")
            check(not re.search(r"\b(floor|pass|passes|fail|fails)\b", " ".join(
                card(p) for p in (fixed_pane, applied, pounds)), re.I),
                  "and the money card says nothing of a pass, a fail or a floor")
            set_prefs()
            # ---- the fragments, and addresses that name no alert
            s, frag = get(port, f"/jobs/{ids['new']}?tab=freelance&part=role")
            j = json.loads(frag)
            check(s == 200 and j["id"] == ids["new"] and j["group"] == "new"
                  and j["url"] == f"/jobs/{ids['new']}?tab=freelance" and 'id="role-title"' in j["html"],
                  "the pane is also a JSON fragment for the page script")
            s, frag = get(port, f"/jobs?tab=freelance&part=queue&current={ids['new']}")
            j = json.loads(frag)
            check(s == 200 and j["counts"] == counts and j["tab"] == counts["new"]
                  and 'class="row row-queue is-current"' in j["html"],
                  "and so is the list, with the counts")
            s1, _ = get(port, "/jobs/999999?tab=freelance")
            s2, _ = get(port, f"/jobs/{role_ids['T1']}?tab=freelance")
            s3, lone = get(port, f"/jobs/{ids['new']}")
            s4, _ = get(port, f"/prepare/{ids['new']}")
            check((s1, s2) == (404, 404) and s3 == 200 and 'data-tab="freelance"' in lone and s4 == 404,
                  "an address that names no alert is a 404, an alert's bare address opens it on its tab, "
                  "and it has no Prepare application page")
            s, j = post(port, "/prepare", {"id": ids["new"]})
            s2, j2 = post(port, "/rate", {"id": ids["new"], "verdict": "up", "shown": "x"})
            s3, j3 = post(port, "/jobs/edit-role", {"id": ids["new"], "client": "x"})
            s4, j4 = post(port, "/prepare/cv/open", {"id": ids["new"]})
            check(all(not x.get("ok") for x in (j, j2, j3, j4)) and rows_of(db, "id = ?", (ids["new"],))[0]["tier"] is None,
                  "Prepare application, Your rating, Edit and the tailored CV all refuse a Freelance row")
            # ---- phone width, type sizes and the colour
            css = flp.TABS_CSS + flp.FREELANCE_CSS
            check('.app[data-view="role"] .queue{display:none}' in jp.JOBS_CSS
                  and '.app[data-view="list"] .role{display:none}' in jp.JOBS_CSS
                  and 'data-view="list"' in page and 'data-view="role"' in pane and "Back to Freelance" in pane
                  and "(max-width:767.98px),(pointer:coarse){.jobs-tabs a{min-height:44px}}" in css
                  and ".jobs-tabs{display:flex;flex-basis:100%;flex-wrap:wrap" in css,
                  "at phone width the list and the pane are separate screens, as Roles has them, the pane has "
                  "its way back, and the tabs wrap under the title with 44px targets")
            sizes = [int(n) for n in re.findall(r"font-size:(\d+)px", css + flp.FREELANCE_SCRIPT)]
            sizes += [int(n) for n in re.findall(r"font:(?:\d+ )?(\d+)px/", css)]
            home_css = hp.HOME_CSS[hp.HOME_CSS.index(".ht-fig-pair{"):hp.HOME_CSS.index("@container app (max-width:599.98px)")]
            sizes += [int(n) for n in re.findall(r"font-size:(\d+)px", home_css)]
            check(sizes and min(sizes) >= 13, f"nothing the lane adds is under 13px ({sorted(set(sizes))})")
            check(".fl-money{max-width:80ch;font-size:15px" in css and ".advert-text{max-width:66ch;font-size:15px" in jp.JOBS_CSS,
                  "and its running text is 14px or more")
            chips = re.findall(r'<span class="gchip (g-\w+)"', page + pane)
            check(chips and set(chips) == {"g-jobs"}
                  and '.app[data-tab="freelance"] .fold svg,.app[data-tab="freelance"] .open-advert svg' in css
                  and "color:var(--group-jobs)" in css and "--group-jobs:#a79cf0" in pane,
                  "every icon on the tab takes the Jobs purple, #a79cf0")
            check("border-left" not in css and "key" not in text(page).lower().split(),
                  "no bar on the left edge of anything, and no key hint")
            # ---- Home's tile
            s, home = get(port, "/")
            tile = re.search(r'<a class="ht-figlink ht-fig2 glow-tile g-jobs[^"]*" id="figure-freelance" '
                             r'href="/jobs\?tab=freelance" data-group="freelance">(.*?)</a>', home, re.S)
            check(s == 200 and tile is not None, "Home has a Freelance tile in the Jobs purple that links to the Freelance tab")
            pair = re.findall(r'<span class="ht-fignum">(\d+)</span><span class="ht-figpart">(\w+)</span>',
                              tile.group(1) if tile else "")
            check(pair == [(str(counts["new"]), "New"), (str(counts["applied"]), "Applied")]
                  and text(tile.group(1)).endswith("Freelance"),
                  f"with two figures, New and Applied, the tab's own counts ({pair})")
            check(_tiles(home) == ["urgent", "top", "question", "freelance", "threads", "apps"]
                  and 'class="ht-figs ht-figs-6"' in home,
                  "it sits after the Jobs group's two tiles, and the other five are where they were")
            with contextlib.closing(ro(db)) as conn:
                hm = hp.build_model(conn, bd.collect(conn, CONFIG), CONFIG)
            source = (REPO_ROOT / "scripts" / "home_page.py").read_text(encoding="utf-8")
            page_source = (REPO_ROOT / "scripts" / "freelance_page.py").read_text(encoding="utf-8")
            check(hp.freelance_counts(hm) == {"new": counts["new"], "applied": counts["applied"]}
                  and "freelance.counts(fmodel)" in source and page_source.count("fl.counts(model)") >= 3,
                  "the tile and the tab's bands read one function, freelance.counts, so they cannot disagree")
            # ---- Radar's health
            s, health = get(port, "/radar")
            check(s == 200 and "1 Upwork alert Radar could not read" in text(health)
                  and '<a href="/jobs?tab=freelance">Freelance tab</a>' in health,
                  "an alert that could not be read shows as a fault on Radar's health")
            last = fl.alert_watch(rows_of(db))["words"]
            s, home_page = get(port, "/")
            check(last.startswith("Last Upwork alert ") and f'<span class="dot dot-green" title="arriving"></span>{last}</li>' in health
                  and last in text(home_page),
                  f"Radar's health says when the last Upwork alert came, as a fact, with its light ({last})")
            post(port, "/ack", {"id": ids["unread"]})
            s, health = get(port, "/radar")
            check("Radar could not read" not in text(health), "until the row is dealt with")
            # ---- Settings
            s, settings = get(port, "/settings")
            card_html = settings[settings.index('aria-labelledby="scoring-h"'):settings.index('aria-labelledby="place-h"')]
            group = card_html[card_html.index("</form>"):]
            chips = re.findall(r'<li class="chip-v">([^<]+)</li>', group)
            import html as _html
            check(s == 200 and '<h3 class="tk-l" id="tk-freelance_keywords">Freelance keywords</h3>' in group
                  and [_html.unescape(c) for c in chips] == list(rc.DEFAULT_FREELANCE_KEYWORDS),
                  "Settings has Freelance keywords as a further group of the Scoring card, as chips")
            check('data-chips-edit="freelance_keywords"' in group
                  and 'id="pref-freelance_keywords"' in group and "freelance_keywords: {" in settings_page.CHIPS_JS,
                  "edited in the chips editor Settings already has")
            s, j = post(port, "/profile/setting", {"key": "freelance_keywords", "value": "logo, coffee"})
            _s, frag = get(port, "/jobs?tab=freelance&part=queue")
            check(s == 200 and j.get("value") == "logo, coffee" and json.loads(frag)["counts"]["new"] == 1
                  and "Logo designer for a coffee shop" in re.search(
                      r'id="group-fl-new-rows".*?</section>', json.loads(frag)["html"], re.S).group(0),
                  "saving a new list there re-sorts the rows on file")
            set_prefs()


# ------------------------------------------------------------ the one-off move

def move_checks() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "m.sqlite"
        seed_jobs_sample.seed(db)
        when = "2026-12-02T10:00:00Z"
        conn = rc.get_db(db)
        a = _stray(conn, "https://www.upwork.com/jobs/~01000000000000f001?frkscc=aBcDeFgHiJkL", "A direct stray",
                   when, location="United States")
        b = _stray(conn, sample.SAFE.replace("021000000000000001", "01000000000000f002"), "A wrapped stray",
                   when, tier=None, cv_match=None, combined=None, scored_at=None, score_basis=None,
                   prompt_version=None, score_model=None, gate_sector=None, gate_cv=None,
                   gate_location=None, gate_rate=None, one_line_why=None, auto_read=None)
        c = _stray(conn, "https://www.upwork.com/jobs/~01000000000000f003", "An applied stray", when,
                   applied_at=when)
        hand = hand_roles.add_role(conn, {
            "link": "https://www.upwork.com/jobs/~01000000000000f004", "title": "Added by hand",
            "advert": "Pasted.", "client": "", "location": "Remote", "type": "contract", "source": "upwork",
            "rate_min": "", "rate_max": "", "currency": "USD", "period": "hour"}, when, CONFIG)["id"]
        conn.commit()
        conn.close()
        everything = rows_of(db, "1 = 1")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = fl.main(["move", "--db", str(db)])
        dry = json.loads(out.getvalue())
        check(code == 0 and dry["mode"] == "dry-run" and dry["found"] == 3 and dry["scored"] == 2
              and dry["left_on_board"] == 1 and dry["moved"] == 0
              and sorted(r["id"] for r in dry["rows"]) == [a, b, c]
              and rows_of(db, "1 = 1") == everything,
              f"the move's dry run finds the three strays, says a paid score was spent on two, and writes "
              f"nothing ({ {k: dry[k] for k in ('found', 'scored', 'left_on_board')} })")
        check(all(r["id"] != hand for r in dry["rows"]),
              "a role Luke added by hand from Upwork is no stray, and stays exactly where it is")
        old = Path(tmp) / "old.sqlite"
        schema = (REPO_ROOT / "db" / "schema.sql").read_text(encoding="utf-8")
        start = schema.index("  upwork_fee        REAL,")
        raw = sqlite3.connect(old)
        raw.executescript(schema[:start] + "  upwork_fee        REAL\n" + schema[schema.index(");", start):])
        raw.execute("INSERT INTO opportunities (url_hash, first_seen, title, source_url)"
                    " VALUES ('s1', ?, 'A stray', 'https://www.upwork.com/jobs/~01000000000000f009')", (when,))
        raw.commit()
        raw.close()
        with contextlib.closing(ro(old)) as conn:
            early = fl.move_strays(conn)
        check(early["found"] == 1 and early["moved"] == 0,
              "the dry run reads a database no writer has migrated yet, adding no column")
        conn = rc.get_db(db)
        wrote = fl.move_strays(conn, write=True, config=CONFIG)
        again = fl.move_strays(conn, write=True, config=CONFIG)
        conn.close()
        moved = {r["id"]: r for r in rows_of(db)}
        check(wrote["moved"] == 2 and sorted(moved) == [a, b],
              "written, it moves the two that are not on the board into the lane")
        check(again["moved"] == 0 and again["found"] == 1 and rows_of(db) == list(moved.values()),
              "and it is safe to run twice: the second run moves nothing")
        ra, rb = moved[a], moved[b]
        check((ra["lane"], ra["source"], ra["company"], ra["company_id"], ra["location"], ra["role_key"])
              == ("freelance", "upwork-alert", "Client not named", None, "Remote", None)
              and ra["source_url"] == "https://www.upwork.com/jobs/~01000000000000f001"
              and ra["freelance_job_id"] == "01000000000000f001" and ra["freelance_alert_at"] == when,
              "a moved row is a Freelance row: Client not named, Remote, no company, its own job link and id")
        check(rb["source_url"] == "https://www.upwork.com/jobs/~01000000000000f002"
              and rb["freelance_job_id"] == "01000000000000f002",
              "a link kept behind a Safe Links wrapper is unwrapped as it moves")
        check(ra["freelance_client"] is None and rb["freelance_client"] is None
              and ra["freelance_alert_at"] == ra["first_seen"],
              "the place the inbox's extractor filed is not carried over as the client's country, and "
              "the day Radar stored the row stands in for the alert's own date")
        check(ra["tier"] == "top" and ra["cv_match"] == 91 and ra["scored_at"] == when,
              "the score that was paid for stays on the row as a record, and nothing reads it there")
        left = rows_of(db, "id = ?", (c,))[0]
        check(left["lane"] is None and left["applied_at"] == when
              and rows_of(db, "id = ?", (hand,))[0] == [r for r in everything if r["id"] == hand][0],
              "the applied stray is left for Luke, and the role added by hand is byte for byte as it was")
        # ---- a moved row gets what the first alert never kept, when it is seen again
        own = {"subject": " Fw: New job alert: A direct stray", "from": sample.OWNER,
               "date": "Wed, 02 Dec 2026 11:20:00 +0000",
               "body_text": "________________________________\n"
                            "From: Upwork Notification <donotreply@upwork.example>\n"
                            "Sent: Tuesday, October 27, 2026 11:13 PM\n"
                            "To: Alex Rennie <alex@rennie-qa.example>\n"
                            "Subject: New job alert: A direct stray\n\n"
                            + sample.job_block("A direct stray", "https://www.upwork.com/jobs/~01000000000000f001",
                                               "Hourly  •  $10.00 - $15.00",
                                               "The words the old path never kept, now on file with the row…",
                                               ("IEC 62304",), "4.99  •  $28K spent  •  GBR")}
        with no_models():
            seen = run_inbox(db, own)
        filled = rows_of(db, "id = ?", (a,))[0]
        check(seen.get("duplicates") == 1 and len(rows_of(db)) == 2
              and str(filled["freelance_snippet"]).startswith("The words the old path never kept")
              and json.loads(filled["freelance_skills"]) == ["IEC 62304"]
              and json.loads(filled["freelance_client"])
              == {"payment_verified": True, "rating": "4.99", "spend": "$28K", "country": "GBR"},
              "and when its own alert is read again the description, the tags and the client facts "
              "arrive on the same row, the country as the alert writes it")
        check((filled["title"], filled["salary_rate"], filled["tier"], filled["cv_match"])
              == ("A direct stray", "$60-$90 an hour", "top", 91)
              and (filled["pay_currency"], filled["pay_min"], filled["pay_max"]) == ("USD", 10.0, 15.0),
              "what the row already said is kept, its paid score among it, and the pay figures it "
              "never had are the alert's")
        state = fl.state_of(filled, list(rc.DEFAULT_FREELANCE_KEYWORDS), "2026-12-02T12:00:00Z", 14)
        check(filled["freelance_alert_at"] == "2026-10-27T23:13:00Z" and filled["first_seen"] == when
              and (state["group"], state["why"]) == ("closed", "expired"),
              "its date becomes the alert's own, so a job posted in October is in Closed as expired "
              "and not New for another fourteen days")
        # ---- a stray Luke dismissed, two strays of one job, a job the lane holds, and the key
        db2 = Path(tmp) / "m2.sqlite"
        seed_jobs_sample.seed(db2)
        link = "https://www.upwork.com/jobs/~01000000000000f101?frkscc=aBcDeFgHiJkL"
        conn = rc.get_db(db2)
        gone = _stray(conn, link, "A dismissed IVD stray", when, dismissed_at=when)
        one = _stray(conn, "https://www.upwork.com/jobs/~01000000000000f102", "One job, its first advert", when)
        two = _stray(conn, "https://www.upwork.com/jobs/One-job_~01000000000000f102/?source=rss",
                     "One job, its second advert", when)
        # Safe Links can write the tilde as %7E, which the lane's look-up by link does not see.
        held = _stray(conn, "https://eur03.safelinks.protection.outlook.com/?url=https%3A%2F%2Fwww.upwork.com"
                            "%2Fjobs%2F%7E01000000000000f103&data=05", "A job the lane comes to hold", when)
        conn.commit()
        conn.close()
        with no_models():
            came = run_inbox(db2, {"subject": "New job alert", "from": sample.UPWORK, "date": "",
                                   "body_text": "A job the lane comes to hold "
                                                "<https://www.upwork.com/jobs/~01000000000000f103>\n"})
        conn = rc.get_db(db2)
        dry = fl.move_strays(conn)
        wrote = fl.move_strays(conn, write=True, config=CONFIG)
        again = fl.move_strays(conn, write=True, config=CONFIG)
        conn.close()
        check(came.get("new") == 1 and (dry["found"], dry["moved"], dry["left_duplicate"]) == (4, 0, 2)
              and (wrote["moved"], wrote["left_duplicate"]) == (2, 2)
              and sorted(r["id"] for r in wrote["rows"] if r["duplicate"]) == [two, held]
              and (again["found"], again["moved"], again["left_duplicate"]) == (2, 0, 2),
              "where two strays are one Upwork job, or the lane already holds it, one row is the lane's and "
              f"the others are left and counted, the dry run counting what the write then does ({dry['left_duplicate']})")
        lane = {r["id"]: r for r in rows_of(db2)}
        check(sorted(lane)[:2] == [gone, one] and len(lane) == 3
              and len({r["freelance_job_id"] for r in lane.values()}) == 3
              and all(rows_of(db2, "id = ?", (i,))[0]["lane"] is None for i in (two, held)),
              "one job is one row in the lane, and a stray left behind is still a role on Jobs for Luke to dismiss")
        was = lane[gone]
        check((was["acknowledged_at"], was["dismissed_at"]) == (when, None)
              and fl.state_of(was, ["IVD"], "2026-12-02T11:00:00Z", 14)["group"] == "closed"
              and fl.state_of(was, ["IVD"], "2026-12-02T11:00:00Z", 14)["why"] == fl.ACKNOWLEDGED,
              "a stray Luke had dismissed arrives in Closed, acknowledged, and not back under New")
        conn = rc.get_db(db2)
        by_hand = hand_roles.add_role(conn, {
            "link": link, "title": "The same job, added by hand", "advert": "Pasted.", "client": "",
            "location": "Remote", "type": "contract", "source": "upwork", "rate_min": "", "rate_max": "",
            "currency": "USD", "period": "hour"}, when, CONFIG)
        conn.commit()
        last = fl.move_strays(conn, write=True, config=CONFIG)
        conn.close()
        added = rows_of(db2, "id = ?", (by_hand.get("id", -1),))
        check(was["url_hash"] == rc.url_hash("radar-freelance://upwork/01000000000000f101")
              and "existing" not in by_hand and len(added) == 1 and added[0]["lane"] is None
              and added[0]["added_at"] and last["moved"] == 0 and last["found"] == 2,
              "a moved row takes the lane's own key, so its link can still be added by hand as a role, "
              "which the move then leaves alone")


# ------------------------------------------------------------ the scan

# A statement that picks out or changes rows of the opportunities table with
# no single row named must leave the lane out, or be here with its reason.
LANE_EXCEPTIONS = {
    # ---- the lane's own
    ("freelance.py", "_held", "freelance_job_id = ?"):
        "looks a job up by its Upwork id, which only a Freelance row carries",
    ("freelance.py", "_held", "source_url LIKE ?"):
        "looks for a role on Jobs that already holds the job, so the lane makes no second row",
    # ---- the pages' one read, and reads that list every row on purpose
    ("build_dashboard.py", "collect", "SELECT * FROM opportunities"):
        "reads every row once and takes the Freelance rows out in the next lines, into a list of their own",
    ("serve_dashboard.py", "health_payload", "SELECT COUNT(*) n FROM opportunities"):
        "the health answer's count of rows in the table, which a Freelance row is",
    ("cv_screen.py", "_ro", "SELECT 1 FROM opportunities LIMIT 1"):
        "asks only whether the table is there",
    ("freelance.py", "act", "+ where"):
        "the owner's actions on one Freelance row: each statement names the row by its id and the "
        "lane, in the where it adds",
    # ---- by company, which a Freelance row never has: one is stored with no
    # company, and the move clears a stray's
    ("watchlist.py", "_company_counts", "FROM opportunities"):
        "adverts per company, by company_id, which a Freelance row never has",
    ("watchlist.py", "_role_counts", "FROM opportunities"):
        "roles per company, by company_id, which a Freelance row never has",
    ("watchlist.py", "_open_roles", "FROM opportunities"):
        "open roles per company, by company_id, which a Freelance row never has",
    ("watchlist.py", "company_rows", "SELECT company_id FROM opportunities"):
        "the companies that have a row, by company_id, which a Freelance row never has",
    # ---- by role key, which a Freelance row never has
    ("check_jobs.py", "expire_stale", "WHERE role_key IS NOT NULL"):
        "the newest sighting on each repost chain, by role key, which a Freelance row never has",
    # ---- the applied rule's own subquery, by role key, which a Freelance row never has
    ("radar_common.py", "<module>", "applied_at IS NOT NULL AND role_key IS NOT NULL"):
        "APPLIED_SQL's subquery reads role keys, and a Freelance row has none",
    ("radar_common.py", "applied_role_keys", "SELECT DISTINCT role_key"):
        "role keys of applied roles, and a Freelance row has no role key",
    ("radar_common.py", "role_read_keys", "SELECT role_key, id FROM opportunities"):
        "the keys of rows read on the Roles tab; a Freelance row is never stamped read, and its key "
        "is looked up by nothing",
    # ---- the one-time migrations, each behind its flag, run before any Freelance row exists
    ("radar_common.py", "_migrate", "status IN ('actioned','dead')"):
        "the one-time mapping of the old retirement statuses, behind its flag",
    ("radar_common.py", "_migrate", "last_seen = first_seen"):
        "fills a missing first sighting date, once, and a Freelance row is stored with one",
    ("radar_common.py", "_migrate", "SELECT id, title, company FROM opportunities"):
        "the one-time role key backfill, behind its flag, on databases from before the key",
    ("radar_common.py", "_migrate", "SET read_at = ?"):
        "stamps every row on file read when the column arrives, once, behind its flag",
    ("radar_common.py", "_migrate", "SELECT 1 FROM opportunities WHERE score_basis IS NULL"):
        "labels scores made before the record existed; a Freelance row has no score to label",
    ("radar_common.py", "_migrate", "SET score_basis = ?"):
        "the same labelling: only a row with a score, which a stored Freelance alert never has",
    # ---- the inbox's ordinary path
    ("process_email.py", "main", "SELECT 1 FROM opportunities WHERE url_hash = ?"):
        "by the advert's own key",
}
# A statement that names one row, one advert, one company or one repost chain.
# scope is the role's own row and chain in the dashboard's action handlers,
# which hand a Freelance row to freelance.act before they reach it.
_KEYED = re.compile(
    r"\bid = \?|\bid IN \(|\bid <> \?|url_hash = \?|company_id = \?|role_key = \?|opportunity_id"
    r"|\bx\.id = o\.id\b|\bo\.id = a\.opportunity_id\b|WHERE id > \?|\+ scope\b", re.IGNORECASE)
_LANE_MARKS = ("NOT_LANE_SQL", "not_lane_sql(", "LANE_SKIP_SQL", "lane = ?", "lane IS NULL",
               "+ roles", "+ reach")


def _statements(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}

    def textual(n) -> bool:
        return (isinstance(n, ast.JoinedStr) or (isinstance(n, ast.Constant) and isinstance(n.value, str))
                or (isinstance(n, ast.BinOp) and isinstance(n.op, ast.Add)
                    and (textual(n.left) or textual(n.right))))

    def enclosing(n) -> str:
        best, line = "<module>", -1
        for f in ast.walk(tree):
            if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)) and f.lineno <= n.lineno <= f.end_lineno \
                    and f.lineno > line:
                best, line = f.name, f.lineno
        return best

    for n in ast.walk(tree):
        if not textual(n):
            continue
        parent = parents.get(n)
        if isinstance(parent, ast.BinOp) and textual(parent):
            continue
        if isinstance(parent, ast.JoinedStr):
            continue            # a piece of an f-string, read with the whole of it
        body = ast.unparse(n)
        if re.search(r"\b(FROM|UPDATE|JOIN)\s+opportunities\b", body) and re.search(
                r"\b(SELECT|UPDATE|DELETE)\b", body):
            yield path.name, enclosing(n), n.lineno, body


def scan_checks() -> None:
    sites = []
    for path in sorted((REPO_ROOT / "scripts").glob("*.py")):
        sites.extend(_statements(path))
    check(len(sites) >= 100, f"the scan sees the statements that read or write the roles table ({len(sites)})")
    used, unexplained, walkers = set(), [], 0
    for fname, func, line, body in sites:
        key = next((k for k in LANE_EXCEPTIONS if k[0] == fname and k[1] == func and k[2] in body), None)
        if key:
            used.add(key)
            continue
        if any(mark in body for mark in _LANE_MARKS):
            walkers += 1
            continue
        if _KEYED.search(body) or re.search(r"\bINSERT\b", body):
            continue
        unexplained.append(f"{fname}:{line} {func}")
    check(not unexplained,
          "every statement that walks the roles leaves the Freelance lane out, names one row, or is named "
          f"with its reason in the exceptions (unexplained: {unexplained})")
    check(used == set(LANE_EXCEPTIONS),
          f"and every exception still matches a statement (stale: {sorted(set(LANE_EXCEPTIONS) - used)})")
    wired = {(f, fn) for f, fn, _l, body in sites if any(m in body for m in _LANE_MARKS)}
    needed = {("rescore.py", "rescore_opportunities"), ("rescore.py", "regate_backlog"),
              ("rescore.py", "rescore_stale_cv"), ("rescore.py", "affected"),
              ("regate_rates.py", "regate"), ("read_first.py", "_open_rows"),
              ("backfill_pay.py", "main"), ("engagement.py", "backfill"),
              ("build_digest.py", "collect"), ("check_jobs.py", "due_candidates"),
              ("check_jobs.py", "expire_stale"), ("auto_read.py", "waiting_rows"),
              ("auto_read.py", "listed_rows"), ("auto_read.py", "_claim"),
              ("auto_read.py", "reads_today"), ("auto_read.py", "_settle_stale"),
              ("applications.py", "sync"), ("applications.py", "stamp_applied"),
              ("touch.py", "flip_opportunity"), ("serve_dashboard.py", "jobs_new_since"),
              ("cv_screen.py", "version_counts"), ("build_dashboard.py", "rate_metrics"),
              ("build_dashboard.py", "deaths_by_gate"), ("prepare_application.py", "_fresh_open_row")}
    check(needed <= wired, f"each place the brief's list names carries the condition (missing: {sorted(needed - wired)})")
    check(walkers >= 30, f"{walkers} statements carry it")


# ------------------------------------------------------------ the rest

def docs_checks() -> None:
    arch = (REPO_ROOT / "docs" / "architecture.md").read_text(encoding="utf-8")
    check("## The Freelance lane" in arch and "NOT_LANE_SQL" in arch and "freelance_expire_days" in arch,
          "the architecture notes have the Freelance lane, its skip and its preference lines")
    check((REPO_ROOT / "docs" / "box-checks-freelance-lane.md").exists(),
          "and the deploy steps are written down for the box")
    readme = FIXTURES / "README.md"
    check(readme.exists() and "make_upwork_fixture.py" in readme.read_text(encoding="utf-8"),
          "the fixtures folder says how a real alert becomes a scrubbed fixture")
    workflow = json.loads((REPO_ROOT / "workflows" / "radar-inbox.json").read_text(encoding="utf-8"))
    trigger = next(n for n in workflow["nodes"] if n["name"] == "Gmail Trigger")
    check(trigger["parameters"]["filters"]["q"] == "-label:radar-processed -label:radar-failed",
          "the inbox workflow is as it was: it filters on labels alone, never on a sender")
    pack = next(n for n in workflow["nodes"] if n["name"] == "Pack Email")["parameters"]["jsCode"]
    box = (REPO_ROOT / "docs" / "box-checks-freelance-lane.md").read_text(encoding="utf-8")
    offered = re.search(r"```js\n(.*?)```", box, re.S)
    check("const bodyHtml = bodyText ? '' : pick(src.html, src.textHtml);" in pack and "jobAlert" not in pack
          and offered is not None and "jobAlert ? htmlPart.slice(0, 40000)" in offered.group(1)
          and "body_text: bodyText.slice(0, 16000)" in offered.group(1) and "Pack Email" in box,
          "the workflow's copy here hands the HTML over only where there is no text, as it runs today, "
          "and the change that hands it over beside the text for a job alert is written out for the "
          "owner to make by hand")


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", help="accepted for run_all.sh; every check uses its own database")
    parser.parse_args()
    for section in (storage_checks, link_checks, recognise_checks, plumbing_reader_checks,
                    place_checks, hostile_checks, helper_checks, inbox_checks, failure_checks, keyword_checks,
                    clock_checks, action_checks, skip_checks, page_checks, tab_checks, move_checks,
                    scan_checks, docs_checks, real_fixture_checks):
        print(f"\n--- {section.__name__}")
        try:
            section()
        except Exception as err:  # noqa: BLE001  one section's crash is a failure, not the end of the run
            import traceback
            traceback.print_exc()
            check(False, f"{section.__name__} stopped: {type(err).__name__}: {err}")
    check(not REFUSED, f"nothing in the run tried to reach any host but this machine ({sorted(set(REFUSED))})")
    _TMP.cleanup()
    print()
    if failures:
        print(f"RESULT: FAIL. {len(failures)} check(s) failed:")
        for label in failures:
            print(f"  - {label[:240]}")
        return 1
    print("RESULT: PASS. Freelance lane checks green.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
