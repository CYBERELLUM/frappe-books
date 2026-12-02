"""Create or update the read-only Books user that feeds burn.axiom-x.us.

Runs inside the backend container from the bench's sites directory:
  SYNC_JSON='{"user":..,"api_key":..,"api_secret":..}' python provision_sync_user.py
SYNC_JSON comes from AWS Secrets Manager ctl/burn-books/finance-sync-api (read on the host).
"""

import json
import os

import frappe

SITE = "burn-books.axiom-x.us"
READER_ROLE = "Books Finance Reader"
ROLES = [READER_ROLE]
# Read-only access to exactly what the finance dashboards query; no write, create or delete.
READ_DOCTYPES = [
	"Books GL Entry",
	"Books Account",
	"Books Sales Invoice",
	"Books Purchase Invoice",
	"Books Company",
	"Books Accounting Settings",
]

cfg = json.loads(os.environ["SYNC_JSON"])
frappe.init(site=SITE, sites_path=".")
frappe.connect()
frappe.set_user("Administrator")
try:
	from frappe.permissions import add_permission, update_permission_property

	if not frappe.db.exists("Role", READER_ROLE):
		frappe.get_doc({"doctype": "Role", "role_name": READER_ROLE, "desk_access": 0}).insert()
	for doctype in READ_DOCTYPES:
		if not frappe.db.exists("Custom DocPerm", {"parent": doctype, "role": READER_ROLE, "permlevel": 0}):
			add_permission(doctype, READER_ROLE, 0)
		for ptype, value in (("read", 1), ("report", 1), ("write", 0), ("create", 0), ("delete", 0)):
			update_permission_property(doctype, READER_ROLE, 0, ptype, value)
	email = cfg["user"]
	if frappe.db.exists("User", email):
		user = frappe.get_doc("User", email)
	else:
		user = frappe.get_doc(
			{
				"doctype": "User",
				"email": email,
				"first_name": "Finance Sync",
				"user_type": "System User",
				"send_welcome_email": 0,
			}
		)
		user.insert()
	user.enabled = 1
	user.set("roles", [])
	for role in ROLES:
		user.append("roles", {"role": role})
	user.api_key = cfg["api_key"]
	user.api_secret = cfg["api_secret"]
	user.save()
	frappe.db.commit()
	print("sync user ready:", email, [r.role for r in user.roles])
finally:
	frappe.destroy()
