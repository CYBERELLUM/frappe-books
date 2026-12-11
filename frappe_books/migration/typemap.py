"""Map each source's account types to a Books root type and account type, deterministically.

Keys are lower-cased with spaces, dashes and underscores removed, so "Accounts Receivable",
"AccountsReceivable", "AR" and "accounts_receivable" all match. An unknown type falls back on
the account's number range (US convention 1xxx assets ... 5xxx+ expenses), then on Expense,
and the run reports each fallback so nothing is guessed silently.
"""

import re

ASSET, LIABILITY, EQUITY, INCOME, EXPENSE = "Asset", "Liability", "Equity", "Income", "Expense"

# normalized source type -> (root_type, Books account_type or None)
TYPES: dict[str, tuple[str, str | None]] = {}


def _add(root, account_type, *names):
	for name in names:
		TYPES[_key(name)] = (root, account_type)


def _key(value: str) -> str:
	return re.sub(r"[\s\-_/&.]+", "", (value or "").lower())


# QuickBooks Online AccountType, QuickBooks Desktop IIF ACCNTTYPE, Xero Type, Zoho account_type,
# FreshBooks, Wave and Sage names.
_add(ASSET, "Bank", "Bank", "BANK", "Checking", "Savings", "Money Market", "Cash and cash equivalents")
_add(ASSET, "Cash", "Cash", "Cash on hand", "Petty Cash", "Undeposited Funds")
_add(ASSET, "Receivable", "Accounts Receivable", "AR", "Receivable", "Accounts Receivable (A/R)", "Debtors")
_add(
	ASSET,
	None,
	"Other Current Asset",
	"OCASSET",
	"CURRENT",
	"Current Asset",
	"Other Asset",
	"OASSET",
	"Prepayment",
	"PREPAYMENT",
	"Other Current Assets",
	"Stock",
	"Input Tax",
	"Asset",
	"Non Current Asset",
	"NONCURRENT",
	"Inventory Asset",
)
_add(ASSET, "Stock", "Inventory", "INVENTORY")
_add(ASSET, "Fixed Asset", "Fixed Asset", "FIXASSET", "FIXED", "Fixed Assets", "Property Plant and Equipment")
_add(ASSET, "Accumulated Depreciation", "Accumulated Depreciation")
_add(LIABILITY, "Payable", "Accounts Payable", "AP", "Payable", "Accounts Payable (A/P)", "Creditors")
_add(
	LIABILITY,
	None,
	"Credit Card",
	"CCARD",
	"Other Current Liability",
	"OCLIAB",
	"CURRLIAB",
	"Current Liability",
)
_add(
	LIABILITY,
	None,
	"Long Term Liability",
	"LTLIAB",
	"TERMLIAB",
	"Non Current Liability",
	"Liability",
	"LIABILITY",
	"Loan",
	"Other Liability",
	"Line of Credit",
	"Payroll Liabilities",
)
_add(LIABILITY, "Tax", "Sales Tax Payable", "Tax Payable", "Output Tax", "Tax", "GST", "VAT")
_add(EQUITY, "Equity", "Equity", "EQUITY", "Owners Equity", "Retained Earnings", "Opening Balance Equity")
_add(
	INCOME,
	"Income Account",
	"Income",
	"INC",
	"REVENUE",
	"Revenue",
	"Sales",
	"SALES",
	"Other Income",
	"EXINC",
	"OTHERINCOME",
)
_add(
	EXPENSE,
	"Cost of Goods Sold",
	"Cost of Goods Sold",
	"COGS",
	"DIRECTCOSTS",
	"Cost of Sales",
	"Direct Costs",
)
_add(
	EXPENSE,
	"Expense Account",
	"Expense",
	"EXP",
	"EXPENSE",
	"Expenses",
	"Other Expense",
	"EXEXP",
	"OVERHEADS",
	"Operating Expense",
	"Other Expenses",
)
_add(EXPENSE, "Depreciation", "Depreciation", "DEPRECIATN")

# QuickBooks Online AccountSubType names worth a closer Books type than their AccountType.
SUBTYPES = {
	_key("UndepositedFunds"): (ASSET, "Cash"),
	_key("CashOnHand"): (ASSET, "Cash"),
	_key("RetainedEarnings"): (EQUITY, "Equity"),
	_key("SalesTaxPayable"): (LIABILITY, "Tax"),
	_key("AccumulatedDepreciation"): (ASSET, "Accumulated Depreciation"),
}

RANGES = [
	(1, ASSET),
	(2, LIABILITY),
	(3, EQUITY),
	(4, INCOME),
	(5, EXPENSE),
	(6, EXPENSE),
	(7, EXPENSE),
	(8, EXPENSE),
	(9, EXPENSE),
]


def books_account_type(source_type: str, number: str = "", subtype: str = "") -> tuple[str, str | None, bool]:
	"""Return (root_type, account_type, matched) for a source account; matched is False on fallback."""
	if subtype and _key(subtype) in SUBTYPES:
		return (*SUBTYPES[_key(subtype)], True)
	if _key(source_type) in TYPES:
		return (*TYPES[_key(source_type)], True)
	digits = re.match(r"\s*(\d)", number or "")
	if digits:
		for first, root in RANGES:
			if int(digits.group(1)) == first:
				return root, None, False
	return EXPENSE, None, False


def normal_debit(root_type: str) -> bool:
	return root_type in (ASSET, EXPENSE)
