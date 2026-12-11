"""Settings every Burn Books tenant site starts with: one company per site, its own users, and
authenticator-app two-step sign-in for everyone. Run by deploy/burn-books/provision_tenant.sh."""

import frappe


def harden():
	settings = frappe.get_single("System Settings")
	settings.language = settings.language or "en"
	settings.time_zone = settings.time_zone or "America/New_York"
	settings.enable_two_factor_auth = 1
	settings.two_factor_method = "OTP App"
	settings.otp_issuer_name = "Burn Books"
	settings.allow_login_using_user_name = 0
	settings.flags.ignore_permissions = True
	settings.save()
	if company := frappe.conf.get("books_tenant_company"):
		wizard = frappe.get_single("Books Setup Wizard")
		if not wizard.company_name:
			wizard.db_set("company_name", company)
	frappe.db.commit()
	print("tenant hardened:", frappe.local.site)
