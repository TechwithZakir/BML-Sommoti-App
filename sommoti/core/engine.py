"""Sommoti engine. "Sommoti decides; the app acts" (policy Principle 1).

Every public function runs inside store.tx(): a failure leaves nothing behind.
Records are plain dicts whose keys match the DocType fields one to one.
"""

from datetime import datetime, timedelta

from . import FINAL_STATUSES, SommotiError
from .rules import rules_in_force, select_rule, validate_routing
from .working_time import bst_date, step_clock

STEP_UP_THRESHOLD_BDT = 2_500_000  # M6: above BDT 25 lakh
STEP_UP_MAX_AGE = timedelta(minutes=5)  # a proof is at most 5 minutes old
RETURN_LIMIT = 2  # M11: after 2 returns the escalation owner decides


def _iso(d: datetime | None) -> str | None:
	return d.isoformat() if d else None


def _parse(s: str | None) -> datetime | None:
	return datetime.fromisoformat(s.replace("Z", "+00:00")) if s else None


def current_amount(r: dict) -> float | None:
	return r["approved_amount_bdt"] if r.get("approved_amount_bdt") is not None else r.get("amount_bdt")


def _emit(s, r: dict, event_type: str, payload: dict | None = None) -> dict:
	e = {
		"event_id": s.new_id(), "event_type": event_type, "request_no": r["request_no"], "app_code": r["app_code"],
		"type_code": r["type_code"], "app_record_id": r["app_record_id"], "revision": r["revision"],
		"payload": payload or {}, "created_at": _iso(s.now()),
	}
	s.append_event(e)
	return e


# ---------------- role resolution and four eyes (policy 7.4, Principle 2) ----------------

_SCOPE_KEY = {"company": None, "req_zone": "zone", "req_branch": "branch", "req_department": "department", "category": "category"}


def _scope_value(scope: str, routing: dict) -> str:
	key = _SCOPE_KEY[scope]
	return str(routing.get(key) or "") if key else "company"


def _acted_people(s, r: dict) -> set[str]:
	out = set()
	for d in s.decisions(r["request_no"]):
		if d["revision"] != r["revision"]:
			continue
		out.add(d["actor_id"])
		if d.get("acting_for_id"):
			out.add(d["acting_for_id"])
	return out


def _delegation_covers(d: dict, r: dict) -> bool:
	return r["type_code"] in d["type_codes"] and (current_amount(r) or 0) <= d["amount_limit_bdt"]


def resolve_assignee(s, r: dict, role_code: str, scope: str) -> dict:
	"""Who holds a step on the day it opens. Delegation is followed; a holder who is the
	requester or already acted goes to the role's escalation owner. Stops at the CEO."""
	acted = _acted_people(s, r)
	today = bst_date(s.now())
	seen: set[str] = set()
	role, sc, note = role_code, scope, None

	def conflict(p):
		return bool(p) and (p == r["requester_id"] or p in acted)

	while role and role not in seen:
		seen.add(role)
		holders = s.role_holders(role, sc, _scope_value(sc, r["routing"]), today)
		holder = holders[0]["person_id"] if holders else None
		candidate, acting_for = holder, None
		if holder:
			for d in s.delegations_from(holder, s.now()):
				if _delegation_covers(d, r):
					candidate, acting_for = d["delegate_id"], holder
					break
		if candidate and not conflict(candidate) and not conflict(acting_for):
			return {"assignee_id": candidate, "acting_for_id": acting_for, "resolved_role": role, "note": note}
		if acting_for and conflict(candidate) and not conflict(acting_for):
			return {"assignee_id": acting_for, "acting_for_id": None, "resolved_role": role, "note": "delegate excluded by four eyes"}
		note = "four eyes: sent to escalation owner" if holder else "role vacant: sent to escalation owner"
		role_row = s.role(role)
		role = role_row.get("escalation_role") if role_row else None
		sc = "company"
	return {"assignee_id": None, "acting_for_id": None, "resolved_role": role_code, "note": "no person found: HR and Data & IT alerted"}


# ---------------- intake (Developer Manual 5.1 - 5.3) ----------------

def _pick_route(s, type_code: str, routing: dict, at: datetime):
	rule = select_rule(rules_in_force(s.rules(type_code), type_code, at), routing)
	if not rule:
		return None
	route = s.route(rule["route_id"])
	if not route:
		raise SommotiError("ROUTE_MISSING", f"Route {rule['route_id']} not found", 500)
	return rule, route


def _build_steps(s, r: dict, route: dict) -> list[dict]:
	"""M14: an AI-raised request always gets a human check first."""
	rtype = s.request_type(r["type_code"])
	defs = sorted(route["steps"], key=lambda d: d["step_no"])
	if r["source"] == "ai_agent" and rtype.get("ai_check_role") and (not defs or defs[0]["kind"] != "check"):
		defs = [{"step_no": 0, "kind": "check", "role_code": rtype["ai_check_role"], "scope": "company", "sla_class": "standard"}] + defs
	return [
		{
			"step_id": s.new_id(), "request_no": r["request_no"], "revision": r["revision"], "step_no": d["step_no"],
			"kind": d["kind"], "role_code": d["role_code"], "scope": d.get("scope", "company"),
			"assignee_id": None, "acting_for_id": None, "escalated_to_id": None, "escalation_only": False,
			"sla_class": d.get("sla_class", "standard"), "status": "waiting",
			"consulted": d.get("consulted") or [], "informed": d.get("informed") or [],
			"opened_at": None, "due_at": None, "reminder_at": None, "escalate_at": None, "reminded_at": None, "escalated_at": None,
		}
		for d in defs
	]


def _open_step(s, r: dict, st: dict) -> dict:
	res = resolve_assignee(s, r, st["role_code"], st.get("scope", "company"))
	clock = step_clock(s.now(), s.sla_class(st["sla_class"]), s.holidays(), _parse(r.get("decide_by")))
	st.update(
		status="open", assignee_id=res["assignee_id"], acting_for_id=res["acting_for_id"], opened_at=_iso(s.now()),
		due_at=_iso(clock["due_at"]), reminder_at=_iso(clock["reminder_at"]), escalate_at=_iso(clock["escalate_at"]),
	)
	s.update_step(st)
	_emit(s, r, "step.opened", {
		"step_id": st["step_id"], "step_no": st["step_no"], "kind": st["kind"], "role": st["role_code"],
		"resolved_role": res["resolved_role"], "assignee": res["assignee_id"], "acting_for": res["acting_for_id"],
		"due_at": st["due_at"], "note": res["note"], "unassigned": not res["assignee_id"],
		"alert": None if res["assignee_id"] else ["HR", "DATA_IT"],
	})
	return st


def _open_next(s, r: dict) -> dict | None:
	nxt = next((x for x in s.steps(r["request_no"], r["revision"]) if x["status"] == "waiting"), None)
	return _open_step(s, r, nxt) if nxt else None


def _route_summary(s, r: dict) -> list[dict]:
	return [{"step": x["step_no"], "kind": x["kind"], "role": x["role_code"], "assignee": x["assignee_id"]}
		for x in s.steps(r["request_no"], r["revision"])]


def submit(store, app_code: str, inp: dict) -> dict:
	def work(s):
		existing = s.request_by_submission_key(inp["submission_key"])
		if existing:
			return {"request": existing, "created": False, "route": _route_summary(s, existing)}
		rtype = s.request_type(inp["type_code"])
		if not rtype:
			raise SommotiError("TYPE_UNKNOWN", f"Request type {inp['type_code']} is not registered", 400)
		if rtype["app_code"] != app_code:
			raise SommotiError("TYPE_NOT_OWNED", f"{app_code} may not submit {inp['type_code']}", 403)
		amount = validate_routing(rtype, s.routing_fields(rtype["type_code"]), inp)
		requester = s.person_by_upn(inp["requester"])
		if not requester or not requester.get("active"):
			raise SommotiError("REQUESTER_UNKNOWN", "Requester is not an active person in Sommoti", 400)
		source = inp.get("source", "person")
		if source == "ai_agent" and not inp.get("agent_id"):
			raise SommotiError("AGENT_REQUIRED", "agent_id is required for AI-raised requests", 400)
		now = s.now()
		r = {
			"request_no": s.next_request_no(int(bst_date(now)[:4])), "type_code": rtype["type_code"], "app_code": app_code,
			"app_record_id": inp["app_record_id"], "app_revision": inp.get("app_revision", 1), "revision": 1,
			"requester_id": requester["person_id"], "source": source, "agent_id": inp.get("agent_id"),
			"amount_bdt": amount, "approved_amount_bdt": None, "routing": inp["routing"], "card": inp["card"],
			"deep_link": inp["deep_link"], "decide_by": inp.get("decide_by"), "rule_id": None, "rule_version": None,
			"route_id": None, "route_version": None, "config_as_of": _iso(now), "status": "submitted",
			"return_count": 0, "submission_key": inp["submission_key"], "submitted_at": _iso(now), "final_at": None,
		}
		picked = _pick_route(s, rtype["type_code"], inp["routing"], now)
		if not picked:
			r["status"] = "held_no_route"
			s.insert_request(r)
			_emit(s, r, "request.held_no_route", {"alert": ["DATA_IT", "RULE_OWNER"], "within": "PT1H"})
			return {"request": r, "created": True, "route": []}
		rule, route = picked
		r.update(rule_id=rule["rule_id"], rule_version=rule["version"], route_id=route["route_id"],
			route_version=route["version"], status="in_approval")
		s.insert_request(r)
		for st in _build_steps(s, r, route):
			s.insert_step(st)
		_emit(s, r, "request.accepted", {"route": [{"step": x["step_no"], "kind": x["kind"], "role": x["role_code"]}
			for x in s.steps(r["request_no"], r["revision"])]})
		_open_next(s, r)
		return {"request": r, "created": True, "route": _route_summary(s, r)}

	return store.tx(work)


def resubmit(store, app_code: str, request_no: str, inp: dict) -> dict:
	"""New revision after a return; route chosen on the configuration in force at first submission (Principle 5)."""
	def work(s):
		r = s.request(request_no)
		if not r:
			raise SommotiError("NOT_FOUND", f"Request {request_no} not found", 404)
		if r["app_code"] != app_code:
			raise SommotiError("TYPE_NOT_OWNED", "Not your request", 403)
		if r["status"] != "returned":
			raise SommotiError("NOT_RETURNED", "Only a returned request can be resubmitted", 409)
		rtype = s.request_type(r["type_code"])
		amount = validate_routing(rtype, s.routing_fields(r["type_code"]), {**inp, "type_code": r["type_code"]})
		picked = _pick_route(s, r["type_code"], inp["routing"], _parse(r["config_as_of"]))
		if not picked:
			raise SommotiError("NO_ROUTE", "No rule matched on the original configuration", 409)
		rule, route = picked
		r.update(revision=r["revision"] + 1, app_revision=inp.get("app_revision", r["app_revision"] + 1),
			routing=inp["routing"], card=inp["card"], amount_bdt=amount, approved_amount_bdt=None,
			decide_by=inp.get("decide_by") or r.get("decide_by"), status="in_approval", rule_id=rule["rule_id"],
			rule_version=rule["version"], route_id=route["route_id"], route_version=route["version"])
		s.update_request(r)
		for st in _build_steps(s, r, route):
			s.insert_step(st)
		_emit(s, r, "request.accepted", {"resubmitted": True})
		_open_next(s, r)
		return {"request": r, "created": False, "route": _route_summary(s, r)}

	return store.tx(work)


# ---------------- decisions (policy 8.2 - 8.4) ----------------

def step_up_payload(step_ids: list[str], action: str, amount_bdt: float | None = None) -> str:
	"""Canonical text a fingerprint or face challenge is built from (one per decision or batch)."""
	amt = "" if amount_bdt is None else f"{amount_bdt:g}"
	return f"sommoti:v1|{','.join(sorted(step_ids))}|{action}|{amt}"


def step_up_required(s, st: dict, r: dict, actor_id: str | None = None, channel: str = "app_web") -> bool:
	"""M6 as revised on 14 December 2026: every approval made on a phone; and on any device,
	every CEO approval and any approval above BDT 25 lakh."""
	if channel == "app_mobile":
		return True
	if st["role_code"] == "CEO" or (current_amount(r) or 0) > STEP_UP_THRESHOLD_BDT:
		return True
	who = actor_id or st.get("assignee_id")
	if not who:
		return False
	return any(h["person_id"] == who for h in s.role_holders("CEO", "company", "company", bst_date(s.now())))


def _check_proof(s, actor_id: str, proof: dict | None, payload: str) -> None:
	verified = _parse(proof.get("verified_at")) if proof else None
	now = s.now()
	if (not proof or proof.get("person_id") != actor_id or proof.get("payload") != payload or not verified
			or now - verified > STEP_UP_MAX_AGE or verified > now + timedelta(minutes=1)):
		raise SommotiError("STEP_UP_REQUIRED", "Confirm with fingerprint or face to approve this item", 403)


def _authority(s, st: dict, r: dict, actor_id: str) -> str | None:
	"""Who may act on an open step, and on whose authority. Returns acting_for_id."""
	if st.get("escalated_to_id") == actor_id:
		return None
	if st.get("assignee_id") == actor_id:
		if st.get("acting_for_id"):  # delegate: the delegation must still hold now (M9)
			ok = any(d["delegate_id"] == actor_id and _delegation_covers(d, r) for d in s.delegations_from(st["acting_for_id"], s.now()))
			if not ok:
				raise SommotiError("DELEGATION_NOT_VALID", "Your delegation for this item has ended or does not cover it", 403)
		return st.get("acting_for_id")
	if st.get("acting_for_id") == actor_id:
		return None  # the delegator keeps authority
	if st.get("assignee_id"):
		for d in s.delegations_from(st["assignee_id"], s.now()):
			if d["delegate_id"] == actor_id and _delegation_covers(d, r):
				return st["assignee_id"]
	raise SommotiError("NOT_ASSIGNED", "This item is not in your inbox", 403)


def _escalation_owner(s, r: dict, st: dict) -> str | None:
	role_row = s.role(st["role_code"])
	esc = role_row.get("escalation_role") if role_row else None
	return resolve_assignee(s, r, esc, "company")["assignee_id"] if esc else None


def _close_remaining(s, r: dict) -> None:
	for x in s.steps(r["request_no"], r["revision"]):
		if x["status"] in ("waiting", "open"):
			x["status"] = "cancelled"
			s.update_step(x)


def _decide_in_tx(s, actor_id: str, step_id: str, inp: dict, batch_payload: str | None = None) -> dict:
	st = s.step(step_id)
	if not st:
		raise SommotiError("NOT_FOUND", "Step not found", 404)
	r = s.request(st["request_no"])
	if st["status"] != "open" or r["status"] != "in_approval" or st["revision"] != r["revision"]:
		raise SommotiError("STEP_CLOSED", "This item has already been decided or is no longer open", 409)
	acting_for = _authority(s, st, r, actor_id)

	acted = _acted_people(s, r)  # four eyes, checked again at decision time
	if any(p and (p == r["requester_id"] or p in acted) for p in (actor_id, acting_for)):
		raise SommotiError("FOUR_EYES", "You raised this request or already decided a step of it", 409,
			{"reassign": {"step_id": st["step_id"], "to": _escalation_owner(s, r, st), "reason": "FOUR_EYES", "escalation_only": False}})

	rtype = s.request_type(r["type_code"])
	reason = (inp.get("reason") or "").strip() or None
	action = inp["action"]
	if action != "approve" and not reason:
		raise SommotiError("REASON_REQUIRED", "A reason is required to return, reject or lower an amount")
	cur = current_amount(r)
	amount = cur
	asked = inp.get("amount_bdt")
	if asked is not None and cur is not None:
		if asked > cur:
			raise SommotiError("INCREASE_NOT_ALLOWED", "Approvers may lower an amount, never raise it (Principle 6)")
		if asked < cur:
			if rtype.get("amount_editable") != "reduce":
				raise SommotiError("LOWER_NOT_ALLOWED", "This request type does not allow a lower amount")
			if action == "approve":
				action = "approve_lower"
			amount = asked
	if action == "approve_lower" and (amount is None or cur is None or amount >= cur):
		raise SommotiError("LOWER_NOT_ALLOWED", "Give a lower amount to approve at a lower amount")
	if action == "return" and (st.get("escalation_only") or r["return_count"] >= RETURN_LIMIT):
		details = None
		if not st.get("escalation_only"):
			details = {"reassign": {"step_id": st["step_id"], "to": _escalation_owner(s, r, st), "reason": "RETURN_LIMIT", "escalation_only": True}}
		raise SommotiError("RETURN_LIMIT", "Returned twice already: the escalation owner may only approve to continue or reject (M11)", 422, details)

	channel = inp.get("channel", "app_web")
	if action not in ("return", "reject") and step_up_required(s, st, r, actor_id, channel):
		_check_proof(s, actor_id, inp.get("step_up"),
			batch_payload or step_up_payload([st["step_id"]], action, amount if action == "approve_lower" else None))

	d = {
		"decision_id": s.new_id(), "step_id": st["step_id"], "request_no": r["request_no"], "revision": r["revision"],
		"actor_id": actor_id, "acting_for_id": acting_for, "action": action, "amount_bdt": amount, "reason": reason,
		"step_up": bool(inp.get("step_up")), "channel": channel, "decided_at": _iso(s.now()),
	}
	s.insert_decision(d)
	st["status"] = "done"
	s.update_step(st)
	_emit(s, r, "step.decided", {"step_id": st["step_id"], "step_no": st["step_no"], "kind": st["kind"], "action": action,
		"actor": actor_id, "acting_for": acting_for, "reason": reason, "amount_bdt": amount})

	if action in ("approve", "approve_lower"):
		if action == "approve_lower":
			r["approved_amount_bdt"] = amount
			s.update_request(r)
		if not _open_next(s, r):
			lower = r.get("approved_amount_bdt") is not None and r.get("amount_bdt") is not None and r["approved_amount_bdt"] < r["amount_bdt"]
			r["status"] = "approved_lower" if lower else "approved"
			r["final_at"] = _iso(s.now())
			s.update_request(r)
			_emit(s, r, "request.final", {"outcome": r["status"], "amount_bdt_approved": current_amount(r), "decided_at": r["final_at"]})
	elif action == "return":
		r["status"] = "returned"
		r["return_count"] += 1
		s.update_request(r)
		_close_remaining(s, r)
		_emit(s, r, "request.returned", {"reason": reason, "return_count": r["return_count"], "by": actor_id})
	else:
		r["status"] = "rejected"
		r["final_at"] = _iso(s.now())
		s.update_request(r)
		_close_remaining(s, r)
		_emit(s, r, "request.final", {"outcome": "rejected", "reason": reason, "decided_at": r["final_at"]})
	return {"request": r, "decision": d}


def _apply_reassign(store, e: Exception) -> None:
	"""A blocked decision may move the step (four eyes, return limit). The block rolls the
	decision back; the move is saved in its own transaction and logged."""
	re = e.details.get("reassign") if isinstance(e, SommotiError) else None
	if not re:
		return

	def work(s):
		st = s.step(re["step_id"])
		if not st or st["status"] != "open":
			return
		r = s.request(st["request_no"])
		st["escalated_to_id"] = re["to"]
		if re["escalation_only"]:
			st["escalation_only"] = True
			if re["to"]:
				st["assignee_id"], st["acting_for_id"] = re["to"], None
		s.update_step(st)
		_emit(s, r, "step.escalated", {"step_id": st["step_id"], "reason": re["reason"], "to": re["to"],
			"alert": None if re["to"] else ["HR", "DATA_IT"]})

	store.tx(work)


def decide(store, actor_id: str, step_id: str, inp: dict) -> dict:
	try:
		return store.tx(lambda s: _decide_in_tx(s, actor_id, step_id, inp))
	except SommotiError as e:
		_apply_reassign(store, e)
		raise


def batch_approve(store, actor_id: str, step_ids: list[str], step_up: dict | None = None, channel: str = "app_mobile") -> list[dict]:
	"""Batch approval (policy 8.3): one request type, every check passed, one fingerprint or face confirmation."""
	def work(s):
		if len(step_ids) < 2:
			raise SommotiError("BATCH_SIZE", "Select at least two items")
		types = set()
		for sid in step_ids:
			st = s.step(sid)
			if not st:
				raise SommotiError("NOT_FOUND", "Step not found", 404)
			r = s.request(st["request_no"])
			types.add(r["type_code"])
			if any(c["result"] != "pass" for c in r["card"].get("checks", [])):
				raise SommotiError("CHECKS_NOT_PASSED", f"{r['request_no']} has a flagged check; open it on its own")
		if len(types) > 1:
			raise SommotiError("MIXED_TYPES", "A batch must hold one request type")
		payload = step_up_payload(step_ids, "approve")
		return [_decide_in_tx(s, actor_id, sid, {"action": "approve", "step_up": step_up, "channel": channel}, payload) for sid in step_ids]

	return store.tx(work)


# ---------------- withdraw, lapse, outcome, timers ----------------

def withdraw(store, by: dict, request_no: str, reason: str) -> dict:
	def work(s):
		r = s.request(request_no)
		if not r:
			raise SommotiError("NOT_FOUND", "Request not found", 404)
		owner = by.get("app_code") == r["app_code"] if by.get("app_code") else by.get("person_id") == r["requester_id"]
		if not owner:
			raise SommotiError("NOT_OWNER", "Only the requester or its app can withdraw", 403)
		if r["status"] in FINAL_STATUSES:
			raise SommotiError("ALREADY_FINAL", "The request already has a final outcome", 409)
		r["status"], r["final_at"] = "withdrawn", _iso(s.now())
		s.update_request(r)
		_close_remaining(s, r)
		_emit(s, r, "request.withdrawn", {"reason": reason})
		return r

	return store.tx(work)


def lapse_if_due(store, request_no: str) -> dict | None:
	def work(s):
		r = s.request(request_no)
		if not r or r["status"] in FINAL_STATUSES or not r.get("decide_by") or _parse(r["decide_by"]) > s.now():
			return None
		r["status"], r["final_at"] = "lapsed", _iso(s.now())
		s.update_request(r)
		_close_remaining(s, r)
		_emit(s, r, "request.lapsed", {"decide_by": r["decide_by"]})
		return r

	return store.tx(work)


def report_outcome(store, app_code: str, request_no: str, carried_out: bool, reason: str | None = None) -> None:
	"""The connected app reports whether it carried out the approved action (policy 10.3)."""
	def work(s):
		r = s.request(request_no)
		if not r:
			raise SommotiError("NOT_FOUND", "Request not found", 404)
		if r["app_code"] != app_code:
			raise SommotiError("TYPE_NOT_OWNED", "Not your request", 403)
		if r["status"] not in ("approved", "approved_lower"):
			raise SommotiError("NOT_APPROVED", "Only an approved request has an outcome to report", 409)
		if not carried_out and not reason:
			raise SommotiError("REASON_REQUIRED", "Say why the approved action was not carried out")
		s.insert_outcome({"request_no": request_no, "carried_out": carried_out, "reason": reason, "reported_at": _iso(s.now())})
		_emit(s, r, "request.outcome_reported", {"carried_out": carried_out, "reason": reason})

	store.tx(work)


def on_step_timer(store, step_id: str, kind: str) -> dict | None:
	"""Called by the scheduler. Never decides anything (policy 8.5)."""
	def work(s):
		st = s.step(step_id)
		if not st or st["status"] != "open":
			return None
		r = s.request(st["request_no"])
		if kind == "remind" and not st.get("reminded_at"):
			st["reminded_at"] = _iso(s.now())
			s.update_step(st)
			_emit(s, r, "step.reminded", {"step_id": step_id, "to": st["assignee_id"], "ceo_digest": st["role_code"] == "CEO"})
		if kind == "escalate" and not st.get("escalated_at") and st.get("escalate_at"):
			owner = _escalation_owner(s, r, st)
			st["escalated_at"], st["escalated_to_id"] = _iso(s.now()), owner
			s.update_step(st)
			_emit(s, r, "step.escalated", {"step_id": step_id, "to": owner, "reason": "SLA", "sms": True})
		return st

	return store.tx(work)


# ---------------- read models ----------------

def inbox(s, person_id: str, channel: str = "app_web") -> list[dict]:
	delegators = s.delegations_to(person_id, s.now())
	ids = [person_id] + [d["delegator_id"] for d in delegators]
	items = []
	now = s.now()
	for st in s.open_steps_for_people(ids):
		r = s.request(st["request_no"])
		if st.get("escalated_to_id") == person_id:
			via = "escalation"
		elif st.get("assignee_id") == person_id:
			via = "delegation" if st.get("acting_for_id") else "own"
		elif st.get("acting_for_id") == person_id:
			via = "delegator_view"
		else:
			d = next((x for x in delegators if x["delegator_id"] == st.get("assignee_id")), None)
			if not d or not _delegation_covers(d, r):
				continue  # T22
			via = "delegation"
		due = _parse(st.get("due_at"))
		items.append({
			"step_id": st["step_id"], "request_no": r["request_no"], "type_code": r["type_code"], "app_code": r["app_code"],
			"title": r["card"]["title"], "amount_bdt": current_amount(r), "kind": st["kind"], "role": st["role_code"],
			"due_at": st.get("due_at"), "overdue": bool(due and due < now),
			"all_checks_passed": all(c["result"] == "pass" for c in r["card"].get("checks", [])),
			"via": via, "needs_step_up": step_up_required(s, st, r, person_id, channel),
			"escalation_only": bool(st.get("escalation_only")), "card": r["card"],
		})
	# Newest SLA breach first, then earliest due (policy 9.1).
	return sorted(items, key=lambda i: (not i["overdue"], i["due_at"] or ""))


def request_view(s, request_no: str) -> dict:
	r = s.request(request_no)
	if not r:
		raise SommotiError("NOT_FOUND", "Request not found", 404)
	return {"request": r, "steps": s.steps(request_no), "decisions": s.decisions(request_no)}


def tracker(s, person_id: str) -> list[dict]:
	out = []
	for r in s.requests_by_requester(person_id):
		cur = next((x for x in s.steps(r["request_no"], r["revision"]) if x["status"] == "open"), None)
		out.append({"request_no": r["request_no"], "type_code": r["type_code"], "title": r["card"]["title"],
			"status": r["status"], "revision": r["revision"], "held_by": cur["assignee_id"] if cur else None,
			"held_since": cur["opened_at"] if cur else None, "due_at": cur["due_at"] if cur else None, "deep_link": r["deep_link"]})
	return out
