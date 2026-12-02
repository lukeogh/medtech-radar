#!/usr/bin/env python
"""Turn a saved Upwork email into a scrubbed fixture for run_freelance_test.py.

    python -I test/make_upwork_fixture.py alert.eml --name hourly-four-tags --seq 2 \\
        --scrub "Full Name=Alex Rennie" --scrub "Firstname=Alex" \\
        --scrub "A Company=Ashdown Diagnostics" \\
        --covers "one job" --covers hourly --covers forwarded

Reads an .eml file (Gmail or Outlook: open the message, the three-dot menu,
Download or Save), scrubs it, and writes test/fixtures/upwork/<name>.json. The
fixture holds the email as n8n's Pack Email node hands it to process_email.py
(the plain-text part where the email has one, else the HTML), the HTML part by
itself, so the reader can be held to it alone, and what the reader in
scripts/freelance.py makes of the email as its expected reading.

The repository is public. What is scrubbed, with the layout and every odd
character left exactly as it was (owner's follow-up, 2 Dec 2026):
  - every Upwork job id, changed to invented digits of the same length, the
    same id always to the same one. --seq keeps two fixtures' ids apart. An
    id inside a wrapped link, where its ~ is written %7E, is changed too.
  - the tracking values in links, frkscc and email_uid, each changed to an
    invented value of the same length, in a link and in a wrapped link alike.
    The link, its path and its other parameters stay, so the layout is the
    real one.
  - the address of a tracking image, wherever a page fetches one from: a
    src, a background, or a url() in its styles. It becomes an invented one.
  - what an Outlook Safe Links wrapper adds to a link, its data and sdata.
  - every email address, one written name%40host among them. Upwork's own
    keep their shape on a domain that is not real (upwork.example), and any
    other becomes personN@scrubbed.example.
  - the sentence at an alert's foot that says why it was sent (You received
    this email because ...), which says something of the recipient's account.
    It becomes one that says nothing the alert does not say of itself already:
    because of your alert settings. The line stays where it was.
  - each --scrub "find=replace", capitals ignored, whole words only. Give the
    owner's full name, first name and surname, and any company a description
    names, with one of the invented companies the other fixtures use.

THE RESULT MUST BE READ BEFORE IT IS COMMITTED. This helper cannot know every
place a name hides: a name is only ever changed by a --scrub. It says what it
found left over, and the run fails while anything is: an id, a tracking value
or an address it could not change, a long value of forty characters or more
that came through as it was, a greeting (Hi Name,) whose name no --scrub
replaced, and a reason for sending it could not change. It writes
"confirmed": false, and the runner fails on the fixture
until a person has compared its expected reading with the email and set that
to true.

An email is somebody else's text. Run this with python -I, from outside the
folder the email is in. It reads the one file named and writes the one
fixture. No network, no model.
"""

from __future__ import annotations

import argparse
import email
import email.policy
import json
import re
import sys
from pathlib import Path

TEST_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TEST_DIR.parent / "scripts"))

import freelance  # noqa: E402

OUT_DIR = TEST_DIR / "fixtures" / "upwork"
COVERS = ("one job", "several jobs", "fixed", "hourly", "rate not set", "forwarded",
          "safe links", "clipped title", "tags", "no tags", "not an alert")
JOB_KEYS = ("title", "link", "job_id", "pay_currency", "pay_period", "pay_min", "pay_max",
            "pay_text", "rate_not_set", "snippet", "skills", "client", "fault")
TEXT_MAX, HTML_MAX = 16000, 60000          # what the workflow's Pack Email node hands over
# An address, its @ written out or as %40, the way a link carries one.
_ADDRESS = re.compile(r"[A-Za-z0-9._%+=-]+(?:@|%40)[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
_NOT_ADDRESSES = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp")     # logo@2x.png
# A job id after its ~, or after %7E where a wrapper wrote the link out again.
_JOB_ID = re.compile(r"(?:(?<=~)|(?<=%7E))0[0-9][0-9a-z]{6,40}", re.IGNORECASE)
# No word break is asked for in front: written out again, a parameter stands
# against the %3F or %26 before it.
_TOKEN = re.compile(r"(frkscc(?:=|%3D))([A-Za-z0-9_-]+)", re.IGNORECASE)
_UID = re.compile(r"(email_uid(?:=|%3D))([0-9]+)", re.IGNORECASE)
_SAFE_DATA = re.compile(r"((?:[?&]|&amp;)s?data=)[^&\"'\s<>]+")
# Whatever a page fetches a picture from: a src, a background, a url() in its
# styles, quoted or not.
_FETCHED = re.compile(r"((?:\bsrc|\bbackground)\s*=\s*[\"']?|\burl\(\s*[\"']?)"
                      r"(https?://[^\"'\s>)]+)", re.IGNORECASE)
_LONG = re.compile(r"[A-Za-z0-9_\-=%]{40,}")
# A value nobody wrote by hand: forty characters or more with no break.
_OPAQUE = re.compile(r"[A-Za-z0-9_-]{40,}")
_GREETING = re.compile(r"(?:^|[>\n])[ \t]*(?:Hi|Hello|Dear)[ \t]+([A-Z][A-Za-z'-]{1,40})[ \t]*,")
# The sentence at an alert's foot that says why it was sent: from its opening
# to the sentence after it, whatever it says between, its words broken over
# lines of source or not. And one the first pattern did not reach: the same
# opening with anything but the stand-in after it.
_REASON = re.compile(r"(You\s+received\s+this\s+email\s+because)\b[\s\S]{0,400}?"
                     r"(?=If\s+you\s+no\s+longer\b)", re.IGNORECASE)
_REASON_LEFT = re.compile(r"You\s+received\s+this\s+email\s+because"
                          r"(?!\s+of\s+your\s+alert\s+settings\.)", re.IGNORECASE)
REASON = " of your alert settings. "
TRACKING_IMAGE = "http://tracking.scrubbed.example/o/scrubbed"


def parts_of(path: Path) -> dict:
    """The email's subject, sender and date, its text part and its HTML part,
    each capped as the workflow caps it."""
    message = email.message_from_bytes(path.read_bytes(), policy=email.policy.default)

    def body(kind: str) -> str:
        part = message.get_body(preferencelist=(kind,))
        if part is None:
            return ""
        try:
            return part.get_content()
        except (LookupError, UnicodeDecodeError):
            return (part.get_payload(decode=True) or b"").decode("utf-8", "replace")
    return {"subject": str(message.get("Subject", "")), "from": str(message.get("From", "")),
            "date": str(message.get("Date", "")), "text": body("plain")[:TEXT_MAX],
            "html": body("html")[:HTML_MAX]}


class Scrubber:
    def __init__(self, pairs: list[tuple[str, str]], seq: int = 1):
        self.pairs = pairs
        self.seq = seq
        self.ids: dict[str, str] = {}
        self.tokens: dict[str, str] = {}
        self.uids: dict[str, str] = {}
        self.addresses: dict[str, str] = {}
        self.images = 0
        self.reasons = 0
        self.words = 0

    def reason(self, found: re.Match) -> str:
        """The opening kept, and after it the stand-in for whatever the alert
        said of the recipient."""
        self.reasons += 1
        return found.group(1) + REASON

    def job_id(self, found: re.Match) -> str:
        """The same length, the same two characters in front (01 or 02), and
        invented digits after them."""
        raw = found.group(0)
        key = raw.lower()
        if key not in self.ids:
            number = self.seq * 100 + len(self.ids) + 1
            self.ids[key] = raw[:2] + "1" + str(number).zfill(len(raw) - 3)
        return self.ids[key]

    def token(self, found: re.Match) -> str:
        """The same length: the word scrubbed, then a number of its own."""
        raw = found.group(2)
        if raw not in self.tokens:
            word, number = "scrubbed", str(len(self.tokens) + 1)
            room = len(raw) - len(word)
            self.tokens[raw] = (word + number.zfill(room)[-room:] if room >= len(number)
                                else "s" * len(raw))
        return found.group(1) + self.tokens[raw]

    def uid(self, found: re.Match) -> str:
        raw = found.group(2)
        if raw not in self.uids:
            self.uids[raw] = "1" + str(self.seq * 100 + len(self.uids) + 1).zfill(len(raw) - 1)
        return found.group(1) + self.uids[raw]

    def image(self, found: re.Match) -> str:
        """An image fetched from a mail sender's own tracking host, or from an
        address that carries a long token, is a tracking image."""
        src = found.group(2)
        host = re.match(r"https?://([^/?#]+)", src, re.IGNORECASE)
        tracking = bool(_LONG.search(src)) or (host and host.group(1).lower().startswith("email."))
        if not tracking:
            return found.group(0)
        self.images += 1
        return found.group(1) + TRACKING_IMAGE

    def address(self, found: re.Match) -> str:
        raw = found.group(0)
        if raw.lower().endswith(_NOT_ADDRESSES) or raw.lower().endswith(".example"):
            return raw
        # Written with %40 for its @, as a link carries one, it is the same
        # address, and goes back the way it came.
        at = "@" if "@" in raw else "%40"
        plain = raw.replace("%40", "@")
        key = plain.lower()
        if key not in self.addresses:
            if re.search(r"(^|[.@=])upwork\.com$", key):
                # Upwork's own: the same shape, on a domain that is not real.
                self.addresses[key] = re.sub(r"upwork\.com", "upwork.example", plain,
                                             flags=re.IGNORECASE)
            else:
                others = sum(1 for v in self.addresses.values() if v.endswith("@scrubbed.example"))
                self.addresses[key] = f"person{others + 1}@scrubbed.example"
        return self.addresses[key].replace("@", at)

    def text(self, value: str) -> str:
        value = _JOB_ID.sub(self.job_id, value or "")
        value = _TOKEN.sub(self.token, value)
        value = _UID.sub(self.uid, value)
        value = _SAFE_DATA.sub(lambda m: m.group(1) + "scrubbed", value)
        value = _FETCHED.sub(self.image, value)
        value = _ADDRESS.sub(self.address, value)
        value = _REASON.sub(self.reason, value)
        for find, put in self.pairs:
            # Whole words only, so a short first name is not taken out of the
            # middle of another word, or of a link's path.
            whole = r"(?<![A-Za-z0-9])" + re.escape(find) + r"(?![A-Za-z0-9])"
            value, n = re.subn(whole, put, value, flags=re.IGNORECASE)
            self.words += n
        return value


def left_over(scrubbed: dict, raw: dict, pairs: list[tuple[str, str]]) -> list[str]:
    """What a scrub should have taken out and has not: said, never assumed."""
    after = json.dumps(scrubbed, ensure_ascii=False)
    before = json.dumps(raw, ensure_ascii=False)
    found = []
    for name, pattern, group in (("job id", _JOB_ID, 0), ("frkscc value", _TOKEN, 2),
                                 ("email_uid value", _UID, 2)):
        for match in pattern.finditer(before):
            value = match.group(group)
            if value in after:
                found.append(f"{name} {value[:6]}...")
    for address in set(_ADDRESS.findall(after)):
        if not address.lower().endswith(_NOT_ADDRESSES + (".example",)):
            found.append(f"address {address}")
    for find, _put in pairs:
        if re.search(r"(?<![A-Za-z0-9])" + re.escape(find) + r"(?![A-Za-z0-9])", after,
                     re.IGNORECASE):
            found.append(f"the word {find!r}")
    for match in _FETCHED.finditer(after):
        if _LONG.search(match.group(2)):
            found.append("a tracking image address")
    # A long value that came through as it was is a token of some kind, in a
    # link or anywhere else, and a person must look at it. A ruled line, one
    # character over and over, is not one.
    for run in set(_OPAQUE.findall(after)):
        if len(set(run)) > 4 and run in before:
            found.append(f"a long value {run[:6]}... of {len(run)} characters")
    # A name is only ever changed by a --scrub. One that a greeting still
    # holds, and that no --scrub put there, was never given.
    put = {word.lower() for _find, words in pairs for word in words.split()}
    written = "\n".join(str(v) for v in scrubbed.values())
    for name in set(_GREETING.findall(written)):
        if name.lower() not in put:
            found.append(f"a greeting that names {name}, which no --scrub replaced")
    # The sentence that says why the alert was sent says something of the
    # recipient's account. One worded so that it was not reached is still there.
    if _REASON_LEFT.search(written):
        found.append("the sentence that says why the alert was sent (You received this email "
                     "because ...), which was not changed")
    return sorted(set(found))


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("eml", help="the saved email, an .eml file")
    parser.add_argument("--name", required=True, help="the fixture's name, letters, digits and hyphens")
    parser.add_argument("--seq", type=int, default=1,
                        help="a number of this fixture's own, 1 to 99, so its invented ids are no other's")
    parser.add_argument("--scrub", action="append", default=[], metavar="FIND=REPLACE",
                        help="a name or word to replace, capitals ignored. Repeat as needed")
    parser.add_argument("--covers", action="append", default=[], choices=COVERS,
                        help="what this alert is an example of. Repeat as needed")
    parser.add_argument("--now", default="2026-12-02T12:00:00Z",
                        help="the moment the fixture is read at, an alert's date never being later")
    parser.add_argument("--out", default=str(OUT_DIR), help="the folder to write to")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,60}", args.name):
        parser.error("--name is lower-case letters, digits and hyphens")
    if not 1 <= args.seq <= 99:
        parser.error("--seq is a number from 1 to 99")
    pairs = []
    for item in args.scrub:
        find, sep, put = item.partition("=")
        if not sep or not find.strip():
            parser.error(f"--scrub takes FIND=REPLACE, not {item!r}")
        pairs.append((find.strip(), put.strip() or "Scrubbed"))
    # Longest first, so a full name is replaced before the first name in it.
    pairs.sort(key=lambda pair: -len(pair[0]))
    raw = parts_of(Path(args.eml))
    scrub = Scrubber(pairs, args.seq)
    clean = {key: scrub.text(value) for key, value in raw.items()}
    # As the workflow hands it over: the text part, and the HTML only where
    # there is none. The HTML part is kept beside it, to be read alone.
    mail = {"subject": clean["subject"], "from": clean["from"], "date": clean["date"],
            "body_text": clean["text"], "body_html": "" if clean["text"].strip() else clean["html"]}
    kind = freelance.recognise(mail)
    expect: dict = {"kind": kind}
    if kind == "alert":
        read = freelance.read_alert(mail, args.now)
        expect["alert_at"] = read["alert_at"]
        expect["jobs"] = [{key: job[key] for key in JOB_KEYS if key in job} for job in read["jobs"]]
    fixture = {"source": "a real Upwork job alert, scrubbed", "confirmed": False,
               "covers": sorted(set(args.covers)), "now": args.now, "email": mail,
               "html_part": clean["html"], "expect": expect}
    out = Path(args.out) / f"{args.name}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(fixture, indent=2, ensure_ascii=False) + "\n", encoding="utf-8",
                   newline="\n")
    left = left_over(clean, raw, pairs)
    print(f"Wrote {out}")
    print(f"  recognised as: {kind}")
    if kind == "alert":
        print(f"  jobs read: {len(expect['jobs'])}, "
              f"{sum(1 for j in expect['jobs'] if j.get('fault'))} with a fault")
    print(f"  job ids changed: {len(scrub.ids)}, tracking values: {len(scrub.tokens) + len(scrub.uids)}, "
          f"tracking images: {scrub.images}, addresses: {len(scrub.addresses)}, "
          f"reasons for sending: {scrub.reasons}, words replaced: {scrub.words}")
    if left:
        print("  STILL IN IT: " + "; ".join(left))
    print("READ THE WHOLE FILE BEFORE COMMITTING IT. Compare \"expect\" with the email by eye, "
          "and set \"confirmed\" to true only when it is what the email says.")
    return 1 if left else 0


if __name__ == "__main__":
    sys.exit(main())
