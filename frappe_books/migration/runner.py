"""Read a migration's source into a Dataset and load it, in a background job."""

import json
import traceback

import frappe

from frappe_books.migration import loader
from frappe_books.migration.model import Dataset
from frappe_books.migration.sources import csv_files, freshbooks, iif, quickbooks_online, xero, zoho_books

LIVE_READERS = {
	"QuickBooks Online": quickbooks_online.read,
	"Xero": xero.read,
	"Zoho Books": zoho_books.read,
	"FreshBooks": freshbooks.read,
}


def provider_for(migration):
	if migration.source == "QuickBooks Online":
		return quickbooks_online.PROVIDER
	if migration.source == "Xero":
		return xero.PROVIDER
	if migration.source == "Zoho Books":
		return zoho_books.provider(migration.region)
	if migration.source == "FreshBooks":
		return freshbooks.PROVIDER
	frappe.throw(f"{migration.source} imports from a file; it needs no sign-in.")


def read_file(migration) -> tuple[bytes, str]:
	file = frappe.get_doc("File", {"file_url": migration.import_file})
	return file.get_content(), file.file_name


def dataset_for(migration) -> Dataset:
	if migration.source in LIVE_READERS:
		if not migration.external_company_id:
			frappe.throw(f"Connect to {migration.source} first.")
		data = LIVE_READERS[migration.source](migration)
		if migration.import_file:
			content, name = read_file(migration)
			extra = csv_files.read(content, name)
			# A file alongside a live connection supplies what the API does not (FreshBooks balances).
			data.accounts.extend(extra.accounts)
			data.balances.extend(extra.balances)
			data.warnings.extend(extra.warnings)
		return data
	content, name = read_file(migration)
	if migration.source.startswith("QuickBooks Desktop"):
		if name.lower().endswith((".csv", ".zip")):
			data = csv_files.read(content, name)
			data.source = iif.SOURCE
			return data
		return iif.read(content)
	kind = "" if migration.csv_kind in (None, "", "Detect automatically") else migration.csv_kind
	return csv_files.read(content, name, kind=kind, party_kind=migration.csv_party_kind or "")


def run(migration: str, dry_run: bool, user: str | None = None):
	if user:
		frappe.set_user(user)
	doc = frappe.get_doc("Books Migration", migration)
	try:
		data = dataset_for(doc)
		result = loader.load(doc, data, doc.mode, dry_run=dry_run)
		if not dry_run:
			frappe.db.commit()
		doc.set_result(result)
		frappe.db.commit()
	except Exception as e:
		frappe.db.rollback()
		message = frappe.utils.strip_html(getattr(e, "message", None) or str(e))
		doc.db_set(
			{
				"status": "Failed",
				"summary": message[:500],
				"last_report": json.dumps(
					{"error": message, "trace": traceback.format_exc()[-4000:]}, indent=1
				),
			}
		)
		frappe.db.commit()
	frappe.publish_realtime(
		"books_migration_done", {"name": migration}, user=user, doctype="Books Migration", docname=migration
	)
