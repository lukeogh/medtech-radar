# Box checks: the Freelance lane (branch claude/freelance-lane)

For LXC 110, the checkout at `/opt/biz-admin/medtech-radar`. Paste each block
into MobaXterm as it stands. The suite works on a copy and touches nothing
live. Only the deploy steps write, and none of them spends.

This branch is cut from main at `46658cb`, with Add a role, read the advert
first and your rating already on it.

## What changes on the box

- An Upwork job alert that reaches the Radar inbox is kept in a lane of its
  own, Freelance, and no longer goes to the extractor or the scorer. Each job
  in it is one row. No model is called for Upwork mail, and Radar requests
  nothing from Upwork, the images in the email among it.
- Other Upwork mail, a digest, a membership notice or a message, is logged in
  the inbox run's note and left.
- Jobs has two tabs under its title, Roles and Freelance. Roles is the page as
  it was. Freelance lists the alerts in four groups: New, Applied, Other
  alerts and Closed.
- Home has a sixth tile, Freelance, with New and Applied.
- Settings has Freelance keywords, under Scoring.
- Radar's health counts an alert the reader could not follow, under Needs you,
  and Board freshness, there and in Home's health panel, says when the last
  Upwork alert came: "Last Upwork alert 29 Nov". Its light goes amber once
  none has arrived for 21 days.
- Eight new nullable columns on `opportunities`. Three new lines in the
  preferences file, which the scorer is not handed. No new table, no new
  route, no prompt change, no workflow change.

## What the reader is held to

Six real alerts, the six forwarded on 2 Dec, are in `test/fixtures/upwork/`
with your name, every address, the job ids and the tracking values changed.
The suite reads each in its text part, as n8n hands it over, and in its HTML
part alone, and compares both with what you read from the six yourself.

Two things no real alert on file shows are held only to invented emails in
the real layout: several jobs in one email, and links behind Outlook Safe
Links. If an alert ever arrives either way and reads wrong, save its `.eml`
as before and it becomes a seventh fixture.

All six are Outlook forwards. An alert that arrives as Upwork wrote it, by a
redirect rule, is a third thing no alert on file shows. The n8n section says
what to change before relying on one.

## The suite, on the box

```bash
cd /opt/biz-admin/medtech-radar
sudo -u radar git fetch origin
sudo -u radar git worktree add --detach /tmp/radar-wt origin/claude/freelance-lane
sudo -u radar cp -r config/profile /tmp/radar-wt/config/
cd /tmp/radar-wt
sudo -u radar env PATH=/opt/biz-admin/radar-venv/bin:$PATH RADAR_MOCK=1 bash test/run_all.sh
cd /opt/biz-admin/medtech-radar
sudo -u radar git worktree remove --force /tmp/radar-wt
```

Expect the four python-docx Word checks to fail, as on main, and nothing
else. The `freelance lane` runner passes whole: the check that failed on
purpose is gone, now that real alerts are on file.

## The deploy

1. Back up, and check nothing is running.

   ```bash
   cd /opt/biz-admin/medtech-radar && sudo -u radar bash scripts/backup_radar.sh && { pgrep -a python | grep -E 'process_email|check_jobs|check_signals|build_digest|rescore|regate|backfill|auto_read|read_first' || echo 'nothing running'; }
   ```

2. See which Upwork alerts the inbox has already turned into ordinary roles,
   before anything changes. This reads only. It lists every row not added by
   hand whose link is on Upwork or behind an Outlook Safe Links wrapper, which
   are the rows step 7 moves, and every row filed under Other email alerts
   since 1 Dec, which are worth a look by eye. A `scored_at` date on a row
   means a paid score was spent on it. On 2 Dec the live pages showed one,
   row 2684, which the inbox run of 12:01 UTC had made from one of the six
   and scored. The other five had made no row by 13:47 UTC.

   ```bash
   cd /opt/biz-admin/medtech-radar && sudo -u radar env PYTHONDONTWRITEBYTECODE=1 /opt/biz-admin/radar-venv/bin/python -c "import sqlite3; c = sqlite3.connect('file:db/radar.sqlite?mode=ro', uri=True); c.row_factory = sqlite3.Row; rows = [dict(r) for r in c.execute(\"SELECT id, title, company, source, tier, scored_at, first_seen, source_url FROM opportunities WHERE added_at IS NULL AND (source_url LIKE '%upwork.com%' OR source_url LIKE '%safelinks.protection.outlook.com%' OR (source = 'email-other' AND first_seen >= '2026-12-01'))\")]; print(len(rows), 'rows'); [print(r) for r in rows]"
   ```

3. Merge the PR on GitHub, then pull. The commit you are on is kept as the
   rollback point in `.git/rollback-freelance-lane`.

   ```bash
   cd /opt/biz-admin/medtech-radar && { test -s .git/rollback-freelance-lane || sudo -u radar sh -c 'git rev-parse HEAD > .git/rollback-freelance-lane'; } && sudo -u radar git pull --ff-only && sudo -u radar git log --oneline -3
   ```

4. Add the three lines to the live preferences file. This appends them once,
   and does nothing if they are there. Without them the lane uses the same
   list, 14 days and 21 days, and logs a warning on every run.

   ```bash
   cd /opt/biz-admin/medtech-radar && { grep -q '^freelance_keywords:' config/profile/preferences.md || printf '\n## Freelance.\n\nThree machine-readable lines, read by the Freelance tab on Jobs and by Radar health,\nand left out of what the scorer is handed. The keywords say which Upwork job\nalerts are New, matched as whole words. The first number is the days an alert\nwaits with no action before it closes, counted from the date of the alert. The\nsecond is the days with no alert at all before Radar health shows it.\n\nfreelance_keywords: medical device, medtech, 62304, 13485, 14971, IVD, IVDR, MDR, FDA, 510(k), 510k, SaMD, QMS, MDSAP, design controls, 81001\nfreelance_expire_days: 14\nfreelance_no_alert_days: 21\n' | sudo -u radar tee -a config/profile/preferences.md >/dev/null; }; grep -n '^freelance_' config/profile/preferences.md
   ```

   It prints the three lines with their line numbers. The scorer is not
   handed them: what it is sent is, byte for byte, what it was sent before.

5. Open the database once by hand, between inbox runs. The first open adds
   the eight columns.

   ```bash
   cd /opt/biz-admin/medtech-radar && sudo -u radar env PYTHONDONTWRITEBYTECODE=1 /opt/biz-admin/radar-venv/bin/python -c "import sys; sys.path.insert(0, 'scripts'); import radar_common as rc; c = rc.get_db(); print(sorted(r[1] for r in c.execute('PRAGMA table_info(opportunities)') if r[1] == 'lane' or r[1].startswith('freelance_'))); print(rc.read_freelance_prefs())"
   ```

   Expect eight names, `freelance_acted_at` to `lane`, then the sixteen
   keywords with `'expire_days': 14, 'no_alert_days': 21` and no WARNING line
   above them.

6. Restart the dashboard.

   ```bash
   docker restart medtech-radar
   ```

7. Only if step 2 found rows: move them into the lane. The first command says
   what it would do and writes nothing. The second does it. It is safe to run
   twice. A row that is marked applied, or has an application on the board, is
   left where it is and counted in `left_on_board`. Where two rows are the
   same Upwork job, one moves and the other is left as a role on Jobs and
   counted in `left_duplicate`, for you to dismiss. A moved row keeps its
   score on file and shows as Client not named. One you had dismissed arrives
   in Closed. The company record the inbox made for it stays, with one role
   fewer.

   ```bash
   cd /opt/biz-admin/medtech-radar && sudo -u radar env PYTHONDONTWRITEBYTECODE=1 /opt/biz-admin/radar-venv/bin/python scripts/freelance.py move
   ```

   ```bash
   cd /opt/biz-admin/medtech-radar && sudo -u radar env PYTHONDONTWRITEBYTECODE=1 /opt/biz-admin/radar-venv/bin/python scripts/freelance.py move --write
   ```

8. Get the six read by the new reader: forward them again. Do this after step
   7, not before. From the mailbox the alerts arrive in, forward each of the
   six to the Radar inbox once more. Each forward is a new email, so the next
   inbox run takes it, a few minutes past the hour. The six already in the
   Radar inbox are not read again by themselves, because the workflow only
   takes mail that has arrived since its last run.

   What you should then see, with nothing else done:

   - Five new rows, one for each job the old path made no role of. Four are in
     Closed, marked expired: their alerts were sent on 29 and 31 Oct, 5 Nov
     and 12 Nov, more than 14 days ago, and the clock counts from the alert's
     own date. The one sent on 29 Nov is in New until 13 Dec.
   - Row 2684 is not made twice. Its own alert, sent on 27 Oct, is read again
     and fills in what the old path never kept: the description, and the
     client's rating, spend and country as the alert writes them. It has no
     tags. Its title and its pay stay as they are on file. Its date becomes
     27 Oct, so it moves to Closed, marked expired. Its paid score stays on
     the row as a record and shows nowhere.
   - Radar's health says Last Upwork alert 29 Nov.

   If you forward before step 7, row 2684 is still an ordinary role when its
   alert arrives: the alert is counted as seen and changes nothing, and the
   moved row then waits for another forward to get its client facts and its
   own date. Forward that one again.

## After

- Open Jobs. The two tabs are under the title. Freelance says "No alerts yet."
  until the first alert arrives.
- When one is under New, open it, press Mark applied, then Undo applied. That
  is the write round trip for this lane.
- If the money card says Check the rate, set One US dollar under Scoring in
  Settings. The card then says what is left in pounds after Upwork's fee. A
  job whose client set no rate says Rate not set, and nothing else.
- Look at Radar's health. An alert the reader could not follow is counted
  under Needs you. If one is, save its `.eml` and it becomes a fixture. Such an
  alert waits under Other alerts for 14 days from the day it arrived, not from
  its own date, so an old one that could not be read is still there to see.
- The keywords are matched as whole words, as you asked, and that means a
  plural is another word. "Medical devices", "IVDs" and "IEC62304" written
  without a space match nothing on the starting list, and a job that only
  says it that way lands under Other alerts. All six real alerts match as the
  list stands. To catch those too, add them under Freelance keywords in
  Settings.
- Of the six alerts forwarded by hand on 2 Dec, one reached the inbox run of
  12:01 UTC and was scored as an ordinary role, row 2684, before this lane
  was on the box. The other five had made no row by 13:47 UTC, and no email
  was marked failed. Look for them in the Radar inbox, its Spam among it, and
  for the `radar-processed` label on them.
- The lane takes an email as an alert where its subject says New job alert,
  as all six do. Upwork mail that holds job links under any other subject is
  left, and the inbox run's note says so with the number of job links, for
  example `upwork mail, not a job alert, nothing kept, 3 job links in it`.

## n8n

Nothing in n8n changes with this deploy. One change is written out at the
foot of this section, for you to make by hand before alerts arrive by any way
but an Outlook forward. The inbox trigger takes every email without the
`radar-processed` or `radar-failed` label, whoever sent it, and hands it to
`process_email.py`, which now tells Upwork mail apart itself. An Upwork email
comes back as processed, so it is labelled and marked read like any other. One
that cannot be kept comes back the way a failed extraction does, with
`extract_failed`, so the workflow treats it as it treats any email that
failed.

n8n's Gmail trigger takes a message once: each poll asks only for mail that
arrived since the one before. That is why step 8 forwards the six again, and
it is worth knowing about the workflow's own note, which says a failed email
stays unlabelled and is retried. By the trigger's source it is not handed over
a second time, so a failed email, of any kind, is tried once.

The workflow hands over the first 16,000 characters of an email's text part,
as it always has. The six real alerts are between 3,000 and 3,500 characters,
one job each, so there is room.

Two things outside this repository are worth a look when the forwarding from
the other mailbox goes on:

- Gmail may file forwarded mail under Spam, where the trigger never looks. In
  the Radar inbox, a filter on the forwarding address with Never send it to
  Spam stops that.
- A forward rule wraps the alert the way your six hand forwards were wrapped,
  and those read right as the workflow stands. A redirect rule sends the alert
  on as Upwork wrote it, and no alert on file shows how that arrives. Make the
  change below before you rely on one.

### One change to make by hand, before a redirect rule

Nothing here is needed while alerts arrive as Outlook forwards.

The reader is held to the alert's HTML, the layout Upwork sends, and to the
text Outlook writes of it in a forward. The workflow hands the script an
email's text and drops its HTML whenever there is any text. For an alert that
arrives as Upwork wrote it, that text is one of two things nobody has seen: a
text part of Upwork's own, or, where the email is HTML and nothing else, a
text n8n's mail parser writes from the HTML itself. By that parser's source
and its defaults, which were read and not run, that text is wrapped at 80
columns and has each link in square brackets after its words. The reader
would make a row from either, with its link, and most likely its title and
pay, but the tags and the description are not held to anything.

With this change the workflow hands over the HTML beside the text for an email
whose subject says New job alert, and the lane reads the HTML first, the same
reading the six fixtures are held to. All other mail travels as it does now.
The page is capped at 40,000 characters beside a text, where the six real ones
are about 20,000, and is dropped if the two together would be too long for the
command line, so no email can fail that passes today.

1. In n8n, open the Radar inbox workflow and the Pack Email node.
2. Select everything in its JavaScript box and paste this in its place.

```js
// Pack the email fields into the JSON contract process_email.py expects,
// then base64 encode it so no shell quoting can break the command line.
// The encoded payload travels as one command line argument, which the Linux
// host caps at 128 KiB, so body_html is dropped whenever body_text exists
// and both fields are capped well under the limit. The extractor reads at
// most 12000 chars of body text anyway.
// One exception: an email whose subject says New job alert keeps its HTML
// beside its text, because the Freelance lane reads an Upwork alert from the
// HTML. It is capped lower there, and dropped if the two together would
// still be too long for the command line.
const src = $('Gmail Trigger').item.json;
const pick = (...vals) => vals.find(v => typeof v === 'string' && v.length) || '';
let fromField = '';
if (src.from && typeof src.from === 'object') {
  fromField = src.from.text || (src.from.value && src.from.value[0] && src.from.value[0].address) || '';
} else {
  fromField = pick(src.from, src.From);
}
const subject = pick(src.subject, src.Subject);
const bodyText = pick(src.text, src.textPlain, src.snippet);
const htmlPart = pick(src.html, src.textHtml);
const jobAlert = /new\s+job\s+alert/i.test(subject);
const bodyHtml = !bodyText ? htmlPart.slice(0, 60000) : jobAlert ? htmlPart.slice(0, 40000) : '';
const email = {
  subject: subject,
  from: fromField,
  date: pick(src.date, src.Date),
  body_text: bodyText.slice(0, 16000),
  body_html: bodyHtml,
};
const encode = () => Buffer.from(JSON.stringify(email), 'utf8').toString('base64');
let b64 = encode();
if (b64.length > 120000 && email.body_text && email.body_html) {
  email.body_html = '';
  b64 = encode();
}
return {
  json: {
    repo_path: $json.repo_path,
    python_bin: $json.python_bin,
    b64: b64,
    messageId: src.id,
  },
};
```

3. Save the workflow. It stays active. Nothing else in it changes.
4. Send one alert through the new rule and open it on the Freelance tab. If
   anything on it reads wrong, save its `.eml` and it becomes a fixture.

This code was run outside n8n against made-up emails, not inside it. The copy
of the workflow in this repository is left as it is until you have made the
change, so that it matches what runs.

## Rollback

Roll forward if you can. If the code must go back, a revert commit, then pull
and `docker restart medtech-radar`. The columns stay and old code ignores them,
which means old code reads every Freelance row as a role nobody has scored, and
sends each new Upwork alert to the extractor and the scorer. While any
Freelance row is on file, run no `rescore.py` and no `backfill_pay.py` on old
code. Do not restore the backup.

```bash
cd /opt/biz-admin/medtech-radar && sudo -u radar env PYTHONDONTWRITEBYTECODE=1 /opt/biz-admin/radar-venv/bin/python -c "import sqlite3; c = sqlite3.connect('file:db/radar.sqlite?mode=ro', uri=True); print(c.execute(\"SELECT COUNT(*) FROM opportunities WHERE lane IS NOT NULL\").fetchone()[0], 'Freelance rows on file')"
```
