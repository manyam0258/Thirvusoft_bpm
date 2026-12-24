"""CLN-01: unused doctypes and the old Student Balance report are gone; Education's guardian list still works."""

import frappe
from frappe.tests.utils import FrappeTestCase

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
