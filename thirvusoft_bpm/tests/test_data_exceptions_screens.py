"""RPT-01: the summary report, the number cards and the cards on the pages of other apps.

Run only on an empty test site, never on a site with production data:
    bench --site fkslive-unittest run-tests --app thirvusoft_bpm \
        --module thirvusoft_bpm.tests.test_data_exceptions_screens
"""

import json
from unittest.mock import patch

import frappe
from frappe.desk.desktop import Workspace, get_workspaces
from frappe.desk.doctype.number_card.number_card import get_result
from frappe.tests import IntegrationTestCase as FrappeTestCase
from frappe.utils import add_days, now_datetime

from thirvusoft_bpm.thirvusoft_bpm.data_exceptions import setup
from thirvusoft_bpm.thirvusoft_bpm.doctype.data_exception_settings import data_exception_settings as settings
from thirvusoft_bpm.thirvusoft_bpm.report.data_exceptions_summary import data_exceptions_summary as report

SETTINGS = "Data Exception Settings"
ACCOUNTS = "_exc_accounts@example.com"
ACADEMICS = "_exc_academics@example.com"
NOBODY = "_exc_norole@example.com"
SCHOOL = "_EXC School"
COMPANY = "_EXC Company"
REAL_PAGES = dict(setup.PAGE_CARDS)  # the tests put a page of their own in its place
OUR_CARDS = {
	"Enrollment Exceptions": "Enrollment",
	"Billing Exceptions": "Billing",
	"Payment Exceptions": "Payments",
	"TC Exceptions": "Transfer Certificate",
	"System Exceptions": "System",
}


class ScreenCase(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		for email, role in ((ACCOUNTS, "Accounts User"), (ACADEMICS, "Academics User"), (NOBODY, None)):
			if not frappe.db.exists("User", email):
				frappe.get_doc(
					{
						"doctype": "User",
						"email": email,
						"first_name": email.split("@")[0],
						"send_welcome_email": 0,
						"roles": [{"role": role}] if role else [],
					}
				).insert()

	def setUp(self):
		frappe.db.savepoint("exc_screens")
		setup.sync_checks()
		frappe.db.delete("Data Exception")
		frappe.db.set_value(
			"Data Exception Check",
			{"name": ["is", "set"]},
			{"last_run": now_datetime(), "last_error": "", "enabled": 1},
		)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback(save_point="exc_screens")
		frappe.db.delete("Error Log", {"method": ["like", "Exception cards on the page%"]})
		for page in ("_EXC Page", *setup.PAGE_CARDS):
			frappe.clear_document_cache("Workspace", page)

	def exception(self, code="B1", days_old=0, **values):
		area, severity = frappe.db.get_value("Data Exception Check", code, ["area", "severity"])
		name = f"_EXC-{frappe.generate_hash(length=8)}"
		first_found = add_days(now_datetime(), -days_old)
		frappe.get_doc(
			{
				"doctype": "Data Exception",
				"name": name,
				"row_key": name,
				"exception_check": code,
				"status": "Open",
				"area": area,
				"severity": severity,
				"first_found": first_found,
				"last_found": first_found,
				**values,
			}
		).db_insert()
		return name


class TestSummaryReport(ScreenCase):
	def run_report(self, **filters):
		columns, data, message, _chart, summary = report.execute(filters)
		self.assertEqual({column["fieldname"] for column in columns}, set(data[0]) if data else set())
		return (
			{line["exception_check"]: frappe._dict(line) for line in data},
			message,
			{box["label"]: box["value"] for box in summary},
		)

	def test_counts_of_a_check(self):
		self.exception(days_old=20, amount=100)
		self.exception(days_old=1, amount=50.5)
		self.exception(status="Accepted", amount=1000)
		self.exception(status="Closed", closed_on=add_days(now_datetime(), -2))
		self.exception(status="Closed", closed_on=add_days(now_datetime(), -9))
		lines, message, boxes = self.run_report()
		line = lines["B1"]
		self.assertEqual(
			(line.open, line.new, line.oldest, line.amount, line.accepted, line.closed),
			(2, 1, 20, 150.5, 1, 1),
		)
		self.assertEqual((lines["E1"].open, lines["E1"].oldest), (0, None))
		self.assertEqual(
			boxes, {"Open": 2, "High severity open": 2, "New in 7 days": 1, "Closed in 7 days": 1}
		)
		self.assertFalse(message)

	def test_order_and_only_enabled_checks(self):
		frappe.db.set_value("Data Exception Check", "B2", "enabled", 0)
		self.exception("B2", status="Accepted")
		lines, _message, _boxes = self.run_report()
		self.assertNotIn("B2", lines)
		keys = [
			(report.AREAS.index(x.area), report.SEVERITIES.index(x.severity), code)
			for code, x in lines.items()
		]
		self.assertEqual(keys, sorted(keys))
		self.assertEqual(len(lines), frappe.db.count("Data Exception Check", {"enabled": 1}))

	def test_filters(self):
		self.exception("B1", edu_branch=SCHOOL, company=COMPANY)
		self.exception("B1", company=COMPANY)
		self.exception("E1", edu_branch=SCHOOL)
		self.assertEqual(set(self.run_report(area="Enrollment")[0]), {"A1", "E1", "E2", "E3", "E4", "E6"})
		lines = self.run_report(edu_branch=SCHOOL)[0]
		self.assertEqual((lines["B1"].open, lines["E1"].open), (1, 1))
		lines = self.run_report(company=COMPANY)[0]
		self.assertEqual((lines["B1"].open, lines["E1"].open), (2, 0))

	def test_a_user_sees_the_checks_of_their_roles(self):
		self.exception("B1")
		self.exception("S1")
		everything = self.run_report()[0]
		self.assertIn("S1", everything)
		frappe.set_user(ACCOUNTS)
		lines, _message, boxes = self.run_report()
		self.assertEqual(lines["B1"].open, 1)
		self.assertNotIn("S1", lines)
		self.assertEqual(boxes["Open"], 1)
		self.assertTrue(set(lines) < set(everything))

	def test_message_when_checks_failed_or_are_old(self):
		frappe.db.set_value("Data Exception Check", "B1", "last_error", "_EXC text of the error")
		frappe.db.set_value("Data Exception Check", "E1", "last_run", add_days(now_datetime(), -2))
		frappe.db.set_value("Data Exception Check", "E2", "last_run", None)
		title = frappe.db.get_value("Data Exception Check", "B1", "title")
		total = frappe.db.count("Data Exception Check", {"enabled": 1})
		message = self.run_report()[1]
		self.assertEqual(
			message,
			f"These checks could not run: {title}. See Error Log.<br>"
			f"2 of {total} checks have not run in the last 36 hours: their numbers can be old.",
		)

	def test_roles_of_the_report_and_the_page(self):
		"""Whoever can open the exceptions can open their report and page, and nobody else."""
		roles = {p.role for p in frappe.get_meta("Data Exception").permissions if p.read}
		for doctype, name in (("Report", "Data Exceptions Summary"), ("Workspace", "Exceptions")):
			self.assertEqual({row.role for row in frappe.get_doc(doctype, name).roles}, roles)


class TestCards(ScreenCase):
	def count(self, card):
		doc = frappe.get_doc("Number Card", card)
		return get_result(doc.as_json(), doc.filters_json)

	def test_each_card_counts_the_open_rows_of_its_area(self):
		areas = dict(frappe.get_all("Data Exception Check", fields=["area", "name"], as_list=True))
		for number, area in enumerate(OUR_CARDS.values(), start=1):
			for _i in range(number):
				self.exception(areas[area])
			self.exception(areas[area], status="Accepted")
		self.assertEqual([self.count(card) for card in OUR_CARDS], [1, 2, 3, 4, 5])

	def test_a_card_counts_only_what_the_user_may_see(self):
		self.exception("B1")
		self.exception("S1")
		frappe.set_user(ACCOUNTS)
		self.assertEqual((self.count("Billing Exceptions"), self.count("System Exceptions")), (1, 0))

	def test_page_exceptions(self):
		"""Every block of the page has its row, else it stays empty on the screen."""
		page = frappe.get_doc("Workspace", "Exceptions")
		blocks = json.loads(page.content)
		for kind, rows in (("number_card", page.number_cards), ("shortcut", page.shortcuts)):
			names = [block["data"][f"{kind}_name"] for block in blocks if block["type"] == kind]
			self.assertEqual(names, [row.label for row in rows])
		self.assertEqual({row.number_card_name for row in page.number_cards}, set(OUR_CARDS))

		for user, seen in ((ACCOUNTS, True), (ACADEMICS, True), (NOBODY, False)):
			frappe.set_user(user)
			frappe.local.request_cache.clear()  # the pages are remembered for one request, whoever asks
			pages = [page["name"] for page in get_workspaces()["pages"]]
			self.assertEqual("Exceptions" in pages, seen, user)


class TestPages(ScreenCase):
	PAGE = "_EXC Page"
	CARDS = ("Billing Exceptions", "TC Exceptions")

	def setUp(self):
		super().setUp()
		self.blocks = [
			{"id": "a", "type": "header", "data": {"text": "Shortcuts", "col": 12}},
			{"id": "b", "type": "number_card", "data": {"number_card_name": "_EXC Card", "col": 4}},
		]
		frappe.get_doc(
			{
				"doctype": "Workspace",
				"name": self.PAGE,
				"label": self.PAGE,
				"title": self.PAGE,
				"public": 1,
				"content": json.dumps(self.blocks),
				"modified": "2024-01-01 10:00:00",
				"creation": "2024-01-01 10:00:00",
			}
		).db_insert()
		frappe.get_doc(
			{
				"doctype": "Workspace Number Card",
				"parenttype": "Workspace",
				"parentfield": "number_cards",
				"parent": self.PAGE,
				"idx": 1,
				"number_card_name": "_EXC Card",
				"label": "_EXC Card",
			}
		).db_insert()
		# It must exist: Frappe gives no cards at all for a page with a missing one.
		frappe.get_doc(
			{
				"doctype": "Number Card",
				"name": "_EXC Card",
				"label": "_EXC Card",
				"type": "Document Type",
				"document_type": "User",
				"function": "Count",
			}
		).db_insert()
		patcher = patch.dict(setup.PAGE_CARDS, {self.PAGE: self.CARDS, "_EXC No Page": self.CARDS}, clear=True)
		patcher.start()
		self.addCleanup(patcher.stop)

	def update(self, show=1):
		frappe.db.set_single_value(SETTINGS, "show_cards", show)
		setup.update_pages()

	def page(self):
		"""(names of the cards in the content, names of the cards in the rows, all blocks)"""
		blocks = json.loads(frappe.db.get_value("Workspace", self.PAGE, "content"))
		rows = frappe.get_all(
			"Workspace Number Card",
			filters={"parent": self.PAGE, "parenttype": "Workspace", "parentfield": "number_cards"},
			fields=["number_card_name", "label", "idx"],
			order_by="idx",
		)
		self.assertEqual([row.idx for row in rows], list(range(1, len(rows) + 1)))
		self.assertTrue(all(row.label == row.number_card_name for row in rows))
		cards = [b["data"]["number_card_name"] for b in blocks if b["type"] == "number_card"]
		return cards, [row.number_card_name for row in rows], blocks

	def test_added_once_on_top_without_touching_modified(self):
		self.update()
		cards, rows, blocks = self.page()
		self.assertEqual(cards, [*self.CARDS, "_EXC Card"])
		self.assertEqual(rows, ["_EXC Card", *self.CARDS])
		self.assertEqual(blocks[2:], self.blocks)
		self.assertEqual(len({block["id"] for block in blocks}), len(blocks))
		content = frappe.db.get_value("Workspace", self.PAGE, "content")

		self.update()
		self.assertEqual(frappe.db.get_value("Workspace", self.PAGE, "content"), content)
		self.assertEqual(self.page()[1], rows)
		self.assertEqual(
			str(frappe.db.get_value("Workspace", self.PAGE, "modified")), "2024-01-01 10:00:00"
		)

	def test_a_card_that_staff_moved_stays_there(self):
		self.update()
		blocks = self.page()[2]
		moved = [*blocks[1:], blocks[0]]
		frappe.db.set_value("Workspace", self.PAGE, "content", json.dumps(moved))
		self.update()
		self.assertEqual(self.page()[2], moved)

	def test_a_new_version_of_the_page_gets_the_cards_again(self):
		self.update()
		frappe.db.set_value("Workspace", self.PAGE, "content", json.dumps(self.blocks))
		frappe.db.delete("Workspace Number Card", {"parent": self.PAGE, "number_card_name": ["in", self.CARDS]})
		setup.after_migrate()
		self.assertEqual(self.page()[0], [*self.CARDS, "_EXC Card"])

	def test_a_card_that_staff_renamed_is_not_added_twice(self):
		self.update()
		blocks = self.page()[2]
		blocks[0]["data"]["number_card_name"] = "_EXC New Label"
		frappe.db.set_value("Workspace", self.PAGE, "content", json.dumps(blocks))
		row = {"parent": self.PAGE, "number_card_name": self.CARDS[0]}
		frappe.db.set_value("Workspace Number Card", row, "label", "_EXC New Label")
		content = lambda: json.loads(frappe.db.get_value("Workspace", self.PAGE, "content"))  # noqa: E731
		self.update()
		self.assertEqual(content(), blocks)
		self.update(show=0)
		self.assertEqual(content(), self.blocks)

	def test_switched_off_removes_only_our_cards(self):
		self.update()
		self.update(show=0)
		self.assertEqual(self.page(), (["_EXC Card"], ["_EXC Card"], self.blocks))
		self.update(show=0)
		self.assertEqual(self.page()[2], self.blocks)

	def test_saving_the_settings_updates_the_pages(self):
		frappe.db.set_single_value(SETTINGS, "show_cards", 0)
		doc = frappe.get_single(SETTINGS)
		doc.show_cards = 1
		doc.save()
		self.assertEqual(self.page()[0], [*self.CARDS, "_EXC Card"])
		with patch.object(settings, "update_pages") as update_pages:
			doc.save()  # nothing changed for the pages
		update_pages.assert_not_called()
		doc.show_cards = 0
		doc.save()
		self.assertEqual(self.page()[0], ["_EXC Card"])

	def test_the_user_gets_the_cards_of_the_page(self):
		self.update()
		for user, cards in ((ACCOUNTS, {*self.CARDS}), (NOBODY, set())):
			frappe.set_user(user)
			page = Workspace({"name": self.PAGE, "title": self.PAGE, "public": 1}, True)
			self.assertEqual({card.label for card in page.get_number_cards()} & {*self.CARDS}, cards, user)

	def test_a_broken_page_is_logged_and_does_not_stop_the_others(self):
		frappe.db.set_value("Workspace", self.PAGE, "content", "not json")
		with patch.dict(setup.PAGE_CARDS, {self.PAGE: self.CARDS, "Exceptions": ("TC Exceptions",)}):
			self.update()
		self.assertEqual(frappe.db.get_value("Workspace", self.PAGE, "content"), "not json")
		title = f"Exception cards on the page {self.PAGE} failed"
		self.assertEqual(frappe.db.count("Error Log", {"method": title}), 1)

	def test_pages_of_the_apps(self):
		"""The real list names pages and cards that exist."""
		for page, cards in REAL_PAGES.items():
			self.assertTrue(frappe.db.exists("Workspace", page), page)
			for card in cards:
				self.assertTrue(frappe.db.exists("Number Card", card), card)
