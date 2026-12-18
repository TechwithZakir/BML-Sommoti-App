"""Loads the launch configuration (Developer / IT Manual, section 12) into a new Sommoti site.

Real people, role holders and passkeys are loaded by HR and IT, never from code. The fictitious
demo people in core/seed.py are loaded only on test sites (site_config "sommoti_demo_data": 1).
"""

import json

import frappe

from sommoti.core import seed
from sommoti.store_frappe import to_db

FRAPPE_ROLES = ["Sommoti Admin", "Sommoti HR", "Sommoti Approver", "Sommoti Device Registrar", "Internal Audit"]


def _ins(doc: dict):
	if not frappe.db.exists(doc["doctype"], doc.get("name") or doc.get(_key(doc["doctype"]))):
		frappe.get_doc(doc).insert(ignore_permissions=True)


def _key(doctype):
	return {"Sommoti App": "app_code", "Sommoti Role": "role_code", "Sommoti SLA Class": "code", "Sommoti Holiday": "holiday_date",
		"Sommoti Request Type": "type_code", "Sommoti Person": "person_id", "Role": "role_name"}.get(doctype, "name")


def after_install():
	frappe.db.set_single_value("System Settings", "time_zone", "Asia/Dhaka")
	for r in FRAPPE_ROLES:
		_ins({"doctype": "Role", "role_name": r, "desk_access": 1})
	load_configuration()
	if frappe.conf.get("sommoti_demo_data") or frappe.flags.in_test:
		load_demo_people()
	frappe.db.commit()


def load_configuration():
	for a in seed.APPS:
		_ins({"doctype": "Sommoti App", "app_code": a["app_code"], "app_name": a["name"], "status": a["status"]})
	for r in sorted(seed.ROLES, key=lambda r: r["escalation_role"] is not None):  # roles without escalation first
		_ins({"doctype": "Sommoti Role", **{k: v for k, v in r.items() if k != "escalation_role"}})
	for r in seed.ROLES:
		frappe.db.set_value("Sommoti Role", r["role_code"], "escalation_role", r["escalation_role"])
	for x in seed.SLA:
		_ins({"doctype": "Sommoti SLA Class", "code": x["code"], "unit": x["unit"], "duration": x["duration"],
			"reminder_at": x["reminder_at"], "escalate_after": x["escalate_after"] or 0, "never_escalate": int(x["escalate_after"] is None)})
	for d in seed.HOLIDAYS_2027:
		_ins({"doctype": "Sommoti Holiday", "holiday_date": d, "description": "Public holiday"})
	for t in seed.TYPES:
		fields = [{"field_code": f["field_code"], "data_type": f["data_type"], "required": int(f["required"]),
			"enum_values": "\n".join(f["enum_values"] or [])} for f in seed.FIELDS if f["type_code"] == t["type_code"]]
		_ins({"doctype": "Sommoti Request Type", **{k: v for k, v in t.items()}, "decide_by_required": int(t["decide_by_required"]),
			"routing_fields": fields})
	for r in seed.ROUTES:
		name = f"{r['route_id']}-v{r['version']}"
		if not frappe.db.exists("Sommoti Route", name):
			frappe.get_doc({"doctype": "Sommoti Route", "route_id": r["route_id"], "version": r["version"], "route_name": r["name"],
				"steps": [{**{k: v for k, v in s.items() if k not in ("consulted", "informed")},
					"consulted": "\n".join(s.get("consulted") or []), "informed": "\n".join(s.get("informed") or [])} for s in r["steps"]]
			}).insert(ignore_permissions=True)
	by_type: dict[str, list] = {}
	for rule in seed.RULES:
		by_type.setdefault(rule["type_code"], []).append({k: rule[k] for k in ("rule_id", "seq", "conditions", "route_id", "owner_role")})
	for type_code, rules in by_type.items():
		if not frappe.db.exists("Sommoti Rule Set", f"{type_code}-v1"):
			frappe.get_doc({"doctype": "Sommoti Rule Set", "type_code": type_code, "version": 1,
				"effective_from": to_db("effective_from", seed.FROM), "rules": json.dumps(rules),
				"note": "Launch matrix: LC paper 12.2 (A3); rule changes per M10 as revised 14 Dec 2026"}).insert(ignore_permissions=True)


def load_demo_people():
	for p in seed.DEMO_PEOPLE:
		if not frappe.db.exists("User", p["upn"]):
			u = frappe.get_doc({"doctype": "User", "email": p["upn"], "first_name": p["full_name"], "send_welcome_email": 0,
				"roles": [{"role": "Sommoti Approver"}]})
			u.insert(ignore_permissions=True)
		_ins({"doctype": "Sommoti Person", **p, "user": p["upn"], "active": 1})
	for h in seed.DEMO_HOLDERS:
		if not frappe.db.exists("Sommoti Role Holder", {"role_code": h["role_code"], "person_id": h["person_id"]}):
			frappe.get_doc({"doctype": "Sommoti Role Holder", **h}).insert(ignore_permissions=True)
