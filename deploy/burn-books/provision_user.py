"""Create or update a Burn Books user and email them a set-password invite via the Amazon SES API (HTTPS 443).

app-dev1 egress allows only 80/443, so SMTP is not used. Run inside the backend container from the
bench's sites directory:
  SES_JSON='{"access_key_id":..,"secret_access_key":..,"region":..,"from":..}' \
  USER_EMAIL=someone@example.com FIRST=Jane LAST=Doe ROLES="Books Manager" python provision_user.py
SES_JSON comes from AWS Secrets Manager ctl/burn-books/ses-smtp (read on the host). The reset link is
generated and sent on the host; nobody else sees it. Sign-in is gated by Cloudflare Access (email code,
exact-email allow list) and Frappe authenticator-app 2FA, so the user must also be on the Access list.
"""

import json
import os
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

import boto3
import frappe

SITE = os.environ.get("SITE", "burn-books.axiom-x.us")
URL = f"https://{SITE}"

ses_cfg = json.loads(os.environ["SES_JSON"])
email = os.environ["USER_EMAIL"].strip().lower()
first = os.environ.get("FIRST", "")
last = os.environ.get("LAST", "")
roles = [r.strip() for r in os.environ.get("ROLES", "Books User").split(",") if r.strip()]

frappe.init(site=SITE, sites_path=".")
frappe.connect()
frappe.set_user("Administrator")
try:
	if frappe.db.exists("User", email):
		user = frappe.get_doc("User", email)
	else:
		user = frappe.get_doc(
			{"doctype": "User", "email": email, "first_name": first, "last_name": last, "send_welcome_email": 0}
		).insert()
	user.enabled = 1
	user.user_type = "System User"
	existing = {r.role for r in user.roles}
	for role in roles:
		if role not in existing:
			user.append("roles", {"role": role})
	user.save()
	link = user._reset_password(send_email=False)
	frappe.db.commit()

	name = first or "there"
	msg = MIMEMultipart("alternative")
	msg["Subject"] = "You're invited to Burn Books accounting"
	msg["From"] = f"Burn Books <{ses_cfg['from']}>"
	msg["To"] = email
	text = (
		f"Hi {name},\n\nYou now have access to Burn Books accounting.\n\n"
		f"1. Set your password: {link}\n"
		f"   (First you'll confirm your email with a one-time code sent to {email}.)\n"
		f"2. Sign in at {URL}/books\n"
		"3. Scan the QR code with Google Authenticator (or any authenticator app). "
		"Each sign-in then asks for the 6-digit code.\n"
	)
	html = (
		f"<p>Hi {name},</p><p>You now have access to Burn Books accounting.</p>"
		f'<p><a href="{link}" style="background:#1f3b2d;color:#fff;padding:10px 16px;border-radius:6px;'
		'text-decoration:none">Set your password</a></p>'
		"<ol>"
		f"<li>Set your password with the button above. First you'll confirm your email with a one-time code sent to {email}.</li>"
		f'<li>Sign in at <a href="{URL}/books">{SITE}/books</a>.</li>'
		"<li>Scan the QR code with Google Authenticator (or any authenticator app). Each sign-in then asks for the 6-digit code.</li>"
		"</ol>"
	)
	msg.attach(MIMEText(text, "plain"))
	msg.attach(MIMEText(html, "html"))
	ses = boto3.client(
		"ses",
		region_name=ses_cfg["region"],
		aws_access_key_id=ses_cfg["access_key_id"],
		aws_secret_access_key=ses_cfg["secret_access_key"],
	)
	res = ses.send_raw_email(Source=ses_cfg["from"], Destinations=[email], RawMessage={"Data": msg.as_string()})
	print("RESULT user ready; invite sent to", email, "roles", roles, "ses", res["MessageId"][:12])
finally:
	frappe.destroy()
