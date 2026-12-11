"""The OAuth callback every live "Migrate from" connector returns to."""

import frappe
from frappe import _
from frappe.utils import get_url

from frappe_books.frappe_books.doctype.books_migration.books_migration import CALLBACK
from frappe_books.migration import runner
from frappe_books.migration.sources import freshbooks, oauth, xero


@frappe.whitelist(methods=["GET"])
def oauth_callback(code: str | None = None, state: str | None = None, error: str | None = None, **kwargs):
	frappe.only_for(("System Manager", "Books Manager"))
	name, _sep, token = (state or "").partition(":")
	if not name or not frappe.db.exists("Books Migration", name):
		frappe.throw(_("This sign-in link is not for a migration on this site."))
	migration = frappe.get_doc("Books Migration", name)
	if not token or token != migration.oauth_state:
		frappe.throw(_("This sign-in link has expired. Press Connect again."))
	if error or not code:
		frappe.throw(
			_("{0} sign-in was cancelled: {1}").format(migration.source, error or _("no code returned"))
		)

	provider = runner.provider_for(migration)
	tokens = provider.exchange(code, get_url(CALLBACK))
	migration.oauth_state = None
	oauth.save_tokens(migration, tokens)
	session = oauth.Session(provider, migration)

	if migration.source == "QuickBooks Online":
		migration.external_company_id = kwargs.get("realmId")
		info = session.get(
			f"{provider.api_base()}/v3/company/{migration.external_company_id}/companyinfo/{migration.external_company_id}"
		)
		migration.external_company_name = (info.get("CompanyInfo") or {}).get("CompanyName")
	elif migration.source == "Xero":
		tenants = xero.tenants(session)
		if tenants:
			migration.external_company_id = tenants[0]["tenantId"]
			migration.external_company_name = tenants[0].get("tenantName")
	elif migration.source == "Zoho Books":
		orgs = session.get(f"{provider.api}/books/v3/organizations").get("organizations", [])
		default = next((o for o in orgs if o.get("is_default_org")), orgs[0] if orgs else None)
		if default:
			migration.external_company_id = default["organization_id"]
			migration.external_company_name = default.get("name")
	elif migration.source == "FreshBooks":
		accounts = freshbooks.accounts_for(session)
		if accounts:
			migration.external_company_id = accounts[0]["id"]
			migration.external_company_name = accounts[0].get("name")
	migration.status = "Connected"
	migration.summary = _("Connected to {0}. Press Preview to see what will be brought over.").format(
		migration.external_company_name or migration.source
	)
	migration.flags.ignore_permissions = True
	migration.save()
	frappe.db.commit()
	frappe.local.response["type"] = "redirect"
	frappe.local.response["location"] = f"/app/books-migration/{migration.name}"
