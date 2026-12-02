"""The Freelance tab on Jobs: Upwork job alerts, in a lighter lane of their own
(owner's brief, 2 Dec 2026; freelance.py holds the lane).

Jobs has two tabs under its title, Roles and Freelance. Roles is the page as
it was. Freelance is this module: the same frame, head, list and pane
(jobs_page's styles and page_frame's shared pieces), with four groups in the
list, New, Applied, Other alerts and Closed, each on the tiers' band with a
pill, a count and a chevron, and a pane of fewer cards: the title, the money,
the client and what the alert said. There is no score, no gate, no reason, no
Prepare application and nothing that fetches.

Everything is read from the dict build_dashboard.collect fills (its freelance
list) through freelance.build_model, the one place the groups and their counts
are worked out, so the tab's bands and Home's tile cannot disagree. The page
writes nothing. Its script takes the actions through the guarded POST routes
Jobs already has (/apply, /unapply, /ack, /unack, /close and /unclose), which
hand a Freelance row to freelance.act.

Radar never requests the job's link. Open the advert on Upwork is a plain link
that Luke's own browser follows, in a new tab.

The addresses, all GET and read only:
  /jobs?tab=freelance              the tab
  /jobs/<id>?tab=freelance         the tab with one alert open
  /jobs/<id>?tab=freelance&part=role   that alert's pane, as JSON
  /jobs?tab=freelance&part=queue   the list and the counts, as JSON
"""

from __future__ import annotations

import json

import build_dashboard as bd
import freelance as fl
import jobs_page as jp
import page_frame
import tiers

esc = bd.esc
TAB = "freelance"
QUERY = f"?tab={TAB}"
# Closed grows for ever: every alert ends there. The list draws the newest.
CLOSED_SHOWN = 200
# Each group's pill, on the tiers' own three looks: filled, tinted and grey.
PILLS = {"new": "top", "applied": "question", "other": "reading", "closed": "reading"}
EMPTY = {"new": "No new alerts.", "applied": "No applications yet.",
         "other": "No other alerts.", "closed": "Nothing closed."}


def row_url(item_id) -> str:
    return f"/jobs/{int(item_id)}{QUERY}"


def _day(iso) -> str:
    return jp._day(iso)


# ------------------------------------------------------------------ the tabs

def tabs_html(current: str, roles: int, freelance: int) -> str:
    """Roles and Freelance, each with its count, under the Jobs title. The
    count beside Roles is the open roles, and beside Freelance the New alerts."""
    def tab(key: str, href: str, word: str, count: int) -> str:
        mark = ' aria-current="page"' if key == current else ""
        return (f'<a href="{href}" data-tab="{key}"{mark}>{word}'
                f'<span class="visually-hidden">, </span>'
                f'<span class="tab-count" data-tab-count="{key}">{int(count)}</span></a>')
    return ('<nav class="jobs-tabs" aria-label="Jobs lists">'
            + tab("roles", "/jobs", "Roles", roles)
            + tab(TAB, "/jobs" + QUERY, "Freelance", freelance) + '</nav>')


def new_count(data: dict, model: dict | None = None) -> int:
    """The count on the Freelance tab: the New alerts."""
    model = model or build_model(data)
    return fl.counts(model)["new"]


def build_model(data: dict, now: str | None = None) -> dict:
    """freelance.build_model over the page's own read."""
    return fl.build_model(data.get("freelance") or [], now=now)


# ------------------------------------------------------------------ a row

def state_tag(o: dict) -> str:
    """The row's state, where it has one to say: the day applied, or how and
    when it closed. A New or Other row carries none."""
    state = o["_state"]
    if state["group"] == "applied":
        return (f'<span class="tag tag-positive">Applied '
                f'{esc(_day(o.get("applied_at")))}</span>')
    if state["group"] == "closed":
        return (f'<span class="tag tag-neutral">{esc(fl.WHY_WORDS[state["why"]])} '
                f'{esc(_day(state["at"]))}</span>')
    if o.get("freelance_fault"):
        return '<span class="tag tag-caution">Not read</span>'
    return ""


def row_facts(o: dict) -> list:
    """The money, the client's country and the client's spend, each escaped."""
    client = fl.client_of(o)
    bits = []
    money = fl.money_words(o)
    if money:
        bits.append(f'<span class="r-rate">{esc(money)}</span>')
    if client.get("country"):
        bits.append(esc(client["country"]))
    if client.get("spend"):
        bits.append(esc(f'{client["spend"]} spent'))
    return bits


def row_html(o: dict, current_id: int | None) -> str:
    """One alert in the list: its title, the link that opens it, with the
    row's state at the end of that line where it has one (the day applied,
    how it closed, Not read), then one line of facts split by the row's drawn
    rule, with the Upwork tag."""
    oid = int(o["id"])
    current = oid == current_id
    classes = ["row", "row-queue"] + (["is-current"] if current else [])
    title = o.get("title") or "Untitled alert"
    mark = ' aria-current="true"' if current else ""
    return (f'<div class="{" ".join(classes)}" data-id="{oid}" data-key="row-{oid}" '
            f'data-group="{esc(o["_state"]["group"])}">'
            f'<span class="r1"><a class="r-link" id="rt-{oid}" href="{row_url(oid)}"{mark} '
            f'aria-describedby="rm-{oid}"><span class="r-title">{esc(title)}</span></a>'
            f'{state_tag(o)}</span>'
            f'<span class="r2"><span class="r-meta" id="rm-{oid}">{jp.meta_html(row_facts(o))}'
            '</span><span class="tag tag-neutral">Upwork</span></span></div>')


# ------------------------------------------------------------------ the list

def group_html(key: str, count: int, body: str, is_open: bool) -> str:
    """One group on the tiers' band: its pill, its count and its chevron,
    then its rows."""
    title = fl.GROUP_WORDS[key]
    gid = f"fl-{key}"
    pill = tiers.pill_html(PILLS[key], title)
    fold = (f'<button type="button" class="fold" aria-expanded="{"true" if is_open else "false"}" '
            f'aria-controls="group-{gid}-rows" data-fold="{gid}" '
            f'aria-label="{esc(title)}, show or hide">{jp._use("ic-right", 16)}</button>')
    return (f'<section class="group" aria-labelledby="group-{gid}" data-tier="{gid}">'
            f'<div class="group-head"><h2 class="group-title" id="group-{gid}">{pill}'
            f'<span class="visually-hidden">, </span>'
            f'<span class="group-count" data-count="{key}">{int(count)}</span></h2>{fold}</div>'
            f'<div class="group-rows" id="group-{gid}-rows"{"" if is_open else " hidden"}>{body}</div>'
            '</section>')


def queue_inner_html(model: dict, current_id: int | None) -> str:
    """The four groups. New and Applied are drawn open, Other alerts and
    Closed folded, and a group holding the open alert is open whatever it is."""
    out = []
    counts = fl.counts(model)
    for key, _word in fl.GROUPS:
        rows = model["groups"][key]
        shown = rows[:CLOSED_SHOWN] if key == "closed" else rows
        body = ("".join(row_html(o, current_id) for o in shown) if shown
                else f'<p class="empty-note">{EMPTY[key]}</p>')
        if len(rows) > len(shown):
            body += (f'<p class="empty-note">{len(rows) - len(shown)} older closed alerts '
                     'are not listed.</p>')
        is_open = (key in fl.OPEN_GROUPS
                   or any(int(o["id"]) == current_id for o in shown))
        out.append(group_html(key, counts[key], body, is_open))
    return "".join(out)


def find_row(model: dict, item_id: int):
    for key, _word in fl.GROUPS:
        for o in model["groups"][key]:
            if int(o["id"]) == item_id:
                return o
    return None


def listed(model: dict) -> list:
    """Every alert the list draws, in its order, for Previous and Next."""
    out = []
    for key, _word in fl.GROUPS:
        rows = model["groups"][key]
        out.extend(rows[:CLOSED_SHOWN] if key == "closed" else rows)
    return out


# ------------------------------------------------------------------ the pane

def money_section(o: dict, config: dict | None) -> str:
    """The money card: the amount as written, then what is left in pounds
    after Upwork's fee at the Settings rate, to the nearest £5, an hourly
    rate also as a day. No pass, fail or floor. A currency with no exchange
    rate set says Check the rate, with the way to set one."""
    money = fl.money_of(o, config)
    written = money["written"]
    if not written:
        body = (f'<p class="fl-money">{esc(money["text"])}</p>' if money["text"]
                else '<p class="fl-money fl-none">Not stated</p>')
    else:
        lead = f"{written[:1].upper()}{written[1:]}."
        if money["check"]:
            body = (f'<p class="fl-money">{esc(lead)}</p>'
                    '<p class="fl-check"><span class="tag tag-caution">Check the rate</span> '
                    f'{jp.SET_RATE_LINK}</p>')
        elif money["about"]:
            body = f'<p class="fl-money">{esc(lead)} {esc(money["about"])}.</p>'
        else:
            body = f'<p class="fl-money">{esc(lead)}</p>'
    return jp.pane_section("fl-money", "Money", body, "tag")


def client_section(o: dict) -> str:
    """The client card: Client not named, then the facts the alert showed."""
    client = fl.client_of(o)
    facts = [("Client", esc(o.get("company") or fl.CLIENT))]
    if "payment_verified" in client:
        facts.append(("Payment", "Verified" if client["payment_verified"] else "Not verified"))
    if client.get("rating"):
        facts.append(("Rating", esc(client["rating"])))
    if client.get("spend"):
        facts.append(("Spend", esc(client["spend"])))
    if client.get("country"):
        facts.append(("Country", esc(client["country"])))
    rows = "".join(f"<dt>{label}</dt><dd>{value}</dd>" for label, value in facts)
    return jp.pane_section("fl-client", "Client", f'<dl class="facts">{rows}</dl>', "person")


def alert_section(o: dict) -> str:
    """From the alert: the snippet as the alert wrote it and the skill tags,
    in the advert's place on the page. An alert that could not be read says
    what was missing."""
    parts = []
    if o.get("freelance_fault"):
        parts.append(f'<p class="fl-fault">{esc(o["freelance_fault"])}</p>')
    snippet = (o.get("freelance_snippet") or "").strip()
    if snippet:
        paras = "".join(f"<p>{esc(p.strip())}</p>" for p in snippet.split("\n\n") if p.strip())
        parts.append(f'<div class="advert-text">{paras}</div>')
    skills = fl.skills_of(o)
    if skills:
        tags = "".join(f'<li class="tag tag-neutral">{esc(s)}</li>' for s in skills)
        parts.append(f'<ul class="fl-skills" aria-label="Skills">{tags}</ul>')
    if not parts:
        parts.append('<p class="fl-none">No snippet or skills</p>')
    when = _day(fl.alert_at(o))
    head = f'<span class="advert-read">Posted {esc(when)}</span>' if when else ""
    return ('<section class="advert" aria-labelledby="advert-heading" tabindex="-1" id="advert">'
            f'<header class="sec-head advert-head">{page_frame.chip("story", "jobs")}'
            f'<h3 class="sec-title" id="advert-heading">From the alert</h3>{head}</header>'
            f'<div class="pcard g-jobs glow-faint advert-body">{"".join(parts)}</div></section>')


def _btn(kind: str, label: str, oid: int) -> str:
    return (f'<button type="button" class="btn btn-secondary" data-act="{kind}" '
            f'data-id="{oid}">{label}</button>')


def actions_html(o: dict) -> str:
    """Mark applied and Acknowledge on a New or Other alert, Close role and
    the undo on an applied one, Reopen on a closed one."""
    oid = int(o["id"])
    state = o["_state"]
    if state["group"] == "applied":
        buttons = _btn("close", "Close role", oid) + _btn("unapply", "Undo applied", oid)
    elif state["group"] == "closed":
        buttons = _btn("unack" if state["why"] == fl.ACKNOWLEDGED else "unclose", "Reopen", oid)
    else:
        buttons = _btn("apply", "Mark applied", oid) + _btn("ack", "Acknowledge", oid)
    return f'<div class="actions actions-fl">{buttons}</div>'


def pane_inner_html(model: dict, o: dict, config: dict | None = None) -> str:
    """The pane for one alert: the header card with its actions, the money
    card, the client card and what the alert said."""
    oid = int(o["id"])
    title = o.get("title") or "Untitled alert"
    link = bd.safe_url(o.get("source_url"))
    open_advert = (f'<a class="btn btn-ghost open-advert" href="{esc(link)}" target="_blank" '
                   f'rel="noopener noreferrer" data-open="{oid}">{jp._use("ic-launch", 16)}'
                   'Open the advert on Upwork<span class="visually-hidden"> (opens in a new tab)'
                   '</span></a>' if link else "")
    rows = listed(model)
    ids = [int(r["id"]) for r in rows]
    at = ids.index(oid) if oid in ids else -1
    prev_id = ids[at - 1] if at > 0 else None
    next_id = ids[at + 1] if 0 <= at < len(ids) - 1 else None

    def step(target, label, rel, arrow):
        if target is None:
            return (f'<span class="btn btn-secondary prevnext pn-{rel} is-disabled" role="link" '
                    f'aria-disabled="true" aria-label="{label}" title="{label}">'
                    f'{jp._use(arrow, 16)}</span>')
        return (f'<a class="btn btn-secondary prevnext pn-{rel}" href="{row_url(target)}" '
                f'rel="{rel}" data-step="{rel}" data-id="{target}" aria-label="{label}" '
                f'title="{label}">{jp._use(arrow, 16)}</a>')

    facts = [esc(o.get("company") or fl.CLIENT), esc(o.get("location") or fl.LOCATION)]
    seen = int(o.get("seen_count") or 1)
    if seen > 1:
        facts.append(f"Seen {seen} times")
    tags = '<span class="tag tag-neutral">Upwork</span>' + state_tag(o)
    head = (f'<header class="detail-head g-jobs glow-head">'
            f'<a class="link back" href="/jobs{QUERY}" data-back>Back to Freelance</a>'
            '<div class="dh-grid">'
            f'<span class="dh-chip">{page_frame.chip("jobs", "jobs")}</span>'
            f'<h2 class="dh-title" id="role-title" tabindex="-1">{esc(title)}</h2>'
            f'<div class="dh-meta"><p class="dh-facts">{page_frame.divided(facts)}</p>{tags}</div>'
            f'<div class="dh-nav">{open_advert}'
            f'{step(prev_id, "Previous alert", "prev", "ic-left")}'
            f'{step(next_id, "Next alert", "next", "ic-right")}'
            f'</div></div>{actions_html(o)}</header>')
    body = money_section(o, config) + client_section(o)
    return (f'{head}<div class="role-scroll"><div class="detail-body">{body}</div>'
            f'{alert_section(o)}</div>')


def no_selection_html(note: str = "") -> str:
    return (f'<div class="no-selection"><p>{esc(note)}</p></div>' if note
            else '<div class="no-selection"></div>')


# ------------------------------------------------------------------ the fragments

def role_payload(data: dict, item_id: int, config: dict | None = None) -> dict | None:
    """One alert's pane as JSON for the page script, or None for no such alert."""
    model = build_model(data)
    o = find_row(model, item_id)
    if o is None:
        return None
    return {"id": int(o["id"]), "title": o.get("title") or "Untitled alert",
            "group": o["_state"]["group"], "url": row_url(o["id"]),
            "html": pane_inner_html(model, o, config)}


def queue_payload(data: dict, current_id: int | None) -> dict:
    model = build_model(data)
    return {"html": queue_inner_html(model, current_id), "counts": fl.counts(model),
            "tab": fl.counts(model)["new"]}


# ------------------------------------------------------------------ the page

def roles_count(data: dict) -> int:
    """The count on the Roles tab: the open roles, as the Show menu counts
    them, Top prospects, One question away and Reading."""
    model = jp.build_model(data)
    return sum(jp.tier_totals(model).values())


def render(data: dict, config: dict, selected: int | None = None) -> tuple[int, str]:
    """(status, the whole page). 404 when the address names no alert."""
    model = build_model(data)
    row = find_row(model, selected) if selected is not None else None
    status = 404 if selected is not None and row is None else 200
    current_id = int(row["id"]) if row is not None else None
    queue = queue_inner_html(model, current_id)
    if row is not None:
        role_cls, role = "role role-detail", pane_inner_html(model, row, config)
        label = 'aria-labelledby="role-title"'
        title = f"{row.get('title') or 'Untitled alert'}, Freelance, Jobs, MedTech Radar"
    else:
        note = (f"There is no alert {int(selected)}." if status == 404
                else "" if 'data-id="' in queue else "No alerts yet.")
        role_cls, role = "role role-empty", no_selection_html(note)
        label = 'aria-label="Alert"'
        title = "Freelance, Jobs, MedTech Radar"
    state = {"tab": TAB, "id": current_id, "title": (row or {}).get("title") or ""}
    state_json = esc(json.dumps(state))
    page = f"""<!doctype html>
<html lang="en-GB">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)}</title>
<link rel="icon" href="{bd.FAVICON}">
<style>{page_frame.FRAME_CSS}{page_frame.GROUPS_CSS}{page_frame.TITLES_CSS}{jp.JOBS_CSS}{TABS_CSS}{FREELANCE_CSS}</style>
</head>
<body>
<div class="app" data-page="jobs" data-tab="{TAB}" data-view="{"role" if row is not None else "list"}" data-state="{state_json}">
{jp.SYMBOLS}
{page_frame.appbar_html("jobs", bd.job_verdicts(data), "Jobs")}
<div class="pagehead">
<div class="ph-title">{page_frame.chip("jobs", "jobs")}<h1>Jobs</h1>{tabs_html(TAB, roles_count(data), fl.counts(model)["new"])}</div>
<div class="ph-tools">
<button type="button" class="btn btn-secondary list-toggle" id="list-toggle" aria-expanded="true" aria-controls="queue">Hide the list</button>
<button type="button" class="btn btn-ghost undo-last" id="undo-last" disabled>Undo last</button>
</div>
</div>
<main class="content" id="main">
<section class="queue" id="queue" aria-label="Freelance alerts">{queue}</section>
<section class="{role_cls}" id="role" {label}>{role}</section>
</main>
<p class="toast" id="toast" role="status" aria-live="polite"></p>
<template id="no-selection">{no_selection_html()}</template>
</div>
<script>{bd.SCRIPT}{page_frame.FRAME_SCRIPT}{TABS_SCRIPT}{FREELANCE_SCRIPT}</script>
</body>
</html>"""
    return status, page


# ------------------------------------------------------------------ the styles

# The two tabs, under the Jobs title on both of them. The one you are on is
# underlined in the Jobs purple.
TABS_CSS = """
.jobs-tabs{display:flex;flex-basis:100%;flex-wrap:wrap;gap:0 24px;margin-top:4px}
.jobs-tabs a{display:inline-flex;align-items:center;gap:8px;min-height:36px;padding:0 2px;border-bottom:2px solid transparent;color:var(--text-2);font:500 15px/24px var(--font-sans);text-decoration:none}
.jobs-tabs a:hover{color:var(--text-1)}
.jobs-tabs a[aria-current="page"]{color:var(--text-1);font-weight:600;border-bottom-color:var(--group-jobs)}
.tab-count{font-size:14px;line-height:20px;font-weight:400;color:var(--text-2);font-variant-numeric:tabular-nums}
@media (max-width:767.98px),(pointer:coarse){.jobs-tabs a{min-height:44px}}
@media (max-width:767.98px){.jobs-tabs{margin-top:0}}
"""

# The lane's own few rules, over the Jobs page's. Every icon on the tab is the
# Jobs purple.
FREELANCE_CSS = """
.group[data-tier="fl-new"]{--tier-glow:radial-gradient(130% 240px at 0% 0%,rgb(var(--group-jobs-rgb) / .28) 0%,rgb(var(--group-jobs-rgb) / .10) 45%,rgb(var(--group-jobs-rgb) / 0) 100%)}
.group[data-tier="fl-applied"]{--tier-glow:radial-gradient(130% 200px at 0% 0%,rgb(var(--group-jobs-rgb) / .15) 0%,rgb(var(--group-jobs-rgb) / .05) 45%,rgb(var(--group-jobs-rgb) / 0) 100%)}
.app[data-tab="freelance"] .fold svg,.app[data-tab="freelance"] .open-advert svg,.app[data-tab="freelance"] .prevnext:not(.is-disabled) svg{color:var(--group-jobs)}
.app[data-tab="freelance"] .r-meta{font-size:13px;line-height:20px}
/* A row's state sits at the end of its title's line, clear of the link's
   own hit area, which is the whole row. */
.app[data-tab="freelance"] .r1 > .tag{position:relative;margin-top:2px;pointer-events:none}
.fl-money{max-width:80ch;font-size:15px;line-height:24px;color:var(--text-1);text-wrap:pretty}
.fl-none{color:var(--text-2)}
.fl-check{display:flex;flex-wrap:wrap;align-items:center;gap:8px 12px;margin-top:12px}
.fl-fault{max-width:80ch;margin-bottom:12px;color:var(--caution)}
.fl-skills{display:flex;flex-wrap:wrap;gap:8px;margin-top:4px}
.advert-text + .fl-skills{margin-top:8px}
.fl-skills .tag{height:24px;font-weight:500;white-space:normal;overflow-wrap:anywhere}
.advert-body > .advert-text p:last-child{margin-bottom:8px}
@media (max-width:767.98px){.app[data-tab="freelance"] .role .set-rate{min-height:44px}}
/* A phone's page is as tall as the screen at least. This list is often a
   short one, and what is left over goes under it, not into the page head,
   whose lines would otherwise be spread apart. */
@media (max-width:767.98px){.app[data-tab="freelance"]{grid-template-rows:var(--bar-h) auto 1fr}}
"""


# ------------------------------------------------------------------ the scripts

# The chosen tab is remembered for the browser tab's session. /jobs with
# nothing after it opens the tab last chosen; an address that names a view, a
# role or a group opens what it names.
TABS_KEY = "radar-jobs-tab"
# Plain /jobs opens the tab last looked at in this session. Not when the
# reader came to it with Back or Forward: then the page asked for is the one
# shown, or Back from Freelance could never reach Roles.
TABS_HEAD_SCRIPT = (
    "(function(){try{"
    "var nav=performance.getEntriesByType('navigation')[0];"
    "if(nav&&nav.type==='back_forward')return;"
    "if(location.pathname==='/jobs'&&!location.search&&!location.hash&&"
    "sessionStorage.getItem('__KEY__')==='__TAB__')location.replace('/jobs__QUERY__')"
    "}catch(e){}})()"
).replace("__KEY__", TABS_KEY).replace("__TAB__", TAB).replace("__QUERY__", QUERY)
TABS_SCRIPT = """
(function () {
  var app = document.querySelector('.app[data-page="jobs"]');
  if (!app) return;
  var KEY = '__KEY__';
  try { sessionStorage.setItem(KEY, app.dataset.tab === '__TAB__' ? '__TAB__' : 'roles'); } catch (e) {}
  document.querySelectorAll('.jobs-tabs a').forEach(function (a) {
    a.addEventListener('click', function () {
      try { sessionStorage.setItem(KEY, a.dataset.tab); } catch (e) {}
    });
  });
})();
""".replace("__KEY__", TABS_KEY).replace("__TAB__", TAB)

FREELANCE_SCRIPT = """
(function () {
  var app = document.querySelector('.app[data-tab="freelance"]');
  if (!app) return;
  var state = JSON.parse(app.dataset.state);
  var queue = document.getElementById('queue');
  var role = document.getElementById('role');
  var toast = document.getElementById('toast');
  var undoBtn = document.getElementById('undo-last');
  var current = state.id ? { id: state.id, title: state.title } : null;
  var seq = 0, listScroll = 0, undoing = false;
  var Q = '?tab=freelance', A = '&tab=freelance';
  var INVERSE = { apply: 'unapply', ack: 'unack', close: 'unclose' };
  var DONE = { apply: 'Marked applied', unapply: 'Application undone', ack: 'Acknowledged',
               unack: 'Reopened', close: 'Closed', unclose: 'Reopened' };
  var narrow = window.matchMedia('(max-width: 1023.98px)');
  var LAST = 'radar-freelance-last';

  function json(url) {
    return fetch(url, { headers: { 'Accept': 'application/json' } }).then(function (r) {
      if (!r.ok) throw new Error('HTTP ' + r.status);
      return r.json();
    });
  }
  function post(kind, id) {
    return fetch('/' + kind, { method: 'POST', headers: { 'Content-Type': 'application/json' },
                               body: JSON.stringify({ id: id }) })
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
    try { return JSON.parse(sessionStorage.getItem('radar-freelance-undo') || '[]'); } catch (e) { return []; }
  }
  function setStack(s) {
    try { sessionStorage.setItem('radar-freelance-undo', JSON.stringify(s.slice(-20))); } catch (e) {}
    undoBtn.disabled = !s.length;
    undoBtn.setAttribute('aria-label', s.length ? 'Undo last: ' + DONE[s[s.length - 1].kind]
                         + ', ' + s[s.length - 1].title : 'Undo last, nothing to undo');
  }
  setStack(stack());

  // ---- the list
  function rowFor(id) { return queue.querySelector('.row[data-id="' + id + '"]'); }
  function markCurrent(id, focus) {
    queue.querySelectorAll('.row').forEach(function (row) {
      var on = !!id && Number(row.dataset.id) === id;
      row.classList.toggle('is-current', on);
      var link = row.querySelector('.r-link');
      if (link) { if (on) link.setAttribute('aria-current', 'true'); else link.removeAttribute('aria-current'); }
      if (on) {
        if (focus && link) link.focus({ preventScroll: true });
        if (!narrow.matches) row.scrollIntoView({ block: 'nearest' });
      }
    });
  }
  // ---- the groups fold, and this browser remembers each one's choice
  function foldKey(gid) { return 'radar-freelance-fold-' + gid; }
  function setFold(gid, open, remember) {
    var rows = document.getElementById('group-' + gid + '-rows');
    var btn = queue.querySelector('[data-fold="' + gid + '"]');
    if (!rows) return;
    if (remember !== false) { try { localStorage.setItem(foldKey(gid), open ? '1' : '0'); } catch (e) {} }
    if (btn) btn.setAttribute('aria-expanded', String(open));
    rows.hidden = !open;
  }
  function applyFolds() {
    queue.querySelectorAll('[data-fold]').forEach(function (btn) {
      var gid = btn.dataset.fold, saved = null;
      try { saved = localStorage.getItem(foldKey(gid)); } catch (e) {}
      if (saved === null) return;
      var open = saved === '1';
      var rows = document.getElementById('group-' + gid + '-rows');
      // The group holding the open alert is never closed under it.
      if (!open && current && rows && rows.querySelector('.row[data-id="' + current.id + '"]')) return;
      setFold(gid, open, false);
    });
  }
  // keep: the alert whose group is drawn open whatever its fold, the open
  // one unless told otherwise.
  function refreshQueue(keep) {
    var top = queue.scrollTop;
    if (keep === undefined) keep = current ? current.id : null;
    return json('/jobs?part=queue' + A + (keep ? '&current=' + keep : '')).then(function (j) {
      queue.innerHTML = j.html;
      applyFolds();
      queue.scrollTop = top;
      var count = document.querySelector('[data-tab-count="freelance"]');
      if (count && typeof j.tab === 'number') count.textContent = j.tab;
      if (current) markCurrent(current.id, false);
    });
  }

  // ---- the pane
  function showRole(j, opts) {
    role.className = 'role role-detail';
    role.removeAttribute('aria-label');
    role.setAttribute('aria-labelledby', 'role-title');
    role.innerHTML = j.html;
    role.scrollTop = 0;
    ['.role-scroll', '.detail-body', '.advert'].forEach(function (sel) {
      var el = role.querySelector(sel);
      if (el) el.scrollTop = 0;
    });
    current = { id: j.id, title: j.title };
    try { sessionStorage.setItem(LAST, String(j.id)); } catch (e) {}
    if (narrow.matches && app.dataset.view !== 'role') listScroll = window.scrollY;
    app.dataset.view = 'role';
    document.title = j.title + ', Freelance, Jobs, MedTech Radar';
    var row = rowFor(j.id);
    var rows = row ? row.closest('.group-rows') : null;
    if (rows && rows.hidden) setFold(rows.id.replace(/^group-|-rows$/g, ''), true, false);
    markCurrent(j.id, !!opts.focusRow && !narrow.matches);
    if (narrow.matches) {
      window.scrollTo(0, 0);
      var h = document.getElementById('role-title');
      if (h) h.focus({ preventScroll: true });
    }
  }
  function select(id, opts) {
    opts = opts || {};
    var mine = ++seq;
    return json('/jobs/' + id + '?part=role' + A).then(function (j) {
      if (mine !== seq) return;
      showRole(j, opts);
      if (opts.replace) history.replaceState({ id: j.id }, '', j.url);
      else if (opts.push !== false) history.pushState({ id: j.id }, '', j.url);
    }).catch(function () {
      if (mine === seq) location.href = '/jobs/' + id + Q;
    });
  }
  function showList(push) {
    seq++;
    role.className = 'role role-empty';
    role.removeAttribute('aria-labelledby');
    role.setAttribute('aria-label', 'Alert');
    role.innerHTML = document.getElementById('no-selection').innerHTML;
    var was = current;
    current = null;
    app.dataset.view = 'list';
    document.title = 'Freelance, Jobs, MedTech Radar';
    if (push) history.pushState({}, '', '/jobs' + Q);
    markCurrent(null);
    if (narrow.matches) {
      window.scrollTo(0, listScroll);
      var row = was ? rowFor(was.id) : null;
      var link = row ? row.querySelector('.r-link') : queue.querySelector('.r-link');
      if (link) link.focus({ preventScroll: true });
    } else {
      autoOpen();
    }
  }
  function shownRows() {
    return Array.prototype.slice.call(queue.querySelectorAll('.row[data-id]'))
      .filter(function (r) { return !r.closest('[hidden]'); });
  }
  // Where the list and the pane sit side by side an alert opens by itself:
  // the last one viewed in this tab while it is still listed, else the first.
  function autoOpen() {
    if (narrow.matches || current) return Promise.resolve();
    var rows = shownRows(), id = null, last = null;
    try { last = Number(sessionStorage.getItem(LAST)) || null; } catch (e) {}
    if (last && rows.some(function (r) { return Number(r.dataset.id) === last; })) id = last;
    if (id === null && rows.length) id = Number(rows[0].dataset.id);
    if (id === null) {
      role.innerHTML = '<div class="no-selection"><p>' + (queue.querySelector('.row') ? '' : 'No alerts yet.') + '</p></div>';
      return Promise.resolve();
    }
    return select(id, { push: false, replace: true });
  }
  window.addEventListener('popstate', function () {
    var m = location.pathname.match(/^\\/jobs\\/(\\d+)/);
    if (m) {
      if (current && current.id === Number(m[1])) return;
      select(Number(m[1]), { push: false });
    } else if (current) {
      showList(false);
    }
  });

  // ---- actions
  function act(kind, id, undo) {
    var title = current && current.id === id ? current.title : (undo && undo.title) || '';
    var rows = shownRows();
    var at = rows.map(function (r) { return Number(r.dataset.id); }).indexOf(id);
    var after = at >= 0 && rows[at + 1] ? Number(rows[at + 1].dataset.id)
      : at > 0 ? Number(rows[at - 1].dataset.id) : null;
    var buttons = role.querySelectorAll('[data-act]');
    buttons.forEach(function (b) { b.disabled = true; b.setAttribute('aria-busy', 'true'); });
    return post(kind, id).then(function (j) {
      buttons.forEach(function (b) { b.disabled = false; b.removeAttribute('aria-busy'); });
      if (!j || j.ok === false) {
        say((j && j.note) || 'That did not stick. Try again.', true);
        return 'refused';
      }
      if (!undo && INVERSE[kind]) {
        var s = stack();
        s.push({ kind: kind, id: id, title: title });
        setStack(s);
      }
      say(DONE[kind] + (title ? ': ' + title : '') + '.', false, !undo && !!INVERSE[kind]);
      // After an undo the alert that came back is shown, its group opened
      // for it. After anything else the next alert in the list opens, as on
      // Roles, and the groups keep their folds.
      return refreshQueue(undo ? id : null).then(function () {
        if (undo) return select(id, { focusRow: true });
        var next = after !== null && rowFor(after) && !rowFor(after).closest('[hidden]') ? after : null;
        if (next === null) {
          var left = shownRows();
          next = left.length ? Number(left[0].dataset.id) : null;
        }
        if (next === null) { showList(true); return; }
        return select(next, { focusRow: true });
      }).then(function () { return 'ok'; }, function () { return 'ok'; });
    }, function () {
      buttons.forEach(function (b) { b.disabled = false; b.removeAttribute('aria-busy'); });
      say('No usable answer came back, so that may not have saved. Reload to check.', true);
      return 'error';
    });
  }
  function undoLast() {
    var s = stack();
    if (!s.length || undoing) return;
    undoing = true;
    undoBtn.disabled = true;
    var last = s.pop();
    act(INVERSE[last.kind], last.id, last).then(function (outcome) {
      undoing = false;
      if (outcome === 'ok' || outcome === 'refused') setStack(s);
      else setStack(stack());
    });
  }
  undoBtn.addEventListener('click', undoLast);

  // ---- clicks
  document.addEventListener('click', function (e) {
    if (e.defaultPrevented || e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
    var a = e.target.closest('a');
    var actBtn = e.target.closest('[data-act]');
    if (actBtn && role.contains(actBtn)) {
      e.preventDefault();
      act(actBtn.dataset.act, Number(actBtn.dataset.id), null);
      return;
    }
    if (a && a.matches('.r-link')) {
      e.preventDefault();
      select(Number(a.closest('.row').dataset.id), { focusRow: true });
      return;
    }
    if (a && a.matches('[data-step]')) {
      e.preventDefault();
      select(Number(a.dataset.id), { focusRow: true });
      return;
    }
    if (a && a.matches('[data-back]')) {
      e.preventDefault();
      showList(true);
      return;
    }
    var fold = e.target.closest('[data-fold]');
    if (fold) setFold(fold.dataset.fold, fold.getAttribute('aria-expanded') !== 'true');
  });

  // ---- Hide the list: the pane takes the full width
  var listBtn = document.getElementById('list-toggle');
  if (listBtn) listBtn.addEventListener('click', function () {
    var off = !app.classList.contains('list-off');
    app.classList.toggle('list-off', off);
    listBtn.setAttribute('aria-expanded', String(!off));
    listBtn.textContent = off ? 'Show the list' : 'Hide the list';
  });

  // ---- on load
  applyFolds();
  if (current) {
    history.replaceState({ id: current.id }, '', location.pathname + location.search + location.hash);
    markCurrent(current.id, false);
    try { sessionStorage.setItem(LAST, String(current.id)); } catch (e) {}
  } else {
    autoOpen();
  }
})();
"""
