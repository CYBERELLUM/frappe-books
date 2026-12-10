"""Write a migration Dataset into the Books company of the current site.

Rules, applied the same way for every source:
- Every record made is linked to its source id (Books Migration Link), so a rerun skips it.
- Accounts keep the source hierarchy under one "<Source> <root type>" group per root type, except
  bank accounts (under the chart's bank group) and receivable/payable control accounts, which map
  onto the company's own so customer and supplier balances stay in one ledger each.
- "Opening balances" mode posts the trial balance on the day before the cutover date as one
  journal entry, and each open invoice and bill at its open amount, with its original number and
  dates. Receivable and payable balances come from the open documents; any difference between
  them and the trial balance goes to Temporary Opening and is reported for review.
- "Full history" mode posts every source transaction as a journal entry instead.
- A dry run does all of this inside a transaction and rolls it back, returning the same report.
"""

from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

import frappe
from frappe.utils import flt

from frappe_books.accounting.accounts import default_party_account
from frappe_books.coa import _create_account, _ensure_group, bank_account_parent, ensure_account
from frappe_books.company import company_value, default_company
from frappe_books.migration.model import CUSTOMER, PURCHASE, SALES, SUPPLIER, Dataset
from frappe_books.migration.typemap import books_account_type

LINK = "Books Migration Link"
PARTY_DOCTYPE = {CUSTOMER: "Books Customer", SUPPLIER: "Books Supplier"}
PARTY_NAME_FIELD = {CUSTOMER: "customer_name", SUPPLIER: "supplier_name"}
OPENING_INVOICES = "Opening Invoices Clearing"
OPENING_BILLS = "Opening Bills Clearing"
TEMPORARY_OPENING = "Temporary Opening"
OPENING_ITEM = "Opening Balance"

MODE_OPENING = "Opening balances"
MODE_HISTORY = "Full history"
MODE_LISTS = "Lists only"


class Loader:
	def __init__(self, migration, dataset: Dataset):
		self.migration = migration
		self.data = dataset
		self.source = dataset.source
		self.made = defaultdict(int)
		self.skipped = defaultdict(int)
		self.warnings: list[str] = list(dataset.warnings)
		self.errors: list[str] = []
		self.account_map: dict[str, str] = {}
		self.party_map: dict[str, tuple[str, str]] = {}
		self.company = default_company()

	# --- links ---------------------------------------------------------------------------------
	def linked(self, external_id: str) -> str | None:
		return frappe.db.get_value(
			LINK, {"source": self.source, "external_id": external_id[:240]}, "reference_name"
		)

	def link(self, external_id, doctype, name, external_type):
		frappe.get_doc(
			{
				"doctype": LINK,
				"migration": self.migration.name,
				"source": self.source,
				"external_type": external_type,
				"external_id": external_id[:240],
				"reference_doctype": doctype,
				"reference_name": name,
			}
		).insert(ignore_permissions=True)

	# --- run -----------------------------------------------------------------------------------
	def run(self, mode: str) -> dict:
		self.load_accounts()
		self.load_parties()
		self.load_items()
		if mode == MODE_OPENING:
			self.load_open_documents()
			self.load_opening_balances()
		elif mode == MODE_HISTORY:
			self.load_journals()
		return self.report(mode)

	def report(self, mode) -> dict:
		return {
			"source": self.source,
			"mode": mode,
			"found": self.data.counts(),
			"made": dict(self.made),
			"already_imported": dict(self.skipped),
			"warnings": self.warnings[:500],
			"errors": self.errors[:500],
		}

	def _guard(self, label, fn, *args):
		savepoint = f"mig_{frappe.generate_hash(length=8)}"
		frappe.db.savepoint(savepoint)
		try:
			return fn(*args)
		except Exception as e:  # one bad record must not stop the rest; it is reported
			frappe.db.rollback(save_point=savepoint)
			message = getattr(e, "message", None) or str(e)
			self.errors.append(f"{label}: {frappe.utils.strip_html(message)[:300]}")
			frappe.clear_messages()
			return None

	# --- accounts ------------------------------------------------------------------------------
	def load_accounts(self):
		by_id = {a.external_id: a for a in self.data.accounts}
		groups_needed = {a.parent_external_id for a in self.data.accounts if a.parent_external_id}

		def depth(account, seen=()):
			parent = by_id.get(account.parent_external_id)
			return (
				0
				if not parent or parent.external_id in seen
				else 1 + depth(parent, (*seen, account.external_id))
			)

		for account in sorted(self.data.accounts, key=depth):
			if account.external_id in groups_needed:
				account.is_group = True
			if name := self.linked(account.external_id):
				self.account_map[account.external_id] = name
				self.skipped["accounts"] += 1
				continue
			self._guard(f"Account {account.name}", self._make_account, account, by_id)

	def _make_account(self, account, by_id):
		root, account_type, matched = books_account_type(account.source_type, account.number)
		if not matched:
			self.warnings.append(
				f"Account {account.name}: type '{account.source_type}' not recognized; filed as {root}."
			)
		if account_type in ("Receivable", "Payable") and not account.is_group:
			# One receivable and one payable control ledger keeps each party's balance in one place.
			if target := default_party_account(account_type):
				self.account_map[account.external_id] = target
				self.link(account.external_id, "Books Account", target, "Account")
				self.made["accounts_mapped_to_control"] += 1
				return
		parent = self.account_map.get(account.parent_external_id)
		if parent and not frappe.db.get_value("Books Account", parent, "is_group"):
			parent = None
		if not parent:
			parent = (
				bank_account_parent([], None)
				if account_type == "Bank"
				else _ensure_group(f"{self.source} {root}", root, [])
			)
		parent_root = frappe.db.get_value("Books Account", parent, "root_type")
		if parent_root != root:
			self.warnings.append(
				f"Account {account.name}: its {root} type differs from its parent's {parent_root}; placed under the {root} group."
			)
			parent = _ensure_group(f"{self.source} {root}", root, [])
		name = account.name.strip()
		if account.number:
			name = f"{name} - {account.number}"
		existing = frappe.db.get_value("Books Account", name, ["root_type", "is_group"], as_dict=True)
		if existing and (existing.root_type != root or bool(existing.is_group) != account.is_group):
			name = f"{name} ({self.source})"
		doc = _create_account(
			name,
			parent,
			root,
			account_type if not account.is_group or account_type == "Bank" else None,
			account.is_group,
		)
		self.account_map[account.external_id] = doc.name
		self.link(account.external_id, "Books Account", doc.name, "Account")
		self.made["accounts"] += 1

	def ledger(self, external_id) -> str | None:
		"""The postable account for a source account; a source parent that holds a balance posts to
		an "<name> - Other" ledger beneath it, as Books groups take no entries."""
		name = self.account_map.get(external_id) or self.linked(external_id)
		if not name:
			return None
		if frappe.db.get_value("Books Account", name, "is_group"):
			root, account_type = frappe.db.get_value("Books Account", name, ["root_type", "account_type"])
			other = f"{name} - Other"
			if not frappe.db.exists("Books Account", other):
				_create_account(
					other, name, root, account_type if account_type not in ("Bank",) else "Bank", False
				)
			return other
		return name

	# --- parties -------------------------------------------------------------------------------
	def load_parties(self):
		for party in self.data.parties:
			if name := self.linked(party.external_id):
				self.party_map[party.external_id] = (PARTY_DOCTYPE[party.kind], name)
				self.skipped[party.kind + "s"] += 1
				continue
			self._guard(f"{party.kind.title()} {party.name}", self._make_party, party)

	def _make_party(self, party):
		doctype = PARTY_DOCTYPE[party.kind]
		name = party.name.strip()[:140]
		if not name:
			return
		if not frappe.db.exists(doctype, name):
			values = {
				"doctype": doctype,
				PARTY_NAME_FIELD[party.kind]: name,
				"tax_id": party.tax_id or None,
				"email_id": party.email or None,
				"mobile_no": party.phone or None,
				"address_line1": party.address_line1 or None,
				"address_line2": party.address_line2 or None,
				"city": party.city or None,
				"state": party.state or None,
				"pincode": party.pincode or None,
			}
			if party.address_line1 and party.country and frappe.db.exists("Country", party.country):
				values["country"] = party.country
			if not party.address_line1:
				for key in ("address_line1", "address_line2", "city", "state", "pincode"):
					values.pop(key)
			doc = frappe.get_doc(values)
			doc.flags.ignore_permissions = True
			doc.insert()
			name = doc.name
			self.made[party.kind + "s"] += 1
		else:
			self.skipped[party.kind + "s_matched_by_name"] += 1
		self.party_map[party.external_id] = (doctype, name)
		self.link(party.external_id, doctype, name, party.kind.title())

	def party(self, reference: str, kind_hint: str = "") -> tuple[str, str] | None:
		"""Resolve a source party id, or a bare name (IIF and CSV journal lines), to (doctype, name)."""
		if not reference:
			return None
		if reference in self.party_map:
			return self.party_map[reference]
		for kind in ([kind_hint] if kind_hint else []) + [CUSTOMER, SUPPLIER]:
			key = f"{kind}:{reference.strip().lower()}"
			if key in self.party_map:
				return self.party_map[key]
			if frappe.db.exists(PARTY_DOCTYPE[kind], reference.strip()):
				return PARTY_DOCTYPE[kind], reference.strip()
		return None

	# --- items ---------------------------------------------------------------------------------
	def load_items(self):
		for item in self.data.items:
			if self.linked(item.external_id):
				self.skipped["items"] += 1
				continue
			self._guard(f"Item {item.name}", self._make_item, item)

	def _make_item(self, item):
		code = (item.code or item.name).strip()[:140]
		if not frappe.db.exists("Books Item", code):
			income = self._typed(self.ledger(item.income_account_external_id), "Income") or company_value(
				"default_income_account"
			)
			expense = self._typed(self.ledger(item.expense_account_external_id), "Expense") or company_value(
				"default_expense_account"
			)
			frappe.get_doc(
				{
					"doctype": "Books Item",
					"item_code": code,
					"item_name": item.name[:140] or code,
					"item_type": "Service" if item.is_service else "Product",
					"standard_rate": flt(item.rate),
					"description": item.description or None,
					"is_stock_item": 0,
					"item_defaults": [
						{"company": self.company, "income_account": income, "expense_account": expense}
					],
				}
			).insert(ignore_permissions=True)
			self.made["items"] += 1
		else:
			self.skipped["items_matched_by_code"] += 1
		self.link(item.external_id, "Books Item", code, "Item")

	@staticmethod
	def _default_ledger(root_type):
		"""The company's default income or expense account, else the oldest ledger of that root type."""
		field = "default_income_account" if root_type == "Income" else "default_expense_account"
		account = company_value(field) or frappe.db.get_value(
			"Books Account", {"root_type": root_type, "is_group": 0}, "name", order_by="lft asc"
		)
		if not account:
			raise frappe.ValidationError(
				f"the chart has no {root_type} account to use as this item's default"
			)
		return account

	@staticmethod
	def _typed(account, root_type):
		if account and frappe.db.get_value("Books Account", account, "root_type") == root_type:
			return account
		return None

	# --- opening balances ----------------------------------------------------------------------
	def _opening_accounts(self):
		temporary = self._ensure_temporary_opening()
		invoices = ensure_account(OPENING_INVOICES, f"{self.source} Income", "Income", "Income Account")
		bills = ensure_account(OPENING_BILLS, f"{self.source} Expense", "Expense", "Expense Account")
		return temporary, getattr(invoices, "name", invoices), getattr(bills, "name", bills)

	@staticmethod
	def _ensure_temporary_opening():
		existing = frappe.db.get_value("Books Account", {"account_type": "Temporary", "is_group": 0}, "name")
		if existing:
			return existing
		return _create_account(
			TEMPORARY_OPENING, _ensure_group("Temporary Accounts", "Asset", []), "Asset", "Temporary", False
		).name

	def _opening_item(self, income, expense):
		if not frappe.db.exists("Books Item", OPENING_ITEM):
			frappe.get_doc(
				{
					"doctype": "Books Item",
					"item_code": OPENING_ITEM,
					"item_name": OPENING_ITEM,
					"item_type": "Service",
					"is_stock_item": 0,
					"description": "Open balance brought over from a previous accounting system.",
					"item_defaults": [
						{"company": self.company, "income_account": income, "expense_account": expense}
					],
				}
			).insert(ignore_permissions=True)
		return OPENING_ITEM

	def load_open_documents(self):
		self.open_totals = {SALES: Decimal(0), PURCHASE: Decimal(0)}
		if not self.data.open_documents:
			return
		_temporary, income, expense = self._opening_accounts()
		item = self._opening_item(income, expense)
		for doc in self.data.open_documents:
			if self.linked(doc.external_id):
				self.skipped["open_documents"] += 1
				self.open_totals[doc.kind] += doc.open_amount
				continue
			if self._guard(
				f"{'Invoice' if doc.kind == SALES else 'Bill'} {doc.number or doc.external_id}",
				self._make_open_document,
				doc,
				item,
				income,
				expense,
			):
				self.open_totals[doc.kind] += doc.open_amount

	def _make_open_document(self, doc, item, income, expense):
		kind = CUSTOMER if doc.kind == SALES else SUPPLIER
		party = self.party(doc.party_external_id, kind)
		if not party:
			raise frappe.ValidationError(f"its {kind} {doc.party_external_id} was not imported")
		doctype = "Books Sales Invoice" if doc.kind == SALES else "Books Purchase Invoice"
		memo = f"Opening balance of {doc.number or 'document'} from {self.source}"
		if doc.total is not None and doc.total != doc.open_amount:
			memo += f" (original total {doc.total}, open {doc.open_amount})"
		if doc.due_date:
			memo += f", due {doc.due_date}"
		if doc.memo:
			memo += f". {doc.memo}"
		row = {
			"item_code": item,
			"item_name": OPENING_ITEM,
			"description": memo,
			"qty": 1,
			"price_list_rate": flt(doc.open_amount),
			"rate": flt(doc.open_amount),
			"is_manual_rate": 1,
		}
		row["income_account" if doc.kind == SALES else "expense_account"] = (
			income if doc.kind == SALES else expense
		)
		invoice = frappe.get_doc(
			{
				"doctype": doctype,
				"customer" if doc.kind == SALES else "supplier": party[1],
				"posting_date": doc.posting_date,
				"terms": memo,
				"items": [row],
			}
		)
		invoice.flags.ignore_permissions = True
		invoice.insert()
		invoice.submit()
		self.link(
			doc.external_id, doctype, invoice.name, "Open " + ("Invoice" if doc.kind == SALES else "Bill")
		)
		self.made["open_invoices" if doc.kind == SALES else "open_bills"] += 1
		return invoice.name

	def load_opening_balances(self):
		if not self.data.balances:
			return
		key = f"{self.source}:opening:{self.migration.cutover_date}"
		if self.linked(key):
			self.skipped["opening_balance_entry"] += 1
			return
		self._guard("Opening balance entry", self._make_opening_entry, key)

	def _make_opening_entry(self, key):
		temporary, income, expense = self._opening_accounts()
		rows, ar, ap = [], Decimal(0), Decimal(0)
		for balance in self.data.balances:
			account = self.ledger(balance.account_external_id)
			if not account:
				self.warnings.append(
					f"Trial balance line {balance.account_external_id} has no imported account; posted to {temporary}."
				)
				account = temporary
			account_type = frappe.db.get_value("Books Account", account, "account_type")
			if account_type == "Receivable":
				ar += balance.amount
				continue
			if account_type == "Payable":
				ap += -balance.amount
				continue
			rows.append(self._je_row(account, balance.amount))
		# Open documents already posted receivables and payables against the clearing accounts.
		open_ar, open_ap = self.open_totals[SALES], self.open_totals[PURCHASE]
		if open_ar:
			rows.append(self._je_row(income, open_ar))
		if open_ap:
			rows.append(self._je_row(expense, -open_ap))
		for label, trial, opened in (("Receivables", ar, open_ar), ("Payables", ap, open_ap)):
			if trial != opened:
				self.warnings.append(
					f"{label}: trial balance {trial} vs open documents {opened}; the difference {trial - opened} is in {temporary} for review."
				)
		difference = sum(Decimal(str(r["debit"])) - Decimal(str(r["credit"])) for r in rows)
		if difference:
			rows.append(self._je_row(temporary, -difference))
		rows = [r for r in rows if r["debit"] or r["credit"]]
		if not rows:
			return
		entry = frappe.get_doc(
			{
				"doctype": "Books Journal Entry",
				"voucher_type": "Opening Entry" if "Opening Entry" in _voucher_types() else "Journal Entry",
				"posting_date": self.migration.cutover_date - timedelta(days=1),
				"user_remark": f"Opening balances from {self.source} as of {self.migration.cutover_date - timedelta(days=1)}",
				"accounts": rows,
			}
		)
		entry.flags.ignore_permissions = True
		entry.insert()
		entry.submit()
		self.link(key, "Books Journal Entry", entry.name, "Opening Entry")
		self.made["opening_balance_entry"] += 1

	@staticmethod
	def _je_row(account, amount: Decimal, party=None):
		row = {
			"account": account,
			"debit": flt(amount) if amount > 0 else 0,
			"credit": flt(-amount) if amount < 0 else 0,
		}
		row["debit_in_account_currency"], row["credit_in_account_currency"] = row["debit"], row["credit"]
		if party:
			row["party_type"], row["party"] = party
		return row

	# --- full history --------------------------------------------------------------------------
	def load_journals(self):
		for journal in sorted(self.data.journals, key=lambda j: (j.posting_date, j.external_id)):
			if self.linked(journal.external_id):
				self.skipped["journals"] += 1
				continue
			self._guard(f"Transaction {journal.number or journal.external_id}", self._make_journal, journal)

	def _make_journal(self, journal):
		rows = []
		for line in journal.lines:
			account = self.ledger(line.account_external_id)
			if not account:
				raise frappe.ValidationError(f"account {line.account_external_id} was not imported")
			account_type = frappe.db.get_value("Books Account", account, "account_type")
			party = None
			if account_type in ("Receivable", "Payable"):
				party = self.party(
					line.party_external_id, CUSTOMER if account_type == "Receivable" else SUPPLIER
				)
			rows.append(self._je_row(account, Decimal(line.debit) - Decimal(line.credit), party))
		entry = frappe.get_doc(
			{
				"doctype": "Books Journal Entry",
				"voucher_type": "Journal Entry",
				"posting_date": journal.posting_date,
				"cheque_no": journal.number or None,
				"cheque_date": journal.posting_date if journal.number else None,
				"user_remark": f"{journal.source_type or 'Transaction'} {journal.number} from {self.source}. {journal.memo}".strip()[
					:1000
				],
				"accounts": rows,
			}
		)
		entry.flags.ignore_permissions = True
		entry.insert()
		entry.submit()
		self.link(journal.external_id, "Books Journal Entry", entry.name, "Transaction")
		self.made["journals"] += 1


def _voucher_types() -> list[str]:
	field = frappe.get_meta("Books Journal Entry").get_field("voucher_type")
	return (field.options or "").split("\n")


def load(migration, dataset: Dataset, mode: str, dry_run: bool = False) -> dict:
	loader = Loader(migration, dataset)
	if dry_run:
		frappe.db.savepoint("migration_dry_run")
		try:
			result = loader.run(mode)
		finally:
			frappe.db.rollback(save_point="migration_dry_run")
		result["dry_run"] = True
		return result
	return loader.run(mode)
