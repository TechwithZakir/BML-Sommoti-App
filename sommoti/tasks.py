"""Scheduled work: SLA reminders and escalation, lapsing, decision delivery and the 08:30 digest.
Nothing here ever decides a request (policy 8.5)."""

import hashlib
import hmac
import json
from datetime import timedelta

import frappe
import requests

from sommoti.core import engine
from sommoti.store_frappe import FrappeStore, as_dict

MAX_BACKOFF_MIN = 60
ALERT_AFTER_ATTEMPTS = 10


def step_timers():
	"""Every 5 minutes."""
	now = frappe.utils.now_datetime()
	s = FrappeStore()
	for st in frappe.get_all("Sommoti Step", filters={"status": "open", "reminder_at": ("<=", now), "reminded_at": ("is", "not set")}, pluck="name"):
		engine.on_step_timer(s, st, "remind")
	for st in frappe.get_all("Sommoti Step", filters={"status": "open", "escalate_at": ("<=", now), "escalated_at": ("is", "not set")}, pluck="name"):
		engine.on_step_timer(s, st, "escalate")
	for no in frappe.get_all("Sommoti Request", filters={"status": ("in", ["in_approval", "returned", "held_no_route"]), "decide_by": ("<=", now)}, pluck="name"):
		engine.lapse_if_due(s, no)
	frappe.db.commit()


def sign(secret: str, body: bytes) -> str:
	return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def deliver():
	"""Every minute: push each pending event to its app; retried until acknowledged (M22)."""
	now = frappe.utils.now_datetime()
	rows = frappe.get_all("Sommoti Delivery", filters={"status": ("in", ["pending", "failed"])},
		or_filters={"next_try_at": ("<=", now), "attempts": 0}, fields=["name", "event_id", "app_code", "attempts"], limit=200, order_by="creation asc")
	for d in rows:
		app = frappe.get_doc("Sommoti App", d.app_code)
		ev = as_dict(frappe.db.get_value("Sommoti Event", d.event_id, "*", as_dict=True))
		body = json.dumps(ev, ensure_ascii=False, sort_keys=True).encode()
		try:
			if not app.callback_url:
				raise RuntimeError("no callback_url")
			resp = requests.post(app.callback_url, data=body, timeout=10, headers={
				"Content-Type": "application/json", "X-Sommoti-Event-Id": ev["event_id"],
				"X-Sommoti-Signature": sign(app.get_password("callback_secret"), body)})
			resp.raise_for_status()
			frappe.db.set_value("Sommoti Delivery", d.name, {"status": "delivered", "delivered_at": now, "attempts": d.attempts + 1})
		except Exception as e:
			attempts = d.attempts + 1
			wait = min(2 ** attempts, MAX_BACKOFF_MIN)
			frappe.db.set_value("Sommoti Delivery", d.name, {"status": "failed", "attempts": attempts,
				"next_try_at": now + timedelta(minutes=wait), "last_error": str(e)[:500]})
			if attempts == ALERT_AFTER_ATTEMPTS:
				frappe.log_error(f"Sommoti delivery {d.name} to {d.app_code} failing after {attempts} attempts", "Sommoti delivery")
		frappe.db.commit()


def morning_digest():
	"""08:30 BST: each approver's waiting items; CEO items ranked by amount and age, red when past SLA."""
	s = FrappeStore()
	people = {r.assignee_id for r in frappe.get_all("Sommoti Step", filters={"status": "open"}, fields=["assignee_id"]) if r.assignee_id}
	for pid in people:
		items = engine.inbox(s, pid)
		if not items:
			continue
		user = frappe.db.get_value("Sommoti Person", pid, "user")
		if not user:
			continue
		if any(i["role"] == "CEO" for i in items):
			items.sort(key=lambda i: (not i["overdue"], -(i["amount_bdt"] or 0)))
		lines = "".join(f"<li style='color:{'#C62828' if i['overdue'] else 'inherit'}'>{frappe.utils.escape_html(i['title'])}"
			f" · BDT {frappe.utils.fmt_money(i['amount_bdt'] or 0, precision=0)}</li>" for i in items)
		frappe.sendmail(recipients=[user], subject=f"Sommoti: {len(items)} item(s) waiting for you",
			message=f"<p>Open the Sommoti app to decide. Decisions are made only in the app.</p><ul>{lines}</ul>")
