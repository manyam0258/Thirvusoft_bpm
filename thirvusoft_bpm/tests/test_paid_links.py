"""BILL-04 and BILL-22: a bill that is paid is not paid a second time, a Full Year payment is recognised however
accounts book it, and the exception after Installment I.

Run only on an empty test site, never on a site with production data:
    bench --site fkslive-unittest run-tests --app thirvusoft_bpm --module thirvusoft_bpm.tests.test_paid_links
"""

from unittest.mock import patch

import frappe
from frappe.custom.doctype.property_setter.property_setter import make_property_setter
from frappe.utils import add_days, add_months, flt, getdate, nowdate

from thirvusoft_bpm.tests.fee_test_case import COMPANY
from thirvusoft_bpm.tests.test_full_year_order import ASKED, DISCOUNT, FullYearTestCase
from thirvusoft_bpm.thirvusoft_bpm.bill_runs import run as actions
from thirvusoft_bpm.thirvusoft_bpm.bill_runs.checks import ROW
from thirvusoft_bpm.thirvusoft_bpm.custom.py import full_year
from thirvusoft_bpm.thirvusoft_bpm.custom.py.payment_request import make_payment_request_for
from thirvusoft_bpm.thirvusoft_bpm.custom.py.razorpay_checkout import check_expiry_date
from thirvusoft_bpm.thirvusoft_bpm.fee_print_formats import create_order_formats

EXCEPTION = "custom_allow_after_installment"


class PaidTestCase(FullYearTestCase):
	def make_free_receipt(self, amount, discount=0, submit=True, student=None):
		"""As accounts do it: the money of the family without any bill in the receipt."""
		doc = frappe.get_doc(
			{
				"doctype": "Payment Entry",
				"payment_type": "Receive",
				"company": COMPANY,
				"party_type": "Customer",
				"party": (student or self.devi).customer,
				"paid_from": self.advances,
				"paid_to": self.cash,
				"paid_amount": amount,
				"received_amount": amount,
				"reference_no": "BILL04",
				"reference_date": nowdate(),
			}
		)
		if discount:
			cost_center = frappe.db.get_value("Company", COMPANY, "cost_center")
			doc.append(
				"deductions", {"account": self.discounts, "cost_center": cost_center, "amount": discount}
			)
		doc.insert()
		if submit:
			doc.submit()
		return doc

	def match(self, receipt, invoice, amount):
		"""Payment Reconciliation, as accounts use it for Installment I."""
		tool = frappe.get_doc("Payment Reconciliation")
		tool.update(
			{
				"company": COMPANY,
				"party_type": "Customer",
				"party": invoice.customer,
				"receivable_payable_account": invoice.debit_to,
				"default_advance_account": receipt.paid_from,
			}
		)
		tool.get_unreconciled_entries()
		payments = [row.as_dict() for row in tool.payments if row.reference_name == receipt.name]
		invoices = [row.as_dict() for row in tool.invoices if row.invoice_number == invoice.name]
		tool.allocate_entries({"payments": payments, "invoices": invoices})
		tool.reconcile()
		invoice.reload()
		self.assertEqual(flt(invoice.outstanding_amount), 1000 - amount)

	def order_value(self, order, field):
		return frappe.db.get_value("Sales Order", order.name, field)


class TestPaidInvoice(PaidTestCase):
	def test_paid_at_the_office(self):
		invoice = self.make_installment("Installment II")
		request = self.request(invoice)
		self.pay_invoice(invoice, 400)
		self.assertIsNone(full_year.get_refusal(request.name))
		invoice.reload()
		self.pay_invoice(invoice, 600)
		self.assertIn("paid already", full_year.get_refusal(request.name))

	def test_the_payment_page_says_it(self):
		invoice = self.make_installment("Installment II")
		link = self.pay_online(self.request(invoice), status="Queued")
		self.assertIs(check_expiry_date(link.name), True)
		self.pay_invoice(invoice, 1000)
		self.assertEqual(check_expiry_date(link.name), ["This invoice is paid already.", "Closed"])

	def test_an_advance_matched_later_counts(self):
		"""The receipt is older than the link, and accounts match it afterwards."""
		invoice = self.make_installment("Installment II")
		receipt = self.make_free_receipt(1000)
		request = self.request(invoice)
		self.match(receipt, invoice, 1000)
		self.assertIn("paid already", full_year.get_refusal(request.name))

	def test_second_link_of_the_same_invoice(self):
		invoice = self.make_installment("Installment II")
		first, second = self.request(invoice), self.request(invoice)
		self.pay_online(first)  # no receipt yet
		self.assertIn("paid online", full_year.get_refusal(second.name))
		payment = frappe.get_all("Integration Request", {"reference_docname": first.name}, pluck="name")[0]
		frappe.db.set_value(
			"Integration Request", payment, "modified", add_days(nowdate(), -3), update_modified=False
		)
		# A link that staff made after that payment is a new demand.
		self.assertIsNone(full_year.get_refusal(second.name))

	def test_link_for_previous_dues_only(self):
		"""An advance covers the invoice, and the family still owes something from last year."""
		self.receive(1000)
		self.book(self.dues, debit=250)
		invoice = self.make_installment("Installment II")
		self.assertEqual((flt(invoice.outstanding_amount), flt(invoice.custom_net_payable)), (0, 250))
		request = self.request(invoice)
		self.assertIsNone(full_year.get_refusal(request.name))
		self.book(self.dues, credit=250)
		self.assertIn("paid already", full_year.get_refusal(request.name))

	def test_dues_that_stay_open_do_not_keep_the_link_open(self):
		self.book(self.dues, debit=250)
		invoice = self.make_installment("Installment II")
		request = self.request(invoice)  # 1250
		self.pay_invoice(invoice, 1000)
		self.assertIn("paid already", full_year.get_refusal(request.name))

	def test_cancelled_invoice(self):
		invoice = self.make_installment("Installment II")
		request = self.request(invoice)
		frappe.db.set_value("Sales Invoice", invoice.name, "docstatus", 2)
		self.assertIn("no longer valid", full_year.get_refusal(request.name))

	def test_format_of_a_single_request(self):
		def get_format(bill):
			return make_payment_request_for(
				dt=bill.doctype, dn=bill.name, party_type="Customer", return_doc=1
			).print_format

		for name in ("TermFee", "FY-FEE-PD", "TM-FEE-DISC-PD"):
			values = {
				"doc_type": "Sales Invoice",
				"standard": "No",
				"print_format_type": "Jinja",
				"html": "x",
			}
			frappe.delete_doc("Print Format", name, force=True, ignore_missing=True)
			frappe.get_doc({"doctype": "Print Format", "name": name, "custom_format": 1, **values}).insert()
		term = self.make_installment("Installment II")
		offer = self.make_draft(schedule=self.make_full_year_schedule())
		offer.submit()
		self.assertEqual((get_format(term), get_format(offer)), ("TermFee", "FY-FEE-PD"))
		exists = frappe.db.exists

		def with_concession(doctype, *args, **kwargs):
			return "x" if doctype == "Discount" else exists(doctype, *args, **kwargs)

		with patch.object(frappe.db, "exists", with_concession):
			self.assertEqual(get_format(term), "TM-FEE-DISC-PD")
			# A format that the site does not have: the request takes the default one, as before.
			self.assertNotEqual(get_format(offer), "DISC-FEE-PD-FY")


class TestListOfPrintFormats(PaidTestCase):
	"""Production limits the print formats of a request to a list. Without the order formats every mail failed."""

	def tearDown(self):
		super().tearDown()
		frappe.clear_cache(doctype="Payment Request")

	def set_list(self, value):
		make_property_setter("Payment Request", "print_format", "options", value, "Text")
		frappe.clear_cache(doctype="Payment Request")

	def get_list(self):
		return frappe.get_meta("Payment Request").get_field("print_format").options

	def test_order_formats_are_added(self):
		order = self.make_offer()
		self.set_list("TermFee\nFY-FEE-PD\n")
		self.assertRaisesRegex(frappe.ValidationError, "Full Year Order", self.request, order)
		create_order_formats()
		create_order_formats()
		self.assertEqual(
			self.get_list(), "TermFee\nFY-FEE-PD\nFull Year Order\nFull Year Order (Concession)\n"
		)
		self.assertEqual(self.request(order).print_format, "Full Year Order")
		self.assertEqual(frappe.new_doc("Payment Request").print_format, "TermFee")

	def test_default_of_the_list_is_only_for_invoices(self):
		"""ERPNext v16 stops at a format of another document."""
		order = self.make_offer()
		frappe.db.set_value("Sales Order", order.name, "custom_installment_type", None)
		self.set_list("TermFee\n")
		self.assertFalse(self.request(order).print_format)


class TestFullYearReceipt(PaidTestCase):
	def test_receipt_without_the_order(self):
		"""OQ-65: accounts take the order out and match the money with Installment I."""
		order, first = self.make_offer(), self.make_installment()
		offer, term = self.request(order), self.request(first)
		receipt = self.make_free_receipt(ASKED, DISCOUNT)
		self.assertEqual(getdate(self.order_value(order, "custom_paid_on")), getdate(nowdate()))
		self.assertIn("Full Year fee is paid", full_year.get_refusal(offer.name))
		self.assertTrue(full_year.get_refusal(term.name))
		self.match(receipt, first, 1000)
		full_year.close_orders()
		self.assertNotEqual(self.order_value(order, "status"), "Closed")
		for installment in ("Installment II", "Installment III"):
			self.assertEqual(flt(self.make_installment(installment).outstanding_amount), 0)
		full_year.close_orders()
		self.assertNotEqual(self.order_value(order, "status"), "Closed")
		self.assertTrue(self.order_value(order, "custom_paid_on"))

	def test_order_taken_out_of_the_draft(self):
		"""The draft of an online payment has the order in it, and accounts delete that row."""
		order = self.make_offer()
		receipt = self.make_receipt(order, ASKED, submit=False)
		receipt.set("references", [])
		receipt.save()
		receipt.submit()
		self.assertEqual(full_year.get_given_discount(receipt), DISCOUNT)
		self.assertTrue(self.order_value(order, "custom_paid_on"))

	def test_discount_is_filled_in_for_the_exact_amount(self):
		order = self.make_offer()
		self.assertFalse(self.make_free_receipt(ASKED - 100, submit=False).deductions)
		self.assertFalse(self.make_free_receipt(ASKED + 100, submit=False).deductions)
		receipt = self.make_free_receipt(ASKED)
		self.assertEqual([flt(row.amount) for row in receipt.deductions], [DISCOUNT])
		self.assertTrue(self.order_value(order, "custom_paid_on"))
		receipt.cancel()
		self.assertFalse(self.order_value(order, "custom_paid_on"))

	def test_a_part_or_another_family_is_not_the_full_year(self):
		order = self.make_offer()
		self.make_free_receipt(1000)
		self.make_free_receipt(ASKED, student=self.esha)
		self.assertFalse(self.order_value(order, "custom_paid_on"))
		self.make_free_receipt(ASKED - 1000)
		self.assertTrue(self.order_value(order, "custom_paid_on"))

	def test_waiting_draft_keeps_the_order_open(self):
		order = self.make_offer()
		self.request(order, expiry_date=add_months(nowdate(), -2))
		receipt = self.make_free_receipt(ASKED, submit=False)
		full_year.close_orders()
		self.assertNotEqual(self.order_value(order, "status"), "Closed")
		receipt.delete()
		full_year.close_orders()
		self.assertEqual(self.order_value(order, "status"), "Closed")


class TestExceptionAfterInstallment(PaidTestCase):
	def pay_first(self):
		order, first = self.make_offer(), self.make_installment()
		link = self.request(order)
		self.pay_invoice(first, 1000)
		return order, link

	def test_rule(self):
		order, link = self.pay_first()
		self.assertIn("Installment I is paid", full_year.get_refusal(link.name))
		with self.assertRaisesRegex(frappe.ValidationError, "Full Year After Installment I"):
			self.request(order)
		self.assertFalse(self.make_receipt(order, ASKED - 1000, submit=False).deductions)
		cost_center = frappe.db.get_value("Company", COMPANY, "cost_center")
		row = {"account": self.discounts, "cost_center": cost_center, "amount": DISCOUNT}
		with self.assertRaisesRegex(frappe.ValidationError, "Full Year After Installment I"):
			self.make_receipt(order, ASKED - 1000, deductions=[row])

	def test_rest_without_discount_is_no_full_year(self):
		order, _link = self.pay_first()
		self.make_free_receipt(ASKED - 1000)
		self.assertFalse(self.order_value(order, "custom_paid_on"))

	def test_exception_in_the_order(self):
		order, link = self.pay_first()
		order.reload()
		order.set(EXCEPTION, 1)  # allowed on a submitted order
		order.save()
		self.assertIsNone(full_year.get_refusal(link.name))
		full_year.close_orders()
		self.assertNotEqual(self.order_value(order, "status"), "Closed")
		self.assertEqual(flt(self.request(order).grand_total), ASKED - 1000)
		receipt = self.make_receipt(order, ASKED - 1000)
		self.assertEqual(full_year.get_given_discount(receipt), DISCOUNT)
		self.assertTrue(self.order_value(order, "custom_paid_on"))
		for installment in ("Installment II", "Installment III"):
			self.assertEqual(flt(self.make_installment(installment).outstanding_amount), 0)

	def test_exception_with_a_receipt_without_the_order(self):
		order, _link = self.pay_first()
		order.reload()
		order.set(EXCEPTION, 1)
		order.save()
		receipt = self.make_free_receipt(ASKED - 1000)
		self.assertEqual(full_year.get_given_discount(receipt), DISCOUNT)
		self.assertTrue(self.order_value(order, "custom_paid_on"))

	def test_exception_for_a_closed_order(self):
		order, _link = self.pay_first()
		full_year.close_orders()
		self.assertEqual(self.order_value(order, "status"), "Closed")
		order.reload()
		order.set(EXCEPTION, 1)
		order.save()
		order.update_status("Draft")  # Re-open
		self.assertNotEqual(self.order_value(order, "status"), "Closed")
		link = self.request(order)
		full_year.close_orders()
		self.assertIsNone(full_year.get_refusal(link.name))

	def test_nothing_left_to_pay(self):
		"""Send Anyway must not mail an offer over a negative amount."""
		order, link = self.pay_first()
		frappe.db.set_value("Payment Request", link.name, "docstatus", 2)
		self.receive(ASKED - 1000)
		(run,) = actions.make_runs([order.name], "Sales Order")
		row = frappe.db.get_value(ROW, {"bill_run": run}, ["name", "status", "reason"], as_dict=True)
		self.assertEqual(row.status, "Left Out")
		self.assertIn("nothing is left", row.reason)
		self.assertRaises(frappe.ValidationError, actions.send_anyway, [row.name])
		self.assertFalse(self.order_value(order, EXCEPTION))

	def test_bill_run_takes_the_exception(self):
		order, _link = self.pay_first()
		frappe.db.set_value("Payment Request", _link.name, "docstatus", 2)
		(run,) = actions.make_runs([order.name], "Sales Order")
		self.assertEqual(frappe.db.get_value(ROW, {"bill_run": run}, "status"), "Held")
		frappe.db.set_value("Sales Order", order.name, EXCEPTION, 1)
		actions.check_again(run)
		row = frappe.db.get_value(ROW, {"bill_run": run}, ["status", "amount"], as_dict=True)
		self.assertEqual((row.status, flt(row.amount)), ("Ready", ASKED - 1000))
