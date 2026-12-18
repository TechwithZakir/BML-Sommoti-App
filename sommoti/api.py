"""Sommoti's defined interface (policy 10, M22) and the approver app's endpoints.

Connected apps call /api/method/sommoti.api.<name> with their own API key (Sommoti App.api_user)
and may touch only their own request types. Approvers call the inbox, decide and tracker
endpoints with their Microsoft sign-in session. Every decision is made here, in the app;
push, email and SMS only alert.
"""

import functools
import json

import frappe

from sommoti.core import SommotiError
from sommoti.core import engine
from sommoti.core.rule_change import impact_preview, propose_change, try_rule
from sommoti.store_frappe import FrappeStore, to_db
from sommoti import stepup


def _respond(fn):
	"""Business refusals become JSON errors with an HTTP status; whatever the engine saved
	in its own transaction (a reassignment) is kept."""
	@functools.wraps(fn)
	def wrapper(*args, **kwargs):
		try:
			return {"ok": True, "data": fn(*args, **kwargs)}
		except SommotiError as e:
			frappe.local.response["http_status_code"] = e.status
			return {"ok": False, "error": e.as_dict()}
	return wrapper


def _load(v):
	return json.loads(v) if isinstance(v, str) else v


REQUIRED = ("type_code", "app_record_id", "requester", "routing", "card", "deep_link", "submission_key")


def _request(v) -> dict:
	r = _load(v) or {}
	missing = [k for k in REQUIRED if not r.get(k) and r.get(k) != {}]
	if missing:
		raise SommotiError("BAD_REQUEST", f"Missing: {', '.join(missing)}", 400)
	return r


def _calling_app() -> str:
	app = frappe.db.get_value("Sommoti App", {"api_user": frappe.session.user, "status": "active"})
	if not app:
		raise SommotiError("APP_UNKNOWN", "This identity is not a connected app", 403)
	return app


def _me() -> str:
	pid = frappe.db.get_value("Sommoti Person", {"user": frappe.session.user, "active": 1})
	if not pid:
		raise SommotiError("NOT_A_PERSON", "Your account is not set up in Sommoti", 403)
	return pid


# ---------------- interface for connected apps ----------------

@frappe.whitelist(methods=["POST"])
@_respond
def submit(request: str | dict):
	r = engine.submit(FrappeStore(), _calling_app(), _request(request))
	return {"request_no": r["request"]["request_no"], "status": r["request"]["status"], "created": r["created"], "route": r["route"]}


@frappe.whitelist(methods=["POST"])
@_respond
def resubmit(request_no: str, request: str | dict):
	r = engine.resubmit(FrappeStore(), _calling_app(), request_no, _request(request))
	return {"request_no": request_no, "revision": r["request"]["revision"], "route": r["route"]}


@frappe.whitelist(methods=["POST"])
@_respond
def withdraw(request_no: str, reason: str):
	return engine.withdraw(FrappeStore(), {"app_code": _calling_app()}, request_no, reason)["status"]


@frappe.whitelist(methods=["POST"])
@_respond
def report_outcome(request_no: str, carried_out: int | bool, reason: str | None = None):
	engine.report_outcome(FrappeStore(), _calling_app(), request_no, bool(int(carried_out)), reason)
	return "recorded"


@frappe.whitelist(methods=["GET"])
@_respond
def status(request_no: str):
	app = _calling_app()
	v = engine.request_view(FrappeStore(), request_no)
	if v["request"]["app_code"] != app:
		raise SommotiError("TYPE_NOT_OWNED", "Not your request", 403)
	r = v["request"]
	return {"request_no": request_no, "status": r["status"], "revision": r["revision"],
		"amount_bdt_approved": engine.current_amount(r), "final_at": r["final_at"]}


@frappe.whitelist(methods=["POST"])
@_respond
def statuses(request_nos: str | list):
	"""Bulk status for the app's nightly agreement check (M22)."""
	app = _calling_app()
	nos = _load(request_nos)
	rows = frappe.get_all("Sommoti Request", filters={"name": ("in", nos), "app_code": app},
		fields=["request_no", "status", "revision", "approved_amount_bdt", "amount_bdt", "app_record_id"])
	return {r.request_no: dict(r) for r in rows}


# ---------------- approver app ----------------

@frappe.whitelist()
@_respond
def inbox(channel: str = "app_web"):
	return engine.inbox(FrappeStore(), _me(), channel)


@frappe.whitelist()
@_respond
def request_detail(request_no: str):
	me = _me()
	v = engine.request_view(FrappeStore(), request_no)
	involved = {v["request"]["requester_id"]} | {x.get("assignee_id") for x in v["steps"]} | {x.get("acting_for_id") for x in v["steps"]} \
		| {x.get("escalated_to_id") for x in v["steps"]}
	if me not in involved and "Internal Audit" not in frappe.get_roles():
		raise SommotiError("NOT_ASSIGNED", "This request is not yours to see", 403)
	return v


@frappe.whitelist(methods=["POST"])
@_respond
def step_up_options(step_ids: str | list, action: str = "approve", amount_bdt: float | None = None):
	ids = _load(step_ids)
	payload = engine.step_up_payload(ids, action, float(amount_bdt) if amount_bdt not in (None, "") else None)
	return {"payload": payload, "options": stepup.authentication_options(_me(), payload)}


def _proof(me: str, ids: list, action: str, amount, assertion):
	if not assertion:
		return None
	payload = engine.step_up_payload(ids, action, amount)
	return stepup.verify(me, payload, _load(assertion))


@frappe.whitelist(methods=["POST"])
@_respond
def decide(step_id: str, action: str, reason: str | None = None, amount_bdt: float | None = None,
		channel: str = "app_web", assertion: str | dict | None = None):
	me = _me()
	amount = float(amount_bdt) if amount_bdt not in (None, "") else None
	proof = _proof(me, [step_id], action, amount if action == "approve_lower" else None, assertion)
	out = engine.decide(FrappeStore(), me, step_id, {"action": action, "reason": reason, "amount_bdt": amount,
		"channel": channel, "step_up": proof})
	_after_final(out["request"])
	return {"request_no": out["request"]["request_no"], "status": out["request"]["status"]}


@frappe.whitelist(methods=["POST"])
@_respond
def batch_approve(step_ids: str | list, channel: str = "app_mobile", assertion: str | dict | None = None):
	me = _me()
	ids = _load(step_ids)
	proof = _proof(me, ids, "approve", None, assertion)
	out = engine.batch_approve(FrappeStore(), me, ids, proof, channel)
	for o in out:
		_after_final(o["request"])
	return [{"request_no": o["request"]["request_no"], "status": o["request"]["status"]} for o in out]


@frappe.whitelist()
@_respond
def tracker():
	return engine.tracker(FrappeStore(), _me())


# ---------------- admin console: rule tester, impact preview, rule change (7.6) ----------------

@frappe.whitelist(methods=["POST"])
@_respond
def test_draft(type_code: str, rules: str | list, routing: str | dict):
	frappe.only_for(["Sommoti Admin"])
	return try_rule(FrappeStore(), {"type_code": type_code, "rules": _load(rules)}, _load(routing))


@frappe.whitelist(methods=["POST"])
@_respond
def submit_rule_change(rule_change: str):
	"""Sends a draft for approval: Acting CFO checks a change to limits or approvers; the CEO approves."""
	frappe.only_for(["Sommoti Admin"])
	rc = frappe.get_doc("Sommoti Rule Change", rule_change)
	draft = {"type_code": rc.type_code, "rules": _load(rc.rules), "note": rc.note,
		"effective_from": frappe.utils.get_datetime(rc.effective_from).isoformat() if rc.effective_from else None}
	s = FrappeStore()
	maker = frappe.db.get_value("Sommoti Person", {"user": frappe.session.user}, "upn")
	res = propose_change(s, maker, draft, f"RC-{rc.name}")
	rc.db_set({"request_no": res["request"]["request_no"], "status": "submitted",
		"impact": json.dumps(impact_preview(s, draft))})
	return {"request_no": res["request"]["request_no"], "route": res["route"]}


def _after_final(r: dict):
	"""Sommoti is its own app for SOMMOTI.RULE.CHANGE: on final approval the draft becomes a new Rule Set."""
	if r["app_code"] != "SMT" or r["status"] not in ("approved", "rejected"):
		return
	rc = frappe.get_doc("Sommoti Rule Change", {"request_no": r["request_no"]})
	if r["status"] == "rejected":
		rc.db_set("status", "rejected")
		return
	from sommoti.core.rule_change import earliest_effective

	s = FrappeStore()
	effective = frappe.utils.get_datetime(rc.effective_from).isoformat() if rc.effective_from else earliest_effective(s)
	version = (frappe.db.sql("select max(version) from `tabSommoti Rule Set` where type_code=%s", rc.type_code)[0][0] or 0) + 1
	rules = [{k: v for k, v in x.items() if k in ("rule_id", "seq", "conditions", "route_id", "owner_role")} for x in _load(rc.rules)]
	rs = frappe.get_doc({"doctype": "Sommoti Rule Set", "type_code": rc.type_code, "version": version,
		"effective_from": to_db("effective_from", effective), "rules": json.dumps(rules), "approved_request_no": r["request_no"],
		"note": rc.note}).insert(ignore_permissions=True)
	rc.db_set({"status": "applied", "applied_rule_set": rs.name})
