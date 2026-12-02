# Preferences. Working defaults, edit me.

These are working defaults prefilled from the current strategy notes. Luke edits
this file and the scorer treats it as the single source of truth on what he
wants. Capability lives in the CV. Desire lives here. The tracked copy at
config/preferences.template.md and the live copy at
config/profile/preferences.md start identical. Edit the live copy.

## Engagement types, in priority order.

1. Fractional or interim software director for medtech and IVD companies.
2. IEC 62304 and ISO 13485 consulting and audit preparation.
3. The fixed scope IEC 62304 gap assessment.
4. Specialist medtech test consulting through LKeoghQA.

Generic testing roles and generic software roles score low regardless of pay.

## Rates.

Director level day rates in line with the current engagement, and a salary
floor for permanent posts. The two machine-readable lines below are read by
the scorer and by the gating code, so changing a number here changes it
everywhere at once. A day rate meets the day floor, an hourly rate times
eight meets the day floor, and an annual salary meets the salary floor as
stated. Nothing converts between them.

day_rate_floor_gbp: 750
salary_floor_gbp: 100000

Rate is judged in code from the stated figure, never by the scorer. A stated
figure at or above its floor passes and one under it fails, which is one
question away, would they move on the rate. A rate with no figure, competitive
included, is not stated. That's neither a pass nor a fail, and it's the first
question to ask.

## Location and travel.

Home base West Sussex. Comfortable with Belgium and wider European travel in a
hybrid pattern, with an established rhythm around Ghent and Leuven. Fully
remote works well. Full time relocation is a deal breaker.

## Sectors.

Software driven medical devices and IVD first, photonics and diagnostics
especially. Adjacent regulated sectors, defence, aerospace, utilities, are
acceptable as bridge work but score below medtech. Unregulated sectors score
lowest.

## Scoring thresholds.

Two machine-readable lines, read by the gating code.

cv_pass_score: 70
cv_floor_score: 40

## Reading the advert.

Two machine-readable lines, read by the gating code. An office in London
passes at or under london_office_days_max office days a week and fails over
it. The automatic read of a promising role's advert stops for the day after
auto_read_daily_cap reads, and the rest wait for the next run.

london_office_days_max: 3
auto_read_daily_cap: 50

## Freelance.

Three machine-readable lines, read by the Freelance tab on Jobs and by Radar's
health, and left out of what the scorer is handed. The keywords say which
Upwork job alerts are New, matched as whole words. The first number is the
days an alert waits with no action before it closes, counted from the alert's
own date. The second is the days with no alert at all before Radar's health
shows it.

freelance_keywords: medical device, medtech, 62304, 13485, 14971, IVD, IVDR, MDR, FDA, 510(k), 510k, SaMD, QMS, MDSAP, design controls, 81001
freelance_expire_days: 14
freelance_no_alert_days: 21

## Title and keywords.

Lines the dashboard's scoring panel manages in place. The scorer reads
them as part of this file, so what is written here shapes want_match.

target_title: Fractional software director, medtech and IVD
keywords: IEC 62304, ISO 13485, IVD, medical devices, fractional, interim

## Welcome.

Optional. Home's welcome greets you by the first name on this line, and says
"Good morning." without a name while it is empty. Only Home uses it, though
the scorer reads this whole file, this line included.

first_name:
