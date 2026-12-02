"""Invented Upwork job alerts for the Freelance lane, for the page snapshots
and for the plumbing checks in run_freelance_test.py.

NOTHING HERE IS A REAL ALERT. Every client, job, id, address and name below is
made up. The layout is the real one, line for line, taken from the six real
alerts in test/fixtures/upwork/ (2 Dec 2026): the forwarding wrapper Outlook
writes, Posted, the title on its link, the pay line with its bullet, the
description that ends "… more" on a link, the tags as search links, the client
lines under the [verified] and [stars] images, and View job details. Those six
hold the reader to what Upwork sends. These hold the rest of the lane to
something, and cover what no real alert on file shows: several jobs in one
email, links behind Outlook Safe Links, a client whose payment is not verified,
a price in pounds, and an alert nothing can be read from.

seed() stores them through the real path, freelance.ingest, each dated by its
own Sent line or Date header, and moves a few through the owner's actions,
freelance.act, so the tab has a row in each of its four groups.
"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import freelance  # noqa: E402
import radar_common as rc  # noqa: E402

UPWORK = "Upwork Notification <donotreply@upwork.com>"
OWNER = "Alex Rennie <alex@rennie-qa.example>"
SEARCH = "https://www.upwork.com/nx/search/jobs/"
FOOTER = ("You received this email because of your alert settings. If you no "
          "longer want to get these alerts via email, you can manage your alert preferences"
          "<https://www.upwork.com/ab/notifications/?tab=job_alerts&settings=true&frkscc=scrubbed0090>.\n"
          "Mobile app\n"
          "[Download Upwork app from iTunes]<https://apps.apple.com/us/developer/upwork-global-inc/id329377609>\n"
          "Privacy Policy<https://www.upwork.com/legal?frkscc=scrubbed0091#privacy>    "
          "Contact Support<https://support.upwork.com/hc?frkscc=scrubbed0092>\n"
          "© 2015 - 2026 Upwork® Global LLC\n")


def safe(url: str) -> str:
    """An Outlook Safe Links wrapper round a link, as a mailbox that rewrites
    links writes one. The data and sdata values are invented."""
    return ("https://eur03.safelinks.protection.outlook.com/?url=" + quote(url, safe="")
            + "&data=05%7C02%7Calex%40rennie-qa.example%7C0000&sdata=AAAA&reserved=0")


# The wrapper round the job link of the forwarded alert below.
SAFE = safe("https://www.upwork.com/jobs/~021000000000000001?source=email")


def sent_words(moment: datetime) -> str:
    """A moment as Outlook writes a wrapper's Sent line: Wednesday, November
    11, 2026 4:05 PM."""
    hour = moment.hour % 12 or 12
    return (f"{moment.strftime('%A, %B')} {moment.day}, {moment.year} "
            f"{hour}:{moment.minute:02d} {'AM' if moment.hour < 12 else 'PM'}")


def job_block(title: str, link: str, pay: str, words: str, tags=(), facts: str = "",
              verified: bool = True, wrap=None) -> str:
    """One job as an alert's text part writes it. wrap rewrites each link, as
    Safe Links would."""
    wrap = wrap or (lambda url: url)
    lines = ["Posted",
             f"{title}<{wrap(link + '?link=title&n=null&frkscc=scrubbed0003')}>",
             pay,
             f"{words} more<{wrap(link + '?link=more&n=null&frkscc=scrubbed0004')}>"]
    if tags:
        lines.append(" ".join(f"{tag}<{wrap(SEARCH + '?frkscc=scrubbed0005')}>" for tag in tags))
    lines += ["Payment verified" if verified else "Payment unverified"]
    if verified:
        lines += ["[verified]"]
    lines += ["  •", "[stars]", facts,
              f"View job details<{wrap(link + '?frkscc=scrubbed0009')}>"]
    return "\n".join(lines) + "\n"


def forwarded(sent: datetime | None = None, received: datetime | None = None) -> dict:
    """One job, hourly, forwarded by hand from the owner's mailbox, every link
    behind Safe Links. The subject clips the title sooner than the body."""
    sent = sent or datetime(2026, 11, 11, 16, 5, tzinfo=timezone.utc)
    received = received or sent + timedelta(hours=16, minutes=35)
    title = "IEC 62304 software documentation for a Class II infusion pump"
    body = ("\n________________________________\n"
            "From: donotreply=upwork.example@mg.upwork.example <donotreply=upwork.example@mg.upwork.example> "
            "on behalf of Upwork Notification <donotreply@upwork.example>\n"
            f"Sent: {sent_words(sent)}\n"
            "To: Alex Rennie <alex@rennie-qa.example>\n"
            f"Subject: New job alert: {title[:50]}...\n\n"
            "This job was just posted and matches your alert settings.\n"
            f"[Upwork] <{safe('https://www.upwork.com?frkscc=scrubbed0001')}>\n"
            "New job alert\nHi Alex,\nThis job was just posted and matches your alert settings.\n\n"
            + job_block(title, "https://www.upwork.com/jobs/~021000000000000001",
                        "Hourly  •  $60.00 - $90.00",
                        "We need an experienced consultant to bring our software lifecycle documents in line "
                        "with IEC 62304 ahead of a 510(k) submission. You will review the software "
                        "development plan and…",
                        ("IEC 62304", "Medical Device", "ISO 13485"),
                        "4.9  •  $10K+ spent  •  United States", wrap=safe)
            + FOOTER)
    return {"subject": f" Fw: New job alert: {title[:50]}...", "from": OWNER,
            "date": format_datetime(received), "body_text": body.replace("\n", "\r\n")}


def several(when: datetime | None = None) -> dict:
    """Three jobs in one email, straight from Upwork: a fixed price with a
    clipped title and a client whose payment is not verified, a job that is
    nobody's kind of medical device work, and an hourly one with no rating.
    No real alert on file holds more than one job."""
    when = when or datetime(2026, 11, 12, 7, 2, tzinfo=timezone.utc)
    body = ("These jobs were just posted and match your alert settings.\n"
            "[Upwork] <https://www.upwork.com?frkscc=scrubbed0001>\nNew job alert\nHi Alex,\n\n"
            + job_block("QMS consultant to prepare a wearable maker for its ISO 13485 stage one au…",
                        "https://www.upwork.com/jobs/~01000000000000a002", "Fixed-price  •  $1,000.00",
                        "Looking for a QMS consultant to prepare us for our stage one audit. We make a "
                        "wearable and…", (), "$400 spent  •  Germany", verified=False)
            + job_block("Logo designer for a coffee shop",
                        "https://www.upwork.com/jobs/~01000000000000a003", "Fixed-price  •  $150.00",
                        "A fresh logo for a new coffee shop in Leeds. Please send three concepts and your "
                        "portfolio so…", ("Logo Design", "Brand Identity"),
                        "5.0  •  $2K+ spent  •  United Kingdom")
            + job_block("Design controls lead for an IVD analyser",
                        "https://www.upwork.com/jobs/~01000000000000a004", "Hourly  •  $70.00 - $95.00",
                        "We are looking for someone who has run design controls for an IVD instrument "
                        "through to…", ("Design Controls", "IVD", "Risk Management", "+3"),
                        "$50K+ spent  •  Ireland")
            + FOOTER)
    return {"subject": "New job alert: medical device", "from": UPWORK,
            "date": format_datetime(when), "body_text": body}


def html_only(when: datetime | None = None) -> dict:
    """One job in pounds, as an email with only an HTML part, in the tables
    the real alerts are made of: words broken over lines of source, the pay
    in spans, the client's lines round two images, and a tracking image the
    reader never fetches."""
    when = when or datetime(2026, 11, 10, 10, 15, tzinfo=timezone.utc)
    link = "https://www.upwork.com/jobs/~021000000000000005"
    page = f"""<html><head><meta http-equiv="Content-Type" content="text/html; charset=utf-8">
<title>New job alert</title><style>div {{margin:0}} .x_p-0-top {{padding-top:0!important}}</style></head>
<body><div><div>This job was just posted and matches your alert settings.</div>
<table><tbody><tr><td><a href="https://www.upwork.com?frkscc=scrubbed0001"><img alt="Upwork" src="https://www.upwork.com/s/emails/upwork-white-logo@2x.png">
</a></td></tr>
<tr><td><h4>
New job alert</h4></td></tr>
<tr><td><div>
Hi Alex, </div></td></tr>
<tr><td><div><h4>
Posted </h4></div>
<h4><a href="{link}?link=title&amp;n=null&amp;frkscc=scrubbed0003">SaMD
 regulatory strategy, FDA and MDR</a> </h4>
<table><tbody><tr><td><div>
<span><span>Fixed-price</span></span>&nbsp;
<span>•</span>&nbsp;<span> <span>
<span><span>&pound;4,000.00</span></span></span></span>
</div></td></tr></tbody></table>
<table><tbody><tr><td>
<div>We are a digital health start-up and need a regulatory lead for our SaMD product to define the…
<a href="{link}?link=more&amp;n=null&amp;frkscc=scrubbed0004">
more</a> </div></td></tr></tbody></table>
<table><tbody><tr><td>
<div><a href="{SEARCH}?frkscc=scrubbed0005">SaMD</a> <a href="{SEARCH}?frkscc=scrubbed0006">
FDA</a> <a href="{SEARCH}?frkscc=scrubbed0007">
MDR</a> </div></td></tr></tbody></table>
<table><tbody><tr><td><div>
<span>Payment verified</span>
<div>
<img alt="verified" src="https://www.upwork.com/s/emails/talent_retention/payment_verified_blue.png">
</div>
&nbsp; <span>•</span>&nbsp;
<div>
<img alt="stars" src="https://www.upwork.com/s/emails/star-yellow-bg.png">
</div>
<span>4.8</span>&nbsp; <span>•</span>&nbsp; <span>
&pound;20K+ spent</span>&nbsp; <span>•</span>&nbsp; <span>
United Kingdom</span> </div></td></tr></tbody></table>
</td></tr>
<tr><td><a href="{link}?frkscc=scrubbed0009">View
 job details</a> </td></tr>
<tr><td><span>You received this email because of your alert settings. If you no longer
 want to get these alerts via email, you can <a href="https://www.upwork.com/ab/notifications/?frkscc=scrubbed0090">
manage your alert preferences</a>.</span> </td></tr>
</tbody></table></div>
<img alt="" src="http://tracking.scrubbed.example/o/scrubbed">
</body></html>"""
    return {"subject": "New job alert: SaMD regulatory strategy, FDA and MDR", "from": UPWORK,
            "date": format_datetime(when), "body_text": "", "body_html": page}


def unreadable(when: datetime | None = None) -> dict:
    """An alert with nothing the reader can find a job in."""
    when = when or datetime(2026, 11, 12, 12, 0, tzinfo=timezone.utc)
    return {"subject": "New job alert: 3 jobs for you", "from": UPWORK,
            "date": format_datetime(when),
            "body_text": "You have new jobs waiting. Open the app to see them.\n"}


FORWARDED = forwarded()
SEVERAL = several()
HTML_ONLY = html_only()
UNREADABLE = unreadable()

# Upwork mail that is not a job alert.
DIGEST = {
    "subject": "Your weekly Upwork digest", "from": "Upwork <news@email.upwork.com>",
    "date": "2026-11-12T06:00:00.000Z",
    "body_text": "Top jobs this week https://www.upwork.com/jobs/~01000000000000a009\n"}
MEMBERSHIP = {
    "subject": "Your Upwork membership renews soon", "from": UPWORK,
    "date": "2026-11-12T06:30:00.000Z", "body_text": "Your membership renews on 1 December.\n"}

# Mail that is not Upwork's at all, though its subject says job alert and its
# words name Upwork.
OTHER_BOARD = {
    "subject": "New job alert: Quality Director", "from": "Reed <alerts@reed.example>",
    "date": "2026-11-12T06:45:00.000Z",
    "body_text": "Quality Director, Leeds. Not a freelance post, so nothing like the ones on Upwork. "
                 "https://www.reed.example/jobs/quality-director/1234\n"}


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def seed(db: Path, now: datetime) -> dict:
    """The invented alerts stored through freelance.ingest, each sent a while
    before now, then a few moved by freelance.act. Returns the ids of one row
    in each state: new, other, applied, closed, expired, unread."""
    config = rc.load_config()
    conn = rc.get_db(db)
    ids: dict = {}
    try:
        def store(make, days_ago: float) -> list[int]:
            moment = now - timedelta(days=days_ago)
            rc.begin_write(conn)
            out = freelance.ingest(conn, make(moment), _iso(moment), config)
            conn.commit()
            return [item["id"] for item in out["items"] if item.get("id")]

        (ids["expired"],) = store(html_only, 20)       # sent 20 days ago, no action since
        ids["new"], ids["other"], ids["applied"] = store(several, 1)
        (ids["closed"],) = store(lambda moment: forwarded(moment, moment), 1)
        (ids["unread"],) = store(unreadable, 0.5)
        rc.begin_write(conn)
        for row, action, days_ago in ((ids["applied"], "apply", 0.5), (ids["closed"], "ack", 0.25)):
            done = freelance.act(conn, row, action, _iso(now - timedelta(days=days_ago)))
            assert done.get("ok"), done
        conn.commit()
    finally:
        conn.close()
    return ids
