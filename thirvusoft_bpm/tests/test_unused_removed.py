"""CLN-01, CLN-02: unused doctypes and the reports on the old Fees are gone; Education's guardian list still works."""

import frappe
from frappe.tests import IntegrationTestCase as FrappeTestCase

from thirvusoft_bpm.patches.v15_1 import remove_fees_receivable_report as fees_patch
from thirvusoft_bpm.patches.v15_1 import remove_unused_doctypes_and_report as patch


class TestUnusedRemoved(FrappeTestCase):
	def add_guardian(self, name):
		return frappe.get_doc({"doctype": "Guardian", "guardian_name": name}).insert().name

	def add_student(self, first_name, *guardians):
		student = frappe.get_doc(
			{
				"doctype": "Student",
				"first_name": first_name,
				"student_email_id": f"{frappe.scrub(first_name)}@example.com",
				"guardians": [{"guardian": guardian, "relation": "Father"} for guardian in guardians],
			}
		).insert()
		return student.reload()  # Education wrote the customer to it

	def children(self, guardian):
		return sorted(row.student for row in frappe.get_doc("Guardian", guardian).students)

	def test_removed(self):
		patch.execute()  # a second run changes nothing
		for doctype in patch.DOCTYPES:
			self.assertFalse(frappe.db.exists("DocType", doctype), doctype)
		self.assertFalse(frappe.db.exists("Report", patch.REPORT))
		self.assertFalse(frappe.get_meta("Guardian").has_field("ts_students"))
		self.assertTrue(frappe.get_meta("Guardian").has_field("students"))

	def test_guardian_lists_the_children(self):
		father, uncle = self.add_guardian("Cln Father"), self.add_guardian("Cln Uncle")
		first = self.add_student("Cln First", father)
		second = self.add_student("Cln Second", father, uncle)
		self.assertEqual(self.children(father), sorted([first.name, second.name]))
		self.assertEqual(self.children(uncle), [second.name])

		# A guardian taken off a child leaves the list; the copy kept such rows
		second.guardians = [row for row in second.guardians if row.guardian != uncle]
		second.save()
		self.assertEqual(self.children(uncle), [])
		self.assertEqual(self.children(father), sorted([first.name, second.name]))

	def test_saving_a_student_leaves_the_guardian_alone(self):
		father = self.add_guardian("Cln Quiet Father")
		frappe.db.set_value("Guardian", father, "modified", "2020-01-01 00:00:00", update_modified=False)
		student = self.add_student("Cln Quiet Child", father)
		student.save()
		self.assertEqual(
			str(frappe.db.get_value("Guardian", father, "modified")), "2020-01-01 00:00:00"
		)

	def test_fees_receivable_report_goes_with_what_uses_it(self):
		self.assertFalse(frappe.db.exists("Report", fees_patch.REPORT))

		def add_card(name, report):
			card = {"doctype": "Number Card", "label": name, "type": "Report", "report_name": report}
			card.update({"function": "Count", "report_field": "x", "filters_json": "{}"})
			return frappe.get_doc(card).insert(ignore_links=True).name

		def add_saved_report(name, base):
			report = {"doctype": "Report", "report_name": name, "reference_report": base, "ref_doctype": "Fees"}
			report.update({"report_type": "Custom Report", "is_standard": "No", "json": "{}"})
			return frappe.get_doc(report).insert(ignore_links=True).name

		card, other_card = add_card(fees_patch.CARD, fees_patch.REPORT), add_card("Cln Card", "General Ledger")
		saved = add_saved_report(fees_patch.SAVED_REPORT, fees_patch.REPORT)
		dashboard = frappe.get_doc({"doctype": "Dashboard", "dashboard_name": "Cln Dashboard"})
		dashboard.update({"cards": [{"card": other_card}, {"card": card}]})
		dashboard.insert(ignore_mandatory=True)

		fees_patch.execute()
		self.assertFalse(frappe.db.exists("Number Card", card))
		self.assertFalse(frappe.db.exists("Report", saved))
		self.assertEqual([row.card for row in dashboard.reload().cards], [other_card])

		# The same names used for something else are left alone
		card = add_card(fees_patch.CARD, "General Ledger")
		saved = add_saved_report(fees_patch.SAVED_REPORT, "General Ledger")
		fees_patch.execute()
		self.assertTrue(frappe.db.exists("Number Card", card))
		self.assertTrue(frappe.db.exists("Report", saved))
