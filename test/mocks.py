"""Deterministic mock extractor and scorer for offline acceptance tests.

There is no API key on this machine tonight, so the acceptance tests run the
whole pipeline with these keyword heuristics standing in for the Claude calls.
They are deliberately simple, deterministic and honest. A fractional IVD
director role near Ghent scores high, a generic test role scores low, and a
great CV fit at a poor day rate gets a high cv_match and a collapsed
want_match, exactly the spread the real scorer is asked for.

Both functions take the user_content string that scripts/score_item.py builds
for the real model and return a JSON string in the same shape the prompts
demand. radar_common.claude_call passes them through as mock_fn.

WS2 extends mock coverage in test/mocks_signals.py, not here.
"""

from __future__ import annotations

import json
import re
import sys
from datetime import date, timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

import radar_common
import engagement

URL_RE = re.compile(r"https?://\S+")
CURRENCY_RE = re.compile(r"[£€$]\s?\d")
AMOUNT_RE = re.compile(r"[£€$]\s?([\d,]+)")
DAY_RATE_HINT = re.compile(r"(per day|a day|/day|day rate)", re.IGNORECASE)

MEDTECH = re.compile(
    r"\b(medical|medtech|ivd|diagnostic|diagnostics|in vitro|photonic|photonics)\b",
    re.IGNORECASE)
LEADERSHIP = re.compile(r"\b(director|head of|manager|team lead|vp)\b", re.IGNORECASE)
REGULATED = re.compile(r"\b(62304|13485|regulated|regulatory|mdr|ivdr)\b", re.IGNORECASE)
ENGAGEMENT = re.compile(r"\b(fractional|interim)\b", re.IGNORECASE)
NEAR_BASE = re.compile(r"\b(belgium|ghent|leuven|brussels|remote|hybrid)\b", re.IGNORECASE)
DIRECTOR = re.compile(r"\bdirector\b", re.IGNORECASE)
ONSITE = re.compile(r"on.?site", re.IGNORECASE)
FLEXIBLE = re.compile(r"\b(hybrid|remote)\b", re.IGNORECASE)
TEST_WORDS = re.compile(r"\b(test|testing|qa|quality)\b", re.IGNORECASE)
SOFTWARE = re.compile(r"\bsoftware\b", re.IGNORECASE)
IVD = re.compile(r"\b(ivd|in vitro)\b", re.IGNORECASE)

# The mock's working marker for a director level day rate. Heuristic only.
DAY_RATE_FLOOR = 700


def _payload(user_content: str) -> dict:
    """Pull the JSON payload out of the user message the scripts build."""
    return radar_common.extract_json(user_content)


# ------------------------------------------------------------------ extractor

def mock_extractor(user_content: str) -> str:
    """Parse job blocks out of an alert email body.

    A block is the run of non-empty lines directly above a line containing a
    URL, bounded by a blank line or a previous URL line. Within a block the
    first line is the title, a line with a currency amount is the salary, and
    a separator line (middle dot or hyphen, no currency) is company/location.
    """
    email = _payload(user_content)
    if "RADAR-POISON" in (email.get("subject") or ""):
        # Simulates a model losing the plot so tests can exercise the
        # extraction retry cap. Never valid JSON, whatever the retry says.
        return "EXTRACTION NOISE {{{ not json"
    body = email.get("body_text", "") or ""
    lines = body.splitlines()
    opportunities = []
    for i, line in enumerate(lines):
        match = URL_RE.search(line)
        if not match:
            continue
        block = []
        j = i - 1
        while j >= 0 and lines[j].strip() and not URL_RE.search(lines[j]):
            block.insert(0, lines[j].strip())
            j -= 1
        if not block:
            continue
        url = match.group(0).rstrip(">.,)")
        salary = next((l for l in block if CURRENCY_RE.search(l)), "")
        company, location = "", ""
        for l in block[1:]:
            if CURRENCY_RE.search(l):
                continue
            if " · " in l or " - " in l:
                sep = " · " if " · " in l else " - "
                company, _, location = l.partition(sep)
                break
        opportunities.append({
            "company": company.strip(),
            "title": block[0],
            "location": location.strip(),
            "salary_rate": salary,
            **_pay_fields(salary),
            "source_url": url,
            "posted_date": "",
        })
    return json.dumps({"opportunities": opportunities})


_PERIOD_HINTS = (
    (re.compile(r"(per annum|a year|/year|per year|annually)", re.IGNORECASE), "year"),
    (re.compile(r"(per day|a day|/day|day rate|daily)", re.IGNORECASE), "day"),
    (re.compile(r"(per hour|an hour|/hour|hourly|p/h)", re.IGNORECASE), "hour"),
)
_CURRENCY_HINTS = (("£", "GBP"), ("€", "EUR"), ("$", "USD"))
_PAY_AMOUNT_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")


def _pay_fields(salary_text: str) -> dict:
    """Structured pay off the verbatim text, mirroring the extractor prompt.

    Extraction only, exactly like the real prompt demands. No conversion,
    no judgement, nulls when nothing usable is stated.
    """
    out = {"pay_currency": "", "pay_period": "",
           "pay_min": None, "pay_max": None}
    text = salary_text or ""
    for symbol, code in _CURRENCY_HINTS:
        if symbol in text:
            out["pay_currency"] = code
            break
    for pattern, period in _PERIOD_HINTS:
        if pattern.search(text):
            out["pay_period"] = period
            break
    amounts = [float(m.group(0).replace(",", ""))
               for m in _PAY_AMOUNT_RE.finditer(text)]
    # "6 month contract" style trailing numbers are not pay. Keep amounts
    # that look like money, meaning two digits or more.
    amounts = [a for a in amounts if a >= 10]
    if amounts:
        out["pay_min"], out["pay_max"] = min(amounts), max(amounts)
    return out


# --------------------------------------------------------------------- scorer

def _day_rate(text: str) -> tuple[bool, int]:
    """(is_day_rate, highest_amount). Currency symbol agnostic on purpose."""
    if not DAY_RATE_HINT.search(text):
        return False, 0
    amounts = [int(m.group(1).replace(",", "")) for m in AMOUNT_RE.finditer(text)]
    return True, max(amounts) if amounts else 0


_ASK_BULLET = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+(.+?)\s*$")
_ASK_STOP = frozenset((
    "with", "that", "this", "from", "have", "will", "your", "their", "other",
    "such", "into", "also", "able", "work", "working", "experience",
    "years", "year", "strong", "good", "knowledge", "understanding", "ability"))
_MONEY_QUOTE = re.compile(
    r"£\s?\d[\d,]*(?:\.\d+)?k?(?:\s*(?:-|–|to)\s*£?\s?\d[\d,]*(?:\.\d+)?k?)?"
    r"(?:\s*(?:per|a|/)\s*(?:day|year|annum|hour|yr))?", re.IGNORECASE)
_PAY_WORDS = re.compile(
    r"\b(competitive(?: salary| rate| package)?|negotiable|market rate"
    r"|depending on experience)\b", re.IGNORECASE)


def _cv_fixture_lines() -> list[str]:
    """The lines of the fixture CV, numbered the way the scorer numbers a CV."""
    import cv_store
    text = (REPO_ROOT / "test" / "fixtures" / "profile_snapshot.md"
            ).read_text(encoding="utf-8")
    return cv_store.cv_lines(text)


def _mock_sentence(ask: str) -> str:
    """The advert sentence an ask came from, as the scorer would copy it: the
    bullet's own words. RADAR-BADSENTENCE gives words that are not in the
    advert, RADAR-NOSENTENCE gives none and RADAR-CUTSENTENCE gives the
    bullet with its last letter cut, so its last word is not a whole word of
    the advert."""
    if "RADAR-BADSENTENCE" in ask:
        return "You will be expected to lead a team of forty engineers."
    if "RADAR-NOSENTENCE" in ask:
        return ""
    if "RADAR-CUTSENTENCE" in ask:
        return ask[:-1]
    return ask


def _mock_asks(description: str) -> list[dict]:
    """Each bulleted line of the description as an ask, judged against the
    fixture CV by the words they share. Two shared words on one line is met,
    one is partly, none is missing. A few marker words make the odd cases a
    test needs: RADAR-UNANCHORED cites a line that does not exist,
    RADAR-BLANKLINE cites a blank one, RADAR-TEXTLINE cites a real one as text.
    Each ask carries its sentence (_mock_sentence), and a partly or missing
    one its short reason (_mock_why); a met one gives an empty reason.
    """
    asks = [dict(a, sentence=_mock_sentence(a["ask"]), why=_mock_why(a))
            for a in _mock_asks_judged(description)]
    return asks


def _mock_why(ask: dict) -> str:
    """The short reason the scorer gives a partly or missing ask, in its own
    words. RADAR-LONGWHY gives one of 30 words, RADAR-QUOTEWHY gives the
    ask's own bullet, which is a quote of the advert, and RADAR-NOWHY none."""
    words = ask["ask"]
    if ask["status"] == "met" or "RADAR-NOWHY" in words:
        return ""
    if "RADAR-LONGWHY" in words:
        return " ".join(["The CV names the standard but not the work"] * 3 + ["at all"] * 3)
    if "RADAR-QUOTEWHY" in words:
        return words
    if ask["status"] == "partly":
        return "Part of this is on the CV. The rest is not named."
    return "Nothing on the CV names this."


def _mock_asks_judged(description: str) -> list[dict]:
    cv = _cv_fixture_lines()
    asks = []
    for raw in (description or "").splitlines():
        found = _ASK_BULLET.match(raw)
        if not found or len(asks) >= 25:
            continue
        ask = found.group(1)
        if "RADAR-UNANCHORED" in ask:
            asks.append({"ask": ask, "status": "met", "cv_lines": [9999]})
            continue
        if "RADAR-BLANKLINE" in ask:
            asks.append({"ask": ask, "status": "partly", "cv_lines": [2]})
            continue
        if "RADAR-TEXTLINE" in ask:
            asks.append({"ask": ask, "status": "met", "cv_lines": ["21"]})
            continue
        words = {w for w in re.findall(r"[a-z0-9][a-z0-9.\-]{3,}", ask.lower())
                 if w not in _ASK_STOP}
        scored = []
        for n, line in enumerate(cv, 1):
            low = line.lower()
            hits = sum(1 for w in words if w in low)
            if hits:
                scored.append((hits, -n, n))
        scored.sort(reverse=True)
        if scored and scored[0][0] >= 2:
            asks.append({"ask": ask, "status": "met",
                         "cv_lines": [n for _h, _neg, n in scored[:2]]})
        elif scored:
            asks.append({"ask": ask, "status": "partly",
                         "cv_lines": [scored[0][2]]})
        else:
            asks.append({"ask": ask, "status": "missing", "cv_lines": []})
    return asks


_PATTERN_SENTENCE = re.compile(
    r"[^.\n]*\b(?:hybrid|remote|on.?site|in (?:the|our) \w* ?office"
    r"|days? (?:a|per) week)\b[^.\n]*\.?", re.IGNORECASE)
_PATTERN_DAYS = re.compile(
    r"\b([1-5]|one|two|three|four|five)\b(?:\s*(?:-|–|to|or)\s*"
    r"([1-5]|one|two|three|four|five))?\s+days?\b", re.IGNORECASE)
_DAY_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5}


def _mock_work_pattern(description: str) -> tuple[str, int | None]:
    """The working pattern a full description's reply gives: the first
    sentence that names one, as written, and the most days in it. Markers in
    the description give the odd replies: RADAR-NOPATTERN gives none,
    RADAR-BADPATTERN a quote that is not in the advert, and RADAR-FULLTIME the
    right quote with five office days, as a model might misread a hybrid
    pattern."""
    text = description or ""
    if "RADAR-NOPATTERN" in text:
        return "", None
    if "RADAR-BADPATTERN" in text:
        return "Five days a week in the Leeds office.", 5
    found = _PATTERN_SENTENCE.search(text)
    if not found:
        return "", None
    quote = found.group(0).strip()
    days = None
    counted = _PATTERN_DAYS.search(quote)
    if counted:
        days = max(_DAY_WORDS.get(g.lower(), 0) if not g.isdigit() else int(g)
                   for g in counted.groups() if g)
    elif re.search(r"\bremote\b", quote, re.IGNORECASE) and not re.search(
            r"\bhybrid\b", quote, re.IGNORECASE):
        days = 0
    if "RADAR-FULLTIME" in text:
        days = 5
    return quote, days


def _mock_rate_quote(description: str) -> str:
    """The first stretch of the description that states pay, as written."""
    text = description or ""
    if "RADAR-NOQUOTE" in text:
        return ""                      # says there is no pay, whatever is there
    if "RADAR-BADQUOTE" in text:
        return "£999 per day"          # not in the description on purpose
    if "RADAR-LONGQUOTE" in text:
        return text[:400]              # not short on purpose
    money = _MONEY_QUOTE.search(text)
    if money:
        return money.group(0).strip()
    words = _PAY_WORDS.search(text)
    return words.group(0) if words else ""


# A line of the fixture CV. A quote of it is the scorer quoting the CV instead
# of the advert, which no advert holds, so code must drop it.
CV_QUOTE = "oversaw FDA clearance for a Class B IVD"


def _many_reasons(quote: str) -> list[dict]:
    """Six reasons, two more than the cap, for RADAR-REASONS-MANY."""
    return [{"reason": f"Reason number {n} of six", "quote": quote}
            for n in range(1, 7)]


def _mock_card_reasons(opp: dict):
    """The reasons a card's reply gives, from the card it was given.

    Every kind of quote code has to judge is in the one default reply: the
    title as written (kept), a malformed entry (left out and counted), the
    location in other case and spacing (kept, as the card writes it), a line
    of the CV (not on the card, dropped) and a quote of more than 25 words
    (dropped). A marker in the title or the company gives the odd replies:
    RADAR-REASONS-NONE forgets the field, RADAR-REASONS-BAD sends a string in
    place of the list, RADAR-REASONS-MANY sends six.
    """
    title = str(opp.get("title") or "")
    location = str(opp.get("location") or "")
    marker = f"{title} {opp.get('company') or ''}"
    if "RADAR-REASONS-NONE" in marker:
        return None
    if "RADAR-REASONS-BAD" in marker:
        return "the sector passes and so does the rate"
    if "RADAR-REASONS-MANY" in marker:
        return _many_reasons(title)
    reasons: list = []
    if title:
        reasons.append({"reason": "The title is the role as the card names it",
                        "quote": title})
    reasons.append(42)
    if location:
        reasons.append({"reason": "The location is what the location gate read",
                        "quote": "  ".join(location.upper().split())})
    reasons.append({"reason": "The CV evidences the regulated work",
                    "quote": CV_QUOTE})
    reasons.append({"reason": "A quote far longer than a quote may be",
                    "quote": " ".join(["advert"] * 26)})
    return reasons


def _mock_spec_reasons(description: str):
    """The reasons a full description's reply gives, from the description.

    The same kinds as a card's, held to the description: the first ask as
    written (kept), the next one in other case and spacing (kept, as the
    description writes it), an entry with no reason (left out and counted), a
    line of the CV (not in the description, dropped), and the description's
    own first thirty words (in it, and dropped for being over 25 words). The
    same three markers, in the description, give the odd replies.
    """
    text = description or ""
    if "RADAR-REASONS-NONE" in text:
        return None
    if "RADAR-REASONS-BAD" in text:
        return {"reason": "a reason that is not in a list"}
    words = text.split()
    bullets = [m.group(1) for m in (_ASK_BULLET.match(line)
                                    for line in text.splitlines()) if m]
    first = bullets[0] if bullets else " ".join(words[:8])
    if "RADAR-REASONS-MANY" in text:
        return _many_reasons(first)
    second = bullets[1] if len(bullets) > 1 else first
    long_quote = (" ".join(words[:30]) if len(words) > 25
                  else " ".join(["advert"] * 26))
    return [
        {"reason": "The first ask is the heart of the role", "quote": first},
        {"reason": "The second ask is close behind",
         "quote": "  ".join(second.upper().split())},
        {"quote": "an entry that gives no reason"},
        {"reason": "The CV evidences the regulated work", "quote": CV_QUOTE},
        {"reason": "The opening runs on too long to quote", "quote": long_quote},
    ]


def mock_scorer(user_content: str) -> str:
    """Deterministic four-gate scoring. No model, no network, no guessing.

    Fixtures cover all four tiers on purpose, because a tiering change that
    only ever sees one shape is untested. An opportunity that carries
    "basis": "spec" is a full description, and the reply then also holds the
    asks and the pay quote, the way the prompt demands for one. Every reply
    carries reasons with quotes, of the card or of the description, among
    them every kind of quote code has to keep or drop.
    """
    import json as _json
    opp = _payload(user_content)
    title = str(opp.get("title") or "")
    company = str(opp.get("company") or "")
    # One fixture exists to be unscorable, so the pipeline's failure path is
    # exercised rather than assumed. It stays unparseable in v2.
    # It fails on the way in and scores on the way back, which is what
    # makes rescore.py a testable thing rather than an assertion of faith.
    # A full description is always a way back, it is never the first score.
    if ("nebulon" in company.lower() and not opp.get("rescore")
            and opp.get("basis") != "spec"):
        return "SCORING NOISE {{{ not json"
    location = str(opp.get("location") or "")
    salary = str(opp.get("salary_rate") or "")
    low = f"{title} {company}".lower()
    loc_low = location.lower()

    medtech = any(w in low for w in ("ivd", "diagnost", "medical", "medtech",
                                     "clinical", "biosens", "device"))
    adjacent = any(w in low for w in ("defence", "aerospace", "utilit", "nuclear"))
    leadership = any(w in low for w in ("director", "head of", "lead", "manager",
                                        "principal", "architect"))
    cv = 93 if (medtech and leadership) else 84 if medtech else \
         76 if adjacent else 55 if leadership else 30

    relocation = "relocat" in loc_low
    remote = "remote" in loc_low
    onsite_far = ("on-site" in loc_low or "onsite" in loc_low) and \
                 not any(c in loc_low for c in ("london", "surrey", "sussex",
                                                "guildford", "brighton", "belgium",
                                                "ghent", "leuven"))
    loc_class = ("relocation" if relocation else "remote" if remote
                 else "onsite-far" if onsite_far else
                 "hybrid" if "hybrid" in loc_low else "local")
    loc_pass = loc_class in ("remote", "hybrid", "local")

    # Rate is code's alone, from the extractor's pay columns, so the reply
    # carries no rate verdict and no question, as the prompt asks.
    engagement_type, engagement_note = engagement.classify(f"{title} {salary}")

    reply = {
        "company": company, "role_title": title, "location": location,
        "source_url": opp.get("source_url", ""),
        "gate_sector": bool(medtech or adjacent),
        "gate_sector_note": ("medtech" if medtech else
                             "adjacent, regulated" if adjacent else
                             "generic software, out of sector"),
        "cv_match": cv,
        "gate_cv_note": f"evidence supports {cv}",
        "gate_location": loc_pass,
        "gate_location_note": ("relocation required" if relocation else
                              "workable from home" if loc_pass else
                              "full time on site beyond commuting distance"),
        "location_class": loc_class,
        "ir35": "outside" if "outside ir35" in salary.lower() else "",
        "engagement_type": engagement_type, "engagement_note": engagement_note,
        "one_line_why": "Judged against the four gates.",
        "suggested_action": "Read it and decide.",
        "act_by": "",
    }
    card_reasons = _mock_card_reasons(opp)
    if card_reasons is not None:
        reply["reasons"] = card_reasons
    if opp.get("basis") == "spec":
        description = str(opp.get("description") or "")
        spec_reasons = _mock_spec_reasons(description)
        reply.pop("reasons", None)
        if spec_reasons is not None:
            reply["reasons"] = spec_reasons
        # The advert settles what the card guessed: a medtech word in the
        # description makes the sector pass, as the real model would read it.
        if MEDTECH.search(description):
            reply["gate_sector"] = True
            reply["gate_sector_note"] = "medtech, from the description"
            reply["cv_match"] = max(cv, 84)
        if "RADAR-NOASKS" not in description:     # else a reply that forgot its asks
            reply["asks"] = _mock_asks(description)
        reply["rate_quote"] = _mock_rate_quote(description)
        reply["work_pattern_quote"], reply["office_days"] = _mock_work_pattern(description)
        if "RADAR-LOW" in description:
            reply["cv_match"] = 25     # a full description that sinks the role
        if "RADAR-NOISE" in description:
            return "SPEC NOISE {{{ not json"
    return _json.dumps(reply)



def mock_enricher(user_content: str) -> str:
    """Deterministic company enrichment. No network, no model, no guessing.

    Reads only what the caller sent, the same discipline the real prompt is
    held to, so a test that expects an empty field gets one. The Veltrix
    fixture carries a full house, everything else comes back mostly empty,
    which is the honest shape of a first sighting.
    """
    import json as _json
    try:
        payload = _json.loads(user_content)
    except (ValueError, TypeError):
        payload = {}
    name = str(payload.get("company") or "")
    text = (str(payload.get("item_text") or "")
            + " " + str(payload.get("company_site_text") or "")).lower()
    low = name.lower()

    if "veltrix" in low:
        return _json.dumps({
            "what_they_build": "Point of care IVD analysers for hospital labs.",
            "stage": "series a", "country": "Belgium", "city": "Ghent",
            "ecosystem": "imec",
            "software_content": "Embedded firmware and a clinician facing results application.",
            "people": [{"name": "Anke De Vos", "role": "ceo"},
                       {"name": "Pieter Maes", "role": "cto"}],
            "sources": {"what_they_build": "site", "stage": "item", "country": "item",
                        "city": "item", "ecosystem": "item",
                        "software_content": "site", "people": "site"},
        })
    if "northvale" in low:
        return _json.dumps({
            "what_they_build": "Molecular diagnostics for infectious disease.",
            "stage": "seed", "country": "United Kingdom", "city": "Cambridge",
            "ecosystem": "", "software_content": "",
            "people": [],
        })
    # The common case. A name, maybe a country, nothing else, and the empty
    # fields stay empty rather than being filled with something plausible.
    return _json.dumps({
        "what_they_build": "", "stage": "",
        "country": "Belgium" if "belgium" in text or "ghent" in text else "",
        "city": "", "ecosystem": "", "software_content": "", "people": [],
    })


def mock_drafter(user_content: str) -> str:
    """Deterministic announcement-day drafts. Playbook shape, no selling.

    Reads the supplied text for a specific detail, the same discipline the
    real prompt is held to, and returns an empty comment when there is
    nothing specific to say rather than inventing enthusiasm.
    """
    import json as _json
    try:
        payload = _json.loads(user_content)
    except (ValueError, TypeError):
        payload = {}
    company = str(payload.get("company") or "the company")
    article = str(payload.get("article_text") or "")
    headline = str(payload.get("headline") or "")
    haystack = f"{article} {headline}".lower()

    detail = ""
    for word, phrase in (("oct", "the multi-spot OCT approach"),
                         ("biosensor", "the self-cleaning biosensor work"),
                         ("metalens", "the metalens manufacturing route"),
                         ("assay", "the assay side of it"),
                         ("diagnost", "the diagnostics angle")):
        if word in haystack:
            detail = phrase
            break

    comment = (f"Congratulations on the round. {detail.capitalize()} is the "
               "part I would not have expected to see working this early."
               ) if detail else ""
    note = ("Congratulations on the round. I run software at a Belgian "
            "photonics diagnostics spin-off, so I know a little of the road "
            "ahead. If IEC 62304 or ISO 13485 ever land on your desk, happy "
            "to compare notes. Always good to know the neighbours.")
    return _json.dumps({"comment": comment, "connection_note": note})


# The rate change (claude/rate-not-stated, prompt 3c8e6c63) as edits to
# prompts/scorer.md, each (the text now, the text before). prompt_before_rate
# undoes them and gives the file as Prepare application final left it,
# 1b1ffb78, so the runners that hold an earlier prompt byte for byte still can.
RATE_PROMPT_EDITS = [
    ('<!-- MedTech Radar scorer prompt. v2.1, 16 November 2026. Four gates, no combined score. Rate is judged in code and the model gives no rate verdict and no question. -->\n',
     '<!-- MedTech Radar scorer prompt. v2.0, 3 August 2026. Four gates, no combined score. -->\n'),
    ('Rate is judged in code from the pay the advert states, against the floors in\nthe preferences file. Do not judge it and do not return a rate verdict, a rate\nnote or a question. An advert with no figure is not stated, which code reads as\nneither a pass nor a fail.\n',
     "Two floors are in the preferences file, day_rate_floor_gbp and\nsalary_floor_gbp. Each stated figure meets the floor of its own kind. Never\nconvert one into the other:\n\n- A stated **day rate** gates against the day floor. rate_basis day-rate.\n- A stated **annual salary** gates against the salary floor, as stated, never\n  divided into a day rate. rate_basis salary.\n- A stated **hourly rate** times eight gates against the day floor. rate_basis\n  hourly.\n- Stated at or above its floor, pass. Stated below its floor, fail.\n- A **range** gates on its **top** figure, and the entry shows the whole range.\n- **Unstated passes**, rate_basis unstated, and the note reads exactly, rate\n  unstated, that's your first question.\n"),
    ('Return gate results only. The tier is derived in code from your gates and the\nRate gate code judges, not by you, so do not name one. Code also writes the one\nquestion a role in the middle tier carries, so do not write one.\n',
     'Return gate results only. The tier is derived in code from your gates, not by you,\nso do not name one.\n'),
    (' "ir35": "", "engagement_type": "", "engagement_note": "",\n "one_line_why": "", "suggested_action": "", "act_by": "",\n',
     ' "gate_rate": true, "gate_rate_note": "", "rate_stated": true,\n "rate_value": null, "rate_basis": "", "ir35": "",\n "engagement_type": "", "engagement_note": "",\n "one_line_why": "", "question_text": "", "suggested_action": "", "act_by": "",\n'),
    ('advert says, beside the card fields. Judge the same gates by the same rules as\nabove, and leave Rate to code as above. What the description says outranks\nwhat the card guessed, so where it settles the sector, the location or the type\nof engagement differently from the card, the description wins.\n',
     'advert says, beside the card fields. Judge the same four gates by the same rules\nas above. What the description says outranks what the card guessed, so where it\nsettles the sector, the location, the pay or the type of engagement differently\nfrom the card, the description wins.\n'),
]


def prompt_before_rate(text: str) -> str:
    """scorer.md with the rate change taken out, the file at 1b1ffb78. The
    read-first change since is taken out first (prompt_before_read)."""
    text = prompt_before_read(text)
    for now, before in RATE_PROMPT_EDITS:
        if text.count(now) != 1:
            raise ValueError("the scorer prompt is not the one the rate change left")
        text = text.replace(now, before)
    return text


# Read the advert first (claude/read-advert-first, 30 Nov) as edits to
# prompts/scorer.md, each (the text now, the text before), all of them below
# the full description marker, so the card part is the rate change's byte for
# byte. prompt_before_read undoes them and gives the file as the rate change
# left it, 3c8e6c63.
READ_PROMPT_EDITS = [
    ("### The working pattern\n\nwork_pattern_quote is the shortest stretch of the description, copied character\nfor character, that says where the work is done and how often the person must\nbe in an office or on site, such as hybrid with three days a week in the London\noffice, or fully remote. Do not add words to it, shorten inside it or correct\nit. If the description says nothing about where or how often the work is done,\nwork_pattern_quote is an empty string.\n\noffice_days is the most days a week the advert asks the person to spend in an\noffice or on site, a whole number from 0 to 5. Fully remote is 0, and full-time\non site or office based is 5. At least three days a week is 3, and two to three\ndays a week is 3. A hybrid pattern is never 5. Where the advert gives no number\nof office days, office_days is null. Days spent travelling to customers or\nsuppliers are not office days.\n\nCode reads both and judges Location for an office in London against\nlondon_office_days_max in the preferences file. A hybrid pattern is never\nfull-time on site, and no note calls one so.\n\n### The reasons\n",
     "### The reasons\n"),
    ("Return the same JSON as above, with asks, rate_quote, work_pattern_quote and\noffice_days added at the end of it.\n",
     "Return the same JSON as above, with asks and rate_quote added at the end of it.\n"),
    (' "rate_quote": "", "work_pattern_quote": "", "office_days": null',
     ' "rate_quote": ""'),
]


def prompt_before_read(text: str) -> str:
    """scorer.md with the read-first change taken out, the file at 3c8e6c63."""
    for now, before in READ_PROMPT_EDITS:
        if text.count(now) != 1:
            raise ValueError("the scorer prompt is not the one the read-first change left")
        text = text.replace(now, before)
    return text
