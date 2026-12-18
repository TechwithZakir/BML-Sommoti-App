import frappe

no_cache = 1


def get_context(context):
	if frappe.session.user == "Guest":
		frappe.local.flags.redirect_location = "/login?redirect-to=/approve"
		raise frappe.Redirect
	context.no_header = context.no_footer = True
	context.csrf_token = frappe.sessions.get_csrf_token()
	person = frappe.db.get_value("Sommoti Person", {"user": frappe.session.user}, ["person_id", "full_name"], as_dict=True)
	context.person_json = frappe.as_json(person or {})
