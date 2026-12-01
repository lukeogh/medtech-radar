"""The owner's ratings of where Radar placed a role (owner's brief, 30 Nov 2026).

Radar judges a role from limited information about what the owner wants, and
it will get some wrong. On the Jobs role pane he says a role was placed right
or placed wrong, and why. This module keeps what he said, with what Radar
showed him at that moment. The review that reads the ratings and proposes rule
changes for him to approve comes in a later brief, and nothing here does any
of it.

Two rules hold.
- A rating never changes a role's tier, gates or score. Nothing in this file
  writes to the opportunities table, and no scorer, re-sort or tier reads the
  role_ratings table. Nothing tunes itself.
- A role with no rating is unknown. Nothing here records, counts or shows a
  role without one as right.

An entry is one of two kinds (db/schema.sql has the columns).
- His own rating: up, placed right, with his words, or down, placed wrong,
  with what was wrong (one or more of WRONG), where it belongs (one of
  BELONGS, or nothing) and his words. Changing a rating adds an entry, and
  the earlier one stays on file.
- An implied one, which Mark applied and Dismiss leave as they run. It names
  the action and holds no up or down, because whether the action agrees with
  Radar depends on the tier the role was in: applying for a Reading role says
  Radar placed it too low, applying for a Top prospect says it placed it
  right, and that reading belongs to the review. Neither action collects a
  reason today, so an implied entry's note is empty. Undoing the action stamps
  undone_at on the entry, which stays on file.

Every entry carries what the Jobs pane showed for the role at that moment
(snapshot): the tier, the four gates each with its state, the word on its
tile and its reason, card or full description, the scorer prompt version and
the CV version. It is taken through the page's own code (shown), so it is what
the pane drew, and his own rating is refused when the pane he rated from no
longer matches what Radar shows (the mark the pane carries). An implied entry
is not kept at all when the pane the action came from showed something else.

A rating is of one placing. When Radar scores or sorts the role again, so
that its tier or a gate's state is no longer the one he rated (stands), the
placing it shows has no rating: the role is not yet rated again, and the pane
shows his rating as one of an earlier placing. The entry itself never changes.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
import unicodedata

import radar_common as rc

UP, DOWN = "up", "down"
VERDICT_WORDS = {UP: "Placed right", DOWN: "Placed wrong"}
# What was wrong, as the pills say it and in their order.
WRONG = (("sector", "Sector"), ("cv", "CV match"), ("location", "Location"),
         ("rate", "Rate"), ("not_wanted", "Scored right, not a role I want"))
WRONG_WORDS = dict(WRONG)
# Where it belongs. Not for me is his own, and is no tier of Radar's.
BELONGS = (("top", "Top prospects"), ("question", "One question away"),
           ("reading", "Reading"), ("not_for_me", "Not for me"))
BELONGS_WORDS = dict(BELONGS)
# The two actions that leave an implied entry, and how the export says them.
APPLIED, DISMISSED = "applied", "dismissed"
IMPLIED_WORDS = {APPLIED: "Marked applied", DISMISSED: "Dismissed"}
# The labels over his words, by verdict.
NOTE_LABELS = {UP: "Why it suits you", DOWN: "Why"}
NOTE_MAX = 2000
MARK_MAX = 64
GATES = ("sector", "cv", "location", "rate")


def has_table(conn) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table'"
                        " AND name = 'role_ratings'").fetchone() is not None


# ------------------------------------------------------------ what Radar showed

def snapshot(face: dict) -> dict:
    """What the Jobs pane shows of a role's placing, from the row it draws.

    face is the row the pane draws, as build_dashboard.collect hands it out,
    so a role scored on its card alone is already as a page shows it. The
    gates come from the tiles Score draws (jobs_page.gate_tiles), so a state,
    its word and its reason here are the ones on the pane, Not read yet and
    Not stated among them.
    """
    import jobs_page
    gates = {}
    for tile in jobs_page.gate_tiles(face):
        gate = {"state": tile["state"], "word": tile["word"],
                "reason": tile["note"] or ""}
        if tile["figure"] is not None:
            gate["figure"] = tile["figure"]
        gates[tile["gate"]] = gate
    tier = face.get("tier") or None
    return {
        "tier": tier,
        "filter_reason": (face.get("filter_reason") or None) if tier == "filtered" else None,
        "gates": gates,
        "score_basis": str(face.get("score_basis") or "").strip().lower() or None,
        "prompt_version": face.get("prompt_version") or None,
        "cv_version": face.get("cv_version") or None,
        "scored_at": face.get("scored_at") or None,
    }


def mark(snap: dict) -> str:
    """Twelve hex characters that stand for one snapshot. The pane carries the
    mark of what it drew, and a rating sends it back."""
    text = json.dumps(snap, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def stands(entry: dict, snap: dict) -> bool:
    """Whether a rating is of the placing a snapshot shows: the same tier and
    the same state at each of the four gates. The words of a reason, the CV
    figure and the order a chain's places are said in may differ, because
    none of them is what Radar judged. A role scored on its card and then on
    its advert does not stand, since Location and Rate leave Not read yet."""
    if entry.get("tier") != snap.get("tier"):
        return False
    kept = entry.get("gates") if isinstance(entry.get("gates"), dict) else {}
    now = snap.get("gates") if isinstance(snap.get("gates"), dict) else {}

    def state(gates: dict, gate: str):
        held = gates.get(gate)
        return held.get("state") if isinstance(held, dict) else None

    return all(state(kept, gate) == state(now, gate) for gate in GATES)


def pane_mark(body) -> str | None:
    """The mark a page sent with an action, of what its pane showed, or None
    when it sent none, as the archive, Prepare application and the board do."""
    seen = body.get("shown") if isinstance(body, dict) else None
    return seen if isinstance(seen, str) and 0 < len(seen) <= MARK_MAX else None


def as_seen(state: dict | None, seen: str | None) -> dict | None:
    """state, for an implied entry, unless the pane the action came from said
    what it showed and Radar shows something else by now. Then there is no
    snapshot of what he acted on, so None, and no entry is kept: the action
    is on the role itself, and what it implied about the placing is unknown."""
    if state is None or seen is None or state["mark"] == seen:
        return state
    return None


def shown(conn, item_id: int, config: dict | None = None) -> dict | None:
    """What the Jobs pane shows right now for the role a row belongs to, or
    None when there is no such row.

    It runs the page's own read (build_dashboard.collect, jobs_page.build_model
    and find_role), so the role's face, its tier and its tiles are the ones
    the pane draws, a repost chain's included. Reads only. Call it before a
    write lock is taken, and before a stamp that moves the role to another
    view. Returns the face's id, the role's key, the view it sits in, the
    snapshot and its mark, and the face itself.
    """
    import build_dashboard
    import jobs_page
    data = build_dashboard.collect(conn, config or rc.load_config())
    model = jobs_page.build_model(data)
    face, view = jobs_page.find_role(data, model, item_id)
    if face is None:
        return None
    snap = snapshot(face)
    return {"id": int(face["id"]), "key": jobs_page.role_key(face), "view": view,
            "snapshot": snap, "mark": mark(snap), "face": face}


def shown_quietly(conn, item_id: int, config: dict | None = None) -> dict | None:
    """shown, for an action that must run as it always has whatever happens
    here: a failure is one line on stderr and no snapshot."""
    try:
        return shown(conn, item_id, config)
    except Exception as err:  # noqa: BLE001  the action goes on without it
        sys.stderr.write(f"role_ratings: no snapshot for role {item_id}, "
                         f"{type(err).__name__}: {err}\n")
        return None


# ------------------------------------------------------------------ his own rating

def clean_note(value) -> str | None:
    """His words as they are stored: what he typed, with the line ends made
    alike, control characters dropped and the ends trimmed. None for nothing.
    Raises ValueError for anything that is not text, or too long."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("The words must be text.")
    text = value.replace("\r\n", "\n").replace("\r", "\n")
    text = "".join(ch for ch in text if ch in "\n\t"
                   or unicodedata.category(ch) not in ("Cc", "Cs")).strip()
    if len(text) > NOTE_MAX:
        raise ValueError(f"The words can be {NOTE_MAX:,} characters at most.")
    return text or None


def clean(body) -> dict:
    """A rating as the route takes it, checked: verdict, wrong (in the pills'
    order), belongs, note and the mark of the pane it was made on. Raises
    ValueError saying what to put right."""
    if not isinstance(body, dict):
        raise ValueError("The rating must be a JSON object.")
    verdict = body.get("verdict")
    if verdict not in (UP, DOWN):
        raise ValueError("Say whether the role was placed right or placed wrong.")
    wrong_raw = body.get("wrong")
    belongs = body.get("belongs")
    if belongs == "":
        belongs = None
    if belongs is not None and not isinstance(belongs, str):
        raise ValueError("Where it belongs must be one of the four.")
    if wrong_raw is None:
        wrong_raw = []
    if not isinstance(wrong_raw, list) or not all(isinstance(w, str) for w in wrong_raw):
        raise ValueError("What was wrong must be a list.")
    if any(w not in WRONG_WORDS for w in wrong_raw):
        raise ValueError("What was wrong names something that is not on the list.")
    wrong = [key for key, _word in WRONG if key in wrong_raw]
    if verdict == UP:
        if wrong or belongs is not None:
            raise ValueError("What was wrong and where it belongs go with placed wrong.")
    else:
        if not wrong:
            raise ValueError("Nothing is marked wrong.")
        if belongs is not None and belongs not in BELONGS_WORDS:
            raise ValueError("Where it belongs must be one of the four.")
    seen = body.get("shown")
    if not isinstance(seen, str) or not seen or len(seen) > MARK_MAX:
        raise ValueError("The page did not say what it showed. Reload it.")
    return {"verdict": verdict, "wrong": wrong, "belongs": belongs,
            "note": clean_note(body.get("note")), "mark": seen}


def _insert(conn, state: dict, now: str, verdict=None, implied=None, wrong=None,
            belongs=None, note=None) -> int:
    snap = state["snapshot"]
    cur = conn.execute(
        "INSERT INTO role_ratings (opportunity_id, rated_at, verdict, implied,"
        " wrong, belongs, note, tier, filter_reason, gates, score_basis,"
        " prompt_version, cv_version, scored_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (state["id"], now, verdict, implied,
         json.dumps(wrong) if wrong else None, belongs, note,
         snap["tier"], snap["filter_reason"],
         json.dumps(snap["gates"], ensure_ascii=False, sort_keys=True),
         snap["score_basis"], snap["prompt_version"], snap["cv_version"],
         snap["scored_at"]))
    return cur.lastrowid


STALE_NOTE = ("What Radar shows for this role has changed since the page was "
              "drawn. The page shows it as it stands now.")
UNSCORED_NOTE = "Radar has not scored this role yet, so it has no placing to rate."


def save(conn, item_id: int, rating: dict, now: str | None = None,
         config: dict | None = None) -> dict:
    """Keep the owner's own rating of the role a row belongs to. Commits.

    rating is what clean returns. The entry goes on the role's face, the
    advert whose score the pane shows, with the snapshot of this moment. It is
    refused when Radar has not scored the role, and when the mark the pane
    sent is not the mark of what Radar shows now: the role was scored or
    sorted again after the pane was drawn, or another advert of its chain was
    seen and its places are said in another order, and what he rated is no
    longer there to keep. Nothing but role_ratings is written. On success the
    result carries the entry and the face, for the pane's section to be drawn
    again.
    """
    state = shown(conn, item_id, config)
    if state is None:
        return {"ok": False, "note": f"no opportunity {item_id}"}
    if not state["snapshot"]["tier"]:
        return {"ok": False, "note": UNSCORED_NOTE}
    if rating["mark"] != state["mark"]:
        return {"ok": False, "stale": True, "note": STALE_NOTE}
    rating_id = _insert(conn, state, now or rc.now_iso(), verdict=rating["verdict"],
                        wrong=rating["wrong"], belongs=rating["belongs"],
                        note=rating["note"])
    conn.commit()
    return {"ok": True, "id": state["id"], "rating": rating_id,
            "entry": get(conn, rating_id), "face": state["face"]}


# ------------------------------------------------------------------ implied entries

def record_implied(conn, kind: str, state: dict | None, now: str | None = None,
                   note: str | None = None) -> bool:
    """Mark applied or Dismiss has run on a role: keep that as an implied
    entry, in the caller's transaction, which the caller commits.

    state is what shown returned before the action ran, so the snapshot is
    what Radar showed when he acted. The action does and asks what it always
    has, and never fails for this: with no snapshot, or a failure here,
    nothing is kept and one line on stderr says so. note is the reason the
    action collected, and neither collects one today.
    """
    if kind not in IMPLIED_WORDS or state is None:
        return False
    try:
        if not has_table(conn):
            return False
        _insert(conn, state, now or rc.now_iso(), implied=kind, note=note)
        return True
    except Exception as err:  # noqa: BLE001  the action goes on without it
        sys.stderr.write(f"role_ratings: the implied entry for role {state.get('id')} "
                         f"was not written, {type(err).__name__}: {err}\n")
        return False


def undo_implied(conn, item_id: int, role_key, kind: str,
                 now: str | None = None) -> int:
    """The action was undone: stamp undone_at on the role's implied entries
    of that kind that still stand, across its repost chain. In the caller's
    transaction. The entries stay on file. Never fails the undo."""
    try:
        if not has_table(conn):
            return 0
        cur = conn.execute(
            "UPDATE role_ratings SET undone_at = ? WHERE implied = ?"
            " AND undone_at IS NULL AND opportunity_id IN"
            " (SELECT id FROM opportunities WHERE id = ?"
            " OR (role_key IS NOT NULL AND role_key = ?))",
            (now or rc.now_iso(), kind, item_id, role_key))
        return cur.rowcount
    except Exception as err:  # noqa: BLE001  the undo goes on without it
        sys.stderr.write(f"role_ratings: the implied entry for role {item_id} was "
                         f"not marked undone, {type(err).__name__}: {err}\n")
        return 0


# ------------------------------------------------------------------ reading

# Every entry with the role it is on. The role's key is the Jobs page's: the
# role_key, or row-<id> for a row with none.
LOAD_SQL = ("SELECT r.*, o.role_key AS role_key, o.title AS title,"
            " o.company AS company, o.location AS location"
            " FROM role_ratings r"
            " LEFT JOIN opportunities o ON o.id = r.opportunity_id")


def _json(raw, default):
    try:
        value = json.loads(raw) if raw else default
    except (TypeError, ValueError):
        return default
    return value if isinstance(value, type(default)) else default


def _entry(row) -> dict:
    """One stored entry as code reads it: the JSON columns decoded, the role's
    key beside it, and implied as a plain yes or no beside the action."""
    entry = dict(row)
    entry["role"] = entry.pop("role_key", None) or f"row-{entry['opportunity_id']}"
    entry["wrong"] = [w for w in _json(entry.get("wrong"), []) if isinstance(w, str)]
    entry["gates"] = _json(entry.get("gates"), {})
    entry["action"] = entry.get("implied")
    entry["implied"] = entry["action"] is not None
    return entry


def _rows(conn, where: str = "", params: tuple = ()) -> list:
    """Entries read as rows by name, whatever row factory the connection has."""
    cur = conn.cursor()
    cur.row_factory = sqlite3.Row
    return [_entry(r) for r in cur.execute(LOAD_SQL + where + " ORDER BY r.id", params)]


def get(conn, rating_id: int) -> dict | None:
    found = _rows(conn, " WHERE r.id = ?", (rating_id,))
    return found[0] if found else None


def load(conn) -> dict | None:
    """The owner's own latest rating of each role, by the role's key. A role
    that is not in it has no rating of his, whatever implied entries it has.
    None when the table is not there yet, a database no writer has opened
    since the ratings arrived, which reads as no role rated."""
    try:
        if not has_table(conn):
            return None
        out: dict = {}
        for entry in _rows(conn, " WHERE r.implied IS NULL"):
            out[entry["role"]] = entry      # a later entry stands in place of an earlier
        return out
    except sqlite3.OperationalError:
        return None


def entries(conn) -> list:
    """Every entry on file, oldest first, his own and implied alike, each with
    its role's title, company and place. Empty when the table is not there."""
    if not has_table(conn):
        return []
    return _rows(conn)


def snapshot_of(entry: dict) -> dict:
    """The snapshot an entry carries, in the shape snapshot gives."""
    return {key: entry.get(key) for key in
            ("tier", "filter_reason", "gates", "score_basis", "prompt_version",
             "cv_version", "scored_at")}
