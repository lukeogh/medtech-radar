# Box checks: read the advert first (branch claude/read-advert-first)

For LXC 110, the checkout at `/opt/biz-admin/medtech-radar`. Paste each block
into MobaXterm as it stands. The dry run and the suite work on copies and
touch nothing live. Only the deploy steps write, and only the last one spends.

## What changes on the box

- A role scored on its alert card alone has no Location or Rate verdict. Both
  read Not read yet, in the Not stated look, neither a pass nor a fail. Sector
  and CV match are scored from the card as before. The tile shows the place on
  the card, and the pay text on it where that holds a figure. No tile, row,
  reason or archive line says what the advert does or does not contain.
- A card that passes Sector and CV match is One question away, and its row
  leads with Advert not read yet. Top prospects only ever holds a role whose
  full description has been read and scored.
- The inbox reads the advert by itself for those roles: after each email is
  stored, `scripts/auto_read.py` runs Prepare application's own step for each
  role waiting, one public LinkedIn page fetch and one score. Once per role,
  8 to 12 seconds apart, at most `auto_read_daily_cap` a day (50). A fetch that
  fails is logged on the role and in `runs` (workflow `autoread`) and the role
  stays Not read yet. A 429 or a network that is down stops that run.
- Once read, Location is judged in code for an office in London: at or under
  `london_office_days_max` office days a week (3) passes, over it fails,
  full-time on site fails. An advert that says nothing about where or how
  often the work is done is Not stated, never a fail. Elsewhere the scorer's
  verdict stands as before.
- Once read, Rate is judged in code from the advert's own pay line: a salary
  against `salary_floor_gbp`, a day rate against the day floor, a range on its
  top figure, and the reason says when its bottom is under the floor. The
  figure goes on file (`pay_source` description). No figure is Not stated.
- The scorer prompt's full description part asks for the working pattern, so
  the prompt version moves from `3c8e6c63` to `64692aa6`. The card part is
  byte for byte as it was.
- Four nullable columns on `opportunities`: `location_stated`, `auto_read`,
  `auto_read_at`, `auto_read_note`. No new table or route.

## The preference lines

The salary floor already exists. It is `salary_floor_gbp`, the one Settings
labels Permanent salary, and the box reads £100,000 today. Set it to 90,000 on
Settings (Save and re-sort), or by hand. The other two lines are new. Missing,
they fall back to 3 and 50 with one warning per run.

```
salary_floor_gbp: 90000
london_office_days_max: 3
auto_read_daily_cap: 50
```

To add the two new lines by hand, after the deploy:

```bash
cd /opt/biz-admin/medtech-radar && P=config/profile/preferences.md && sudo -u radar cp "$P" "$P.bak-read-first" && { grep -q '^london_office_days_max:' "$P" || printf '\nlondon_office_days_max: 3\n' | sudo -u radar tee -a "$P" >/dev/null; } && { grep -q '^auto_read_daily_cap:' "$P" || printf 'auto_read_daily_cap: 50\n' | sudo -u radar tee -a "$P" >/dev/null; } && grep -nE '^(salary_floor_gbp|london_office_days_max|auto_read_daily_cap):' "$P"
```

## The dry run, before merging

On a copy of the live database, with the branch's code in a detached worktree.
`read_first.py` with no flag opens the database read only and writes nothing.
The copied preferences get the floor and the two lines, so the numbers are the
ones you will see after the deploy. Nothing is fetched and nothing is scored.

```bash
cd /opt/biz-admin/medtech-radar
PY=/opt/biz-admin/radar-venv/bin/python
sudo -u radar git fetch origin
sudo -u radar git worktree add --detach /tmp/radar-read origin/claude/read-advert-first
sudo -u radar cp -r config/profile /tmp/radar-read/config/
sudo -u radar sed -i 's/^salary_floor_gbp:.*/salary_floor_gbp: 90000/' /tmp/radar-read/config/profile/preferences.md
printf '\nlondon_office_days_max: 3\nauto_read_daily_cap: 50\n' | sudo -u radar tee -a /tmp/radar-read/config/profile/preferences.md >/dev/null
sudo -u radar env PYTHONDONTWRITEBYTECODE=1 "$PY" -c "import sqlite3; s = sqlite3.connect('file:db/radar.sqlite?mode=ro', uri=True); d = sqlite3.connect('/tmp/radar-read-copy.sqlite'); s.backup(d); d.close(); print('copied')"
cd /tmp/radar-read
sudo -u radar env PYTHONDONTWRITEBYTECODE=1 "$PY" scripts/read_first.py --db /tmp/radar-read-copy.sqlite
cd /opt/biz-admin/medtech-radar
sudo -u radar git worktree remove --force /tmp/radar-read
rm -f /tmp/radar-read-copy.sqlite
```

What to look for. `not_read` counts the open roles scored on the card alone.
`reset` is the free re-sort: `tiers_before` and `tiers_after` per advert,
`tier_moves`, and `location_after` and `rate_after` with `not read yet` for
every role not read. `would_read` is what the automatic read would take, with
its cost. `judge_again` is the roles with a stored description to score again,
and `passing_sector_and_cv` the ones that could reach Top prospects.

## The suite, on the box

```bash
cd /opt/biz-admin/medtech-radar
sudo -u radar git fetch origin
sudo -u radar git worktree add --detach /tmp/radar-wt origin/claude/read-advert-first
sudo -u radar cp -r config/profile /tmp/radar-wt/config/
cd /tmp/radar-wt
sudo -u radar env PATH=/opt/biz-admin/radar-venv/bin:$PATH RADAR_MOCK=1 bash test/run_all.sh
cd /opt/biz-admin/medtech-radar
sudo -u radar git worktree remove --force /tmp/radar-wt
```

The box venv has no python-docx, so the CV page runner's Word checks fail
there, as before. `run_cv_final_test.py` stops on main as well
(`cv_screen has no attribute 'KEYS'`), before this change.

## The deploy

1. Back up, and check nothing is running.

   ```bash
   cd /opt/biz-admin/medtech-radar && sudo -u radar bash scripts/backup_radar.sh && { pgrep -a python | grep -E 'process_email|check_jobs|check_signals|build_digest|rescore|regate|backfill|auto_read|read_first' || echo 'nothing running'; }
   ```

2. Merge the PR on GitHub, then pull. The commit you are on is kept as the
   rollback point in `.git/rollback-read-first`.

   ```bash
   cd /opt/biz-admin/medtech-radar && { test -s .git/rollback-read-first || sudo -u radar sh -c 'git rev-parse HEAD > .git/rollback-read-first'; } && sudo -u radar git pull --ff-only && sudo -u radar git log --oneline -3
   ```

3. Open the database once by hand, between inbox runs. The first open adds
   the four columns and takes the write lock for a moment.

   ```bash
   cd /opt/biz-admin/medtech-radar && sudo -u radar env PYTHONDONTWRITEBYTECODE=1 /opt/biz-admin/radar-venv/bin/python -c "import sys; sys.path.insert(0, 'scripts'); import radar_common as rc; c = rc.get_db(); print(sorted(r[1] for r in c.execute('PRAGMA table_info(opportunities)') if r[1] in ('location_stated', 'auto_read', 'auto_read_at', 'auto_read_note'))); print(rc.prompt_version())"
   ```

   Expect the four column names and `64692aa6`.

4. The preference lines (above), then restart the dashboard.

   ```bash
   docker restart medtech-radar
   ```

5. The free reset and re-sort, between inbox runs.

   ```bash
   cd /opt/biz-admin/medtech-radar && sudo -u radar env PYTHONDONTWRITEBYTECODE=1 /opt/biz-admin/radar-venv/bin/python scripts/read_first.py --write
   ```

6. When you choose, the paid read of the roles already on file, within the
   day's cap. Run it again on later days for the rest.

   ```bash
   cd /opt/biz-admin/medtech-radar && sudo -u radar env PYTHONDONTWRITEBYTECODE=1 /opt/biz-admin/radar-venv/bin/python scripts/read_first.py --read
   ```

The inbox needs no change in n8n: it runs `process_email.py`, which now reads
the waiting roles after each email. The fetch goes from wherever that runs to
www.linkedin.com, as the page checker's does. An inbox execution takes longer
by about 10 to 40 seconds for each role it reads.

## After

```bash
cd /opt/biz-admin/medtech-radar
Q() { sudo -u radar env PYTHONDONTWRITEBYTECODE=1 /opt/biz-admin/radar-venv/bin/python -c 'import sqlite3, sys; c = sqlite3.connect("file:db/radar.sqlite?mode=ro", uri=True); cur = c.execute(sys.argv[1]); print(" | ".join(d[0] for d in cur.description)); [print(" | ".join("" if v is None else str(v) for v in r)) for r in cur]' "$1"; }
echo '--- no role in Top prospects that was not read (expect 0)'; Q "SELECT COUNT(*) AS top_not_read FROM opportunities WHERE tier = 'top' AND COALESCE(score_basis, '') <> 'spec' AND applied_at IS NULL AND closed_at IS NULL AND dismissed_at IS NULL AND expired_at IS NULL;"
echo '--- the automatic read so far'; Q "SELECT auto_read, COUNT(*) AS roles, MAX(auto_read_at) AS latest FROM opportunities WHERE auto_read IS NOT NULL GROUP BY 1;"
echo '--- its runs'; Q "SELECT ts, workflow, items_in, items_new, outcome, substr(note, 1, 160) AS note FROM runs WHERE workflow IN ('autoread', 'read_first') ORDER BY id DESC LIMIT 10;"
```

## Rollback

Code only. A revert commit, then pull and `docker restart medtech-radar`. The
four columns stay and the old code ignores them. Do not restore the backup.
