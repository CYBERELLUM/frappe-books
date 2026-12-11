"""Build the Cyberellum Finance snapshot of Burn Books in-process, as the read-only finance-sync user.

Runs inside burn-books-backend-1 from the bench's sites directory and prints one JSON object; the
host (sync.sh) signs it with KMS and posts it to burn.axiom-x.us. Reading in-process means the
sync never crosses the Cloudflare Access lock on burn-books.axiom-x.us. The payload matches what
the retired Lambda (cyberellum-finance-books-sync) sent, so the ingest endpoint is unchanged.
"""

import json
import sys
from datetime import UTC, datetime

import frappe

SITE = "burn-books.axiom-x.us"
SYNC_USER = "finance-sync@burn-books.axiom-x.us"
PERIOD = "This Year"


def call(errors, label, fn, *args, **kwargs):
	try:
		return fn(*args, **kwargs)
	except Exception as e:  # one failed figure is reported in the snapshot, not fatal
		errors.append(f"{label}: {type(e).__name__}")
		frappe.db.rollback()
		return None


def main():
	frappe.init(site=SITE, sites_path=".")
	frappe.connect()
	try:
		frappe.set_user(SYNC_USER if frappe.db.exists("User", SYNC_USER) else "Guest")
		from frappe_books.reports import dashboard, financial_statements

		errors: list[str] = []
		setup = bool(frappe.db.get_single_value("Books Accounting Settings", "setup_complete"))
		# default_currency is a virtual field (no table column), so read it from the document.
		currency = None
		if setup and (company := frappe.db.get_value("Books Company", {}, "name")):
			currency = call(
				errors,
				"currency",
				lambda: frappe.get_cached_doc("Books Company", company).get("default_currency"),
			)
		pnl = cash = sales = purchases = balances = None
		top = []
		if setup:
			pnl = call(errors, "profit_and_loss", dashboard.get_profit_and_loss, period=PERIOD)
			cash = call(errors, "cashflow", dashboard.get_cashflow, period=PERIOD)
			top = call(errors, "top_expenses", dashboard.get_top_expenses, period=PERIOD) or []
			sales = call(
				errors, "sales", dashboard.get_invoice_summary, doctype="Books Sales Invoice", period=PERIOD
			)
			purchases = call(
				errors,
				"purchases",
				dashboard.get_invoice_summary,
				doctype="Books Purchase Invoice",
				period=PERIOD,
			)
			balances = call(errors, "account_balances", financial_statements.get_account_balances)

		def summary(x):
			if not x:
				return None
			return {k: x.get(k) for k in ("paid", "unpaid", "paid_count", "unpaid_count")}

		body = {
			"source": "frappe-books",
			"site": SITE,
			"captured_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
			"period": PERIOD,
			"setup_complete": setup,
			"currency": currency,
			"profit_and_loss": pnl,
			"cashflow": cash,
			"top_expenses": top,
			"invoices": {"sales": summary(sales), "purchases": summary(purchases)},
			"account_balances": balances,
			"errors": errors[:50],
		}
		sys.stdout.write(json.dumps(body, default=str, separators=(",", ":")))
	finally:
		frappe.destroy()


if __name__ == "__main__":
	main()
