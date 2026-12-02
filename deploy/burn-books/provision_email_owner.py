"""Configure Books outgoing email (Amazon SES SMTP) and the owner account.

Runs inside the backend container from the bench's sites directory:
  SES_JSON='{"access_key_id":..,"secret_access_key":..,"region":..,"from":..}' OWNER=ceo@cyberellum.technology \
    python provision_email_owner.py
SES_JSON comes from AWS Secrets Manager ctl/burn-books/ses-smtp (read on the host).
The owner gets a set-password email; no password is created or seen by anyone else.
"""

import base64
import hashlib
import hmac
import json
import os

import frappe

SITE = "burn-books.axiom-x.us"
OWNER_ROLES = ["System Manager", "Books Manager"]


def ses_smtp_password(secret: str, region: str) -> str:
	"""AWS SES SMTP password derived from an IAM secret access key (SigV4, version 4)."""

	def sign(key: bytes, msg: str) -> bytes:
		return hmac.new(key, msg.encode(), hashlib.sha256).digest()

	sig = sign(("AWS4" + secret).encode(), "11111111")
	for part in (region, "ses", "aws4_request", "SendRawEmail"):
		sig = sign(sig, part)
	return base64.b64encode(bytes([0x04]) + sig).decode()


ses = json.loads(os.environ["SES_JSON"])
owner = os.environ["OWNER"]
frappe.init(site=SITE, sites_path=".")
frappe.connect()
frappe.set_user("Administrator")
try:
	name = "Burn Books"
	acct = frappe.get_doc("Email Account", name) if frappe.db.exists("Email Account", name) else frappe.new_doc("Email Account")
	acct.update(
		{
			"email_account_name": name,
			"email_id": ses["from"],
			"service": "",
			"enable_outgoing": 1,
			"default_outgoing": 1,
			"enable_incoming": 0,
			"smtp_server": f"email-smtp.{ses['region']}.amazonaws.com",
			"smtp_port": 587,
			"use_tls": 1,
			"login_id_is_different": 1,
			"login_id": ses["access_key_id"],
			"password": ses_smtp_password(ses["secret_access_key"], ses["region"]),
			"always_use_account_email_id_as_sender": 1,
			"always_use_account_name_as_sender_name": 1,
		}
	)
	acct.flags.ignore_validate = False
	acct.save() if not acct.is_new() else acct.insert()

	if frappe.db.exists("User", owner):
		user = frappe.get_doc("User", owner)
	else:
		user = frappe.get_doc(
			{"doctype": "User", "email": owner, "first_name": "Lazaro", "last_name": "Sanchez", "send_welcome_email": 0}
		).insert()
	user.enabled = 1
	existing = {r.role for r in user.roles}
	for role in OWNER_ROLES:
		if role not in existing:
			user.append("roles", {"role": role})
	user.save()
	frappe.db.commit()
	user.send_welcome_mail_to_user()
	frappe.db.commit()
	print("email account ready; set-password email sent to", owner)
finally:
	frappe.destroy()
