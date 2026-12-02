#!/usr/bin/env python
"""The Freelance lane: Upwork job alerts that arrive by email (owner's brief,
2 Dec 2026).

Luke gets Upwork job alert emails for medical device work, forwarded into the
Radar inbox. They are a second income stream he runs beside any main role, so
Radar keeps them in a lighter lane of their own, apart from the roles and from
the applications board. He can count them, read what the alert says, open the
job on Upwork himself and mark that he has applied. Nothing here is scored,
gated or tiered.

A Freelance row is a row of opportunities with lane set (radar_common
.LANE_FREELANCE), and every statement that walks the roles leaves a row with a
lane out (radar_common.NOT_LANE_SQL), so no scorer, re-sort, fetch, expiry,
digest or push ever reaches one, and no figure that counts roles counts one.

Radar never requests anything from Upwork: not the job link, not a tracking or
redirect link, not an image in the email. Nothing in this module opens a
socket. A link wrapped by Outlook Safe Links is recovered from the wrapper's
own text. The link is stored for Luke to open himself.

What this module holds.

- recognise: is an email an Upwork job alert, other Upwork mail, or neither.
  By what it is, the subject and the Upwork job link in the body, never by one
  address, so a copy forwarded and wrapped by another mailbox is recognised.
- read_alert: the reader. The jobs an alert holds, each with its title, link,
  pay, snippet, skill tags and client facts, pulled out in code. No model.
- ingest: store what the reader found. One job is one row, keyed on the Upwork
  job id, however many alerts or forwards bring it. An alert that cannot be
  read into a title and a link is kept as a row under its subject line with
  freelance_fault set, never dropped.
- build_model: the four groups, New, Applied, Other alerts and Closed, with
  their counts. The Jobs tab and Home's tile both read it, so they agree.
- act: Mark applied, Acknowledge, Close role and their undos.
- move_strays: the one-off step that moves an Upwork alert the inbox turned
  into an ordinary role, before this lane existed, into the lane.

Where a row sits is worked out each time a page is drawn, from facts already
stored, and is never stored itself: the keywords in the preferences file say
New or Other alerts, the stamps say Applied or Closed, and the two clocks close
a row by themselves. A New or Other row with no action for freelance_expire_days
(14) closes as expired, because Radar cannot check whether the job is still
open, and an Applied row with no action for the board's quiet days
(applications.CLOSE_DAYS, 21) closes as no reply. A stored copy of a derivable
fact is a second source of truth that would one day disagree with the first,
and this way changing the keywords re-sorts every row on file at once.

THE READER IS NOT YET CHECKED AGAINST A REAL ALERT. It was written without one
within reach (2 Dec 2026), from the fields the owner's brief names and from the
shapes a forwarded email takes. test/run_freelance_test.py fails on purpose
until real alerts, scrubbed, are in test/fixtures/upwork/. Until then an alert
the reader cannot follow still lands as a row under its subject line, with the
fault said, so nothing is lost.

    python scripts/freelance.py move            what the one-off move would do
    python scripts/freelance.py move --write    do it
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import radar_common as rc  # noqa: E402

LANE = rc.LANE_FREELANCE
SOURCE = "upwork-alert"
SOURCE_WORD = "Upwork"
CLIENT = "Client not named"
LOCATION = "Remote"

# The four groups, in the order the tab draws them, and the two drawn open.
GROUPS = (("new", "New"), ("applied", "Applied"), ("other", "Other alerts"),
          ("closed", "Closed"))
GROUP_WORDS = dict(GROUPS)
OPEN_GROUPS = ("new", "applied")

# Why a row is in Closed, and how its tag says so.
ACKNOWLEDGED, CLOSED, EXPIRED, NO_REPLY = "acknowledged", "closed", "expired", "no-reply"
WHY_WORDS = {ACKNOWLEDGED: "Acknowledged", CLOSED: "Closed", EXPIRED: "Expired",
             NO_REPLY: "No reply"}

# Characters kept of each thing an alert says. An email is somebody else's
# text, so every field has a ceiling.
TITLE_MAX = 300
SNIPPET_MAX = 4000
PAY_TEXT_MAX = 120
SKILLS_MAX = 30
SKILL_MAX = 60
FACT_MAX = 60
FAULT_MAX = 200
JOBS_MAX = 40          # the most jobs read from one email

FAULT_NO_LINK = "No Upwork job link was found in the alert."
FAULT_NO_TITLE = "No title was found for this job in the alert."


def _field(row, key):
    try:
        return row[key]
    except (KeyError, IndexError, TypeError):
        return None


def is_freelance(row) -> bool:
    return _field(row, "lane") == LANE


# What cannot be stored, hashed or shown: half of a character cut in two (the
# workflow cuts a long body by length, which can split one), and control
# characters.
_UNSTORABLE = re.compile(r"[\ud800-\udfff\x00-\x08\x0b\x0c\x0e-\x1f]")


def clean(text) -> str:
    """Text from an email with nothing in it that cannot be stored."""
    return _UNSTORABLE.sub("", str(text or ""))


# ------------------------------------------------------------------ links

_URL = re.compile(r"https?://[^\s<>\"'\]\[]+", re.IGNORECASE)
_SAFE_LINKS = re.compile(r"(^|\.)safelinks\.protection\.outlook\.com$", re.IGNORECASE)
_UPWORK_HOST = re.compile(r"(^|\.)upwork\.com$", re.IGNORECASE)
# An Upwork job id as a link carries it: a tilde, then 01 or 02 and the rest.
_JOB_ID = re.compile(r"~(0[0-9][0-9a-z]{6,40})", re.IGNORECASE)
_JOB_PATH = re.compile(r"^/(?:nx/)?(?:jobs|job|freelance-jobs|ab/proposals/job)(?:/|$)",
                       re.IGNORECASE)


def unwrap(url) -> str:
    """The original link from an Outlook Safe Links wrapper, read from the
    wrapper's own text, its url parameter. Never a request. A link that is
    not wrapped comes back as it is, and one wrapped twice is unwrapped twice."""
    url = str(url or "").strip()
    for _ in range(3):
        try:
            parts = urlsplit(url)
        except ValueError:
            return url
        if not _SAFE_LINKS.search(_host(url)):
            return url
        target = (parse_qs(parts.query).get("url") or [""])[0]
        if not target.lower().startswith(("http://", "https://")):
            return url
        url = target
    return url


# Whose a link is, read the one way a browser and this code agree on: the
# scheme, a host of letters, digits, dots and hyphens, a port if it has one,
# then the path. A link with a user part, a backslash or anything else before
# its path is nobody's here, because a browser may open another site than the
# one its text seems to name.
_PLAIN_HOST = re.compile(r"^https?://([A-Za-z0-9.-]+)(?::[0-9]{1,5})?(?=[/?#]|$)",
                         re.IGNORECASE)


def _host(url) -> str:
    found = _PLAIN_HOST.match(str(url or "").strip())
    return found.group(1).lower().rstrip(".") if found else ""


def is_upwork_link(url) -> bool:
    return bool(_UPWORK_HOST.search(_host(url)))


def job_id_of(url) -> str | None:
    """The Upwork job id a link carries, lower case, or None. Read from the
    link's own text."""
    if not is_upwork_link(url):
        return None
    try:
        path = unquote(urlsplit(str(url)).path)
    except ValueError:
        return None
    found = _JOB_ID.search(path)
    return found.group(1).lower() if found else None


def is_job_link(url) -> bool:
    """A link to one Upwork job: on upwork.com, with a job id or a job's path."""
    if not is_upwork_link(url):
        return False
    if job_id_of(url):
        return True
    try:
        return bool(_JOB_PATH.search(unquote(urlsplit(str(url)).path)))
    except ValueError:
        return False


def job_link(url) -> str:
    """The link stored for Luke to open: the job's own address where the link
    carries the job id, with no tracking tokens, else the link as it arrived."""
    jid = job_id_of(url)
    return f"https://www.upwork.com/jobs/~{jid}" if jid else str(url or "").strip()


def links_in(text) -> list[str]:
    """Every link in a text, Safe Links unwrapped, in order, trailing
    punctuation left off."""
    out = []
    for found in _URL.finditer(str(text or "")):
        out.append(unwrap(found.group(0).rstrip(".,;:!?)>")))
    return out


# ------------------------------------------------------------------ the body

_BLOCK_TAGS = frozenset("p div br tr li h1 h2 h3 h4 h5 h6 table section article "
                        "header footer ul ol blockquote hr td th".split())
_SKIP_TAGS = frozenset(("script", "style", "head", "title"))


class _Flatten(HTMLParser):
    """An HTML body as lines of text, each link written after its words as
    <address>, the way a plain-text email writes one. Images are left out and
    nothing is fetched."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip = 0
        self.href: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP_TAGS:
            self.skip += 1
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")
        elif tag == "a":
            self.href.append(dict(attrs).get("href") or "")

    def handle_endtag(self, tag):
        if tag in _SKIP_TAGS:
            self.skip = max(0, self.skip - 1)
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")
        elif tag == "a" and self.href:
            href = self.href.pop()
            if href.lower().startswith(("http://", "https://")):
                self.parts.append(f" <{href}> ")

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


HTML_MAX = 200_000     # characters of an HTML body read
TEXT_MAX = 60_000      # characters of an email's words kept to read


def body_text(email: dict) -> str:
    """The email's words as text: its plain-text part where it has one, else
    its HTML flattened. Capped, like everything read from an email, and with
    nothing in it that cannot be stored."""
    text = str(email.get("body_text") or "")
    if not text.strip():
        flat = _Flatten()
        try:
            # feed, and no close. The parser reads every whole tag and stops
            # at one left open. close would go over the rest of the page again
            # for each tag left open, and a page of them takes minutes.
            flat.feed(str(email.get("body_html") or "")[:HTML_MAX])
        except Exception:  # noqa: BLE001  a malformed page is read as far as it went
            pass
        text = "".join(flat.parts)
    text = clean(text).replace("\r\n", "\n").replace("\r", "\n").replace(" ", " ")
    return text[:TEXT_MAX]


# ------------------------------------------------------------------ recognising

_ALERT_SUBJECT = re.compile(r"\bnew\s+job\s+alert", re.IGNORECASE)
_FROM_LINE = re.compile(r"^[ \t>*_]*From:[ \t*_]*(.+)$", re.IGNORECASE | re.MULTILINE)
_ADDRESS_HOST = re.compile(r"@([A-Za-z0-9.-]+)")


def _sender_is_upwork(from_field) -> bool:
    return any(_UPWORK_HOST.search(host.rstrip("."))
               for host in _ADDRESS_HOST.findall(str(from_field or "")))


def _wrapped_from_upwork(text: str) -> bool:
    """A forwarded copy names the sender it came from in a From line of its
    wrapper. One that names Upwork is Upwork mail, whoever forwarded it."""
    return any("upwork" in found.group(1).lower() for found in _FROM_LINE.finditer(text))


def job_links(text: str) -> list[str]:
    return [u for u in links_in(text) if is_job_link(u)]


def recognise(email: dict) -> str | None:
    """alert for an Upwork job alert, other for any other Upwork mail (a
    digest, membership, a message), None for mail that is not Upwork's and
    goes down the inbox's ordinary path.

    An alert is known by what it is: the subject says New job alert, and the
    mail says Upwork, in its sender, in a link, in the From line a forward's
    wrapper keeps, or in its words. Never by one address, so a copy forwarded
    and wrapped by any mailbox is one. What can be read of it is the reader's
    business: an alert with no job link to follow is still kept, unread, and
    is never sent to be scored. Mail that is Upwork's, or holds Upwork job
    links, and is not an alert never becomes a role.

    Every email the inbox takes passes through here first, so mail that never
    says Upwork, in its sender, its subject or its body, is answered at once
    and is not read any further.
    """
    if not isinstance(email, dict):
        return None
    said = " ".join(str(email.get(k) or "")
                    for k in ("from", "subject", "body_text", "body_html"))
    if "upwork" not in said.casefold():
        return None
    if _ALERT_SUBJECT.search(str(email.get("subject") or "")):
        return "alert"
    text = body_text(email)
    if (job_links(text) or _sender_is_upwork(email.get("from"))
            or _wrapped_from_upwork(text)):
        return "other"
    return None


# ------------------------------------------------------------------ the reader

_SIGNS = {"$": "USD", "£": "GBP", "€": "EUR"}
# A figure, and the K or M that multiplies it only where it stands against the
# figure and ends there: $5K and $1.5M+ have one, and "$50.00 More than 30
# hrs/week" and "$500 Medical device" have none.
_NUM = r"([0-9][0-9,]*(?:\.[0-9]+)?)([KkMm](?![A-Za-z]))?"
_MONEY = r"([$£€])\s?" + _NUM
# A range's second figure carries its own sign ("$25.00 - $50.00", "$60 to
# $90"), or stands against the first with only a dash between ("$25-50"). A
# figure after a spaced dash with no sign is not pay: "Hourly: $45.00 - 3 to 6
# months" is one rate, and the three is months.
_RANGE = (_MONEY + r"(?:\s*(?:-|–|—|to)\s*[$£€]\s?" + _NUM
          + r"|(?:-|–|—)" + _NUM + r")?")
_HOURLY_A = re.compile(r"\bhourly\b[^\n$£€]{0,40}" + _RANGE, re.IGNORECASE)
_HOURLY_B = re.compile(_RANGE + r"\s*(?:/\s*h(?:ou)?r\b|per\s+hour\b|an\s+hour\b|hourly\b)",
                       re.IGNORECASE)
_FIXED_A = re.compile(r"\bfixed(?:[- ]price)?\b[^\n$£€]{0,60}" + _MONEY, re.IGNORECASE)
_FIXED_B = re.compile(r"\b(?:est(?:imated)?\.?\s*)?budget\b[^\n$£€]{0,12}" + _MONEY,
                      re.IGNORECASE)

_PAYMENT = re.compile(r"\bpayment(?:\s+method)?\s+(un|not\s+)?verified\b", re.IGNORECASE)
_SPENT = re.compile(r"([$£€]\s?[0-9][0-9.,]*\s?[KkMm]?\+?)\s*(?:total\s+)?spent\b",
                    re.IGNORECASE)
_RATING = re.compile(
    r"(?:\b([0-5](?:\.[0-9]{1,2})?)\s*(?:/\s*5\b|of\s+5\b|out\s+of\s+5\b|stars?\b|★)"
    r"|★\s*([0-5](?:\.[0-9]{1,2})?)"
    r"|\brating\b[^\n0-9]{0,20}([0-5](?:\.[0-9]{1,2})?))", re.IGNORECASE)
_SKILLS_LINE = re.compile(r"^\s*skills?(?:\s+and\s+expertise)?\s*:\s*(.+)$", re.IGNORECASE)
# Each pattern here is read against text somebody else wrote, so none may
# take longer than the text is long: no run that is tried again from every
# place in it. The parts are trimmed after the split, not by the pattern.
_SPLIT_FACTS = re.compile(r"\||•|·|,|;|\t| {2,}| - ")
_SPLIT_SKILLS = re.compile(r"\||•|·|,|;")
_HEADER_LINE = re.compile(r"^[ \t>*_]*(from|sent|to|cc|bcc|subject|date|reply-to)\s*:",
                          re.IGNORECASE)
_GENERIC = re.compile(
    r"^(view|view job|view job posting|view job post|see job|open job|apply|apply now|"
    r"see more|more|read more|learn more|view more|view all jobs?|see all jobs?|"
    r"view in browser|click here|here|unsubscribe|manage (?:your )?(?:alerts?|notifications?|"
    r"preferences|settings)|privacy policy|terms of (?:service|use)|help)\W*$", re.IGNORECASE)
_MARKDOWN_LINK = re.compile(
    r"\[([^\]\[\n]{1,300})\]\(\s*<?(https?://[^\s()<>\[\]]+)>?\s*\)")
_ANGLE_LINK = re.compile(r"<\s*https?://[^<>\s]*\s*>")

# The countries an alert may name for its client, as Upwork writes them.
COUNTRIES = frozenset(c.casefold() for c in """
United States|USA|United Kingdom|UK|Canada|Australia|Germany|France|Netherlands|Ireland|
Switzerland|Sweden|Norway|Denmark|Finland|Belgium|Austria|Spain|Portugal|Italy|Poland|
Czech Republic|Czechia|Slovakia|Slovenia|Hungary|Romania|Bulgaria|Croatia|Serbia|Greece|
Estonia|Latvia|Lithuania|Luxembourg|Iceland|Malta|Cyprus|Ukraine|Turkey|Türkiye|Israel|
United Arab Emirates|UAE|Saudi Arabia|Qatar|Kuwait|Bahrain|Oman|Jordan|Lebanon|Egypt|
Morocco|Tunisia|Algeria|Nigeria|Ghana|Kenya|South Africa|Ethiopia|Uganda|Tanzania|India|
Pakistan|Bangladesh|Sri Lanka|Nepal|China|Hong Kong|Taiwan|Japan|South Korea|Singapore|
Malaysia|Thailand|Vietnam|Indonesia|Philippines|New Zealand|Mexico|Brazil|Argentina|
Chile|Colombia|Peru|Uruguay|Costa Rica|Panama|Puerto Rico|Dominican Republic|Jamaica|
Russia|Belarus|Georgia|Armenia|Azerbaijan|Kazakhstan|Uzbekistan|Albania|North Macedonia|
Bosnia and Herzegovina|Montenegro|Moldova|Liechtenstein|Monaco|Isle of Man|Jersey|
Guernsey|Gibraltar|Mauritius|Rwanda|Senegal|Cameroon|Zambia|Zimbabwe|Botswana|Namibia
""".replace("\n", "").split("|"))


def _amount(digits, suffix) -> float | None:
    try:
        value = float(str(digits).replace(",", ""))
    except (TypeError, ValueError):
        return None
    value *= {"k": 1_000, "m": 1_000_000}.get(str(suffix or "").lower(), 1)
    return value if 0 < value <= 100_000_000 else None


def read_pay(text: str) -> dict:
    """The pay a block of an alert states: fixed price or hourly, the amount
    or range and its currency, and the words as written. Empty where it states
    none the reader knows. Hourly is looked for first, because an hourly line
    can name a budget too."""
    for period, patterns in (("hour", (_HOURLY_A, _HOURLY_B)),
                             (rc.FIXED_PERIOD, (_FIXED_A, _FIXED_B))):
        for pattern in patterns:
            found = pattern.search(text)
            if not found:
                continue
            groups = found.groups()
            low = _amount(groups[1], groups[2])
            high = None
            if len(groups) > 3:
                # A range's second figure, in whichever of its two forms it came.
                digits, suffix = (groups[3], groups[4]) if groups[3] else (groups[5], groups[6])
                high = _amount(digits, suffix) if digits else None
            if low is None:
                continue
            if high is not None and high < low:
                low, high = high, low
            return {"pay_currency": _SIGNS[groups[0]], "pay_period": period,
                    "pay_min": low, "pay_max": high if high is not None else low,
                    "pay_text": " ".join(found.group(0).split())[:PAY_TEXT_MAX]}
    return {}


def _plain(line: str) -> str:
    """A line without its links, as the words beside them."""
    line = _MARKDOWN_LINK.sub(lambda m: m.group(1), line)
    line = _ANGLE_LINK.sub(" ", line)
    line = _URL.sub(" ", line)
    return " ".join(line.replace("*", " ").split()).strip(" -|>")


_FACT_LINE_MAX = 90      # a pay line or a client facts line is a short one


def _is_pay_line(words: str) -> bool:
    return len(words) <= _FACT_LINE_MAX and bool(read_pay(words))


def _is_client_line(words: str) -> bool:
    """A line of client facts: short, and it names the payment, the spend or
    the rating, or is a country and nothing else."""
    if len(words) > _FACT_LINE_MAX:
        return False
    return bool(_PAYMENT.search(words) or _SPENT.search(words) or _RATING.search(words)
                or words.casefold() in COUNTRIES)


def read_client(lines: list[str]) -> dict:
    """The client facts a block shows: payment verified or not, the rating,
    the spend and the country, each as the alert writes it. Only the facts
    found are in the answer, and only a line of client facts is read for
    them, so a snippet that names a country or a figure is not."""
    out: dict = {}
    for line in lines:
        words = _plain(line)
        if not _is_client_line(words):
            continue
        found = _PAYMENT.search(words)
        if found and "payment_verified" not in out:
            out["payment_verified"] = not found.group(1)
        found = _SPENT.search(words)
        if found:
            out.setdefault("spend", "".join(found.group(1).split())[:FACT_MAX])
        found = _RATING.search(words)
        if found:
            out.setdefault("rating", next(g for g in found.groups() if g))
        country = _country_in(line, words)
        if country:
            out.setdefault("country", country)
    return out


_BY_LENGTH = sorted(COUNTRIES, key=len, reverse=True)


def _country_in(line: str, words: str) -> str | None:
    """The country a line of client facts names: a part of it between
    separators, or its last words, as the line writes it."""
    bare = _URL.sub(" ", line)
    for part in _SPLIT_FACTS.split(bare.strip()):
        if part.strip().casefold() in COUNTRIES:
            return part.strip()[:FACT_MAX]
    folded = words.casefold()
    for name in _BY_LENGTH:
        if folded.endswith(" " + name):
            return words[len(words) - len(name):][:FACT_MAX]
    return None


def read_skills(lines: list[str]) -> list[str]:
    """The skill tags a block shows, from its Skills line, in its order."""
    for line in lines:
        found = _SKILLS_LINE.match(_plain(line))
        if not found:
            continue
        # The tags kept are counted as they are found, and a tag is looked
        # up in a set: a line of thousands is read once, not once for each.
        out, seen = [], set()
        for part in _SPLIT_SKILLS.split(found.group(1)):
            word = " ".join(part.split())[:SKILL_MAX]
            if not word or word in seen:
                continue
            seen.add(word)
            out.append(word)
            if len(out) >= SKILLS_MAX:
                break
        return out
    return []


def _generic(line: str) -> bool:
    """A link's words that name no job: View job, Apply now and the like."""
    return bool(_GENERIC.match(_plain(line)))


def _titleish(line: str) -> bool:
    words = _plain(line)
    return (3 <= len(words) <= TITLE_MAX and not _GENERIC.match(words)
            and not _HEADER_LINE.match(line) and not _is_pay_line(words)
            and not _is_client_line(words) and not _SKILLS_LINE.match(words)
            and any(ch.isalpha() for ch in words))


def _block(lines: list[str], at: int, floor: int, link_last: bool) -> tuple[str, int]:
    """(the title, the line the job's block starts on) for the job whose
    first link is on lines[at]. floor is the first line that can be this
    job's, the line after the job before it.

    Where the link sits on the title's own words, that line is both. Where
    the link's words name no job (View job) the link closes the block: the
    title is the first line of the block that reads as one. Where the link
    stands alone on its line, the title is the nearest line above it, no more
    than two lines up, else the line under it. The title is as the email gives
    it, clipped where the email clips it, and never completed.
    """
    if link_last:
        for i in range(floor, at):
            if lines[i].strip() and _titleish(lines[i]):
                return _plain(lines[i])[:TITLE_MAX], i
        return "", floor
    if _titleish(lines[at]):
        return _plain(lines[at])[:TITLE_MAX], at
    seen = 0
    for i in range(at - 1, floor - 1, -1):
        if not lines[i].strip():
            continue
        seen += 1
        if _titleish(lines[i]):
            return _plain(lines[i])[:TITLE_MAX], i
        if seen >= 2:
            break
    for i in range(at + 1, min(at + 3, len(lines))):
        if lines[i].strip() and _titleish(lines[i]):
            return _plain(lines[i])[:TITLE_MAX], at
    return "", at


def _snippet(lines: list[str], title: str) -> str:
    """The description snippet of a block: its longest run of ordinary lines,
    as written and as clipped."""
    best, run = "", []
    for line in lines + [""]:
        words = _plain(line)
        ordinary = (words and words != title and not _HEADER_LINE.match(line)
                    and not _GENERIC.match(words) and not _SKILLS_LINE.match(words)
                    and not _is_pay_line(words) and not _is_client_line(words))
        if ordinary:
            run.append(words)
            continue
        text = " ".join(run)
        if len(text) > len(best):
            best = text
        run = []
    return best[:SNIPPET_MAX] if len(best) >= 40 else ""


def _iso(moment: datetime) -> str:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


_RFC_DATE = re.compile(r"^(?:[A-Za-z]{3},\s*)?\d{1,2}\s+[A-Za-z]{3}\s+\d{4}\s+\d{1,2}:\d{2}(?::\d{2})?"
                       r"\s*(?:[+-]\d{4}|[A-Z]{1,5})?(?:\s*\([A-Za-z]+\))?$")


def _parse_date(text) -> datetime | None:
    """A date as an email writes one, or None. A date with no zone is read as
    UTC, which is right all winter for a UK mailbox."""
    text = " ".join(str(text or "")[:400].split())
    if not text or len(text) > 80:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        pass
    # The email standard's own form, "Tue, 01 Dec 2026 09:12:00 +0000", and
    # only that: its parser is lenient, and reads 4:05 PM as five past four
    # in the morning.
    if _RFC_DATE.match(text):
        try:
            return parsedate_to_datetime(text)
        except (TypeError, ValueError, IndexError):
            pass
    clean = re.sub(r"\s+at\s+", " ", text, flags=re.IGNORECASE)
    clean = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", clean)
    for fmt in ("%A, %B %d, %Y %I:%M %p", "%A, %d %B %Y %H:%M", "%A %d %B %Y %H:%M",
                "%d %B %Y %H:%M", "%a, %d %b %Y %H:%M", "%a %d %b %Y %H:%M",
                "%d %b %Y %H:%M", "%B %d, %Y %I:%M %p", "%d/%m/%Y %H:%M"):
        try:
            return datetime.strptime(clean, fmt)
        except ValueError:
            continue
    return None


_SENT_LINE = re.compile(r"^[ \t>*_]*(?:Sent|Date):[ \t*_]*(.+)$", re.IGNORECASE)


def alert_date(email: dict, text: str, now: str) -> str:
    """When the alert arrived: the date its wrapper gives for the original
    where it was forwarded, else the email's own date, else now. Never later
    than now."""
    ceiling = _parse_date(now) or datetime.now(timezone.utc)
    lines = text.split("\n")
    found = None
    for i, line in enumerate(lines):
        from_line = _FROM_LINE.match(line)
        if not (from_line and "upwork" in from_line.group(1).lower()):
            continue
        for near in lines[i + 1:i + 6]:
            sent = _SENT_LINE.match(near)
            if sent:
                found = _parse_date(sent.group(1))
                break
        if found:
            break
    found = found or _parse_date(email.get("date")) or ceiling
    if found.tzinfo is None:
        found = found.replace(tzinfo=timezone.utc)
    return _iso(min(found, ceiling))


def read_alert(email: dict, now: str | None = None) -> dict:
    """The jobs one Upwork alert holds, read in code.

    {"jobs": [...], "alert_at": when it arrived, "subject": its subject line}.
    Each job has its link (the job's own address) and its Upwork job id where
    the link carries one, and, where the reader found them, its title, pay,
    snippet, skill tags and client facts. A job whose title was not found
    carries fault in place of a title, and an alert with no job link at all
    gives one job with a fault and no link, so the caller always has a row to
    keep.

    The layout read. An alert is a run of job blocks, one a job, told apart
    by their job links. Where a job's link sits on or beside its title, the
    block opens there and runs to the next job's. Where the link's words name
    no job (View job), the link closes the block, which opened after the job
    before it. One email is read one way, by its first job. The pay, the
    snippet, the skills and the client facts are found in a block by what
    they look like. Lines above the first job are the forwarding wrapper and
    the greeting.
    """
    now = now or rc.now_iso()
    text = body_text(email)
    subject = " ".join(clean(email.get("subject")).split())[:TITLE_MAX]
    lines = text.split("\n")
    # Each job's first link, by line, in the order the email gives them.
    order: list[str] = []
    first: dict[str, tuple[int, str]] = {}
    for i, line in enumerate(lines):
        for url in links_in(line):
            if not is_job_link(url):
                continue
            key = job_id_of(url) or job_link(url)
            if key not in first:
                first[key] = (i, url)
                order.append(key)
    out = {"jobs": [], "alert_at": alert_date(email, text, now), "subject": subject}
    if not order:
        out["jobs"].append({"fault": FAULT_NO_LINK})
        return out
    order = order[:JOBS_MAX]
    link_lines = [first[key][0] for key in order]
    # One layout for the whole email, read off its first job: a link whose
    # words name no job closes its block, any other link opens it.
    link_last = _generic(lines[link_lines[0]])
    found = []
    for n, at in enumerate(link_lines):
        floor = link_lines[n - 1] + 1 if n else 0
        if link_last and not n:
            # The first block opens after the wrapper and the greeting.
            floor = _first_block_floor(lines, at)
        found.append(_block(lines, at, floor, link_last))
    # What a block shows is read once. Where an email puts several jobs' links
    # on one line they share its block, which is not read again for each.
    shown: dict = {}
    for n, key in enumerate(order):
        at, url = first[key]
        title, start = found[n]
        if link_last:
            end = at + 1
        else:
            end = found[n + 1][1] if n + 1 < len(order) else len(lines)
            end = max(end, at + 1)
        span = (start, end, title)
        if span not in shown:
            block = lines[start:end]
            shown[span] = (read_pay("\n".join(_plain(line) for line in block)),
                           read_skills(block), read_client(block), _snippet(block, title))
        pay, skills, client, snippet = shown[span]
        job = {"link": job_link(url), "job_id": job_id_of(url)}
        if title:
            job["title"] = title
        else:
            job["fault"] = FAULT_NO_TITLE
        job.update(pay)
        job["skills"] = list(skills)
        job["client"] = dict(client)
        job["snippet"] = snippet
        out["jobs"].append(job)
    return out


def _first_block_floor(lines: list[str], at: int) -> int:
    """Where the first job's block starts when its link closes it: after the
    last forwarding header line above the link, and after the greeting, which
    is the paragraph that ends at the first blank line under those headers."""
    floor = 0
    for i in range(at):
        if _HEADER_LINE.match(lines[i]):
            floor = i + 1
    # Skip one opening paragraph when the block would otherwise start with a
    # line that addresses the reader.
    i = floor
    while i < at and not lines[i].strip():
        i += 1
    if i < at and re.match(r"^\s*(hi|hello|dear)\b", lines[i], re.IGNORECASE):
        while i < at and lines[i].strip():
            i += 1
        floor = i
    return floor


# ------------------------------------------------------------------ storing

def email_key(email: dict) -> str:
    """One email's own key, from its sender, subject and date, as a digest:
    nothing a subject line holds (a hash sign, a question mark) is then read
    as part of an address by the link hash, and two alerts that differ only
    after one stay two."""
    key = "|".join(clean(email.get(k)) for k in ("from", "subject", "date"))
    return hashlib.sha256(key.encode("utf-8", "replace")).hexdigest()


def _hash(job: dict, email: dict) -> str:
    """A row's dedupe key, in the lane's own name space, so that a role Luke
    adds by hand with the same link is a row of its own and never collides."""
    if job.get("job_id"):
        return rc.url_hash(f"radar-freelance://upwork/{job['job_id']}")
    if job.get("link"):
        return rc.url_hash("radar-freelance://link/" + rc.url_hash(job["link"]))
    return rc.url_hash("radar-freelance://unread/" + email_key(email))


def _held(conn, job: dict):
    """The row that already holds this job, by its Upwork job id: a Freelance
    row, or a role on Jobs whose link carries the id (one Luke added by hand,
    or one the inbox made before this lane). None when no row does."""
    jid = job.get("job_id")
    if not jid:
        return None
    row = conn.execute(
        "SELECT id, lane, added_at FROM opportunities WHERE freelance_job_id = ?"
        " ORDER BY id LIMIT 1", (jid,)).fetchone()
    if row is not None:
        return row
    return conn.execute(
        "SELECT id, lane, added_at FROM opportunities WHERE source_url LIKE ?"
        " ORDER BY id LIMIT 1", (f"%~{jid}%",)).fetchone()


def _json(value) -> str | None:
    return json.dumps(value, ensure_ascii=False) if value else None


def _kept(text) -> str | None:
    """An alert's words as they are kept: as written, with only what cannot
    be stored or shown taken out (a lone surrogate, a control character). The
    voice rules are for a model's words, never for an advert's."""
    return clean(text).strip() or None


def _see_again(conn, row_id: int, job: dict, now: str) -> None:
    """A second sighting of a job the lane holds: the date and the count, and
    whatever the first alert did not say. Nothing it said is replaced, and no
    stamp or clock moves. A row the first alert could not be read into a title
    for, kept under its subject line with the fault said, takes this alert's
    title and is a fault no more."""
    held = conn.execute(
        "SELECT freelance_client, freelance_fault, pay_min, pay_max FROM opportunities"
        " WHERE id = ? AND lane = ?", (row_id, LANE)).fetchone()
    if held is None:
        return
    # A client fact the row lacks is added. One it has stays as it is.
    client = {**(job.get("client") or {}), **client_of(held)}
    conn.execute(
        "UPDATE opportunities SET last_seen = ?, seen_count = seen_count + 1,"
        " freelance_snippet = COALESCE(freelance_snippet, ?),"
        " freelance_skills = COALESCE(freelance_skills, ?),"
        " freelance_client = ?"
        " WHERE id = ? AND lane = ?",
        (now, _kept(job.get("snippet")), _json(job.get("skills")), _json(client),
         row_id, LANE))
    if held["pay_min"] is None and held["pay_max"] is None and job.get("pay_min") is not None:
        # The pay is one fact kept in five columns, taken whole or not at
        # all. A row with no figure takes this alert's: a row the inbox's old
        # path made holds an empty currency and period where it read none,
        # which a column-by-column fill would leave beside the new figures.
        conn.execute(
            "UPDATE opportunities SET pay_currency = ?, pay_period = ?, pay_min = ?, pay_max = ?,"
            " salary_rate = CASE WHEN COALESCE(salary_rate, '') = '' THEN ? ELSE salary_rate END"
            " WHERE id = ? AND lane = ? AND pay_min IS NULL AND pay_max IS NULL",
            (job.get("pay_currency"), job.get("pay_period"), job.get("pay_min"),
             job.get("pay_max"), _kept(job.get("pay_text")), row_id, LANE))
    title = _kept(job.get("title"))
    if held["freelance_fault"] and title and not job.get("fault"):
        conn.execute(
            "UPDATE opportunities SET title = ?, freelance_fault = NULL"
            " WHERE id = ? AND lane = ? AND freelance_fault IS NOT NULL",
            (title[:TITLE_MAX], row_id, LANE))


def _store(conn, job: dict, email: dict, alert_at: str, subject: str, now: str,
           config: dict | None) -> int | None:
    """One job as a new Freelance row. The id, or None when a row with its key
    is already there."""
    import hand_roles
    fault = job.get("fault")
    title = _kept(job.get("title")) or _kept(subject) or "Upwork job alert"
    try:
        region = hand_roles.region_of(LOCATION, config or rc.load_config())
    except Exception:  # noqa: BLE001  a region is a cache, never worth a lost alert
        region = None
    cur = conn.execute(
        "INSERT OR IGNORE INTO opportunities"
        " (url_hash, first_seen, last_seen, source, company, title, location,"
        "  salary_rate, source_url, thread_type, status, status_changed_at,"
        "  pay_currency, pay_period, pay_min, pay_max, region, location_class,"
        "  lane, freelance_job_id, freelance_alert_at, freelance_snippet,"
        "  freelance_skills, freelance_client, freelance_fault)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (_hash(job, email), now, now, SOURCE, CLIENT, title[:TITLE_MAX], LOCATION,
         _kept(job.get("pay_text")), job.get("link") or "", "inbound", "new", now,
         job.get("pay_currency"), job.get("pay_period"), job.get("pay_min"),
         job.get("pay_max"), region, "remote", LANE, job.get("job_id"), alert_at,
         _kept(job.get("snippet")), _json(job.get("skills")), _json(job.get("client")),
         str(fault)[:FAULT_MAX] if fault else None))
    return int(cur.lastrowid) if cur.rowcount else None


def _keep(conn, job: dict, email: dict, read: dict, now: str,
          config: dict | None) -> dict:
    """One job of an alert, kept: seen again where a row holds it, else stored.
    The item the run's answer lists for it."""
    title = job.get("title") or read["subject"]
    held = _held(conn, job)
    if held is not None:
        if held["lane"] == LANE:
            _see_again(conn, held["id"], job, now)
        return {"title": title, "status": "duplicate", "id": int(held["id"])}
    new_id = _store(conn, job, email, read["alert_at"], read["subject"], now, config)
    if new_id is None:
        # The same key again: the same link with no job id, or the same
        # unread email run twice.
        conn.execute(
            "UPDATE opportunities SET last_seen = ?, seen_count = seen_count + 1"
            " WHERE url_hash = ? AND lane = ?", (now, _hash(job, email), LANE))
        return {"title": title, "status": "duplicate"}
    return {"title": title, "status": "not read" if job.get("fault") else "new", "id": new_id}


def ingest(conn, email: dict, now: str | None = None,
           config: dict | None = None) -> dict:
    """Store what one Upwork job alert holds. The caller holds the write lock
    and commits.

    {"jobs", "new", "duplicates", "faults", "items", "note"}. A job the lane
    already holds is seen again, not stored twice. A job a role on Jobs
    already holds, one Luke added by hand, is left exactly where it is. A
    reader that fails keeps the email as one row under its subject line, and
    so does a job that cannot be stored, so an alert never goes unseen. Only
    a database that is busy stops the email, which is then tried again whole.
    """
    now = now or rc.now_iso()
    subject = " ".join(clean(email.get("subject")).split())[:TITLE_MAX]
    try:
        read = read_alert(email, now)
    except Exception as err:  # noqa: BLE001  an alert is never dropped silently
        read = {"jobs": [{"fault": f"The reader stopped on this alert ({type(err).__name__})."}],
                "alert_at": now, "subject": subject}
    out = {"jobs": len(read["jobs"]), "new": 0, "duplicates": 0, "faults": 0, "items": []}
    lost: list[str] = []
    for job in read["jobs"]:
        try:
            item = _keep(conn, job, email, read, now, config)
        except sqlite3.OperationalError:
            raise
        except Exception as err:  # noqa: BLE001  one job never costs the rest
            lost.append(type(err).__name__)
            continue
        out["items"].append(item)
    if lost:
        # What could not be stored is said on one row for the email, under
        # its subject line, in Other alerts and in Radar's health.
        names = ", ".join(sorted(set(lost)))
        item = _keep(conn, {"fault": f"{len(lost)} of this alert's jobs could not be "
                                     f"stored ({names})."[:FAULT_MAX]},
                     email, read, now, config)
        out["items"].append(item)
    for item in out["items"]:
        if item["status"] == "duplicate":
            out["duplicates"] += 1
            continue
        out["new"] += 1
        if item["status"] == "not read":
            out["faults"] += 1
    bits = [f"{out['new']} new"]
    if out["duplicates"]:
        bits.append(f"{out['duplicates']} seen again")
    if out["faults"]:
        bits.append(f"{out['faults']} not read")
    out["note"] = "upwork alert, " + ", ".join(bits)
    return out


# ------------------------------------------------------------------ the groups

def _moment(iso) -> datetime | None:
    try:
        return datetime.strptime(str(iso)[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def skills_of(row) -> list[str]:
    try:
        value = json.loads(_field(row, "freelance_skills") or "[]")
    except (TypeError, ValueError):
        return []
    return [str(v) for v in value if isinstance(v, str)] if isinstance(value, list) else []


def client_of(row) -> dict:
    try:
        value = json.loads(_field(row, "freelance_client") or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def keyword_hit(row, keywords) -> str | None:
    """The first keyword found in the row's title, snippet or skill tags,
    capitals ignored, or None. A keyword matches wherever its letters are."""
    hay = "\n".join([str(_field(row, "title") or ""),
                     str(_field(row, "freelance_snippet") or "")]
                    + skills_of(row)).casefold()
    for word in keywords or ():
        needle = " ".join(str(word).split()).casefold()
        if needle and needle in hay:
            return str(word)
    return None


def quiet_days() -> int:
    """The board's own quiet-days rule, the days an Applied item waits with no
    movement before it closes as no reply."""
    import applications
    return int(applications.CLOSE_DAYS)


def alert_at(row) -> str:
    return str(_field(row, "freelance_alert_at") or _field(row, "first_seen") or "")


def state_of(row, keywords, now: str, expire_days: int) -> dict:
    """Where one Freelance row sits, worked out from what is stored.

    {"group": new | applied | other | closed, "why": for a closed row, how it
    closed, "at": when it did or will, "hit": the keyword that matched}.
    Acknowledge and Close role are the owner's stamps. The two clocks are
    Radar's: an Applied row closes as no reply after the board's quiet days
    with no action, and a New or Other row closes as expired after
    expire_days with none, each counted from the later of when the row
    arrived (or was applied for) and the owner's last action on it.
    """
    moment = _moment(now) or datetime.now(timezone.utc)
    acted = _moment(_field(row, "freelance_acted_at"))
    hit = keyword_hit(row, keywords)
    if _field(row, "closed_at"):
        return {"group": "closed", "why": CLOSED, "at": _field(row, "closed_at"), "hit": hit}
    if _field(row, "acknowledged_at"):
        return {"group": "closed", "why": ACKNOWLEDGED,
                "at": _field(row, "acknowledged_at"), "hit": hit}
    applied = _moment(_field(row, "applied_at"))
    if applied is not None:
        due = max(applied, acted or applied) + timedelta(days=quiet_days())
        if moment >= due:
            return {"group": "closed", "why": NO_REPLY, "at": _iso(due), "hit": hit}
        return {"group": "applied", "why": None, "at": _iso(due), "hit": hit}
    arrived = _moment(_field(row, "first_seen")) or moment
    due = max(arrived, acted or arrived) + timedelta(days=max(1, int(expire_days)))
    if moment >= due:
        return {"group": "closed", "why": EXPIRED, "at": _iso(due), "hit": hit}
    if _field(row, "freelance_fault"):
        return {"group": "other", "why": None, "at": _iso(due), "hit": None}
    return {"group": "new" if hit else "other", "why": None, "at": _iso(due), "hit": hit}


def build_model(rows, prefs: dict | None = None, now: str | None = None) -> dict:
    """Every list the Freelance tab draws and every count said of the lane,
    from the lane's rows (build_dashboard.collect's freelance).

    {"groups": {group: rows, newest alert first, each with _state}, "counts":
    {group: n}, "faults": the alerts not read that still wait under Other
    alerts, "keywords", "expire_days", "now"}. The tab's bands and Home's tile
    read counts, the one place they are worked out.
    """
    prefs = prefs or rc.read_freelance_prefs()
    now = now or rc.now_iso()
    groups: dict = {key: [] for key, _word in GROUPS}
    for raw in rows or []:
        row = dict(raw)
        if not is_freelance(row):
            continue
        row["_state"] = state_of(row, prefs["keywords"], now, prefs["expire_days"])
        groups[row["_state"]["group"]].append(row)
    for key in groups:
        groups[key].sort(key=lambda r: (alert_at(r), int(r.get("id") or 0)), reverse=True)
    return {"groups": groups, "counts": {key: len(found) for key, found in groups.items()},
            "faults": sum(1 for r in groups["other"] if r.get("freelance_fault")),
            "keywords": list(prefs["keywords"]), "expire_days": prefs["expire_days"],
            "now": now}


def counts(model: dict) -> dict:
    """The lane's counts, for the tab's bands and for Home's tile alike."""
    return dict(model["counts"])


# ------------------------------------------------------------------ the money

def money_of(row, config: dict | None = None, money: dict | None = None) -> dict:
    """What the money card says of one row, by the conversion Add a role uses
    (radar_common.gate_pay, about_words), with Upwork's fee at the Settings
    figure taken off. {"written": the amount as written, "about": what is left
    in pounds, to the nearest £5, an hourly rate as a day, "check": True where
    the currency has no exchange rate set, "text": the pay words the alert
    gave where no figure was read}. No pass, fail or floor is said: the
    floors passed in are not read by anything shown.
    """
    money = money if money is not None else rc.read_money_prefs(config)
    pay = rc.gate_pay(_field(row, "pay_currency"), _field(row, "pay_period"),
                      _field(row, "pay_min"), _field(row, "pay_max"),
                      {"day": 0.0, "salary": 0.0}, config, money=money,
                      fee=money.get("fee"))
    written = pay.get("written") or ""
    out = {"written": written, "about": "", "check": pay.get("band") == "unconverted",
           "text": " ".join(str(_field(row, "salary_rate") or "").split())}
    if pay.get("figure") is not None:
        out["about"] = rc.about_words(pay, SOURCE_WORD)
    return out


def money_words(row) -> str:
    """The row's money: "$1,000 fixed", "$60 to $90 an hour", or the pay words
    the alert gave where no figure was read, or nothing."""
    words = rc.rate_as_written(_field(row, "pay_currency"), _field(row, "pay_period"),
                               _field(row, "pay_min"), _field(row, "pay_max"))
    return words or " ".join(str(_field(row, "salary_rate") or "").split())


# ------------------------------------------------------------------ the actions

ACTIONS = ("apply", "unapply", "ack", "unack", "close", "unclose")
NOT_FREELANCE = "That is a role on Jobs, not a Freelance alert."
NOT_FOR_LANE = "That is not something a Freelance alert takes."


def act(conn, item_id: int, action: str, now: str | None = None,
        prefs: dict | None = None) -> dict:
    """One of the owner's actions on a Freelance row. The caller commits.

    apply marks it applied, with now as the day, and unapply undoes that. ack
    moves a row that is not applied to Closed, and unack brings it back. close
    closes an applied one, and unclose reopens a closed row, whether the owner
    closed it or one of the two clocks did. Each is one statement that carries
    its own condition, so a page left open from before changes nothing, and
    each stamps freelance_acted_at, which the clocks count from. Nothing else
    is written: no application on the board, no rating, no read stamp.
    """
    now = now or rc.now_iso()
    row = conn.execute("SELECT * FROM opportunities WHERE id = ?", (item_id,)).fetchone()
    if row is None:
        return {"ok": False, "note": f"no opportunity {item_id}"}
    if not is_freelance(row):
        return {"ok": False, "note": NOT_FREELANCE}
    if action not in ACTIONS:
        return {"ok": False, "note": NOT_FOR_LANE}
    prefs = prefs or rc.read_freelance_prefs()
    state = state_of(row, prefs["keywords"], now, prefs["expire_days"])
    where = " WHERE id = ? AND lane = ?"
    args = (item_id, LANE)
    if action == "apply":
        cur = conn.execute(
            "UPDATE opportunities SET applied_at = ?, freelance_acted_at = ?" + where
            + " AND applied_at IS NULL AND acknowledged_at IS NULL AND closed_at IS NULL",
            (now, now) + args)
        refused = ("That alert is already marked applied." if row["applied_at"]
                   else "That alert is closed. Reopen it first.")
    elif action == "unapply":
        cur = conn.execute(
            "UPDATE opportunities SET applied_at = NULL, freelance_acted_at = ?" + where
            + " AND applied_at IS NOT NULL AND closed_at IS NULL", (now,) + args)
        refused = ("That alert is closed. Reopen it first." if row["closed_at"]
                   else "That alert is not marked applied.")
    elif action == "ack":
        cur = conn.execute(
            "UPDATE opportunities SET acknowledged_at = ?, freelance_acted_at = ?" + where
            + " AND acknowledged_at IS NULL AND closed_at IS NULL AND applied_at IS NULL",
            (now, now) + args)
        refused = ("That alert is marked applied. Close role closes it."
                   if row["applied_at"] else "That alert is already closed.")
    elif action == "unack":
        cur = conn.execute(
            "UPDATE opportunities SET acknowledged_at = NULL, freelance_acted_at = ?"
            + where + " AND acknowledged_at IS NOT NULL", (now,) + args)
        refused = "That alert is not acknowledged."
    elif action == "close":
        cur = conn.execute(
            "UPDATE opportunities SET closed_at = ?, closed_source = 'manual',"
            " freelance_acted_at = ?" + where
            + " AND closed_at IS NULL AND applied_at IS NOT NULL", (now, now) + args)
        refused = ("That alert is already closed." if row["closed_at"]
                   else "Close role closes an applied alert. Acknowledge closes this one.")
    else:
        # Reopen. A row the owner closed has its stamp cleared, and one a
        # clock closed has its clock started again from now.
        if row["closed_at"]:
            cur = conn.execute(
                "UPDATE opportunities SET closed_at = NULL, closed_source = NULL,"
                " freelance_acted_at = ?" + where + " AND closed_at IS NOT NULL",
                (now,) + args)
        elif state["why"] in (EXPIRED, NO_REPLY):
            cur = conn.execute(
                "UPDATE opportunities SET freelance_acted_at = ?" + where
                + " AND closed_at IS NULL AND acknowledged_at IS NULL", (now,) + args)
        else:
            return {"ok": False, "note": "That alert is not closed."}
        refused = "That alert is not closed."
    if not cur.rowcount:
        return {"ok": False, "note": refused}
    return {"ok": True, "id": item_id, "action": action, "freelance": True}


# ------------------------------------------------------------------ the one-off move

def _stray_link(row) -> str | None:
    """The Upwork job link an ordinary role's row holds, unwrapped, or None."""
    for url in links_in(_field(row, "source_url") or ""):
        if is_job_link(url):
            return url
    return None


def stray_rows(conn) -> list[dict]:
    """Roles the inbox made out of an Upwork alert before this lane existed:
    a row with no lane, not added by hand, whose link is an Upwork job. A role
    Luke added by hand stays exactly where it is, whatever its link."""
    rows = conn.execute(
        "SELECT * FROM opportunities WHERE " + rc.not_lane_sql(conn)
        + " AND added_at IS NULL AND (source_url LIKE '%upwork.com%'"
        " OR source_url LIKE '%safelinks.protection.outlook.com%') ORDER BY id")
    return [dict(r) for r in rows if _stray_link(r)]


def _on_board(conn, rows: list[dict]) -> set:
    """The strays that have an application on the board or a tailored CV. The
    move leaves them where they are and says so: an application belongs to a
    role, and a Freelance row is never on the board."""
    import applications
    out = set()
    for row in rows:
        ref = applications.role_ref(row)
        try:
            held = (conn.execute("SELECT 1 FROM applications WHERE role_ref = ?"
                                 " AND stage IS NOT NULL", (ref,)).fetchone()
                    or conn.execute("SELECT 1 FROM tailored_cvs WHERE role_ref = ?",
                                    (ref,)).fetchone())
        except sqlite3.Error:
            held = None
        try:
            applied = rc.role_is_applied(conn, row["id"])
        except sqlite3.Error:
            # A dry run on a database from before the applied columns.
            applied = bool(row.get("applied_at"))
        if held or applied:
            out.add(row["id"])
    return out


def _twin(conn, row_id: int, key: str, job_id: str | None) -> bool:
    """True when another row already stands where a stray would be moved to:
    a row with the lane's key for the job, or a Freelance row with its id."""
    if conn.execute("SELECT 1 FROM opportunities WHERE url_hash = ? AND id != ?",
                    (key, row_id)).fetchone():
        return True
    if not job_id:
        return False
    try:
        return bool(conn.execute(
            "SELECT 1 FROM opportunities WHERE lane = ? AND freelance_job_id = ? AND id != ?",
            (LANE, job_id, row_id)).fetchone())
    except sqlite3.Error:
        # A dry run on a database from before the lane's columns: no row has a lane.
        return False


def move_strays(conn, write: bool = False, now: str | None = None,
                config: dict | None = None) -> dict:
    """Move every stray into the lane. Safe to run twice: a row moved has a
    lane and is not a stray again. Without write nothing changes, and the
    answer says what would.

    A moved row keeps what it had, its score among it, as a record of what
    was spent; nothing reads a score on a row with a lane. It becomes a
    Freelance row: the lane, the source, Client not named, Remote, no company
    and no role key (so it stands alone), its link the job's own address, its
    key the lane's own (so the link can still be added by hand as a role),
    and the date it arrived as the alert's date. The place the inbox filed
    for it is kept as the client's country where it is one. A stray Luke
    dismissed is moved acknowledged, so it arrives in Closed and not in New.
    The snippet, the skills and the other client facts were never kept, and
    arrive if the alert is seen again.

    scored counts the rows a paid score was spent on. A stray that is marked
    applied, or has an application on the board or a tailored CV, is left
    where it is and counted in left_on_board. Where two strays are the same
    Upwork job, or the lane already holds it, the first is the lane's row and
    the others are left where they are and counted in left_duplicate, for
    Luke to dismiss: one job is one row.
    """
    import hand_roles
    now = now or rc.now_iso()
    if write:
        # The write lock first, so that what is planned below is what is
        # written: no alert can arrive between the two.
        rc.begin_write(conn)
    rows = stray_rows(conn)
    on_board = _on_board(conn, rows)
    scored = [r for r in rows if r.get("scored_at") or r.get("tier") or r.get("cv_match") is not None]
    # Which strays have a place to move to, worked out the same way with or
    # without write, so the dry run counts what the write then does.
    keys: dict[int, tuple] = {}
    taken: set[str] = set()
    duplicates: set[int] = set()
    for row in rows:
        if row["id"] in on_board:
            continue
        link = _stray_link(row)
        job = {"job_id": job_id_of(link), "link": job_link(link)}
        key = _hash(job, {})
        if key in taken or _twin(conn, row["id"], key, job["job_id"]):
            duplicates.add(row["id"])
            continue
        taken.add(key)
        keys[row["id"]] = (key, job)
    out = {"mode": "write" if write else "dry-run", "found": len(rows), "moved": 0,
           "scored": len(scored), "left_on_board": len(on_board),
           "left_duplicate": len(duplicates),
           "rows": [{"id": r["id"], "title": r.get("title"), "first_seen": r.get("first_seen"),
                     "source": r.get("source"), "tier": r.get("tier"),
                     "scored": r in scored, "on_board": r["id"] in on_board,
                     "duplicate": r["id"] in duplicates} for r in rows]}
    rows = [r for r in rows if r["id"] in keys]
    if not write:
        return out
    if not rows:
        conn.rollback()
        return out
    try:
        region = hand_roles.region_of(LOCATION, config or rc.load_config())
    except Exception:  # noqa: BLE001
        region = None
    for row in rows:
        key, job = keys[row["id"]]
        # The inbox's extractor filed the client's country as the role's
        # place. Where the place on file is a country and nothing else, it is
        # kept as the one client fact the row has.
        place = " ".join(str(row.get("location") or "").split())
        client = _json({"country": place}) if place.casefold() in COUNTRIES else None
        cur = conn.execute(
            "UPDATE opportunities SET lane = ?, source = ?, company = ?,"
            " company_id = NULL, location = ?, location_class = 'remote', region = ?,"
            " role_key = NULL, url_hash = ?, source_url = ?, freelance_job_id = ?,"
            " freelance_client = COALESCE(freelance_client, ?),"
            " freelance_alert_at = COALESCE(freelance_alert_at, first_seen),"
            # Dismissed as a role is acknowledged as an alert: the lane has no
            # dismissal, and reads no dismissed_at.
            " acknowledged_at = COALESCE(acknowledged_at, dismissed_at), dismissed_at = NULL"
            # The condition every writer carries: a role applied for, by any
            # advert of its chain, keeps what it has.
            " WHERE id = ? AND lane IS NULL AND added_at IS NULL AND " + rc.NOT_APPLIED_SQL,
            (LANE, SOURCE, CLIENT, LOCATION, region, key, job["link"], job["job_id"],
             client, row["id"]))
        out["moved"] += cur.rowcount
    conn.commit()
    return out


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(
        description="The Freelance lane's one-off move of Upwork alerts the inbox "
                    "turned into ordinary roles.")
    parser.add_argument("command", choices=("move",))
    parser.add_argument("--write", action="store_true",
                        help="move the rows. Without it nothing is written.")
    parser.add_argument("--db", metavar="PATH", help="alternate database path")
    args = parser.parse_args(argv)
    path = Path(args.db).resolve() if args.db else rc.DB_PATH
    if args.write:
        conn = rc.get_db(path)
    else:
        # Read only, as the pages open it: a dry run adds no column either.
        conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
    try:
        result = move_strays(conn, write=args.write)
    finally:
        conn.close()
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
