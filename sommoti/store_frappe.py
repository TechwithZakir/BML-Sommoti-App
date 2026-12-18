"""The engine's Store, implemented over Sommoti DocTypes.

Times: the engine works in timezone-aware UTC ISO strings. Frappe Datetime fields hold
naive Bangladesh time (System Settings time zone Asia/Dhaka), so values are converted
on the way in and out.
"""

import json
import uuid
from datetime import datetime

import frappe

from sommoti.core.working_time import BST, UTC

DT_FIELDS = {"decide_by", "config_as_of", "submitted_at", "final_at", "opened_at", "due_at", "reminder_at", "escalate_at",
	"reminded_at", "escalated_at", "decided_at", "created_at", "reported_at", "valid_from", "valid_to", "revoked_at", "effective_from"}
JSON_FIELDS = {"routing", "card", "consulted", "informed", "payload", "type_codes", "rules", "conditions"}
BOOL_FIELDS = {"escalation_only", "step_up", "carried_out", "active", "decide_by_required", "required"}
META = {"name", "owner", "creation", "modified", "modified_by", "docstatus", "idx", "doctype", "parent", "parentfield",
	"parenttype", "chain_seq", "prev_hash", "row_hash", "locked_ref", "_user_tags", "_comments", "_assign", "_liked_by", "_seen"}


def to_db(key: str, v):
	if v is None:
		return None
	if key in DT_FIELDS and isinstance(v, str):
		return datetime.fromisoformat(v.replace("Z", "+00:00")).astimezone(BST).replace(tzinfo=None)
	if key in JSON_FIELDS and not isinstance(v, str):
		return json.dumps(v, ensure_ascii=False)
	if key in BOOL_FIELDS:
		return 1 if v else 0
	return v


def from_db(key: str, v):
	if key in DT_FIELDS:
		if not v:
			return None
		if isinstance(v, str):
			v = datetime.fromisoformat(v)
		return v.replace(tzinfo=BST).astimezone(UTC).isoformat()
	if key in JSON_FIELDS:
		return json.loads(v) if isinstance(v, str) and v else (v if v is not None else ([] if key in ("consulted", "informed") else None))
	if key in BOOL_FIELDS:
		return bool(v)
	return v


def as_dict(row) -> dict:
	d = {k: from_db(k, v) for k, v in dict(row).items() if k not in META}
	# MariaDB keeps currency NOT NULL: a flag tells "no lower amount approved" from zero.
	if "amount_lowered" in d:
		if not d.pop("amount_lowered"):
			d["approved_amount_bdt"] = None
	return d


class FrappeStore:
	def __init__(self, clock: datetime | None = None):
		self.clock = clock

	# infrastructure
	def now(self) -> datetime:
		return self.clock or datetime.now(UTC)

	def new_id(self) -> str:
		return uuid.uuid4().hex

	def tx(self, work):
		sp = "smt_" + uuid.uuid4().hex[:10]
		frappe.db.savepoint(sp)
		try:
			return work(self)
		except Exception:
			frappe.db.rollback(save_point=sp)
			raise

	# configuration
	def app(self, code):
		row = frappe.db.get_value("Sommoti App", code, ["app_code", "app_name", "status"], as_dict=True)
		return as_dict(row) if row else None

	def request_type(self, code):
		row = frappe.db.get_value("Sommoti Request Type", code, "*", as_dict=True)
		return as_dict(row) if row else None

	def routing_fields(self, code):
		rows = frappe.get_all("Sommoti Routing Field", filters={"parent": code, "parenttype": "Sommoti Request Type"},
			fields=["field_code", "data_type", "required", "enum_values"], order_by="idx")
		out = []
		for r in rows:
			d = as_dict(r)
			d["type_code"] = code
			d["enum_values"] = [x.strip() for x in (r.enum_values or "").splitlines() if x.strip()] or None
			out.append(d)
		return out

	def rules(self, code):
		"""Flattens the type's rule sets. A set is in force from its effective_from until the next set's."""
		sets = frappe.get_all("Sommoti Rule Set", filters={"type_code": code}, fields=["version", "effective_from", "rules"],
			order_by="effective_from asc, version asc")
		out = []
		for i, st in enumerate(sets):
			start = from_db("effective_from", st.effective_from)
			end = from_db("effective_from", sets[i + 1].effective_from) if i + 1 < len(sets) else None
			for r in json.loads(st.rules):
				out.append({**r, "type_code": code, "version": st.version, "effective_from": start, "effective_to": end,
					"status": "live"})
		return out

	def route(self, route_id, version=None):
		filters = {"route_id": route_id}
		if version is not None:
			filters["version"] = version
		names = frappe.get_all("Sommoti Route", filters=filters, fields=["name"], order_by="version desc", limit=1)
		if not names:
			return None
		doc = frappe.get_cached_doc("Sommoti Route", names[0].name)
		lines = lambda t: [x.strip() for x in (t or "").splitlines() if x.strip()]
		return {"route_id": doc.route_id, "version": doc.version, "name": doc.route_name, "steps": [
			{"step_no": s.step_no, "kind": s.kind, "role_code": s.role_code, "scope": s.scope or "company", "mode": s.mode or "one",
				"sla_class": s.sla_class or "standard", "consulted": lines(s.consulted), "informed": lines(s.informed)}
			for s in doc.steps]}

	def sla_class(self, code):
		r = frappe.get_cached_doc("Sommoti SLA Class", code)
		return {"code": r.code, "unit": r.unit, "duration": r.duration, "reminder_at": r.reminder_at,
			"escalate_after": None if r.never_escalate else r.escalate_after}

	def role(self, code):
		row = frappe.db.get_value("Sommoti Role", code, ["role_code", "name_en", "name_bn", "escalation_role"], as_dict=True)
		return dict(row) if row else None

	def holidays(self):
		return {str(d) for d in frappe.get_all("Sommoti Holiday", pluck="holiday_date")}

	# people
	def person(self, pid):
		row = frappe.db.get_value("Sommoti Person", pid, ["person_id", "upn", "full_name", "active", "user"], as_dict=True)
		return as_dict(row) if row else None

	def person_by_upn(self, upn):
		name = frappe.db.get_value("Sommoti Person", {"upn": upn.lower()})
		return self.person(name) if name else None

	def role_holders(self, role_code, scope_type, scope_value, on_date):
		rows = frappe.db.sql("""select h.role_code, h.scope_type, h.scope_value, h.person_id, h.valid_from, h.valid_to
			from `tabSommoti Role Holder` h join `tabSommoti Person` p on p.name = h.person_id and p.active = 1
			where role_code=%s and scope_type=%s and scope_value=%s and valid_from<=%s and (valid_to is null or valid_to>=%s)
			order by valid_from desc""", (role_code, scope_type, scope_value, on_date, on_date), as_dict=True)
		return [dict(r) for r in rows]

	def _delegations(self, field, pid, at):
		at_db = to_db("valid_from", at.isoformat())
		rows = frappe.get_all("Sommoti Delegation", fields=["*"], filters={field: pid, "valid_from": ("<=", at_db),
			"valid_to": (">", at_db), "revoked_at": ("is", "not set")})
		return [as_dict(r) for r in rows]

	def delegations_from(self, pid, at):
		return self._delegations("delegator_id", pid, at)

	def delegations_to(self, pid, at):
		return self._delegations("delegate_id", pid, at)

	# requests
	def request_by_submission_key(self, key):
		name = frappe.db.get_value("Sommoti Request", {"submission_key": key})
		return self.request(name) if name else None

	def request(self, no):
		row = frappe.db.get_value("Sommoti Request", no, "*", as_dict=True, for_update=True)
		return as_dict(row) if row else None

	def next_request_no(self, year):
		key = f"SM-{year}-"
		frappe.db.sql("select name from `tabSeries` where name=%s for update", key)
		from frappe.model.naming import getseries

		return key + getseries(key, 6)

	def _write(self, doctype, values, insert):
		clean = {k: to_db(k, v) for k, v in values.items()}
		if doctype == "Sommoti Request":
			clean["amount_lowered"] = int(values.get("approved_amount_bdt") is not None)
		numeric = {f.fieldname for f in frappe.get_meta(doctype).fields if f.fieldtype in ("Int", "Float", "Currency", "Check")}
		clean = {k: (0 if v is None and k in numeric else v) for k, v in clean.items()}
		if insert:
			frappe.get_doc({"doctype": doctype, **clean}).insert(ignore_permissions=True)
		else:
			key = {"Sommoti Request": "request_no", "Sommoti Step": "step_id"}[doctype]
			frappe.db.set_value(doctype, values[key], {k: v for k, v in clean.items() if k != key}, update_modified=True)

	def insert_request(self, r):
		self._write("Sommoti Request", r, True)

	def update_request(self, r):
		self._write("Sommoti Request", r, False)

	def steps(self, request_no, revision=None):
		filters = {"request_no": request_no}
		if revision is not None:
			filters["revision"] = revision
		return [as_dict(r) for r in frappe.get_all("Sommoti Step", filters=filters, fields=["*"], order_by="revision asc, step_no asc")]

	def step(self, sid):
		row = frappe.db.get_value("Sommoti Step", sid, "*", as_dict=True, for_update=True)
		return as_dict(row) if row else None

	def insert_step(self, st):
		self._write("Sommoti Step", st, True)

	def update_step(self, st):
		self._write("Sommoti Step", st, False)

	def open_steps_for_people(self, ids):
		if not ids:
			return []
		rows = frappe.db.sql("""select * from `tabSommoti Step` where status='open'
			and (assignee_id in %(ids)s or acting_for_id in %(ids)s or escalated_to_id in %(ids)s)""", {"ids": tuple(ids)}, as_dict=True)
		return [as_dict(r) for r in rows]

	def decisions(self, request_no):
		return [as_dict(r) for r in frappe.get_all("Sommoti Decision", filters={"request_no": request_no}, fields=["*"], order_by="chain_seq asc")]

	def insert_decision(self, d):
		self._write("Sommoti Decision", d, True)

	def append_event(self, e):
		self._write("Sommoti Event", e, True)
		if e["app_code"] and e["app_code"] != "SMT":
			frappe.get_doc({"doctype": "Sommoti Delivery", "event_id": e["event_id"], "app_code": e["app_code"],
				"status": "pending", "attempts": 0}).insert(ignore_permissions=True)

	def insert_outcome(self, o):
		self._write("Sommoti Outcome", o, True)

	def requests_by_requester(self, pid):
		return [as_dict(r) for r in frappe.get_all("Sommoti Request", filters={"requester_id": pid}, fields=["*"], order_by="creation desc", limit=200)]

	def requests_since(self, type_code, since):
		return [as_dict(r) for r in frappe.get_all("Sommoti Request", fields=["*"],
			filters={"type_code": type_code, "submitted_at": (">=", to_db("submitted_at", since.isoformat()))})]
