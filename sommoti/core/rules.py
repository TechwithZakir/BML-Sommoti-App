"""Matrix rules: operators, rules in force, first match wins (policy 7.2)."""

import math
from datetime import datetime

from . import SommotiError


def _num(v) -> float:
	if isinstance(v, bool):
		return math.nan
	if isinstance(v, (int, float)):
		return float(v)
	if isinstance(v, str) and v.strip():
		try:
			return float(v)
		except ValueError:
			return math.nan
	return math.nan


def matches(c: dict, routing: dict) -> bool:
	"""`between` is exclusive below and inclusive above, as in "3% < change <= 5%" (APIS 8.8)."""
	v = routing.get(c["field"])
	op = c["op"]
	if op == "any":
		return True
	if op == "eq":
		return v == c.get("value") or str(v) == str(c.get("value"))
	if op == "in":
		return isinstance(c.get("value"), list) and str(v) in [str(x) for x in c["value"]]
	if op in ("lt", "lte", "gt", "gte", "between"):
		a, b = _num(v), _num(c.get("value"))
		if math.isnan(a) or math.isnan(b):
			return False
		if op == "lt":
			return a < b
		if op == "lte":
			return a <= b
		if op == "gt":
			return a > b
		if op == "gte":
			return a >= b
		c2 = _num(c.get("value2"))
		return not math.isnan(c2) and b < a <= c2
	if op == "is_true":
		return v is True or v == "true"
	if op == "is_false":
		return v is False or v == "false"
	return False


def _ts(s: str | None) -> float | None:
	if not s:
		return None
	return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def rules_in_force(rules: list[dict], type_code: str, at: datetime) -> list[dict]:
	"""Drafts never route (policy 7.6)."""
	t = at.timestamp()
	out = []
	for r in rules:
		if r["type_code"] != type_code or r["status"] == "draft":
			continue
		start, end = _ts(r.get("effective_from")), _ts(r.get("effective_to"))
		if start is not None and start > t:
			continue
		if end is not None and t >= end:
			continue
		out.append(r)
	return sorted(out, key=lambda r: r["seq"])


def select_rule(rules: list[dict], routing: dict) -> dict | None:
	for r in rules:
		if all(matches(c, routing) for c in r.get("conditions") or []):
			return r
	return None


def assert_catch_all(rules: list[dict]) -> None:
	ordered = sorted(rules, key=lambda r: r["seq"])
	last = ordered[-1] if ordered else None
	if not last or not all(c["op"] == "any" for c in last.get("conditions") or []):
		raise SommotiError("CATCH_ALL_MISSING", "The last rule of every request type must match everything")


def validate_routing(rtype: dict, fields: list[dict], inp: dict) -> float | None:
	"""Intake validation of routing fields (Developer Manual 5.1). Returns the BDT amount, if any."""
	routing = inp.get("routing") or {}
	for f in fields:
		v = routing.get(f["field_code"])
		if v is None or v == "":
			if f.get("required"):
				raise SommotiError("FIELD_REQUIRED", f"Routing field {f['field_code']} is required", 400, {"field": f["field_code"]})
			continue
		dt = f["data_type"]
		ok = True
		if dt == "amount_bdt":
			ok = not math.isnan(_num(v)) and _num(v) >= 0
		elif dt == "percent":
			ok = not math.isnan(_num(v))
		elif dt == "bool":
			ok = isinstance(v, bool) or v in ("true", "false")
		elif dt == "date":
			try:
				datetime.fromisoformat(str(v).replace("Z", "+00:00"))
			except ValueError:
				ok = False
		elif dt == "enum":
			ok = not f.get("enum_values") or str(v) in f["enum_values"]
		if not ok:
			raise SommotiError("FIELD_TYPE", f"Routing field {f['field_code']} must be {dt}", 400, {"field": f["field_code"]})
	if rtype.get("decide_by_required") and not inp.get("decide_by"):
		raise SommotiError("FIELD_REQUIRED", "decide_by is required for this request type", 400)
	amount = routing.get("amount_bdt")
	return None if amount is None else round(_num(amount), 2)
