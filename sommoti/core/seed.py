"""Launch configuration: the LC matrix (LC paper 12.2, A3) and Sommoti's own rule-change type.

The fixture files in sommoti/fixtures load the same rows into the Frappe site.
Rule changes are checked by the Acting CFO (M10 as revised on 14 December 2026).
"""

import copy

from .memory_store import MemoryStore

FROM = "2026-12-01T00:00:00+00:00"

APPS = [
	{"app_code": "SMT", "name": "Sommoti (rule changes)", "status": "active"},
	{"app_code": "LC", "name": "Nongor — LC Management App", "status": "active"},
	{"app_code": "HK", "name": "Halkhata", "status": "planned"},
	{"app_code": "TRS", "name": "Treasury solution", "status": "planned"},
	{"app_code": "APIS", "name": "APIS", "status": "planned"},
	{"app_code": "CPCM", "name": "CPCM", "status": "planned"},
]

SLA = [
	{"code": "standard", "unit": "working_day", "duration": 1, "reminder_at": 1, "escalate_after": 1},
	{"code": "ceo", "unit": "working_day", "duration": 1, "reminder_at": 1, "escalate_after": None},
	{"code": "fast_track", "unit": "clock_hour", "duration": 4, "reminder_at": 3, "escalate_after": 0},
	{"code": "promotion", "unit": "working_day", "duration": 0, "reminder_at": 5, "escalate_after": None},
]

ROLES = [
	{"role_code": "CEO", "name_en": "CEO & Managing Director", "name_bn": "সিইও ও ব্যবস্থাপনা পরিচালক", "escalation_role": None},
	{"role_code": "HEAD_COMMERCIAL", "name_en": "Head of Commercial", "name_bn": "কমার্শিয়াল প্রধান", "escalation_role": "CEO"},
	{"role_code": "COMMERCIAL_MANAGER", "name_en": "Commercial Manager", "name_bn": "কমার্শিয়াল ম্যানেজার", "escalation_role": "HEAD_COMMERCIAL"},
	{"role_code": "TREASURY_HEAD", "name_en": "Treasury Head", "name_bn": "ট্রেজারি প্রধান", "escalation_role": "CFO"},
	{"role_code": "CFO", "name_en": "Chief Financial Officer (acting)", "name_bn": "প্রধান আর্থিক কর্মকর্তা (ভারপ্রাপ্ত)", "escalation_role": "CEO"},
	{"role_code": "PROCUREMENT_HEAD", "name_en": "Head of Procurement", "name_bn": "প্রকিউরমেন্ট প্রধান", "escalation_role": "CEO"},
	{"role_code": "INTERNAL_AUDIT", "name_en": "Internal Audit", "name_bn": "অভ্যন্তরীণ নিরীক্ষা", "escalation_role": None},
]


def _type(code, app, en, bn, editable="none"):
	return {"type_code": code, "app_code": app, "name_en": en, "name_bn": bn, "amount_editable": editable,
		"decide_by_required": False, "ai_check_role": None, "version": 1}


TYPES = [
	_type("LC.OPEN", "LC", "LC opening", "এলসি খোলা"),
	_type("LC.AMEND.VALUE", "LC", "Amendment increasing value or tenor", "মূল্য বা মেয়াদ বৃদ্ধির সংশোধনী"),
	_type("LC.AMEND.TERMS", "LC", "Amendment without value change", "মূল্য অপরিবর্তিত সংশোধনী"),
	_type("LC.DISCREPANCY", "LC", "Acceptance of discrepant documents", "অসঙ্গতিপূর্ণ ডকুমেন্ট গ্রহণ"),
	_type("LC.DRAWDOWN", "LC", "Drawdown request (LTR, UPAS, time loan)", "ড্রডাউন অনুরোধ", "reduce"),
	_type("LC.WAIVER", "LC", "Checklist waiver", "চেকলিস্ট মওকুফ"),
	_type("LC.CLOSE", "LC", "LC cancellation or closure", "এলসি বাতিল বা সমাপ্তি"),
	_type("SOMMOTI.RULE.CHANGE", "SMT", "Change to an approval matrix", "অনুমোদন ম্যাট্রিক্স পরিবর্তন"),
]


def _f(t, code, dt, required=True, enum=None):
	return {"type_code": t, "field_code": code, "data_type": dt, "required": required, "enum_values": enum}


FIELDS = [
	_f("LC.OPEN", "amount_bdt", "amount_bdt"), _f("LC.OPEN", "bank", "text"),
	_f("LC.OPEN", "tenor", "enum", True, ["sight", "usance", "upas", "deferred"]),
	_f("LC.AMEND.VALUE", "amount_bdt", "amount_bdt"), _f("LC.AMEND.VALUE", "tenor_change", "bool"),
	_f("LC.AMEND.TERMS", "change_type", "text"),
	_f("LC.DISCREPANCY", "amount_bdt", "amount_bdt"), _f("LC.DISCREPANCY", "discrepancy_type", "text"),
	_f("LC.DRAWDOWN", "amount_bdt", "amount_bdt"), _f("LC.DRAWDOWN", "facility_type", "enum", True, ["LTR", "UPAS", "TIME_LOAN"]),
	_f("LC.WAIVER", "checklist_item", "text"),
	_f("LC.CLOSE", "close_type", "enum", True, ["cancel", "close"]),
	_f("SOMMOTI.RULE.CHANGE", "changes_limits_or_approvers", "bool"), _f("SOMMOTI.RULE.CHANGE", "target_type", "text"),
]


def _step(no, kind, role, sla="standard", **extra):
	return {"step_no": no, "kind": kind, "role_code": role, "scope": "company", "mode": "one", "sla_class": sla, **extra}


ROUTES = [
	{"route_id": "R-LC-CEO", "version": 1, "name": "Commercial check, Treasury confirm, CEO approve",
		"steps": [_step(1, "check", "HEAD_COMMERCIAL"), _step(2, "confirm", "TREASURY_HEAD"), _step(3, "approve", "CEO", "ceo")]},
	{"route_id": "R-LC-HOC", "version": 1, "name": "Head of Commercial approves", "steps": [_step(1, "approve", "HEAD_COMMERCIAL")]},
	{"route_id": "R-LC-DISC", "version": 1, "name": "Head of Commercial approves, Procurement consulted",
		"steps": [_step(1, "approve", "HEAD_COMMERCIAL", consulted=["PROCUREMENT_HEAD"])]},
	{"route_id": "R-LC-WAIVER", "version": 1, "name": "Head of Commercial approves, CEO informed",
		"steps": [_step(1, "approve", "HEAD_COMMERCIAL", informed=["CEO"])]},
	{"route_id": "R-LC-DRAW", "version": 1, "name": "Commercial check, Treasury Head approves",
		"steps": [_step(1, "check", "HEAD_COMMERCIAL"), _step(2, "approve", "TREASURY_HEAD")]},
	{"route_id": "R-LC-CLOSE", "version": 1, "name": "Commercial Manager check, Treasury confirm, Head of Commercial approve",
		"steps": [_step(1, "check", "COMMERCIAL_MANAGER"), _step(2, "confirm", "TREASURY_HEAD"), _step(3, "approve", "HEAD_COMMERCIAL")]},
	{"route_id": "R-SMT-CFO-CEO", "version": 1, "name": "Acting CFO check, CEO approve",
		"steps": [_step(1, "check", "CFO"), _step(2, "approve", "CEO", "ceo", informed=["INTERNAL_AUDIT"])]},
	{"route_id": "R-SMT-CEO", "version": 1, "name": "CEO approves", "steps": [_step(1, "approve", "CEO", "ceo", informed=["INTERNAL_AUDIT"])]},
]


def _rule(rid, t, seq, route, owner, conditions=None):
	return {"rule_id": rid, "type_code": t, "version": 1, "seq": seq, "conditions": conditions or [], "route_id": route,
		"owner_role": owner, "effective_from": FROM, "effective_to": None, "status": "live"}


RULES = [
	_rule("LC.OPEN-99", "LC.OPEN", 99, "R-LC-CEO", "HEAD_COMMERCIAL"),
	_rule("LC.AMEND.VALUE-99", "LC.AMEND.VALUE", 99, "R-LC-CEO", "HEAD_COMMERCIAL"),
	_rule("LC.AMEND.TERMS-99", "LC.AMEND.TERMS", 99, "R-LC-HOC", "HEAD_COMMERCIAL"),
	_rule("LC.DISCREPANCY-99", "LC.DISCREPANCY", 99, "R-LC-DISC", "HEAD_COMMERCIAL"),
	_rule("LC.DRAWDOWN-99", "LC.DRAWDOWN", 99, "R-LC-DRAW", "TREASURY_HEAD"),
	_rule("LC.WAIVER-99", "LC.WAIVER", 99, "R-LC-WAIVER", "HEAD_COMMERCIAL"),
	_rule("LC.CLOSE-99", "LC.CLOSE", 99, "R-LC-CLOSE", "HEAD_COMMERCIAL"),
	_rule("SMT.RC-10", "SOMMOTI.RULE.CHANGE", 10, "R-SMT-CFO-CEO", "CEO", [{"field": "changes_limits_or_approvers", "op": "is_true"}]),
	_rule("SMT.RC-99", "SOMMOTI.RULE.CHANGE", 99, "R-SMT-CEO", "CEO"),
]

# Fixed-date 2027 public holidays only; HR loads the moon-dependent ones from the government notice.
HOLIDAYS_2027 = ["2027-02-21", "2027-03-26", "2027-04-14", "2027-05-01", "2027-12-16", "2027-12-25"]

# Fictitious people for tests and the demo (no real staff data in code).
DEMO_PEOPLE = [
	{"person_id": "p-ceo", "upn": "ceo@butterfly.example", "full_name": "CEO & Managing Director", "active": True},
	{"person_id": "p-hoc", "upn": "t.ahmed@butterfly.example", "full_name": "Tanvir Ahmed", "active": True},
	{"person_id": "p-cm", "upn": "s.rahman@butterfly.example", "full_name": "Sadia Rahman", "active": True},
	{"person_id": "p-trh", "upn": "f.haque@butterfly.example", "full_name": "Farhana Haque", "active": True},
	{"person_id": "p-cfo", "upn": "i.hossain@butterfly.example", "full_name": "Imran Hossain", "active": True},
	{"person_id": "p-proc", "upn": "n.jahan@butterfly.example", "full_name": "Nusrat Jahan", "active": True},
	{"person_id": "p-co", "upn": "r.karim@butterfly.example", "full_name": "Rashed Karim", "active": True},
	{"person_id": "p-ia", "upn": "audit@butterfly.example", "full_name": "Internal Audit", "active": True},
]


def _h(role, pid):
	return {"role_code": role, "scope_type": "company", "scope_value": "company", "person_id": pid, "valid_from": "2026-01-01", "valid_to": None}


DEMO_HOLDERS = [
	_h("CEO", "p-ceo"), _h("HEAD_COMMERCIAL", "p-hoc"), _h("COMMERCIAL_MANAGER", "p-cm"), _h("TREASURY_HEAD", "p-trh"),
	_h("CFO", "p-cfo"), _h("PROCUREMENT_HEAD", "p-proc"), _h("INTERNAL_AUDIT", "p-ia"),
]


def seeded_store() -> MemoryStore:
	s = MemoryStore()
	s.apps, s.slas, s.roles = copy.deepcopy(APPS), copy.deepcopy(SLA), copy.deepcopy(ROLES)
	s.types, s.fields, s.routes = copy.deepcopy(TYPES), copy.deepcopy(FIELDS), copy.deepcopy(ROUTES)
	s.rule_list, s.holiday_list = copy.deepcopy(RULES), list(HOLIDAYS_2027)
	s.people, s.holders = copy.deepcopy(DEMO_PEOPLE), copy.deepcopy(DEMO_HOLDERS)
	return s


# The policy's illustrative LC opening (LC-2027-0012, BDT 4.20 crore).
LC_0012 = {
	"type_code": "LC.OPEN", "app_record_id": "LC-2027-0012", "app_revision": 1, "requester": "r.karim@butterfly.example",
	"source": "person", "routing": {"amount_bdt": 41992445, "bank": "BANK-ALPHA", "tenor": "sight"},
	"card": {
		"title": 'LC opening · LC-2027-0012 · 1,350 x 43" TV CKD kits',
		"fields": [
			{"label": "Supplier", "value": "Shenzhen Example Electronics Co."}, {"label": "LC value", "value": "USD 341,000.00"},
			{"label": "BDT equivalent", "value": "BDT 4,19,92,445"}, {"label": "Bank / limit", "value": "Bank Alpha · LC sight limit"},
			{"label": "Headroom after", "value": "BDT 6.8 crore"}, {"label": "PO", "value": "4500012345 (released in SAP)"},
		],
		"checks": [{"name": "PO lines matched", "result": "pass"}, {"name": "Funding confirmed by Treasury", "result": "pass"},
			{"name": "Bank limit headroom", "result": "pass"}, {"name": "Checklist complete", "result": "pass"}],
		"attachments": [{"name": "Proforma invoice.pdf", "url": "#"}],
	},
	"deep_link": "https://nongor.butterfly.example/app/nongor-lc/LC-2027-0012",
	"submission_key": "LC-2027-0012-r1",
}
