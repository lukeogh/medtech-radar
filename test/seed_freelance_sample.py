"""Invented Upwork job alerts for the Freelance lane, for the page snapshots
and for the plumbing checks in run_freelance_test.py.

NOTHING HERE IS A REAL ALERT, and the layout is invented too. These were
written without a real Upwork alert within reach (2 Dec 2026), from the fields
the owner's brief names, so they show what the lane does with an alert once it
is read, and say nothing about whether the reader follows a real one. That is
what the real, scrubbed alerts in test/fixtures/upwork/ are for. Every client,
job, id, address and name below is made up.

seed() stores them through the real path, freelance.ingest, and moves a few
through the owner's actions, freelance.act, so the tab has a row in each of
its four groups.
"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import freelance  # noqa: E402
import radar_common as rc  # noqa: E402

UPWORK = "Upwork <donotreply@upwork.com>"
OWNER = "Alex Rennie <alex@rennie-qa.example>"

# An Outlook Safe Links wrapper round a job link, as a forwarding mailbox
# rewrites one. The data and sdata values are invented.
SAFE = ("https://eur03.safelinks.protection.outlook.com/?url=https%3A%2F%2Fwww.upwork.com"
        "%2Fjobs%2F~021000000000000001%3Fsource%3Demail&data=05%7C02%7Calex%40rennie-qa.example"
        "%7C0000&sdata=AAAA&reserved=0")

# One job, hourly, forwarded by hand and wrapped, its link behind Safe Links.
FORWARDED = {
    "subject": "FW: New job alert", "from": OWNER, "date": "2026-11-12T08:40:00.000Z",
    "body_text": f"""

________________________________
From: Upwork <donotreply@upwork.com>
Sent: Wednesday, November 11, 2026 4:05 PM
To: Alex Rennie <alex@rennie-qa.example>
Subject: New job alert

Hi Alex,

IEC 62304 software documentation for a Class II infusion pump<{SAFE}>
Hourly: $60.00-$90.00
We need an experienced consultant to bring our software lifecycle documents in line
with IEC 62304 ahead of a 510(k) submission. You will review the software development plan and...
Skills: IEC 62304, Medical Device, ISO 13485
Payment verified | 4.9 of 5 | $10K+ spent | United States
"""}

# Three jobs in one email, straight from Upwork: a fixed price with a clipped
# title, a job that is nobody's kind of medical device work, and an hourly one.
SEVERAL = {
    "subject": "New job alert: medical device", "from": UPWORK,
    "date": "Thu, 12 Nov 2026 07:02:00 +0000",
    "body_text": """Hello,

New jobs match your saved search.

[QMS consultant to prepare a wearable maker for its ISO 13485 stage one au...](https://www.upwork.com/jobs/QMS-consultant_~01000000000000a002/?ref=alert)
Fixed-price - Expert - Est. Budget: $1,000
Looking for a QMS consultant to prepare us for our stage one audit. We make a wearable and...
Payment unverified
Germany

[Logo designer for a coffee shop](https://www.upwork.com/jobs/~01000000000000a003)
Fixed-price: $150
A fresh logo for a new coffee shop in Leeds. Please send three concepts and your portfolio so...
Payment verified  5.0 stars  $2K+ spent  United Kingdom

[Design controls lead for an IVD analyser](https://www.upwork.com/jobs/~01000000000000a004)
Hourly: $70-$95
We are looking for someone who has run design controls for an IVD instrument through to...
Skills: Design Controls, IVD, Risk Management
Payment verified | $50K+ spent | Ireland

View all jobs: https://www.upwork.com/nx/find-work/
"""}

# One job in pounds, as an HTML-only email: the link is the title, and an
# image the reader never fetches.
HTML_ONLY = {
    "subject": "New job alert", "from": UPWORK, "date": "2026-11-10T10:15:00.000Z",
    "body_text": "",
    "body_html": """<html><head><title>New job alert</title><style>p{margin:0}</style></head><body>
<table><tr><td><img src="https://www.upwork.com/static/pixel.gif" alt=""><p>Hi there</p></td></tr>
<tr><td><h2><a href="https://www.upwork.com/jobs/~021000000000000005?source=email">SaMD regulatory strategy, FDA and MDR</a></h2>
<p>Fixed-price: &pound;4,000</p>
<p>We are a digital health start-up and need a regulatory lead for our SaMD product to define the...</p>
<p>Skills: SaMD | FDA | MDR</p><p>Payment verified</p><p>&pound;20K+ spent</p><p>United Kingdom</p>
<p><a href="https://www.upwork.com/jobs/~021000000000000005?source=email">View job</a></p></td></tr></table>
</body></html>"""}

# An alert with nothing the reader can find a job in.
UNREADABLE = {
    "subject": "New job alert: 3 jobs for you", "from": UPWORK, "date": "2026-11-12T12:00:00.000Z",
    "body_text": "You have new jobs waiting. Open the app to see them.\n"}

# Upwork mail that is not a job alert.
DIGEST = {
    "subject": "Your weekly Upwork digest", "from": "Upwork <news@email.upwork.com>",
    "date": "2026-11-12T06:00:00.000Z",
    "body_text": "Top jobs this week https://www.upwork.com/jobs/~01000000000000a009\n"}
MEMBERSHIP = {
    "subject": "Your Upwork membership renews soon", "from": UPWORK,
    "date": "2026-11-12T06:30:00.000Z", "body_text": "Your membership renews on 1 December.\n"}

# Mail that is not Upwork's at all, though its subject says job alert.
OTHER_BOARD = {
    "subject": "New job alert: Quality Director", "from": "Reed <alerts@reed.example>",
    "date": "2026-11-12T06:45:00.000Z",
    "body_text": "Quality Director, Leeds. https://www.reed.example/jobs/quality-director/1234\n"}


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def seed(db: Path, now: datetime) -> dict:
    """The invented alerts stored through freelance.ingest, each at its own
    moment before now, then a few moved by freelance.act. Returns the ids of
    one row in each state: new, other, applied, closed, expired, unread."""
    config = rc.load_config()
    conn = rc.get_db(db)
    ids: dict = {}
    try:
        def store(email: dict, days_ago: float) -> list[int]:
            rc.begin_write(conn)
            out = freelance.ingest(conn, email, _iso(now - timedelta(days=days_ago)), config)
            conn.commit()
            return [item["id"] for item in out["items"] if item.get("id")]

        (ids["expired"],) = store(HTML_ONLY, 20)       # 20 days with no action
        ids["new"], ids["other"], ids["applied"] = store(SEVERAL, 1)
        (ids["closed"],) = store(FORWARDED, 1)
        (ids["unread"],) = store(UNREADABLE, 0.5)
        rc.begin_write(conn)
        for row, action, days_ago in ((ids["applied"], "apply", 0.5), (ids["closed"], "ack", 0.25)):
            done = freelance.act(conn, row, action, _iso(now - timedelta(days=days_ago)))
            assert done.get("ok"), done
        conn.commit()
    finally:
        conn.close()
    return ids
