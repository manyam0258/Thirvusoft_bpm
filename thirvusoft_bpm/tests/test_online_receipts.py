"""CLN-04: draft receipts for online payments, of invoices and of Full Year orders.

Run only on an empty test site, never on a site with production data:
    bench --site fkslive-unittest run-tests --app thirvusoft_bpm --module thirvusoft_bpm.tests.test_online_receipts
"""

from unittest.mock import patch

import frappe
from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry
from frappe.utils import flt, nowdate

from thirvusoft_bpm.tests.fee_test_case import COMPANY
from thirvusoft_bpm.tests.test_full_year_order import ASKED, DISCOUNT, FullYearTestCase
from thirvusoft_bpm.thirvusoft_bpm.custom.py import online_receipts


class TestOnlineReceipts(FullYearTestCase):
	def test_receipt_is_prepared_for_an_online_payment(self):
		self.book(self.dues, debit=250)
		order = self.make_offer()
		payment = self.pay_online(self.request(order))
		online_receipts.prepare_receipts()
		online_receipts.prepare_receipts()
		(name,) = frappe.get_all("Payment Entry", {"reference_no": "pay_22"}, pluck="name")
		receipt = frappe.get_doc("Payment Entry", name)
		self.assertEqual(receipt.docstatus, 0)
		self.assertEqual((flt(receipt.paid_amount), receipt.paid_to), (3100, self.cash))
		self.assertEqual(receipt.paid_from, self.advances)
		self.assertEqual([row.amount for row in receipt.deductions], [DISCOUNT])
		(link,) = receipt.references
		self.assertEqual((link.reference_name, flt(link.allocated_amount)), (order.name, ASKED))
		self.assertEqual(
			frappe.db.get_value("Integration Request", payment.name, "custom_payment_created"), 1
		)
		receipt.submit()
		self.assertTrue(frappe.db.get_value("Sales Order", order.name, "custom_paid_on"))

	def test_receipt_for_an_invoice(self):
		"""What is asked on top of the open amount (previous dues, gateway charge) stays unallocated."""
		self.book(self.dues, debit=250)
		invoice = self.make_installment()
		request = self.request(invoice)
		self.assertGreaterEqual(request.grand_total, 1250)
		payment = self.pay_online(request)
		online_receipts.prepare_receipts()
		online_receipts.prepare_receipts()
		(name,) = frappe.get_all("Payment Entry", {"reference_no": "pay_22"}, pluck="name")
		receipt = frappe.get_doc("Payment Entry", name)
		self.assertEqual(receipt.docstatus, 0)
		self.assertEqual((receipt.party, receipt.paid_from), (invoice.customer, invoice.debit_to))
		self.assertEqual(flt(receipt.paid_amount), request.grand_total)
		self.assertEqual(flt(receipt.unallocated_amount), request.grand_total - 1000)
		(link,) = receipt.references
		self.assertEqual((link.reference_name, flt(link.allocated_amount)), (invoice.name, 1000))
		self.assertTrue(frappe.db.get_value("Integration Request", payment.name, "custom_payment_created"))
		receipt.submit()
		self.assertEqual(flt(frappe.db.get_value("Sales Invoice", invoice.name, "outstanding_amount")), 0)

	def test_payment_of_an_invoice_that_is_paid_already_is_not_lost(self):
		invoice = self.make_installment()
		request = self.request(invoice)
		get_payment_entry("Sales Invoice", invoice.name, bank_account=self.cash).update(
			{"reference_no": "transfer", "reference_date": nowdate()}
		).insert().submit()
		self.pay_online(request)
		online_receipts.prepare_receipts()
		receipt = frappe.get_doc("Payment Entry", {"reference_no": "pay_22"})
		self.assertFalse(receipt.references)
		self.assertEqual(flt(receipt.unallocated_amount), request.grand_total)

	def test_receipt_that_accounts_entered_already_is_not_made_twice(self):
		invoice = self.make_installment()
		payment = self.pay_online(self.request(invoice))
		get_payment_entry("Sales Invoice", invoice.name, bank_account=self.cash).update(
			{"reference_no": "pay_22", "reference_date": nowdate()}
		).insert()
		online_receipts.prepare_receipts()
		self.assertEqual(frappe.db.count("Payment Entry", {"reference_no": "pay_22"}), 1)
		self.assertTrue(frappe.db.get_value("Integration Request", payment.name, "custom_payment_created"))

	def test_failed_or_open_payment_makes_no_receipt(self):
		request = self.request(self.make_installment())
		for status in ("Queued", "Authorized", "Failed"):
			self.pay_online(request, status=status)
		online_receipts.prepare_receipts()
		self.assertFalse(frappe.db.exists("Payment Entry", {"reference_no": "pay_22"}))

	def test_number_series_takes_the_year_by_itself(self):
		request = frappe._dict(company=COMPANY, mode_of_payment="Gateway")
		options = "PV-.abbr.-BR-2026-\nPV-.abbr.-BR-.FY.-"
		field = frappe._dict(options=options)
		with patch.object(online_receipts.frappe, "get_meta") as meta:
			meta.return_value.get_field.return_value = field
			with patch.object(online_receipts, "get_last_series", side_effect=["PV-.abbr.-BR-.FY.-"]) as last:
				self.assertEqual(online_receipts.get_series(request), "PV-.abbr.-BR-.FY.-")
			self.assertEqual(last.call_args.kwargs, {"naming_series": ["in", ["PV-.abbr.-BR-.FY.-"]]})
			with patch.object(online_receipts, "get_last_series", side_effect=[None, "PV-X-"]):
				self.assertEqual(online_receipts.get_series(request), "PV-X-")

	def test_a_payment_that_cannot_be_prepared_does_not_stop_the_others(self):
		bad = self.pay_online(self.request(self.make_offer(self.esha)), payment=None)
		self.pay_online(self.request(self.make_offer()))
		online_receipts.prepare_receipts()
		online_receipts.prepare_receipts()
		self.assertTrue(frappe.db.exists("Payment Entry", {"reference_no": "pay_22"}))
		self.assertFalse(frappe.db.get_value("Integration Request", bad.name, "custom_payment_created"))
		self.assertEqual(frappe.db.count("Error Log", {"reference_name": bad.name}), 1)

	def test_second_payment_of_a_paid_order_is_not_lost(self):
		order = self.make_offer()
		request = self.request(order)
		self.make_receipt(order, ASKED)
		self.pay_online(request)
		online_receipts.prepare_receipts()
		receipt = frappe.get_doc("Payment Entry", {"reference_no": "pay_22"})
		self.assertFalse(receipt.references or receipt.deductions)
		self.assertEqual(flt(receipt.unallocated_amount), ASKED)
