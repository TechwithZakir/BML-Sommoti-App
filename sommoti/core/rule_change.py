"""Admin console: rule tester, 90-day impact preview and the SOMMOTI.RULE.CHANGE route (policy 7.6, M10).

Drafts never affect live routing. A change goes live only after CEO approval, from the
next working day at the earliest, never back-dated.
"""

import json
from datetime import timedelta

from . import SommotiError
from .engine import submit
from .rules import assert_catch_all, rules_in_force, select_rule
from .working_time import bst_date, bst_instant, nth_working_day_after

_EPOCH = "1970-01-01T00:00:00+00:00"


def _as_live(rules):
	return [{**r, "status": "live", "effective_from": _EPOCH, "effective_to": None} for r in rules]


def _approver_set(s, rules, extra_routes, routing, at) -> list[str]:
	type_code = rules[0]["type_code"] if rules else ""
	rule = select_rule(rules_in_force(rules, type_code, at), routing)
	if not rule:
		return ["(no route)"]
	route = next((r for r in extra_routes if r["route_id"] == rule["route_id"]), None) or s.route(rule["route_id"])
	return [f"{x['kind']}:{x['role_code']}" for x in (route or {}).get("steps", [])]


def try_rule(s, draft: dict, routing: dict) -> dict:
	"""One test request against the live and the draft matrix (Figure 5)."""
	now = s.now()
	live = rules_in_force(s.rules(draft["type_code"]), draft["type_code"], now)
	draft_rules = _as_live(draft["rules"])
	return {
		"live": {"rule": (select_rule(live, routing) or {}).get("rule_id"), "steps": _approver_set(s, live, [], routing, now)},
		"draft": {"rule": (select_rule(draft_rules, routing) or {}).get("rule_id"),
			"steps": _approver_set(s, draft_rules, draft.get("routes") or [], routing, now)},
	}


def impact_preview(s, draft: dict, days: int = 90) -> dict:
	since = s.now() - timedelta(days=days)
	past = s.requests_since(draft["type_code"], since)
	draft_rules = _as_live(draft["rules"])
	changed = []
	for r in past:
		at = r["submitted_at"]
		from datetime import datetime
		frm = _approver_set(s, s.rules(draft["type_code"]), [], r["routing"], datetime.fromisoformat(at))
		to = _approver_set(s, draft_rules, draft.get("routes") or [], r["routing"], s.now())
		if frm != to:
			changed.append({"request_no": r["request_no"], "from": frm, "to": to})
	groups: dict[str, int] = {}
	for c in changed:
		k = f"{' > '.join(c['from'])}  =>  {' > '.join(c['to'])}"
		groups[k] = groups.get(k, 0) + 1
	return {"replayed": len(past), "changed": len(changed), "groups": groups, "sample": changed[:20]}


def touches_limits_or_approvers(current: list[dict], draft: list[dict]) -> bool:
	def key(r):
		return f"{r['seq']}|{json.dumps(r.get('conditions') or [], sort_keys=True)}|{r['route_id']}"

	live = {key(r) for r in current if r["status"] == "live"}
	return len(draft) != len(live) or any(key(r) not in live for r in draft)


def earliest_effective(s) -> str:
	return bst_instant(nth_working_day_after(bst_date(s.now()), 1, s.holidays())).isoformat()


def propose_change(store, maker_upn: str, draft: dict, submission_key: str) -> dict:
	assert_catch_all(draft["rules"])
	earliest = earliest_effective(store)
	effective = draft.get("effective_from") or earliest
	if effective < earliest:
		raise SommotiError("EFFECTIVE_TOO_EARLY", "A rule change takes effect from the next working day at the earliest, never back-dated")
	impact = impact_preview(store, draft)
	changes = touches_limits_or_approvers(store.rules(draft["type_code"]), draft["rules"])
	return submit(store, "SMT", {
		"type_code": "SOMMOTI.RULE.CHANGE", "app_record_id": f"RC-{draft['type_code']}", "app_revision": 1,
		"requester": maker_upn, "source": "person",
		"routing": {"changes_limits_or_approvers": changes, "target_type": draft["type_code"]},
		"card": {
			"title": f"Matrix change · {draft['type_code']}",
			"fields": [{"label": "Change", "value": draft.get("note", "")}, {"label": "Effective from", "value": effective},
				{"label": "Impact (90 days)", "value": f"{impact['changed']} of {impact['replayed']} requests would route differently"}],
			"checks": [{"name": "Catch-all rule present", "result": "pass"}, {"name": "Impact preview run", "result": "pass"}],
			"attachments": [],
		},
		"deep_link": f"/app/sommoti-rule-change/{draft['type_code']}",
		"submission_key": submission_key,
	})


def approved_rules(s, draft: dict, effective_from: str) -> tuple[list[dict], list[dict]]:
	"""On final CEO approval: the live rules to close and the new version to insert.
	Rule versions are insert-only: old rows get an end date through a new version record, never an edit."""
	live = s.rules(draft["type_code"])
	closing = [{**r, "effective_to": effective_from} for r in live if r["status"] == "live" and not r.get("effective_to")]
	next_version = max([0] + [r["version"] for r in live]) + 1
	new = [{**r, "version": next_version, "status": "live", "effective_from": effective_from, "effective_to": None} for r in draft["rules"]]
	return closing, new
