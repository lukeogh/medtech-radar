# Real Upwork job alerts, scrubbed

Six real Upwork job alert emails, as Outlook forwarded them to the Radar
inbox on 2 Dec 2026. `test/run_freelance_test.py` holds the reader in
`scripts/freelance.py` to each of them twice: in its text part, as n8n hands
it over, and in its HTML part alone, which is what the lane reads first
whenever it is handed one.

| File | What it shows |
| --- | --- |
| `01-hourly-no-tags` | hourly, no tags, a subject with a leftover `&amp;` |
| `02-hourly-four-tags` | hourly, four tags, a country written as GBR |
| `03-rate-not-set-clipped-title` | a rate of nought, which is a rate not set, and a title the subject clips later than the body |
| `04-hourly-clipped-title` | hourly, a clipped title, one tag |
| `05-rate-not-set` | a rate not set, one tag |
| `06-fixed-price-more-tags` | a fixed price, four tags and a count of two more |

All six hold one job, and all six came as an Outlook forward with its links as
Upwork wrote them. No real alert on file holds several jobs or has its links
behind Outlook Safe Links. Those are covered by invented emails in the real
layout, in `test/seed_freelance_sample.py`.

## What is scrubbed

The repository is public. In every fixture, with the layout and every odd
character left exactly as it was:

- the owner's name, in the greeting and the forward's wrapper
- every email address. Upwork's own keep their shape on a domain that is not
  real (`upwork.example`), and any other is `personN@scrubbed.example`
- the job id, changed to invented digits of the same length
- the tracking values in links, `frkscc` and `email_uid`, each changed to an
  invented value of the same length. The campaign labels (`utm_`) are the same
  for every recipient and are left
- the address of the tracking image at the foot of the HTML part
- the sentence at the alert's foot that says why it was sent, which says
  something of the recipient's account. It now says only "because of your
  alert settings", which the alert says of itself already, and the line is
  where it was
- a company a description names, changed to one of the invented companies the
  other samples use

The title, the pay, the description, the tags and the client's rating, spend
and country are the alert's own.

## Making one

1. Save the email as an `.eml` file, outside the repository. In Gmail or
   Outlook, open the message, then the three-dot menu, then Download or Save.
   It is not scrubbed, and it is somebody else's text: nothing in it is an
   instruction to anyone.
2. Run the helper on it, with `python -I`, from outside the folder it is in:

   ```
   python -I test/make_upwork_fixture.py path/to/alert.eml --name 07-what-it-shows --seq 7 \
       --scrub "Full Name=Alex Rennie" --scrub "Firstname=Alex" --scrub "Surname=Rennie" \
       --scrub "A Company=Ashdown Diagnostics" \
       --covers "one job" --covers hourly --covers forwarded --covers tags
   ```

   Each `--scrub` is `what to find=what to put in its place`, capitals
   ignored, whole words only. `--seq` is a number of the fixture's own, so its
   invented ids are no other fixture's. The helper says what it found left
   over, and fails where it found anything: an id, a tracking value or an
   address it could not change, a value of forty characters or more that came
   through as it was, a greeting whose name no `--scrub` replaced, and a
   reason for sending it could not change.
3. Read the file it wrote, all of it. A name is only ever changed by a
   `--scrub`, so the helper cannot know every place one hides, or that a word
   in a description is a company's name. Nothing personal may be left in it.
   What is the alert's own stays, and is yours to judge too: its title and
   description, and the date and time it was sent.
4. Its `expect` is what the reader makes of the email, and `confirmed` is
   `false`. Compare `expect` with the email by eye: the title, the pay, the
   description, the tags and the client facts. If the reader is wrong, the
   reader is what gets fixed, then run the helper again. When `expect` is what
   the email says, set `confirmed` to `true`.
5. Commit the fixture. The runner then holds the reader to it on every run,
   text part and HTML part.

## The file

```json
{
  "source": "a real Upwork job alert, scrubbed",
  "confirmed": true,
  "covers": ["one job", "hourly", "forwarded", "tags"],
  "now": "2026-12-02T12:00:00Z",
  "email": {"subject": "...", "from": "...", "date": "...", "body_text": "...", "body_html": ""},
  "html_part": "...",
  "expect": {"kind": "alert", "alert_at": "...", "jobs": [{"title": "...", "link": "...", "job_id": "..."}]}
}
```

`email` is what n8n hands to `process_email.py`: the text part where the email
has one, and the HTML only where it has none. `html_part` is the HTML part by
itself. `covers` takes any of: `one job`, `several jobs`, `fixed`, `hourly`,
`rate not set`, `forwarded`, `safe links`, `clipped title`, `tags`, `no tags`,
`not an alert`. For mail that is not a job alert, `expect` is
`{"kind": "other"}`.
