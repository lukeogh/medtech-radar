"""The Jobs page: the triage queue, the role and its advert, side by side.

Built from the round-2 Jobs design (design/round-1 branch, design/jobs/round-2
and shared/shared_jobs-notes_1280_v3, 14 Nov 2026), on the shared frame in
page_frame.py. From 1800px the queue, the role and the advert are three
columns; from 1024px the advert is the last section of the role; under 1024px
the list and the role are separate screens, /jobs and /jobs/<id>.

Everything here reads the dict build_dashboard.collect fills, so the page and
its pieces render from one read of the database and nothing on this page ever
writes. The page's own script takes the writes through the guarded POST
routes serve_dashboard.py already has (/ack, /dismiss, /close, /apply and
their undos) and the one it adds (/read), and replaces the parts that change
from the fragments below, so an action never reloads the page.

Nothing is fetched or scored from here. An advert that has not been read says
so and offers Prepare application, which is the page that reads it.

Jobs has two tabs under its title since 2 Dec, Roles and Freelance. Roles is
this module, the page as it was. Freelance is freelance_page.py, Upwork job
alerts in a lighter lane of their own, on this page's frame and styles; the
tabs, their counts and the memory of the one last chosen are drawn from there.

The fragments, all GET and read only:
  /jobs/<id>?part=role   the role pane for one role, as JSON
  /jobs?part=queue       the queue and the counts, as JSON
  /jobs?part=reading     the Reading rows, which load when the group opens
  /jobs?part=stamp       the newest row id and how many open roles came after
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone

import radar_common
import advert_rules
import build_dashboard as bd
import add_role_page
import add_role_page
import hand_roles
import page_frame
import role_ratings as rr
import tiers

esc = bd.esc

VIEWS = ("open", "unrated", "acknowledged", "filtered", "applied")
VIEW_WORDS = {"open": "Open roles", "unrated": "Not yet rated",
              "acknowledged": "Acknowledged", "filtered": "Filtered",
              "applied": "Applied"}
# The views that list the open roles under their tiers: every open role, and
# the ones the owner has not rated yet (role_ratings).
TIERED_VIEWS = ("open", "unrated")
OPEN_TIERS = tiers.OPEN_TIERS
GROUP_WORDS = {**tiers.NAMES, "filtered": "Filtered",
               "acknowledged": "Acknowledged", "applied": "Applied"}
TIER_WORDS = {**tiers.SINGULAR, "filtered": "Filtered"}
GATES = (("sector", "Sector", "S"), ("cv", "CV match", "C"),
         ("location", "Location", "L"), ("rate", "Rate", "R"))
BOARDS = {"linkedin-alert": "LinkedIn", "reed-alert": "Reed",
          "indeed-alert": "Indeed", "cvlibrary-alert": "CV-Library",
          "email-other": "Email alert",
          # An Upwork job alert, kept in the Freelance lane (freelance.py).
          "upwork-alert": "Upwork",
          # Roles added by hand, by the source chosen (hand_roles).
          **{hand_roles.SOURCE_PREFIX + k: w for k, w in hand_roles.SOURCES}}
# An Unknown role says when it will expire once that is this close.
EXPIRY_WARN_DAYS = 7
# How long a role is on screen before it counts as opened. An action, Prepare
# application and Open the advert count at once.
READ_AFTER_MS = 2000
# The four keys the role's verdicts take, and their undo.
ACTIONS = (("ack", "Acknowledge", "a"), ("dismiss", "Dismiss", "d"),
           ("close", "Close role", "c"), ("apply", "Mark applied", "m"))


# ------------------------------------------------------------------ helpers

def role_key(o: dict) -> str:
    return o.get("role_key") or f"row-{o.get('id')}"


def board(source) -> str:
    return BOARDS.get(source or "", source or "Unknown source")


def expiry_days() -> int:
    try:
        import check_jobs
        return int(check_jobs.EXPIRY_DAYS)
    except Exception:  # noqa: BLE001  a constant, not worth a failed page
        return 45


def _parse(iso):
    try:
        return datetime.strptime(str(iso)[:19], "%Y-%m-%dT%H:%M:%S")
    except (TypeError, ValueError):
        try:
            return datetime.strptime(str(iso)[:10], "%Y-%m-%d")
        except (TypeError, ValueError):
            return None


def _day(iso) -> str:
    moment = _parse(iso)
    return f"{moment.day} {moment:%b}" if moment else ""


def _clean(text) -> str:
    return str(text or "").strip().rstrip(".").strip()


# The location chips. Local, UK, Europe and Elsewhere are where the company
# is (the region enrichment mirrors onto each row); Remote is the advert's own
# location class, as the location filter on the page before had it.
LOCATIONS = (("local", "Local"), ("uk", "UK"), ("europe", "Europe"),
             ("elsewhere", "Elsewhere"), ("remote", "Remote"))
LOCATION_KEYS = tuple(k for k, _w in LOCATIONS)


def parse_loc(raw) -> tuple:
    """The chips an address names, in the chips' own order, unknown ones
    dropped. "uk,remote" and "remote,uk" are the same selection."""
    asked = {p.strip().lower() for p in str(raw or "").split(",") if p.strip()}
    return tuple(k for k in LOCATION_KEYS if k in asked)


def loc_matches(o: dict, loc: tuple) -> bool:
    """A role shows under the chips when its region is one chosen, or Remote
    is chosen and its advert is remote. No chip chosen shows every role."""
    if not loc:
        return True
    region = str(o.get("region") or "").strip().lower()
    remote = str(o.get("location_class") or "").strip().lower() == "remote"
    return region in loc or ("remote" in loc and remote)


def view_query(view: str, loc: tuple = ()) -> str:
    params = []
    if view != "open":
        params.append(f"show={view}")
    if loc:
        params.append("loc=" + ",".join(loc))
    return ("?" + "&".join(params)) if params else ""


def role_url(item_id, view: str, loc: tuple = ()) -> str:
    return f"/jobs/{int(item_id)}{view_query(view, loc)}"


def _sorted(faces: list) -> list:
    """CV match high to low, then the freshest sign of life first."""
    out = sorted(faces, key=radar_common.latest_liveness, reverse=True)
    return sorted(out, key=lambda o: -(o["cv_match"] if o.get("cv_match")
                                       is not None else -1))


# -------------------------------------------------------------------- model

def build_model(data: dict, now: str | None = None, loc: tuple = ()) -> dict:
    """Every list the page draws, from one collect().

    The open roles are one collapse across every tier (one row per role, its
    face the highest-tier advert, build_dashboard.collapse_roles), sorted CV
    match first and then freshness. Acknowledged roles collapse the same way.
    Applied roles are the first stamp on each applied chain, newest first.
    A role is new until any advert on its chain has been read; with read
    tracking not yet migrated every role reads as read. loc is the location
    chips chosen: the lists drawn hold the roles they match, and the counts
    in the header stay those of every role. Not yet rated is the open roles
    the owner has no rating of his own on (data["ratings"], role_ratings.load),
    under the same tiers and in the same order. A role with no rating is
    unrated, and so is every role before the ratings table exists. A rating is
    of one placing: a role Radar has scored or sorted again since, so that its
    tier or a gate's state is no longer the one he rated, is unrated again
    (role_ratings.stands).
    """
    now = now or radar_common.now_iso()
    read_keys = data.get("read_keys")
    # The first sighting of each chain, over every advert on it in any
    # state, so a role that came back after expiring keeps its first date.
    firsts: dict = {}
    for r in (data.get("arrivals") or []) + (data.get("retired_roles") or []):
        seen = r.get("first_seen") or ""
        key = role_key(r)
        if seen and (key not in firsts or seen < firsts[key]):
            firsts[key] = seen

    def faces_of(rows):
        out = []
        for face in bd.collapse_roles(rows or []):
            face = dict(face)
            face["_unread"] = (read_keys is not None
                               and role_key(face) not in read_keys)
            face["_first"] = firsts.get(role_key(face))
            out.append(face)
        return out

    tiers: dict = {t: [] for t in ("top", "question", "reading", "filtered")}
    unscored = []
    for face in faces_of(data.get("opportunities")):
        tiers.get(face.get("tier") or "", unscored).append(face)
    for tier in tiers:
        tiers[tier] = _sorted(tiers[tier])
    acknowledged = _sorted(faces_of(data.get("acknowledged")))
    applied = []
    import applications
    stages = {a["role_ref"]: a for a in data.get("applications") or []}
    for row in data.get("applied") or []:
        face = dict(row)
        face["_unread"] = False
        board_app = stages.get(applications.role_ref(face))
        face["_stage"] = board_app["stage"] if board_app else "applied"
        face["_reason"] = board_app.get("closed_reason") if board_app else None
        applied.append(face)
    filtered_reasons: dict = {}
    for o in tiers["filtered"]:
        reason = o.get("filter_reason") or "filtered"
        filtered_reasons[reason] = filtered_reasons.get(reason, 0) + 1
    loc = tuple(loc or ())
    ratings = data.get("ratings") or {}

    def rated(o) -> bool:
        entry = ratings.get(role_key(o))
        return entry is not None and rr.stands(entry, rr.snapshot(o))

    unrated_all = {t: [o for o in tiers[t] if not rated(o)] for t in OPEN_TIERS}
    all_lists = {
        "open": tiers["top"] + tiers["question"] + tiers["reading"],
        "unrated": [o for t in OPEN_TIERS for o in unrated_all[t]],
        "acknowledged": acknowledged, "filtered": tiers["filtered"],
        "applied": applied,
    }
    totals = {"top": len(tiers["top"]), "question": len(tiers["question"]),
              "reading": len(tiers["reading"]), "filtered": len(tiers["filtered"]),
              "acknowledged": len(acknowledged), "applied": len(applied),
              "unrated": len(all_lists["unrated"])}
    shown = {t: [o for o in rows if loc_matches(o, loc)] for t, rows in tiers.items()}
    unrated = {t: [o for o in rows if loc_matches(o, loc)]
               for t, rows in unrated_all.items()}
    acknowledged_shown = [o for o in acknowledged if loc_matches(o, loc)]
    applied_shown = [o for o in applied if loc_matches(o, loc)]
    model = {
        "now": now, "loc": loc, "tiers": shown, "totals": totals,
        "unscored": unscored,
        "acknowledged": acknowledged_shown, "applied": applied_shown,
        "filtered_reasons": filtered_reasons,
        "all_lists": all_lists,
        # Not yet rated: the roles drawn in each tier, and how many each tier
        # holds whatever chips are chosen.
        "unrated": unrated,
        "unrated_totals": {t: len(rows) for t, rows in unrated_all.items()},
        "lists": {
            "open": shown["top"] + shown["question"] + shown["reading"],
            "unrated": [o for t in OPEN_TIERS for o in unrated[t]],
            "acknowledged": acknowledged_shown,
            "filtered": shown["filtered"],
            "applied": applied_shown,
        },
        "open_total": sum(len(v) for v in tiers.values()) + len(unscored),
        # The Applied count in the header and the Show menu: the board's
        # Preparing to Offer, not Closed.
        "applied_open": _applied_open(data),
        "new": sum(1 for t in OPEN_TIERS for o in tiers[t] if o["_unread"]),
        "stamp": max([int(o.get("id") or 0) for o in
                      (data.get("arrivals") or []) + (data.get("retired_roles") or [])]
                     or [0]),
    }
    return model


def tier_totals(model: dict) -> dict:
    """Every open role in each tier, whatever location chips are chosen: the
    number on each tier's band here, and on Home's Top prospects and One
    question away tiles, so the two pages cannot disagree."""
    return {t: model["totals"][t] for t in OPEN_TIERS}


def _applied_open(data: dict) -> int:
    import board_page
    return board_page.open_count(data)


def find_role(data: dict, model: dict, item_id: int):
    """(the face of the role a row belongs to, the view it sits in), or
    (None, None) when there is no such row.

    Any row id finds its role, an old advert on the chain included, so a link
    or a bookmark never dead-ends. The face is the one the view's queue shows.
    A role that has left every view, closed, dismissed or expired, is drawn
    from its own chain and read only.
    """
    rows = list(data.get("arrivals") or []) + list(data.get("retired_roles") or [])
    row = next((r for r in rows if r.get("id") == item_id), None)
    if row is None:
        return None, None
    key = role_key(row)
    for view in ("open", "acknowledged", "applied", "filtered"):
        for face in model["all_lists"][view]:
            if role_key(face) == key:
                return face, view
    for face in model["unscored"]:
        if role_key(face) == key:
            return face, "open"
    retired = [r for r in data.get("retired_roles") or [] if role_key(r) == key]
    if retired:
        face = dict(bd.collapse_roles(retired)[0])
        face["_unread"] = False
        return face, "retired"
    face = dict(row)
    face["_unread"] = False
    return face, "open"


def chain_rows(data: dict, face: dict) -> list:
    """Every advert on the role's chain, in any state."""
    rows = list(data.get("arrivals") or []) + list(data.get("retired_roles") or [])
    key = role_key(face)
    return [r for r in rows if role_key(r) == key]


# ---------------------------------------------------------------- the queue

SYMBOLS = """<svg width="0" height="0" style="position:absolute" aria-hidden="true" focusable="false">
<symbol id="st-pos" viewBox="0 0 16 16"><path d="M3 8.5l3.2 3.2L13 4.8" fill="none" stroke="currentColor" stroke-width="1.8"/></symbol>
<symbol id="st-cau" viewBox="0 0 16 16"><circle cx="8" cy="8" r="5.6" fill="none" stroke="currentColor" stroke-width="1.6"/><path d="M8 2.4a5.6 5.6 0 0 0 0 11.2z" fill="currentColor"/></symbol>
<symbol id="st-neg" viewBox="0 0 16 16"><path d="M4.2 4.2l7.6 7.6m0-7.6l-7.6 7.6" stroke="currentColor" stroke-width="1.8"/></symbol>
<symbol id="st-neu" viewBox="0 0 16 16"><circle cx="8" cy="8" r="5.6" fill="none" stroke="currentColor" stroke-width="1.6"/></symbol>
<symbol id="st-ask" viewBox="0 0 16 16"><path d="M5.4 5.9a2.6 2.6 0 1 1 3.9 2.3c-.9.5-1.3 1.1-1.3 2v.4" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"/><circle cx="8" cy="13.2" r="1.1" fill="currentColor"/></symbol>
<symbol id="ic-doc" viewBox="0 0 16 16"><path d="M4 1.8h5.2L12.2 4.8v9.4H4z" fill="none" stroke="currentColor" stroke-width="1.3"/><path d="M9 1.8v3.2h3.2M6 8h4.2M6 10.6h4.2" fill="none" stroke="currentColor" stroke-width="1.3"/></symbol>
<symbol id="ic-launch" viewBox="0 0 16 16"><path d="M7 3H3.6A1.6 1.6 0 0 0 2 4.6v7.8A1.6 1.6 0 0 0 3.6 14h7.8a1.6 1.6 0 0 0 1.6-1.6V9" fill="none" stroke="currentColor" stroke-width="1.3"/><path d="M9.5 2H14v4.5M14 2 7.5 8.5" fill="none" stroke="currentColor" stroke-width="1.3"/></symbol>
<symbol id="ic-down" viewBox="0 0 16 16"><path d="M4 6l4 4 4-4" fill="none" stroke="currentColor" stroke-width="1.5"/></symbol>
<symbol id="ic-right" viewBox="0 0 16 16"><path d="M6 4l4 4-4 4" fill="none" stroke="currentColor" stroke-width="1.5"/></symbol>
<symbol id="ic-left" viewBox="0 0 16 16"><path d="M10 4l-4 4 4 4" fill="none" stroke="currentColor" stroke-width="1.5"/></symbol>
</svg>"""


def _use(symbol: str, size: int = 12) -> str:
    return (f'<svg width="{size}" height="{size}" aria-hidden="true" '
            f'focusable="false"><use href="#{symbol}"></use></svg>')


# Each gate state's mark: its class, its symbol and its word on the role pane.
# Not stated is neutral in colour and has its own shape, a question mark, so it
# never rests on colour alone and never reads as a pass or a fail.
STATE_MARKS = {radar_common.PASSES: ("mk-pass", "st-pos", "Passes"),
               radar_common.FAILS: ("mk-fail", "st-neg", "Fails"),
               radar_common.NOT_STATED: ("mk-ns", "st-ask", "Not stated"),
               # Not read yet looks as Not stated does (owner, 30 Nov): neither
               # a pass nor a fail, the question mark in the caution colour.
               radar_common.NOT_READ: ("mk-ns", "st-ask", "Not read yet"),
               radar_common.NOT_JUDGED: ("mk-nj", "st-neu", "Not judged")}
# The states that are neither a pass nor a fail and glow as a question does.
ASK_STATES = (radar_common.NOT_STATED, radar_common.NOT_READ)


def lifecycle_tag(o: dict, now: str) -> str:
    """The lifecycle chip for an Unknown role: its age, or when it will
    expire once that is close. A live role carries none."""
    state = radar_common.life_state(o, now)
    if state != "unknown":
        return ""
    newest = _parse(radar_common.latest_liveness(o))
    moment = _parse(now)
    if newest is None or moment is None:
        words = "Unknown"
    else:
        expires = newest + timedelta(days=expiry_days())
        days_left = (expires - moment).days
        if days_left <= EXPIRY_WARN_DAYS:
            words = f"Unknown, expires {expires.day} {expires:%b}"
        else:
            age = max(0, (moment - newest).days)
            words = f"Unknown, {age} {'day' if age == 1 else 'days'}"
    return f'<span class="tag tag-caution">{_use("st-cau")}{esc(words)}</span>'


def spec_tag(o: dict) -> str:
    if str(o.get("score_basis") or "").strip().lower() == radar_common.SCORE_BASIS_SPEC:
        return f'<span class="tag tag-neutral">{_use("ic-doc")}Full job spec</span>'
    return ""


def engagement_word(o: dict) -> str:
    word = str(o.get("engagement_type") or "").strip().lower()
    return word.capitalize() if word in ("contract", "permanent") else ""


# What the page checker writes around the words it read (check_jobs.
# map_engagement): "criteria Full-time", "day rate, from the page".
_NOTE_CRITERIA = re.compile(r"^\s*criteria\s+", re.IGNORECASE)
_NOTE_FROM_PAGE = re.compile(r",?\s*from the page\.?\s*$", re.IGNORECASE)


def type_words(o: dict) -> str:
    """Details' Type: contract or permanent and what the advert said of it,
    values only ("Permanent, full-time"), said once when both say the same."""
    word = engagement_word(o) or "Not stated"
    note = _NOTE_FROM_PAGE.sub("", _NOTE_CRITERIA.sub("", str(o.get("engagement_note") or ""))).strip()
    if note[:1].isupper() and note[1:2].islower():
        note = note[0].lower() + note[1:]
    if not note or note.rstrip(".").lower() == word.lower():
        return word
    return f"{word}, {note}"


def location_text(o: dict) -> str:
    chain = o.get("_chain") or {}
    locations = [str(x) for x in (chain.get("locations") or []) if x]
    if not locations and o.get("location"):
        locations = [str(o["location"])]
    if len(locations) > 3:
        return f"{locations[0]} and {len(locations) - 1} more locations"
    return " / ".join(locations)


def not_read_yet(o: dict) -> bool:
    """A role that passed Sector and CV on its card and whose advert has not
    been read: waiting, over the day's cap, or a fetch that failed. It sits in
    One question away and its row leads with Advert not read yet."""
    return (o.get("tier") == "question" and not radar_common.advert_read(o)
            and not o.get("applied_at"))


def lead_line(o: dict) -> str:
    """The row's one line: Advert not read yet on a role waiting for its
    advert, else the open question on a One question away role, about the
    gate that fails and nothing else, else the scorer's line. A Top prospect
    carries no question; its Rate mark says when the rate is the first thing
    to ask."""
    if not_read_yet(o):
        return advert_rules.NOT_READ_LEAD
    if o.get("tier") == "question":
        question = radar_common.question_kept(o.get("question_text"),
                                              radar_common.gates_of(o))
        if question:
            return bd.sentence(question)
    return bd.sentence(o.get("one_line_why") or "")


def pane_lead(o: dict) -> str:
    """The role pane's lead line: lead_line, except that code's own question
    on a One question away role is not shown. A question the model wrote and
    that is still stored is."""
    lead = lead_line(o)
    if o.get("tier") == "question":
        own = {bd.sentence(q) for q in radar_common.QUESTIONS.values()}
        if lead in own:
            return ""
    return lead


def pay_shown(o: dict) -> str:
    """The pay text the advert gives, when it states a figure, whatever the
    Rate mark says. Words with no figure, such as competitive, show
    nothing."""
    text = _clean(o.get("salary_rate"))
    return text if re.search(r"[0-9]", text) else ""


def state_tag(o: dict) -> str:
    """The row's state tag, only for an advert the advert checker has
    confirmed closed. Live and unknown carry none; State in the role pane
    says them."""
    if not o.get("closed_at") or o.get("closed_source") != "page_check":
        return ""
    return (f'<span class="tag tag-neutral">Closed '
            f'{esc(_day(o["closed_at"]))}</span>')


def first_seen(o: dict) -> str:
    """The first sighting of the role's repost chain."""
    chain = o.get("_chain") or {}
    return o.get("_first") or chain.get("first") or o.get("first_seen") or ""


def facts_bits(o: dict) -> list:
    """A role's facts, each escaped, in the order the row and the role pane
    say them: company, place, contract or permanent where known, pay only
    when the advert states a figure, and the source only when it is not
    LinkedIn. A role added by hand says its client, or Client not named, its
    place, the type chosen, the source and Added by you with the date."""
    if hand_roles.is_hand(o):
        bits = [esc(o.get("company") or "Client not named")]
        place = location_text(o)
        if place:
            bits.append(esc(place))
        if hand_roles.type_word(o):
            bits.append(esc(hand_roles.type_word(o)))
        bits.append(esc(board(o.get("source"))))
        bits.append(f'Added by you {esc(_day(o.get("added_at")))}')
        return bits
    bits = [esc(o.get("company") or "Unknown company")]
    place = location_text(o)
    if place:
        bits.append(esc(place))
    word = engagement_word(o)
    if word:
        bits.append(word)
    pay = pay_shown(o)
    if pay:
        bits.append(f'<span class="r-rate">{esc(pay)}</span>')
    source = board(o.get("source"))
    if source != BOARDS["linkedin-alert"]:
        bits.append(esc(source))
    return bits


def meta_html(bits: list) -> str:
    """The row's facts (each already escaped), set apart by a thin drawn
    rule with 8px either side (ROW_CSS, owner, 17 Nov), never a typed mark,
    with a comma between them for a screen reader."""
    comma = '<span class="visually-hidden">, </span>'
    return comma.join(f'<span class="r-bit">{b}</span>' for b in bits)


def row_html(o: dict, view: str, current_key: str | None, now: str,
             loc: tuple = ()) -> str:
    """One role in the queue: its title, the link that opens it, on up to two
    lines with New before it, then one line of facts (facts_bits) with the
    Full job spec tag and a Closed tag for an advert the checker confirmed
    closed (owner, 17 Nov). The Applied view's row keeps its own facts and
    its CV match."""
    oid = int(o["id"])
    key = role_key(o)
    current = key == current_key
    unread = bool(o.get("_unread"))
    classes = ["row", "row-queue"]
    if o.get("tier") == "question" and view in TIERED_VIEWS:
        classes.append("row-question")
    if unread:
        classes.append("is-unread")
    if current:
        classes.append("is-current")
    title = o.get("title") or "Untitled role"
    cv = (f'<span class="r-cv"><span class="visually-hidden">CV match </span>'
          f'{int(o["cv_match"])}%</span>' if o.get("cv_match") is not None
          else '<span class="r-cv"><span class="visually-hidden">CV match </span>'
               '&ndash;</span>')
    if view == "applied":
        when = f"Applied {_day(o.get('applied_at'))}"
        stage = o.get("_stage") or "applied"
        import applications
        where = (applications.STAGE_WORDS[stage] if stage != "closed" else
                 "Closed, " + applications.REASON_WORDS.get(o.get("_reason"), "closed").lower())
        # Where the application stands on the board, once it has moved on.
        meta_bits = [when, o.get("company") or "Unknown company",
                     where if stage != "applied" else None,
                     o.get("salary_rate"), board(o.get("source"))]
        meta = meta_html([esc(b) for b in meta_bits if b])
        return (f'<div class="{" ".join(classes)} row-applied" data-id="{oid}" '
                f'data-key="{esc(key)}">'
                f'<span class="r1"><a class="r-link" id="rt-{oid}" '
                f'href="{role_url(oid, view, loc)}"{" aria-current=" + chr(34) + "true" + chr(34) if current else ""} '
                f'aria-describedby="rm-{oid}"><span class="r-title">{esc(title)}</span></a>{cv}</span>'
                f'<span class="r2"><span class="r-meta" id="rm-{oid}">{meta}</span></span>'
                '</div>')
    meta_bits = facts_bits(o)
    if not_read_yet(o):
        # The row leads with it, as the first of its facts (owner, 30 Nov).
        meta_bits.insert(0, esc(advert_rules.NOT_READ_LEAD.rstrip(".")))
    tags = spec_tag(o) + state_tag(o)
    if view == "acknowledged" and o.get("acknowledged_at"):
        tags += f'<span class="tag tag-neutral">Acknowledged {esc(_day(o["acknowledged_at"]))}</span>'
    new = '<span class="r-new">New</span>' if unread else ""
    # The region and the remote flag stay on the row, as they were for the
    # location filter, so the design's location chips can be wired to them.
    region = str(o.get("region") or "").strip().lower()
    remote = "1" if str(o.get("location_class") or "").strip().lower() == "remote" else "0"
    return (
        f'<div class="{" ".join(classes)}" data-id="{oid}" data-key="{esc(key)}" '
        f'data-tier="{esc(o.get("tier") or "")}" data-region="{esc(region)}" '
        f'data-remote="{remote}">'
        f'<span class="r1"><a class="r-link" id="rt-{oid}" href="{role_url(oid, view, loc)}"'
        f'{" aria-current=" + chr(34) + "true" + chr(34) if current else ""} '
        f'aria-describedby="rm-{oid}">{new}'
        f'<span class="r-title">{esc(title)}</span></a></span>'
        f'<span class="r2"><span class="r-meta" id="rm-{oid}">{meta_html(meta_bits)}</span>{tags}</span>'
        '</div>')


def rows_html(faces: list, view: str, current_key, now: str, loc: tuple = ()) -> str:
    """The rows, in the order given."""
    return "".join(row_html(o, view, current_key, now, loc) for o in faces)


def group_html(gid: str, title: str, count, new: int, body: str,
               fold: str | None = None, lazy: bool = False) -> str:
    """One group: a full-width band, pinned while its rows scroll under it,
    with the group's name in a pill, its count and new count, and for a tier
    that folds, a chevron at the end; then its rows. A tier's pill shows and
    hides one line on what puts a role there. fold is None for a group that
    is always open, "open" or "closed" for one that folds."""
    new_html = (f'<span class="group-new" data-new="{new}">{new} new</span>'
                if new else '<span class="group-new" data-new="0"></span>')
    means = ""
    if gid in tiers.OPEN_TIERS:
        pill = tiers.pill_html(gid, title, toggle_id=f"group-{gid}-means")
        means = (f'<p class="group-means" id="group-{gid}-means" hidden>'
                 f'{esc(tiers.MEANINGS[gid])}</p>')
    else:
        pill = tiers.pill_html(gid, title)
    fold_html = ""
    hidden = ""
    if fold is not None:
        expanded = "true" if fold == "open" else "false"
        fold_html = (f'<button type="button" class="fold" aria-expanded="{expanded}" '
                     f'aria-controls="group-{gid}-rows" data-fold="{gid}" '
                     f'aria-label="{esc(title)}, show or hide">{_use("ic-right", 16)}</button>')
        hidden = "" if fold == "open" else " hidden"
    lazy_attr = ' data-lazy="1"' if lazy else ""
    return (f'<section class="group" aria-labelledby="group-{gid}" data-tier="{gid}">'
            f'<div class="group-head"><h2 class="group-title" id="group-{gid}">{pill}'
            f'<span class="group-count">{count}</span>{new_html}</h2>{fold_html}</div>'
            f'{means}<div class="group-rows" id="group-{gid}-rows"{hidden}{lazy_attr}>{body}</div>'
            '</section>')


def queue_inner_html(model: dict, view: str, current_key: str | None,
                     reading_open: bool = False) -> str:
    """Everything inside the queue for one view."""
    now = model["now"]
    tiers = model["tiers"]
    loc = model.get("loc") or ()
    totals = model.get("totals") or {}
    bands = tier_totals(model) if model.get("totals") else {}

    def count(group, shown):
        # A tier's band says tier_totals, as Home's tiles do; with a location
        # chip chosen, the roles shown of that total.
        total = bands.get(group, totals.get(group, shown))
        if group in bands and not loc:
            return total
        return f"{shown} of {total}" if loc and shown != total else shown

    def rows(faces, v):
        return rows_html(faces, v, current_key, now, loc)

    out = []
    if view == "open":
        if model["open_total"] == 0 and not model["acknowledged"] and not model["applied"]:
            out.append('<p class="empty-note">Nothing scored yet.</p>')
        top = tiers["top"]
        body = (rows(top, view) if top else
                '<p class="empty-note">Nothing to get excited about this week.</p>'
                if not loc else '<p class="empty-note">No Top prospect here.</p>')
        out.append(group_html("top", GROUP_WORDS["top"], count("top", len(top)),
                              sum(o["_unread"] for o in top), body, fold="open"))
        question = tiers["question"]
        body = (rows(question, view) if question else
                '<p class="empty-note">No role is one question away.</p>')
        out.append(group_html("question", GROUP_WORDS["question"],
                              count("question", len(question)),
                              sum(o["_unread"] for o in question), body, fold="open"))
        reading = tiers["reading"]
        if reading or (loc and totals.get("reading")):
            # Reading folds. Its rows are drawn now when it is open, which it
            # is when the selected role is in it, and otherwise load when it
            # is opened, so the page does not carry hundreds of rows unasked.
            show = reading_open or any(role_key(o) == current_key for o in reading)
            body = ((rows(reading, view) if reading else
                     '<p class="empty-note">No Reading role here.</p>') if show else "")
            out.append(group_html("reading", GROUP_WORDS["reading"], count("reading", len(reading)),
                                  sum(o["_unread"] for o in reading), body,
                                  fold="open" if show else "closed",
                                  lazy=not show))
        # Applied is always linked, at zero too, as the way to the view;
        # Acknowledged once there is something behind it.
        links = [("applied", "Applied", model["applied_open"])]
        if model["acknowledged"]:
            links.append(("acknowledged", "Acknowledged",
                          count("acknowledged", len(model["acknowledged"]))))
        for key, label, n in links:
            out.append(f'<p class="view-link"><a class="link" href="/jobs{view_query(key, loc)}">'
                       f'{label} <span class="group-count">{n}</span></a></p>')
        filtered = tiers["filtered"]
        if filtered:
            roll = ", ".join(f"{n} {r}" for r, n in sorted(
                model["filtered_reasons"].items(), key=lambda kv: -kv[1]))
            out.append(f'<p class="filtered">Filtered, {len(filtered)} '
                       f'{"role" if len(filtered) == 1 else "roles"}. {esc(roll)}. '
                       f'<a class="link" href="/jobs{view_query("filtered", loc)}">Show them</a></p>')
        if model["unscored"]:
            n = len(model["unscored"])
            out.append(f'<p class="filtered">{n} {"role" if n == 1 else "roles"} '
                       'not scored yet.</p>')
    elif view == "unrated":
        # Not yet rated (owner's brief, 30 Nov): the open roles the owner has
        # no rating of his own on, under their tiers and in the open view's
        # order. The rows are the open view's rows, with no mark added. A tier
        # with none to draw is left out, and Reading folds as it does there.
        left, of = model["unrated"], model["unrated_totals"]
        drawn = 0
        for tier in OPEN_TIERS:
            faces = left[tier]
            if not faces:
                continue
            drawn += 1
            band = (f"{len(faces)} of {of[tier]}" if loc and len(faces) != of[tier]
                    else len(faces))
            show = (tier != "reading" or reading_open
                    or any(role_key(o) == current_key for o in faces))
            fold, lazy, body = (("open", False, rows(faces, view)) if show
                                else ("closed", True, ""))
            out.append(group_html(tier, GROUP_WORDS[tier], band,
                                  sum(o["_unread"] for o in faces), body,
                                  fold=fold, lazy=lazy))
        if not drawn:
            out.append('<p class="empty-note">'
                       + ("No open role is left to rate." if not totals.get("unrated")
                          else "No role left to rate here.") + '</p>')
        out.append(f'<p class="view-link"><a class="link" href="/jobs{view_query("open", loc)}">'
                   'Back to the open roles</a></p>')
    else:
        faces = model["lists"][view]
        new = sum(1 for o in faces if o.get("_unread"))
        empty = {"applied": "No applications recorded yet.",
                 "acknowledged": "No acknowledged roles.",
                 "filtered": "No filtered roles."}[view]
        body = (rows(faces, view) if faces else
                f'<p class="empty-note">{empty}</p>')
        out.append(group_html(view, GROUP_WORDS[view], count(view, len(faces)), new, body))
        out.append(f'<p class="view-link"><a class="link" href="/jobs{view_query("open", loc)}">'
                   'Back to the open roles</a></p>')
    return "".join(out)


# ----------------------------------------------------------------- the role

def _quote_span(quote, text: str):
    """(start, end) of a quote in text, word for word, as radar_common
    .find_verbatim finds it (case and runs of white space aside, whole words
    at its ends), or None."""
    wanted = radar_common.flat_text(quote)
    if not wanted or not re.search(r"\w", wanted):
        return None
    pattern = r"\s+".join(re.escape(w) for w in wanted.split(" "))
    if re.match(r"\w", wanted):
        pattern = r"(?<!\w)" + pattern
    if re.search(r"\w\Z", wanted):
        pattern += r"(?!\w)"
    found = re.search(pattern, text, re.IGNORECASE)
    return (found.start(), found.end()) if found else None


def _marked(text: str, start: int, end: int, spans: list, used: set) -> str:
    """text[start:end] escaped, with each quote span that falls in it marked.
    A quote's first piece carries its id, so its evidence link lands on it."""
    out, pos = [], start
    for s, e, qid in spans:
        s2, e2 = max(s, start), min(e, end)
        if s2 >= e2:
            continue
        if s2 > pos:
            out.append(esc(text[pos:s2]))
        ident = "" if qid in used else f' id="{qid}"'
        used.add(qid)
        out.append(f"<mark{ident}>{esc(text[s2:e2])}</mark>")
        pos = e2
    if pos < end:
        out.append(esc(text[pos:end]))
    return "".join(out)


_BULLET = re.compile(r"^[ \t]*(?:[-*•·▪◦‣–●■➢➤✓✔]|(\d{1,2})[.)])[ \t]+")

# How an advert is laid out (owner, 17 Nov). description_text is plain text:
# the page checker (check_jobs._text) keeps one line per block of the page,
# with no blank lines and no marks for a heading or a list item, while an
# advert seeded or pasted by hand may have blank lines and typed bullets. The
# structure is worked out from the lines alone, in code; no word is changed,
# added or dropped, only where each line sits.
#
# A heading is a short line (eight words at most) that starts with a capital
# and does not end like a sentence or a clause, with something after it. It
# is a heading when it ends with a colon or a question mark, when it starts
# with a word headings start with (_HEAD_WORDS) and is five words at most, or
# when it opens the text, follows a blank line or follows a long paragraph.
# Any other short line is an item of the list it sits in.
_HEAD_SHAPE = re.compile(r"^[A-Z][^:]{0,68}[:?]?$")
_HEAD_WORDS = re.compile(
    r"^(?:about|who|what|why|how|where|when|key|essential|desirable|required|"
    r"requirements?|responsibilities|benefits|perks|package|rewards?|salary|"
    r"compensation|remuneration|bonus|skills|qualifications|experience|"
    r"interview\w*|location|job|role|position|additional|important|summary|"
    r"overview|duties|nice to have|preferred|ideal|equal|diversity|privacy|"
    r"data|recruitment|disclaimer|apply|application|next steps|our|the (?:role|"
    r"job|team|company|opportunity|position|package|candidate|person)|"
    r"working (?:pattern|hours|arrangements?)|hours|contract)\b", re.IGNORECASE)
# A list: lines in a row that each read as an item: one sentence or a
# fragment of up to 240 characters, or a line that opens with a short label
# and a colon ("Leadership: 8+ years ..."). Three or more such lines are a list;
# two are a list unless both end like a sentence, when they are paragraphs.
_ITEM_MAX = 240
_SECOND_SENTENCE = re.compile(r"[.!?][\"')’”]?\s+[A-Z]")
_LABELLED = re.compile(r"^[A-Z][^:.]{1,50}:\s")

# Boilerplate, folded under "Rest of the advert" at the end, nothing deleted:
# a section whose heading names it, or a paragraph that says it. The company's
# own "who we are" goes by its heading only; an untitled opening paragraph
# about the company stays where it is.
_REST_HEADING = re.compile(
    r"^(?:about (?:us|the company|the business|the organi[sz]ation|our client|"
    r"the client|the employer)|who we are|our (?:company|story|mission|values|"
    r"culture|purpose)|company (?:overview|description|profile|information)|"
    r"life at\b|equal (?:opportunit|employment)|diversity|eeo\b|privacy|"
    r"data protection|gdpr|disclaimer|recruitment (?:fraud|scam)|fraud|scam|"
    r"beware|agenc|notice to (?:agencies|recruiters)|important notice)",
    re.IGNORECASE)
_REST_TEXT = re.compile("|".join((
    # equal opportunity and inclusion
    r"equal[- ]opportunit", r"equal employment", r"protected characteristic",
    r"regardless of (?:their )?(?:age|race|gender|sex|religion|disability|"
    r"background|ethnicity|sexual)", r"disability confident", r"without regard to",
    r"reasonable adjustments?", r"\bdivers(?:e|ity)\b.{0,60}\binclusi",
    r"\binclusi\w*\b.{0,60}\bdivers(?:e|ity)\b",
    r"accommodation\w* due to a disabilit",
    # data privacy
    r"privacy (?:notice|policy|statement)", r"personal (?:data|information)",
    r"your (?:personal )?data\b", r"data protection (?:act|law|legislation|policy)",
    # scam warnings
    r"\bscam", r"\bfraud", r"phishing", r"impersonat",
    r"never (?:ask|request|charge)\w* (?:you |candidates |applicants )?(?:for |to )?"
    r"(?:any )?(?:payment|money|fees?|bank)",
    # agency notices
    r"recruitment agenc", r"employment (?:agency|business)", r"unsolicited",
    r"speculative (?:cvs?|applications?)",
    r"agency (?:cvs|submissions|candidates|fees)",
    # the company's own pointers and its make-up, said of every role it posts
    r"\bvisit our (?:company|careers?|corporate) (?:page|site|website)",
    r"\bbackgrounds?\b.{0,40}\bcultures?\b.{0,40}\breligions?\b")), re.IGNORECASE)


def _rest_line(line: str) -> bool:
    """Whether one line is boilerplate, wherever it sits: its words say it, or
    it opens with a label that names it ("Who we are : ...", "Beware of Job
    Scams: ...")."""
    if _REST_TEXT.search(line):
        return True
    label = _LABELLED.match(line)
    return bool(label) and bool(_REST_HEADING.match(line[:label.end()].rstrip(": \t")))


def _about_company(head: str, company: str) -> bool:
    """A heading "About Hartwell" or "Why Hartwell" for the role's company."""
    found = re.match(r"(?:about|why)\s+(.+)", head.rstrip(":?").strip(), re.IGNORECASE)
    if not found or not company.strip():
        return False
    name, said = company.strip().lower(), found.group(1).lower()
    first = name.split()[0]
    return (name.startswith(said)
            or (first not in ("the", "a", "an") and said.split()[0] == first))


def _is_heading(line: str, after: str, has_next: bool) -> bool:
    """Whether a line (stripped) is a heading. after says what came before
    it: "start", "blank", "long" (a paragraph), "heading" or "line"."""
    words = line.split()
    if not has_next or not 0 < len(words) <= 8 or not _HEAD_SHAPE.match(line):
        return False
    if line[-1] in ".;,!" or re.search(r"https?://|@", line):
        return False
    if line[-1] in ":?":
        return True
    if re.search(r"\d", line):
        return False
    if _HEAD_WORDS.match(line) and len(words) <= 5:
        return True
    return after in ("start", "blank", "long")


def advert_layout(text: str, company: str = "") -> tuple[list, list]:
    """The advert as blocks, (main, rest). Each block is ("h", [(s, e)]),
    ("p", [(s, e), ...]), ("ul", [(s, e), ...]) or ("ol", [(s, e, n), ...]),
    each (s, e) a stretch of text, so a quote's span can be marked in it. rest
    is the boilerplate, in the order the advert gives it."""
    # (start, end, words, number or None, bulleted, blank line before)
    lines = []
    offset, blank = 0, False
    for raw in text.split("\n"):
        start = offset
        offset += len(raw) + 1
        line = raw.rstrip("\r \t")
        if not line.strip():
            blank = True
            continue
        bullet = _BULLET.match(line)
        lead = bullet.end() if bullet else len(line) - len(line.lstrip())
        lines.append((start + lead, start + len(line), line[lead:],
                      bullet.group(1) if bullet else None, bool(bullet), blank))
        blank = False
    blank_mode = any(ln[5] for ln in lines)

    # The headings, and the lines under each.
    sections, after = [[None, []]], "start"
    for i, ln in enumerate(lines):
        if ln[5]:
            after = "blank"
        if not ln[4] and _is_heading(ln[2], after, i + 1 < len(lines)):
            sections.append([ln, []])
            after = "heading"
            continue
        sections[-1][1].append(ln)
        after = "long" if len(ln[2]) > _ITEM_MAX else "line"

    def blocks_of(body: list) -> list:
        """A section's lines as paragraphs and lists."""
        out, i = [], 0
        while i < len(body):
            if body[i][4]:
                numbered = bool(body[i][3])
                items = []
                while (i < len(body) and body[i][4] and bool(body[i][3]) == numbered
                       and not (items and body[i][5])):
                    s, e, _w, n = body[i][:4]
                    items.append((s, e, n) if numbered else (s, e))
                    i += 1
                out.append(("ol" if numbered else "ul", items))
                continue
            # A run of unmarked lines with no blank line inside it.
            j = i + 1
            while j < len(body) and not body[j][4] and not body[j][5]:
                j += 1
            run = body[i:j]
            i = j
            labelled = len(run) >= 2 and all(_LABELLED.match(r[2]) for r in run)
            if blank_mode and not labelled:
                # Lines typed between blank lines are one paragraph.
                out.append(("p", [(r[0], r[1]) for r in run]))
                continue
            # A line that leads into a list ("the process is as follows:")
            # is a paragraph; a long one-sentence line between two items is
            # an item too.
            lead_in = [r[2].endswith(":") for r in run]
            item = [not lead_in[n] and (labelled or bool(_LABELLED.match(r[2]))
                                        or (len(r[2]) <= _ITEM_MAX
                                            and not _SECOND_SENTENCE.search(r[2])))
                    for n, r in enumerate(run)]
            for n in range(1, len(run) - 1):
                if (not item[n] and not lead_in[n] and item[n - 1] and item[n + 1]
                        and not _SECOND_SENTENCE.search(run[n][2])):
                    item[n] = True
            k = 0
            while k < len(run):
                m = k
                while m < len(run) and item[m]:
                    m += 1
                ends = [re.search(r"[.!?]\W*$", r[2]) for r in run[k:m]]
                if m - k >= 3 or (m - k == 2 and not all(ends)):
                    out.append(("ul", [(r[0], r[1]) for r in run[k:m]]))
                    k = m
                else:
                    out.append(("p", [(run[k][0], run[k][1])]))
                    k += 1
        return out

    def split(block: tuple) -> tuple[list, list]:
        """A block's (kept, folded) blocks. A paragraph folds whole when its
        words say it is boilerplate. A list folds line by line: each item
        that is boilerplate becomes a paragraph of its own in the fold (a
        labelled line is a paragraph with a label, not an item), and what
        is left is a list again, a paragraph if one item is left, or
        nothing."""
        kind, items = block
        if kind == "p":
            said = _REST_TEXT.search(" ".join(text[s:e] for s, e in items))
            return ([], [block]) if said else ([block], [])
        keep = [it for it in items if not _rest_line(text[it[0]:it[1]])]
        gone = [("p", [(it[0], it[1])]) for it in items
                if _rest_line(text[it[0]:it[1]])]
        if len(keep) == len(items):
            return [block], []
        if len(keep) == 1:
            return [("p", [(keep[0][0], keep[0][1])])], gone
        return ([(kind, keep)] if keep else []), gone

    main, rest = [], []
    for head, body in sections:
        blocks = blocks_of(body)
        heading = [("h", [(head[0], head[1])])] if head else []
        if head and (_REST_HEADING.match(head[2]) or _about_company(head[2], company)):
            rest += heading + blocks
            continue
        kept, folded = [], []
        for b in blocks:
            k, f = split(b)
            kept += k
            folded += f
        if head and blocks and not kept:
            # A heading whose whole content folded goes with it.
            rest += heading + folded
            continue
        main += heading + kept
        rest += folded
    return main, rest


def advert_text_html(text: str, spans: list, company: str = "") -> str:
    """The stored description laid out as headings, paragraphs and lists,
    quotes marked, its boilerplate folded under a closed "Rest of the advert"
    at the end (advert_layout)."""
    used: set = set()
    main, rest = advert_layout(text, company)

    def draw(blocks: list) -> str:
        out = []
        for kind, items in blocks:
            if kind == "h":
                s, e = items[0]
                out.append(f'<h4 class="adv-h">{_marked(text, s, e, spans, used)}</h4>')
            elif kind == "p":
                out.append("<p>" + "<br>".join(_marked(text, s, e, spans, used)
                                               for s, e in items) + "</p>")
            elif kind == "ul":
                out.append("<ul>" + "".join(f"<li>{_marked(text, s, e, spans, used)}</li>"
                                            for s, e in items) + "</ul>")
            else:
                out.append("<ol>" + "".join(f'<li value="{int(n)}">'
                                            f"{_marked(text, s, e, spans, used)}</li>"
                                            for s, e, n in items) + "</ol>")
        return "".join(out)

    shown = draw(main)
    if not rest:
        return shown
    return (f'{shown}<details class="advert-rest"><summary>Rest of the advert'
            f'</summary>{draw(rest)}</details>')


def _spans_for(reasons: list, text: str, offset: int = 0) -> tuple[list, dict]:
    """The marked spans for the reasons' quotes in one text, and which reason
    each landed for. A quote that overlaps one already marked is not marked
    again, and its reason shows its quote without a link."""
    spans, hit = [], {}
    for i, r in enumerate(reasons, 1):
        if not r.get("quote"):
            continue
        found = _quote_span(r["quote"], text)
        if not found:
            continue
        s, e = found
        if any(s < e2 and s2 < e for s2, e2, _q in spans):
            continue
        spans.append((s + offset, e + offset, f"q-{i}"))
        hit[i] = f"q-{i}"
    spans.sort()
    return spans, hit


# Each gate state's colour on the role pane: passes green, fails red, not
# stated amber (the caution colour), not judged grey. The pane only; the
# row's marks are as they were.
GATE_TONES = {radar_common.PASSES: "is-pos", radar_common.FAILS: "is-neg",
              radar_common.NOT_STATED: "is-cau", radar_common.NOT_READ: "is-cau"}
# A gate's status chip (owner, 17 Nov): a tick on green, a question mark on
# amber, a cross in the fail colour; a gate never judged has a dash. Not read
# yet has Not stated's question mark (owner, 30 Nov).
_QUESTION_ICON = ('<path d="M7.6 7.6a2.4 2.4 0 1 1 3.5 2.1c-.7.4-1.1.9-1.1 1.7"/>'
                  '<circle cx="10" cy="14.8" r="0.7" fill="currentColor"/>')
GATE_ICONS = {
    radar_common.PASSES: '<polyline points="5,10.5 8.5,14 15,6.5"/>',
    radar_common.NOT_STATED: _QUESTION_ICON,
    radar_common.NOT_READ: _QUESTION_ICON,
    radar_common.FAILS: '<line x1="6" y1="6" x2="14" y2="14"/><line x1="14" y1="6" x2="6" y2="14"/>',
    radar_common.NOT_JUDGED: '<line x1="6" y1="10" x2="14" y2="10"/>',
}


def gate_note(o: dict, gate: str, state: str) -> str:
    """A gate tile's reason, on Jobs and Prepare application alike.

    Not read yet says only what the card is: the place on it for Location,
    and for Rate the pay text on it where that holds a figure, never what the
    advert does or does not contain. Not stated is code's own words: a
    Location the read advert says nothing about, or a Rate with no figure,
    the read advert's pay words quoted where it has some (stored with the
    verdict). Anything else is the reason stored with the verdict.
    """
    if state == radar_common.NOT_READ:
        if gate == "location":
            return location_text(o)
        if gate == "rate":
            return pay_shown(o)
        return ""
    stored = str(o.get(f"gate_{gate}_note") or "").strip()
    if gate in radar_common.READ_GATES and not bd.quotes_hold(o):
        # The advert's words came from a description no longer on file.
        stored = advert_rules.unquoted(stored)
    if state == radar_common.NOT_STATED:
        # Only a full read made under these rules, which keeps the working
        # pattern beside its score, wrote a not stated reason of code's own.
        # A note an older score wrote may pass or fail it, so code's is said.
        own = (stored and o.get(f"{gate}_stated") == 0
               and isinstance((advert_rules.stored_working(o) or {}).get("work_pattern"), dict))
        if gate == "location":
            return stored if own else radar_common.LOCATION_NOT_STATED_NOTE
        return stored if own else radar_common.RATE_NOT_STATED_NOTE
    return stored


def pane_section(key: str, title: str, body: str, icon: str, group: str = "jobs",
                 extra: str = "", cls: str = "", card: bool = True) -> str:
    """One section of the role pane (owner, 17 Nov): its title outside its card,
    in Home's pattern, the chip, the title and an optional pill or note; then
    the card, with a faint glow of the chip's colour. Every chip on Jobs is
    purple, the page's colour (the colour rule, 17 Nov). Score has no card: its
    tiles sit under its title."""
    inner = (f'<div class="pcard g-{group} glow-faint">{body}</div>' if card
             else f'<div class="pbare">{body}</div>')
    return (f'<section class="psec{" " + cls if cls else ""}" aria-labelledby="{key}-heading">'
            f'<header class="sec-head">{page_frame.chip(icon, group)}'
            f'<h3 class="sec-title" id="{key}-heading">{title}</h3>{extra}</header>'
            f'{inner}</section>')


def rate_note_fixed(o: dict) -> str:
    """A fixed price's reason on the Rate tile: the price as written."""
    words = hand_roles.rate_words(o.get("pay_currency"), o.get("pay_period"),
                                  o.get("pay_min"), o.get("pay_max"))
    return f"{words[:1].upper()}{words[1:]}." if words else ""


SET_RATE_LINK = '<a class="link set-rate" href="/settings#scoring-h">Set it in Settings</a>'


def rate_tile_words(o: dict, state: str, word: str, note: str) -> tuple[str, str, str]:
    """The Rate tile's word, reason and any link after it, on Jobs and Prepare
    application alike. A fixed price is amber Fixed price, neither a pass nor
    a fail, because no floor is a price; its reason is the price, after the
    fee and the conversion where there are any. A rate in dollars or euros
    with no exchange rate set is amber Check the rate, neither a pass nor a
    fail, with the way to set one. The reason is code's own, stored with the
    verdict (radar_common.rate_reason)."""
    stored = str(o.get("gate_rate_note") or "").strip()
    own = stored if stored and stored != radar_common.RATE_NOT_STATED_NOTE else ""
    if state == radar_common.NOT_STATED and hand_roles.is_fixed(o):
        return "Fixed price", own or rate_note_fixed(o), ""
    if state == radar_common.NOT_STATED and o.get("rate_band") == "unconverted":
        return "Check the rate", own, SET_RATE_LINK
    return word, note, ""


def gate_tiles(o: dict) -> list:
    """The four gates as Score's tiles say them, in order: each gate's key and
    name, its state, the word on its tile, its reason, any link after the
    reason and, for CV match, the figure. Score draws its tiles from this, and
    a rating keeps it as what Radar showed (role_ratings.snapshot), so the two
    cannot differ."""
    out = []
    for gate, name, _letter in GATES:
        state = radar_common.gate_state(o, gate)
        _mk, _symbol, word = STATE_MARKS[state]
        note = gate_note(o, gate, state)
        link = ""
        if gate == "rate":
            word, note, link = rate_tile_words(o, state, word, note)
        figure = (int(o["cv_match"]) if gate == "cv" and o.get("cv_match") is not None
                  else None)
        out.append({"gate": gate, "name": name, "state": state, "word": word,
                    "note": note, "link": link, "figure": figure})
    return out


def score_html(o: dict) -> str:
    """Score, its own section: the tier's pill beside the title, then the four
    gates as tiles, each with its status chip, its name and word, the CV figure
    inside the CV match gate, and its reason. A gate that is not stated or
    fails glows in its status's colour. How the score was made stays in the
    database and is not said here (owner, 17 Nov)."""
    tier = o.get("tier")
    pill = tiers.pill_html(tier, TIER_WORDS.get(tier), singular=True) if tier else ""
    reason = (f'<p class="tier-reason">{esc(o["filter_reason"])}</p>'
              if tier == "filtered" and o.get("filter_reason") else "")
    lead = reason if tier else '<p class="tier-reason">Not scored yet.</p>'
    gates = []
    for tile in gate_tiles(o):
        gate, name, state = tile["gate"], tile["name"], tile["state"]
        word, note, link = tile["word"], tile["note"], tile["link"]
        cls = GATE_TONES.get(state, "is-neu")
        status = esc(word)
        if tile["figure"] is not None:
            # The figure shares the status's line, set apart by the drawn rule.
            status = page_frame.divided([status, f'<span class="gate-figure">{tile["figure"]}%</span>'])
        glow = " gate-glow" if state in ASK_STATES + (radar_common.FAILS,) else ""
        icon = (f'<span class="gate-chip {cls}" aria-hidden="true"><svg viewBox="0 0 20 20" '
                'width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" '
                'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" '
                f'focusable="false">{GATE_ICONS[state]}</svg></span>')
        gates.append(f'<div class="gate gate-{gate} {cls}{glow}">{icon}'
                     f'<span class="gate-name">{name}</span>'
                     f'<span class="gate-status {cls}">{status}</span>'
                     f'<span class="gate-note">{esc(note)}{(" " + link) if link else ""}</span></div>')
    return pane_section("score", "Score", f'{lead}<div class="gate-tiles">{"".join(gates)}</div>',
                        "top", "jobs", extra=pill, cls="score", card=False)


def reasons_section(o: dict, reasons: list, hits: dict, quotes: bool) -> str:
    if not reasons:
        return ""
    items = []
    for i, r in enumerate(reasons, 1):
        quote = ""
        if r.get("quote") and quotes:
            words = f"&ldquo;{esc(r['quote'])}&rdquo;"
            if i in hits:
                quote = (f'<a class="evidence" id="reason-{i}-evidence" '
                         f'href="#{hits[i]}">{words}</a>')
            else:
                quote = f'<span class="evidence-text">{words}</span>'
        items.append(f'<li><span class="reason">{esc(bd.sentence(r["reason"]))}</span>'
                     f'{quote}</li>')
    notes = []
    if not quotes and any(r.get("quote") for r in reasons):
        notes.append('<p class="basis">The quotes are not shown, because the '
                     'stored description has changed since this score.</p>')
    if radar_common.reasons_gates_moved(
            radar_common.reasons_record(o.get("score_reasons"), o.get("scored_at")), o):
        notes.append('<p class="basis">The gates have been judged again in code '
                     'since these reasons were given.</p>')
    return pane_section("reasons", "Reasons", f'<ul class="reasons">{"".join(items)}</ul>'
                        f'{"".join(notes)}', "quote")


def asks_section(o: dict, view: str) -> str:
    """The asks summary from the per-ask working of the score the role holds,
    and the way to see them. Read from the full job spec only, and not shown
    at all until there are asks (owner, 17 Nov)."""
    import prepare_application as prep
    working = prep.load_working(o)
    on_description = prep.scored_on_description(o)
    oid = int(o["id"])
    link = (f'<a class="link" id="asks-in-prepare" href="/prepare/{oid}">'
            'See them in Prepare application</a>')
    if working is not None and on_description:
        counts = working.get("counts") or {}
        met, partly, missing = (int(counts.get(k) or 0)
                                for k in ("met", "partly", "missing"))
        if not met + partly + missing:
            return ""
        text = f'{met} met, {partly} partly, {missing} missing. '
        body = f"<p>{text}{link}</p>"
    elif working is not None and (o.get("description_text") or "").strip():
        body = ('<p>The stored job spec has changed since this score, so its '
                f'asks are not counted here. {link}</p>')
    else:
        return ""
    return pane_section("asks", "Asks", body, "actions")


# ------------------------------------------------------------- your rating

def _line_icon(name: str, size: int = 16) -> str:
    """One of page_frame's line icons drawn alone, in the colour of the text
    around it unless a rule says otherwise."""
    return (f'<svg viewBox="0 0 20 20" width="{size}" height="{size}" fill="none" '
            'stroke="currentColor" stroke-width="1.6" stroke-linecap="round" '
            'stroke-linejoin="round" aria-hidden="true" focusable="false">'
            f'{page_frame.ICONS[name]}</svg>')


THUMBS = {"up": "thumb-up", "down": "thumb-down"}


def _rate_pills(name: str, choices, chosen) -> str:
    """One row of pills, Add a role's (.seg), each a tick box."""
    return "".join(
        f'<label class="seg"><input type="checkbox" name="{name}" value="{esc(key)}"'
        f'{" checked" if key in chosen else ""}><span>{esc(word)}</span></label>'
        for key, word in choices)


def rating_saved_html(entry: dict, stands: bool = True) -> str:
    """His rating once saved: the thumb and its words, the date, what he marked
    wrong and where he said it belongs for a placed wrong, and his words. A
    rating of an earlier placing, one Radar has scored or sorted the role out
    of since, says first where the role was, so it is never read as a rating
    of the placing above it."""
    verdict = entry["verdict"]
    head = (f'<p class="rate-verdict">{_line_icon(THUMBS[verdict], 18)}'
            + page_frame.divided([esc(rr.VERDICT_WORDS[verdict]),
                                  f'<span class="rate-when">{esc(_day(entry["rated_at"]))}</span>'])
            + '</p>')
    facts = []
    if not stands:
        facts.append(("Was in", esc(f"{GROUP_WORDS.get(entry.get('tier'), 'No tier')}. "
                                    "Radar has scored or sorted it again since.")))
    if verdict == rr.DOWN:
        wrong = [rr.WRONG_WORDS[w] for w in entry.get("wrong") or [] if w in rr.WRONG_WORDS]
        if wrong:
            facts.append(("What was wrong", esc(", ".join(wrong))))
        if entry.get("belongs") in rr.BELONGS_WORDS:
            facts.append(("Where it belongs", esc(rr.BELONGS_WORDS[entry["belongs"]])))
    if entry.get("note"):
        facts.append((rr.NOTE_LABELS[verdict],
                      f'<span class="rate-words">{esc(entry["note"])}</span>'))
    rows = "".join(f"<dt>{label}</dt><dd>{value}</dd>" for label, value in facts)
    return head + (f'<dl class="facts">{rows}</dl>' if rows else "")


def rating_section(o: dict, entry: dict | None) -> str:
    """Your rating (owner's brief, 30 Nov): Placed right and Placed wrong, each
    opening its own short form, and once he has rated the role, his rating
    with Change, which opens the same two again. entry is his latest rating of
    the role, or None. A role Radar has not scored has no placing, so no
    section.

    The section carries the role's id and the mark of what the pane shows
    (role_ratings.mark of the snapshot), which a save sends back, so what is
    kept is what he rated. Changing a rating starts from the one on file: its
    form is filled in as he left it. A rating made before Radar scored or
    sorted the role again is shown as one of the placing it was made on
    (role_ratings.stands). Nothing here changes the role.
    """
    if not o.get("tier"):
        return ""
    oid = int(o["id"])
    snap = rr.snapshot(o)
    was = entry["verdict"] if entry else None
    note = {v: (entry.get("note") or "") if was == v else "" for v in (rr.UP, rr.DOWN)}
    wrong = set(entry.get("wrong") or []) if was == rr.DOWN else set()
    belongs = {entry.get("belongs")} if was == rr.DOWN else set()

    def thumb(verdict: str) -> str:
        return (f'<button type="button" class="btn btn-secondary" data-rate="{verdict}" '
                f'aria-expanded="false" aria-controls="rate-{verdict}">'
                f'{_line_icon(THUMBS[verdict])}{rr.VERDICT_WORDS[verdict]}</button>')

    def words(verdict: str) -> str:
        return (f'<div class="ar-field"><label for="rate-{verdict}-note">'
                f'{rr.NOTE_LABELS[verdict]}</label>'
                f'<textarea class="ar-in rate-note" id="rate-{verdict}-note" name="note" '
                f'rows="3" maxlength="{rr.NOTE_MAX}">{esc(note[verdict])}</textarea></div>')

    save = '<div class="rate-acts"><button type="submit" class="ar-go">Save</button></div>'
    up = (f'<form class="rate-form" id="rate-up" data-verdict="up" hidden novalidate>'
          f'{words(rr.UP)}{save}</form>')
    down = (
        '<form class="rate-form" id="rate-down" data-verdict="down" hidden novalidate>'
        '<fieldset class="ar-field" aria-describedby="rate-wrong-err"><legend>What was wrong</legend>'
        f'<div class="seg-row">{_rate_pills("wrong", rr.WRONG, wrong)}</div>'
        '<p class="ar-err" id="rate-wrong-err" data-err="wrong" aria-live="polite"></p></fieldset>'
        '<fieldset class="ar-field"><legend>Where it belongs</legend>'
        f'<div class="seg-row">{_rate_pills("belongs", rr.BELONGS, belongs)}</div></fieldset>'
        f'{words(rr.DOWN)}{save}</form>')
    edit = (f'<div class="rate-edit" id="rate-edit"{" hidden" if entry else ""}>'
            '<div class="rate-choice" role="group" aria-labelledby="rating-heading">'
            f'{thumb(rr.UP)}{thumb(rr.DOWN)}</div>{up}{down}</div>')
    saved = ""
    if entry:
        saved = (f'<div class="rate-saved">{rating_saved_html(entry, rr.stands(entry, snap))}'
                 '<button type="button" class="btn btn-secondary" data-rate-change '
                 'aria-expanded="false" aria-controls="rate-edit">Change</button></div>')
    body = (f'<div class="rate-box" data-id="{oid}" data-shown="{esc(rr.mark(snap))}"'
            f'{" data-rated=" + chr(34) + esc(was) + chr(34) if was else ""}>{saved}{edit}</div>')
    return pane_section("rating", "Your rating", body, "thumb-up", cls="rating")


def _state_words(o: dict, view: str, now: str) -> str:
    if view == "applied" or o.get("applied_at"):
        return f"Applied {_day(o.get('applied_at'))}"
    if o.get("closed_at"):
        how = "the page check" if o.get("closed_source") == "page_check" else "hand"
        return f"Closed {_day(o['closed_at'])} by {how}"
    if o.get("dismissed_at"):
        return f"Dismissed {_day(o['dismissed_at'])}"
    if o.get("expired_at"):
        return f"Expired {_day(o['expired_at'])}"
    state = radar_common.life_state(o, now)
    newest = _day(radar_common.latest_liveness(o))
    if state == "live":
        words = f"Live, seen {newest}"
    else:
        words = f"Unknown, last seen {newest}" if newest else "Unknown"
        moment, latest = _parse(now), _parse(radar_common.latest_liveness(o))
        if moment and latest:
            expires = latest + timedelta(days=expiry_days())
            words += f", expires {expires.day} {expires:%b}"
    if o.get("acknowledged_at"):
        words += f", acknowledged {_day(o['acknowledged_at'])}"
    return words


def details_section(data: dict, o: dict, view: str, now: str, company: str = "") -> str:
    import prepare_application as prep
    facts = []
    read = radar_common.advert_read(o)
    # The rate as advertised only when the advert gives a figure; with none,
    # the Rate gate in Score already says Not stated. On a role whose advert
    # is not read yet it is the pay on the card, said as that.
    rate = pay_shown(o)
    if rate:
        ir35 = str(o.get("ir35") or "").strip().lower()
        if ir35 in ("inside", "outside"):
            rate += f", {ir35} IR35"
        facts.append(("Rate as advertised" if read else "Rate on the card", esc(rate)))
    working = prep.load_working(o)
    if working is not None and prep.scored_on_description(o):
        quote = working.get("rate_quote")
        source = working.get("rate_quote_from")
        if quote and source != "disagrees":
            how = ("Found by pattern matching in the job spec"
                   if source == "pattern" else "Quoted from the job spec")
            facts.append(("Rate line", f"{how}: &ldquo;{esc(quote)}&rdquo;"))
    facts.append(("State", esc(_state_words(o, view, now))))
    chain = chain_rows(data, o)
    if len(chain) > 1:
        sightings = sum(int(r.get("seen_count") or 1) for r in chain)
        first = min((r.get("first_seen") or "") for r in chain)
        text = (f"Seen {sightings} times across {len(chain)} adverts since "
                f"{_day(first)}. A verdict here covers the whole chain.")
        latest = (o.get("_chain") or {}).get("latest_tier")
        if latest:
            text += f" Latest advert read lower, {TIER_WORDS.get(latest, latest.capitalize())}."
        facts.append(("Repost chain", esc(text)))
    flags = []
    try:
        flags = [str(f) for f in json.loads(o.get("red_flags") or "[]") if str(f).strip()]
    except (TypeError, ValueError):
        flags = []
    facts.append(("Red flags", esc("; ".join(flags)) if flags else "None"))
    facts.append(("Type", esc(hand_roles.type_word(o) if hand_roles.is_hand(o)
                              else type_words(o) if read or engagement_word(o)
                              else "Not read yet")))
    facts.append(("Source", esc(board(o.get("source")))))
    rows = "".join(f"<dt>{label}</dt><dd>{value}</dd>" for label, value in facts)
    # Then the way to everything on file for the company, in the same card.
    return pane_section("details", "Details", f'<dl class="facts">{rows}</dl>{company}', "list")


def advert_section(o: dict, reasons: list, quotes: bool, view: str,
                   can_prepare: bool) -> tuple[str, dict]:
    """The advert: the stored full description where there is one, marked
    where the reasons quote it; otherwise "Advert not read yet." beside
    Prepare application, the way to read it.
    Returns the section and which reasons' quotes were marked in it."""
    text = (o.get("description_text") or "").strip("\n")
    basis = str(o.get("score_basis") or "").strip().lower()
    oid = int(o["id"])
    if text.strip():
        spans, hits = ([], {})
        if quotes and basis == radar_common.SCORE_BASIS_SPEC:
            spans, hits = _spans_for(reasons, text)
        fetched = o.get("description_fetched_at")
        read = (f"Pasted by you on {_day(o.get('added_at'))}" if hand_roles.is_hand(o)
                else f"Read from {board(o.get('source'))} on {_day(fetched)}" if fetched
                else "Stored by the page checker, date not recorded")
        body = (f'<div class="advert-text">'
                f'{advert_text_html(text, spans, o.get("company") or "")}</div>')
        head = f'<span class="advert-read">{esc(read)}</span>'
    else:
        # Not read yet: those words beside the way to read it, and no more
        # (owner, 17 Nov). The card's quotes then show without a link.
        hits = {}
        prepare = (f'<a class="btn btn-secondary" data-prepare="{oid}" '
                   f'href="/prepare/{oid}">Prepare application</a>'
                   if can_prepare else "")
        body = (f'<div class="advert-unread">{prepare}'
                '<p>Advert not read yet.</p></div>')
        head = ""
    return ('<section class="advert" aria-labelledby="advert-heading" tabindex="-1" '
            'id="advert">'
            f'<header class="sec-head advert-head">{page_frame.chip("story", "jobs")}'
            f'<h3 class="sec-title" id="advert-heading">Advert</h3>{head}</header>'
            f'<div class="pcard g-jobs glow-faint advert-body">{body}</div></section>'), hits


def _btn(kind: str, label: str, key: str, oid: int, primary: bool = False) -> str:
    cls = "btn-primary" if primary else "btn-secondary"
    return (f'<button type="button" class="btn {cls}" data-act="{kind}" '
            f'data-id="{oid}">{label}</button>')


def actions_html(o: dict, view: str) -> str:
    oid = int(o["id"])
    prepare = (f'<a class="btn btn-primary" href="/prepare/{oid}" '
               f'data-prepare="{oid}">Prepare application</a>')
    if view == "applied":
        return ('<div class="actions actions-applied">'
                f'<button type="button" class="btn btn-secondary" data-act="unapply" '
                f'data-id="{oid}">Undo applied</button>'
                f'<p class="applied-note">Applied {esc(_day(o.get("applied_at")))}. '
                'Applied roles stay here and never expire. Undo asks first, then '
                'puts the role back in the open roles.</p></div>')
    if view == "retired":
        return ('<div class="actions"><p class="applied-note">This role is out of '
                'every view: ' + esc(_state_words(o, view, radar_common.now_iso()))
                + '. Its undo is on the <a class="link" href="/archive">archive '
                'page</a>.</p></div>')
    if view == "acknowledged":
        # Prepare application will not touch an acknowledged role, so the
        # way back to the open roles comes first.
        return ('<div class="actions actions-open">'
                + f'<button type="button" class="btn btn-secondary" data-act="unack" '
                  f'data-id="{oid}">Back to open roles</button>'
                + _btn("dismiss", "Dismiss", "d", oid)
                + _btn("close", "Close role", "c", oid) + '</div>')
    return ('<div class="actions actions-open">' + prepare
            + "".join(_btn(kind, label, key, oid) for kind, label, key in ACTIONS)
            + '</div>')


def open_advert_words(o: dict) -> str:
    """Open the advert, and on a role added by hand the source it came from:
    Open the advert on Upwork. Other names no source."""
    key = hand_roles.source_key(o.get("source"))
    if not hand_roles.is_hand(o) or key in (None, "other"):
        return "Open the advert"
    return f"Open the advert on {hand_roles.SOURCE_WORDS[key]}"


def nav_ids(model: dict, view: str, face: dict) -> tuple:
    """The previous and next role in the view's order, by row id. In Not yet
    rated a role rated a moment ago has left the list, and its neighbours are
    the unrated roles either side of where it sits among the open roles, so
    Next goes on down the list from it."""
    lst = model["lists"].get(view) or []
    keys = [role_key(o) for o in lst]
    if view == "unrated" and role_key(face) not in keys:
        order = model["lists"]["open"]
        placed = [role_key(o) for o in order]
        if role_key(face) not in placed:
            return None, None
        at, left = placed.index(role_key(face)), set(keys)
        before = [o for o in order[:at] if role_key(o) in left]
        after = [o for o in order[at + 1:] if role_key(o) in left]
        return (int(before[-1]["id"]) if before else None,
                int(after[0]["id"]) if after else None)
    try:
        i = keys.index(role_key(face))
    except ValueError:
        return None, None
    prev_id = int(lst[i - 1]["id"]) if i > 0 else None
    next_id = int(lst[i + 1]["id"]) if i + 1 < len(lst) else None
    return prev_id, next_id


def role_inner_html(data: dict, model: dict, face: dict, view: str,
                    page_view: str | None = None) -> str:
    """The role pane for one role: its header with the actions, then the lead
    line, Score, Your rating, Reasons, Asks, Details, the company and the
    advert. view is the view the role sits in, which decides its actions.
    page_view is the view the page shows: in Not yet rated an open role's
    Previous, Next and Back to Jobs follow that list."""
    now = model["now"]
    nav_view = "unrated" if page_view == "unrated" and view == "open" else view
    oid = int(face["id"])
    title = face.get("title") or "Untitled role"
    reasons = radar_common.score_reasons(face.get("score_reasons"), face.get("scored_at"))
    quotes = bd.quotes_hold(face)
    # Prepare application works on open roles only, Filtered ones included.
    open_view = view in ("open", "filtered")
    advert, hits = advert_section(face, reasons, quotes, view,
                                  can_prepare=open_view)
    # The row's facts, said the same way, the company a link to its record on
    # the Watchlist, on its own page, where the company is on file; plain
    # text where it is not.
    meta = facts_bits(face)
    cid = face.get("company_id")
    if cid and int(cid) in (data.get("company_ids") or set()):
        meta[0] = (f'<a class="link" id="detail-company" href="/watchlist/{int(cid)}">'
                   f'{meta[0]}</a>')
    tags = spec_tag(face)
    if view == "applied":
        tags += (f'<span class="tag tag-positive">{_use("st-pos")}Applied '
                 f'{esc(_day(face.get("applied_at")))}</span>')
    link = bd.safe_url(face.get("source_url"))
    open_advert = (f'<a class="btn btn-ghost open-advert" href="{esc(link)}" '
                   'target="_blank" rel="noopener noreferrer" '
                   f'data-open="{oid}">{_use("ic-launch", 16)}'
                   f'{esc(open_advert_words(face))}<span class="visually-hidden"> (opens in a new tab)'
                   '</span></a>'
                   if link else "")
    prev_id, next_id = nav_ids(model, nav_view, face)

    def step(target, label, rel, arrow):
        # An arrow, named in words for a screen reader and on hover.
        if target is None:
            return (f'<span class="btn btn-secondary prevnext pn-{rel} is-disabled" role="link" '
                    f'aria-disabled="true" aria-label="{label}" title="{label}">'
                    f'{_use(arrow, 16)}</span>')
        return (f'<a class="btn btn-secondary prevnext pn-{rel}" href="{role_url(target, nav_view, model["loc"])}" '
                f'rel="{rel}" data-step="{rel}" data-id="{target}" aria-label="{label}" '
                f'title="{label}">{_use(arrow, 16)}</a>')

    back = (f'<a class="link back" href="/jobs{view_query(nav_view if view != "retired" else "open", model["loc"])}" '
            'data-back>Back to Jobs</a>')
    lead = pane_lead(face)
    lead_html = f'<p class="lead-line">{esc(lead)}</p>' if lead else ""
    # The header card (owner, 17 Nov): the Jobs chip, the title and its facts,
    # the advert and the arrows at the right, the buttons, then the summary.
    head = (f'<header class="detail-head g-jobs glow-head">{back}<div class="dh-grid">'
            f'<span class="dh-chip">{page_frame.chip("jobs", "jobs")}</span>'
            f'<h2 class="dh-title" id="role-title" tabindex="-1">{esc(title)}</h2>'
            f'<div class="dh-meta"><p class="dh-facts">{page_frame.divided(meta)}</p>'
            f'{add_role_page.edit_link(face) if view in ("open", "filtered", "acknowledged") else ""}{tags}</div>'
            f'<div class="dh-nav">{open_advert}'
            f'{step(prev_id, "Previous job", "prev", "ic-left")}{step(next_id, "Next job", "next", "ic-right")}'
            f'</div></div>{actions_html(face, view)}{lead_html}</header>')
    body = [score_html(face),
            rating_section(face, (data.get("ratings") or {}).get(role_key(face))),
            reasons_section(face, reasons, hits, quotes),
            asks_section(face, view),
            details_section(data, face, view, now)]
    return (f'{head}<div class="role-scroll"><div class="detail-body">'
            f'{"".join(body)}</div>{advert}</div>')


def no_selection_html(view: str, note: str = "") -> str:
    """The role pane with no role in it. Where the list and the pane sit side
    by side the page opens a role itself (owner, 18 Nov), so the pane is empty
    until it does; with no role in the list it says No roles match; or why
    the address named no role."""
    del view
    return (f'<div class="no-selection"><p>{esc(note)}</p></div>' if note
            else '<div class="no-selection"></div>')


# ------------------------------------------------------------------ the page

def role_payload(data: dict, model: dict, item_id: int, view: str) -> dict | None:
    """The role pane as JSON for the page script, or None for no such row."""
    face, where = find_role(data, model, item_id)
    if face is None:
        return None
    # The pane is drawn for the view the role is in, whatever the page shows,
    # so its actions are the ones that role can take.
    shown = where
    key = role_key(face)
    return {"id": int(face["id"]), "key": key,
            "tier": face.get("tier") or "", "view": shown,
            "title": face.get("title") or "Untitled role",
            "unread": bool(face.get("_unread")),
            # Whether the role is a row of the list the page shows: in Not yet
            # rated a role rated already is not.
            "listed": any(role_key(o) == key for o in model["lists"].get(view) or []),
            "url": role_url(face["id"], view, model["loc"]),
            "html": role_inner_html(data, model, face, shown, page_view=view)}


def queue_payload(model: dict, view: str, current_key: str | None,
                  reading_open: bool) -> dict:
    return {"html": queue_inner_html(model, view, current_key, reading_open),
            "stamp": model["stamp"], "new": model["new"],
            # How many open roles are left to rate, for the Show menu.
            "unrated": model["totals"]["unrated"],
            # The open roles, for the count on the Roles tab.
            "roles": sum(tier_totals(model).values())}


def reading_payload(model: dict, current_key: str | None, view: str = "open") -> dict:
    """The Reading rows of the view the page shows: every open one, or in Not
    yet rated the ones with no rating."""
    view = view if view in TIERED_VIEWS else "open"
    faces = model["unrated"]["reading"] if view == "unrated" else model["tiers"]["reading"]
    return {"html": rows_html(faces, view, current_key, model["now"], model["loc"])}


def show_menu_html(model: dict, view: str) -> str:
    totals = model["totals"]
    counts = {"open": model["open_total"] - totals["filtered"] - len(model["unscored"]),
              "unrated": totals["unrated"],
              "acknowledged": totals["acknowledged"],
              "filtered": totals["filtered"],
              "applied": model["applied_open"]}
    items = "".join(
        f'<li><a href="/jobs{view_query(v, model["loc"])}"'
        f'{" aria-current=" + chr(34) + "page" + chr(34) if v == view else ""}>'
        f'{VIEW_WORDS[v]} <span class="chip-count"'
        f'{" data-applied-count" if v == "applied" else ""}'
        f'{" data-unrated-count" if v == "unrated" else ""}>{counts[v]}</span></a></li>'
        for v in VIEWS)
    return ('<div class="show-menu">'
            '<button type="button" class="chip chip-facet'
            f'{" is-selected" if view != "open" else ""}" id="show-btn" '
            'aria-expanded="false" aria-controls="show-list">'
            f'Show: {VIEW_WORDS[view]}'
            + (f' <span class="chip-count" data-applied-count>{counts["applied"]}</span>'
               if view == "applied" else "")
            + f'{_use("ic-down", 16)}</button>'
            f'<ul class="show-list" id="show-list" hidden>{items}</ul></div>')


def chips_html(loc: tuple) -> str:
    """The location chips, each a toggle. Choosing none shows every role."""
    return ('<div class="chips" role="group" aria-label="Location">' + "".join(
        f'<button type="button" class="chip{" is-selected" if key in loc else ""}" '
        f'data-loc="{key}" aria-pressed="{"true" if key in loc else "false"}">{word}</button>'
        for key, word in LOCATIONS) + '</div>')


def render(data: dict, config: dict, db_label: str, selected: int | None = None,
           view: str = "open", reading: bool = False, loc: tuple = (),
           layout: str = "board") -> tuple[int, str]:
    """(status, the whole page). 404 when the address names no row. reading
    draws the Reading rows now rather than when the group is opened. layout is
    for the Applied view, board (the default) or list; a role named in the
    address is always shown in the list, beside its role pane."""
    if view not in VIEWS:
        view = "open"
    loc = parse_loc(",".join(loc)) if loc else ()
    if view == "applied" and selected is None and layout != "list":
        return 200, render_board(data, config, loc)
    import freelance_page as flp
    layout = "list"
    model = build_model(data, loc=loc)
    tabs = flp.tabs_html("roles", sum(tier_totals(model).values()), flp.new_count(data))
    status = 200
    face, where = (find_role(data, model, selected) if selected is not None
                   else (None, None))
    if selected is not None and face is None:
        status = 404
    shown = where
    current_key = role_key(face) if face is not None else None
    queue = queue_inner_html(model, view, current_key, reading)
    if face is not None:
        role_cls = "role role-detail"
        role = role_inner_html(data, model, face, shown, page_view=view)
        label = 'aria-labelledby="role-title"'
        title = f"{face.get('title') or 'Untitled role'}, Jobs, MedTech Radar"
    else:
        role_cls = "role role-empty"
        note = (f"There is no role {int(selected)}. It may have been removed from "
                "the database." if status == 404
                else "" if 'data-id="' in queue else "No roles match.")
        role = no_selection_html(view, note)
        label = 'aria-label="Role"'
        title = "Jobs, MedTech Radar"
    state = {"view": view, "id": int(face["id"]) if face is not None else None,
             "key": current_key, "tier": (face or {}).get("tier") or "",
             "unread": bool((face or {}).get("_unread")),
             "title": (face or {}).get("title") or "",
             "readAfter": READ_AFTER_MS, "stamp": model["stamp"], "loc": list(loc),
             "layout": layout}
    state_json = esc(json.dumps(state))
    page = f"""<!doctype html>
<html lang="en-GB">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)}</title>
<link rel="icon" href="{bd.FAVICON}">
<script>{flp.TABS_HEAD_SCRIPT}</script>
<style>{page_frame.FRAME_CSS}{page_frame.GROUPS_CSS}{page_frame.TITLES_CSS}{JOBS_CSS}{flp.TABS_CSS}{add_role_page.CSS}</style>
</head>
<body>
<div class="app" data-page="jobs" data-tab="roles" data-show="{view}" data-view="{"role" if face is not None else "list"}" data-state="{state_json}">
{SYMBOLS}
{page_frame.appbar_html("jobs", bd.job_verdicts(data), "Jobs")}
<div class="pagehead">
<div class="ph-title">{page_frame.chip("jobs", "jobs")}<h1>Jobs</h1>{tabs}</div>
<div class="ph-tools">
<button type="button" class="btn btn-secondary list-toggle" id="list-toggle" aria-expanded="true" aria-controls="queue">Hide the list</button>
<div class="arrivals" role="status"><button type="button" class="btn btn-secondary" id="arrivals" hidden></button></div>
{chips_html(loc)}
{show_menu_html(model, view)}
{layout_switch(view, loc)}
<button type="button" class="btn btn-ghost undo-last" id="undo-last" disabled>Undo last</button>
{add_role_page.open_button()}
</div>
</div>
<main class="content" id="main">
<section class="queue" id="queue" aria-label="Roles">{queue}</section>
<section class="{role_cls}" id="role" {label}>{role}</section>
</main>
<p class="toast" id="toast" role="status" aria-live="polite"></p>
<template id="no-selection">{no_selection_html(view)}</template>
{add_role_page.dialog_with_data(config)}
</div>
<script>{bd.SCRIPT}{page_frame.FRAME_SCRIPT}{flp.TABS_SCRIPT}{JOBS_SCRIPT}{add_role_page.SCRIPT}</script>
</body>
</html>"""
    return status, page


def layout_switch(view: str, loc: tuple, layout: str = "list") -> str:
    if view != "applied":
        return ""
    import board_page
    return board_page.layout_switch_html(layout, loc)


def render_board(data: dict, config: dict, loc: tuple = ()) -> str:
    """The Applied view as a Board: the same header, the board for the queue
    and the role, and its own script. See board_page.py."""
    import board_page
    import freelance_page as flp
    model = build_model(data, loc=loc)
    bmodel = board_page.board_model(data, loc=loc)
    tabs = flp.tabs_html("roles", sum(tier_totals(model).values()), flp.new_count(data))
    state = {"view": "applied", "layout": "board", "loc": list(loc)}
    state_json = esc(json.dumps(state))
    return f"""<!doctype html>
<html lang="en-GB">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Applications board, Jobs, MedTech Radar</title>
<link rel="icon" href="{bd.FAVICON}">
<style>{page_frame.FRAME_CSS}{page_frame.GROUPS_CSS}{page_frame.TITLES_CSS}{JOBS_CSS}{flp.TABS_CSS}{board_page.BOARD_CSS}{add_role_page.CSS}</style>
</head>
<body>
<div class="app" data-page="jobs" data-tab="roles" data-show="applied" data-layout="board" data-state="{state_json}">
{SYMBOLS}{board_page.SYMBOLS}
{page_frame.appbar_html("jobs", bd.job_verdicts(data), "Jobs")}
<div class="pagehead">
<div class="ph-title">{page_frame.chip("jobs", "jobs")}<h1>Jobs</h1>{tabs}</div>
<div class="ph-tools">
{chips_html(loc)}
{show_menu_html(model, "applied")}
{board_page.layout_switch_html("board", loc)}
<button type="button" class="btn btn-ghost undo-last" id="undo-last" disabled>Undo last</button>
{add_role_page.open_button()}
</div>
</div>
<main class="content content-board" id="main">
<section class="board" id="board" aria-label="Applications board">{board_page.board_inner_html(bmodel)}</section>
</main>
<div class="move-menu" id="move-menu" role="menu" hidden></div>
<p class="toast" id="toast" role="status" aria-live="polite"></p>
{add_role_page.dialog_with_data(config)}
</div>
<script>{bd.SCRIPT}{page_frame.FRAME_SCRIPT}{flp.TABS_SCRIPT}{board_page.BOARD_SCRIPT}{add_role_page.SCRIPT}</script>
</body>
</html>"""


# --------------------------------------------------------------- the styles

# The queue row's own rules, shared with Home, whose role items are this row
# (owner, 17 Nov): ROW_CSS is the row, ROW_NARROW_CSS its narrow queue. Home
# names a container "queue" around each row so the narrow rules reach it.
ROW_CSS = """.row{position:relative;display:grid;grid-template-rows:auto 16px;row-gap:4px;min-height:56px;padding:8px 16px 9px;border-bottom:1px solid var(--border-subtle);background:var(--surface);color:var(--text-1);transition:background-color var(--dur) ease-out}
.row:hover{background:var(--row-hover)}
.row.is-current{background:var(--row-selected)}
.r1,.r2{display:flex;min-width:0}
.r1{align-items:flex-start;gap:8px}
.r-link{display:flex;align-items:baseline;gap:8px;flex:1 1 auto;min-width:0;color:var(--text-1);text-decoration:none}
.r-link::after{content:"";position:absolute;inset:0;z-index:0}
.r-link:focus-visible{outline:none;box-shadow:none}
.r-link:focus-visible::after{outline:2px solid var(--focus);outline-offset:-5px}
.r-link:hover .r-title{text-decoration:underline;text-underline-offset:2px}
/* New: a small purple pill, on Jobs and on Home's role rows alike. */
.r-new{display:inline-flex;align-items:center;flex:none;height:20px;padding:0 8px;border-radius:10px;background:rgba(167,156,240,.18);color:#c9c2f8;font-size:13px;line-height:16px;font-weight:600}
/* The title takes the row's width and a second line before it is cut. */
.r-title{flex:1 1 auto;min-width:0;overflow:hidden;white-space:normal;display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:2;line-clamp:2;overflow-wrap:anywhere;font-weight:500}
.is-unread .r-title{font-weight:600}
.r-cv{flex:none;width:40px;text-align:right;font-weight:500;font-variant-numeric:tabular-nums}
.r2{align-items:center;gap:8px}
/* Positioned, so the screen reader's commas (visually-hidden, absolutely
   placed) are clipped with the line when it is cut, and never widen the page;
   clicks pass through it to the row's link, as they did before it was positioned. */
.r-meta{position:relative;pointer-events:none;flex:0 1 auto;min-width:0;overflow:hidden;white-space:nowrap;text-overflow:ellipsis;font-size:12px;line-height:16px;color:var(--text-3)}
/* A thin rule between two facts, drawn, not typed: the second fact's own
   mark, so none comes before the first or after the last, and the line,
   which never wraps, can only start with its first fact. A border, so it
   keeps a system colour in forced colours. */
.r-bit ~ .r-bit::before{content:"";display:inline-block;width:0;height:12px;margin:0 8px;border-left:1px solid var(--text-3);vertical-align:-1px}
.r2 .tag{margin:-2px 0}
.row-applied{grid-template-rows:auto 16px;row-gap:4px;min-height:56px}
"""

# The row is a title and one line of facts at every width now, so the narrow
# queue needs no rules of its own; Home still includes this, empty.
ROW_NARROW_CSS = ""

JOBS_CSS = """
*,*::before,*::after{box-sizing:border-box}
html{background:var(--surface)}
html body{margin:0;background:var(--surface);color:var(--text-1);font-family:var(--font-sans);font-size:14px;line-height:20px;font-weight:400;letter-spacing:0;-webkit-font-smoothing:antialiased}
h1,h2,h3,h4,p,ul,ol,dl,dd{margin:0}
ul,ol{list-style:none;padding:0}
button,input{font:inherit;color:inherit;letter-spacing:0}
a{color:inherit}
.mono{font-family:var(--font-mono);white-space:nowrap}
.seg-nowrap{white-space:nowrap}
.app{display:grid;grid-template-rows:var(--bar-h) auto minmax(0,1fr);height:100vh;height:100dvh;overflow:hidden;background:var(--surface)}
.btn{display:inline-flex;align-items:center;justify-content:center;gap:8px;height:32px;padding:0 12px;border:1px solid transparent;border-radius:var(--radius-2);font-size:14px;line-height:20px;font-weight:500;white-space:nowrap;text-decoration:none;cursor:pointer;transition:background-color var(--dur) ease-out,color var(--dur) ease-out,border-color var(--dur) ease-out}
.btn-primary{background:var(--accent);border-color:var(--accent);color:var(--on-accent)}
.btn-primary:hover{background:var(--accent-hover);border-color:var(--accent-hover)}
.btn-secondary{background:var(--surface);border-color:var(--border-strong);color:var(--text-1)}
.btn-secondary:hover{background:var(--row-hover)}
.btn-ghost{background:transparent;color:var(--text-2)}
.btn-ghost:hover{color:var(--text-1);text-decoration:underline;text-underline-offset:2px}
.btn.is-disabled,.btn:disabled{color:var(--text-3);border-color:var(--border-subtle);cursor:default;text-decoration:none}
.btn[aria-busy="true"]{cursor:progress}
.prevnext{width:32px;padding:0}
.link{color:var(--accent);text-decoration:underline;text-decoration-thickness:1px;text-underline-offset:2px;transition:color var(--dur) ease-out}
.link:hover{color:var(--accent-hover);text-decoration-thickness:2px}
.with-icon{display:inline-flex;align-items:center;gap:8px}
.chip{display:inline-flex;align-items:center;gap:4px;height:32px;padding:0 12px;border:1px solid var(--border-strong);border-radius:var(--radius-2);background:transparent;color:var(--text-2);font-size:13px;line-height:16px;font-weight:600;white-space:nowrap;cursor:pointer}
.chip:hover{color:var(--text-1)}
.chip-count{color:var(--text-3);font-weight:400;font-variant-numeric:tabular-nums}
.chip.is-selected{background:var(--accent-tint);border-color:var(--accent);color:var(--accent)}
.chip-facet{padding-right:8px}
.chips{display:flex;flex-wrap:wrap;gap:8px}
.chip.is-selected:hover{color:var(--accent-hover)}
.tag{display:inline-flex;align-items:center;gap:4px;flex:none;height:20px;padding:0 8px;border-radius:var(--radius-2);font-size:13px;line-height:16px;font-weight:600;white-space:nowrap}
.tag-neutral{background:var(--neutral-tint);color:var(--neutral)}
.tag-caution{background:var(--caution-tint);color:var(--caution)}
.tag-positive{background:var(--positive-tint);color:var(--positive)}
.is-pos{color:var(--positive)}
.is-neg{color:var(--negative)}
.is-neu{color:var(--neutral)}
/* Jobs' head and list keep their ground the full width; their contents sit
   in the shared content box (page_frame's --frame-max and --frame-pad). The
   rows carry 16px of their own, so the list's text meets the same edge. */
.pagehead{display:flex;flex-wrap:wrap;align-items:center;gap:8px 24px;min-height:56px;padding:12px max(var(--frame-pad),calc((100% - var(--frame-max)) / 2 + var(--frame-pad)));background:var(--canvas);border-bottom:1px solid var(--border-subtle)}
.ph-title{display:flex;flex-wrap:wrap;align-items:center;gap:0 12px;min-width:0}
.ph-title h1{font-size:20px;line-height:28px;font-weight:600}
.ph-tools{display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin-left:auto}
.arrivals:has(#arrivals[hidden]){display:none}
.show-menu{position:relative}
.show-list{position:absolute;right:0;top:36px;z-index:12;min-width:220px;padding:4px 0;background:var(--surface);border:1px solid var(--border-strong);border-radius:var(--radius-4);box-shadow:var(--shadow-overlay)}
.show-list a{display:flex;justify-content:space-between;gap:16px;padding:8px 12px;color:var(--text-1);text-decoration:none}
.show-list a:hover{background:var(--row-hover)}
.show-list a[aria-current="page"]{font-weight:600;background:var(--accent-tint)}
.undo-last{margin-left:4px}
.content{display:grid;grid-template-columns:minmax(0,1fr);min-width:0;min-height:0;padding-inline:max(0px,calc((100% - var(--frame-max)) / 2 + var(--frame-pad) - 16px));background:var(--surface)}
.queue,.role{min-width:0;min-height:0;overflow:auto;overscroll-behavior:contain;background:var(--surface)}
.queue{container:queue / inline-size;scroll-padding-top:48px}
/* Jobs 2 (owner, 17 Nov): the list and the role sit on the page's ground,
   each tier a card on it, 12px apart; the board keeps its own ground. */
.app:not([data-layout="board"]) .content{background:var(--canvas)}
.queue{display:flex;flex-direction:column;gap:12px;padding:16px;background:var(--canvas)}
.queue .link,.queue .fold,.role .link,.role .evidence,.role .btn{scroll-margin-block:8px}
.empty-note{padding:12px 16px;color:var(--text-2)}
/* A tier is a card: the site's ground and border, 14px corners, and for Top
   prospects and One question away a purple glow from its top left. Its band
   sits at the top, pinned while its rows scroll under it, and carries the
   same glow over an opaque ground, so the band reads the same at rest and
   with rows passing under it. A folded tier is its band alone. */
.group{flex:none;min-width:0;border:1px solid var(--border-subtle);border-radius:14px;background-color:var(--surface);background-image:var(--tier-glow,none);overflow:clip}
.group[data-tier="top"]{--tier-glow:radial-gradient(130% 240px at 0% 0%,rgb(var(--group-jobs-rgb) / .28) 0%,rgb(var(--group-jobs-rgb) / .10) 45%,rgb(var(--group-jobs-rgb) / 0) 100%)}
.group[data-tier="question"]{--tier-glow:radial-gradient(130% 200px at 0% 0%,rgb(var(--group-jobs-rgb) / .15) 0%,rgb(var(--group-jobs-rgb) / .05) 45%,rgb(var(--group-jobs-rgb) / 0) 100%)}
.group-head{position:sticky;top:0;z-index:2;display:flex;align-items:center;gap:8px;height:48px;padding:0 16px;background-color:var(--surface);background-image:var(--tier-glow,none);border-bottom:1px solid var(--row-line)}
.group:has(> .group-rows[hidden]):not(:has(> .group-means:not([hidden]))) .group-head{border-bottom-color:transparent}
.group-title{display:flex;align-items:center;gap:12px;min-width:0;font-size:14px;line-height:20px;font-weight:400;white-space:nowrap}
.group-count{font-size:14px;line-height:20px;color:var(--text-2);font-variant-numeric:tabular-nums}
.group-new{font-size:14px;line-height:20px;color:var(--text-2)}
.group-new:empty{display:none}
.group-new::before{content:"";display:inline-block;width:0;height:12px;margin:0 12px 0 0;border-left:1px solid var(--text-3);vertical-align:-1px}
.group-means{padding:8px 16px;max-width:72ch;color:var(--text-2);border-bottom:1px solid var(--row-line)}
/* Rows on the card: a hairline between them, the open role in a purple wash
   and nothing else. */
:root{--row-line:rgba(232,237,240,.08)}
.group .row{padding-inline:16px;grid-template-rows:auto 20px;background:transparent;border-bottom:1px solid var(--row-line)}
.group .row:last-child{border-bottom:0}
.group .row:hover{background:rgba(232,237,240,.04)}
.group .row.is-current{background:rgba(167,156,240,.16)}
.group .r-meta{font-size:13px;line-height:20px;color:var(--text-2)}
.group .empty-note{padding:12px 16px}
.fold{display:inline-flex;align-items:center;justify-content:center;flex:none;width:32px;height:32px;margin:0 -8px 0 auto;border:0;border-radius:var(--radius-2);background:transparent;color:var(--text-2);cursor:pointer}
.fold:hover{background:var(--row-hover);color:var(--text-1)}
.fold svg{transition:transform var(--dur) ease-out}
.fold[aria-expanded="true"] svg{transform:rotate(90deg)}
""" + ROW_CSS + tiers.PILL_CSS + """
.view-link{display:flex;align-items:center;min-height:40px;padding:0 4px;font-weight:600}
.view-link .group-count{margin-left:4px}
.filtered{padding:4px;font-size:13px;line-height:20px;color:var(--text-2)}
/* Jobs 2 (owner, 17 Nov): the role pane is a stack of cards on the page's
   ground, 24px apart, each section's title outside its card in Home's
   pattern. The header card glows purple from its top left. */
.role{background:var(--canvas)}
:root{--pcard-pad:20px}
.detail-head{container:dhead / inline-size;margin:16px 16px 0;padding:16px var(--pcard-pad);border:1px solid var(--border-subtle);border-radius:14px;background-color:var(--surface)}
.back{display:none}
.dh-grid{display:grid;grid-template-columns:auto minmax(0,1fr) auto;grid-template-areas:"chip title nav" ". meta meta";column-gap:14px}
.dh-chip{grid-area:chip;align-self:start;padding-top:2px}
.dh-title{grid-area:title;align-self:center;font-size:24px;line-height:32px;font-weight:600;text-wrap:balance}
.dh-title:focus{outline:none}
.dh-nav{grid-area:nav;display:flex;align-items:center;gap:8px;align-self:start}
.dh-meta{grid-area:meta;display:flex;flex-wrap:wrap;align-items:center;gap:4px 8px;min-height:20px;margin-top:4px}
/* The row's facts beneath the title, set apart by the shared divider
   (page_frame, .dv). They may wrap here, and no line starts or ends on one. */
.dh-facts{--dv-space:8px;--dv-h:14px;flex:0 1 auto;min-width:0;font-size:14px;line-height:20px;color:var(--text-2)}
.actions{display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin-top:16px}
/* Prepare application in solid teal, the Applications colour; the rest outlined. */
.actions .btn-primary{background:var(--group-apps);border-color:var(--group-apps);color:var(--on-accent)}
.applied-note{flex:1 1 32ch;min-width:0;max-width:80ch;margin-left:4px;color:var(--text-2);text-wrap:pretty}
.lead-line{max-width:80ch;margin-top:16px;font-size:15px;line-height:24px;color:var(--text-1);text-wrap:pretty}
@container dhead (max-width:759.98px){
  .dh-grid{grid-template-columns:auto minmax(0,1fr);grid-template-areas:"chip title" "meta meta" "nav nav"}
  .dh-nav{margin-top:8px;flex-wrap:wrap}
  .dh-nav .open-advert{margin:0 auto 0 -12px}
}
@container dhead (max-width:679.98px){
  .actions-open{display:grid;grid-template-columns:repeat(4,max-content)}
  .actions-open .btn-primary{grid-column:1 / -1;justify-self:start}
}
.detail-body{display:flex;flex-direction:column;gap:24px;padding:24px 16px}
.psec{min-width:0}
.pcard{container:pcard / inline-size;min-width:0;padding:var(--pcard-pad);border:1px solid var(--border-subtle);border-radius:14px;background-color:var(--surface)}
.pbare{container:pcard / inline-size;min-width:0}
.psec .sec-head .tier-pill{margin-left:2px}
.tier-reason{margin-bottom:12px;color:var(--text-2)}
/* The four gates as tiles: one row, two by two under 900px of card, one a row
   on a phone. A gate not stated or failing glows in its status's colour, as
   Home's tiles do; its words stay, so status is never colour alone. */
.gate-tiles{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px}
@container pcard (max-width:899.98px){.gate-tiles{grid-template-columns:repeat(2,minmax(0,1fr))}}
@container pcard (max-width:479.98px){.gate-tiles{grid-template-columns:minmax(0,1fr)}}
.gate{--st:232 237 240;display:grid;grid-template-columns:auto minmax(0,1fr);grid-template-areas:"chip name" "chip status" "note note";column-gap:12px;align-content:start;min-width:0;padding:14px;border:1px solid var(--border-subtle);border-radius:12px;background-color:var(--surface)}
.gate.is-pos{--st:116 211 155}
.gate.is-cau{--st:240 196 106}
.gate.is-neg{--st:255 155 143}
.gate-glow{background-image:radial-gradient(150% 170% at 0% 0%,rgb(var(--st) / .28) 0%,rgb(var(--st) / .10) 45%,rgb(var(--st) / 0) 100%)}
.gate-chip{grid-area:chip;display:inline-flex;align-items:center;justify-content:center;width:28px;height:28px;border-radius:8px;background:rgb(var(--st) / .16)}
.gate-chip.is-neu{color:var(--text-2)}
.gate-chip svg{display:block}
.gate-name{grid-area:name;font-size:15px;line-height:20px;font-weight:600;color:var(--text-1)}
.gate-status{grid-area:status;display:inline-flex;align-items:center;flex-wrap:wrap;font-size:14px;line-height:20px;font-weight:500}
.gate-status.is-neu{color:var(--text-2)}
.gate-status{--dv-space:8px}
.gate-status .dv-i:first-child{display:inline-flex;align-items:center}
.gate-figure{color:var(--text-1);font-variant-numeric:tabular-nums}
.is-cau{color:var(--caution)}
.gate-note{grid-area:note;margin-top:10px;font-size:14px;line-height:20px;color:var(--text-2);text-wrap:pretty}
@media (forced-colors:active){.gate-chip{border:1px solid CanvasText}}
.basis{margin-top:12px;font-size:13px;line-height:20px;color:var(--text-2)}
.reasons{display:flex;flex-direction:column;gap:12px}
.reasons li{display:flex;flex-direction:column;align-items:flex-start;gap:2px;max-width:80ch}
.evidence,.evidence-text{font-size:13px;line-height:20px;color:var(--text-2)}
.evidence{text-decoration:underline;text-decoration-color:var(--accent);text-decoration-thickness:1px;text-underline-offset:2px}
.evidence:hover{text-decoration-thickness:2px}
.facts{display:grid;grid-template-columns:160px minmax(0,1fr);gap:8px 16px;align-items:baseline}
.facts dt{font-size:14px;line-height:20px;font-weight:600;color:var(--text-2)}
.facts dd{max-width:80ch}
.advert{position:relative;padding:0 16px 24px;background:var(--canvas)}
.advert:focus{outline:none}
.advert-read{font-size:13px;line-height:20px;color:var(--text-2)}
/* The advert's lines run to about 80 characters. A heading opens each of
   its sections, with clear space above it; lists and paragraphs keep 12px. */
.advert-text{max-width:66ch;font-size:15px;line-height:24px;text-wrap:pretty}
.advert-text p,.advert-text ul,.advert-text ol{margin-bottom:12px}
.advert-text ul{padding-left:20px;list-style:disc}
.advert-text ol{padding-left:28px;list-style:decimal}
.advert-text li{margin-bottom:4px;padding-left:2px}
.advert-text li::marker{color:var(--text-3)}
.adv-h{margin:28px 0 8px;font-size:15px;line-height:24px;font-weight:600;color:var(--text-1)}
.advert-text > .adv-h:first-child{margin-top:0}
.advert-rest{margin-top:28px;padding-top:16px;border-top:1px solid var(--border-subtle)}
.advert-rest > summary{display:inline-flex;align-items:center;gap:8px;min-height:32px;color:var(--text-2);font-weight:600;cursor:pointer;list-style:none}
.advert-rest > summary::-webkit-details-marker{display:none}
.advert-rest > summary::before{content:"";width:6px;height:6px;margin:0 2px;border-right:1.5px solid currentColor;border-bottom:1.5px solid currentColor;transform:rotate(-45deg);transition:transform var(--dur) ease-out}
.advert-rest[open] > summary::before{transform:rotate(45deg)}
.advert-rest > summary:hover{color:var(--text-1)}
.advert-rest[open] > summary{margin-bottom:12px}
.advert-rest > .adv-h:first-of-type{margin-top:12px}
mark{background:transparent;color:inherit;text-decoration:underline;text-decoration-color:var(--accent);text-decoration-thickness:1px;text-underline-offset:3px}
mark:target{background:var(--accent-tint);text-decoration-thickness:2px}
.advert-unread{display:flex;flex-wrap:wrap;align-items:center;gap:8px 12px}
.advert-unread p{color:var(--text-2)}
/* Your rating (owner's brief, 30 Nov): two buttons, each with its thumb in the
   page's purple, and the form the chosen one opens. The fields, the pills and
   Save are Add a role's (add_role_page.CSS), the facts are Details'. The text
   box is that field at a few lines' height, named through its form so the
   rule holds whichever sheet comes last. */
.rate-choice{display:flex;flex-wrap:wrap;gap:8px}
.rate-choice .btn svg,.rate-verdict svg{flex:none;color:var(--group-jobs)}
.rate-choice .btn[aria-expanded="true"]{border-color:var(--group-jobs);background:rgb(var(--group-jobs-rgb) / .16)}
.rate-form{display:flex;flex-direction:column;gap:16px;margin-top:16px}
.rate-form[hidden],.rate-edit[hidden]{display:none}
.rate-form .rate-note{height:auto;min-height:80px;padding:8px 12px;resize:vertical;font:400 14px/20px var(--font-sans)}
.rate-acts{display:flex}
.rate-saved{display:flex;flex-direction:column;align-items:flex-start;gap:12px}
.rate-saved .facts{align-self:stretch}
.rate-verdict{display:flex;align-items:center;gap:8px;font-weight:600}
.rate-when{font-weight:400;color:var(--text-2)}
.rate-words{white-space:pre-wrap;overflow-wrap:anywhere}
.rate-saved + .rate-edit{margin-top:16px;padding-top:16px;border-top:1px solid var(--border-subtle)}
@media (pointer:coarse){.rate-form .rate-note{font-size:16px;line-height:24px}}
.no-selection{padding:12px 16px 24px}
.no-selection > p{max-width:72ch;color:var(--text-2)}
.toast{position:fixed;left:50%;bottom:16px;z-index:30;transform:translateX(-50%);display:flex;align-items:center;gap:12px;max-width:min(560px,calc(100vw - 32px));padding:8px 8px 8px 16px;background:var(--surface-sunken);border:1px solid var(--border-strong);border-radius:var(--radius-4);box-shadow:var(--shadow-overlay)}
.toast:empty{display:none}
.toast.is-bad{border-color:var(--negative)}
.toast.is-bad::before{content:"!";display:inline-flex;align-items:center;justify-content:center;width:16px;height:16px;border-radius:50%;background:var(--negative);color:var(--on-accent);font-weight:700;font-size:12px}
@media (max-width:1799.98px){.ph-tools{flex-basis:100%;margin-left:0}}
""" + ROW_NARROW_CSS + """@media (min-width:1024px){
  .content{grid-template-columns:400px minmax(0,1fr)}
  .queue{border-right:1px solid var(--border-subtle)}
}
@media (min-width:768px) and (max-width:1799.98px){
  .role-detail{display:grid;grid-template-rows:auto minmax(0,1fr);overflow:clip}
  .role-scroll{min-width:0;min-height:0;overflow:auto;overscroll-behavior:contain;scroll-padding-block:8px}
}
@media (max-height:499px) and (min-width:768px) and (max-width:1799.98px){
  .role-detail{display:block;overflow:auto}
  .role-scroll{overflow:visible}
}
@media (min-width:1280px){.content{grid-template-columns:440px minmax(0,1fr)}}
/* Hide the list: the role pane takes the full width. */
@media (min-width:1024px){.app.list-off .content{grid-template-columns:minmax(0,1fr)}.app.list-off .queue{display:none}}
@media (min-width:1800px){
  /* The shared box is a little narrower than the window (its 32px edge and
     the scroll bar's room), so where the three columns come up short the
     advert, the widest text column, gives up the difference; its lines stay
     66 characters. */
  .content{grid-template-columns:clamp(440px,24vw,640px) minmax(min(640px,100vw - 760px - clamp(440px,24vw,640px)),1fr) min(760px,100% - clamp(440px,24vw,640px) - min(640px,100vw - 760px - clamp(440px,24vw,640px)));grid-template-rows:auto minmax(0,1fr)}
  .queue{grid-column:1;grid-row:1 / span 2}
  .role,.role-scroll{display:contents}
  .detail-head{grid-column:2;grid-row:1;position:relative}
  .detail-body{grid-column:2;grid-row:2;min-height:0;overflow:auto;overscroll-behavior:contain;scroll-padding-block:8px}
  /* The Advert's title and card are the third column; the title stays at the
     top of the column while the advert scrolls. */
  .advert{grid-column:3;grid-row:1 / span 2;min-height:0;overflow:auto;overscroll-behavior:contain;scroll-padding-top:56px;scroll-padding-bottom:8px;padding-top:0}
  .advert-head{position:sticky;top:0;z-index:2;margin:0 -16px 12px;padding:16px 16px 12px;background:var(--canvas)}
  .no-selection{grid-column:2 / span 2;grid-row:1 / span 2;overflow:auto}
  .app.list-off .content{grid-template-columns:0 minmax(0,1fr) 760px}
}
@media (max-width:1023.98px){
  .list-toggle{display:none}
  .app[data-view="role"] .queue{display:none}
  .app[data-view="role"] .pagehead{display:none}
  .app[data-view="list"] .role{display:none}
  .back{display:inline-flex;align-items:center;min-height:44px;margin-bottom:8px}
  /* The header card is 12px and 16px in here, so Previous and Next sit on
     Back to Jobs' line. */
  .detail-head{padding:12px 16px}
  /* Previous and Next stay, on Back to Jobs' line at the right, 44px square:
     the header is their positioning box, so the markup and its order are the
     desktop's. One with nowhere to go shows disabled. The header, sticky
     or relative, is positioned at every width. */
  .dh-nav .prevnext{position:absolute;top:12px;width:44px;height:44px}
  .dh-nav .pn-prev{right:68px}
  .dh-nav .pn-next{right:16px}
}
@media (max-width:767.98px){
  :root{--pcard-pad:16px}
  html{scroll-padding-top:44px}
  .app{grid-template-rows:var(--bar-h) auto auto;height:auto;min-height:100vh;overflow:visible}
  .queue,.role{overflow:visible;min-height:auto}
  .detail-head{position:relative}
  .undo-last{margin-left:0;padding-inline:0}
  .ph-title h1{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);clip-path:inset(50%);white-space:nowrap}
  .ph-title .gchip{display:none}
  .btn,.chip{height:44px}
  .fold{width:44px;height:44px;margin-right:-12px}
  .view-link,.back{min-height:44px}
  .actions{display:grid;grid-template-columns:repeat(2,minmax(0,1fr))}
  .actions .btn-primary,.applied-note{grid-column:1 / -1;justify-self:stretch}
  .applied-note{margin-left:0}
  .facts{grid-template-columns:112px minmax(0,1fr)}
  .with-icon{display:inline-flex;align-items:center;min-height:44px}
  .evidence{position:relative;display:inline-block;padding:12px 0}
  /* Every target 44px on a phone: the pane's links and the filtered line's,
     the advert's fold, and the tier pill, whose hit area grows past its look. */
  .role .link,.filtered .link{display:inline-flex;align-items:center;min-height:44px}
  .advert-rest > summary{min-height:44px}
  .group-title button.tier-pill{position:relative}
  .group-title button.tier-pill::after{content:"";position:absolute;inset:-10px -4px}
  .show-list{left:0;right:auto}
  .chips{display:contents}
}
@media (pointer:coarse){
  .btn,.chip{height:44px}
  .fold{width:44px;height:44px}
  .queue{scroll-padding-top:48px}
}
@media (max-width:767.98px),(pointer:coarse){.fold:focus-visible{outline-offset:-4px;box-shadow:none}}
@media (max-height:499px){.group-head,.advert-head{position:static}.detail-head{position:relative}}
@media (forced-colors:active){.row.is-current{outline:2px solid Highlight;outline-offset:-2px}.tag{border:1px solid CanvasText}}
"""


# --------------------------------------------------------------- the script

JOBS_SCRIPT = """
(function () {
  var app = document.querySelector('.app[data-page="jobs"]');
  if (!app) return;
  var state = JSON.parse(app.dataset.state);
  var view = state.view;
  // The views that list the open roles under their tiers.
  var tiered = view === 'open' || view === 'unrated';
  var loc = state.loc || [];
  var LOCS = ['local', 'uk', 'europe', 'elsewhere', 'remote'];
  var qs = '', amp = '';
  // The view and the location chips travel in every address the page makes,
  // so a reload, a role's link and the back button keep both.
  function setQuery() {
    var params = [];
    if (view !== 'open') params.push('show=' + view);
    if (loc.length) params.push('loc=' + loc.join(','));
    if (view === 'applied') params.push('layout=list');
    qs = params.length ? '?' + params.join('&') : '';
    amp = params.length ? '&' + params.join('&') : '';
  }
  setQuery();
  var queue = document.getElementById('queue');
  var role = document.getElementById('role');
  var toast = document.getElementById('toast');
  var undoBtn = document.getElementById('undo-last');
  var arrivals = document.getElementById('arrivals');
  var current = state.id ? { id: state.id, key: state.key, tier: state.tier,
                             unread: state.unread, title: state.title } : null;
  var stamp = state.stamp;
  var seq = 0, readTimer = null, listScroll = 0;
  var INVERSE = { ack: 'unack', dismiss: 'undismiss', close: 'unclose', apply: 'unapply', unack: 'ack' };
  var DONE = { ack: 'Acknowledged', dismiss: 'Dismissed', close: 'Closed', apply: 'Marked applied',
               unack: 'Back in the open roles', undismiss: 'Dismiss undone', unclose: 'Close undone',
               unapply: 'Application undone', move: 'Moved' };
  var narrow = window.matchMedia('(max-width: 1023.98px)');
  // The last role viewed, for this browser tab only (owner, 18 Nov).
  var LAST = 'radar-jobs-last';

  function json(url) {
    return fetch(url, { headers: { 'Accept': 'application/json' } }).then(function (r) {
      if (!r.ok) throw new Error('HTTP ' + r.status);
      return r.json();
    });
  }
  function post(kind, id) {
    var body = { id: id };
    // Dismiss and Mark applied say what the pane showed, so the entry each
    // leaves beside the role is of the placing that was on screen.
    if (kind === 'dismiss' || kind === 'apply') {
      var shownBox = role.querySelector('.rate-box');
      if (shownBox && Number(shownBox.dataset.id) === id) body.shown = shownBox.dataset.shown;
    }
    return fetch('/' + kind, { method: 'POST', headers: { 'Content-Type': 'application/json' },
                               body: JSON.stringify(body), keepalive: kind === 'read' })
      .then(function (r) { return r.json().catch(function () {
        return { ok: false, note: 'No usable answer came back, so that may not have saved. Reload to check.' };
      }); });
  }
  function say(text, bad, undo) {
    toast.textContent = '';
    toast.classList.toggle('is-bad', !!bad);
    var span = document.createElement('span');
    span.textContent = text;
    toast.appendChild(span);
    if (undo) {
      var b = document.createElement('button');
      b.type = 'button';
      b.className = 'btn btn-secondary';
      b.textContent = 'Undo';
      b.addEventListener('click', undoLast);
      toast.appendChild(b);
    }
  }

  // ---- the undo stack, kept for the tab so a reload keeps it
  function stack() {
    try { return JSON.parse(sessionStorage.getItem('radar-jobs-undo') || '[]'); } catch (e) { return []; }
  }
  function setStack(s) {
    try { sessionStorage.setItem('radar-jobs-undo', JSON.stringify(s.slice(-20))); } catch (e) {}
    undoBtn.disabled = !s.length;
    undoBtn.textContent = s.length ? 'Undo last' : 'Undo last';
    undoBtn.setAttribute('aria-label', s.length ? 'Undo last: ' + DONE[s[s.length - 1].kind]
                         + ', ' + s[s.length - 1].title : 'Undo last, nothing to undo');
  }
  setStack(stack());

  // ---- the queue
  function rowFor(key) {
    var rows = queue.querySelectorAll('.row');
    for (var i = 0; i < rows.length; i++) if (rows[i].dataset.key === key) return rows[i];
    return null;
  }
  function markCurrent(key, focus) {
    queue.querySelectorAll('.row').forEach(function (row) {
      var on = !!key && row.dataset.key === key;
      row.classList.toggle('is-current', on);
      var link = row.querySelector('.r-link');
      if (link) { if (on) link.setAttribute('aria-current', 'true'); else link.removeAttribute('aria-current'); }
      if (on) {
        if (focus && link) link.focus({ preventScroll: true });
        if (!narrow.matches) row.scrollIntoView({ block: 'nearest' });
      }
    });
  }
  // ---- the tiers fold, and this browser remembers each one's choice
  var FOLD_KEY = { top: 'radar-jobs-fold-top', question: 'radar-jobs-fold-question',
                   reading: 'radar-reading-open' };
  function foldRows(tier) { return document.getElementById('group-' + tier + '-rows'); }
  function readingRows() { return foldRows('reading'); }
  function setReading(open) { return setFold('reading', open); }
  function setFold(tier, open, remember) {
    var rows = foldRows(tier);
    if (!rows) return Promise.resolve();
    var btn = queue.querySelector('[data-fold="' + tier + '"]');
    if (remember !== false && FOLD_KEY[tier]) {
      try { localStorage.setItem(FOLD_KEY[tier], open ? '1' : '0'); } catch (e) {}
    }
    if (btn) btn.setAttribute('aria-expanded', String(open));
    if (!open) { rows.hidden = true; return Promise.resolve(); }
    var load = Promise.resolve();
    if (rows.dataset.lazy === '1') {
      load = json('/jobs?part=reading' + amp + (current ? '&current=' + current.id : '')).then(function (j) {
        rows.innerHTML = j.html;
        rows.dataset.lazy = '0';
      });
    }
    return load.then(function () {
      rows.hidden = false;
      if (current) markCurrent(current.key, false);
    });
  }
  // The page draws Top prospects and One question away open and Reading
  // closed. A choice this browser remembers wins, except that the tier
  // holding the open role is never closed under it.
  function applyFolds() {
    Object.keys(FOLD_KEY).forEach(function (tier) {
      var rows = foldRows(tier);
      if (!rows) return;
      var saved = null;
      try { saved = localStorage.getItem(FOLD_KEY[tier]); } catch (e) {}
      if (saved === null) return;
      var open = saved === '1';
      if (!open && current && current.tier === tier && tiered) return;
      if (open === rows.hidden) setFold(tier, open, false);
    });
  }
  function refreshQueue() {
    var top = queue.scrollTop;
    var open = !!readingRows() && !readingRows().hidden;
    return json('/jobs?part=queue' + amp + '&reading=' + (open ? 1 : 0)
                + (current ? '&current=' + current.id : '')).then(function (j) {
      queue.innerHTML = j.html;
      applyFolds();
      queue.scrollTop = top;
      var left = document.querySelector('[data-unrated-count]');
      if (left && typeof j.unrated === 'number') left.textContent = j.unrated;
      var tab = document.querySelector('[data-tab-count="roles"]');
      if (tab && typeof j.roles === 'number') tab.textContent = j.roles;
      stamp = j.stamp;
      arrivals.hidden = true;
      if (current) markCurrent(current.key, false);
    });
  }

  // ---- a role opened counts as read after a moment on screen
  function clearNew(info) {
    var row = rowFor(info.key);
    // A band counts its own rows. A role that has left Not yet rated has no
    // row there, and a row drawn again as read was counted off by the server.
    if (!row && view === 'unrated') return;
    if (row && !row.classList.contains('is-unread')) return;
    if (row) {
      row.classList.remove('is-unread');
      var n = row.querySelector('.r-new');
      if (n) n.remove();
    }
    var group = queue.querySelector('.group[data-tier="' + (tiered ? info.tier : view) + '"] .group-new');
    if (group) {
      var left = Math.max(0, Number(group.dataset.new || 0) - 1);
      group.dataset.new = left;
      group.textContent = left ? left + ' new' : '';
    }
  }
  function markRead(info) {
    if (!info || !info.unread || info.reading) return Promise.resolve();
    info.reading = true;
    return post('read', info.id).then(function (j) {
      info.reading = false;
      if (j && j.ok) { info.unread = false; clearNew(info); }
    }, function () { info.reading = false; });
  }
  function startRead(info) {
    clearTimeout(readTimer);
    if (!info || !info.unread) return;
    readTimer = setTimeout(function () {
      if (current && current.id === info.id) markRead(info);
    }, state.readAfter);
  }

  // ---- the role pane
  function showRole(j, opts) {
    role.className = 'role role-detail';
    role.removeAttribute('aria-label');
    role.setAttribute('aria-labelledby', 'role-title');
    role.innerHTML = j.html;
    role.scrollTop = 0;
    var body = role.querySelector('.role-scroll');
    if (body) body.scrollTop = 0;
    var detail = role.querySelector('.detail-body');
    if (detail) detail.scrollTop = 0;
    var adv = role.querySelector('.advert');
    if (adv) adv.scrollTop = 0;
    current = { id: j.id, key: j.key, tier: j.tier, unread: j.unread, title: j.title };
    try { sessionStorage.setItem(LAST, String(j.id)); } catch (e) {}
    if (narrow.matches && app.dataset.view !== 'role') listScroll = window.scrollY;
    app.dataset.view = 'role';
    document.title = j.title + ', Jobs, MedTech Radar';
    var row = rowFor(j.key);
    // A Reading role opens its group to show its row. In Not yet rated only a
    // role still in the list has one.
    var ready = (!row && j.tier === 'reading' && (view === 'open' || (view === 'unrated' && j.listed)))
      ? setReading(true) : Promise.resolve();
    ready.then(function () { markCurrent(j.key, !!opts.focusRow && !narrow.matches); });
    if (narrow.matches) {
      // One screen at a time: the role replaces the list, so focus goes to
      // its heading, whatever opened it.
      window.scrollTo(0, 0);
      var h = document.getElementById('role-title');
      if (h) h.focus({ preventScroll: true });
    }
    startRead(current);
  }
  function select(id, opts) {
    opts = opts || {};
    var mine = ++seq;
    return json('/jobs/' + id + '?part=role' + amp).then(function (j) {
      if (mine !== seq) return;
      showRole(j, opts);
      // A role the page opened itself takes the address's place, so Back
      // leaves Jobs in one press.
      if (opts.replace) history.replaceState({ id: j.id }, '', j.url);
      else if (opts.push !== false) history.pushState({ id: j.id }, '', j.url);
    }).catch(function () {
      if (mine === seq) location.href = '/jobs/' + id + qs;
    });
  }
  function showList(push) {
    seq++;
    clearTimeout(readTimer);
    var tpl = document.getElementById('no-selection');
    role.className = 'role role-empty';
    role.removeAttribute('aria-labelledby');
    role.setAttribute('aria-label', 'Role');
    role.innerHTML = tpl.innerHTML;
    var was = current;
    current = null;
    app.dataset.view = 'list';
    document.title = 'Jobs, MedTech Radar';
    if (push) history.pushState({}, '', '/jobs' + qs);
    markCurrent(null);
    if (narrow.matches) {
      window.scrollTo(0, listScroll);
      var row = was ? rowFor(was.key) : null;
      // A role rated in Not yet rated has no row to go back to.
      var link = row ? row.querySelector('.r-link') : queue.querySelector('.r-link');
      if (link) link.focus({ preventScroll: true });
    } else {
      autoOpen();
    }
  }
  // ---- a role opens by itself where the list and the pane sit side by side
  // (owner, 18 Nov): the first role of a group the address names
  // (#group-question from a Home tile), else the last role viewed in this
  // tab while it is still in the list, else the list's first role. On a
  // phone nothing opens by itself.
  function listRows(scope) {
    return Array.prototype.slice.call((scope || queue).querySelectorAll('.row[data-id]'));
  }
  function firstShown(scope) {
    var rows = listRows(scope).filter(function (r) { return !r.closest('[hidden]'); });
    return rows.length ? Number(rows[0].dataset.id) : null;
  }
  function noRoles() {
    role.className = 'role role-empty';
    role.removeAttribute('aria-labelledby');
    role.setAttribute('aria-label', 'Role');
    role.innerHTML = '<div class="no-selection"><p>No roles match.</p></div>';
  }
  function autoOpen() {
    if (narrow.matches || current) return Promise.resolve();
    var m = (location.hash || '').match(/^#group-([a-z]+)$/);
    var group = m ? queue.querySelector('section.group[data-tier="' + m[1] + '"]') : null;
    var ready = group && m[1] === 'reading' ? setReading(true) : Promise.resolve();
    return ready.then(function () {
      var id = group ? firstShown(group) : null;
      if (id === null && !group) {
        var last = null;
        try { last = Number(sessionStorage.getItem(LAST)) || null; } catch (e) {}
        if (last && listRows().some(function (r) { return Number(r.dataset.id) === last; })) id = last;
      }
      if (id === null) id = firstShown(null);
      if (id === null) { noRoles(); return; }
      return select(id, { push: false, replace: true });
    });
  }
  function locFromAddress() {
    var m = location.search.match(/[?&]loc=([^&]*)/);
    var asked = m ? decodeURIComponent(m[1]).split(',') : [];
    return LOCS.filter(function (k) { return asked.indexOf(k) >= 0; });
  }
  function showChips() {
    document.querySelectorAll('[data-loc]').forEach(function (b) {
      var on = loc.indexOf(b.dataset.loc) >= 0;
      b.setAttribute('aria-pressed', String(on));
      b.classList.toggle('is-selected', on);
    });
  }
  function applyLoc(next, push) {
    loc = next;
    setQuery();
    showChips();
    // The Show menu's views keep the chips too.
    document.querySelectorAll('#show-list a').forEach(function (a) {
      var m = a.getAttribute('href').match(/show=([a-z]+)/);
      var params = m ? ['show=' + m[1]] : [];
      if (loc.length) params.push('loc=' + loc.join(','));
      a.setAttribute('href', '/jobs' + (params.length ? '?' + params.join('&') : ''));
    });
    var path = current ? '/jobs/' + current.id : '/jobs';
    if (push) history.pushState(current ? { id: current.id } : {}, '', path + qs + location.hash);
    return refreshQueue().then(function () {
      // The role stays open; its Previous and Next follow the chips. With
      // none open, one opens where the pane sits beside the list.
      if (current) return select(current.id, { push: false });
      return autoOpen();
    });
  }
  document.querySelectorAll('[data-loc]').forEach(function (b) {
    b.addEventListener('click', function () {
      var k = b.dataset.loc;
      var next = loc.indexOf(k) >= 0 ? loc.filter(function (x) { return x !== k; })
                                      : LOCS.filter(function (x) { return x === k || loc.indexOf(x) >= 0; });
      applyLoc(next, true);
    });
  });
  window.addEventListener('popstate', function () {
    var asked = locFromAddress();
    if (asked.join(',') !== loc.join(',')) {
      // Back or forward across a change of chips: the list follows.
      var m0 = location.pathname.match(/^\\/jobs\\/(\\d+)/);
      if (!m0 && current) showList(false);
      applyLoc(asked, false).then(function () {
        if (m0 && (!current || current.id !== Number(m0[1]))) select(Number(m0[1]), { push: false });
      });
      return;
    }
    // A quote's link to the advert, or the skip link, moves only the hash,
    // and the browser reports that as a step in history too. The role on
    // screen is still the one the address names, so nothing is redrawn.
    var m = location.pathname.match(/^\\/jobs\\/(\\d+)/);
    if (m) {
      if (current && current.id === Number(m[1])) return;
      select(Number(m[1]), { push: false });
    } else if (current) {
      showList(false);
    }
  });

  // ---- actions
  function nextAfter() {
    var n = role.querySelector('[data-step="next"]') || role.querySelector('[data-step="prev"]');
    return n ? Number(n.dataset.id) : null;
  }
  function act(kind, id, undoing) {
    // Undo on an application forgets the day it was applied, and marking it
    // applied again records a new day, so it asks first.
    if (kind === 'unapply' && !window.confirm('Undo this application? The day you applied is '
        + 'forgotten, and applying again records a new day.')) return Promise.resolve('cancelled');
    var title = current && current.id === id ? current.title : (undoing && undoing.title) || '';
    var after = nextAfter();
    var buttons = role.querySelectorAll('[data-act]');
    buttons.forEach(function (b) { b.disabled = true; b.setAttribute('aria-busy', 'true'); });
    return post(kind, id).then(function (j) {
      buttons.forEach(function (b) { b.disabled = false; b.removeAttribute('aria-busy'); });
      if (!j || j.ok === false) {
        // The server answered and said no: the role is not in the state
        // that action expects, so trying it again cannot help.
        say((j && j.note) || 'That did not stick. Try again.', true);
        return 'refused';
      }
      if (!undoing && INVERSE[kind]) {
        var s = stack();
        s.push({ kind: kind, id: id, title: title });
        setStack(s);
      }
      say(DONE[kind] + (title ? ': ' + title : '') + '.', false, !undoing && !!INVERSE[kind]);
      return refreshQueue().then(function () {
        if (current && rowFor(current.key) && current.id === id) return select(id, { push: false });
        if (undoing) {
          var back = rowFor(keyOf(id));
          if (back) return select(Number(back.dataset.id), { focusRow: true });
          return select(id);
        }
        var target = after !== null && queue.querySelector('.row[data-id="' + after + '"]') ? after : null;
        if (target === null) {
          var first = queue.querySelector('.row');
          target = first ? Number(first.dataset.id) : null;
        }
        if (target === null) { showList(true); return; }
        return select(target, { focusRow: true, focusTitle: false });
      }).then(function () { return 'ok'; }, function () { return 'ok'; });
    }, function () {
      buttons.forEach(function (b) { b.disabled = false; b.removeAttribute('aria-busy'); });
      say('No usable answer came back, so that may not have saved. Reload to check.', true);
      return 'error';
    });
  }
  function keyOf(id) {
    var row = queue.querySelector('.row[data-id="' + id + '"]');
    return row ? row.dataset.key : '';
  }
  var undoing = false;
  function undoLast() {
    var s = stack();
    if (!s.length || undoing) return;
    undoing = true;
    undoBtn.disabled = true;
    var last = s.pop();
    // A move made on the board is undone here too, by moving it back.
    var undo = last.kind === 'move'
      ? fetch('/application/move', { method: 'POST', headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ id: last.id, to: last.from, reason: last.fromReason || null,
                                     from: last.to, undo: true }) })
          .then(function (r) { return r.json(); })
          .then(function (j) {
            if (!j || j.ok === false) { say((j && j.note) || 'That did not stick.', true); return 'refused'; }
            say('Moved back \\u201c' + last.title + '\\u201d.');
            return refreshQueue().then(function () { return 'ok'; });
          }, function () { say('No usable answer came back. Reload to check.', true); return 'error'; })
      : act(INVERSE[last.kind], last.id, last);
    undo.then(function (outcome) {
      undoing = false;
      // The entry leaves the stack once its undo has stuck, or once the
      // server has refused it, as it would every time after. A network
      // failure or a cancelled question keeps it, to try again.
      if (outcome === 'ok' || outcome === 'refused') setStack(s);
      else setStack(stack());
    });
  }
  undoBtn.addEventListener('click', undoLast);

  // ---- your rating: Placed right or Placed wrong, each with its own form.
  // A rating is kept beside the role and changes nothing on it.
  function openRating(box, verdict) {
    if (!box) return;
    box.querySelectorAll('[data-rate]').forEach(function (b) {
      var on = b.dataset.rate === verdict;
      b.setAttribute('aria-expanded', String(on));
      var form = document.getElementById(b.getAttribute('aria-controls'));
      if (form) form.hidden = !on;
    });
  }
  role.addEventListener('change', function (e) {
    var t = e.target;
    if (!t.form || !t.form.matches('.rate-form')) return;
    // Where it belongs takes one pill at most, and none is an answer too.
    if (t.name === 'belongs' && t.checked) {
      t.form.querySelectorAll('input[name="belongs"]').forEach(function (o) { if (o !== t) o.checked = false; });
    }
    if (t.name === 'wrong') {
      var err = t.form.querySelector('[data-err="wrong"]');
      if (err) err.textContent = '';
    }
  });
  role.addEventListener('submit', function (e) {
    var form = e.target.closest('.rate-form');
    if (!form) return;
    e.preventDefault();
    saveRating(form);
  });
  function restoreRating(keep) {
    // What he had entered goes back into the pane drawn again, its form open.
    var box = role.querySelector('.rate-box');
    var form = box ? document.getElementById('rate-' + keep.verdict) : null;
    if (!form) return;
    var change = box.querySelector('[data-rate-change]');
    document.getElementById('rate-edit').hidden = false;
    if (change) change.setAttribute('aria-expanded', 'true');
    openRating(box, keep.verdict);
    form.querySelectorAll('input[name="wrong"]').forEach(function (i) {
      i.checked = keep.wrong.indexOf(i.value) >= 0;
    });
    form.querySelectorAll('input[name="belongs"]').forEach(function (i) {
      i.checked = i.value === keep.belongs;
    });
    form.querySelector('textarea').value = keep.note;
    box.closest('.rating').scrollIntoView({ block: 'nearest' });
    var thumb = box.querySelector('[data-rate="' + keep.verdict + '"]');
    if (thumb) thumb.focus({ preventScroll: true });
  }
  function saveRating(form) {
    var box = form.closest('.rate-box');
    var id = Number(box.dataset.id);
    var verdict = form.dataset.verdict;
    var wrong = Array.prototype.map.call(form.querySelectorAll('input[name="wrong"]:checked'),
                                         function (i) { return i.value; });
    var belongs = form.querySelector('input[name="belongs"]:checked');
    if (verdict === 'down' && !wrong.length) {
      var err = form.querySelector('[data-err="wrong"]');
      if (err) err.textContent = 'Nothing is marked wrong yet.';
      var first = form.querySelector('input[name="wrong"]');
      if (first) first.focus();
      return;
    }
    var btn = form.querySelector('[type="submit"]');
    if (btn.disabled) return;
    btn.disabled = true;
    btn.setAttribute('aria-busy', 'true');
    function settle() { btn.disabled = false; btn.removeAttribute('aria-busy'); }
    var keep = { verdict: verdict, wrong: wrong, belongs: belongs ? belongs.value : null,
                 note: form.querySelector('textarea').value };
    fetch('/rate', { method: 'POST', headers: { 'Content-Type': 'application/json' },
                     body: JSON.stringify({ id: id, verdict: keep.verdict, wrong: keep.wrong,
                                            belongs: keep.belongs, note: keep.note,
                                            shown: box.dataset.shown }) })
      .then(function (r) { return r.json().catch(function () {
        return { ok: false, note: 'No usable answer came back, so that may not have saved. Reload to check.' };
      }); })
      .then(function (j) {
        settle();
        var here = current && current.id === id;
        var key = here ? current.key : null;
        if (!j || j.ok === false) {
          say((j && j.note) || 'That did not save. Try again.', true);
          // What Radar shows for the role changed after the pane was drawn.
          // The list and the pane are drawn again as it stands now, and what
          // he had entered goes back into the form, for him to save or not.
          // The role is known by its key: another advert of its chain may be
          // the one the pane draws by then.
          if (j && j.stale && here) {
            refreshQueue().catch(function () {})
              .then(function () { return select(id, { push: false }); })
              .then(function () { if (current && current.key === key) restoreRating(keep); });
          }
          return;
        }
        say('Rating saved' + (here && current.title ? ': ' + current.title : '') + '.');
        var section = box.closest('.rating');
        if (section && j.html && here) {
          section.outerHTML = j.html;
          var change = role.querySelector('[data-rate-change]');
          if (change) change.focus({ preventScroll: true });
        }
        // Rating a role is reading it, as every action on it is. Then the
        // list is drawn again: in Not yet rated the role leaves it while the
        // pane stays on it, and the Show menu's count of roles left follows.
        var read = here ? markRead(current) : Promise.resolve();
        read.then(function () { return refreshQueue(); }).catch(function () {});
      }, function () {
        settle();
        say('No usable answer came back, so that may not have saved. Reload to check.', true);
      });
  }

  // ---- clicks
  document.addEventListener('click', function (e) {
    if (e.defaultPrevented || e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
    var a = e.target.closest('a');
    var rateBtn = e.target.closest('[data-rate]');
    if (rateBtn && role.contains(rateBtn)) {
      // The thumb pressed again closes its form. The last message makes way.
      toast.textContent = '';
      openRating(rateBtn.closest('.rate-box'),
                 rateBtn.getAttribute('aria-expanded') === 'true' ? null : rateBtn.dataset.rate);
      return;
    }
    var changeBtn = e.target.closest('[data-rate-change]');
    if (changeBtn && role.contains(changeBtn)) {
      // Change opens the two thumbs again, on the rating on file.
      var rateBox = changeBtn.closest('.rate-box');
      var opening = changeBtn.getAttribute('aria-expanded') !== 'true';
      toast.textContent = '';
      changeBtn.setAttribute('aria-expanded', String(opening));
      document.getElementById('rate-edit').hidden = !opening;
      openRating(rateBox, opening ? rateBox.dataset.rated : null);
      return;
    }
    var actBtn = e.target.closest('[data-act]');
    if (actBtn && role.contains(actBtn)) {
      e.preventDefault();
      act(actBtn.dataset.act, Number(actBtn.dataset.id), false);
      return;
    }
    if (a && a.matches('.r-link')) {
      e.preventDefault();
      var row = a.closest('.row');
      select(Number(row.dataset.id), { focusRow: true });
      return;
    }
    if (a && a.matches('[data-step]')) {
      e.preventDefault();
      select(Number(a.dataset.id), { focusRow: true, focusTitle: false });
      return;
    }
    if (a && a.matches('[data-back]')) {
      e.preventDefault();
      showList(true);
      return;
    }
    if (a && a.matches('.evidence')) {
      // A quote folded under Rest of the advert opens the fold, so the link lands.
      var t = document.getElementById(a.getAttribute('href').slice(1));
      var shut = t && t.closest('details:not([open])');
      if (shut) shut.open = true;
    }
    if (a && (a.matches('[data-prepare]') || a.matches('[data-open]')) && current) {
      markRead(current);
    }
    var fold = e.target.closest('[data-fold]');
    if (fold) {
      setFold(fold.dataset.fold, fold.getAttribute('aria-expanded') !== 'true');
      return;
    }
    // A tier's pill shows and hides its one line on what puts a role there.
    var pill = e.target.closest('[data-pill]');
    if (pill) {
      var on = pill.getAttribute('aria-expanded') !== 'true';
      var means = document.getElementById(pill.getAttribute('aria-controls'));
      pill.setAttribute('aria-expanded', String(on));
      if (means) means.hidden = !on;
    }
  });

  // ---- Hide the list: the role pane takes the full width
  var listBtn = document.getElementById('list-toggle');
  if (listBtn) listBtn.addEventListener('click', function () {
    var off = !app.classList.contains('list-off');
    app.classList.toggle('list-off', off);
    listBtn.setAttribute('aria-expanded', String(!off));
    listBtn.textContent = off ? 'Show the list' : 'Hide the list';
  });

  // ---- the Show menu
  var showBtn = document.getElementById('show-btn');
  var showList_ = document.getElementById('show-list');
  function setShow(open) {
    showList_.hidden = !open;
    showBtn.setAttribute('aria-expanded', String(open));
  }
  showBtn.addEventListener('click', function () { setShow(showList_.hidden); });
  document.addEventListener('click', function (e) {
    if (!showList_.hidden && !e.target.closest('.show-menu')) setShow(false);
  });

  // ---- Escape closes the Show menu; the page has no other keys of its own
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && !showList_.hidden) { setShow(false); showBtn.focus(); }
  });
  // ---- new roles: a notice in place of the old fifteen-minute reload
  function checkArrivals() {
    if (document.hidden) return;
    json('/jobs?part=stamp&since=' + stamp).then(function (j) {
      if (j.new > 0) {
        arrivals.textContent = j.new + (j.new === 1 ? ' new role has' : ' new roles have')
          + ' arrived. Load ' + (j.new === 1 ? 'it' : 'them');
        arrivals.hidden = false;
      }
    }).catch(function () {});
  }
  arrivals.addEventListener('click', function () {
    refreshQueue().then(function () {
      say('The list is up to date.');
      // The notice has gone, so focus goes to the top of the list.
      var first = queue.querySelector('.r-link');
      if (first) first.focus();
    });
  });
  setInterval(checkArrivals, 120000);
  document.addEventListener('visibilitychange', function () { if (!document.hidden) checkArrivals(); });

  // ---- on load
  applyFolds();
  if (current) {
    history.replaceState({ id: current.id }, '', location.pathname + location.search + location.hash);
    markCurrent(current.key, false);
    startRead(current);
    try { sessionStorage.setItem(LAST, String(current.id)); } catch (e) {}
  } else {
    autoOpen();
  }
})();
"""
