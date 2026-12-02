#!/usr/bin/env python
"""Turn a saved Upwork email into a scrubbed fixture for run_freelance_test.py.

    python test/make_upwork_fixture.py alert.eml --name one-job-hourly \\
        --scrub "Full Name=Alex Rennie" --scrub "mailbox-domain=rennie-qa.example" \\
        --covers "one job" --covers hourly --covers forwarded

Reads an .eml file (Gmail: open the message, the three-dot menu, Download
message), takes the parts n8n's Pack Email node hands to process_email.py (the
plain-text part where the email has one, else the HTML), scrubs them, and
writes test/fixtures/upwork/<name>.json with what the reader in
scripts/freelance.py makes of the email today as its expected reading.

What is scrubbed without being asked:
  - every email address, each replaced by an invented one at scrubbed.example,
    the same address always by the same one. Upwork's own senders are kept,
    because the lane tells Upwork mail by them.
  - tracking tokens in links. A link to an Upwork job keeps its path, which
    holds the job id, and loses its query. An Outlook Safe Links wrapper keeps
    the link it wraps, scrubbed the same way, and loses the rest. Any other
    link keeps its host and path with long opaque parts replaced.
What is scrubbed when asked: each --scrub "find=replace", capitals ignored,
whole words only. Give the owner's full name, first name, surname and the
mailbox's domain.

THE RESULT MUST BE READ BEFORE IT IS COMMITTED. This helper cannot know every
place a name or a token hides. It writes "confirmed": false, and the runner
fails on the fixture until a person has compared its expected reading with the
email and set that to true.

Reads the one file named and writes the one fixture. No network, no model.
"""

from __future__ import annotations

import argparse
import email
import email.policy
import json
import re
import sys
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit, urlunsplit

TEST_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TEST_DIR.parent / "scripts"))

import freelance  # noqa: E402

OUT_DIR = TEST_DIR / "fixtures" / "upwork"
COVERS = ("one job", "several jobs", "fixed", "hourly", "forwarded", "safe links",
          "clipped title", "not an alert")
JOB_KEYS = ("title", "link", "job_id", "pay_currency", "pay_period", "pay_min", "pay_max",
            "pay_text", "snippet", "skills", "client", "fault")
_ADDRESS = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
_URL = re.compile(r"https?://[^\s<>\"'\]\[]+", re.IGNORECASE)
_OPAQUE = re.compile(r"[A-Za-z0-9_\-=%.]{32,}")


def parts_of(path: Path) -> dict:
    """The email as n8n's Pack Email node packs it: the text part where there
    is one, the HTML only where there is not, each capped as the node caps it."""
    message = email.message_from_bytes(path.read_bytes(), policy=email.policy.default)

    def body(kind: str) -> str:
        part = message.get_body(preferencelist=(kind,))
        if part is None:
            return ""
        try:
            return part.get_content()
        except (LookupError, UnicodeDecodeError):
            return (part.get_payload(decode=True) or b"").decode("utf-8", "replace")
    text = body("plain")
    html = "" if text.strip() else body("html")
    return {"subject": str(message.get("Subject", "")), "from": str(message.get("From", "")),
            "date": str(message.get("Date", "")), "body_text": text[:16000],
            "body_html": html[:60000]}


class Scrubber:
    def __init__(self, pairs: list[tuple[str, str]]):
        self.pairs = pairs
        self.addresses: dict[str, str] = {}
        self.links = 0
        self.words = 0

    def address(self, found: re.Match) -> str:
        raw = found.group(0)
        if raw.lower().endswith(("@upwork.com", ".upwork.com", ".example")):
            return raw
        key = raw.lower()
        if key not in self.addresses:
            self.addresses[key] = f"person{len(self.addresses) + 1}@scrubbed.example"
        return self.addresses[key]

    def link(self, url: str) -> str:
        tail = ""
        while url and url[-1] in ".,;:!?)>":
            url, tail = url[:-1], url[-1] + tail
        try:
            parts = urlsplit(url)
        except ValueError:
            return url + tail
        host = (parts.hostname or "").lower()
        self.links += 1
        if host.endswith("safelinks.protection.outlook.com"):
            inner = (parse_qs(parts.query).get("url") or [""])[0]
            wrapped = quote(self.link(inner), safe="") if inner else ""
            return urlunsplit((parts.scheme, parts.netloc, parts.path,
                               f"url={wrapped}&data=scrubbed&sdata=scrubbed&reserved=0", "")) + tail
        if freelance.is_job_link(url):
            return urlunsplit((parts.scheme, parts.netloc, parts.path, "", "")) + tail
        path = _OPAQUE.sub("token", parts.path)
        return urlunsplit((parts.scheme, parts.netloc, path, "", "")) + tail

    def text(self, value: str) -> str:
        value = _URL.sub(lambda m: self.link(m.group(0)), value or "")
        value = _ADDRESS.sub(self.address, value)
        for find, put in self.pairs:
            # Whole words only, so a short first name is not taken out of the
            # middle of another word, or of a link's path.
            whole = r"(?<![A-Za-z0-9])" + re.escape(find) + r"(?![A-Za-z0-9])"
            value, n = re.subn(whole, put, value, flags=re.IGNORECASE)
            self.words += n
        return value


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("eml", help="the saved email, an .eml file")
    parser.add_argument("--name", required=True, help="the fixture's name, letters, digits and hyphens")
    parser.add_argument("--scrub", action="append", default=[], metavar="FIND=REPLACE",
                        help="a name or word to replace, capitals ignored. Repeat as needed")
    parser.add_argument("--covers", action="append", default=[], choices=COVERS,
                        help="what this alert is an example of. Repeat as needed")
    parser.add_argument("--out", default=str(OUT_DIR), help="the folder to write to")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,60}", args.name):
        parser.error("--name is lower-case letters, digits and hyphens")
    pairs = []
    for item in args.scrub:
        find, sep, put = item.partition("=")
        if not sep or not find.strip():
            parser.error(f"--scrub takes FIND=REPLACE, not {item!r}")
        pairs.append((find.strip(), put.strip() or "Scrubbed"))
    # Longest first, so a full name is replaced before the first name in it.
    pairs.sort(key=lambda pair: -len(pair[0]))
    scrub = Scrubber(pairs)
    mail = {key: scrub.text(value) for key, value in parts_of(Path(args.eml)).items()}
    kind = freelance.recognise(mail)
    expect: dict = {"kind": kind}
    now = "2099-01-01T00:00:00Z"
    if kind == "alert":
        read = freelance.read_alert(mail, now)
        expect["jobs"] = [{key: job[key] for key in JOB_KEYS if key in job} for job in read["jobs"]]
        expect["alert_at"] = read["alert_at"]
    fixture = {"source": "a real Upwork job alert, scrubbed", "confirmed": False,
               "covers": sorted(set(args.covers)), "now": now, "email": mail, "expect": expect}
    out = Path(args.out) / f"{args.name}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(fixture, indent=2, ensure_ascii=False) + "\n", encoding="utf-8",
                   newline="\n")
    left = sorted({a for a in _ADDRESS.findall(json.dumps(mail))
                   if not a.lower().endswith(("@upwork.com", ".upwork.com", ".example"))})
    print(f"Wrote {out}")
    print(f"  recognised as: {kind}")
    if kind == "alert":
        print(f"  jobs read: {len(expect['jobs'])}, "
              f"{sum(1 for j in expect['jobs'] if j.get('fault'))} with a fault")
    print(f"  email addresses replaced: {len(scrub.addresses)}, links rewritten: {scrub.links}, "
          f"words replaced: {scrub.words}")
    if left:
        print(f"  ADDRESSES STILL IN IT: {left}")
    print("READ THE WHOLE FILE BEFORE COMMITTING IT. Compare \"expect\" with the email by eye, "
          "and set \"confirmed\" to true only when it is what the email says.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
