"""The source-neutral records every "Migrate from" source produces and the loader writes to Books.

Each record carries the source's own id, so a rerun skips what an earlier run already made.
"""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

CUSTOMER = "customer"
SUPPLIER = "supplier"
SALES = "sales"
PURCHASE = "purchase"


@dataclass
class Account:
	external_id: str
	name: str
	source_type: str = ""  # the source's own account type, mapped by typemap.books_account_type
	number: str = ""
	parent_external_id: str = ""
	is_group: bool = False
	description: str = ""


@dataclass
class Party:
	external_id: str
	kind: str  # CUSTOMER or SUPPLIER
	name: str
	email: str = ""
	phone: str = ""
	tax_id: str = ""
	currency: str = ""
	address_line1: str = ""
	address_line2: str = ""
	city: str = ""
	state: str = ""
	pincode: str = ""
	country: str = ""


@dataclass
class Item:
	external_id: str
	name: str
	code: str = ""
	is_service: bool = True
	rate: Decimal = Decimal(0)
	description: str = ""
	income_account_external_id: str = ""
	expense_account_external_id: str = ""


@dataclass
class Balance:
	"""An account's closing balance on the day before the cutover date; debit positive."""

	account_external_id: str
	amount: Decimal


@dataclass
class OpenDocument:
	"""An invoice or bill still unpaid at cutover, brought over at its open balance."""

	external_id: str
	kind: str  # SALES or PURCHASE
	party_external_id: str
	posting_date: date
	open_amount: Decimal
	number: str = ""
	due_date: date | None = None
	total: Decimal | None = None
	memo: str = ""


@dataclass
class JournalLine:
	account_external_id: str
	debit: Decimal = Decimal(0)
	credit: Decimal = Decimal(0)
	party_external_id: str = ""
	party_kind: str = ""
	memo: str = ""


@dataclass
class Journal:
	"""One historical transaction, carried over as a balanced journal entry."""

	external_id: str
	posting_date: date
	lines: list[JournalLine]
	number: str = ""
	memo: str = ""
	source_type: str = ""


@dataclass
class Dataset:
	source: str
	accounts: list[Account] = field(default_factory=list)
	parties: list[Party] = field(default_factory=list)
	items: list[Item] = field(default_factory=list)
	balances: list[Balance] = field(default_factory=list)
	open_documents: list[OpenDocument] = field(default_factory=list)
	journals: list[Journal] = field(default_factory=list)
	warnings: list[str] = field(default_factory=list)

	def counts(self) -> dict[str, int]:
		return {
			"accounts": len(self.accounts),
			"customers": sum(p.kind == CUSTOMER for p in self.parties),
			"suppliers": sum(p.kind == SUPPLIER for p in self.parties),
			"items": len(self.items),
			"balances": len(self.balances),
			"open_invoices": sum(d.kind == SALES for d in self.open_documents),
			"open_bills": sum(d.kind == PURCHASE for d in self.open_documents),
			"journals": len(self.journals),
		}
