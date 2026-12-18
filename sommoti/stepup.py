"""Fingerprint or face confirmation (M6 as revised on 14 December 2026), with WebAuthn passkeys.

The challenge is bound to the exact decision: SHA-256 of the canonical decision text
(engine.step_up_payload) plus a random nonce. A proof therefore cannot be reused for
another item, another action or another amount, and it expires after 5 minutes.
One confirmation covers a whole batch, because the batch's step ids are in the payload.
"""

import base64
import hashlib
import json
import os
from datetime import datetime, timedelta

import frappe
from webauthn import (generate_authentication_options, generate_registration_options, options_to_json,
	verify_authentication_response, verify_registration_response)
from webauthn.helpers.structs import (AuthenticatorSelectionCriteria, PublicKeyCredentialDescriptor,
	ResidentKeyRequirement, UserVerificationRequirement)

from sommoti.core import SommotiError
from sommoti.core.working_time import BST, UTC

CHALLENGE_TTL = timedelta(minutes=5)


def _b64(b: bytes) -> str:
	return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s: str) -> bytes:
	return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _rp() -> tuple[str, str]:
	host = frappe.local.request.host if getattr(frappe.local, "request", None) else frappe.local.site
	rp_id = frappe.conf.get("sommoti_rp_id") or host.split(":")[0]
	origin = frappe.conf.get("sommoti_origin") or f"https://{host}"
	return rp_id, origin


def _now_db() -> datetime:
	return datetime.now(UTC).astimezone(BST).replace(tzinfo=None)


def authentication_options(person_id: str, payload: str) -> dict:
	creds = frappe.get_all("Sommoti Passkey", filters={"person_id": person_id, "revoked_at": ("is", "not set")}, pluck="credential_id")
	if not creds:
		raise SommotiError("NO_PASSKEY", "This device is not registered for fingerprint or face approval. See IT in person.", 403)
	challenge = hashlib.sha256(payload.encode() + os.urandom(16)).digest()
	frappe.get_doc({"doctype": "Sommoti Step Up Challenge", "challenge": _b64(challenge), "person_id": person_id,
		"payload": payload, "expires_at": _now_db() + CHALLENGE_TTL}).insert(ignore_permissions=True)
	rp_id, _ = _rp()
	opts = generate_authentication_options(rp_id=rp_id, challenge=challenge,
		allow_credentials=[PublicKeyCredentialDescriptor(id=_unb64(c)) for c in creds],
		user_verification=UserVerificationRequirement.REQUIRED)
	return json.loads(options_to_json(opts))


def verify(person_id: str, payload: str, assertion: dict) -> dict:
	"""Returns the proof the engine checks (person, time, payload). Raises STEP_UP_REQUIRED on any failure."""
	try:
		client_data = json.loads(_unb64(assertion["response"]["clientDataJSON"]))
		ch = frappe.get_doc("Sommoti Step Up Challenge", client_data["challenge"])
		if ch.person_id != person_id or ch.payload != payload or ch.used_at or ch.expires_at < _now_db():
			raise ValueError("challenge does not match this decision")
		key = frappe.get_doc("Sommoti Passkey", {"credential_id": assertion["id"], "person_id": person_id})
		if key.revoked_at:
			raise ValueError("device revoked")
		rp_id, origin = _rp()
		result = verify_authentication_response(credential=assertion, expected_challenge=_unb64(ch.challenge),
			expected_rp_id=rp_id, expected_origin=origin, credential_public_key=_unb64(key.public_key),
			credential_current_sign_count=key.sign_count or 0, require_user_verification=True)
	except SommotiError:
		raise
	except Exception as e:
		raise SommotiError("STEP_UP_REQUIRED", "Fingerprint or face confirmation failed. Try again.", 403, {"why": str(e)[:200]}) from e
	now = _now_db()
	frappe.db.set_value("Sommoti Passkey", key.name, "sign_count", result.new_sign_count)
	frappe.db.set_value("Sommoti Step Up Challenge", ch.name, {"used_at": now, "verified_at": now})
	return {"person_id": person_id, "verified_at": datetime.now(UTC).isoformat(), "payload": payload}


# ---------- registration: in person with IT (policy 17, "Approver phones") ----------

def registration_options(person_id: str) -> dict:
	person = frappe.get_doc("Sommoti Person", person_id)
	rp_id, _ = _rp()
	challenge = os.urandom(32)
	frappe.cache.set_value(f"smt_reg:{person_id}", _b64(challenge), expires_in_sec=300)
	opts = generate_registration_options(rp_id=rp_id, rp_name="Sommoti", user_id=person.person_id.encode(),
		user_name=person.upn, user_display_name=person.full_name, challenge=challenge,
		authenticator_selection=AuthenticatorSelectionCriteria(resident_key=ResidentKeyRequirement.PREFERRED,
			user_verification=UserVerificationRequirement.REQUIRED))
	return json.loads(options_to_json(opts))


def register(person_id: str, credential: dict, device_label: str) -> str:
	expected = frappe.cache.get_value(f"smt_reg:{person_id}")
	if not expected:
		raise SommotiError("REGISTRATION_EXPIRED", "Start the registration again", 409)
	rp_id, origin = _rp()
	v = verify_registration_response(credential=credential, expected_challenge=_unb64(expected), expected_rp_id=rp_id,
		expected_origin=origin, require_user_verification=True)
	doc = frappe.get_doc({"doctype": "Sommoti Passkey", "person_id": person_id, "credential_id": _b64(v.credential_id),
		"public_key": _b64(v.credential_public_key), "sign_count": v.sign_count, "device_label": device_label,
		"registered_at": _now_db(), "registered_by": frappe.session.user}).insert(ignore_permissions=True)
	return doc.name
