"""FreshBooks: live import of clients, vendors, items and open invoices and bills.

FreshBooks has no chart-of-accounts trial balance API, so opening balances for bank, equity and
other balance sheet accounts come from a trial balance CSV (FreshBooks Reports > Trial Balance >
Export), which a run can take alongside the live connection.
"""

from frappe_books.migration.model import (
	CUSTOMER,
	PURCHASE,
	SALES,
	SUPPLIER,
	Dataset,
	Item,
	OpenDocument,
	Party,
)
from frappe_books.migration.parse import clean, day, money
from frappe_books.migration.sources.oauth import Provider, Session

SOURCE = "FreshBooks"
API = "https://api.freshbooks.com"


class FreshBooks(Provider):
	key = "freshbooks"
	label = SOURCE
	authorize_url = "https://auth.freshbooks.com/oauth/authorize"
	token_url = "https://api.freshbooks.com/auth/oauth/token"
	scopes = (
		"user:profile:read",
		"user:clients:read",
		"user:invoices:read",
		"user:bills:read",
		"user:bill_vendors:read",
		"user:billable_items:read",
	)
	token_auth = "body"


PROVIDER = FreshBooks()


def accounts_for(session: Session) -> list[dict]:
	me = session.get(f"{API}/auth/api/v1/users/me")
	return [
		{"id": m["business"]["account_id"], "name": m["business"].get("name")}
		for m in me.get("response", {}).get("business_memberships", [])
		if m.get("business", {}).get("account_id")
	]


def read(migration) -> Dataset:
	session = Session(PROVIDER, migration)
	account = migration.external_company_id
	data = Dataset(source=SOURCE)

	def pages(path, key):
		page, rows = 1, []
		while True:
			res = session.get(
				f"{API}/accounting/account/{account}/{path}", params={"page": page, "per_page": 100}
			)
			result = res.get("response", {}).get("result", {})
			rows.extend(result.get(key, []))
			if page >= int(result.get("pages") or 1):
				return rows
			page += 1

	for c in pages("users/clients", "clients"):
		data.parties.append(
			Party(
				external_id=f"FB:Client:{c['id']}",
				kind=CUSTOMER,
				name=clean(c.get("organization") or f"{c.get('fname', '')} {c.get('lname', '')}"),
				email=clean(c.get("email")),
				phone=clean(c.get("bus_phone") or c.get("mob_phone")),
				currency=c.get("currency_code", ""),
				address_line1=clean(c.get("p_street")),
				city=clean(c.get("p_city")),
				state=clean(c.get("p_province")),
				pincode=clean(c.get("p_code")),
				country=clean(c.get("p_country")),
			)
		)
	for v in pages("bill_vendors/bill_vendors", "bill_vendors"):
		data.parties.append(
			Party(
				external_id=f"FB:Vendor:{v.get('vendorid') or v.get('id')}",
				kind=SUPPLIER,
				name=clean(v.get("vendor_name")),
				email=clean(v.get("primary_contact_email")),
				phone=clean(v.get("phone")),
				currency=v.get("currency_code", ""),
			)
		)
	for i in pages("items/items", "items"):
		data.items.append(
			Item(
				external_id=f"FB:Item:{i['id']}",
				name=clean(i.get("name")),
				code=clean(i.get("sku")) or clean(i.get("name")),
				rate=money((i.get("unit_cost") or {}).get("amount")),
				description=clean(i.get("description")),
			)
		)

	cutover = migration.cutover_date
	for inv in pages("invoices/invoices", "invoices"):
		outstanding = money((inv.get("outstanding") or {}).get("amount"))
		posting = day(inv.get("create_date"))
		if (
			not outstanding
			or inv.get("v3_status") in ("draft", "paid")
			or (posting and cutover and posting >= cutover)
		):
			continue
		data.open_documents.append(
			OpenDocument(
				external_id=f"FB:Invoice:{inv['id']}",
				kind=SALES,
				party_external_id=f"FB:Client:{inv['customerid']}",
				posting_date=posting,
				open_amount=outstanding,
				number=clean(inv.get("invoice_number")),
				due_date=day(inv.get("due_date")),
				total=money((inv.get("amount") or {}).get("amount")),
			)
		)
	for bill in pages("bills/bills", "bills"):
		outstanding = money((bill.get("outstanding") or {}).get("amount"))
		posting = day(bill.get("issue_date"))
		if not outstanding or (posting and cutover and posting >= cutover):
			continue
		data.open_documents.append(
			OpenDocument(
				external_id=f"FB:Bill:{bill['id']}",
				kind=PURCHASE,
				party_external_id=f"FB:Vendor:{bill.get('vendorid')}",
				posting_date=posting,
				open_amount=outstanding,
				number=clean(bill.get("bill_number")),
				due_date=day(bill.get("due_date")),
				total=money((bill.get("amount") or {}).get("amount")),
			)
		)
	data.warnings.append(
		"FreshBooks has no trial balance API; add its Trial Balance CSV export for bank and equity opening balances."
	)
	return data
