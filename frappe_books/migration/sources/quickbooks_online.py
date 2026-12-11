"""QuickBooks Online: live import through the Intuit Accounting API (v3)."""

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

SOURCE = "QuickBooks Online"
MINOR_VERSION = "75"


class QuickBooks(Provider):
	key = "quickbooks"
	label = SOURCE
	authorize_url = "https://appcenter.intuit.com/connect/oauth2"
	token_url = "https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer"
	scopes = ("com.intuit.quickbooks.accounting",)

	def api_base(self) -> str:
		if self.config().get("environment") == "sandbox":
			return "https://sandbox-quickbooks.api.intuit.com"
		return "https://quickbooks.api.intuit.com"


PROVIDER = QuickBooks()


def read(migration) -> Dataset:
	session = Session(PROVIDER, migration)
	base = f"{PROVIDER.api_base()}/v3/company/{migration.external_company_id}"
	data = Dataset(source=SOURCE)

	def query(entity: str, where: str = "") -> list[dict]:
		rows, start = [], 1
		while True:
			sql = f"select * from {entity} {where} startposition {start} maxresults 1000"
			res = session.get(f"{base}/query", params={"query": sql, "minorversion": MINOR_VERSION})
			batch = res.get("QueryResponse", {}).get(entity, [])
			rows.extend(batch)
			if len(batch) < 1000:
				return rows
			start += 1000

	for a in query("Account"):
		data.accounts.append(
			Account(
				external_id=f"QBO:Account:{a['Id']}",
				name=clean(a.get("Name")),
				source_type=a.get("AccountType", ""),
				number=clean(a.get("AcctNum")),
				parent_external_id=f"QBO:Account:{a['ParentRef']['value']}" if a.get("ParentRef") else "",
				description=clean(a.get("Description")) or a.get("AccountSubType", ""),
			)
		)
	parent_ids = {a.parent_external_id for a in data.accounts}
	for account in data.accounts:
		account.is_group = account.external_id in parent_ids

	for kind, entity in ((CUSTOMER, "Customer"), (SUPPLIER, "Vendor")):
		for p in query(entity):
			address = p.get("BillAddr") or {}
			data.parties.append(
				Party(
					external_id=f"QBO:{entity}:{p['Id']}",
					kind=kind,
					name=clean(p.get("DisplayName")),
					email=clean((p.get("PrimaryEmailAddr") or {}).get("Address")),
					phone=clean((p.get("PrimaryPhone") or {}).get("FreeFormNumber")),
					tax_id=clean(p.get("PrimaryTaxIdentifier") or p.get("TaxIdentifier")),
					currency=(p.get("CurrencyRef") or {}).get("value", ""),
					address_line1=clean(address.get("Line1")),
					address_line2=clean(address.get("Line2")),
					city=clean(address.get("City")),
					state=clean(address.get("CountrySubDivisionCode")),
					pincode=clean(address.get("PostalCode")),
					country=clean(address.get("Country")),
				)
			)

	for i in query("Item"):
		if i.get("Type") == "Category":
			continue
		data.items.append(
			Item(
				external_id=f"QBO:Item:{i['Id']}",
				name=clean(i.get("Name")),
				code=clean(i.get("Sku"))
				or clean(i.get("FullyQualifiedName") or i.get("Name")).replace(":", " - "),
				is_service=i.get("Type") != "Inventory",
				rate=money(i.get("UnitPrice")),
				description=clean(i.get("Description")),
				income_account_external_id=f"QBO:Account:{i['IncomeAccountRef']['value']}"
				if i.get("IncomeAccountRef")
				else "",
				expense_account_external_id=f"QBO:Account:{i['ExpenseAccountRef']['value']}"
				if i.get("ExpenseAccountRef")
				else "",
			)
		)

	cutover = migration.cutover_date
	for kind, entity, party_ref, party_entity in (
		(SALES, "Invoice", "CustomerRef", "Customer"),
		(PURCHASE, "Bill", "VendorRef", "Vendor"),
	):
		for doc in query(entity, "where Balance > '0'"):
			posting = day(doc.get("TxnDate"))
			if posting and cutover and posting >= cutover:
				continue
			data.open_documents.append(
				OpenDocument(
					external_id=f"QBO:{entity}:{doc['Id']}",
					kind=kind,
					party_external_id=f"QBO:{party_entity}:{doc[party_ref]['value']}",
					posting_date=posting,
					open_amount=money(doc.get("Balance")),
					number=clean(doc.get("DocNumber")),
					due_date=day(doc.get("DueDate")),
					total=money(doc.get("TotalAmt")),
					memo=clean(doc.get("PrivateNote")),
				)
			)

	as_of = (cutover - timedelta(days=1)).isoformat()
	report = session.get(
		f"{base}/reports/TrialBalance",
		params={
			"end_date": as_of,
			"accounting_method": migration.accounting_method or "Accrual",
			"minorversion": MINOR_VERSION,
		},
	)
	for row in _report_rows(report.get("Rows", {})):
		cols = row.get("ColData") or []
		if len(cols) < 3 or not cols[0].get("id"):
			continue
		amount = money(cols[1].get("value")) - money(cols[2].get("value"))
		if amount:
			data.balances.append(Balance(account_external_id=f"QBO:Account:{cols[0]['id']}", amount=amount))
	return data


def _report_rows(rows: dict):
	for row in rows.get("Row", []):
		if row.get("type") == "Data" or "ColData" in row:
			yield row
		if "Rows" in row:
			yield from _report_rows(row["Rows"])
