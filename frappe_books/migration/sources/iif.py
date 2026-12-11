"""QuickBooks Desktop: read an IIF export (File > Utilities > Export > Lists to IIF Files, plus
transaction IIF files from QuickBooks or its export tools).

IIF is tab-separated. A row starting with "!" names the columns of a record type (!ACCNT,
!CUST, !VEND, !INVITEM, !TRNS, !SPL); rows of that type follow. A transaction is one TRNS row,
its SPL rows and ENDTRNS. Amounts are signed: positive debit, negative credit. Account names
use ":" for sub-accounts ("Utilities:Electric").
"""

import csv
import io

from frappe_books.migration.model import (
	CUSTOMER,
	PURCHASE,
	SALES,
	SUPPLIER,
	Account,
	Dataset,
	Item,
	Journal,
	JournalLine,
	OpenDocument,
	Party,
)
from frappe_books.migration.parse import ParseError, clean, day, money

SOURCE = "QuickBooks Desktop"
ITEM_SERVICE_TYPES = {"SERV", "OTHC", "PMT", "DISC", "SUBT", "GRP", "COMPTAX"}
SALES_TYPES = {"INVOICE", "CREDIT MEMO", "CASH SALE"}
PURCHASE_TYPES = {"BILL", "BILL REFUND", "CREDIT CARD"}


def read(content: bytes | str) -> Dataset:
	text = content.decode("utf-8-sig", errors="replace") if isinstance(content, bytes) else content
	data = Dataset(source=SOURCE)
	headers: dict[str, list[str]] = {}
	parents: dict[str, str] = {}
	txn: list[tuple[str, dict]] = []
	for line_no, row in enumerate(csv.reader(io.StringIO(text), delimiter="\t"), start=1):
		if not row or not any(cell.strip() for cell in row):
			continue
		kind = row[0].strip()
		if kind.startswith("!"):
			headers[kind[1:].upper()] = [c.strip().upper() for c in row]
			continue
		kind = kind.upper()
		if kind not in headers and kind != "ENDTRNS":
			data.warnings.append(f"Line {line_no}: {kind} rows have no ! header row; skipped.")
			continue
		record = (
			dict(zip(headers.get(kind, []), (c.strip() for c in row), strict=False))
			if kind != "ENDTRNS"
			else {}
		)
		try:
			if kind == "ACCNT":
				_account(data, record, parents)
			elif kind in ("CUST", "VEND"):
				_party(data, record, CUSTOMER if kind == "CUST" else SUPPLIER)
			elif kind == "INVITEM":
				_item(data, record)
			elif kind in ("TRNS", "SPL"):
				txn.append((kind, record))
			elif kind == "ENDTRNS":
				_transaction(data, txn, line_no)
				txn = []
		except ParseError as e:
			data.warnings.append(f"Line {line_no}: {e}")
	if txn:
		data.warnings.append("The file ends inside a transaction (no ENDTRNS); its rows were skipped.")
	return data


def account_id(name: str) -> str:
	return "ACCNT:" + clean(name).lower()


def party_id(kind: str, name: str) -> str:
	return f"{kind}:{clean(name).lower()}"


def _account(data, record, parents):
	full = clean(record.get("NAME"))
	if not full:
		return
	parent, _, leaf = full.rpartition(":")
	data.accounts.append(
		Account(
			external_id=account_id(full),
			name=leaf or full,
			source_type=record.get("ACCNTTYPE", ""),
			number=clean(record.get("ACCNUM")),
			parent_external_id=account_id(parent) if parent else "",
			description=clean(record.get("DESC")),
		)
	)
	if parent:
		parents[full] = parent
		# QuickBooks lists parents before children; a parent row is a group in Books.
		for account in data.accounts:
			if account.external_id == account_id(parent):
				account.is_group = True


def _party(data, record, kind):
	name = clean(record.get("NAME"))
	if not name:
		return
	data.parties.append(
		Party(
			external_id=party_id(kind, name),
			kind=kind,
			name=name,
			email=clean(record.get("EMAIL")),
			phone=clean(record.get("PHONE1")),
			tax_id=clean(record.get("TAXID")),
			address_line1=clean(record.get("BADDR1") or record.get("ADDR1")),
			address_line2=clean(record.get("BADDR2") or record.get("ADDR2")),
		)
	)


def _item(data, record):
	name = clean(record.get("NAME"))
	if not name:
		return
	data.items.append(
		Item(
			external_id="INVITEM:" + name.lower(),
			name=name.rpartition(":")[2] or name,
			code=name.replace(":", " - ")[:140],
			is_service=record.get("INVITEMTYPE", "SERV").upper() in ITEM_SERVICE_TYPES,
			rate=money(record.get("PRICE")),
			description=clean(record.get("DESC")),
			income_account_external_id=account_id(record["ACCNT"]) if record.get("ACCNT") else "",
			expense_account_external_id=account_id(record["COGSACCNT"]) if record.get("COGSACCNT") else "",
		)
	)


def _transaction(data, rows, line_no):
	if not rows or rows[0][0] != "TRNS":
		data.warnings.append(f"Line {line_no}: ENDTRNS without a TRNS row; skipped.")
		return
	head = rows[0][1]
	posting = day(head.get("DATE"))
	ttype = head.get("TRNSTYPE", "").upper()
	external = head.get("TRNSID") or f"{ttype}:{head.get('DOCNUM', '')}:{posting}:{line_no}"
	lines = []
	for _kind, rec in rows:
		amount = money(rec.get("AMOUNT"))
		name = clean(rec.get("NAME"))
		lines.append(
			JournalLine(
				account_external_id=account_id(rec.get("ACCNT", "")),
				debit=amount if amount > 0 else 0,
				credit=-amount if amount < 0 else 0,
				party_external_id=name,  # resolved to a customer or supplier by the loader
				memo=clean(rec.get("MEMO")),
			)
		)
	debit = sum(line.debit for line in lines)
	credit = sum(line.credit for line in lines)
	if debit != credit:
		data.warnings.append(
			f"Line {line_no}: transaction {external} is out of balance by {debit - credit}; skipped."
		)
		return
	data.journals.append(
		Journal(
			external_id=f"IIF:{external}",
			posting_date=posting,
			lines=lines,
			number=clean(head.get("DOCNUM")),
			memo=clean(head.get("MEMO")) or ttype.title(),
			source_type=ttype,
		)
	)
	# An unpaid invoice or bill marked open (OPEN column, older exports) is also an open document.
	if head.get("PAID", "").upper() == "N" and ttype in SALES_TYPES | PURCHASE_TYPES:
		amount = abs(money(head.get("AMOUNT")))
		kind = SALES if ttype in SALES_TYPES else PURCHASE
		data.open_documents.append(
			OpenDocument(
				external_id=f"IIF:OPEN:{external}",
				kind=kind,
				party_external_id=party_id(CUSTOMER if kind == SALES else SUPPLIER, head.get("NAME", "")),
				posting_date=posting,
				open_amount=amount,
				number=clean(head.get("DOCNUM")),
				due_date=day(head.get("DUEDATE")),
				memo=clean(head.get("MEMO")),
			)
		)
