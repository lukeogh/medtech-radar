# Box checks: your rating (branch claude/role-feedback)

For LXC 110, the checkout at `/opt/biz-admin/medtech-radar`. Paste each block
into MobaXterm as it stands. The suite works on a copy and touches nothing
live. Only the deploy steps write, and none of them spends.

This branch sits on `claude/read-advert-first`. Merge and deploy that one
first (`docs/box-checks-read-advert-first.md`), then this.

## What changes on the box

- The Jobs role pane has a section, Your rating, with Placed right and Placed
  wrong. Saving one writes a row to a new table, `role_ratings`, with what
  Radar showed for the role at that moment. Nothing else is written. A rating
  never changes a role's tier, gates or score.
- Mark applied and Dismiss each leave an implied row in the same table, in
  the same transaction as their stamp. They do and ask what they did before.
  Their undos mark the row undone.
- The Show menu on Jobs has Not yet rated. A role Radar scores or sorts again
  after you rated it comes back to that list, and its pane says where the role
  was when you rated it.
- `scripts/feedback_export.py` prints every rating. It opens the database
  read only.
- One new table and one new route, POST /rate. No new column, no preference
  line, no prompt change, no model call and no fetch.

## The suite, on the box

```bash
cd /opt/biz-admin/medtech-radar
sudo -u radar git fetch origin
sudo -u radar git worktree add --detach /tmp/radar-wt origin/claude/role-feedback
sudo -u radar cp -r config/profile /tmp/radar-wt/config/
cd /tmp/radar-wt
sudo -u radar env PATH=/opt/biz-admin/radar-venv/bin:$PATH RADAR_MOCK=1 bash test/run_all.sh
cd /opt/biz-admin/medtech-radar
sudo -u radar git worktree remove --force /tmp/radar-wt
```

Compare the result with the same run on `origin/claude/read-advert-first`. The
new runner is `your rating (test/run_feedback_test.py)`. The box venv has no
python-docx, so the CV page runner's Word checks fail there on both branches.

## The deploy

1. Back up, and check nothing is running.

   ```bash
   cd /opt/biz-admin/medtech-radar && sudo -u radar bash scripts/backup_radar.sh && { pgrep -a python | grep -E 'process_email|check_jobs|check_signals|build_digest|rescore|regate|backfill|auto_read|read_first' || echo 'nothing running'; }
   ```

2. Merge the PR on GitHub, after the read-advert-first one, then pull. The
   commit you are on is kept as the rollback point in
   `.git/rollback-role-feedback`.

   ```bash
   cd /opt/biz-admin/medtech-radar && { test -s .git/rollback-role-feedback || sudo -u radar sh -c 'git rev-parse HEAD > .git/rollback-role-feedback'; } && sudo -u radar git pull --ff-only && sudo -u radar git log --oneline -3
   ```

3. Open the database once by hand, between inbox runs. The first open makes
   the table.

   ```bash
   cd /opt/biz-admin/medtech-radar && sudo -u radar env PYTHONDONTWRITEBYTECODE=1 /opt/biz-admin/radar-venv/bin/python -c "import sys; sys.path.insert(0, 'scripts'); import radar_common as rc; c = rc.get_db(); print([r[1] for r in c.execute('PRAGMA table_info(role_ratings)')])"
   ```

   Expect sixteen column names, from `id` to `undone_at`.

4. Restart the dashboard.

   ```bash
   docker restart medtech-radar
   ```

## After

Rate one role on Jobs, then:

```bash
cd /opt/biz-admin/medtech-radar && sudo -u radar env PYTHONDONTWRITEBYTECODE=1 /opt/biz-admin/radar-venv/bin/python scripts/feedback_export.py
```

It prints the entry with its role and its snapshot. `--json` gives the same as
JSON.

## Rollback

Code only. A revert commit, then pull and `docker restart medtech-radar`. The
table stays and the old code ignores it. Do not restore the backup.
