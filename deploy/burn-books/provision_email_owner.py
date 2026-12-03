"""Create the Books owner account and email them a set-password link via the Amazon SES API (HTTPS 443).

app-dev1 egress allows only 80/443, so SMTP (587) is not used. Runs inside the backend container
from the bench's sites directory:
  SES_JSON='{"access_key_id":..,"secret_access_key":..,"region":..,"from":..}' OWNER=ceo@cyberellum.technology \
    python provision_email_owner.py
SES_JSON comes from AWS Secrets Manager ctl/burn-books/ses-smtp (read on the host). The link is
generated and sent on the host; nobody else sees it.
"""

import json
import os
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

import boto3
import frappe

SITE = "burn-books.axiom-x.us"
OWNER_ROLES = ["System Manager", "Books Manager"]

ses_cfg = json.loads(os.environ["SES_JSON"])
owner = os.environ["OWNER"]
frappe.init(site=SITE, sites_path=".")
frappe.connect()
frappe.set_user("Administrator")
try:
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
	# Owner may open the email hours later; keep the set-password link valid for 24 h.
	frappe.db.set_single_value("System Settings", "reset_password_link_expiry_duration", 86400)
	link = user._reset_password(send_email=False)
	frappe.db.commit()

	msg = MIMEMultipart("alternative")
	msg["Subject"] = "Your Burn Books login — set your password"
	msg["From"] = f"Burn Books <{ses_cfg['from']}>"
	msg["To"] = owner
	text = (
		"Your Burn Books accounting system is ready.\n\n"
		f"1. Set your password: {link}\n"
		"2. Sign in at https://burn-books.axiom-x.us/books\n"
		"3. Finish the one-time setup (company, bank, fiscal year).\n\n"
		"Figures then appear in Cyberellum Finance (burn.axiom-x.us) within 6 hours."
	)
	html = (
		"<p>Your Burn Books accounting system is ready.</p>"
		f'<p><a href="{link}" style="background:#1f3b2d;color:#fff;padding:10px 16px;border-radius:6px;'
		'text-decoration:none">Set your password</a></p>'
		'<ol><li>Set your password with the button above.</li>'
		'<li>Sign in at <a href="https://burn-books.axiom-x.us/books">burn-books.axiom-x.us/books</a>.</li>'
		"<li>Finish the one-time setup: company, bank, fiscal year.</li></ol>"
		"<p>Figures then appear in Cyberellum Finance (burn.axiom-x.us) within 6 hours.</p>"
	)
	msg.attach(MIMEText(text, "plain"))
	msg.attach(MIMEText(html, "html"))
	ses = boto3.client(
		"ses",
		region_name=ses_cfg["region"],
		aws_access_key_id=ses_cfg["access_key_id"],
		aws_secret_access_key=ses_cfg["secret_access_key"],
	)
	res = ses.send_raw_email(Source=ses_cfg["from"], Destinations=[owner], RawMessage={"Data": msg.as_string()})
	print("owner ready; set-password email sent to", owner, "ses message", res["MessageId"][:12])
finally:
	frappe.destroy()
