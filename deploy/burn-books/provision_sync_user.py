"""Create or update the read-only Books user that feeds burn.axiom-x.us.

Runs inside the backend container from the bench's sites directory:
  SYNC_JSON='{"user":..,"api_key":..,"api_secret":..}' python provision_sync_user.py
SYNC_JSON comes from AWS Secrets Manager ctl/burn-books/finance-sync-api (read on the host).
"""

import json
import os

import frappe

SITE = "burn-books.axiom-x.us"
ROLES = ["Books User"]

cfg = json.loads(os.environ["SYNC_JSON"])
frappe.init(site=SITE, sites_path=".")
frappe.connect()
frappe.set_user("Administrator")
try:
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
