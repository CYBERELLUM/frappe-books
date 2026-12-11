"""The "Migrate from" importers: parsers on their own, then a full IIF migration into a company."""

import datetime
from decimal import Decimal
from unittest import TestCase

import frappe
from frappe.tests import IntegrationTestCase

from frappe_books.migration import loader
from frappe_books.migration.model import CUSTOMER, SUPPLIER
from frappe_books.migration.parse import money
from frappe_books.migration.sources import csv_files, iif
from frappe_books.migration.typemap import books_account_type
from frappe_books.tests.accounting import root_group

IIF = "\n".join(
	[
		"!ACCNT\tNAME\tACCNTTYPE\tACCNUM",
		"ACCNT\tMigTest Checking\tBANK\t1010",
		"ACCNT\tMigTest Receivable\tAR\t1210",
		"ACCNT\tMigTest Payable\tAP\t2010",
		"ACCNT\tMigTest Equity\tEQUITY\t3010",
		"ACCNT\tMigTest Sales\tINC\t4010",
		"ACCNT\tMigTest Utilities\tEXP\t6010",
		"ACCNT\tMigTest Utilities:Electric\tEXP\t6011",
		"!CUST\tNAME\tEMAIL",
		"CUST\tMigTest Acme\tap@acme.example",
		"!VEND\tNAME",
		"VEND\tMigTest Power",
		"!INVITEM\tNAME\tINVITEMTYPE\tPRICE\tACCNT",
		"INVITEM\tMigTest Consulting\tSERV\t150\tMigTest Sales",
		"!TRNS\tTRNSID\tTRNSTYPE\tDATE\tACCNT\tNAME\tAMOUNT\tDOCNUM\tMEMO\tPAID",
		"!SPL\tSPLID\tTRNSTYPE\tDATE\tACCNT\tNAME\tAMOUNT\tDOCNUM\tMEMO",
		"!ENDTRNS",
		"TRNS\t1\tINVOICE\t11/15/2026\tMigTest Receivable\tMigTest Acme\t300\tM-1001\tNov work\tN",
		"SPL\t2\tINVOICE\t11/15/2026\tMigTest Sales\tMigTest Acme\t-300\tM-1001\t",
		"ENDTRNS",
		"TRNS\t3\tBILL\t11/20/2026\tMigTest Payable\tMigTest Power\t-80\tB-77\tPower\tN",
		"SPL\t4\tBILL\t11/20/2026\tMigTest Utilities:Electric\tMigTest Power\t80\tB-77\t",
		"ENDTRNS",
	]
)


class TestParsers(TestCase):
	def test_money_reads_accounting_formats(self):
		self.assertEqual(money("(1,234.50)"), Decimal("-1234.50"))
		self.assertEqual(money("-$20"), Decimal("-20"))
		self.assertEqual(money("15.00 CR"), Decimal("-15.00"))
		self.assertEqual(money(""), Decimal(0))

	def test_types_map_deterministically(self):
		self.assertEqual(books_account_type("AccountsReceivable")[:2], ("Asset", "Receivable"))
		self.assertEqual(books_account_type("CURRLIAB")[:2], ("Liability", None))
		self.assertEqual(books_account_type("DIRECTCOSTS")[:2], ("Expense", "Cost of Goods Sold"))
		self.assertEqual(books_account_type("", "4100"), ("Income", None, False))

	def test_iif_reads_lists_transactions_and_open_documents(self):
		data = iif.read(IIF)
		self.assertEqual(data.counts()["accounts"], 7)
		self.assertEqual(data.counts()["journals"], 2)
		self.assertEqual(data.counts()["open_invoices"], 1)
		self.assertEqual(data.counts()["open_bills"], 1)
		self.assertTrue(next(a for a in data.accounts if a.name == "MigTest Utilities").is_group)
		self.assertEqual(data.warnings, [])

	def test_csv_recognizes_common_exports(self):
		wave = (
			b"Transaction ID,Transaction Date,Account Name,Transaction Description,"
			b"Debit Amount (Two Column Approach),Credit Amount (Two Column Approach)\n"
			b"T1,2026-11-02,Checking,Deposit,100,\nT1,2026-11-02,Sales,Deposit,,100\n"
		)
		self.assertEqual(csv_files.read(wave, "wave.csv").counts()["journals"], 1)
		sage = b"N/C,Name,Debit,Credit\n1200,Bank Current Account,5000.00,\n3000,Capital,,5000.00\n"
		self.assertEqual(csv_files.read(sage, "TB.csv").counts()["balances"], 2)
		qbo_open = b"Open Invoices\nDate,Transaction Type,Num,Customer,Due Date,Amount,Open Balance\n11/01/2026,Invoice,1002,Acme,12/01/2026,500,250\n"
		data = csv_files.read(qbo_open, "open invoices.csv")
		self.assertEqual(data.open_documents[0].open_amount, Decimal("250"))
		vendors = csv_files.read(b"Vendor,Email\nPower Co,p@p.example\n", "vendors.csv")
		self.assertEqual(vendors.parties[0].kind, SUPPLIER)
		customers = csv_files.read(b"Name,Email\nAcme,a@a.example\n", "customers.csv")
		self.assertEqual(customers.parties[0].kind, CUSTOMER)

	def test_unbalanced_csv_transaction_is_skipped_and_reported(self):
		bad = (
			b"Transaction ID,Date,Account,Debit,Credit\nX,2026-11-02,Checking,100,\nX,2026-11-02,Sales,,90\n"
		)
		data = csv_files.read(bad, "journal.csv")
		self.assertEqual(data.journals, [])
		self.assertIn("out of balance", data.warnings[0])


class IntegrationTestMigration(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		# A company made by the setup wizard has a full chart; the test site has only what tests add.
		for root_type in ("Asset", "Liability", "Equity", "Income", "Expense"):
			root_group(root_type)

	def _migration(self, mode):
		return frappe.get_doc(
			{
				"doctype": "Books Migration",
				"source": "QuickBooks Desktop (IIF file)",
				"mode": mode,
				"cutover_date": datetime.date(2026, 12, 1),
			}
		).insert()

	def test_full_history_posts_balanced_entries_once(self):
		migration = self._migration(loader.MODE_HISTORY)
		first = loader.load(migration, iif.read(IIF), loader.MODE_HISTORY)
		self.assertEqual(first["errors"], [])
		self.assertEqual(first["made"].get("journals"), 2)
		self.assertTrue(frappe.db.exists("Books Customer", "MigTest Acme"))
		self.assertTrue(frappe.db.get_value("Books Account", "MigTest Utilities - 6010", "is_group"))
		again = loader.load(migration, iif.read(IIF), loader.MODE_HISTORY)
		self.assertEqual(again["made"].get("journals", 0), 0)
		self.assertEqual(again["already_imported"]["journals"], 2)

	def test_opening_balances_bring_open_documents_and_clear_to_zero(self):
		migration = self._migration(loader.MODE_OPENING)
		data = iif.read(IIF)
		data.balances = [
			loader_balance("ACCNT:migtest checking", "1000"),
			loader_balance("ACCNT:migtest receivable", "300"),
			loader_balance("ACCNT:migtest payable", "-80"),
			loader_balance("ACCNT:migtest equity", "-1220"),
		]
		result = loader.load(migration, data, loader.MODE_OPENING)
		self.assertEqual(result["errors"], [])
		self.assertEqual(result["made"].get("open_invoices"), 1)
		self.assertEqual(result["made"].get("open_bills"), 1)
		self.assertEqual(result["made"].get("opening_balance_entry"), 1)
		clearing = frappe.db.sql(
			"select sum(debit) - sum(credit) from `tabBooks GL Entry` where account in (%s, %s) and is_cancelled = 0",
			(loader.OPENING_INVOICES, loader.OPENING_BILLS),
		)[0][0]
		self.assertEqual(float(clearing or 0), 0.0)

	def test_dry_run_leaves_nothing_behind(self):
		migration = self._migration(loader.MODE_LISTS)
		result = loader.load(
			migration, iif.read(IIF.replace("MigTest", "MigDry")), loader.MODE_LISTS, dry_run=True
		)
		self.assertTrue(result["dry_run"])
		self.assertGreater(result["made"].get("accounts", 0), 0)
		self.assertFalse(frappe.db.exists("Books Customer", "MigDry Acme"))


def loader_balance(account_external_id, amount):
	from frappe_books.migration.model import Balance

	return Balance(account_external_id=account_external_id, amount=Decimal(amount))


class TestOAuthSession(TestCase):
	"""Network failures and throttling are retried, then reported in plain words."""

	def _session(self):
		from unittest import mock

		from frappe_books.migration.sources import oauth

		provider = mock.Mock(label="Xero")
		migration = mock.Mock(token_expires_at=9e12)
		migration.get_password.return_value = "token"
		return oauth.Session(provider, migration), oauth

	def test_connection_errors_are_retried_then_succeed(self):
		from unittest import mock

		import requests

		session, oauth = self._session()
		ok = mock.Mock(status_code=200)
		ok.json.return_value = {"ok": True}
		with (
			mock.patch.object(oauth.requests, "get", side_effect=[requests.ConnectionError(), ok]) as get,
			mock.patch.object(oauth.time, "sleep"),
		):
			self.assertEqual(session.get("https://api.example/x"), {"ok": True})
		self.assertEqual(get.call_count, 2)

	def test_persistent_failure_raises_a_clear_message(self):
		from unittest import mock

		import requests

		session, oauth = self._session()
		with (
			mock.patch.object(oauth.requests, "get", side_effect=requests.Timeout()),
			mock.patch.object(oauth.time, "sleep"),
			mock.patch.object(oauth.frappe, "throw", side_effect=RuntimeError) as throw,
		):
			with self.assertRaises(RuntimeError):
				session.get("https://api.example/x")
		self.assertIn("could not be reached", throw.call_args[0][0])

	def test_sign_in_network_failure_raises_a_clear_message(self):
		from unittest import mock

		import requests

		from frappe_books.migration.sources import oauth

		provider = oauth.Provider()
		provider.label, provider.token_url = "Xero", "https://identity.example/token"
		with (
			mock.patch.object(
				oauth.Provider, "config", return_value={"client_id": "a", "client_secret": "b"}
			),
			mock.patch.object(oauth.requests, "post", side_effect=requests.ConnectionError()),
			mock.patch.object(oauth.frappe, "throw", side_effect=RuntimeError) as throw,
		):
			with self.assertRaises(RuntimeError):
				provider.exchange("code", "https://books.example/cb")
		self.assertIn("could not be reached", throw.call_args[0][0])
