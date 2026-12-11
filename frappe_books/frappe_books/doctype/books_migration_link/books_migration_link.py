# Copyright (c) 2026, Cyberellum Technologies & Laboratory Inc. and contributors
# For license information, please see license.txt

from frappe.model.document import Document


class BooksMigrationLink(Document):
	"""Which Books record a source record became, so a rerun of a migration skips it."""
