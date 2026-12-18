"""Engine tests. IDs follow the Developer / IT Manual test catalogue (T01-T30).

Pure Python: run with `pytest apps/sommoti/sommoti/tests/test_core_engine.py`, no Frappe needed.
"""

from datetime import datetime

import pytest

from sommoti.core import SommotiError
from sommoti.core.engine import (batch_approve, decide, inbox, lapse_if_due, on_step_timer, report_outcome,
	resubmit, step_up_payload, submit, withdraw)
from sommoti.core.rule_change import impact_preview, propose_change, try_rule
from sommoti.core.rules import matches, select_rule
from sommoti.core.seed import LC_0012, SLA, seeded_store
from sommoti.core.working_time import UTC, add_window_hours, bst_instant, step_clock


@pytest.fixture
def s():
	return seeded_store()


def proof(s, pid, payload):
	return {"person_id": pid, "verified_at": s.now().isoformat(), "payload": payload}


def open_step(s, no):
	return next(x for x in s.steps(no) if x["status"] == "open")


def code(fn, *a, **k):
	try:
		fn(*a, **k)
	except SommotiError as e:
		return e.code
	return "NO_ERROR"


def lc_open(s, key="k1", amount=41992445):
	return submit(s, "LC", {**LC_0012, "submission_key": key, "app_record_id": f"LC-{key}",
		"routing": {**LC_0012["routing"], "amount_bdt": amount}})


def approve(s, pid, no, **extra):
	st = open_step(s, no)
	return decide(s, pid, st["step_id"], {"action": "approve", "step_up": proof(s, pid, step_up_payload([st["step_id"]], "approve")), **extra})


def walk_to_ceo(s, no):
	approve(s, "p-hoc", no)
	approve(s, "p-trh", no)


# ---------------- intake ----------------

def test_t01_three_step_route_with_named_people(s):
	r = lc_open(s)
	assert r["request"]["request_no"] == "SM-2027-000001"
	assert [f"{x['kind']}:{x['role']}" for x in r["route"]] == ["check:HEAD_COMMERCIAL", "confirm:TREASURY_HEAD", "approve:CEO"]
	assert r["route"][0]["assignee"] == "p-hoc"


def test_t02_duplicate_submission_key_returns_same_request(s):
	a, b = lc_open(s), lc_open(s)
	assert b["created"] is False and b["request"]["request_no"] == a["request"]["request_no"] and len(s.requests) == 1


def test_t03_missing_routing_field_creates_nothing(s):
	routing = {k: v for k, v in LC_0012["routing"].items() if k != "amount_bdt"}
	assert code(submit, s, "LC", {**LC_0012, "routing": routing}) == "FIELD_REQUIRED"
	assert s.requests == []


def test_t04_app_cannot_submit_another_apps_type(s):
	assert code(submit, s, "APIS", LC_0012) == "TYPE_NOT_OWNED"


# ---------------- decisions ----------------

def test_t05_happy_path_one_event_per_decision(s):
	no = lc_open(s)["request"]["request_no"]
	walk_to_ceo(s, no)
	approve(s, "p-ceo", no)
	assert s.request(no)["status"] == "approved"
	assert len([e for e in s.events if e["event_type"] == "step.decided"]) == 3
	assert len([e for e in s.events if e["event_type"] == "request.final"]) == 1


def test_t06_ceo_approval_needs_fingerprint_or_face(s):
	no = lc_open(s)["request"]["request_no"]
	walk_to_ceo(s, no)
	st = open_step(s, no)
	assert code(decide, s, "p-ceo", st["step_id"], {"action": "approve"}) == "STEP_UP_REQUIRED"
	assert code(decide, s, "p-ceo", st["step_id"], {"action": "approve", "step_up": proof(s, "p-ceo", "other")}) == "STEP_UP_REQUIRED"


def test_t07_t08_step_up_above_25_lakh_not_below_on_desktop(s):
	big = submit(s, "LC", {**LC_0012, "type_code": "LC.DRAWDOWN", "submission_key": "d1", "routing": {"amount_bdt": 3_000_000, "facility_type": "LTR"}})
	st = open_step(s, big["request"]["request_no"])
	assert code(decide, s, "p-hoc", st["step_id"], {"action": "approve"}) == "STEP_UP_REQUIRED"
	small = submit(s, "LC", {**LC_0012, "type_code": "LC.AMEND.TERMS", "submission_key": "t1", "routing": {"change_type": "shipment date"}})
	st = open_step(s, small["request"]["request_no"])
	decide(s, "p-hoc", st["step_id"], {"action": "approve", "channel": "app_web"})
	assert s.request(small["request"]["request_no"])["status"] == "approved"


def test_m6_revised_every_phone_approval_needs_step_up(s):
	"""M6 as revised on 14 December 2026: fingerprint or face on every approval made on a phone."""
	small = submit(s, "LC", {**LC_0012, "type_code": "LC.AMEND.TERMS", "submission_key": "ph", "routing": {"change_type": "x"}})
	st = open_step(s, small["request"]["request_no"])
	assert code(decide, s, "p-hoc", st["step_id"], {"action": "approve", "channel": "app_mobile"}) == "STEP_UP_REQUIRED"
	decide(s, "p-hoc", st["step_id"], {"action": "approve", "channel": "app_mobile",
		"step_up": proof(s, "p-hoc", step_up_payload([st["step_id"]], "approve"))})
	assert s.request(small["request"]["request_no"])["status"] == "approved"
	# return and reject never need it
	r2 = submit(s, "LC", {**LC_0012, "type_code": "LC.AMEND.TERMS", "submission_key": "ph2", "routing": {"change_type": "x"}})
	st = open_step(s, r2["request"]["request_no"])
	decide(s, "p-hoc", st["step_id"], {"action": "reject", "reason": "Not needed", "channel": "app_mobile"})
	assert s.request(r2["request"]["request_no"])["status"] == "rejected"


def test_step_up_proof_older_than_five_minutes_is_refused(s):
	small = submit(s, "LC", {**LC_0012, "type_code": "LC.AMEND.TERMS", "submission_key": "old", "routing": {"change_type": "x"}})
	st = open_step(s, small["request"]["request_no"])
	stale = {"person_id": "p-hoc", "verified_at": "2027-01-06T03:50:00+00:00", "payload": step_up_payload([st["step_id"]], "approve")}
	assert code(decide, s, "p-hoc", st["step_id"], {"action": "approve", "channel": "app_mobile", "step_up": stale}) == "STEP_UP_REQUIRED"


def test_t09_batch_one_step_up_t10_mixed_types_refused(s):
	a, b = lc_open(s, "a"), lc_open(s, "b")
	walk_to_ceo(s, a["request"]["request_no"])
	walk_to_ceo(s, b["request"]["request_no"])
	ids = [open_step(s, a["request"]["request_no"])["step_id"], open_step(s, b["request"]["request_no"])["step_id"]]
	batch_approve(s, "p-ceo", ids, proof(s, "p-ceo", step_up_payload(ids, "approve")))
	assert len([d for d in s.decision_list if d["actor_id"] == "p-ceo"]) == 2
	t = submit(s, "LC", {**LC_0012, "type_code": "LC.AMEND.TERMS", "submission_key": "t2", "routing": {"change_type": "x"}})
	c = lc_open(s, "c")
	mixed = [open_step(s, t["request"]["request_no"])["step_id"], open_step(s, c["request"]["request_no"])["step_id"]]
	assert code(batch_approve, s, "p-hoc", mixed, None) == "MIXED_TYPES"


def test_t11_requester_holding_later_role_goes_to_escalation_owner(s):
	r = submit(s, "LC", {**LC_0012, "requester": "f.haque@butterfly.example", "submission_key": "own"})
	no = r["request"]["request_no"]
	assert r["route"][0]["assignee"] == "p-hoc"
	approve(s, "p-hoc", no)
	st = open_step(s, no)
	assert st["role_code"] == "TREASURY_HEAD" and st["assignee_id"] == "p-cfo"  # Treasury Head is the requester -> Acting CFO


def test_t12_delegate_who_is_requester_is_skipped(s):
	s.delegations.append({"delegation_id": "d", "delegator_id": "p-hoc", "delegate_id": "p-co", "type_codes": ["LC.OPEN"],
		"amount_limit_bdt": 1e9, "valid_from": "2027-01-01T00:00:00+00:00", "valid_to": "2027-01-20T00:00:00+00:00"})
	assert lc_open(s)["route"][0]["assignee"] == "p-hoc"


def test_t13_return_and_resubmit_restarts_on_revision_2(s):
	no = lc_open(s)["request"]["request_no"]
	decide(s, "p-hoc", open_step(s, no)["step_id"], {"action": "return", "reason": "Attach the PI"})
	assert s.request(no)["status"] == "returned"
	re = resubmit(s, "LC", no, {**LC_0012, "app_revision": 2, "submission_key": "k1-r2"})
	assert re["request"]["revision"] == 2 and open_step(s, no)["step_no"] == 1


def test_t14_after_two_returns_escalation_owner_may_only_continue_or_reject(s):
	no = lc_open(s)["request"]["request_no"]
	for i in (2, 3):
		decide(s, "p-hoc", open_step(s, no)["step_id"], {"action": "return", "reason": "fix"})
		resubmit(s, "LC", no, {**LC_0012, "app_revision": i, "submission_key": f"r{i}"})
	st = open_step(s, no)
	assert code(decide, s, "p-hoc", st["step_id"], {"action": "return", "reason": "again"}) == "RETURN_LIMIT"
	moved = s.step(st["step_id"])
	assert moved["escalation_only"] is True and moved["assignee_id"] == "p-ceo"
	assert code(decide, s, "p-ceo", st["step_id"], {"action": "return", "reason": "no"}) == "RETURN_LIMIT"


def test_t15_reject_needs_a_reason(s):
	no = lc_open(s)["request"]["request_no"]
	st = open_step(s, no)
	assert code(decide, s, "p-hoc", st["step_id"], {"action": "reject"}) == "REASON_REQUIRED"
	decide(s, "p-hoc", st["step_id"], {"action": "reject", "reason": "Supplier not approved"})
	assert s.request(no)["status"] == "rejected"


def test_t16_t17_lower_a_drawdown_never_raise(s):
	r = submit(s, "LC", {**LC_0012, "type_code": "LC.DRAWDOWN", "submission_key": "dd", "routing": {"amount_bdt": 31_000_000, "facility_type": "LTR"}})
	no = r["request"]["request_no"]
	approve(s, "p-hoc", no)
	st = open_step(s, no)
	assert code(decide, s, "p-trh", st["step_id"], {"action": "approve", "amount_bdt": 40_000_000}) == "INCREASE_NOT_ALLOWED"
	decide(s, "p-trh", st["step_id"], {"action": "approve_lower", "amount_bdt": 25_000_000, "reason": "Limit for the month",
		"step_up": proof(s, "p-trh", step_up_payload([st["step_id"]], "approve_lower", 25_000_000))})
	final = next(e for e in s.events if e["event_type"] == "request.final")
	assert final["payload"]["outcome"] == "approved_lower" and final["payload"]["amount_bdt_approved"] == 25_000_000


def test_lower_refused_on_type_that_does_not_allow_it(s):
	no = lc_open(s)["request"]["request_no"]
	st = open_step(s, no)
	assert code(decide, s, "p-hoc", st["step_id"], {"action": "approve_lower", "amount_bdt": 1000, "reason": "x"}) == "LOWER_NOT_ALLOWED"


# ---------------- time and SLA ----------------

def test_t18_reminder_at_due_escalation_one_working_day_later(s):
	no = lc_open(s)["request"]["request_no"]
	st = open_step(s, no)
	# Opened Wed 6 Jan 2027 10:00 BST -> due Thu 7 Jan 23:59, escalate Sat 9 Jan 23:59 (Friday skipped)
	assert st["due_at"] == bst_instant("2027-01-07", 23, 59).isoformat()
	assert st["escalate_at"] == bst_instant("2027-01-09", 23, 59).isoformat()
	s.clock = datetime.fromisoformat(st["escalate_at"])
	on_step_timer(s, st["step_id"], "remind")
	on_step_timer(s, st["step_id"], "escalate")
	after = s.step(st["step_id"])
	assert after["escalated_to_id"] == "p-ceo" and after["status"] == "open"  # never auto-decided


def test_t19_due_date_skips_friday_and_holidays():
	sla = next(x for x in SLA if x["code"] == "standard")
	c = step_clock(bst_instant("2027-02-25", 15), sla, {"2027-02-27"})
	assert c["due_at"] == bst_instant("2027-02-28", 23, 59)


def test_t20_ceo_steps_never_escalate(s):
	no = lc_open(s)["request"]["request_no"]
	walk_to_ceo(s, no)
	assert open_step(s, no)["escalate_at"] is None


def test_fast_track_counts_only_0900_to_2100():
	assert add_window_hours(bst_instant("2027-01-06", 19), 4) == bst_instant("2027-01-07", 11)


def test_t21_request_lapses_at_decide_by(s):
	r = submit(s, "LC", {**LC_0012, "submission_key": "lap", "decide_by": "2027-01-08T00:00:00+00:00"})
	no = r["request"]["request_no"]
	s.clock = datetime(2027, 1, 9, tzinfo=UTC)
	lapse_if_due(s, no)
	assert s.request(no)["status"] == "lapsed"
	assert code(decide, s, "p-hoc", s.steps(no)[0]["step_id"], {"action": "approve"}) == "STEP_CLOSED"


# ---------------- delegation, rules and outcomes ----------------

def test_t22_delegate_does_not_see_items_above_limit(s):
	s.delegations.append({"delegation_id": "d1", "delegator_id": "p-hoc", "delegate_id": "p-cm", "type_codes": ["LC.OPEN"],
		"amount_limit_bdt": 10_000_000, "valid_from": "2027-01-01T00:00:00+00:00", "valid_to": "2027-01-20T00:00:00+00:00"})
	assert lc_open(s)["route"][0]["assignee"] == "p-hoc"  # BDT 4.20 crore > 1 crore limit
	assert inbox(s, "p-cm") == []
	small = lc_open(s, "small", 5_000_000)
	assert small["route"][0]["assignee"] == "p-cm"
	assert inbox(s, "p-cm")[0]["via"] == "delegation"


DRAFT = [
	{"rule_id": "LC.DRAWDOWN-10", "type_code": "LC.DRAWDOWN", "version": 1, "seq": 10,
		"conditions": [{"field": "amount_bdt", "op": "lte", "value": 5_000_000}], "route_id": "R-LC-HOC", "owner_role": "TREASURY_HEAD", "status": "draft"},
	{"rule_id": "LC.DRAWDOWN-99", "type_code": "LC.DRAWDOWN", "version": 2, "seq": 99, "conditions": [],
		"route_id": "R-LC-DRAW", "owner_role": "TREASURY_HEAD", "status": "draft"},
]


def test_t23_rule_change_goes_to_acting_cfo_and_ceo_and_is_not_live_before_approval(s):
	rc = propose_change(s, "f.haque@butterfly.example", {"type_code": "LC.DRAWDOWN", "rules": DRAFT, "note": "Small drawdowns"}, "rc1")
	assert [x["role"] for x in rc["route"]] == ["CFO", "CEO"]
	t = try_rule(s, {"type_code": "LC.DRAWDOWN", "rules": DRAFT}, {"amount_bdt": 1_000_000, "facility_type": "LTR"})
	assert t["live"]["steps"] == ["check:HEAD_COMMERCIAL", "approve:TREASURY_HEAD"]
	assert t["draft"]["steps"] == ["approve:HEAD_COMMERCIAL"]
	assert code(propose_change, s, "f.haque@butterfly.example", {"type_code": "LC.DRAWDOWN", "rules": DRAFT[:1], "note": ""}, "rc2") == "CATCH_ALL_MISSING"


def test_t24_in_flight_request_keeps_its_route(s):
	r = submit(s, "LC", {**LC_0012, "type_code": "LC.DRAWDOWN", "submission_key": "pin", "routing": {"amount_bdt": 1_000_000, "facility_type": "LTR"}})
	s.rule_list = [{**x, "route_id": "R-LC-HOC"} if x["type_code"] == "LC.DRAWDOWN" else x for x in s.rule_list]
	assert [x["role_code"] for x in s.steps(r["request"]["request_no"])] == ["HEAD_COMMERCIAL", "TREASURY_HEAD"]


def test_t25_no_matching_rule_holds_and_alerts(s):
	s.rule_list = [x for x in s.rule_list if x["type_code"] != "LC.WAIVER"]
	r = submit(s, "LC", {**LC_0012, "type_code": "LC.WAIVER", "submission_key": "nm", "routing": {"checklist_item": "Insurance cover note"}})
	assert r["request"]["status"] == "held_no_route" and s.events[-1]["event_type"] == "request.held_no_route"


def test_t26_ai_raised_request_gets_human_check_first(s):
	s.types = [{**t, "ai_check_role": "COMMERCIAL_MANAGER"} if t["type_code"] == "LC.AMEND.TERMS" else t for t in s.types]
	r = submit(s, "LC", {**LC_0012, "type_code": "LC.AMEND.TERMS", "submission_key": "ai", "source": "ai_agent",
		"agent_id": "doc-check", "routing": {"change_type": "x"}})
	assert [f"{x['kind']}:{x['role']}" for x in r["route"]] == ["check:COMMERCIAL_MANAGER", "approve:HEAD_COMMERCIAL"]


def test_t27_app_reports_not_carried_out_with_reason(s):
	r = submit(s, "LC", {**LC_0012, "type_code": "LC.AMEND.TERMS", "submission_key": "oc", "routing": {"change_type": "x"}})
	no = r["request"]["request_no"]
	decide(s, "p-hoc", open_step(s, no)["step_id"], {"action": "approve"})
	assert code(report_outcome, s, "LC", no, False) == "REASON_REQUIRED"
	report_outcome(s, "LC", no, False, "Bank limit headroom fell")
	assert s.outcomes[0]["carried_out"] is False


def test_withdraw_is_final_and_only_for_owner_app(s):
	no = lc_open(s)["request"]["request_no"]
	assert code(withdraw, s, {"app_code": "APIS"}, no, "x") == "NOT_OWNER"
	withdraw(s, {"app_code": "LC"}, no, "PO cancelled")
	assert s.request(no)["status"] == "withdrawn"


def test_apis_thresholds_between_exclusive_below_inclusive_above():
	rules = [
		{"rule_id": "a", "seq": 10, "conditions": [{"field": "pct", "op": "lte", "value": 3}], "route_id": "ZM"},
		{"rule_id": "b", "seq": 20, "conditions": [{"field": "pct", "op": "between", "value": 3, "value2": 5}], "route_id": "HOS"},
		{"rule_id": "c", "seq": 99, "conditions": [], "route_id": "CEO"},
	]
	assert select_rule(rules, {"pct": 3})["route_id"] == "ZM"
	assert select_rule(rules, {"pct": 5})["route_id"] == "HOS"
	assert select_rule(rules, {"pct": 5.01})["route_id"] == "CEO"
	assert matches({"field": "f", "op": "in", "value": ["a", "b"]}, {"f": "b"})


def test_impact_preview_counts_changed_approvers(s):
	submit(s, "LC", {**LC_0012, "type_code": "LC.DRAWDOWN", "submission_key": "i1", "routing": {"amount_bdt": 1_000_000, "facility_type": "LTR"}})
	submit(s, "LC", {**LC_0012, "type_code": "LC.DRAWDOWN", "submission_key": "i2", "routing": {"amount_bdt": 9_000_000, "facility_type": "LTR"}})
	p = impact_preview(s, {"type_code": "LC.DRAWDOWN", "rules": DRAFT})
	assert p["replayed"] == 2 and p["changed"] == 1


def test_failed_decision_leaves_nothing_behind(s):
	no = lc_open(s)["request"]["request_no"]
	before = (len(s.decision_list), len(s.events))
	st = open_step(s, no)
	assert code(decide, s, "p-co", st["step_id"], {"action": "approve"}) == "NOT_ASSIGNED"
	assert (len(s.decision_list), len(s.events)) == before
