"""Two-site end-to-end helpers (Sommoti side). Used by tools/e2e_two_sites.sh, never in production."""

import frappe

from sommoti.core import engine
from sommoti.store_frappe import FrappeStore


def setup_nongor_identity(callback_url: str, secret: str) -> dict:
	email = "nongor-app@butterfly.example"
	if not frappe.db.exists("User", email):
		frappe.get_doc({"doctype": "User", "email": email, "first_name": "Nongor app", "user_type": "System User",
			"send_welcome_email": 0, "roles": [{"role": "Sommoti Approver"}]}).insert(ignore_permissions=True)
	u = frappe.get_doc("User", email)
	key, sec = frappe.generate_hash(length=15), frappe.generate_hash(length=15)
	u.api_key, u.api_secret = key, sec
	u.save(ignore_permissions=True)
	app = frappe.get_doc("Sommoti App", "LC")
	app.update({"status": "active", "api_user": email, "callback_url": callback_url, "callback_secret": secret})
	app.save(ignore_permissions=True)
	frappe.db.commit()
	return {"api_key": key, "api_secret": sec}


def approve_all(app_record_id: str) -> dict:
	"""Walks the request through every step with valid fingerprint proofs, as the demo people."""
	s = FrappeStore()
	no = frappe.db.get_value("Sommoti Request", {"app_record_id": app_record_id}, "request_no", order_by="creation desc")
	who = {"HEAD_COMMERCIAL": "p-hoc", "TREASURY_HEAD": "p-trh", "CEO": "p-ceo", "CFO": "p-cfo"}
	while True:
		st = next((x for x in s.steps(no) if x["status"] == "open"), None)
		if not st:
			break
		pid = st["escalated_to_id"] or st["assignee_id"] or who[st["role_code"]]
		engine.decide(s, pid, st["step_id"], {"action": "approve", "channel": "app_mobile", "step_up": {
			"person_id": pid, "verified_at": s.now().isoformat(), "payload": engine.step_up_payload([st["step_id"]], "approve")}})
	frappe.db.commit()
	return {"request_no": no, "status": s.request(no)["status"]}


def outcome_of(request_no: str):
	return frappe.get_all("Sommoti Outcome", filters={"request_no": request_no}, fields=["carried_out", "reason"])
