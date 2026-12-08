"""Completion-conflict review contracts.

Covers the story in ``fixtures/conflict.json``: two completion records for one
piece, an approved pickup pinned to the on-site sign-off, a late kiln receipt,
the adopted record / as-usual verdict / earliest reschedule result, retention
of both records, retry idempotency and isolation of the other piece.
"""
from concurrent.futures import ThreadPoolExecutor
import json
from http.client import HTTPConnection
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from threading import Thread

from service.application import Application
from service.domain import conflicts
from service.domain.workflow import ACTIONS, REPLAY_ACTIONS, configure
from service.errors import ServiceError
from service.http_api import ApiServer
from service.scenario import load_steps, play
from tests import FIXTURE_DIRECTORY


CONFLICT_FIXTURE = FIXTURE_DIRECTORY / "conflict.json"

SOUTH_ROWS = [
    {"id": "bench-A", "kind": "bench", "room": "south", "finishes": ["matte"],
     "max_dimension": 60, "start_at": 1796680620, "end_at": 1796681800,
     "buffer": 60, "priority": 6},
    {"id": "rack-East", "kind": "rack", "room": "south", "finishes": ["matte"],
     "max_dimension": 60, "start_at": 1796681000, "end_at": 1796683000,
     "buffer": 60, "priority": 6},
    {"id": "bench-B", "kind": "bench", "room": "south", "finishes": ["matte"],
     "max_dimension": 60, "start_at": 1796682400, "end_at": 1796684600,
     "buffer": 60, "priority": 5},
    {"id": "rack-West", "kind": "rack", "room": "south", "finishes": ["matte"],
     "max_dimension": 60, "start_at": 1796683000, "end_at": 1796685000,
     "buffer": 60, "priority": 5},
]


NORTH_ROWS = [
    {"id": "bench-N1", "kind": "bench", "room": "north", "finishes": ["matte"],
     "max_dimension": 60, "start_at": 1796682000, "end_at": 1796683600,
     "buffer": 60, "priority": 6},
    {"id": "rack-N1", "kind": "rack", "room": "north", "finishes": ["matte"],
     "max_dimension": 60, "start_at": 1796682600, "end_at": 1796684200,
     "buffer": 60, "priority": 6},
]

FULL_ROWS = SOUTH_ROWS + NORTH_ROWS


def make_app(testcase, name="conflict.sqlite3"):
    directory = TemporaryDirectory()
    testcase.addCleanup(directory.cleanup)
    path = Path(directory.name) / name
    return Application(path, configure, ACTIONS, REPLAY_ACTIONS), path


def stage_feed(app, feed="rule-feed", rows=None):
    app.dispatch("stage-glaze-room-calendar",
                 {"feed": feed, "rows": FULL_ROWS if rows is None else rows})
    app.dispatch("publish-glaze-room-calendar",
                {"feed": feed, "expected_version": 0, "reason": "conflict tests"})


def submit_progress(app, fact_id, subject, ready_at, recorded_at,
                    expected_event=0, effective_at=None, status="ready"):
    return app.dispatch("record-clay-piece-progress", {
        "fact_id": fact_id, "subject": subject, "recorded_at": recorded_at,
        "effective_at": recorded_at if effective_at is None else effective_at,
        "state": {"kind": "piece", "status": status, "ready_at": ready_at},
        "expected_event": expected_event,
    })[0]


def approve_piece(app, piece, plan_id, handoff_id, *, field_event,
                  known_at=1796680000, start_at=1796680600, end_at=1796685200,
                  room="south", option_id=None, open_at=1796680008,
                  approve_at=1796680052):
    plan = app.dispatch("recommend-glaze-turnover", {
        "plan_id": plan_id, "known_at": known_at, "start_at": start_at, "end_at": end_at,
        "piece": piece, "room": room, "finish": "matte", "ware_cm": 25,
        "bench_seconds": 230, "dry_minimum": 360, "dry_maximum": 660,
    })[0]
    chosen = option_id or plan["options"][0]["id"]
    app.dispatch("open-glaze-turnover", {
        "plan_id": plan_id, "option_id": chosen, "handoff": handoff_id,
        "actor": "op-lin", "at": open_at})
    approved = app.dispatch("review-glaze-turnover", {
        "handoff": handoff_id, "expected_sequence": 1, "action": "approve",
        "actor": "op-mira", "at": approve_at, "note": "approved per field sign-off"})[0]
    return {"plan": plan, "option_id": chosen, "approved": approved}


def review(app, **changes):
    data = {"handoff": "handoff-C20", "actor": "ops-zhou", "at": 1796680750,
            "receipt_event": 2, "conflict_id": "cc-C20"}
    data.update(changes)
    return app.dispatch("review-completion-conflict", data)[0]


class ConflictFixtureTests(unittest.TestCase):
    """Run the documented 17-step conflict scenario and assert its invariants."""

    def setUp(self):
        self.app, self.path = make_app(self, "fixture.sqlite3")
        self.steps = load_steps(CONFLICT_FIXTURE)
        self.played = play(self.app, self.steps)
        self.assertEqual(self.played["passed"], len(self.steps))
        self.first_review = self.played["steps"][11]["result"]
        self.retry_review = self.played["steps"][12]["result"]

    def stored_review(self, conflict_id="cc-C19-001"):
        return self.app.dispatch("inspect-completion-conflict",
                                 {"conflict_id": conflict_id})[0]

    def test_scenario_expectations_and_reschedule_result(self):
        review = self.stored_review()
        self.assertEqual(review["conflict_id"], "cc-C19-001")
        self.assertEqual(review["state"], "resolved")
        self.assertEqual(review["verdict"], "reschedule_required")
        self.assertFalse(review["pickup_as_usual"])
        self.assertEqual(review["adopted_event"], 1)
        self.assertEqual(review["handoff"], "handoff-C19")
        self.assertEqual(review["piece"], "bowl-C19")

        self.assertEqual(
            [(item["role"], item["event"], item["fact_id"], item["ready_at"])
             for item in review["records"]],
            [("field_signoff", 1, "field-signoff-C19", 1796676400),
             ("kiln_receipt", 3, "kiln-receipt-C19", 1796681600)])
        self.assertEqual(review["adopted"], review["records"][0])
        self.assertEqual(review["adopted_record"]["fact_id"], "field-signoff-C19")
        self.assertEqual(review["comparison"]["ready_delta_seconds"], 5200)

        approved = review["approved_pickup"]
        self.assertEqual(approved["option_id"], "bench-A+rack-East")
        self.assertEqual(approved["earliest_collect"], 1796681360)
        self.assertEqual(approved["facts"], {"bowl-C19": 1})
        self.assertEqual(review["device_assessment"]["timeline"], None)
        self.assertFalse(review["device_assessment"]["feasible_on_approved_pair"])

        reschedule = review["reschedule"]
        self.assertTrue(reschedule["required"])
        self.assertTrue(reschedule["available"])
        self.assertEqual(reschedule["earliest_collect"], 1796683360)
        self.assertEqual(reschedule["option"]["id"], "bench-B+rack-West")
        self.assertEqual(reschedule["option"]["facts"], {"bowl-C19": 3})
        self.assertEqual(
            {(c["subject"], c["start_at"], c["end_at"]) for c in reschedule["claims"]},
            {("bench-B", 1796682650, 1796682940),
             ("rack-West", 1796683000, 1796683660),
             ("bowl-C19", 1796682650, 1796683660)})
        self.assertEqual(review["pickup"]["as_usual"], False)
        self.assertEqual(review["pickup"]["earliest_collect"], 1796683360)
        self.assertEqual(review["earliest_reschedule"]["earliest_pickup_at"], 1796683360)

    def test_retry_returns_same_disposition_and_creates_one_case(self):
        self.assertTrue(self.retry_review["retry"])
        self.assertEqual(self.retry_review["verdict"], self.first_review["verdict"])
        # The retry body is the stored disposition with only the replay flag flipped.
        expected = dict(self.first_review)
        expected["retry"] = True
        self.assertEqual(self.retry_review, expected)

        # A fresh caller-chosen id for the same pair still resolves the one case.
        fresh_id = self.app.dispatch("review-completion-conflict", {
            "conflict_id": "cc-C19-retry-2", "handoff": "handoff-C19",
            "actor": "ops-zhou", "at": 1796682100, "receipt_event": 3})[0]
        self.assertTrue(fresh_id["retry"])
        self.assertEqual(fresh_id["conflict_id"], "cc-C19-001")

        # No id at all derives the pair identity and finds the same case.
        derived = self.app.dispatch("review-completion-conflict", {
            "handoff": "handoff-C19", "actor": "ops-zhou", "at": 1796682101,
            "receipt_event": 3})[0]
        self.assertTrue(derived["retry"])
        self.assertEqual(derived["conflict_id"], "cc-C19-001")

        with self.app.storage.connection() as db:
            count = db.execute("SELECT COUNT(*) AS n FROM completion_conflicts").fetchone()["n"]
            rows = db.execute(
                "SELECT conflict_id, verdict, pickup_as_usual FROM completion_conflicts").fetchall()
        self.assertEqual(count, 1)
        self.assertEqual([dict(r) for r in rows],
                         [{"conflict_id": "cc-C19-001", "verdict": "reschedule_required",
                           "pickup_as_usual": 0}])

    def test_both_records_remain_and_approved_commitment_is_untouched(self):
        history = self.app.dispatch("fact-history",
                                    {"subject": "bowl-C19", "limit": 20})[0]
        self.assertEqual([(f["event"], f["state"]["ready_at"])
                          for f in history["history"]],
                         [(3, 1796681600), (1, 1796676400)])

        handoff = self.app.dispatch("inspect-handoff", {"handoff": "handoff-C19"})[0]
        self.assertEqual(handoff["state"], "approved")
        self.assertEqual(handoff["sequence"], 2)
        self.assertEqual(handoff["option"]["id"], "bench-A+rack-East")
        self.assertEqual(handoff["option"]["facts"], {"bowl-C19": 1})

        with self.app.storage.connection() as db:
            facts = db.execute(
                "SELECT number, fact_id, recorded_at, effective_at, state "
                "FROM operation_facts WHERE subject='bowl-C19' ORDER BY number").fetchall()
            claims = db.execute(
                "SELECT subject, start_at, end_at FROM work_claims "
                "WHERE handoff='handoff-C19' ORDER BY subject, start_at").fetchall()
        self.assertEqual(len(facts), 2)
        self.assertEqual([f["fact_id"] for f in facts],
                         ["field-signoff-C19", "kiln-receipt-C19"])
        self.assertEqual(
            [(c["subject"], c["start_at"], c["end_at"]) for c in claims],
            [("bench-A", 1796680650, 1796680940),
             ("bowl-C19", 1796680650, 1796681660),
             ("rack-East", 1796681000, 1796681660)])

    def test_other_piece_handoff_claims_and_review_queue_are_isolated(self):
        other = self.app.dispatch("inspect-handoff", {"handoff": "handoff-E07"})[0]
        self.assertEqual(other["state"], "approved")
        self.assertEqual(other["sequence"], 2)
        self.assertEqual(other["option"]["id"], "bench-N1+rack-N1")
        self.assertEqual(other["option"]["facts"], {"bowl-E07": 2})

        with self.app.storage.connection() as db:
            before = [dict(r) for r in db.execute(
                "SELECT subject, start_at, end_at FROM work_claims "
                "WHERE handoff='handoff-E07' ORDER BY subject")]
            handoff_row = dict(db.execute(
                "SELECT state, sequence, touched_at FROM work_handoffs "
                "WHERE id='handoff-E07'").fetchone())
        for _ in range(3):
            self.app.dispatch("review-completion-conflict", {
                "conflict_id": "cc-C19-001", "handoff": "handoff-C19",
                "actor": "ops-zhou", "at": 1796682200, "receipt_event": 3})
        with self.app.storage.connection() as db:
            after = [dict(r) for r in db.execute(
                "SELECT subject, start_at, end_at FROM work_claims "
                "WHERE handoff='handoff-E07' ORDER BY subject")]
            handoff_after = dict(db.execute(
                "SELECT state, sequence, touched_at FROM work_handoffs "
                "WHERE id='handoff-E07'").fetchone())
            own_reviews = db.execute(
                "SELECT COUNT(*) AS n FROM completion_conflicts WHERE handoff='handoff-E07'"
            ).fetchone()["n"]
        self.assertEqual(before, after)
        self.assertEqual(handoff_row, handoff_after)
        self.assertEqual(own_reviews, 0)
        self.assertEqual(
            [{"subject": c["subject"], "start_at": c["start_at"], "end_at": c["end_at"]}
             for c in after],
            [{"subject": "bench-N1", "start_at": 1796682250, "end_at": 1796682540},
             {"subject": "bowl-E07", "start_at": 1796682250, "end_at": 1796683260},
             {"subject": "rack-N1", "start_at": 1796682600, "end_at": 1796683260}])

        queue = self.app.dispatch("list-completion-conflicts",
                                  {"handoff": "handoff-E07"})[0]
        self.assertEqual(queue["conflicts"], [])
        all_cases = self.app.dispatch("list-completion-conflicts", {})[0]
        self.assertEqual([c["handoff"] for c in all_cases["conflicts"]],
                         ["handoff-C19"])

    def test_case_survives_application_restart(self):
        restarted = Application(self.path, configure, ACTIONS, REPLAY_ACTIONS)
        shown = restarted.dispatch("inspect-completion-conflict",
                                  {"handoff": "handoff-C19"})[0]
        self.assertEqual(shown["verdict"], "reschedule_required")
        self.assertEqual(shown["reschedule"]["earliest_collect"], 1796683360)
        listed = restarted.dispatch("list-completion-conflicts",
                                    {"verdict": "reschedule_required"})[0]
        self.assertEqual([c["conflict_id"] for c in listed["conflicts"]],
                         ["cc-C19-001"])


class ConflictRuleTests(unittest.TestCase):
    """Verdict branches, input guards, concurrency and transport contracts."""

    def setUp(self):
        self.app, self.path = make_app(self, "rules.sqlite3")
        stage_feed(self.app)
        self.field = submit_progress(
            self.app, "field-C20", "bowl-C20", 1796676400, 1796679988)
        self.assertEqual(self.field["event"], 1)
        approve_piece(self.app, "bowl-C20", "plan-C20", "handoff-C20",
                      field_event=self.field["event"])
        self.receipt = submit_progress(
            self.app, "device-C20", "bowl-C20", 1796680600, 1796680700,
            expected_event=self.field["event"])
        self.assertEqual(self.receipt["event"], 2)

    def test_device_time_inside_anchoring_slack_means_pickup_as_usual(self):
        result = review(self.app)
        self.assertEqual(result["verdict"], "proceed")
        self.assertEqual(result["status"], "proceed")
        self.assertTrue(result["pickup_as_usual"])
        self.assertTrue(result["pickup"]["as_usual"])
        self.assertEqual(result["adopted_event"], 1)
        self.assertIsNone(result["reschedule"])
        self.assertIsNone(result["earliest_reschedule"])
        self.assertEqual(result["device_assessment"]["timeline"]["earliest_collect"],
                         1796681360)
        self.assertTrue(result["device_assessment"]["feasible_on_approved_pair"])
        self.assertEqual(result["pickup"]["earliest_collect"], 1796681360)

        retry = review(self.app)
        self.assertTrue(retry["retry"])
        self.assertEqual(retry["verdict"], "proceed")
        with self.app.storage.connection() as db:
            row = db.execute("SELECT verdict, pickup_as_usual, conflict_id "
                             "FROM completion_conflicts").fetchone()
        self.assertEqual((row["verdict"], row["pickup_as_usual"], row["conflict_id"]),
                         ("proceed", 1, "cc-C20"))

    def test_agreement_between_records_opens_no_case(self):
        submit_progress(self.app, "field-C24", "bowl-C24", 1796676400,
                         1796679988)
        # C20 already holds bench-A+rack-East; place C24 on the later south pair.
        approve_piece(self.app, "bowl-C24", "plan-C24", "handoff-C24",
                       field_event=3, option_id="bench-B+rack-West",
                       open_at=1796680010, approve_at=1796680053)
        submit_progress(self.app, "receipt-C24", "bowl-C24", 1796676400,
                        1796680800, expected_event=3)
        result = self.app.dispatch("review-completion-conflict", {
            "handoff": "handoff-C24", "actor": "ops-zhou", "at": 1796680810,
            "receipt_event": 4})[0]
        self.assertEqual(result["verdict"], "records_agree")
        self.assertTrue(result["pickup_as_usual"])
        with self.app.storage.connection() as db:
            n = db.execute("SELECT COUNT(*) AS n FROM completion_conflicts "
                           "WHERE handoff='handoff-C24'").fetchone()["n"]
        self.assertEqual(n, 0)

    def test_review_requires_approved_handoff(self):
        submit_progress(self.app, "field-C21", "bowl-C21", 1796676400,
                        1796679988)
        plan = self.app.dispatch("recommend-glaze-turnover", {
            "plan_id": "plan-C21", "known_at": 1796680000,
            "start_at": 1796680600, "end_at": 1796685200, "piece": "bowl-C21",
            "room": "south", "finish": "matte", "ware_cm": 25,
            "bench_seconds": 230, "dry_minimum": 360, "dry_maximum": 660})[0]
        self.app.dispatch("open-glaze-turnover", {
            "plan_id": "plan-C21", "option_id": plan["options"][0]["id"],
            "handoff": "handoff-C21", "actor": "op-lin", "at": 1796680008})
        with self.assertRaises(ServiceError) as caught:
            review(self.app, handoff="handoff-C21", conflict_id="cc-C21",
                  receipt_event=2)
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(caught.exception.code, "handoff_not_approved")

        with self.assertRaises(ServiceError) as missing:
            review(self.app, handoff="ghost-handoff", conflict_id="cc-ghost")
        self.assertEqual(missing.exception.status, 404)
        self.assertEqual(missing.exception.code, "handoff_unknown")

    def test_record_guards(self):
        with self.assertRaises(ServiceError) as missing:
            review(self.app, receipt_event=999)
        self.assertEqual(missing.exception.code, "fact_unknown")

        submit_progress(self.app, "field-C22", "bowl-C22", 1796676400,
                        1796679991)
        with self.assertRaises(ServiceError) as mismatch:
            review(self.app, receipt_event=3)
        self.assertEqual(mismatch.exception.status, 422)
        self.assertEqual(mismatch.exception.code, "conflict_subject_mismatch")

        with self.assertRaises(ServiceError) as pinned:
            review(self.app, field_event=2)
        self.assertEqual(pinned.exception.code, "conflict_record_mismatch")

        with self.assertRaises(ServiceError) as pair:
            self.app.dispatch("review-completion-conflict", {
                "handoff": "handoff-C20", "actor": "ops-zhou", "at": 1796680750,
                "receipt_event": self.field["event"]})
        self.assertEqual(pair.exception.code, "conflict_pair_invalid")

    def test_conflict_identifier_cannot_name_two_pairs(self):
        review(self.app, conflict_id="shared-id")
        # A second piece in the north room with its own approved handoff/receipt.
        c23_field = submit_progress(self.app, "field-C23", "bowl-C23",
                                    1796676500, 1796679992)
        self.assertEqual(c23_field["event"], 3)
        approve_piece(self.app, "bowl-C23", "plan-C23", "handoff-C23",
                      field_event=3, room="north", open_at=1796680012,
                      approve_at=1796680054)
        c23_receipt = submit_progress(self.app, "device-C23", "bowl-C23",
                                      1796681600, 1796681700, expected_event=3)
        self.assertEqual(c23_receipt["event"], 4)
        with self.assertRaises(ServiceError) as collision:
            self.app.dispatch("review-completion-conflict", {
                "conflict_id": "shared-id", "handoff": "handoff-C23",
                "actor": "ops-zhou", "at": 1796682000, "receipt_event": 4})
        self.assertEqual(collision.exception.code, "conflict_id_conflict")
        # The C23 pair is still reviewable under its own identifier.
        result = self.app.dispatch("review-completion-conflict", {
            "conflict_id": "cc-C23", "handoff": "handoff-C23",
            "actor": "ops-zhou", "at": 1796682000, "receipt_event": 4})[0]
        self.assertEqual(result["conflict_id"], "cc-C23")
        self.assertIn(result["verdict"], ("proceed", "reschedule_required"))
        with self.app.storage.connection() as db:
            self.assertEqual(db.execute(
                "SELECT COUNT(*) AS n FROM completion_conflicts").fetchone()["n"], 2)

    def test_parallel_retries_dispose_once(self):
        payload = {"handoff": "handoff-C20", "actor": "ops-zhou",
                   "at": 1796680750, "receipt_event": 2, "conflict_id": "cc-parallel"}
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(
                lambda _: self.app.dispatch("review-completion-conflict", dict(payload))[0],
                range(12)))
        self.assertEqual({r["verdict"] for r in results}, {"proceed"})
        self.assertEqual(sum(not r["retry"] for r in results), 1)
        self.assertEqual(sum(r["retry"] for r in results), 11)
        with self.app.storage.connection() as db:
            self.assertEqual(db.execute(
                "SELECT COUNT(*) AS n FROM completion_conflicts").fetchone()["n"], 1)
            self.assertEqual(db.execute(
                "SELECT conflict_id FROM completion_conflicts").fetchone()[0],
                "cc-parallel")

    def test_alias_actions_and_module_shims_share_implementation(self):
        # The canonical action disposes the C20 conflict first.
        first = review(self.app)
        self.assertFalse(first["retry"])
        for action in ("open-completion-conflict", "check-completion-conflict",
                       "resolve-completion-conflict",
                       "start-completion-conflict-review"):
            result = self.app.dispatch(action, {
                "handoff": "handoff-C20", "actor": "ops-zhou",
                "at": 1796680760, "receipt_event": 2})[0]
            self.assertEqual(result["verdict"], "proceed", action)
            self.assertTrue(result["retry"], action)
        from service.domain import completion_conflicts as long_module
        from service.domain import conflict_review as review_module
        self.assertIs(long_module.review, conflicts.review)
        self.assertIs(review_module.review, conflicts.review)


class ConflictHttpTests(unittest.TestCase):
    def test_http_post_and_action_discovery(self):
        app, path = make_app(self, "http.sqlite3")
        play(app, load_steps(CONFLICT_FIXTURE))
        server = ApiServer(("127.0.0.1", 0), app)
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02},
                        daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        self.addCleanup(server.server_close)
        host, port = server.server_address

        conn = HTTPConnection(host, port, timeout=5)
        self.addCleanup(conn.close)
        body = json.dumps({"conflict_id": "cc-C19-001", "handoff": "handoff-C19",
                           "actor": "ops-zhou", "at": 1796682000,
                           "receipt_event": 3}).encode()
        conn.request("POST", "/v1/actions/review-completion-conflict", body,
                     {"Content-Type": "application/json"})
        response = conn.getresponse()
        self.assertEqual(response.status, 200)
        envelope = json.loads(response.read())
        self.assertFalse(envelope["replayed"])
        self.assertEqual(envelope["result"]["verdict"], "reschedule_required")
        self.assertTrue(envelope["result"]["pickup_as_usual"] is False)

        conn2 = HTTPConnection(host, port, timeout=5)
        self.addCleanup(conn2.close)
        conn2.request("GET", "/v1/actions")
        listed = json.loads(conn2.getresponse().read())["actions"]
        for name in ("review-completion-conflict", "inspect-completion-conflict",
                     "list-completion-conflicts", "open-completion-conflict"):
            self.assertIn(name, listed)


class ConflictCliTests(unittest.TestCase):
    def test_cli_runs_conflict_scenario_and_lists_actions(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        db_path = Path(directory.name) / "cli.sqlite3"
        repo_root = Path(__file__).resolve().parents[1]
        completed = subprocess.run(
            [sys.executable, "-m", "service", "--db", str(db_path),
             "demo", "--scenario", str(CONFLICT_FIXTURE)],
            cwd=repo_root, check=False, capture_output=True, text=True)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["passed"], len(load_steps(CONFLICT_FIXTURE)))

        actions = subprocess.run(
            [sys.executable, "-m", "service", "--db", str(db_path), "actions"],
            cwd=repo_root, check=True, capture_output=True, text=True)
        listed = json.loads(actions.stdout)["actions"]
        self.assertIn("review-completion-conflict", listed)
        self.assertIn("inspect-completion-conflict", listed)
        self.assertIn("list-completion-conflicts", listed)

        called = subprocess.run(
            [sys.executable, "-m", "service", "--db", str(db_path),
             "inspect-completion-conflict", "--json",
             json.dumps({"conflict_id": "cc-C19-001"})],
            cwd=repo_root, check=False, capture_output=True, text=True)
        self.assertEqual(called.returncode, 0, called.stderr)
        result = json.loads(called.stdout)["result"]
        self.assertEqual(result["verdict"], "reschedule_required")


if __name__ == "__main__":
    unittest.main()
