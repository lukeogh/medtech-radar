"""Read the advert before judging Location and Rate (owner's brief, 30 Nov).

A LinkedIn role reaches Radar as an alert card, a title, a company and a place.
Sector and CV match are judged from the card. Location and Rate wait for the
advert's full description, and until it is read and scored they are not read
yet, neither a pass nor a fail (radar_common.NOT_READ). This module holds the
rules code applies once it is read, and what a card-only role may say. Pure
functions, no database and no network.

- The working pattern. The scorer is asked for the shortest stretch of the
  description that says where and how often the work is done, and the most
  office days a week it asks for. A quote is used only where it is found in
  the description word for word, else code reads the description itself. Code
  counts the office days in those words, and uses the scorer's number only
  where the words give none, never as full-time on site for a hybrid pattern.
- Location. An office in London passes at or under london_office_days_max
  office days a week (3) and fails over it, full-time on site included. An
  advert that says nothing about where or how often the work is done is not
  stated, never a fail (owner, 17 Nov). Every other place is judged by the
  scorer's rubric, as before.
- Rate. The pay line of the description, held to it word for word, is read
  as a figure: a salary is judged against the salary floor, a day rate against
  the day floor, a range on its top figure, and the reason says so when the
  bottom of a range is under the floor. No figure after a full read is not
  stated.
- Card-only wording. Nothing shown for a role that is not read may say what
  the advert does or does not contain.
"""

from __future__ import annotations

import json
import re

import radar_common as rc

# ------------------------------------------------------------- the pay line
#
# Moved here from prepare_application, which still offers rate_line, so that
# the scorer can read the figure off the same line the page shows.

RATE_QUOTE_MAX = 200             # a pay quote is short or it is not a quote

# The advert's own words for pay that is not a figure. Each is pay only beside
# a pay noun, or in a phrase that is pay in itself, because the bare words turn
# up all over an advert: "a highly competitive market", "non-negotiable",
# "start date negotiable", "a scale depending on experience".
_PAY_NOUN = (r"(?:salary|salaries|rates?|pay|package|packages|compensation"
             r"|remuneration|fees?)")
PAY_WORDS = re.compile(
    r"(?<![\w-])(?:"
    r"competitive\s+(?:salary|rates?|day\s+rates?|pay|package|compensation"
    r"|remuneration)"
    r"|" + _PAY_NOUN + r"\s*(?:is|are|:|-|–)?\s*competitive"
    r"|" + _PAY_NOUN + r"\b[^.\n]{0,30}?\bnegotiable"
    r"|negotiable\s+(?:salary|rates?|day\s+rates?|pay|package)"
    r"|market\s+rate"
    r"|" + _PAY_NOUN + r"\b[^.\n]{0,40}?\b(?:depending|dependent)\s+on\s+experience"
    r")(?![\w-])", re.IGNORECASE)

# What a day, an hour and a year of pay can plausibly be. The page checker's
# reader takes the first sterling figure with a period near it, so a turnover of
# "£50m per year" reads as fifty pounds a year, and is not offered as pay.
_PLAUSIBLE = {"day": (100, 5_000), "hour": (8, 500), "year": (10_000, 1_000_000)}


def _stated_pay(text: str, require_period: bool = True):
    import check_jobs  # the page checker's reader, one rule for both
    return check_jobs.stated_pay(text, require_period=require_period)


def _plausible(pay: dict) -> bool:
    low, high = _PLAUSIBLE.get(pay.get("period"), (0, float("inf")))
    return low <= pay["max"] <= high


def _figure_candidate(flat: str, depth: int = 0) -> str | None:
    """The first sterling figure with a period that pay could be, past any that
    cannot be. Recursion, five deep at most, because this module holds no loop."""
    pay = _stated_pay(flat)
    if not pay:
        return None
    text = pay["text"]
    if 0 < len(text) <= RATE_QUOTE_MAX and _plausible(pay):
        return text
    at = flat.find(text) if text else -1
    if at < 0 or depth >= 5:
        return None
    return _figure_candidate(flat[at + len(text):], depth + 1)


def _pay_candidate(flat: str) -> str | None:
    """Wording in a description that may be pay, by pattern, short and word for word.

    A sterling figure with its period beside it, through the page checker's own
    reader, if it is a figure a day, an hour or a year can be, else one of the
    advert's own pay words beside a pay noun. It cannot tell a salary from a
    bonus or a budget, which is why it only ever speaks beside the scorer.
    """
    figure = _figure_candidate(flat)
    if figure:
        return figure
    words = PAY_WORDS.search(flat)
    return words.group(0) if words else None


def rate_line(description: str, model_quote: str | None) -> dict:
    """What the description says about pay, short and word for word (J21).

    Returns {"quote": text or None, "from": where}. The model is asked for the
    shortest stretch of the advert that states pay, and nothing it writes is
    shown unless that stretch is found in the description, which makes the
    quote the advert's own words: what is returned is the description's
    characters, found without regard to case and with runs of white space
    folded, from model. The finding is radar_common.find_verbatim. A quote that
    is not in the description, or is not short, is not shown, and the pattern
    reader takes a turn over the description instead, from pattern, which is
    word for word by construction. Where that finds nothing either, the model
    said there was pay and the advert cannot be made to show it, from
    unverified.

    A reply that names none is not taken on its word alone, because "the
    description names no pay" is the claim most worth being right about. The
    pattern reader looks too. If it finds wording that may be pay the page
    shows it as a disagreement, from disagrees, and says it may not be pay.
    Only when both find nothing is the answer none.
    """
    quote = rc.flat_text(model_quote)
    flat = rc.flat_text(description)
    if not quote:
        candidate = _pay_candidate(flat)
        if candidate:
            return {"quote": candidate, "from": "disagrees"}
        return {"quote": None, "from": "none"}
    if len(quote) <= RATE_QUOTE_MAX:
        found = rc.find_verbatim(quote, flat)
        if found:
            return {"quote": found, "from": "model"}
    candidate = _pay_candidate(flat)
    if candidate:
        return {"quote": candidate, "from": "pattern"}
    return {"quote": None, "from": "unverified"}


# A currency written as a code, or as a sign the page checker's reader does
# not read, is put as the pound sign that reader looks for, and the currency
# is kept apart: "GBP 100,000", "€120,000" and "100,000 USD" all read.
_CODE_BEFORE = re.compile(r"\b(?:GBP|EUR|USD)\s?(?=\d)", re.IGNORECASE)
_CODE_AFTER = re.compile(r"(\d[\d,.]*\s?[kK]?)\s?(?:GBP|EUR|USD)\b", re.IGNORECASE)
_CURRENCIES = (("EUR", re.compile(r"€|\bEUR\b|\beuros?\b", re.IGNORECASE)),
               ("USD", re.compile(r"\$|\bUSD\b|\bdollars?\b", re.IGNORECASE)))
# Money in a pay line that is not the pay: a bonus, an allowance, a budget.
_NOT_PAY = re.compile(
    r"\b(?:bonus(?:es)?|joining|sign[- ]?on|signing|relocation|allowance|car|equity"
    r"|shares?|stock|stipend|budget|funding|revenue|turnover|raised|ote"
    r"|on[- ]target)\b", re.IGNORECASE)
_FIRST_FIGURE = re.compile(r"(?<![\w£.,])(\d)")


def figure_of(words: str | None) -> dict | None:
    """The pay a line of the advert states, as a figure the gate can judge.

    {"currency": "GBP" | "EUR" | "USD", "period": "year" | "day" | "hour",
    "min", "max", "text"} or None. The page checker's reader
    (check_jobs.stated_pay) with a bare figure of ten thousand or more read
    as a year, the top card's rule, because nothing else is that large:
    "£100,000 to £150,000" is a salary range. Euros and dollars are read as
    such, for the gate to convert at the rate set in Settings, and a figure
    with no currency at all is read as pounds, the market these adverts are
    in. "£105-125k" is £105,000 to £125,000. A figure with no period that is
    smaller than a year's, one that a day, an hour or a year of pay cannot be,
    a line about a bonus, an allowance or a budget, and words with no figure
    are None.
    """
    text = rc.flat_text(words)
    if not text or _NOT_PAY.search(text):
        return None
    currency = next((code for code, sign in _CURRENCIES if sign.search(text)), "GBP")
    text = _CODE_AFTER.sub(lambda m: "£" + m.group(1), _CODE_BEFORE.sub("£", text))
    text = text.replace("€", "£").replace("$", "£")
    if "£" not in text:
        text = _FIRST_FIGURE.sub(r"£\1", text, count=1)
    found = _stated_pay(text, require_period=False)
    if not found or found.get("period") not in ("year", "day", "hour"):
        return None
    low, high = found["min"], found["max"]
    if high >= 1000 and low < 1000 and low * 1000 <= high:
        # "£105-125k": the k on the top figure is the bottom's too.
        low = low * 1000
    found = dict(found, min=low)
    if not _plausible(found):
        return None
    return {"currency": currency, "period": found["period"], "min": low,
            "max": high, "text": found["text"]}


def description_pay(description: str, model_quote: str | None) -> tuple[dict, dict | None]:
    """(the pay line, the figure it states or None) for a description read in
    full. The figure is read only off a line found in the description, the
    scorer's quote held to it or the pattern reader's own words, never off a
    line the scorer gave that is not there, nor off wording the scorer said
    is not pay."""
    line = rate_line(description, model_quote)
    if line["quote"] and line["from"] in ("model", "pattern"):
        return line, figure_of(line["quote"])
    return line, None


def _money(amount) -> str:
    return f"£{float(amount):,.0f}"


def quoted(words: str | None) -> str:
    """The advert's own words in quotation marks, or nothing. A stop, comma or
    colon at the end of them is left off, because a sentence follows."""
    text = rc.flat_text(words).rstrip(" .,;:")
    return f"“{text}”" if text else ""


def unquoted(note: str | None) -> str:
    """A gate's reason without the advert's words it opens with, for a role
    whose stored description has changed since the score: the words came from
    the description that was scored, which is no longer the one on file."""
    text = str(note or "").strip()
    if not text.startswith("“"):
        return text
    end = text.find("”")
    if end < 0:
        return text
    return text[end + 1:].lstrip(" .").strip()


def rate_note(pay: dict, words: str | None = None) -> str:
    """The Rate tile's reason for a role whose advert has been read: the
    advert's own pay wording and the floor it was judged against.

    pay is radar_common.gate_pay's verdict. A rate converted from dollars or
    euros, one an Upwork fee came off, a fixed price and a figure with no
    exchange rate set keep the words they have always had
    (radar_common.rate_reason). No figure is not stated, the advert's pay
    words quoted where it has some. A range is judged on its top figure, and
    the reason says so when its bottom is under the floor.
    """
    reason = rc.rate_reason(pay)
    if reason is not None:
        return reason
    lead = quoted(words)
    if pay.get("gate") is None:
        return f"{lead} {rc.RATE_NOT_STATED_NOTE}".strip()
    floor = pay["floor"]
    if pay["basis"] == "salary":
        against = f"your {_money(floor)} a year salary floor"
    else:
        against = f"your {_money(floor)} a day floor"
    if not lead:
        written = pay.get("written") or ""
        lead = f"{written[:1].upper()}{written[1:]}" if written else ""
    hourly = (f"{_money(pay['figure'])} a day at eight hours, "
              if pay["basis"] == "hourly" else "")
    low = pay.get("low")
    if pay["gate"]:
        if low is not None and low < pay["figure"] and low < floor:
            judged = f"The top reaches {against}, the bottom is under it."
        else:
            judged = f"At or above {against}."
    else:
        judged = f"Under {against}."
    if hourly:
        judged = hourly + judged[0].lower() + judged[1:]
    return f"{lead}. {judged}" if lead else judged


def pay_words(row: dict) -> str:
    """The advert's own pay wording for a stored row: the description's pay
    line where the figure on file came from it, else the pay text on file."""
    if str(row.get("pay_source") or "") == "description":
        working = stored_working(row)
        quote = (working or {}).get("rate_quote")
        if quote and (working or {}).get("rate_quote_from") in ("model", "pattern"):
            return quote
    return str(row.get("salary_rate") or "")


def stored_working(row: dict) -> dict | None:
    """The per-ask working of the full description score a row holds, or None:
    only a spec score's, and only the working that carries that score's date
    (the rule tailored_cv.master_working keeps)."""
    if not rc.advert_read(row):
        return None
    try:
        working = json.loads(row.get("score_working") or "null")
    except (TypeError, ValueError):
        return None
    if (not isinstance(working, dict) or not row.get("scored_at")
            or working.get("scored_at") != row.get("scored_at")):
        return None
    return working


# --------------------------------------------------------- the working pattern

PATTERN_WORDS_MAX = 40           # a working pattern quote is short or it is not one

_NUMBER_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5}
_NUM = r"(?:[1-5]|one|two|three|four|five)"
# "3 days", "2-3 days", "two to three days", "2 or 3 days", "at least three
# days", "up to 2 days". A range counts as its top.
_DAYS = re.compile(
    rf"(?<![\w.])(?P<lo>{_NUM})(?:\s*(?:-|–|—|to|or)\s*(?P<hi>{_NUM}))?"
    r"\s*(?:x\s*)?days?\b", re.IGNORECASE)
_TIMES = re.compile(r"\b(?P<a>once|twice)(?:\s+or\s+(?P<b>once|twice))?\s+"
                    r"(?:a|per|each)\s+week\b", re.IGNORECASE)
_DAY_NAME = r"(?:mon|tue|tues|wed|weds|thu|thur|thurs|fri)(?:day|nesday|rsday|sday)?s?"
_WEEKDAY_RANGE = re.compile(
    rf"\b(?P<a>{_DAY_NAME})\b\s*(?:-|–|—|to|through|until)\s*(?P<b>{_DAY_NAME})\b",
    re.IGNORECASE)
_WEEKDAY = re.compile(rf"\b({_DAY_NAME})\b", re.IGNORECASE)
_WEEKDAY_INDEX = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4}
# Where a count of days is spent. "In the office", "on site", "at our London
# site" are office days; "from home", "remote" are not. Office hours are
# hours, and a home office is home.
_OFFICE = re.compile(
    r"\b(?:(?<!home\s)office(?!\s+hours?\b)|offices|on[- ]?site|onsite|in[- ]person"
    r"|on[- ]premises|lab|laboratory|hq|headquarters|campus|site|facility|plant)\b",
    re.IGNORECASE)
_HOME = re.compile(r"\b(?:home|remote|remotely|wfh|anywhere)\b", re.IGNORECASE)
_PER_MONTH = re.compile(r"^\s*(?:a|per|each|every)\s+(?:month|fortnight|quarter)\b",
                        re.IGNORECASE)
# The edges of the part of a pattern a count of days belongs to: a comma, a
# stop, a bracket, or a word that starts another part. "In the office four
# days a week, working from home one day" is two parts, a count in each.
_PART_EDGE = re.compile(r"[,;.!?|()]|\b(?:and|but|with|plus|while|whilst)\b",
                        re.IGNORECASE)
_HYBRID = re.compile(r"\bhybrid\b", re.IGNORECASE)
_REMOTE = re.compile(r"\bremote(?:ly)?\b|\bwork(?:ing)?\s+from\s+home\b|\bwfh\b",
                     re.IGNORECASE)
_FULLY_REMOTE = re.compile(
    r"\b(?:fully|100\s?%|completely|entirely|permanently|wholly)\s+remote\b"
    r"|\bremote[- ](?:first|only)\b|\bremote\s+(?:role|position|job|working)\b",
    re.IGNORECASE)
_ONSITE = re.compile(
    r"\bfull[- ]time\s+(?:on[- ]?site|onsite|in\s+(?:the|our)\s+office|office[- ]based)\b"
    r"|\b(?:fully|100\s?%|entirely|wholly|exclusively)\s+(?:on[- ]?site|onsite|office[- ]based"
    r"|in[- ]office|in\s+the\s+office)\b"
    r"|\boffice[- ]based\b|\bon[- ]?site\s+(?:role|position|job|only)\b"
    r"|\bonsite\s+(?:role|position|job|only)\b|\bbased\s+on[- ]?site\b",
    re.IGNORECASE)
# Phrases that say where or how often the work is done, for the reader that
# looks through a description itself. Whole phrases, not bare words, because
# a medical device advert says "remote monitoring", "hybrid closed loop" and
# "on-site support" about the product.
_PATTERN_HINT = re.compile(
    r"\b(?:fully|100\s?%|completely|entirely|permanently)\s+remote\b"
    r"|\bremote[- ](?:first|only|working|role|position|based)\b"
    r"|\bwork(?:ing)?\s+(?:from\s+home|remotely)\b|\bwfh\b"
    r"|\bhybrid\b(?=\s*(?:[,:;.)(\-–]|$|working\b|role\b|position\b|model\b"
    r"|pattern\b|basis\b|arrangement\b|work\b))"
    r"|\boffice[- ]based\b|\bbased\s+on[- ]?site\b|\bfull[- ]time\s+on[- ]?site\b"
    r"|\bon[- ]?site\s+(?:role|position|job|only)\b"
    r"|\bin\s+(?:the|our)\s+(?:[\w'-]+\s+){0,2}office\b"
    r"|\b" + _NUM + r"(?:\s*(?:-|–|to|or)\s*" + _NUM + r")?\s+days?\s+(?:a|per|each)\s+week\b"
    r"|\b(?:once|twice)\s+(?:a|per)\s+week\b"
    r"|\bworking\s+pattern\b|\bflexible\s+working\b",
    re.IGNORECASE)
_SENTENCE = re.compile(r"[^.\n!?]+[.!?]?")
_LONDON = re.compile(r"\blondon\b", re.IGNORECASE)
# Where a pattern's words put the office: "our London office", "the site in
# Cambridge". A place is a capitalised word, so the case matters here.
_PLACE_WORD = r"[A-Z][A-Za-z'’\-]+"
_OFFICE_NOUN = r"(?i:office|offices|site|campus|headquarters|hq|hub|lab|laboratory)"
_OFFICE_PLACE = re.compile(
    rf"\b({_PLACE_WORD}(?:\s+{_PLACE_WORD})?)\s+{_OFFICE_NOUN}\b"
    rf"|\b{_OFFICE_NOUN}\s+(?:in|at)\s+(?:central\s+)?({_PLACE_WORD}(?:\s+{_PLACE_WORD})?)")
_NOT_A_PLACE = frozenset((
    "A", "An", "Our", "The", "This", "Each", "Head", "Main", "Home", "Client",
    "Clients", "Customer", "Customers", "Company", "Group", "Local", "Regional",
    "Central", "New", "Hybrid", "Remote", "Office", "Site", "Global", "European"))
_IN_LONDON = re.compile(r"\b(?:in|based\s+in|from)\s+(?:central\s+)?london\b",
                        re.IGNORECASE)


def _num(word: str | None) -> int | None:
    if not word:
        return None
    word = word.lower()
    return int(word) if word.isdigit() else _NUMBER_WORDS.get(word)


def _weekday(name: str) -> int | None:
    return _WEEKDAY_INDEX.get(name.lower()[:3])


def _counts(text: str) -> list[tuple[int, int, int, str]]:
    """Every count of days in text, in order: (start, end, days, kind), kind
    days, times or weekdays."""
    found = []
    for m in _DAYS.finditer(text):
        if _PER_MONTH.match(text[m.end():]):
            continue
        found.append((m.start(), m.end(),
                      max(_num(m.group("lo")) or 0, _num(m.group("hi")) or 0), "days"))
    for m in _TIMES.finditer(text):
        twice = "twice" in ((m.group("a") or "").lower(), (m.group("b") or "").lower())
        found.append((m.start(), m.end(), 2 if twice else 1, "times"))
    for m in _WEEKDAY_RANGE.finditer(text):
        first, last = _weekday(m.group("a")), _weekday(m.group("b"))
        if first is not None and last is not None and last >= first:
            found.append((m.start(), m.end(), last - first + 1, "weekdays"))
    return sorted(found)


def _where(text: str, start: int, end: int) -> str:
    """office, home or unknown, for one count of days in text: what the part
    of the pattern it sits in says, between the edges around it (_PART_EDGE),
    so the words of one part are never read as another's."""
    left = 0
    for edge in _PART_EDGE.finditer(text, 0, start):
        left = edge.end()
    right = _PART_EDGE.search(text, end)
    part = text[left:start] + " " + text[end:right.start() if right else len(text)]
    if _OFFICE.search(part):
        return "office"
    if _HOME.search(part):
        return "home"
    return "unknown"


def _sorted_days(text: str) -> dict:
    """{"office": [...], "home": [...], "unknown": [...]} counts of days."""
    out = {"office": [], "home": [], "unknown": []}
    counts = _counts(text)
    numeric = any(kind != "weekdays" for *_x, kind in counts)
    for start, end, days, kind in counts:
        if kind == "weekdays" and numeric:
            # A count of days says it, and "Monday to Friday" beside one is
            # hours, not days in an office.
            continue
        where = _where(text, start, end)
        if kind == "weekdays" and where != "office":
            # "Monday to Friday" with no office in its part is the working
            # week, not days in an office.
            continue
        out[where].append(days)
    if not counts and _OFFICE.search(text):
        named = {_weekday(n) for n in _WEEKDAY.findall(text)} - {None}
        if len(named) >= 2:
            out["office"].append(len(named))
    return out


def office_days(text: str | None) -> int | None:
    """The most office days a week a stretch of an advert asks for, counted
    in code, or None where its words give no number of them.

    A count of days belongs to the office where its part of the pattern says
    office, on site and the like, and to home where it says home or remote:
    "two days in the office and three from home" is two, and so is "in the
    office two days a week, working from home three". "At least three days" is
    three, a range counts as its top, "once or twice a week" is two and
    "Tuesday to Thursday in the office" is three. A count whose part says
    neither counts as office days in a hybrid pattern or one that names an
    office, and only under five, because "five days a week" with nothing else
    is the working week, not the office. A count a month or a fortnight is no
    count a week.
    """
    text = rc.flat_text(text)
    if not text:
        return None
    sorted_days = _sorted_days(text)
    if sorted_days["office"]:
        return min(5, max(sorted_days["office"]))
    kept = [n for n in sorted_days["unknown"] if n < 5]
    if kept and (_HYBRID.search(text) or _OFFICE.search(text)):
        return max(kept)
    return None


def pattern_kind(text: str | None, days: int | None) -> str | None:
    """remote, hybrid or on site from a working pattern's words and its office
    days, or None where the words say none of them. A hybrid pattern is never
    on site full-time, whatever else its words say, and neither is one that
    counts days at home."""
    text = rc.flat_text(text)
    if days is not None:
        return "remote" if days == 0 else "on site" if days >= 5 else "hybrid"
    if _FULLY_REMOTE.search(text):
        # "Remote-first, with occasional office-based team days" is remote.
        return "remote"
    if _HYBRID.search(text) or _sorted_days(text)["home"]:
        return "hybrid"
    if _ONSITE.search(text):
        return "on site"
    if _REMOTE.search(text):
        return "remote"
    return None


def find_pattern(description: str | None) -> str | None:
    """The first stretch of a description that says where or how often the
    work is done, as the description writes it, or None. Code's own reading,
    for a description the scorer's quote could not be found in."""
    flat = rc.flat_text(description)
    for found in _SENTENCE.finditer(flat):
        sentence = found.group(0).strip()
        hint = _PATTERN_HINT.search(sentence)
        if not hint:
            continue
        words = sentence.split(" ")
        if len(words) <= PATTERN_WORDS_MAX:
            return sentence
        # A long sentence is cut round the words that matched, on whole words.
        before = len(sentence[:hint.start()].split(" ")) - 1
        start = max(0, before - 12)
        return " ".join(words[start:start + PATTERN_WORDS_MAX])
    return None


def hold_pattern_quote(quote, description: str | None) -> str | None:
    """The scorer's working pattern quote as the description writes it, or None
    where it is empty, too long or not in the description word for word."""
    if not isinstance(quote, str) or not quote.strip():
        return None
    if len(rc.flat_text(quote).split(" ")) > PATTERN_WORDS_MAX:
        return None
    return rc.find_verbatim(quote, description or "", whole_words=True)


def _model_days(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, str) and value.strip().isdigit():
        value = int(value.strip())
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return value if isinstance(value, int) and 0 <= value <= 5 else None


def working_pattern(description: str | None, model_quote=None,
                    model_days=None) -> dict:
    """What a description read in full says about where and how often the
    work is done.

    {"quote": the advert's words or None, "from": "model" | "pattern" |
    "none", "days": office days a week or None, "kind": remote | hybrid |
    on site | None}. The scorer's quote is used where the description holds
    it word for word, else code reads the description itself (find_pattern,
    whole phrases only). The office days are code's count of those words
    (office_days); the scorer's number, read off the whole advert, stands
    where the words give none, and never as five for a pattern its words call
    hybrid or that counts days at home.
    """
    quote = hold_pattern_quote(model_quote, description)
    source = "model" if quote else "none"
    if quote is None:
        quote = find_pattern(description)
        source = "pattern" if quote else "none"
    if quote is None:
        return {"quote": None, "from": "none", "days": None, "kind": None}
    days = office_days(quote)
    if days is None:
        days = _model_days(model_days)
        if days == 5 and (_HYBRID.search(quote) or _sorted_days(rc.flat_text(quote))["home"]):
            days = None
    return {"quote": quote, "from": source, "days": days,
            "kind": pattern_kind(quote, days)}


def office_place(quote: str | None) -> str | None:
    """The place a working pattern's words put the office in, "our London
    office" or "the site in Cambridge", or None where they name none."""
    for found in _OFFICE_PLACE.finditer(str(quote or "")):
        name = found.group(1) or found.group(2) or ""
        words = [w for w in name.split() if w not in _NOT_A_PLACE]
        if words:
            return " ".join(words)
    return None


def names_london(place: str | None, quote: str | None = None) -> bool:
    """Is the office in London. The pattern's words decide where they name the
    office's place ("our Cambridge office"), else where they put the work in
    London, else the card's place does. London named only as somewhere to
    travel to is not the office."""
    where = office_place(quote)
    if where is not None:
        return bool(_LONDON.search(where))
    if _IN_LONDON.search(str(quote or "")):
        return True
    return bool(_LONDON.search(str(place or "")))


_FULL_TIME = re.compile(r"\bfull[- ]?time\b", re.IGNORECASE)


def _days_words(days: int) -> str:
    return f"{days} office day{'' if days == 1 else 's'} a week"


def judge_location(place: str | None, pattern: dict, model_gate=None,
                   model_note: str | None = None, model_class: str | None = None,
                   max_days: int = rc.DEFAULT_LONDON_OFFICE_DAYS) -> dict:
    """Location for a role whose advert has been read in full.

    Returns {"gate": True | False | NOT_STATED | None, "note": the reason,
    "stated": 1 | 0, "london": bool}. The reason quotes the advert's own words
    on the working pattern.

    - No working pattern in the advert: not stated, never a fail (owner, 17
      Nov). A relocation the scorer read fails as it always has.
    - An office in London: at or under max_days office days a week passes,
      over it fails, and full-time on site fails. Remote passes. Hybrid with
      no number of office days is not stated, because it cannot be counted.
    - Anywhere else: the scorer's verdict by the rubric, as before, its note
      after the quote, and never a note that calls a hybrid pattern full-time.
    """
    quote = pattern.get("quote")
    london = names_london(place, quote)
    sanitise = rc.sanitise_free_text
    note = sanitise(str(model_note or "").strip())
    if not quote:
        if str(model_class or "").strip().lower() == "relocation" and model_gate is False:
            return {"gate": False, "note": note, "stated": 1, "london": london}
        return {"gate": rc.NOT_STATED, "note": rc.LOCATION_NOT_STATED_NOTE,
                "stated": 0, "london": london}
    lead = quoted(quote) + "."
    days, kind = pattern.get("days"), pattern.get("kind")
    if london:
        if days is not None:
            words = (f"{_days_words(days)} in London, your most is {max_days}."
                     if days else "Remote, no office days.")
            return {"gate": days <= max_days, "note": f"{lead} {words}",
                    "stated": 1, "london": True}
        if kind == "remote":
            return {"gate": True, "note": f"{lead} Remote, no office days.",
                    "stated": 1, "london": True}
        if kind == "on site":
            return {"gate": False, "note": f"{lead} Full-time on site in London, "
                    f"your most is {max_days} office days.", "stated": 1, "london": True}
        # A pattern with no count of office days cannot be judged against the
        # most, so it is not stated, stored as such (location_stated 0).
        return {"gate": rc.NOT_STATED, "note": f"{lead} No number of office days "
                "in London.", "stated": 0, "london": True}
    if note and kind in ("hybrid", "remote") and _FULL_TIME.search(note):
        note = ""
    if note:
        # The scorer's note follows the advert's words as a sentence of its own.
        note = note[0].upper() + note[1:]
        note = note if note[-1] in ".?" else note + "."
    return {"gate": model_gate, "note": f"{lead} {note}".strip(), "stated": 1,
            "london": False}


def location_again(row: dict, max_days: int) -> dict | None:
    """Location judged again from what a read role keeps of its working
    pattern, for the re-sort: only an office in London, the one rule that
    reads a preference, and only where the score kept the pattern it was
    judged on. None where there is nothing to judge again."""
    working = stored_working(row)
    pattern = (working or {}).get("work_pattern")
    if not isinstance(pattern, dict) or not pattern.get("london") or not pattern.get("quote"):
        return None
    return judge_location(row.get("location"), pattern, max_days=max_days)


# ----------------------------------------------------- what a card may say

# Words that say what an advert does or does not contain, and the working
# pattern a card cannot tell. A role scored on its card alone shows none of
# them: the card is a title, a company, a place and sometimes a pay text.
_ADVERT_CLAIM = re.compile(
    r"\badvert\w*|\badvertis\w*|\bjob\s+(?:spec|description|ad|posting|listing)\w*"
    r"|\b(?:un)?stated\b|\bstates?\b|\bstating\b|\bas\s+written\b"
    r"|\bmention\w*|\bspecif(?:y|ies|ied|ying)\b|\bunspecified\b"
    r"|\b(?:says|said|say)\s+nothing\b|\b(?:does|did)\s*n[o']t\s+say\b"
    r"|\bsilent\b|\bdisclos\w*|\bundisclosed\b"
    r"|\bno\s+(?:mention|detail|details|figure|salary|rate|pay|hybrid|remote"
    r"|working\s+pattern|location|travel)\b"
    r"|\bnot\s+(?:given|shown|listed|included|provided|clear|known)\b"
    r"|\bon[- ]?site\b|\bonsite\b|\boffice[- ]based\b|\bfull[- ]time\s+on\b"
    r"|\bcommut\w*|\brelocat\w*|\bworking\s+pattern\b|\bdays?\s+(?:a|per)\s+week\b",
    re.IGNORECASE)


def claims_advert(text) -> bool:
    """Does a line say what the advert does or does not contain, or judge a
    working pattern, which only a read advert can tell."""
    return bool(_ADVERT_CLAIM.search(str(text or "")))


def card_safe(text):
    """A line a card-only role may show, or None where it claims the advert."""
    if text is None:
        return None
    return None if claims_advert(text) else text


def _clean_reasons(raw):
    try:
        record = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
    except (TypeError, ValueError):
        return None
    if not isinstance(record, dict) or not isinstance(record.get("reasons"), list):
        return raw
    kept = [item for item in record["reasons"]
            if not (isinstance(item, dict) and claims_advert(item.get("reason")))]
    if len(kept) == len(record["reasons"]):
        return raw
    record = dict(record, reasons=kept)
    return json.dumps(record, ensure_ascii=False)


def _clean_flags(raw):
    try:
        flags = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return raw
    if not isinstance(flags, list):
        return raw
    return json.dumps([f for f in flags if not claims_advert(f)], ensure_ascii=False)


def shown_tier(row) -> str | None:
    """The tier a page shows for a stored row, by the rules of 30 Nov before
    the re-sort has stored it: a role whose advert has not been read is One
    question away where Sector and CV match pass, never Top prospects, and
    never Reading for a Location and Rate its card failed. A role applied for
    keeps the tier it was applied with."""
    tier = rc._row_field(row, "tier")
    if (tier in ("top", "reading") and not rc.advert_read(row)
            and not rc._row_field(row, "applied_at")
            and (tier == "top" or (rc._row_field(row, "gate_sector") == 1
                                   and rc._row_field(row, "gate_cv") == 1))):
        return "question"
    return tier


def card_view(row: dict) -> dict:
    """A role scored on its card alone, as a page shows it, changed in place
    and returned. Nothing on it may say what the advert does or does not
    contain: the card's Location and Rate notes go, because those gates are
    not read yet, and any other line of the scorer's that claims the advert is
    left out. A role in Top prospects that has not been read is shown as One
    question away, because Top prospects only ever holds a role whose advert
    has been read (the re-sort, scripts/read_first.py, stores the same). A role
    that is read, or was never scored, is returned as it is.
    """
    if rc.advert_read(row) or row.get("tier") is None:
        return row
    row["tier"] = shown_tier(row)
    for col in ("gate_location_note", "gate_rate_note"):
        if col in row:
            row[col] = None
    if row.get("tier") == "question":
        row["question_text"] = None
    for col in ("one_line_why", "gate_sector_note", "gate_cv_note",
                "suggested_action"):
        if col in row:
            row[col] = card_safe(row.get(col))
    if row.get("red_flags"):
        row["red_flags"] = _clean_flags(row["red_flags"])
    if row.get("score_reasons"):
        row["score_reasons"] = _clean_reasons(row["score_reasons"])
    return row


NOT_READ_LEAD = "Advert not read yet."
