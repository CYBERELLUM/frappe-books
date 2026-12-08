# Copyright (c) 2026, Cyberellum Technologies & Laboratory Inc. and contributors
# For license information, please see license.txt

import json

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import get_url

from frappe_books.migration import runner
from frappe_books.migration.sources.oauth import new_state

LIVE_SOURCES = ("QuickBooks Online", "Xero", "Zoho Books", "FreshBooks")
FILE_SOURCES = ("QuickBooks Desktop (IIF file)", "Wave, Sage or other CSV")
CALLBACK = "/api/method/frappe_books.migration.api.oauth_callback"


class BooksMigration(Document):
	def validate(self):
		if self.mode == "Full history" and self.source in LIVE_SOURCES:
			frappe.throw(
				_("Full history comes from export files. For {0}, use Opening balances.").format(self.source)
			)
		if self.source in FILE_SOURCES and not self.import_file and self.status not in ("Draft",):
			frappe.throw(_("Attach the export file first."))

	@frappe.whitelist()
	def connect(self) -> str:
		"""Return the provider's sign-in address; the callback stores the tokens on this record."""
		frappe.only_for(("System Manager", "Books Manager"))
		provider = runner.provider_for(self)
		if not provider.configured():
			frappe.throw(
				_(
					"{0} sign-in is being enabled for Burn Books. Meanwhile, export your data from {0} and use a file source."
				).format(self.source)
			)
		self.oauth_state = new_state()
		self.save()
		frappe.db.commit()
		return provider.authorize(get_url(CALLBACK), f"{self.name}:{self.oauth_state}")

	@frappe.whitelist()
	def preview(self):
		"""Run the whole migration in a transaction that is rolled back, and report what it would make."""
		frappe.only_for(("System Manager", "Books Manager"))
		return self._enqueue(dry_run=True)

	@frappe.whitelist()
	def start(self):
		frappe.only_for(("System Manager", "Books Manager"))
		if self.status == "Running":
			frappe.throw(_("This migration is already running."))
		return self._enqueue(dry_run=False)

	def _enqueue(self, dry_run: bool):
		self.db_set(
			{"status": "Running", "summary": _("Preview running…") if dry_run else _("Import running…")}
		)
		frappe.enqueue(
			"frappe_books.migration.runner.run",
			queue="long",
			timeout=3 * 3600,
			migration=self.name,
			dry_run=dry_run,
			user=frappe.session.user,
			job_id=f"books_migration::{self.name}",
			deduplicate=True,
			enqueue_after_commit=True,
		)
		return {"queued": True}

	def set_result(self, result: dict):
		made = sum(result.get("made", {}).values())
		errors = len(result.get("errors", []))
		if result.get("dry_run"):
			status = "Previewed"
			summary = _("Preview: {0} records would be made, {1} problems to review.").format(made, errors)
		else:
			status = "Completed with errors" if errors else "Completed"
			summary = _("Imported {0} records; {1} problems to review.").format(made, errors)
		self.db_set(
			{"status": status, "summary": summary, "last_report": json.dumps(result, indent=1, default=str)}
		)
