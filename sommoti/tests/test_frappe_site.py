"""Site tests: the engine over real DocTypes and MariaDB, with the audit protections switched on.

Run: bench --site sommoti.test run-tests --module sommoti.tests.test_frappe_site
Needs the demo people (site_config "sommoti_demo_data": 1) and a locked store.
"""

import frappe
from frappe.tests import IntegrationTestCase

from butterfly_core.audit import chain, locked_store, triggers
from sommoti.core import SommotiError
from sommoti.core import engine
from sommoti.core.rule_change import propose_change
from sommoti.core.seed import LC_0012
from sommoti.store_frappe import FrappeStore
from sommoti import api


def proof(s, pid, payload):
	return {"person_id": pid, "verified_at": s.now().isoformat(), "payload": payload}


def approve(s, pid, no):
	st = next(x for x in s.steps(no) if x["status"] == "open")
	return engine.decide(s, pid, st["step_id"], {"action": "approve", "channel": "app_mobile",
		"step_up": proof(s, pid, engine.step_up_payload([st["step_id"]], "approve"))})


def new_lc(s, key):
	return engine.submit(s, "LC", {**LC_0012, "submission_key": f"{key}-{frappe.generate_hash(length=6)}", "app_record_id": key})


class TestSommotiSite(IntegrationTestCase):
	def test_s01_full_approval_writes_a_valid_chain_and_deliveries(self):
		s = FrappeStore()
		r = new_lc(s, "LC-S01")
		no = r["request"]["request_no"]
		self.assertEqual([x["role"] for x in r["route"]], ["HEAD_COMMERCIAL", "TREASURY_HEAD", "CEO"])
		for pid in ("p-hoc", "p-trh", "p-ceo"):
			approve(s, pid, no)
		self.assertEqual(s.request(no)["status"], "approved")
		self.assertEqual(len(s.decisions(no)), 3)
		self.assertTrue(chain.verify("sommoti_decision")["ok"])
		self.assertTrue(chain.verify("sommoti_event")["ok"])
		events = frappe.get_all("Sommoti Event", filters={"request_no": no}, pluck="name")
		self.assertEqual(frappe.db.count("Sommoti Delivery", {"event_id": ("in", events)}), len(events))

	def test_s02_phone_approval_without_fingerprint_is_refused_and_nothing_is_written(self):
		s = FrappeStore()
		no = new_lc(s, "LC-S02")["request"]["request_no"]
		st = next(x for x in s.steps(no) if x["status"] == "open")
		before = frappe.db.count("Sommoti Decision")
		with self.assertRaises(SommotiError) as e:
			engine.decide(s, "p-hoc", st["step_id"], {"action": "approve", "channel": "app_mobile"})
		self.assertEqual(e.exception.code, "STEP_UP_REQUIRED")
		self.assertEqual(frappe.db.count("Sommoti Decision"), before)

	def test_s03_database_refuses_update_and_delete_of_a_decision(self):
		s = FrappeStore()
		no = new_lc(s, "LC-S03")["request"]["request_no"]
		approve(s, "p-hoc", no)
		name = frappe.get_all("Sommoti Decision", filters={"request_no": no}, pluck="name")[0]
		frappe.db.commit()
		for sql in (f"update `tabSommoti Decision` set reason='edited' where name='{name}'",
				f"delete from `tabSommoti Decision` where name='{name}'"):
			with self.assertRaises(Exception) as e:
				frappe.db.sql(sql)
			self.assertIn("BFX-INSERT-ONLY", str(e.exception))
		with self.assertRaises(frappe.PermissionError):
			d = frappe.get_doc("Sommoti Decision", name)
			d.reason = "edited"
			d.save(ignore_permissions=True)

	def test_s04_decision_refused_when_locked_store_is_down(self):
		s = FrappeStore()
		no = new_lc(s, "LC-S04")["request"]["request_no"]
		st = next(x for x in s.steps(no) if x["status"] == "open")
		original = locked_store.put

		def down(*a, **k):
			raise locked_store.LockedStoreUnavailable("storage unreachable")

		locked_store.put = down
		try:
			before = frappe.db.count("Sommoti Decision")
			with self.assertRaises(locked_store.LockedStoreUnavailable):
				engine.decide(s, "p-hoc", st["step_id"], {"action": "approve", "channel": "app_mobile",
					"step_up": proof(s, "p-hoc", engine.step_up_payload([st["step_id"]], "approve"))})
			self.assertEqual(frappe.db.count("Sommoti Decision"), before)
			self.assertEqual(s.step(st["step_id"])["status"], "open")
		finally:
			locked_store.put = original

	def test_s05_tampering_is_detected_and_a_restore_is_replayed(self):
		s = FrappeStore()
		no = new_lc(s, "LC-S05")["request"]["request_no"]
		approve(s, "p-hoc", no)
		approve(s, "p-trh", no)
		frappe.db.commit()
		head = frappe.db.get_value("Audit Chain Head", "sommoti_decision", ["last_seq", "last_hash"], as_dict=True)
		last_two = frappe.get_all("Sommoti Decision", fields=["name", "chain_seq", "prev_hash"], order_by="chain_seq desc", limit=2)

		self.addCleanup(triggers.install)
		# Someone with database rights drops the triggers and edits a row: the chain shows it.
		for dt in triggers.protected_doctypes():
			frappe.db.sql_ddl(f"drop trigger if exists `{triggers._name(dt, 'noupd')}`")
			frappe.db.sql_ddl(f"drop trigger if exists `{triggers._name(dt, 'nodel')}`")
		self.assertIn("Sommoti Decision", triggers.missing())
		frappe.db.sql("update `tabSommoti Decision` set reason='tampered' where name=%s", last_two[1].name)
		broken = chain.verify("sommoti_decision")
		self.assertFalse(broken["ok"])
		frappe.db.sql("update `tabSommoti Decision` set reason=NULL where name=%s", last_two[1].name)

		# A restore to a point before the last two decisions: replay brings them back from the locked copy.
		frappe.db.sql("delete from `tabSommoti Decision` where name in %s", ([x.name for x in last_two],))
		frappe.db.sql("update `tabAudit Chain Head` set last_seq=%s, last_hash=%s where name='sommoti_decision'",
			(head.last_seq - 2, last_two[1].prev_hash))
		result = chain.replay("sommoti_decision")
		self.assertEqual(result["replayed"], 2)
		self.assertTrue(chain.verify("sommoti_decision")["ok"])
		triggers.install()
		self.assertEqual(triggers.missing(), [])

	def test_s06_rule_change_becomes_a_new_rule_set_only_after_cfo_and_ceo(self):
		s = FrappeStore()
		frappe.set_user("i.hossain@butterfly.example")
		draft_rules = [
			{"rule_id": "LC.DRAWDOWN-10", "seq": 10, "conditions": [{"field": "amount_bdt", "op": "lte", "value": 5000000}],
				"route_id": "R-LC-HOC", "owner_role": "TREASURY_HEAD"},
			{"rule_id": "LC.DRAWDOWN-99", "seq": 99, "conditions": [], "route_id": "R-LC-DRAW", "owner_role": "TREASURY_HEAD"},
		]
		frappe.set_user("Administrator")
		rc = frappe.get_doc({"doctype": "Sommoti Rule Change", "type_code": "LC.DRAWDOWN", "rules": frappe.as_json(draft_rules),
			"note": "Small drawdowns to the Head of Commercial"}).insert()
		res = propose_change(s, "t.ahmed@butterfly.example", {"type_code": "LC.DRAWDOWN", "rules": draft_rules, "note": rc.note},
			f"RC-{rc.name}")
		rc.db_set({"request_no": res["request"]["request_no"], "status": "submitted"})
		self.assertEqual([x["role"] for x in res["route"]], ["CFO", "CEO"])
		self.assertFalse(frappe.db.exists("Sommoti Rule Set", "LC.DRAWDOWN-v2"))
		no = res["request"]["request_no"]
		approve(s, "p-cfo", no)
		out = approve(s, "p-ceo", no)
		api._after_final(out["request"])
		self.assertTrue(frappe.db.exists("Sommoti Rule Set", "LC.DRAWDOWN-v2"))
		self.assertEqual(frappe.db.get_value("Sommoti Rule Change", rc.name, "status"), "applied")
