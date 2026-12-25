"""BILL-22: the Full Year offer as a Sales Order, from the Fee Schedule to the receipt.

The payment link is not made (it commits), the PDF is a dummy, and no mail leaves.
"""

from unittest.mock import patch

import frappe
from frappe.utils import add_days, flt, getdate, nowdate

from thirvusoft_bpm.tests.fee_test_case import COMPANY, FEE, PROGRAM, FeeTestCase, get_or_create
from thirvusoft_bpm.thirvusoft_bpm.bill_runs import run as actions
from thirvusoft_bpm.thirvusoft_bpm.bill_runs import sending
from thirvusoft_bpm.thirvusoft_bpm.bill_runs.checks import ROW
from thirvusoft_bpm.thirvusoft_bpm.code_backup import razorpay_checkout as checkout_page
from thirvusoft_bpm.thirvusoft_bpm.custom.py import full_year, student_invoices
from thirvusoft_bpm.thirvusoft_bpm.custom.py.payment_request import (
	CustomPaymentRequest,
	make_payment_request_for,
)
from thirvusoft_bpm.thirvusoft_bpm.fee_print_formats import ORDER_FORMATS, create_order_formats

ASKED = 2850  # 3000 less 5%
DISCOUNT = 150
PARENT = "devi.parent22@example.com"
GATEWAY = "_BILL22"


class FullYearTestCase(FeeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		create_order_formats()
		cls.discounts = cls.make_account("_BILL22 Cash Discount", "Indirect Expenses", None)
		get_or_create("Mode of Payment", {"mode_of_payment": "Gateway"}, {"type": "Bank"})
		get_or_create("Payment Gateway", {"gateway": GATEWAY}, {})
		guardian = frappe.get_doc(
			{"doctype": "Guardian", "guardian_name": "Devi Parent", "email_address": PARENT}
		).insert()
		student = frappe.get_doc("Student", cls.devi.name)
		student.set("guardians", [{"guardian": guardian.name, "relation": "Others"}])
		student.save()

	def setUp(self):
		super().setUp()
		frappe.db.delete("Payment Gateway Account", {"company": COMPANY})
		frappe.get_doc(
			{
				"doctype": "Payment Gateway Account",
				"payment_gateway": GATEWAY,
				"payment_account": self.cash,
				"currency": "INR",
				"company": COMPANY,
				"message": "{{ doc.custom_installment_type }} of {{ doc.student_name }}, {{ doc.program }}: "
				"{{ doc.custom_net_payable }} = {{ doc.custom_previous_outstanding_amount }} + "
				"{{ doc.outstanding_amount }}, {{ payment_url }}, {{ doc.virtual_account }}",
				"non_payment_message": "Nothing to pay for {{ doc.student_name }}",
			}
		).insert(ignore_mandatory=True)
		for target, name, value in (
			(
				CustomPaymentRequest,
				"get_payment_url",
				lambda request: f"https://pay.example.com/{request.name}",
			),
			(CustomPaymentRequest, "payment_gateway_validation", lambda request: True),
			(frappe, "attach_print", self.make_pdf),
			(frappe.db, "commit", lambda: None),
		):
			patcher = patch.object(target, name, value)
			patcher.start()
			self.addCleanup(patcher.stop)

	def set_company(self, **values):
		super().set_company(
			**{
				"custom_full_year_discount": 5,
				"default_discount_account": self.discounts,
				"default_email": "office22@example.com",
				"charges_applicable": 1,
				"razorpay_charges": 1.5,
				**values,
			}
		)

	def make_pdf(self, doctype, name, **kwargs):
		self.printed = (doctype, name, kwargs.get("print_format"))
		return {"fname": "bill.pdf", "fcontent": b"pdf"}

	# ------------------------------------------------------------ fixtures

	def make_full_year_schedule(self, **values):
		schedule = self.make_schedule(self.full_year_structure, "Full Year", **values)
		self.assertEqual(flt(schedule.custom_full_year_discount), 5)
		return schedule

	def make_offer(self, student=None, submit=True, schedule=None):
		schedule = schedule or self.make_full_year_schedule()
		result = student_invoices.create_invoices(
			schedule.name,
			frappe.as_json([(student or self.devi).name]),
			nowdate(),
			add_days(nowdate(), 10),
		)
		self.assertEqual(result["failed"], [])
		order = frappe.get_doc("Sales Order", result["created"][0]["invoice"])
		if submit:
			order.submit()
		return order

	def make_installment(self, installment="Installment I", student=None):
		invoice = self.make_draft(student, self.make_schedule(installment=installment))
		invoice.submit()
		return invoice

	def make_receipt(self, order, amount, submit=True, **values):
		"""As accounts do it: new receipt, order chosen in the table."""
		linked = min(amount, full_year.get_order_total(order) - flt(order.reload() or order.advance_paid))
		doc = frappe.get_doc(
			{
				"doctype": "Payment Entry",
				"payment_type": "Receive",
				"company": COMPANY,
				"party_type": "Customer",
				"party": order.customer,
				"paid_from": self.dues,
				"paid_to": self.cash,
				"paid_amount": amount,
				"received_amount": amount,
				"reference_no": "BILL22",
				"reference_date": nowdate(),
				"references": [
					{
						"reference_doctype": "Sales Order",
						"reference_name": order.name,
						"allocated_amount": linked,
					}
				],
				**values,
			}
		).insert()
		if submit:
			doc.submit()
		return doc

	def pay_invoice(self, invoice, amount):
		doc = frappe.get_doc(
			{
				"doctype": "Payment Entry",
				"payment_type": "Receive",
				"company": COMPANY,
				"party_type": "Customer",
				"party": invoice.customer,
				"paid_from": invoice.debit_to,
				"paid_to": self.cash,
				"paid_amount": amount,
				"received_amount": amount,
				"reference_no": "BILL22 I",
				"reference_date": nowdate(),
				"references": [
					{
						"reference_doctype": "Sales Invoice",
						"reference_name": invoice.name,
						"allocated_amount": amount,
					}
				],
			}
		).insert()
		doc.submit()
		return doc

	def request(self, bill, **values):
		request = make_payment_request_for(dt=bill.doctype, dn=bill.name, party_type="Customer", return_doc=1)
		request.update({"expiry_date": add_days(nowdate(), 10), "mode_of_payment": "Gateway", **values})
		request.flags.mute_email = True
		request.submit()
		return request

	def pay_online(self, request, payment="pay_22", status="Completed"):
		return frappe.get_doc(
			{
				"doctype": "Integration Request",
				"integration_request_service": "Razorpay",
				"status": status,
				"reference_doctype": "Payment Request",
				"reference_docname": request.name,
				"data": frappe.as_json({"razorpay_payment_id": payment}),
			}
		).insert(ignore_permissions=True)

	def assertOrder(self, order, previous, advance, net):
		self.assertEqual(
			(
				flt(order.custom_previous_outstanding_amount),
				flt(order.custom_allocated_amount),
				flt(order.custom_net_payable),
			),
			(previous, advance, net),
		)

	def balance(self, account):
		filters = {"account": account, "party": self.devi.customer, "is_cancelled": 0}
		return sum(row.debit - row.credit for row in frappe.get_all("GL Entry", filters, ["debit", "credit"]))


class TestFullYearOrder(FullYearTestCase):
	# ------------------------------------------------------------ from the Fee Schedule to the order

	def test_schedule_makes_one_order_per_child(self):
		schedule = self.make_full_year_schedule()
		self.assertEqual(schedule.status, "Order Pending")
		schedule.create_fees()
		self.assertEqual(frappe.db.get_value("Fee Schedule", schedule.name, "status"), "Order Created")
		self.assertFalse(frappe.db.exists("Sales Invoice", {"fee_schedule": schedule.name}))
		orders = frappe.get_all("Sales Order", {"fee_schedule": schedule.name}, pluck="student")
		self.assertEqual(sorted(orders), sorted(self.group_students))

		order = frappe.get_doc("Sales Order", {"fee_schedule": schedule.name, "student": self.devi.name})
		self.assertEqual(order.docstatus, 0)
		self.assertEqual((flt(order.total), flt(order.discount_amount)), (3000, DISCOUNT))
		self.assertEqual((order.program, order.custom_installment_type), (PROGRAM, "Full Year"))
		self.assertEqual(order.student_name, frappe.db.get_value("Student", self.devi.name, "student_name"))
		self.assertEqual(getdate(order.transaction_date), getdate(schedule.posting_date))
		self.assertEqual(getdate(order.delivery_date), getdate(schedule.due_date))
		self.assertOrder(order, previous=0, advance=0, net=ASKED)

		schedule.reload()
		with self.assertRaisesRegex(frappe.ValidationError, "already"):
			schedule.create_fees()

	def test_an_error_creates_no_order_and_is_shown(self):
		schedule = self.make_full_year_schedule()
		make = student_invoices.get_fees_mapped_doc

		def break_one(**kwargs):
			bill = make(**kwargs)
			if kwargs["student_id"] == self.farid.name:
				bill.customer = None
			return bill

		with patch.object(student_invoices, "get_fees_mapped_doc", break_one):
			schedule.create_fees()
		status, error = frappe.db.get_value("Fee Schedule", schedule.name, ["status", "error_log"])
		self.assertEqual(status, "Failed")
		self.assertIn(self.farid.name, error)
		self.assertFalse(frappe.db.exists("Sales Order", {"fee_schedule": schedule.name}))

	def test_other_schedules_still_make_invoices(self):
		schedule = self.make_schedule()
		self.assertEqual(schedule.status, "Invoice Pending")
		schedule.create_fees()
		self.assertFalse(frappe.db.exists("Sales Order", {"fee_schedule": schedule.name}))
		self.assertEqual(
			frappe.db.count("Sales Invoice", {"fee_schedule": schedule.name}), len(self.group_students)
		)

	def test_no_second_offer_for_the_year(self):
		self.make_offer()
		again = self.make_full_year_schedule()
		offered = [row["value"] for row in student_invoices.get_students(again.name)]
		self.assertNotIn(self.devi.name, offered)
		self.assertIn(self.esha.name, offered)

	def test_concession_and_full_year_discount(self):
		self.set_company(custom_enable_discount=1)
		frappe.get_doc(
			{
				"doctype": "Discount",
				"customer": self.devi.customer,
				"component_discount": [
					{
						"fee_components": FEE,
						"discount_percentage": 10,
						"start_date": add_days(nowdate(), -1),
						"end_date": add_days(nowdate(), 1),
					}
				],
			}
		).insert()
		order = self.make_offer()
		self.assertEqual((flt(order.total), flt(order.discount_amount)), (2700, 135))
		self.assertOrder(order, previous=0, advance=0, net=2565)
		self.assertEqual(sum(flt(row.payment_amount) for row in order.payment_schedule), 2565)
		self.assertEqual(full_year.get_print_format(order), "Full Year Order (Concession)")

	# ------------------------------------------------------------ previous dues and advances

	def test_dues_and_advance(self):
		self.book(self.dues, debit=250)
		self.receive(400)
		self.receive(999, student=self.esha)
		self.assertOrder(self.make_offer(), previous=250, advance=400, net=2700)

	def test_credit_on_the_dues_account(self):
		self.book(self.dues, credit=300)
		self.assertOrder(self.make_offer(), previous=-300, advance=0, net=2550)

	def test_same_amount_after_installment_one_is_submitted(self):
		"""Installment I takes the advance and is on the dues account itself: neither may count twice."""
		self.book(self.dues, debit=250)
		self.receive(400)
		draft = self.make_offer(submit=False)
		self.assertOrder(draft, previous=250, advance=400, net=2700)
		installment = self.make_installment()
		self.assertEqual((flt(installment.total_advance), flt(installment.outstanding_amount)), (400, 600))
		draft.submit()
		self.assertOrder(draft, previous=250, advance=400, net=2700)

	def test_previous_dues_switched_off_later(self):
		self.book(self.dues, debit=250)
		order = self.make_offer()
		self.set_company(enable_prevoius_amount=0)
		amounts = full_year.get_amounts([order], COMPANY)[order.name]
		self.assertEqual((amounts.previous, amounts.net), (0, ASKED))

	def test_order_has_no_ledger_entries_and_is_never_billed(self):
		from erpnext.selling.doctype.sales_order.sales_order import make_sales_invoice

		order = self.make_offer()
		self.assertFalse(frappe.db.exists("GL Entry", {"voucher_no": order.name}))
		with self.assertRaisesRegex(frappe.ValidationError, "never billed"):
			make_sales_invoice(order.name).insert()

	# ------------------------------------------------------------ the receipt

	def test_full_payment_covers_the_three_installments(self):
		order, first = self.make_offer(), self.make_installment()
		link = self.request(first)
		receipt = self.make_receipt(order, ASKED)
		self.assertEqual(receipt.paid_from, self.advances)
		self.assertEqual(
			[(row.account, row.amount) for row in receipt.deductions], [(self.discounts, DISCOUNT)]
		)
		self.assertEqual(flt(receipt.unallocated_amount), DISCOUNT)
		self.assertEqual(self.balance(self.advances), -3000)

		order.reload()
		self.assertEqual(getdate(order.custom_paid_on), getdate(nowdate()))
		self.assertEqual(frappe.db.get_value("Payment Request", link.name, "docstatus"), 2)

		for installment in ("Installment II", "Installment III"):
			bill = self.make_installment(installment)
			self.assertEqual((flt(bill.total_advance), flt(bill.outstanding_amount)), (1000, 0))
		self.assertEqual(self.balance(self.advances), -1000)  # for Installment I, matched by accounts
		self.assertTrue(frappe.db.get_value("Sales Order", order.name, "custom_paid_on"))

	def test_no_discount_on_a_part(self):
		order = self.make_offer()
		first = self.make_receipt(order, 1000, submit=False)
		self.assertFalse(first.deductions)
		first.append(
			"deductions", {"account": self.discounts, "cost_center": self.cost_center, "amount": DISCOUNT}
		)
		first.save()
		with self.assertRaisesRegex(frappe.ValidationError, "only for the full amount"):
			first.submit()
		first.reload()
		first.deductions = []
		first.save()
		first.submit()
		self.assertFalse(frappe.db.get_value("Sales Order", order.name, "custom_paid_on"))

		second = self.make_receipt(order, 1850)
		self.assertEqual([row.amount for row in second.deductions], [DISCOUNT])
		self.assertTrue(frappe.db.get_value("Sales Order", order.name, "custom_paid_on"))
		self.assertEqual(self.balance(self.advances), -3000)

	def test_second_request_after_a_part_is_not_the_full_amount(self):
		order = self.make_offer()
		self.make_receipt(order, 1000)
		self.assertEqual(flt(self.request(order).grand_total), 1850)
		order.reload()
		self.assertOrder(order, previous=0, advance=1000, net=1850)
		self.assertFalse(self.make_receipt(order, 900).deductions)
		self.assertTrue(self.make_receipt(order, 950).deductions)

	def test_previous_dues_belong_to_the_full_amount(self):
		self.book(self.dues, debit=250)
		order = self.make_offer()
		self.assertFalse(self.make_receipt(order, ASKED, submit=False).deductions)
		self.book(self.dues, debit=80)  # after the parent got the amount
		receipt = self.make_receipt(order, ASKED + 250)
		self.assertTrue(receipt.deductions)
		self.assertTrue(frappe.db.get_value("Sales Order", order.name, "custom_paid_on"))

	def test_receipt_without_link_counts_for_the_full_amount(self):
		order = self.make_offer()
		self.receive(850)
		self.assertTrue(self.make_receipt(order, 2000).deductions)

	def test_discount_can_be_taken_out(self):
		receipt = self.make_receipt(self.make_offer(), ASKED, submit=False)
		receipt.deductions = []
		receipt.save()
		self.assertFalse(receipt.deductions)

	def test_without_discount_account_accounts_are_told(self):
		order = self.make_offer()
		self.set_company(default_discount_account=None)
		frappe.clear_messages()
		self.assertFalse(self.make_receipt(order, ASKED, submit=False).deductions)
		self.assertIn("Default Payment Discount Account", str(frappe.message_log))

	def test_cancelled_receipt_opens_the_order_again(self):
		order = self.make_offer()
		self.make_receipt(order, ASKED).cancel()
		self.assertFalse(frappe.db.get_value("Sales Order", order.name, "custom_paid_on"))

	# ------------------------------------------------------------ online payments

	def test_receipt_is_prepared_for_an_online_payment(self):
		self.book(self.dues, debit=250)
		order = self.make_offer()
		payment = self.pay_online(self.request(order))
		full_year.prepare_receipts()
		full_year.prepare_receipts()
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

	def test_receipts_of_invoices_are_left_to_the_script_of_the_site(self):
		payment = self.pay_online(self.request(self.make_installment()))
		full_year.prepare_receipts()
		self.assertFalse(frappe.db.exists("Payment Entry", {"reference_no": "pay_22"}))
		self.assertFalse(frappe.db.get_value("Integration Request", payment.name, "custom_payment_created"))

	def test_a_payment_that_cannot_be_prepared_does_not_stop_the_others(self):
		bad = self.pay_online(self.request(self.make_offer(self.esha)), payment=None)
		self.pay_online(self.request(self.make_offer()))
		full_year.prepare_receipts()
		full_year.prepare_receipts()
		self.assertTrue(frappe.db.exists("Payment Entry", {"reference_no": "pay_22"}))
		self.assertFalse(frappe.db.get_value("Integration Request", bad.name, "custom_payment_created"))
		self.assertEqual(frappe.db.count("Error Log", {"reference_name": bad.name}), 1)

	def test_second_payment_of_a_paid_order_is_not_lost(self):
		order = self.make_offer()
		request = self.request(order)
		self.make_receipt(order, ASKED)
		self.pay_online(request)
		full_year.prepare_receipts()
		receipt = frappe.get_doc("Payment Entry", {"reference_no": "pay_22"})
		self.assertFalse(receipt.references or receipt.deductions)
		self.assertEqual(flt(receipt.unallocated_amount), ASKED)

	# ------------------------------------------------------------ Full Year or Installment I, never both

	def test_links_are_open_as_long_as_nothing_is_paid(self):
		offer, first = self.request(self.make_offer()), self.request(self.make_installment())
		self.assertIsNone(full_year.get_refusal(offer.name))
		self.assertIsNone(full_year.get_refusal(first.name))

	def test_full_year_paid_online_closes_the_link_of_the_installment(self):
		offer, first = self.request(self.make_offer()), self.request(self.make_installment())
		self.pay_online(offer, status="Authorized")  # no receipt yet
		self.assertIn("Full Year fee is paid", full_year.get_refusal(first.name))

	def test_installment_paid_online_closes_the_link_of_the_full_year(self):
		offer, first = self.request(self.make_offer()), self.request(self.make_installment())
		self.pay_online(first)
		self.assertIn("Installment I is paid", full_year.get_refusal(offer.name))

	def test_installment_paid_at_the_office_closes_the_link_of_the_full_year(self):
		first = self.make_installment()
		offer = self.request(self.make_offer())
		self.pay_invoice(first, 400)
		self.assertIsNone(full_year.get_refusal(offer.name))
		first.reload()
		self.pay_invoice(first, 600)
		self.assertIn("Installment I is paid", full_year.get_refusal(offer.name))

	def test_installment_covered_by_an_advance_is_no_choice(self):
		self.receive(1200)
		first = self.make_installment()
		self.assertEqual(flt(first.outstanding_amount), 0)
		order = self.make_offer()
		self.assertOrder(order, previous=0, advance=1200, net=1650)
		self.assertIsNone(full_year.get_refusal(self.request(order).name))

	def test_other_families_and_installments_are_not_refused(self):
		self.pay_online(self.request(self.make_offer()))
		self.assertIsNone(full_year.get_refusal(self.request(self.make_installment(student=self.esha)).name))
		second = self.request(self.make_installment("Installment II"))
		self.assertIsNone(full_year.get_refusal(second.name))

	def test_offer_ends_when_the_date_is_over(self):
		order = self.make_offer()
		request = self.request(order, expiry_date=add_days(nowdate(), -3))
		full_year.close_orders()
		self.assertNotEqual(frappe.db.get_value("Sales Order", order.name, "status"), "Closed")

		request.db_set("expiry_date", add_days(nowdate(), -20))
		full_year.close_orders()
		self.assertEqual(frappe.db.get_value("Sales Order", order.name, "status"), "Closed")
		self.assertEqual(frappe.db.get_value("Payment Request", request.name, "docstatus"), 2)
		self.assertTrue(full_year.get_refusal(request.name))

		# Staff open it again for this family: it stays open until the date of the new request.
		order.reload()
		order.update_status("Draft")
		full_year.close_orders()
		self.assertNotEqual(frappe.db.get_value("Sales Order", order.name, "status"), "Closed")
		again = self.request(order)
		full_year.close_orders()
		self.assertIsNone(full_year.get_refusal(again.name))

	def test_offer_ends_when_the_installment_is_paid(self):
		order, first = self.make_offer(), self.make_installment()
		self.request(order)
		self.pay_invoice(first, 1000)
		full_year.close_orders()
		self.assertEqual(frappe.db.get_value("Sales Order", order.name, "status"), "Closed")

	def test_order_with_money_is_never_closed(self):
		part, waiting, online = (self.make_offer(student) for student in self.students)
		requests = [
			self.request(order, expiry_date=add_days(nowdate(), -20)) for order in (part, waiting, online)
		]
		self.make_receipt(part, 1000)
		self.make_receipt(waiting, ASKED, submit=False)
		self.pay_online(requests[2])
		full_year.close_orders()
		for order in (part, waiting, online):
			self.assertNotEqual(frappe.db.get_value("Sales Order", order.name, "status"), "Closed")

	# ------------------------------------------------------------ request, page and print

	def test_request_from_the_order(self):
		self.book(self.dues, debit=250)
		order = self.make_offer()
		self.receive(400)  # after the order was made
		request = self.request(order)
		self.assertEqual((flt(request.grand_total), flt(request.without_charges)), (2700, 0))
		self.assertEqual((request.company, request.email_to), (COMPANY, PARENT))
		self.assertEqual(request.print_format, "Full Year Order")
		order.reload()
		self.assertOrder(order, previous=250, advance=400, net=2700)
		name = frappe.db.get_value("Student", self.devi.name, "student_name")
		self.assertTrue(
			request.get_message().startswith(f"Full Year of {name}, {PROGRAM}: 2700.0 = 250.0 + 2450.0, ")
		)

	def test_mail_of_a_single_request(self):
		request = self.request(self.make_offer())
		with patch.object(frappe, "sendmail") as sendmail:
			request.send_email()
		self.assertEqual(sendmail.call_args.kwargs["recipients"], [PARENT])
		self.assertEqual(self.printed[2], "Full Year Order")

	def test_payment_page_uses_the_key_of_the_school(self):
		frappe.db.set_value("Company", COMPANY, "api_key", "rzp_test_school")
		request = self.request(self.make_offer())
		payment = self.pay_online(request, status="Queued")
		details = {key: "x" for key in checkout_page.expected_keys}
		details.update(
			{"amount": 1, "reference_doctype": "Payment Request", "reference_docname": request.name}
		)
		payment.db_set("data", frappe.as_json(details))
		context = frappe._dict()
		with patch.dict(frappe.form_dict, {"token": payment.name}):
			checkout_page.gets_context(context)
		self.assertEqual(context.api_key, "rzp_test_school")

	def test_formats_print_the_order(self):
		self.book(self.dues, debit=250)
		order = self.make_offer()
		for name in ORDER_FORMATS:
			self.assertEqual(frappe.db.get_value("Print Format", name, "doc_type"), "Sales Order")
			html = frappe.render_template(frappe.db.get_value("Print Format", name, "html"), {"doc": order})
			for text in ("Order No", order.name, "Cash Discount", order.get_formatted("custom_net_payable")):
				self.assertIn(text, html)
			self.assertNotIn("Invoice", html)


class TestFullYearBillRun(FullYearTestCase):
	def setUp(self):
		super().setUp()
		rollback = frappe.db.rollback
		if not frappe.db.exists("Email Account", {"default_outgoing": 1}):
			account = frappe.new_doc("Email Account")
			account.update({"email_account_name": GATEWAY, "email_id": "school22@example.com"})
			account.update({"enable_outgoing": 1, "default_outgoing": 1, "smtp_server": "127.0.0.1"})
			account.name = account.email_account_name
			account.db_insert()  # a normal insert connects to the server
		for target, name, value in (
			(sending, "start", lambda name: None),
			(actions, "start", lambda name: None),
			(frappe.db, "rollback", lambda save_point=None: rollback(save_point=save_point or "bill22_row")),
		):
			patcher = patch.object(target, name, value)
			patcher.start()
			self.addCleanup(patcher.stop)
		frappe.db.savepoint("bill22_row")

	def rows(self, name):
		return {
			row.sales_order or row.sales_invoice: row
			for row in frappe.get_all(ROW, filters={"bill_run": name}, fields=["*"])
		}

	def make_run(self, *orders):
		(name,) = actions.make_runs([order.name for order in orders], "Sales Order")
		return name

	def test_from_the_order_to_the_mail(self):
		order = self.make_offer()
		self.receive(400)
		name = self.make_run(order)
		row = self.rows(name)[order.name]
		self.assertEqual((row.status, row.reason, flt(row.amount)), ("Ready", None, 2450))
		self.assertEqual((row.email_to, row.program), (PARENT, PROGRAM))
		self.assertEqual(frappe.db.get_value("Bill Run", name, "add_gateway_charge"), 0)

		mail = actions.preview(row.name)
		self.assertEqual((mail["doctype"], mail["bill"]), ("Sales Order", order.name))
		self.assertIn("2450.0 = 0.0 + 2450.0", mail["message"])
		self.assertEqual(flt(frappe.db.get_value("Sales Order", order.name, "custom_net_payable")), ASKED)

		actions.send(name)
		sending.send_ready(name)
		row = self.rows(name)[order.name]
		self.assertEqual((row.status, row.reason), ("Queued", None))
		request = frappe.get_doc("Payment Request", row.payment_request)
		self.assertEqual((request.docstatus, flt(request.grand_total)), (1, 2450))
		self.assertEqual((request.reference_doctype, request.reference_name), ("Sales Order", order.name))
		self.assertEqual(getdate(request.expiry_date), getdate(order.delivery_date))
		self.assertEqual(self.printed, ("Sales Order", order.name, "Full Year Order"))
		self.assertEqual(flt(frappe.db.get_value("Sales Order", order.name, "custom_net_payable")), 2450)

		again = self.rows(self.make_run(order))[order.name]
		self.assertEqual(again.status, "Left Out")
		self.assertIn(request.name, again.reason)

	def test_charge_if_staff_want_it(self):
		order = self.make_offer()
		name = self.make_run(order)
		run = frappe.get_doc("Bill Run", name)
		run.add_gateway_charge = 1
		run.save()
		actions.send(name)
		sending.send_ready(name)
		row = self.rows(name)[order.name]
		self.assertEqual((row.status, row.reason), ("Queued", None))
		self.assertAlmostEqual(
			flt(frappe.db.get_value("Payment Request", row.payment_request, "grand_total")), ASKED * 1.015
		)

	def test_find_takes_orders_and_old_invoices(self):
		order, closed = self.make_offer(), self.make_offer(self.esha)
		closed.update_status("Closed")
		invoice = self.make_draft(self.farid, self.make_full_year_schedule())
		invoice.submit()
		run = frappe.get_doc({"doctype": "Bill Run", "company": COMPANY, "installment_type": "Full Year"})
		run.update({"from_date": nowdate(), "to_date": nowdate()})
		run.insert()
		self.assertEqual(actions.find_invoices(run.name), 2)
		self.assertEqual(set(self.rows(run.name)), {order.name, invoice.name})
		self.assertEqual(actions.find_invoices(run.name), 0)

	def test_what_is_not_sent(self):
		self.set_address_of_all()
		paid, chosen, draft = (self.make_offer(student, submit=False) for student in self.students)
		paid.submit()
		self.make_receipt(paid, ASKED)
		chosen.submit()
		self.pay_invoice(self.make_installment(student=self.esha), 1000)
		name = self.make_run(paid, chosen, draft)
		rows = self.rows(name)
		self.assertEqual(
			(rows[paid.name].status, rows[paid.name].reason), ("Left Out", "The Full Year is paid.")
		)
		self.assertEqual(rows[chosen.name].status, "Held")
		self.assertIn("Installment I is paid", rows[chosen.name].reason)
		self.assertEqual((rows[draft.name].status), "Held")
		self.assertIn("draft", rows[draft.name].reason)
		actions.send_anyway([rows[chosen.name].name])
		self.assertEqual(self.rows(name)[chosen.name].status, "Ready")

	def set_address_of_all(self):
		for student in (self.esha, self.farid):
			doc = frappe.get_doc("Student", student.name)
			guardian = {
				"doctype": "Guardian",
				"guardian_name": "P",
				"email_address": f"{doc.name}@example.com",
			}
			doc.set("guardians", [{"guardian": frappe.get_doc(guardian).insert().name, "relation": "Others"}])
			doc.save()

	def test_only_full_year_orders(self):
		order = self.make_offer()
		frappe.db.set_value("Sales Order", order.name, "custom_installment_type", None)
		with self.assertRaisesRegex(frappe.ValidationError, "Full Year"):
			self.make_run(order)
