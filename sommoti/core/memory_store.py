"""In-memory Store for tests and the rule tester. FrappeStore implements the same methods over DocTypes."""

import copy
import uuid
from datetime import datetime

from .working_time import UTC


class MemoryStore:
	def __init__(self):
		self.clock = datetime(2027, 1, 6, 4, 0, tzinfo=UTC)  # Wed 6 Jan 2027, 10:00 BST
		self.apps, self.slas, self.roles, self.types, self.fields = [], [], [], [], []
		self.routes, self.rule_list, self.holiday_list, self.people, self.holders = [], [], [], [], []
		self.delegations, self.requests, self.step_list, self.decision_list = [], [], [], []
		self.events, self.outcomes = [], []
		self._seq: dict[int, int] = {}

	# infrastructure
	def now(self) -> datetime:
		return self.clock

	def new_id(self) -> str:
		return uuid.uuid4().hex

	def tx(self, work):
		"""All or nothing: restore a snapshot if the work raises."""
		snap = copy.deepcopy({k: v for k, v in self.__dict__.items() if k != "clock"})
		try:
			return work(self)
		except Exception:
			self.__dict__.update(snap)
			raise

	# configuration
	def app(self, code):
		return next((a for a in self.apps if a["app_code"] == code), None)

	def request_type(self, code):
		return next((t for t in self.types if t["type_code"] == code), None)

	def routing_fields(self, code):
		return [f for f in self.fields if f["type_code"] == code]

	def rules(self, code):
		return [r for r in self.rule_list if r["type_code"] == code]

	def route(self, route_id, version=None):
		found = [r for r in self.routes if r["route_id"] == route_id and (version is None or r["version"] == version)]
		return max(found, key=lambda r: r["version"]) if found else None

	def sla_class(self, code):
		return next(x for x in self.slas if x["code"] == code)

	def role(self, code):
		return next((r for r in self.roles if r["role_code"] == code), None)

	def holidays(self):
		return set(self.holiday_list)

	# people
	def person(self, pid):
		return next((p for p in self.people if p["person_id"] == pid), None)

	def person_by_upn(self, upn):
		return next((p for p in self.people if p["upn"].lower() == upn.lower()), None)

	def role_holders(self, role_code, scope_type, scope_value, on_date):
		return [h for h in self.holders if h["role_code"] == role_code and h["scope_type"] == scope_type
			and h["scope_value"] == scope_value and h["valid_from"] <= on_date and (not h.get("valid_to") or on_date <= h["valid_to"])]

	def _live_delegation(self, d, at):
		iso = at.isoformat()
		return not d.get("revoked_at") and d["valid_from"] <= iso < d["valid_to"]

	def delegations_from(self, pid, at):
		return [d for d in self.delegations if d["delegator_id"] == pid and self._live_delegation(d, at)]

	def delegations_to(self, pid, at):
		return [d for d in self.delegations if d["delegate_id"] == pid and self._live_delegation(d, at)]

	# requests
	def request_by_submission_key(self, key):
		return next((r for r in self.requests if r["submission_key"] == key), None)

	def request(self, no):
		return next((r for r in self.requests if r["request_no"] == no), None)

	def next_request_no(self, year):
		self._seq[year] = self._seq.get(year, 0) + 1
		return f"SM-{year}-{self._seq[year]:06d}"

	def insert_request(self, r):
		self.requests.append(r)

	def update_request(self, r):
		pass  # same object

	def steps(self, request_no, revision=None):
		out = [x for x in self.step_list if x["request_no"] == request_no and (revision is None or x["revision"] == revision)]
		return sorted(out, key=lambda x: (x["revision"], x["step_no"]))

	def step(self, sid):
		return next((x for x in self.step_list if x["step_id"] == sid), None)

	def insert_step(self, st):
		self.step_list.append(st)

	def update_step(self, st):
		pass

	def open_steps_for_people(self, ids):
		ids = set(ids)
		return [x for x in self.step_list if x["status"] == "open"
			and (x.get("assignee_id") in ids or x.get("acting_for_id") in ids or x.get("escalated_to_id") in ids)]

	def decisions(self, request_no):
		return [d for d in self.decision_list if d["request_no"] == request_no]

	def insert_decision(self, d):
		self.decision_list.append(d)

	def append_event(self, e):
		self.events.append(e)

	def insert_outcome(self, o):
		self.outcomes.append(o)

	def requests_by_requester(self, pid):
		return [r for r in self.requests if r["requester_id"] == pid]

	def requests_since(self, type_code, since):
		return [r for r in self.requests if r["type_code"] == type_code and r["submitted_at"] >= since.isoformat()]
