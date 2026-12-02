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
  nothing from Upwork.
- Other Upwork mail, a digest, a membership notice or a message, is logged in
  the inbox run's note and left.
- Jobs has two tabs under its title, Roles and Freelance. Roles is the page as
  it was. Freelance lists the alerts in four groups: New, Applied, Other
  alerts and Closed.
- Home has a sixth tile, Freelance, with New and Applied.
- Settings has Freelance keywords, under Scoring.
- Radar's health counts an alert the reader could not follow, under Needs you.
- Eight new nullable columns on `opportunities`. Two new lines in the
  preferences file. No new table, no new route, no prompt change, no workflow
  change.

## Before you rely on it: the reader has not seen a real alert

The code that reads an alert was written without a real one within reach. It
is built so that an alert it cannot follow still lands as a row, under its
subject line, with the fault said. But until it has been checked against real
alerts, expect some to land that way, or with a field missing.

When two or three alerts have arrived in the Radar inbox, open each in Gmail,
then the three-dot menu, then Download message, and save the `.eml` files to
`C:\Users\User\Downloads\upwork-alerts\` on the Windows machine. A session
there scrubs them into `test/fixtures/upwork/` (the folder's README says how)
and fixes the reader against them. Until then the suite's `freelance lane`
runner fails on one check, on purpose, and says this.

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

Expect the four python-docx Word checks to fail, as on main, and one more:
the `freelance lane` runner's last check, which begins `ON PURPOSE` and fails
until real alerts are on file. Every other check in that runner passes.

## The deploy

1. Back up, and check nothing is running.

   ```bash
   cd /opt/biz-admin/medtech-radar && sudo -u radar bash scripts/backup_radar.sh && { pgrep -a python | grep -E 'process_email|check_jobs|check_signals|build_digest|rescore|regate|backfill|auto_read|read_first' || echo 'nothing running'; }
   ```

2. See whether the inbox has already turned an Upwork alert into an ordinary
   role, before anything changes. This reads only. It lists every row not
   added by hand whose link is on Upwork or behind an Outlook Safe Links
   wrapper, which are the rows step 7 moves, and every row filed under Other
   email alerts since 1 Dec, which are worth a look by eye. A `scored_at`
   date on a row means a paid score was spent on it. On 2 Dec the live pages
   showed none at 11:23 UTC and one at 12:15, row 2684, which the inbox run of
   12:01 had made from a forwarded alert and scored.

   ```bash
   cd /opt/biz-admin/medtech-radar && sudo -u radar env PYTHONDONTWRITEBYTECODE=1 /opt/biz-admin/radar-venv/bin/python -c "import sqlite3; c = sqlite3.connect('file:db/radar.sqlite?mode=ro', uri=True); c.row_factory = sqlite3.Row; rows = [dict(r) for r in c.execute(\"SELECT id, title, company, source, tier, scored_at, first_seen, source_url FROM opportunities WHERE added_at IS NULL AND (source_url LIKE '%upwork.com%' OR source_url LIKE '%safelinks.protection.outlook.com%' OR (source = 'email-other' AND first_seen >= '2026-12-01'))\")]; print(len(rows), 'rows'); [print(r) for r in rows]"
   ```

3. Merge the PR on GitHub, then pull. The commit you are on is kept as the
   rollback point in `.git/rollback-freelance-lane`.

   ```bash
   cd /opt/biz-admin/medtech-radar && { test -s .git/rollback-freelance-lane || sudo -u radar sh -c 'git rev-parse HEAD > .git/rollback-freelance-lane'; } && sudo -u radar git pull --ff-only && sudo -u radar git log --oneline -3
   ```

4. Add the two lines to the live preferences file. This appends them once,
   and does nothing if they are there. Without them the lane uses the same
   list and 14 days, and logs a warning on every run.

   ```bash
   cd /opt/biz-admin/medtech-radar && { grep -q '^freelance_keywords:' config/profile/preferences.md || printf '\n## Freelance.\n\nTwo machine-readable lines, read by the Freelance tab on Jobs and by nothing\nthat scores. The keywords say which Upwork job alerts are New, and the number\nis the days an alert waits with no action before it closes.\n\nfreelance_keywords: medical device, medtech, 62304, 13485, 14971, IVD, IVDR, MDR, FDA, 510(k), SaMD, QMS, design controls, 81001\nfreelance_expire_days: 14\n' | sudo -u radar tee -a config/profile/preferences.md >/dev/null; }; grep -n '^freelance_' config/profile/preferences.md
   ```

   It prints the two lines with their line numbers. The scorer reads this
   whole file, these lines among it. The words above them say that nothing
   that scores reads them.

5. Open the database once by hand, between inbox runs. The first open adds
   the eight columns.

   ```bash
   cd /opt/biz-admin/medtech-radar && sudo -u radar env PYTHONDONTWRITEBYTECODE=1 /opt/biz-admin/radar-venv/bin/python -c "import sys; sys.path.insert(0, 'scripts'); import radar_common as rc; c = rc.get_db(); print(sorted(r[1] for r in c.execute('PRAGMA table_info(opportunities)') if r[1] == 'lane' or r[1].startswith('freelance_'))); print(rc.read_freelance_prefs())"
   ```

   Expect eight names, `freelance_acted_at` to `lane`, then the fourteen
   keywords with `'expire_days': 14` and no WARNING line above them.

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
   score on file, shows as Client not named, and keeps the country the inbox
   filed as its place as the client's country. One you had dismissed arrives
   in Closed. The company record the inbox made for it stays, with one role
   fewer.

   ```bash
   cd /opt/biz-admin/medtech-radar && sudo -u radar env PYTHONDONTWRITEBYTECODE=1 /opt/biz-admin/radar-venv/bin/python scripts/freelance.py move
   ```

   ```bash
   cd /opt/biz-admin/medtech-radar && sudo -u radar env PYTHONDONTWRITEBYTECODE=1 /opt/biz-admin/radar-venv/bin/python scripts/freelance.py move --write
   ```

## After

- Open Jobs. The two tabs are under the title. Freelance says "No alerts yet."
  until the first alert arrives.
- When one has, open it, press Mark applied, then Undo applied. That is the
  write round trip for this lane.
- If the money card says Check the rate, set One US dollar under Scoring in
  Settings. The card then says what is left in pounds after Upwork's fee.
- Look at Radar's health. An alert the reader could not follow is counted
  under Needs you. If one is, that is the reader needing a real alert to be
  fixed against: save its `.eml` as above.
- Of the two alerts forwarded by hand on 2 Dec, one reached the inbox run of
  12:01 UTC and was scored as an ordinary role, row 2684, before this lane
  was on the box. Step 7 moves it. The other had not shown by 12:27, and no
  email was marked failed. Look for it in the Radar inbox, its Spam among it,
  and for the `radar-processed` label on it.
- Look at the subject line of a real alert in the Radar inbox. The lane takes
  an email as an alert where its subject says New job alert, as the brief
  gives it. Upwork mail that holds job links under any other subject is left,
  and the inbox run's note says so with the number of job links, for example
  `upwork mail, not a job alert, nothing kept, 3 job links in it`. If you see
  that note for mail you meant as alerts, the subject rule needs widening.

## n8n

Nothing in n8n changes. The inbox trigger takes every email without the
`radar-processed` or `radar-failed` label, whoever sent it, and hands it to
`process_email.py`, which now tells Upwork mail apart itself. An Upwork email
comes back as processed, so it is labelled and marked read like any other. One
that cannot be kept comes back the way a failed extraction does, so the
workflow tries it three times and then files it under `radar-failed`.

The workflow hands over the first 16,000 characters of an email's text part,
as it always has. An alert with many jobs and long wrapped links could be
longer than that, and the jobs past the cut would not be seen. The saved
`.eml` files will show whether a real alert comes near it.

Two things outside this repository are worth a look when the forwarding from
the other mailbox goes on:

- Gmail may file forwarded mail under Spam, where the trigger never looks. In
  the Radar inbox, a filter on the forwarding address with Never send it to
  Spam stops that.
- A redirect rule in the other mailbox sends the alert on as Upwork wrote it.
  A forward rule wraps it. The lane reads both.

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
