"""Wave, Sage, QuickBooks report exports and any other CSV: guided import with column matching.

A file is one CSV or a .zip of CSVs. Each CSV is recognized by its columns (and file name when
the columns fit more than one kind): chart of accounts, customers, suppliers, items, trial
balance, open invoices, open bills, or journal/transaction lines. Column names are matched
through the aliases below, case- and punctuation-insensitive, so most exports load as they are.
A caller may pass an explicit kind and column map for anything the aliases do not cover.
"""

import csv
import io
import re
import zipfile
from collections import OrderedDict
from decimal import Decimal

from frappe_books.migration.model import (
	CUSTOMER,
	PURCHASE,
	SALES,
	SUPPLIER,
	Account,
	Balance,
	Dataset,
	Item,
	Journal,
	JournalLine,
	OpenDocument,
	Party,
)
from frappe_books.migration.parse import ParseError, clean, day, money

SOURCE = "CSV"

ALIASES = {
	"account": [
		"account",
		"account name",
		"accountname",
		"nominal name",
		"ledger",
		"account title",
		"gl account",
	],
	"number": [
		"account number",
		"number",
		"code",
		"account code",
		"acct num",
		"acct no",
		"account #",
		"n/c",
		"nominal code",
		"accnum",
	],
	"type": ["type", "account type", "class", "category", "account class", "detail type", "accnttype"],
	"parent": ["parent", "parent account", "sub account of", "subaccount of", "header"],
	"description": [
		"description",
		"desc",
		"memo",
		"notes",
		"transaction description",
		"details",
		"narrative",
	],
	"party": [
		"customer",
		"customer name",
		"client",
		"client name",
		"vendor",
		"vendor name",
		"supplier",
		"supplier name",
		"display name",
		"company",
		"company name",
		"contact",
		"contact name",
		"payee",
		"full name",
	],
	"email": ["email", "e-mail", "email address", "primary email"],
	"phone": ["phone", "phone number", "telephone", "mobile", "main phone", "phone1"],
	"tax_id": ["tax id", "tax number", "ein", "vat number", "gst number", "tin", "abn"],
	"currency": ["currency", "currency code"],
	"address": ["address", "address line 1", "street", "billing address", "address 1", "baddr1"],
	"city": ["city", "town"],
	"state": ["state", "province", "region", "county"],
	"zip": ["zip", "postal code", "postcode", "zip code"],
	"country": ["country"],
	"item": ["item", "item name", "product", "product/service", "service", "product name"],
	"sku": ["sku", "item code", "code", "product code"],
	"rate": ["price", "rate", "sales price", "unit price", "selling price", "price/rate", "sale price"],
	"income_account": ["income account", "sales account", "revenue account"],
	"expense_account": ["expense account", "purchase account", "cogs account", "cost account"],
	"debit": [
		"debit",
		"debit amount",
		"debit amount (two column approach)",
		"debits",
		"dr",
		"debit (in business currency)",
	],
	"credit": [
		"credit",
		"credit amount",
		"credit amount (two column approach)",
		"credits",
		"cr",
		"credit (in business currency)",
	],
	"amount": ["amount", "balance", "net", "net amount", "amount (one column)", "value", "total"],
	"open_amount": [
		"open balance",
		"amount due",
		"balance due",
		"due",
		"outstanding",
		"open amount",
		"remaining",
		"unpaid",
	],
	"total": ["total", "invoice total", "bill total", "grand total", "amount"],
	"doc_number": [
		"invoice number",
		"invoice no",
		"invoice #",
		"bill number",
		"bill no",
		"bill #",
		"num",
		"number",
		"ref",
		"reference",
		"doc number",
		"document number",
		"journal no",
		"transaction id",
		"entry no",
	],
	"date": [
		"date",
		"transaction date",
		"invoice date",
		"bill date",
		"posting date",
		"txn date",
		"entry date",
	],
	"due_date": ["due date", "due"],
	"txn_id": [
		"transaction id",
		"journal id",
		"entry id",
		"trans no",
		"transaction number",
		"journal no",
		"id",
	],
}

KIND_SIGNATURES = OrderedDict(
	[
		("journal", ({"account", "date"}, [{"debit", "credit"}, {"amount"}])),
		("trial_balance", ({"account"}, [{"debit", "credit"}, {"amount"}])),
		("open_invoices", ({"party", "open_amount"}, [])),
		("items", ({"item"}, [{"rate"}, {"sku"}, {"income_account"}])),
		("parties", ({"party"}, [{"email"}, {"phone"}, {"address"}, {"tax_id"}])),
		("accounts", ({"account", "type"}, [])),
	]
)


def read(
	content: bytes, filename: str = "", kind: str = "", column_map: dict | None = None, party_kind: str = ""
) -> Dataset:
	data = Dataset(source=SOURCE)
	files = _files(content, filename)
	for name, raw in files:
		rows, headers = _rows(raw)
		if not rows:
			data.warnings.append(f"{name}: no rows.")
			continue
		columns = _match_columns(headers, column_map or {})
		file_kind = kind or detect_kind(columns, name)
		if not file_kind:
			data.warnings.append(
				f"{name}: columns not recognized ({', '.join(headers[:8])}); choose its kind and columns."
			)
			continue
		reader = READERS[file_kind]
		pk = party_kind or _party_kind_from_name(name)
		for line_no, row in enumerate(rows, start=2):
			try:
				reader(data, _get(row, columns), name, line_no, pk)
			except ParseError as e:
				data.warnings.append(f"{name} row {line_no}: {e}")
	_group_journal_lines(data)
	return data


def detect_kind(columns: dict, filename: str = "") -> str:
	present = set(columns)
	lower = filename.lower()
	for kind, (needed, any_of) in KIND_SIGNATURES.items():
		if needed <= present and (not any_of or any(group <= present for group in any_of)):
			if kind == "trial_balance" and "date" in present:
				continue
			if kind == "open_invoices" and "date" not in present and "doc_number" not in present:
				continue
			return kind
	for word, kind in (
		("account", "accounts"),
		("chart", "accounts"),
		("customer", "parties"),
		("vendor", "parties"),
		("supplier", "parties"),
		("item", "items"),
		("product", "items"),
		("trial", "trial_balance"),
	):
		if word in lower:
			return kind
	return ""


def _files(content: bytes, filename: str) -> list[tuple[str, bytes]]:
	if filename.lower().endswith(".zip") or content[:2] == b"PK":
		with zipfile.ZipFile(io.BytesIO(content)) as zf:
			return [
				(n, zf.read(n))
				for n in zf.namelist()
				if n.lower().endswith((".csv", ".txt")) and not n.startswith("__MACOSX")
			]
	return [(filename or "upload.csv", content)]


def _rows(raw: bytes) -> tuple[list[list[str]], list[str]]:
	text = raw.decode("utf-8-sig", errors="replace")
	sample = text[:4096]
	try:
		dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
	except csv.Error:
		dialect = csv.excel
	all_rows = [r for r in csv.reader(io.StringIO(text), dialect) if any(c.strip() for c in r)]
	# Reports often carry title lines above the header: take the first row with 2+ known columns.
	for index, row in enumerate(all_rows[:15]):
		if len(_match_columns(row, {})) >= 2:
			return all_rows[index + 1 :], [c.strip() for c in row]
	return (all_rows[1:], [c.strip() for c in all_rows[0]]) if all_rows else ([], [])


def _norm(value: str) -> str:
	return re.sub(r"[^a-z0-9#/]+", " ", value.lower()).strip()


def _match_columns(headers: list[str], column_map: dict) -> dict[str, int]:
	"""Map field -> column index; an explicit map wins, then exact aliases in alias order."""
	normalized = [_norm(h) for h in headers]
	found: dict[str, int] = {}
	for field, header in (column_map or {}).items():
		if _norm(header) in normalized:
			found[field] = normalized.index(_norm(header))
	taken = set(found.values())
	for field, aliases in ALIASES.items():
		if field in found:
			continue
		for alias in map(_norm, aliases):
			if alias in normalized and normalized.index(alias) not in taken:
				found[field] = normalized.index(alias)
				taken.add(found[field])
				break
	# A bare "Name" column means an account, a party or an item depending on its neighbours.
	if "name" in normalized and normalized.index("name") not in taken:
		index = normalized.index("name")
		if found.keys() & {"debit", "credit", "amount", "type", "number", "parent"}:
			found.setdefault("account", index)
		elif found.keys() & {"rate", "sku", "income_account"}:
			found.setdefault("item", index)
		else:
			found.setdefault("party", index)
	return found


def _get(row, columns):
	return {field: (row[index].strip() if index < len(row) else "") for field, index in columns.items()}


def _party_kind_from_name(name: str) -> str:
	lower = name.lower()
	if any(word in lower for word in ("vendor", "supplier", "bill", "payable")):
		return SUPPLIER
	return CUSTOMER


def _account_id(name: str) -> str:
	return "CSV:ACCOUNT:" + clean(name).lower()


def _party_id(kind: str, name: str) -> str:
	return f"{kind}:{clean(name).lower()}"


def _accounts(data, r, *_):
	if not clean(r.get("account")):
		return
	parent = clean(r.get("parent"))
	data.accounts.append(
		Account(
			external_id=_account_id(r["account"]),
			name=clean(r["account"]).rpartition(":")[2],
			source_type=r.get("type", ""),
			number=clean(r.get("number")),
			parent_external_id=_account_id(parent) if parent else "",
			description=clean(r.get("description")),
		)
	)


def _parties(data, r, _name, _line, party_kind):
	name = clean(r.get("party"))
	if not name:
		return
	data.parties.append(
		Party(
			external_id=_party_id(party_kind, name),
			kind=party_kind,
			name=name,
			email=clean(r.get("email")),
			phone=clean(r.get("phone")),
			tax_id=clean(r.get("tax_id")),
			currency=clean(r.get("currency")).upper(),
			address_line1=clean(r.get("address")),
			city=clean(r.get("city")),
			state=clean(r.get("state")),
			pincode=clean(r.get("zip")),
			country=clean(r.get("country")),
		)
	)


def _items(data, r, *_):
	name = clean(r.get("item"))
	if not name:
		return
	data.items.append(
		Item(
			external_id="CSV:ITEM:" + (clean(r.get("sku")) or name).lower(),
			name=name,
			code=clean(r.get("sku")) or name,
			rate=money(r.get("rate")),
			description=clean(r.get("description")),
			is_service=(r.get("type", "").lower() not in ("inventory", "stock", "product")),
			income_account_external_id=_account_id(r["income_account"]) if r.get("income_account") else "",
			expense_account_external_id=_account_id(r["expense_account"]) if r.get("expense_account") else "",
		)
	)


def _signed(r) -> Decimal:
	if "debit" in r or "credit" in r:
		return money(r.get("debit")) - money(r.get("credit"))
	return money(r.get("amount"))


def _trial_balance(data, r, *_):
	name = clean(r.get("account"))
	if not name or name.lower().startswith("total"):
		return
	amount = _signed(r)
	if amount:
		data.balances.append(Balance(account_external_id=_account_id(name), amount=amount))
		if not any(a.external_id == _account_id(name) for a in data.accounts):
			data.accounts.append(
				Account(
					external_id=_account_id(name),
					name=name.rpartition(":")[2],
					source_type=r.get("type", ""),
					number=clean(r.get("number")),
				)
			)


def _open_documents(data, r, name, line_no, party_kind):
	party = clean(r.get("party"))
	amount = money(r.get("open_amount"))
	if not party or not amount:
		return
	number = clean(r.get("doc_number"))
	kind = PURCHASE if party_kind == SUPPLIER else SALES
	data.open_documents.append(
		OpenDocument(
			external_id=f"CSV:{kind}:{number or f'{name}:{line_no}'}",
			kind=kind,
			party_external_id=_party_id(party_kind, party),
			posting_date=day(r.get("date")),
			open_amount=amount,
			number=number,
			due_date=day(r.get("due_date")),
			total=money(r.get("total")) if r.get("total") else None,
			memo=clean(r.get("description")),
		)
	)
	if not any(p.external_id == _party_id(party_kind, party) for p in data.parties):
		data.parties.append(Party(external_id=_party_id(party_kind, party), kind=party_kind, name=party))


def _journal(data, r, name, line_no, _party_kind):
	account = clean(r.get("account"))
	if not account:
		return
	amount = _signed(r)
	key = clean(r.get("txn_id") or r.get("doc_number")) or f"{r.get('date')}|{clean(r.get('description'))}"
	data.journals.append(
		Journal(
			external_id=f"CSV:{key}",
			posting_date=day(r.get("date")),
			number=clean(r.get("doc_number")),
			memo=clean(r.get("description")),
			lines=[
				JournalLine(
					account_external_id=_account_id(account),
					debit=max(amount, 0),
					credit=max(-amount, 0),
					party_external_id=clean(r.get("party")),
					memo=clean(r.get("description")),
				)
			],
		)
	)
	if not any(a.external_id == _account_id(account) for a in data.accounts):
		data.accounts.append(
			Account(
				external_id=_account_id(account),
				name=account.rpartition(":")[2],
				source_type=r.get("type", ""),
				number=clean(r.get("number")),
			)
		)


def _group_journal_lines(data: Dataset):
	"""Journal CSVs have one row per line; join rows of the same transaction and keep balanced ones."""
	grouped: OrderedDict[str, Journal] = OrderedDict()
	for journal in data.journals:
		if journal.external_id in grouped:
			grouped[journal.external_id].lines.extend(journal.lines)
		else:
			grouped[journal.external_id] = journal
	balanced = []
	for journal in grouped.values():
		debit = sum(line.debit for line in journal.lines)
		credit = sum(line.credit for line in journal.lines)
		if debit != credit:
			data.warnings.append(
				f"Transaction {journal.external_id} is out of balance by {debit - credit}; skipped."
			)
		elif debit:
			balanced.append(journal)
	data.journals = balanced


READERS = {
	"accounts": _accounts,
	"parties": _parties,
	"items": _items,
	"trial_balance": _trial_balance,
	"open_invoices": _open_documents,
	"journal": _journal,
}
