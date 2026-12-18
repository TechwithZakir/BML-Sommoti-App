"""Sommoti core: the approval engine as pure Python.

Nothing here imports Frappe, so the same code runs in the Frappe site
(through sommoti.store_frappe.FrappeStore), in plain pytest
(through core.memory_store.MemoryStore) and in the rule tester.
"""

FINAL_STATUSES = ("approved", "approved_lower", "rejected", "withdrawn", "lapsed")


class SommotiError(Exception):
	"""A refused action. `code` is stable and shown to apps and approvers."""

	def __init__(self, code: str, message: str, status: int = 422, details: dict | None = None):
		super().__init__(message)
		self.code = code
		self.message = message
		self.status = status
		self.details = details or {}

	def as_dict(self) -> dict:
		return {"code": self.code, "message": self.message, "details": self.details}
