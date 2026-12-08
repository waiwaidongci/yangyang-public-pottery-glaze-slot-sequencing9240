"""Completion-conflict review anchored on an already approved handoff.

A kiln-front device receipt and the on-site signed supplementary record can
report different completion times for the same clay piece. The pickup was
approved against the field sign-off, and that pinned evidence stays the
adopted basis: a late device receipt never overwrites the sign-off and is
never discarded either.

The review records both facts, recomputes the turnover under the device
timestamp with the same frozen plan parameters and current bookings (the
reviewed handoff's own claims are excluded so its reservation is the one
being reconsidered; every other handoff stays booked), and returns either
"pickup as usual" or the earliest feasible reschedule result.

One conflict (handoff + the two record events) is disposed exactly once:
retries return the stored case instead of inserting another disposition.
"""
import json
import sqlite3

from ..codec import encode, payload_hash
from ..errors import ServiceError
from . import feeds, handoffs, operations, planning
from . import pottery_turnover as rules


# Timeline fields that must match the approved evidence for the pickup to
# remain exactly the arrangement that was booked.
TIMELINE_KEYS = ("bench_start", "bench_done", "transfer_seconds",
                 "rack_start", "earliest_collect", "latest_collect")

FIELD_ROLE = "field_signoff"
RECEIPT_ROLE = "kiln_receipt"

VERDICT_PROCEED = "proceed"
VERDICT_RESCHEDULE = "reschedule_required"
VERDICT_AGREE = "records_agree"

INPUT_FIELDS = (
    "handoff", "handoff_id", "actor", "at", "conflict_id", "conflict", "note",
    "field_event", "receipt_event", "receipt_fact_id",
    "device_event", "device_fact_id", "kiln_event", "kiln_fact_id",
)


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS completion_conflicts (
            conflict_id TEXT PRIMARY KEY,
            handoff TEXT NOT NULL REFERENCES work_handoffs(id),
            plan_id TEXT NOT NULL REFERENCES business_plans(plan_id),
            piece TEXT NOT NULL,
            field_event INTEGER NOT NULL REFERENCES operation_facts(number),
            receipt_event INTEGER NOT NULL REFERENCES operation_facts(number),
            field_fact_id TEXT NOT NULL,
            receipt_fact_id TEXT NOT NULL,
            actor TEXT NOT NULL,
            opened_at INTEGER NOT NULL,
            verdict TEXT NOT NULL,
            pickup_as_usual INTEGER NOT NULL CHECK(pickup_as_usual IN (0, 1)),
            adopted_event INTEGER NOT NULL,
            analysis TEXT NOT NULL,
            UNIQUE(handoff, field_event, receipt_event)
        )
    """)
    db.execute("""
        CREATE INDEX IF NOT EXISTS completion_conflicts_handoff
        ON completion_conflicts(handoff, opened_at)
    """)


def _load_event(db, event):
    row = db.execute("SELECT * FROM operation_facts WHERE number=?", (event,)).fetchone()
    if row is None:
        raise ServiceError(404, "fact_unknown", f"No progress fact with event {event}")
    return operations.Fact.from_row(row), row["fact_id"]


def _load_fact_id(db, fact_id):
    row = db.execute("SELECT * FROM operation_facts WHERE fact_id=?", (fact_id,)).fetchone()
    if row is None:
        raise ServiceError(404, "fact_unknown", f"No progress fact with identifier {fact_id}")
    return operations.Fact.from_row(row), row["fact_id"]


def _ready_at(fact, role):
    state = fact.state
    if not isinstance(state, dict) or state.get("kind") != "piece" or "ready_at" not in state:
        raise ServiceError(422, "conflict_record_not_piece",
                           f"The {role} record must be a clay-piece completion report")
    return feeds.timestamp(state["ready_at"], f"{role}.ready_at")


def _resolve_handoff(db, data):
    identity = data.get("handoff") or data.get("handoff_id")
    if not isinstance(identity, str) or not identity:
        raise ValueError("handoff needs the approved handoff identifier")
    return handoffs.get(db, feeds.token(identity, "handoff"))


def _resolve_receipt(db, data, piece, field_event):
    """Locate the late kiln receipt: explicit event/id, else newest other fact."""
    event = data.get("receipt_event", data.get("device_event", data.get("kiln_event")))
    fact_id = data.get("receipt_fact_id", data.get("device_fact_id", data.get("kiln_fact_id")))
    if event is not None:
        return _load_event(db, feeds.number(event, "receipt_event", 1, 2**62))
    if fact_id is not None:
        return _load_fact_id(db, feeds.token(fact_id, "receipt_fact_id"))
    row = db.execute("""
        SELECT * FROM operation_facts WHERE subject=? AND number<>?
        ORDER BY number DESC LIMIT 1
    """, (piece, field_event)).fetchone()
    if row is None:
        raise ServiceError(404, "conflict_receipt_unknown",
                           "No second completion record exists for this clay piece")
    return operations.Fact.from_row(row), row["fact_id"]


def record_view(fact, fact_id, role, channel):
    view = fact.present()
    view["fact_id"] = fact_id
    view["role"] = role
    view["channel"] = channel
    view["ready_at"] = fact.state.get("ready_at")
    return view


def _build_result(handoff_row, plan, source, query, field_fact, field_fact_id,
                 receipt_fact, receipt_fact_id, device_timeline, pair_viable,
                 pair_conflicts, device_options, device_omissions, verdict,
                 actor, at, conflict_id, note=""):
    piece = query["piece"]
    approved_evidence = source["evidence"]
    field_ready = field_fact.state["ready_at"]
    receipt_ready = receipt_fact.state["ready_at"]

    approved_pickup = {
        "option_id": source["id"],
        "earliest_collect": approved_evidence.get("earliest_collect"),
        "latest_collect": approved_evidence.get("latest_collect"),
        "bench_start": approved_evidence.get("bench_start"),
        "rack_start": approved_evidence.get("rack_start"),
        "claims": source.get("claims", []),
        "evidence": approved_evidence,
        "facts": source.get("facts", {}),
    }

    device_assessment = {
        "receipt_event": receipt_fact.number,
        "receipt_fact_id": receipt_fact_id,
        "ready_at": receipt_ready,
        "approved_option_id": source["id"],
        "timeline": device_timeline,
        "feasible_on_approved_pair": pair_viable,
        "conflicts": pair_conflicts,
    }

    reschedule = None
    if verdict == VERDICT_RESCHEDULE:
        earliest = device_options[0] if device_options else None
        reschedule = {
            "required": True,
            "available": earliest is not None,
            "earliest_collect": earliest["evidence"]["earliest_collect"] if earliest else None,
            "earliest_pickup_at": earliest["evidence"]["earliest_collect"] if earliest else None,
            "option": earliest,
            "claims": earliest["claims"] if earliest else [],
            "omissions": device_omissions,
        }

    adopted = record_view(field_fact, field_fact_id, FIELD_ROLE, "onsite_signoff")
    receipt_view = record_view(receipt_fact, receipt_fact_id, RECEIPT_ROLE, "kiln_device")
    pickup_as_usual = verdict in (VERDICT_PROCEED, VERDICT_AGREE)

    return {
        "conflict_id": conflict_id,
        "state": "resolved",
        "status": verdict,
        "verdict": verdict,
        "decision": verdict,
        "pickup_as_usual": pickup_as_usual,
        "pickup": {
            "as_usual": pickup_as_usual,
            "verdict": verdict,
            "approved_earliest_collect": approved_pickup["earliest_collect"],
            "earliest_collect": (reschedule["earliest_collect"] if reschedule
                                 else approved_pickup["earliest_collect"]),
        },
        "handoff": handoff_row["id"],
        "handoff_state": handoff_row["state"],
        "plan_id": plan["plan_id"],
        "plan_version": plan["version"],
        "piece": piece,
        "adopted_event": field_fact.number,
        "adopted_record": adopted,
        "adopted": adopted,
        "adoption": {
            "adopted_role": FIELD_ROLE,
            "adopted_event": field_fact.number,
            "policy": "The approved handoff is pinned to the on-site sign-off; "
                      "a late kiln receipt is recorded and evaluated but never replaces it.",
        },
        "records": [adopted, receipt_view],
        "comparison": {
            "field_ready_at": field_ready,
            "receipt_ready_at": receipt_ready,
            "ready_delta_seconds": receipt_ready - field_ready,
            "field_recorded_at": field_fact.recorded_at,
            "receipt_recorded_at": receipt_fact.recorded_at,
        },
        "approved_pickup": approved_pickup,
        "device_assessment": device_assessment,
        "reschedule": reschedule,
        "earliest_reschedule": reschedule,
        "actor": actor,
        "at": at,
        **({"note": note} if note else {}),
    }


def analyze(db, handoff_row, plan, source, field_fact, field_fact_id,
            receipt_fact, receipt_fact_id, at, actor, conflict_id, note=""):
    """Run the dual-record comparison and return the business result dict."""
    query = json.loads(plan["request"])
    piece = query["piece"]
    field_ready = _ready_at(field_fact, FIELD_ROLE)
    receipt_ready = _ready_at(receipt_fact, RECEIPT_ROLE)

    if field_ready == receipt_ready:
        return _build_result(
            handoff_row, plan, source, query, field_fact, field_fact_id,
            receipt_fact, receipt_fact_id, None, False, [], [], {},
            VERDICT_AGREE, actor, at, conflict_id, note)

    rows = feeds.rows(db, plan["feed"])
    by_id = {row["id"]: row for row in rows}
    try:
        bench_id, rack_id = source["id"].split("+", 1)
    except (ValueError, AttributeError) as exc:
        raise ServiceError(409, "approved_option_unreadable",
                           "The approved option identity does not name a bench and a rack") from exc
    bench_row = by_id.get(bench_id)
    rack_row = by_id.get(rack_id)

    # Other approved/completed handoffs remain booked. The reviewed handoff's
    # own claims are excluded: this is the reservation under reconsideration.
    booked = handoffs.occupied(db, plan["start_at"], plan["end_at"],
                               except_id=handoff_row["id"])
    states = operations.snapshot(db, at, plan["start_at"])

    device_states = dict(states)
    device_states[piece] = receipt_fact
    device_options, device_omissions = rules.propose(
        rows, query, device_states, plan["start_at"], plan["end_at"], booked)

    device_timeline = None
    pair_conflicts = []
    if bench_row is not None and rack_row is not None:
        device_timeline = rules.timeline(
            bench_row, rack_row, query, receipt_ready, plan["start_at"], plan["end_at"])
    pair_viable = False
    if device_timeline is not None:
        pair_claims = [
            planning.claim(bench_row["id"], device_timeline["bench_start"],
                           device_timeline["bench_done"] + bench_row["buffer"]),
            planning.claim(rack_row["id"], device_timeline["rack_start"],
                           device_timeline["latest_collect"]),
            planning.claim(piece, device_timeline["bench_start"],
                          device_timeline["latest_collect"]),
        ]
        pair_conflicts = planning.conflicts(pair_claims, booked)
        pair_viable = not pair_conflicts

    approved_timing = {key: source["evidence"].get(key) for key in TIMELINE_KEYS}
    device_timing = ({key: device_timeline.get(key) for key in TIMELINE_KEYS}
                     if device_timeline else None)
    schedule_unchanged = pair_viable and device_timing == approved_timing
    verdict = VERDICT_PROCEED if schedule_unchanged else VERDICT_RESCHEDULE

    return _build_result(
        handoff_row, plan, source, query, field_fact, field_fact_id,
        receipt_fact, receipt_fact_id, device_timeline, pair_viable,
        pair_conflicts, device_options, device_omissions, verdict,
        actor, at, conflict_id, note)


def _present(row, retry=False):
    result = json.loads(row["analysis"])
    result["retry"] = retry
    return result


def _case_by_pair(db, pair):
    handoff_id, field_event, receipt_event = pair
    return db.execute("""
        SELECT * FROM completion_conflicts
        WHERE handoff=? AND field_event=? AND receipt_event=?
    """, (handoff_id, field_event, receipt_event)).fetchone()


def review(db, data):
    """Initiate (or retry) a completion conflict review from an approved handoff."""
    feeds.fields(data, (), INPUT_FIELDS)
    handoff_row = _resolve_handoff(db, data)
    if handoff_row["state"] != "approved":
        raise ServiceError(409, "handoff_not_approved",
                           "Completion conflict review starts from an approved handoff")

    actor = feeds.token(data["actor"], "actor") if data.get("actor") else "ops-reviewer"
    at = feeds.timestamp(data["at"], "at") if data.get("at") is not None else handoff_row["touched_at"]
    note = feeds.text(data["note"], "note", 200) if data.get("note") else ""
    requested_id = data.get("conflict_id", data.get("conflict"))
    requested_id = feeds.token(requested_id, "conflict_id") if requested_id else None

    plan = planning.get(db, handoff_row["plan_id"])
    source = planning.selected(plan, handoff_row["option_id"])
    query = json.loads(plan["request"])
    piece = query["piece"]
    pinned_event = source.get("facts", {}).get(piece)
    if not isinstance(pinned_event, int):
        raise ServiceError(409, "evidence_unpinned",
                           "The approved option does not pin the piece completion record")

    field_fact, field_fact_id = _load_event(db, pinned_event)
    if field_fact.subject != piece or field_fact.state.get("kind") != "piece":
        raise ServiceError(409, "pinned_record_invalid",
                           "The record pinned by the approved handoff is not a piece completion")
    supplied_field = data.get("field_event")
    if supplied_field is not None and feeds.number(supplied_field, "field_event", 1, 2**62) != pinned_event:
        raise ServiceError(409, "conflict_record_mismatch",
                           "The approved handoff is pinned to a different field sign-off event")

    receipt_fact, receipt_fact_id = _resolve_receipt(db, data, piece, field_fact.number)
    if receipt_fact.subject != piece:
        raise ServiceError(422, "conflict_subject_mismatch",
                           "The two completion records must concern the same clay piece")
    if receipt_fact.number == field_fact.number:
        raise ServiceError(409, "conflict_pair_invalid",
                           "The kiln receipt must be a different record from the approved sign-off")
    pair = (handoff_row["id"], field_fact.number, receipt_fact.number)
    conflict_id = requested_id or "cc-" + payload_hash(list(pair))[:20]

    by_id = (db.execute("SELECT * FROM completion_conflicts WHERE conflict_id=?",
                        (requested_id,)).fetchone() if requested_id else None)
    if by_id is not None:
        if (by_id["handoff"], by_id["field_event"], by_id["receipt_event"]) != pair:
            raise ServiceError(409, "conflict_id_conflict",
                               "Conflict identifier already names a different conflict")
        return _present(by_id, retry=True)
    by_pair = _case_by_pair(db, pair)
    if by_pair is not None:
        return _present(by_pair, retry=True)

    result = analyze(db, handoff_row, plan, source, field_fact, field_fact_id,
                     receipt_fact, receipt_fact_id, at, actor, conflict_id, note)
    result["retry"] = False
    if result["verdict"] == VERDICT_AGREE:
        # The two records agree on completion time: no conflict case is opened.
        return result

    try:
        db.execute("""
            INSERT INTO completion_conflicts(
                conflict_id, handoff, plan_id, piece, field_event, receipt_event,
                field_fact_id, receipt_fact_id, actor, opened_at, verdict,
                pickup_as_usual, adopted_event, analysis)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (conflict_id, handoff_row["id"], plan["plan_id"], piece,
              field_fact.number, receipt_fact.number, field_fact_id,
              receipt_fact_id, actor, at, result["verdict"],
              1 if result["pickup_as_usual"] else 0, field_fact.number,
              encode(result)))
    except sqlite3.IntegrityError:
        # A concurrent retry won the pair unique index: return its disposition.
        raced = _case_by_pair(db, pair) or db.execute(
            "SELECT * FROM completion_conflicts WHERE conflict_id=?", (conflict_id,)).fetchone()
        if raced is None:
            raise
        return _present(raced, retry=True)
    return result


# Idiomatic aliases for the initiation/decision vocabulary.
open_review = review
resolve = review
check = review
reconcile = review


def inspect(db, data):
    feeds.fields(data, (), ("conflict_id", "conflict", "handoff", "handoff_id"))
    conflict_id = data.get("conflict_id", data.get("conflict"))
    handoff_id = data.get("handoff", data.get("handoff_id"))
    if not conflict_id and not handoff_id:
        raise ValueError("Provide conflict_id or handoff")
    if conflict_id:
        row = db.execute("SELECT * FROM completion_conflicts WHERE conflict_id=?",
                         (feeds.token(conflict_id, "conflict_id"),)).fetchone()
    else:
        row = db.execute("""
            SELECT * FROM completion_conflicts WHERE handoff=? ORDER BY rowid DESC LIMIT 1
        """, (feeds.token(handoff_id, "handoff"),)).fetchone()
    if row is None:
        raise ServiceError(404, "conflict_unknown", "No completion conflict review with this identifier")
    return _present(row)


detail = inspect


def list_cases(db, data):
    feeds.fields(data, (), ("handoff", "handoff_id", "verdict", "limit"))
    limit = feeds.number(data.get("limit", 20), "limit", 1, 100)
    clauses, params = [], []
    handoff_id = data.get("handoff", data.get("handoff_id"))
    if handoff_id is not None:
        clauses.append("handoff=?")
        params.append(feeds.token(handoff_id, "handoff"))
    verdict = data.get("verdict")
    if verdict is not None:
        verdict = feeds.token(verdict, "verdict")
        if verdict not in (VERDICT_PROCEED, VERDICT_RESCHEDULE):
            raise ValueError("verdict must be proceed or reschedule_required")
        clauses.append("verdict=?")
        params.append(verdict)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    rows = db.execute(f"""
        SELECT conflict_id, handoff, plan_id, piece, field_event, receipt_event,
               field_fact_id, receipt_fact_id, actor, opened_at, verdict,
               pickup_as_usual, adopted_event
        FROM completion_conflicts{where} ORDER BY rowid DESC LIMIT ?
    """, (*params, limit)).fetchall()
    return {"conflicts": [dict(row) | {"pickup_as_usual": bool(row["pickup_as_usual"])}
                          for row in rows]}


list_conflicts = list_cases
