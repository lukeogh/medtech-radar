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
  By what it is, never by one address: the subject, and an Upwork sender, a
  forward's From line that names Upwork, or an Upwork job link in the body.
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
(14), counted from the alert's own date, closes as expired, because Radar
cannot check whether the job is still open, and an Applied row with no action
for the board's quiet days
(applications.CLOSE_DAYS, 21) closes as no reply. A stored copy of a derivable
fact is a second source of truth that would one day disagree with the first,
and this way changing the keywords re-sorts every row on file at once.

The reader is held to six real alerts (owner's follow-up, 2 Dec 2026), scrubbed,
in test/fixtures/upwork/: each in its text part, as Outlook forwards it and n8n
hands it over, and in its HTML part alone, as a redirected alert may arrive.
All six hold one job. Several jobs in one email is read the same way, a block
a job, and is held only to an invented email in the real layout. An alert the
reader cannot follow still lands as a row under its subject line, with the
fault said, so nothing is lost.

    python scripts/freelance.py move            what the one-off move would do
    python scripts/freelance.py move --write    do it
"""

from __future__ import annotations

import argparse
import hashlib
import html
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

# A real alert's HTML is tables within tables, its words broken over lines of
# source wherever the sender's tool wrapped them. It is flattened the way the
# mailbox that forwards an alert writes its own text part, so the one reader
# reads both: a run of white space is one space, a block starts a new line,
# the cells of a row sit side by side, a link is written after its words as
# <address>, and an image is its alt text in square brackets ([stars]). No
# image is fetched, and its address is not kept.
_BLOCK_TAGS = frozenset("p div br tr li h1 h2 h3 h4 h5 h6 table section article "
                        "header footer ul ol blockquote hr".split())
_CELL_TAGS = frozenset(("td", "th"))
_SKIP_TAGS = frozenset(("script", "style", "head", "title"))
_SPACES = re.compile(r"\s+")
ALT_MAX = 80


class _Flatten(HTMLParser):
    """An HTML body as lines of text, as a plain-text email would write it."""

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
        elif tag in _CELL_TAGS:
            self.parts.append("   ")
        elif tag == "a":
            self.href.append(dict(attrs).get("href") or "")
        elif tag == "img" and not self.skip:
            alt = " ".join(str(dict(attrs).get("alt") or "").split())[:ALT_MAX]
            if alt:
                self.parts.append(f"[{alt}]")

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
            self.parts.append(_SPACES.sub(" ", data))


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


def bodies(email: dict) -> list[str]:
    """The email's words in each form it was handed over in, the one to read
    first first: its HTML part, flattened, and then its text part.

    The HTML part is the alert as Upwork laid it out, whoever sent it on: a
    forward wraps it and a redirect leaves it as it was, and the reader is
    held to it in six real alerts. A text part is what some mailbox or tool
    made of that HTML, in a layout of its own. So where both are handed over
    the HTML is read first, and the text for whatever the HTML did not give.
    """
    out = []
    for part in ("body_html", "body_text"):
        if str(email.get(part) or "").strip():
            text = body_text({part: email.get(part)})
            if text.strip():
                out.append(text)
    return out or [""]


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

    Mail is Upwork's by one of three things: its sender is an upwork.com
    address, the From line a forward's wrapper keeps names Upwork, or its
    body holds a link to an Upwork job. Never by one address, so a copy
    forwarded and wrapped by any mailbox is known. Upwork's mail whose
    subject says New job alert is an alert, and the rest of it is other mail
    that never becomes a role. The word Upwork in a body is not one of the
    three: another board's alert that mentions Upwork stays on the ordinary
    path (owner's follow-up, 2 Dec).

    Every email the inbox takes passes through here first, so mail that never
    says Upwork at all, in its sender, its subject or its body, is answered
    at once and is not read any further.
    """
    if not isinstance(email, dict):
        return None
    said = " ".join(str(email.get(k) or "")
                    for k in ("from", "subject", "body_text", "body_html"))
    if "upwork" not in said.casefold():
        return None
    if not (_sender_is_upwork(email.get("from"))
            or any(_wrapped_from_upwork(text) or job_links(text) for text in bodies(email))):
        return None
    return "alert" if _ALERT_SUBJECT.search(str(email.get("subject") or "")) else "other"


# ------------------------------------------------------------------ the reader
#
# The layout read is the one Upwork sends. Six real alerts, scrubbed, are in
# test/fixtures/upwork/, and the runner holds this reader to each of them
# twice: in its text part, as Outlook forwards it and n8n hands it over, and
# in its HTML part alone, flattened above, as a redirected alert may arrive.
#
#     Posted
#     <the title><job link>                    clipped with an ellipsis
#     Hourly  •  $20.00 - $87.00               or Fixed-price  •  $1,000.00
#     <the description>… more<job link>        clipped, then the word more
#     Tag<search link> Tag<search link> +2<search link>      where it has tags
#     Payment verified
#     [verified]
#       •
#     [stars]
#     4.99  •  $36K spent  •  GBR              rating, spend, country
#     View job details<job link>
#
# A job's block runs from its title to the last line that holds its own link,
# so the footer under it is nobody's. Each thing is read by its place in the
# block, never by its look alone: the title is the words on the job's first
# link, the description is the line that ends with more on a link to the job,
# the pay is above the description, and the tags and the client's facts are
# under it. A title that reads like pay, or a description that names a rate, a
# rating or a sum spent, is then still what it is. Each pattern below is read
# against text somebody else wrote, so none may take longer than the text is
# long: no run that is tried again from every place in it, and parts are
# trimmed after a split, not by the pattern.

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
# A rating written out. A bare figure is a rating only where the alert says
# so by its place: the first figure on the line under [stars].
_RATING = re.compile(
    r"(?:\b([0-5](?:\.[0-9]{1,2})?)\s*(?:/\s*5\b|of\s+5\b|out\s+of\s+5\b|stars?\b|★)"
    r"|★\s*([0-5](?:\.[0-9]{1,2})?)"
    r"|\brating\b[^\n0-9]{0,20}([0-5](?:\.[0-9]{1,2})?))", re.IGNORECASE)
_BARE_RATING = re.compile(r"^[0-5](?:\.[0-9]{1,2})?$")
_STARS = "[stars]"
_SKILLS_LINE = re.compile(r"^\s*skills?(?:\s+and\s+expertise)?\s*:\s*(.+)$", re.IGNORECASE)
_SPLIT_SKILLS = re.compile(r"\||•|·|,|;")
_BULLETS = re.compile(r"\||•|·")
_COUNT_TAG = re.compile(r"^\+\s?[0-9]{1,3}$")
_HEADER_LINE = re.compile(r"^[ \t>*_]*(from|sent|to|cc|bcc|subject|date|reply-to)\s*:",
                          re.IGNORECASE)
_GENERIC = re.compile(
    r"^(posted|view|view job|view job details|job details|view job posting|view job post|"
    r"see job|open job|apply|apply now|see more|more|read more|learn more|view more|"
    r"view all jobs?|see all jobs?|view in browser|click here|here|unsubscribe|"
    r"manage (?:your )?(?:alerts?|alert preferences|notifications?|preferences|settings)|"
    r"privacy policy|terms of (?:service|use)|help)\W*$", re.IGNORECASE)
_MARKDOWN_LINK = re.compile(
    r"\[([^\]\[\n]{1,300})\]\(\s*<?(https?://[^\s()<>\[\]]+)>?\s*\)")
_ANGLE_LINK = re.compile(r"<\s*https?://[^<>\s]*\s*>")
_LINK_TOKEN = re.compile(r"<\s*(https?://[^<>\s]*)\s*>")
_BRACKETED = re.compile(r"\[[^\]\[\n]{0,80}\]")
_MORE = re.compile(r"\bmore\W*$", re.IGNORECASE)
RATE_NOT_SET = "Rate not set"


def _amount(digits, suffix) -> float | None:
    try:
        value = float(str(digits).replace(",", ""))
    except (TypeError, ValueError):
        return None
    value *= {"k": 1_000, "m": 1_000_000}.get(str(suffix or "").lower(), 1)
    return value if 0 < value <= 100_000_000 else None


def _is_nought(digits) -> bool:
    try:
        return float(str(digits).replace(",", "")) == 0
    except (TypeError, ValueError):
        return False


def read_pay(text: str) -> dict:
    """The pay a block of an alert states: fixed price or hourly, the amount
    or range and its currency, and the words as written. Empty where it states
    none the reader knows. Hourly is looked for first, because an hourly line
    can name a budget too.

    A rate of nought ("Hourly  •  $0.00 - $0.00") is what an alert shows where
    the client set no rate. It comes back with its period, no figure and
    rate_not_set, and no nought is ever kept or shown.
    """
    for period, patterns in (("hour", (_HOURLY_A, _HOURLY_B)),
                             (rc.FIXED_PERIOD, (_FIXED_A, _FIXED_B))):
        for pattern in patterns:
            found = pattern.search(text)
            if not found:
                continue
            groups = found.groups()
            figures = [(groups[1], groups[2])]
            if len(groups) > 3:
                # A range's second figure, in whichever of its two forms it came.
                figures.append((groups[3], groups[4]) if groups[3] else (groups[5], groups[6]))
            figures = [(digits, suffix) for digits, suffix in figures if digits]
            real = [value for value in (_amount(d, s) for d, s in figures) if value]
            if not real:
                if any(_is_nought(d) for d, _s in figures):
                    return {"pay_currency": _SIGNS[groups[0]], "pay_period": period,
                            "pay_min": None, "pay_max": None, "pay_text": None,
                            "rate_not_set": True}
                continue
            return {"pay_currency": _SIGNS[groups[0]], "pay_period": period,
                    "pay_min": min(real), "pay_max": max(real),
                    "pay_text": " ".join(found.group(0).split())[:PAY_TEXT_MAX]}
    return {}


def _plain(line: str) -> str:
    """A line without its links, as the words beside them."""
    line = _MARKDOWN_LINK.sub(lambda m: m.group(1), line)
    line = _ANGLE_LINK.sub(" ", line)
    line = _URL.sub(" ", line)
    return " ".join(line.replace("*", " ").split()).strip(" -|>")


def _linked(line: str) -> tuple[list, str]:
    """A line as its links, each with the words that stand before it, and the
    words left after the last: ([(words, address)], tail). A tag line is read
    with it: Name<address> Name<address>."""
    items, pos = [], 0
    for found in _LINK_TOKEN.finditer(line):
        items.append((line[pos:found.start()], unwrap(found.group(1))))
        pos = found.end()
    return items, line[pos:]


def _is_search_link(url) -> bool:
    """A link to an Upwork search, which is what a skill tag is."""
    if not is_upwork_link(url) or is_job_link(url):
        return False
    try:
        return "/search/" in unquote(urlsplit(str(url)).path).lower() + "/"
    except ValueError:
        return False


def _is_tag_line(line: str) -> bool:
    items, tail = _linked(line)
    return bool(items) and not tail.strip() and all(_is_search_link(u) for _w, u in items)


def _is_marker(words: str) -> bool:
    """A line that is only what an image left behind, its alt text in square
    brackets, and the bullets between: [verified], [stars], a lone bullet."""
    return bool(words) and not _BRACKETED.sub("", words).strip(" •·|\t")


_FACT_LINE_MAX = 90      # a pay line or a client facts line is a short one


def _is_pay_line(words: str) -> bool:
    return len(words) <= _FACT_LINE_MAX and bool(read_pay(words))


def _is_client_line(words: str) -> bool:
    """A line of client facts: short, and it names the payment, the spend or
    the rating."""
    if len(words) > _FACT_LINE_MAX:
        return False
    return bool(_PAYMENT.search(words) or _SPENT.search(words) or _RATING.search(words))


def read_client(lines: list[str]) -> dict:
    """The client facts a block shows: payment verified or not, the rating,
    the spend and the country, each as the alert writes it. Only the facts
    found are in the answer, and only a short line of client facts is read
    for them, so a description that names a figure is not.

    The rating, the spend and the country share one line, parted by bullets,
    under the [stars] image: the rating is its first figure, the spend the
    part that says spent, and the country its last part, taken as written,
    whatever it is (GBR, United States). No list of countries is consulted.
    Where a block has that image, the line under it is the only one read for
    the three, so no other short line that names a figure stands in for it.
    A block without the image is read by what its short lines say.
    """
    out: dict = {}
    worded = [words for words in (_plain(line) for line in lines) if words]
    by_place = any(_STARS in words.casefold() for words in worded
                   if len(words) <= _FACT_LINE_MAX)
    starred = False
    for words in worded:
        if len(words) > _FACT_LINE_MAX:
            starred = False
            continue
        found = _PAYMENT.search(words)
        if found and "payment_verified" not in out:
            out["payment_verified"] = not found.group(1)
        if _is_marker(words):
            starred = starred or _STARS in words.casefold()
            continue
        # The image and its line stand side by side where a mailbox writes a
        # row of cells as one line.
        here = starred or _STARS in words.casefold()
        if here or (not by_place and (_SPENT.search(words) or _RATING.search(words))):
            _facts(out, [part.strip() for part in _BULLETS.split(_BRACKETED.sub(" ", words))],
                   here)
        starred = False
    return out


def _facts(out: dict, parts: list[str], starred: bool) -> None:
    """One line of client facts, part by part, into out."""
    parts = [part for part in parts if part]
    taken = set()
    for n, part in enumerate(parts):
        spent = _SPENT.search(part)
        if spent:
            out.setdefault("spend", "".join(spent.group(1).split())[:FACT_MAX])
            taken.add(n)
        elif _PAYMENT.search(part):
            taken.add(n)
        elif _BARE_RATING.match(part) and (starred or len(parts) > 1):
            out.setdefault("rating", part)
            taken.add(n)
        else:
            rated = _RATING.search(part)
            if rated:
                out.setdefault("rating", next(g for g in rated.groups() if g))
                taken.add(n)
    last = len(parts) - 1
    if (len(parts) > 1 and last not in taken and any(ch.isalpha() for ch in parts[last])
            and not any(ch.isdigit() for ch in parts[last])):
        out.setdefault("country", parts[last][:FACT_MAX])


def _tags(names) -> list[str]:
    """Skill tags in their order, each once, as many as one job may hold. A
    count of the tags not shown (+2) is not a tag. The tags kept are counted
    as they are found, and a tag is looked up in a set: a line of thousands is
    read once, not once for each."""
    out, seen = [], set()
    for name in names:
        word = " ".join(str(name).split())[:SKILL_MAX]
        if not word or word in seen or _COUNT_TAG.match(word):
            continue
        seen.add(word)
        out.append(word)
        if len(out) >= SKILLS_MAX:
            break
    return out


def read_skills(lines: list[str]) -> list[str]:
    """The skill tags a block shows, in its order: the line whose every link
    is an Upwork search, each tag the words before its link. Where an alert
    writes them as a Skills line instead, that line."""
    for line in lines:
        if _is_tag_line(line):
            return _tags(words for words, _url in _linked(line)[0])
    for line in lines:
        found = _SKILLS_LINE.match(_plain(line))
        if found:
            return _tags(_SPLIT_SKILLS.split(found.group(1)))
    return []


def _generic(line: str) -> bool:
    """A link's words that name no job: View job details and the like."""
    return bool(_GENERIC.match(_plain(line)))


def _names_job(line: str) -> bool:
    """A link's own words, where they name a job. The alert puts a job's
    first link on its title, so the words on that link are the title by their
    place, whatever they look like: a title that reads like pay or like
    client facts ("QA/RA consultant, $60/hr", "5 star technical writer for
    IFUs"), or is two letters long, is the title all the same. Only words
    that name no job are not one: a wrapper's header line, what an image left
    behind, and the words every alert puts on a link (View job details)."""
    words = _plain(line)
    return (bool(words) and len(words) <= TITLE_MAX and not _GENERIC.match(words)
            and not _HEADER_LINE.match(line) and not _is_marker(words)
            and any(ch.isalnum() for ch in words))


def _titleish(line: str) -> bool:
    """A line that reads as a title, for the line above a link whose own
    words name no job. There is no place to go by there, so it is told by its
    look."""
    words = _plain(line)
    return (3 <= len(words) <= TITLE_MAX and not _GENERIC.match(words)
            and not _HEADER_LINE.match(line) and not _is_marker(words)
            and not _is_pay_line(words) and not _is_client_line(words)
            and not _SKILLS_LINE.match(words) and any(ch.isalpha() for ch in words))


def _title_at(lines: list[str], at: int, floor: int) -> tuple[str, int]:
    """(the title as the body gives it, the line it is on) for the job whose
    first link is on lines[at]. floor is the first line that can be this
    job's, the line after the job before it.

    The link sits on the title's own words, and that line is both, whatever
    the words look like. Where the link's words name no job (View job
    details), the title is the nearest line above it that reads as one, no
    more than two lines up. No title comes back as "", on the link's line.
    """
    if _names_job(lines[at]):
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
    return "", at


# The subject of an alert carries the job's title too, after its own words and
# whatever a forward put in front of them. It is often the longer of the two:
# the body clips sooner.
_SUBJECT_TITLE = re.compile(
    r"^(?:(?:fw|fwd|re|tr|wg)\s?:\s?)*new\s+job\s+alert\s?:?\s?(.*)$", re.IGNORECASE)
_ENTITY = re.compile(r"&(?:[A-Za-z][A-Za-z0-9]{1,10}|#[0-9]{1,7}|#[xX][0-9A-Fa-f]{1,6});")
_CLIPS = ("…", "...")


def unescaped(text) -> str:
    """Text with a mail client's leftover escapes read back: &amp; is an
    ampersand again. Only a whole escape, with its semicolon, is read."""
    text = str(text or "")
    for _ in range(2):
        again = _ENTITY.sub(lambda found: html.unescape(found.group(0)), text)
        if again == text:
            break
        text = again
    return text


def subject_title(subject) -> str:
    """The job title a subject line carries, unescaped, or nothing."""
    found = _SUBJECT_TITLE.match(" ".join(clean(subject).split()))
    return " ".join(unescaped(found.group(1)).split())[:TITLE_MAX] if found else ""


def _core(title: str) -> str:
    """A title without the mark that says it was clipped, for comparing."""
    title = title.strip()
    for clip in _CLIPS:
        if title.endswith(clip):
            title = title[:-len(clip)]
    return " ".join(title.casefold().split())


def _clipped(title: str) -> bool:
    return str(title or "").rstrip().endswith(_CLIPS)


def _same_title(body: str, subject: str) -> bool:
    """True where the subject's title is the body's with more of it showing:
    one title, clipped at two places."""
    a, b = _core(body), _core(subject)
    return bool(a) and len(b) > len(a) and b.startswith(a)


def best_title(body: str, subject: str) -> str:
    """The longer of the body's title and the subject's, where they are the
    same title clipped at two places. Its clip mark is kept as it is written,
    and nothing is completed. A subject that names some other job changes
    nothing."""
    body = " ".join(unescaped(body).split())
    if not subject or not body:
        return body
    return subject if _same_title(body, subject) else body


def _subject_owner(titles: list[str], named: str) -> int | None:
    """Which of an email's jobs the subject's title belongs to, or None.

    In an email with one job, that job. In an email with several, the one
    job whose title the body clips and the subject shows more of. No job
    where two could be it, and none whose title the body gives whole and
    which merely begins as the subject does: a longer title is never given
    to a job on a guess.
    """
    if not named or not titles:
        return None
    if len(titles) == 1:
        return 0
    could = [n for n, title in enumerate(titles)
             if _clipped(title) and _same_title(unescaped(title), named)]
    return could[0] if len(could) == 1 else None


def _description_at(lines: list[str], key, title: str) -> int | None:
    """Which line of a block is the job's description, as Upwork writes it:
    the one that ends with the word more on a link to the job itself. None
    where no line does."""
    for n, line in enumerate(lines):
        items, _tail = _linked(line)
        if not any((job_id_of(url) or job_link(url)) == key for _w, url in items):
            continue
        words = _plain(line)
        if _MORE.search(words) and not _GENERIC.match(words):
            text = _MORE.sub("", words).strip()
            if text and text != title:
                return n
    return None


def _pay_in(lines: list[str]) -> dict:
    """The pay a run of lines states: what the first of its short lines that
    states one says. Each line is read by itself and never the run as one
    text, so a rate named further down is not the job's. Fixed-price $1,000
    above a description that says a freelancer was paid $40/hr is a fixed
    price."""
    for line in lines:
        words = _plain(line)
        if words and len(words) <= _FACT_LINE_MAX:
            pay = read_pay(words)
            if pay:
                return pay
    return {}


def _read_block(rest: list[str], key, title: str) -> tuple:
    """What one job's block shows under its title: (pay, skill tags, client
    facts, description).

    Each is read where the alert puts it. The description is the line that
    ends with more on the job's own link, as written and as clipped. The pay
    is above it, and the tags and the client's facts are under it, so nothing
    a description says, a rate or a rating or a sum spent, is read as the
    job's pay or as its client's facts. A block with no such line is not laid
    out as Upwork lays one out: its short lines are read for what they say,
    and its description is its longest run of ordinary lines.
    """
    at = _description_at(rest, key, title)
    if at is None:
        return _pay_in(rest), read_skills(rest), read_client(rest), _longest_run(rest, title)
    under = rest[at + 1:]
    words = _MORE.sub("", _plain(rest[at])).strip()
    return _pay_in(rest[:at]), read_skills(under), read_client(under), words[:SNIPPET_MAX]


def _longest_run(lines: list[str], title: str) -> str:
    """A block's longest run of ordinary lines, which is its description
    where no line says so by ending with more. Nothing under forty characters
    is one."""
    best, run = "", []
    for line in lines + [""]:
        words = _plain(line)
        ordinary = (words and words != title and not _HEADER_LINE.match(line)
                    and not _GENERIC.match(words) and not _SKILLS_LINE.match(words)
                    and not _is_marker(words) and not _is_pay_line(words)
                    and not _is_client_line(words) and not _is_tag_line(line))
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
    clean_text = re.sub(r"\s+at\s+", " ", text, flags=re.IGNORECASE)
    clean_text = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", clean_text)
    clean_text, zone = _zone_off(clean_text)
    # As Outlook, Gmail and Apple Mail each write the date of the original in
    # the wrapper of a forward, in the forms a UK or a US mailbox uses.
    for fmt in ("%A, %B %d, %Y %I:%M %p", "%A, %d %B %Y %H:%M", "%A %d %B %Y %H:%M",
                "%d %B %Y %H:%M", "%a, %d %b %Y %H:%M", "%a %d %b %Y %H:%M",
                "%d %b %Y %H:%M", "%B %d, %Y %I:%M %p", "%d/%m/%Y %H:%M",
                "%a, %b %d, %Y %I:%M %p", "%b %d, %Y %I:%M %p", "%d %B %Y %H:%M:%S",
                "%B %d, %Y %I:%M:%S %p", "%A, %d %B %Y %H:%M:%S", "%a, %d %b %Y %H:%M:%S"):
        try:
            moment = datetime.strptime(clean_text, fmt)
        except ValueError:
            continue
        return moment.replace(tzinfo=zone) if zone is not None else moment
    return None


_ZONE = re.compile(r"\s(GMT|UTC|UT|BST|[A-Z]{2,5})(?:([+-])([0-9]{1,2})(?::?([0-9]{2}))?)?$")


def _zone_off(text: str):
    """(a date's words without the zone at their end, the zone, or None where
    they name none). GMT, UTC and BST are known, with or without hours after
    them (GMT+1). Any other zone's letters are taken off and the time read as
    UTC: hours out at most, which is nearer than no date at all."""
    found = _ZONE.search(text)
    if not found or found.group(1) in ("AM", "PM"):
        return text, None
    word, sign, hours, minutes = found.groups()
    offset = 60 if word == "BST" else 0
    if sign and word in ("GMT", "UTC", "UT"):
        offset = min(int(hours), 14) * 60 + min(int(minutes or 0), 59)
        offset = -offset if sign == "-" else offset
    return text[:found.start()], timezone(timedelta(minutes=offset))


_SENT_LINE = re.compile(r"^[ \t>*_]*(?:Sent|Date):[ \t*_]*(.+)$", re.IGNORECASE)


def alert_date(email: dict, text, now: str) -> str:
    """The alert's own date: the date its wrapper gives for the original
    where it was forwarded (the Sent or Date line under the From line that
    names Upwork), else the email's own date, else now. Never later than
    now. text is the email's body, or each of its bodies, the first to give a
    wrapper's date being the one believed."""
    ceiling = _parse_date(now) or datetime.now(timezone.utc)
    found = None
    for body in ([text] if isinstance(text, str) else list(text or [])):
        found = _wrapper_date(body)
        if found:
            break
    found = found or _parse_date(email.get("date")) or ceiling
    if found.tzinfo is None:
        found = found.replace(tzinfo=timezone.utc)
    return _iso(min(found, ceiling))


def _wrapper_date(text: str) -> datetime | None:
    """The date a forward's wrapper gives for the original, or None."""
    lines = str(text or "").split("\n")
    found = None
    for i, line in enumerate(lines):
        from_line = _FROM_LINE.match(line)
        if not (from_line and "upwork" in from_line.group(1).lower()):
            continue
        seen = 0
        for near in lines[i + 1:i + 12]:
            if not near.strip():
                continue
            seen += 1
            sent = _SENT_LINE.match(near)
            if sent:
                found = _parse_date(sent.group(1))
                break
            if seen >= 5:
                break
        if found:
            break
    return found


def _fill(job: dict, other: dict) -> dict:
    """One reading of a job, with whatever it does not say taken from another
    reading of the same job: the HTML part's reading and the text part's.
    Nothing it says is replaced. A reading with a fault gives way to one
    without."""
    if job.get("fault") and not other.get("fault"):
        job, other = other, job
    out = dict(job)
    if not out.get("pay_period") and other.get("pay_period"):
        for key in ("pay_currency", "pay_period", "pay_min", "pay_max", "pay_text", "rate_not_set"):
            if key in other:
                out[key] = other[key]
    if not out.get("skills"):
        out["skills"] = list(other.get("skills") or [])
    out["client"] = {**(other.get("client") or {}), **(out.get("client") or {})}
    if not out.get("snippet"):
        out["snippet"] = other.get("snippet") or ""
    return out


def read_alert(email: dict, now: str | None = None) -> dict:
    """The jobs one Upwork alert holds, read in code.

    {"jobs": [...], "alert_at": the alert's own date, "subject": its subject
    line}. Each job has its link (the job's own address) and its Upwork job
    id where the link carries one, and, where the reader found them, its
    title, pay, snippet, skill tags and client facts. A job whose title was
    not found carries fault in place of a title, and an alert with no job
    link at all gives one job with a fault and no link, so the caller always
    has a row to keep.

    An alert is a run of job blocks, one a job, told apart by their job
    links. A job's title is on the line of its first link, and its block
    runs from there to the last line that holds its own link (View job
    details), or to the next job where it has only the one. The title is the
    longer of the body's and the subject's, which are the same title clipped
    at two places. Lines above the first job are the forwarding wrapper and
    the greeting, and lines under the last are the footer.

    Where the email was handed over with its HTML part and its text part
    both, the HTML is read first and the text for what the HTML did not give:
    a job the HTML does not hold, and whatever of a job it does not say.
    """
    now = now or rc.now_iso()
    subject = " ".join(unescaped(clean(email.get("subject"))).split())[:TITLE_MAX]
    named = subject_title(email.get("subject"))
    texts = bodies(email)
    out = {"jobs": [], "alert_at": alert_date(email, texts, now), "subject": subject}
    jobs: dict[str, dict] = {}
    for text in texts:
        for key, job in _read_body(text, named):
            if key in jobs:
                jobs[key] = _fill(jobs[key], job)
            elif len(jobs) < JOBS_MAX:
                jobs[key] = job
    out["jobs"] = list(jobs.values()) or [{"fault": FAULT_NO_LINK}]
    return out


def _read_body(text: str, named: str) -> list[tuple[str, dict]]:
    """The jobs one body of an alert holds, in its order, each with the key
    that tells it from the others: its job id, or its link. named is the
    title the subject carries."""
    lines = text.split("\n")
    # Each job's first and last line, by its link, in the order the email gives them.
    order: list[str] = []
    spots: dict[str, list[int]] = {}
    urls: dict[str, str] = {}
    for i, line in enumerate(lines):
        for url in links_in(line):
            if not is_job_link(url):
                continue
            key = job_id_of(url) or job_link(url)
            if key in spots:
                spots[key][1] = i
            elif len(order) < JOBS_MAX:
                spots[key] = [i, i]
                urls[key] = url
                order.append(key)
    found = []
    for n, key in enumerate(order):
        at = spots[key][0]
        # The lines above a job's link are its own only down to where the
        # job before it ended.
        floor = min(spots[order[n - 1]][1], at - 1) + 1 if n else 0
        found.append(_title_at(lines, at, floor))
    owner = _subject_owner([title for title, _line in found], named)
    # What a block shows is read once. Where an email puts several jobs' links
    # on one line they share its block, which is not read again for each.
    shown: dict = {}
    out = []
    for n, key in enumerate(order):
        first, last = spots[key]
        in_body, start = found[n]
        ahead = found[n + 1][1] if n + 1 < len(order) else len(lines)
        end = last + 1 if last > first else max(ahead, first + 1)
        if ahead > first:
            end = min(end, ahead)
        elif n + 1 < len(order):
            # The next job's link is on this job's own line: the line is all
            # either has. No two blocks ever hold the same line, so an email
            # is read once however its links are laid out.
            end = first + 1
        title = " ".join(unescaped(in_body).split())
        if n == owner:
            title = best_title(in_body, named) or named
        span = (start, end, key if last > first else None)
        if span not in shown:
            shown[span] = _read_block(lines[start + 1:end], key, in_body)
        pay, skills, client, snippet = shown[span]
        job = {"link": job_link(urls[key]), "job_id": job_id_of(urls[key])}
        if title:
            job["title"] = title[:TITLE_MAX]
        else:
            job["fault"] = FAULT_NO_TITLE
        job.update(pay)
        job["skills"] = list(skills)
        job["client"] = dict(client)
        job["snippet"] = snippet
        out.append((key, job))
    return out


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


def _see_again(conn, row_id: int, job: dict, now: str, alert_at: str | None = None) -> None:
    """A second sighting of a job the lane holds: the date and the count, and
    whatever the first alert did not say. Nothing it said is replaced, and no
    stamp moves. A row the first alert could not be read into a title for,
    kept under its subject line with the fault said, takes this alert's title
    and is a fault no more.

    The alert's own date is the earliest one known. A row the one-off move
    made stands in with the day Radar stored it, until its own alert is read
    again and says when it was sent."""
    held = conn.execute(
        "SELECT freelance_client, freelance_fault, pay_period, pay_min, pay_max"
        " FROM opportunities WHERE id = ? AND lane = ?", (row_id, LANE)).fetchone()
    if held is None:
        return
    # A client fact the row lacks is added. One it has stays as it is.
    client = {**(job.get("client") or {}), **client_of(held)}
    conn.execute(
        "UPDATE opportunities SET last_seen = ?, seen_count = seen_count + 1,"
        " freelance_snippet = COALESCE(freelance_snippet, ?),"
        " freelance_skills = COALESCE(freelance_skills, ?),"
        " freelance_client = ?,"
        " freelance_alert_at = MIN(COALESCE(freelance_alert_at, ?), ?)"
        " WHERE id = ? AND lane = ?",
        (now, _kept(job.get("snippet")), _json(job.get("skills")), _json(client),
         alert_at or now, alert_at or now, row_id, LANE))
    if held["pay_min"] is None and held["pay_max"] is None:
        # The pay is one fact kept in five columns, taken whole or not at
        # all. A row with no figure takes this alert's: a row the inbox's old
        # path made holds an empty currency and period where it read none,
        # which a column-by-column fill would leave beside the new figures.
        if job.get("pay_min") is not None:
            conn.execute(
                "UPDATE opportunities SET pay_currency = ?, pay_period = ?, pay_min = ?, pay_max = ?,"
                " salary_rate = CASE WHEN COALESCE(salary_rate, '') = '' THEN ? ELSE salary_rate END"
                " WHERE id = ? AND lane = ? AND pay_min IS NULL AND pay_max IS NULL",
                (job.get("pay_currency"), job.get("pay_period"), job.get("pay_min"),
                 job.get("pay_max"), _kept(job.get("pay_text")), row_id, LANE))
        elif job.get("rate_not_set") and not held["pay_period"]:
            # It said nothing of pay before, and this alert says the client set no rate.
            conn.execute(
                "UPDATE opportunities SET pay_currency = ?, pay_period = ?"
                " WHERE id = ? AND lane = ? AND pay_min IS NULL AND pay_max IS NULL",
                (job.get("pay_currency"), job.get("pay_period"), row_id, LANE))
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
            _see_again(conn, held["id"], job, now, read["alert_at"])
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


# Keywords are matched as whole words, whatever the capitals, with hyphens and
# slashes read as spaces: IVD is not found inside IVDR, MDR is not found
# inside a longer word, and ISO-13485 and QMS/ISO are read as their words.
_AS_SPACES = str.maketrans({ch: " " for ch in "-/‐‑‒–—"})


def _folded(text) -> str:
    return " ".join(str(text or "").translate(_AS_SPACES).casefold().split())


def keyword_patterns(keywords) -> list:
    """Each keyword with the pattern that finds it as whole words:
    [(the keyword as written, pattern)]."""
    out = []
    for word in keywords or ():
        if isinstance(word, tuple):
            out.append(word)
            continue
        needle = _folded(word)
        if needle:
            out.append((str(word), re.compile(r"(?<!\w)" + re.escape(needle) + r"(?!\w)")))
    return out


def keyword_hit(row, keywords) -> str | None:
    """The first keyword found in the row's title, snippet or skill tags, as
    whole words and whatever the capitals, or None. keywords is the list as
    written, or keyword_patterns of it where many rows are sorted at once."""
    hay = _folded("\n".join([str(_field(row, "title") or ""),
                             str(_field(row, "freelance_snippet") or "")]
                            + skills_of(row)))
    for word, pattern in keyword_patterns(keywords):
        if pattern.search(hay):
            return word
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
    with no action, counted from the later of the day applied and the owner's
    last action, and a New or Other row closes as expired after expire_days
    with none, counted from the later of the alert's own date and the owner's
    last action. The alert's own date, not the day Radar stored the row: an
    old alert forwarded by hand today is as old as it was (owner's follow-up,
    2 Dec).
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
    arrived = _moment(alert_at(row)) or moment
    if _field(row, "freelance_fault"):
        # An alert Radar could not read is Radar's own business to show, and
        # waits its days from the day Radar took it, whatever date it bears.
        # Counted from its own date, an old alert that could not be read would
        # be closed as expired the moment it arrived, and nobody told.
        arrived = _moment(_field(row, "first_seen")) or arrived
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
    words = keyword_patterns(prefs["keywords"])
    groups: dict = {key: [] for key, _word in GROUPS}
    for raw in rows or []:
        row = dict(raw)
        if not is_freelance(row):
            continue
        row["_state"] = state_of(row, words, now, prefs["expire_days"])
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


def _day_words(moment: datetime, today: datetime) -> str:
    """29 Nov, and the year with it where it is not this year's."""
    words = f"{moment.day} {moment.strftime('%b')}"
    return words if moment.year == today.year else f"{words} {moment.year}"


def alert_watch(rows, prefs: dict | None = None, now: str | None = None) -> dict:
    """The lane's fact for Radar's health: the date of the last Upwork alert
    on file, by the alert's own date, said as a fact, and late once none has
    arrived for freelance_no_alert_days (21).

    {"last": its date or None, "words": "Last Upwork alert 29 Nov" or "No
    Upwork alert yet", "days": whole days since, "limit": the days allowed,
    "late": True once they have passed}. A lane no alert has ever reached is
    not late: there is nothing yet to have stopped.
    """
    prefs = prefs or rc.read_freelance_prefs()
    limit = int(prefs.get("no_alert_days") or rc.DEFAULT_FREELANCE_NO_ALERT_DAYS)
    today = _moment(now or rc.now_iso()) or datetime.now(timezone.utc)
    dates = [m for m in (_moment(alert_at(r)) for r in rows or [] if is_freelance(r)) if m]
    if not dates:
        return {"last": None, "words": "No Upwork alert yet", "days": None,
                "limit": limit, "late": False}
    last = min(max(dates), today)
    days = (today - last).days
    return {"last": _iso(last), "words": f"Last Upwork alert {_day_words(last, today)}",
            "days": days, "limit": limit, "late": days >= limit}


# ------------------------------------------------------------------ the money

_FIGURE = re.compile(r"[0-9][0-9,]*(?:\.[0-9]+)?")


def _pay_words(row) -> str:
    """The pay words the alert gave, where no figure was read from them. Words
    whose every figure is nought say the client set no rate, and are never
    shown as they are."""
    words = " ".join(str(_field(row, "salary_rate") or "").split())
    figures = _FIGURE.findall(words[:PAY_TEXT_MAX * 2])
    if figures and all(_is_nought(figure) for figure in figures):
        return RATE_NOT_SET
    return words


def rate_not_set(row) -> bool:
    """True where the alert showed a rate of nought, which is what it shows
    when the client set none: the row holds how the job pays, hourly or fixed
    price, and no figure."""
    if _field(row, "pay_min") is not None or _field(row, "pay_max") is not None:
        return False
    words = str(_field(row, "salary_rate") or "").strip()
    if words:
        return _pay_words(row) == RATE_NOT_SET
    return _field(row, "pay_period") in ("hour", rc.FIXED_PERIOD)


def money_of(row, config: dict | None = None, money: dict | None = None) -> dict:
    """What the money card says of one row, by the conversion Add a role uses
    (radar_common.gate_pay, about_words), with Upwork's fee at the Settings
    figure taken off. {"written": the amount as written, "about": what is left
    in pounds, to the nearest £5, an hourly rate as a day, "check": True where
    the currency has no exchange rate set, "text": the pay words the alert
    gave where no figure was read}. No pass, fail or floor is said: the
    floors passed in are not read by anything shown.

    Where the client set no rate the text is Rate not set, with nothing
    written, no conversion and no pounds: a nought is never shown.
    """
    if rate_not_set(row):
        return {"written": "", "about": "", "check": False, "text": RATE_NOT_SET}
    money = money if money is not None else rc.read_money_prefs(config)
    pay = rc.gate_pay(_field(row, "pay_currency"), _field(row, "pay_period"),
                      _field(row, "pay_min"), _field(row, "pay_max"),
                      {"day": 0.0, "salary": 0.0}, config, money=money,
                      fee=money.get("fee"))
    written = pay.get("written") or ""
    out = {"written": written, "about": "", "check": pay.get("band") == "unconverted",
           "text": _pay_words(row)}
    if pay.get("figure") is not None:
        out["about"] = rc.about_words(pay, SOURCE_WORD)
    return out


def money_words(row) -> str:
    """The row's money: "$1,000 fixed", "$60 to $90 an hour", Rate not set
    where the client set none, or the pay words the alert gave where no
    figure was read, or nothing."""
    if rate_not_set(row):
        return RATE_NOT_SET
    words = rc.rate_as_written(_field(row, "pay_currency"), _field(row, "pay_period"),
                               _field(row, "pay_min"), _field(row, "pay_max"))
    return words or _pay_words(row)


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
    and the day Radar stored it standing in for the alert's own date. A
    stray Luke dismissed is moved acknowledged, so it arrives in Closed and
    not in New. The snippet, the skills and the client facts were never kept.
    They arrive, as the alert writes them, when its own alert is read again,
    and its date becomes the alert's own. The place the inbox's extractor
    filed is not carried over as the client's country: it was the fast
    model's reading, and the alert's own word (GBR) would then never replace
    it.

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
        cur = conn.execute(
            "UPDATE opportunities SET lane = ?, source = ?, company = ?,"
            " company_id = NULL, location = ?, location_class = 'remote', region = ?,"
            " role_key = NULL, url_hash = ?, source_url = ?, freelance_job_id = ?,"
            " freelance_alert_at = COALESCE(freelance_alert_at, first_seen),"
            # Dismissed as a role is acknowledged as an alert: the lane has no
            # dismissal, and reads no dismissed_at.
            " acknowledged_at = COALESCE(acknowledged_at, dismissed_at), dismissed_at = NULL"
            # The condition every writer carries: a role applied for, by any
            # advert of its chain, keeps what it has.
            " WHERE id = ? AND lane IS NULL AND added_at IS NULL AND " + rc.NOT_APPLIED_SQL,
            (LANE, SOURCE, CLIENT, LOCATION, region, key, job["link"], job["job_id"],
             row["id"]))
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
