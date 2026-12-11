"""Zoho Books: live import through the Zoho Books API v3 (any Zoho data center)."""

from datetime import timedelta
from typing import ClassVar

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

SOURCE = "Zoho Books"
# Zoho data centers: accounts host -> API host
DATA_CENTERS = {
	"com": ("https://accounts.zoho.com", "https://www.zohoapis.com"),
	"eu": ("https://accounts.zoho.eu", "https://www.zohoapis.eu"),
	"in": ("https://accounts.zoho.in", "https://www.zohoapis.in"),
	"com.au": ("https://accounts.zoho.com.au", "https://www.zohoapis.com.au"),
	"jp": ("https://accounts.zoho.jp", "https://www.zohoapis.jp"),
	"ca": ("https://accounts.zohocloud.ca", "https://www.zohoapis.ca"),
	"sa": ("https://accounts.zoho.sa", "https://www.zohoapis.sa"),
}


class ZohoBooks(Provider):
	key = "zoho"
	label = SOURCE
	scopes = (
		"ZohoBooks.settings.READ",
		"ZohoBooks.contacts.READ",
		"ZohoBooks.invoices.READ",
		"ZohoBooks.bills.READ",
		"ZohoBooks.accountants.READ",
		"ZohoBooks.reports.READ",
	)
	extra_authorize: ClassVar[dict] = {"access_type": "offline", "prompt": "consent"}
	token_auth = "body"

	def __init__(self, region: str = "com"):
		accounts, self.api = DATA_CENTERS.get(region, DATA_CENTERS["com"])
		self.authorize_url = f"{accounts}/oauth/v2/auth"
		self.token_url = f"{accounts}/oauth/v2/token"


def provider(region: str = "com") -> ZohoBooks:
	return ZohoBooks(region or "com")


def read(migration) -> Dataset:
	zoho = provider(migration.region)
	session = Session(zoho, migration)
	org = migration.external_company_id
	data = Dataset(source=SOURCE)

	def pages(path, key, params=None):
		page, rows = 1, []
		while True:
			res = session.get(
				f"{zoho.api}/books/v3/{path}",
				params={"organization_id": org, "page": page, "per_page": 200, **(params or {})},
			)
			rows.extend(res.get(key, []))
			if not (res.get("page_context") or {}).get("has_more_page"):
				return rows
			page += 1

	for a in pages("chartofaccounts", "chartofaccounts"):
		if not a.get("is_active", True):
			continue
		data.accounts.append(
			Account(
				external_id=f"ZOHO:Account:{a['account_id']}",
				name=clean(a.get("account_name")),
				source_type=a.get("account_type", "").replace("_", " "),
				number=clean(a.get("account_code")),
				parent_external_id=f"ZOHO:Account:{a['parent_account_id']}"
				if a.get("parent_account_id")
				else "",
				description=clean(a.get("description")),
			)
		)
	parent_ids = {a.parent_external_id for a in data.accounts}
	for account in data.accounts:
		account.is_group = account.external_id in parent_ids

	for c in pages("contacts", "contacts"):
		kind = SUPPLIER if c.get("contact_type") == "vendor" else CUSTOMER
		data.parties.append(
			Party(
				external_id=f"ZOHO:Contact:{c['contact_id']}",
				kind=kind,
				name=clean(c.get("contact_name")),
				email=clean(c.get("email")),
				phone=clean(c.get("phone") or c.get("mobile")),
				currency=c.get("currency_code", ""),
			)
		)

	for i in pages("items", "items"):
		data.items.append(
			Item(
				external_id=f"ZOHO:Item:{i['item_id']}",
				name=clean(i.get("name")),
				code=clean(i.get("sku")) or clean(i.get("name")),
				is_service=i.get("product_type") != "goods" or i.get("item_type") != "inventory",
				rate=money(i.get("rate")),
				description=clean(i.get("description")),
				income_account_external_id=f"ZOHO:Account:{i['account_id']}" if i.get("account_id") else "",
				expense_account_external_id=f"ZOHO:Account:{i['purchase_account_id']}"
				if i.get("purchase_account_id")
				else "",
			)
		)

	cutover = migration.cutover_date
	for kind, path, number_field in (
		(SALES, "invoices", "invoice_number"),
		(PURCHASE, "bills", "bill_number"),
	):
		for doc in pages(path, path, {"filter_by": "Status.Unpaid"}) + pages(
			path, path, {"filter_by": "Status.PartiallyPaid"}
		):
			posting = day(doc.get("date"))
			if not money(doc.get("balance")) or (posting and cutover and posting >= cutover):
				continue
			data.open_documents.append(
				OpenDocument(
					external_id=f"ZOHO:{path}:{doc.get('invoice_id') or doc.get('bill_id')}",
					kind=kind,
					party_external_id=f"ZOHO:Contact:{doc.get('customer_id') or doc.get('vendor_id')}",
					posting_date=posting,
					open_amount=money(doc.get("balance")),
					number=clean(doc.get(number_field)),
					due_date=day(doc.get("due_date")),
					total=money(doc.get("total")),
					memo=clean(doc.get("reference_number")),
				)
			)

	as_of = (cutover - timedelta(days=1)).isoformat()
	report = session.get(
		f"{zoho.api}/books/v3/reports/trialbalance",
		params={"organization_id": org, "to_date": as_of, "cash_based": "false"},
	)
	for row in _walk(report):
		account_id = row.get("account_id")
		if account_id and ("debit" in row or "credit" in row):
			amount = money(row.get("debit")) - money(row.get("credit"))
			if amount:
				data.balances.append(Balance(account_external_id=f"ZOHO:Account:{account_id}", amount=amount))
	if not data.balances:
		data.warnings.append(
			"Zoho returned no trial balance rows; bring opening balances as a trial balance CSV."
		)
	return data


def _walk(node):
	if isinstance(node, dict):
		yield node
		for value in node.values():
			yield from _walk(value)
	elif isinstance(node, list):
		for value in node:
			yield from _walk(value)
