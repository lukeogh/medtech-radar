# Real Upwork job alerts, scrubbed

This folder is for real Upwork job alert emails, as the Radar inbox received
them, with the owner's name, every email address and every tracking token
taken out. `test/run_freelance_test.py` holds the reader in
`scripts/freelance.py` to them.

There are none here yet. The reader was written on 2 Dec 2026 with no real
alert within reach, from the fields the owner's brief names, so it has not been
checked against one, and the runner fails on purpose until it has. The alerts
the rest of the runner uses are invented, in an invented layout
(`test/seed_freelance_sample.py`). They show the lane works once an alert is
read. They say nothing about whether the reader follows a real one.

## What is needed

At least these, between them:

- one alert that holds a single job, and one that holds several
- a fixed price and an hourly rate
- a copy forwarded and wrapped by the mailbox the alerts are sent to, since
  that is how they reach the Radar inbox
- a copy whose links Outlook Safe Links has rewritten, if the forwarding
  mailbox rewrites them
- a title the email clips, if one turns up
- one piece of Upwork mail that is not a job alert, a digest or a membership
  notice

## Making one

1. In the Radar inbox, open the message, then the three-dot menu, then
   Download message. That saves an `.eml` file, the email exactly as Gmail
   received it. Keep it outside the repository. It is not scrubbed.
2. Run the helper on it. It takes the same parts of the email that n8n hands
   to `process_email.py`, scrubs them, and writes the fixture here:

   ```
   python test/make_upwork_fixture.py path/to/alert.eml --name one-job-hourly \
       --scrub "Full Name=Alex Rennie" --scrub "firstname=Alex" \
       --scrub "mailbox-domain=rennie-qa.example" \
       --covers "one job" --covers hourly --covers forwarded
   ```

   Each `--scrub` is `what to find=what to put in its place`, capitals
   ignored, whole words only. Email addresses are replaced without being asked, each with an
   invented one at `scrubbed.example`, except Upwork's own senders. Links
   lose their tracking tokens: a job link keeps its path, which holds the job
   id, and a Safe Links wrapper keeps the link it wraps.
3. Read the file it wrote, all of it. The helper cannot know every place a
   name or a token hides. Nothing personal may be left in it.
4. Its `expect` is what the reader makes of the email today, and `confirmed`
   is `false`. Compare `expect` with the email by eye: every job, its title as
   the email gives it, its pay, snippet, skills and client facts. If the reader
   is wrong, the reader is what gets fixed, then run the helper again. When
   `expect` is what the email says, set `confirmed` to `true`.
5. Commit the fixture. The runner then checks the reader against it on every
   run, and checks the fixtures cover the list above (`covers`).

## The file

```json
{
  "source": "a real Upwork job alert, scrubbed",
  "confirmed": false,
  "covers": ["one job", "hourly", "forwarded"],
  "now": "2026-12-03T00:00:00Z",
  "email": {"subject": "...", "from": "...", "date": "...", "body_text": "...", "body_html": ""},
  "expect": {"kind": "alert", "jobs": [{"title": "...", "link": "...", "job_id": "..."}]}
}
```

`covers` takes any of: `one job`, `several jobs`, `fixed`, `hourly`,
`forwarded`, `safe links`, `clipped title`, `not an alert`. For mail that is
not a job alert, `expect` is `{"kind": "other"}`.
