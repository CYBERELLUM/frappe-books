"""Xero: live import through the Xero Accounting API."""

from datetime import timedelta

from frappe_books.migration.model import (
	CUSTOMER,
	PURCHASE,
	SALES,
	SUPPLIER,
	Account,
	Balance,
	Dataset,
	Item,
	OpenDocument,
	Party,
)
from frappe_books.migration.parse import clean, day, money
from frappe_books.migration.sources.oauth import Provider, Session

SOURCE = "Xero"
API = "https://api.xero.com/api.xro/2.0"


class Xero(Provider):
	key = "xero"
	label = SOURCE
	authorize_url = "https://login.xero.com/identity/connect/authorize"
	token_url = "https://identity.xero.com/connect/token"
	# Read-only scopes; overridable in site config as Xero revises its scope names.
	scopes = (
		"offline_access",
		"accounting.settings.read",
		"accounting.contacts.read",
		"accounting.transactions.read",
		"accounting.reports.read",
	)


PROVIDER = Xero()


def tenants(session: Session) -> list[dict]:
	return session.get("https://api.xero.com/connections")


def read(migration) -> Dataset:
	session = Session(PROVIDER, migration)
	headers = {"xero-tenant-id": migration.external_company_id}
	data = Dataset(source=SOURCE)

	def get(path, params=None):
		return session.get(f"{API}/{path}", params=params, headers=headers)

	for a in get("Accounts").get("Accounts", []):
		if a.get("Status") == "ARCHIVED":
			continue
		data.accounts.append(
			Account(
				external_id=f"XERO:Account:{a['AccountID']}",
				name=clean(a.get("Name")),
				source_type="Bank" if a.get("Type") == "BANK" else a.get("Type", ""),
				number=clean(a.get("Code")),
				description=clean(a.get("Description")),
			)
		)
		if a.get("SystemAccount") in ("DEBTORS", "CREDITORS"):
			data.accounts[-1].source_type = (
				"Accounts Receivable" if a["SystemAccount"] == "DEBTORS" else "Accounts Payable"
			)

	page = 1
	while True:
		contacts = get("Contacts", {"page": page, "includeArchived": "false"}).get("Contacts", [])
		for c in contacts:
			kinds = [
				k for k, flag in ((CUSTOMER, c.get("IsCustomer")), (SUPPLIER, c.get("IsSupplier"))) if flag
			] or [CUSTOMER]
			phone = next((p.get("PhoneNumber") for p in c.get("Phones", []) if p.get("PhoneNumber")), "")
			address = next((a for a in c.get("Addresses", []) if a.get("AddressLine1")), {})
			for kind in kinds:
				data.parties.append(
					Party(
						external_id=f"XERO:Contact:{c['ContactID']}:{kind}",
						kind=kind,
						name=clean(c.get("Name")),
						email=clean(c.get("EmailAddress")),
						phone=clean(phone),
						tax_id=clean(c.get("TaxNumber")),
						currency=c.get("DefaultCurrency", ""),
						address_line1=clean(address.get("AddressLine1")),
						address_line2=clean(address.get("AddressLine2")),
						city=clean(address.get("City")),
						state=clean(address.get("Region")),
						pincode=clean(address.get("PostalCode")),
						country=clean(address.get("Country")),
					)
				)
		if len(contacts) < 100:
			break
		page += 1

	codes = {a.number: a.external_id for a in data.accounts if a.number}
	for i in get("Items").get("Items", []):
		sales = i.get("SalesDetails") or {}
		purchase = i.get("PurchaseDetails") or {}
		data.items.append(
			Item(
				external_id=f"XERO:Item:{i['ItemID']}",
				name=clean(i.get("Name") or i.get("Code")),
				code=clean(i.get("Code")),
				is_service=not i.get("IsTrackedAsInventory"),
				rate=money(sales.get("UnitPrice")),
				description=clean(i.get("Description")),
				income_account_external_id=codes.get(sales.get("AccountCode", ""), ""),
				expense_account_external_id=codes.get(
					purchase.get("AccountCode", "") or purchase.get("COGSAccountCode", ""), ""
				),
			)
		)

	cutover = migration.cutover_date
	page = 1
	while True:
		invoices = get("Invoices", {"page": page, "Statuses": "AUTHORISED", "summaryOnly": "true"}).get(
			"Invoices", []
		)
		for inv in invoices:
			posting = day(inv.get("DateString") or inv.get("Date"))
			if not money(inv.get("AmountDue")) or (posting and cutover and posting >= cutover):
				continue
			kind = SALES if inv.get("Type") == "ACCREC" else PURCHASE
			party_kind = CUSTOMER if kind == SALES else SUPPLIER
			data.open_documents.append(
				OpenDocument(
					external_id=f"XERO:Invoice:{inv['InvoiceID']}",
					kind=kind,
					party_external_id=f"XERO:Contact:{inv['Contact']['ContactID']}:{party_kind}",
					posting_date=posting,
					open_amount=money(inv.get("AmountDue")),
					number=clean(inv.get("InvoiceNumber")),
					due_date=day(inv.get("DueDateString") or inv.get("DueDate")),
					total=money(inv.get("Total")),
					memo=clean(inv.get("Reference")),
				)
			)
		if len(invoices) < 100:
			break
		page += 1

	as_of = (cutover - timedelta(days=1)).isoformat()
	report = get("Reports/TrialBalance", {"date": as_of}).get("Reports", [{}])[0]
	for section in report.get("Rows", []):
		for row in section.get("Rows", []):
			cells = row.get("Cells") or []
			if row.get("RowType") != "Row" or len(cells) < 3:
				continue
			account_id = next(
				(a.get("Value") for a in (cells[0].get("Attributes") or []) if a.get("Id") == "account"), None
			)
			if not account_id:
				continue
			# Columns: Account, Debit, Credit, YTD Debit, YTD Credit; the balance sheet carries forward in YTD.
			debit = money(cells[3].get("Value")) if len(cells) > 4 else money(cells[1].get("Value"))
			credit = money(cells[4].get("Value")) if len(cells) > 4 else money(cells[2].get("Value"))
			if debit - credit:
				data.balances.append(
					Balance(account_external_id=f"XERO:Account:{account_id}", amount=debit - credit)
				)
	return data
