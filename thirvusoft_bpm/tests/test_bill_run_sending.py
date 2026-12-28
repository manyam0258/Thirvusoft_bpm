"""BILL-28: from the invoice to the mail of the parent, with one row per invoice.

The payment link is not made (it commits), the PDF is a dummy, and no mail leaves: the tests read the Email Queue.
"""

from unittest.mock import patch

import frappe
from education.education.test_utils import create_fee_category, create_program, create_student
from frappe.tests import IntegrationTestCase as FrappeTestCase
from frappe.utils import add_days, flt, getdate, nowdate

from thirvusoft_bpm.tests.utils import ensure_production_only_fields
from thirvusoft_bpm.thirvusoft_bpm.bill_runs import run as actions
from thirvusoft_bpm.thirvusoft_bpm.bill_runs import sending
from thirvusoft_bpm.thirvusoft_bpm.bill_runs.checks import ROW, RUN, split_addresses
from thirvusoft_bpm.thirvusoft_bpm.custom.py import transactions
from thirvusoft_bpm.thirvusoft_bpm.custom.py.payment_request import CustomPaymentRequest

COMPANY = "_Test Company"
PROGRAM = "_BILL28 Class"
FEE = "_BILL28 Fee"
OFFICE = "office28@example.com"
PDF = {"fname": "bill.pdf", "fcontent": b"pdf"}
CHARGE = 1.5


class TestBillRunSending(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		ensure_production_only_fields()  # first: its DDL commits
		create_program(PROGRAM)
		create_fee_category(FEE)
		frappe.db.set_single_value("Education Settings", "user_creation_skip", 1)
		frappe.db.set_value(
			"Company",
			COMPANY,
			{
				"default_email": OFFICE,
				"charges_applicable": 1,
				"razorpay_charges": CHARGE,
				"enable_prevoius_amount": 0,
			},
		)
		for name in ("TermFee", "FY-FEE-PD"):
			if not frappe.db.exists("Print Format", name):
				frappe.get_doc(
					{"doctype": "Print Format", "name": name, "doc_type": "Sales Invoice", "html": "x"}
				).insert()
		if not frappe.db.exists("Mode of Payment", "Gateway"):
			frappe.get_doc(
				{"doctype": "Mode of Payment", "mode_of_payment": "Gateway", "type": "Bank"}
			).insert()
		if not frappe.db.exists("Payment Gateway", "_BILL28"):
			frappe.get_doc({"doctype": "Payment Gateway", "gateway": "_BILL28"}).insert()
		bank = frappe.db.get_value(
			"Account", {"company": COMPANY, "account_type": ["in", ["Bank", "Cash"]], "is_group": 0}
		)
		frappe.db.delete("Payment Gateway Account", {"company": COMPANY})
		frappe.get_doc(
			{
				"doctype": "Payment Gateway Account",
				"payment_gateway": "_BILL28",
				"payment_account": bank,
				"currency": "INR",
				"company": COMPANY,
				"message": "Pay {{ doc.name }} at {{ payment_url }}",
				"non_payment_message": "Nothing to pay for {{ doc.student_name }}",
			}
		).insert(ignore_mandatory=True)  # the texts for reminders and WhatsApp are not used here
		if not frappe.db.exists("Email Account", {"default_outgoing": 1}):
			account = frappe.new_doc("Email Account")
			account.update({"email_account_name": "_BILL28", "email_id": "school28@example.com"})
			account.update({"enable_outgoing": 1, "default_outgoing": 1, "smtp_server": "127.0.0.1"})
			account.name = account.email_account_name
			account.db_insert()  # a normal insert connects to the server
		cls.asha = cls.make_student("Asha", ["asha.a@example.com", "asha.b@example.com"])
		cls.bala = cls.make_student("Bala", ["bala@example.com"])
		cls.chitra = cls.make_student("Chitra", [])
		cls.dinesh = cls.make_student("Dinesh", ["dinesh@example.com"])

	def setUp(self):
		frappe.db.savepoint("bill28_test")
		self.failure = "printer is broken"  # the only one the tests cause
		self.rollback = frappe.db.rollback
		for target, name, value in (
			(
				CustomPaymentRequest,
				"get_payment_url",
				lambda request: f"https://pay.example.com/{request.name}",
			),
			(CustomPaymentRequest, "payment_gateway_validation", lambda request: True),
			(frappe, "attach_print", self.make_pdf),
			(frappe.db, "commit", lambda: None),
			(frappe.db, "rollback", self.roll_back_row),
			(sending, "start", lambda name: None),
			(actions, "start", lambda name: None),
		):
			patcher = patch.object(target, name, value)
			patcher.start()
			self.addCleanup(patcher.stop)

	def tearDown(self):
		frappe.set_user("Administrator")
		self.rollback(save_point="bill28_test")

	# ------------------------------------------------------------ fixtures

	@classmethod
	def make_student(cls, first_name, addresses):
		student = create_student(
			first_name=first_name, last_name="Run", student_email_id=f"{first_name.lower()}28@example.com"
		)
		student = frappe.get_doc("Student", student.name)
		student.guardians = []
		for number, address in enumerate(addresses):
			guardian = frappe.get_doc(
				{
					"doctype": "Guardian",
					"guardian_name": f"{first_name} Parent {number}",
					"email_address": address,
				}
			).insert()
			student.append("guardians", {"guardian": guardian.name, "relation": "Others"})
		student.save()
		return student

	def set_address(self, student, address):
		frappe.db.set_value("Guardian", student.guardians[0].guardian, "email_address", address)

	def make_invoice(self, student, installment_type="Installment I", rate=1000, submit=True, **values):
		invoice = frappe.get_doc(
			{
				"doctype": "Sales Invoice",
				"company": COMPANY,
				"customer": student.customer or frappe.db.get_value("Student", student.name, "customer"),
				"student": student.name,
				"custom_installment_type": installment_type,
				"due_date": add_days(nowdate(), 10),
				"items": [{"item_code": FEE, "qty": 1, "rate": rate}],
				**values,
			}
		).insert()
		if submit:
			invoice.submit()
		return invoice.name

	def make_pdf(self, doctype, name, **kwargs):
		# Making a PDF saves the transaction, so there must be no unfinished request by then.
		if name not in getattr(self, "unfinished", ()):
			self.assertFalse(frappe.db.exists("Payment Request", {"reference_name": name, "docstatus": 0}))
		if name in getattr(self, "broken", ()):
			raise ValueError("printer is broken")
		return PDF

	def roll_back_row(self, save_point=None):
		self.rollback(save_point=save_point or "bill28_row")

	def make_run(self, *invoices):
		names = actions.make_runs(list(invoices))
		self.assertEqual(len(names), 1)
		return names[0]

	def send(self, name):
		"""`send` and then the background job, with a savepoint in place of the commit per row."""
		actions.send(name)
		self.work(name)

	def work(self, name):
		send_row = sending.send_row

		def with_savepoint(run, row):
			frappe.db.savepoint("bill28_row")
			return send_row(run, row)

		with patch.object(sending, "send_row", with_savepoint):
			sending.send_ready(name)
		unexpected = [
			row.reason
			for row in self.rows(name).values()
			if row.status == "Failed" and row.reason != self.failure
		]
		self.assertFalse(unexpected)

	def rows(self, name):
		return {
			row.sales_invoice: row
			for row in frappe.get_all(ROW, filters={"bill_run": name}, fields=["*"], order_by="creation")
		}

	def statuses(self, name):
		return {invoice: row.status for invoice, row in self.rows(name).items()}

	def mail_result(self, row, status, reached=(), error=None):
		"""What the mail server made of a queued mail."""
		for address in reached:
			frappe.db.set_value(
				"Email Queue Recipient", {"parent": row.email_queue, "recipient": address}, "status", "Sent"
			)
		frappe.db.set_value("Email Queue", row.email_queue, {"status": status, "error": error})

	def recipients(self, row):
		return set(
			frappe.get_all("Email Queue Recipient", filters={"parent": row.email_queue}, pluck="recipient")
		)

	# ------------------------------------------------------------ checks

	def test_addresses(self):
		self.assertEqual(split_addresses("a@x.com, b@x.com;A@x.com\n"), (["a@x.com", "b@x.com"], []))
		self.assertEqual(split_addresses("a@x.com\t\t"), (["a@x.com"], []))
		self.assertEqual(split_addresses("a@gmail,com")[0], [])
		self.assertEqual(split_addresses("a@gamil.com, b@gmail.com"), (["b@gmail.com"], ["a@gamil.com"]))
		self.assertEqual(split_addresses(None), ([], []))

	def test_only_the_child_without_address_is_held(self):
		asha, chitra = self.make_invoice(self.asha), self.make_invoice(self.chitra)
		name = self.make_run(asha, chitra)
		self.assertEqual(self.statuses(name), {asha: "Ready", chitra: "Held"})
		self.assertIn("No parent has an email address", self.rows(name)[chitra].reason)

		self.send(name)
		self.assertEqual(self.statuses(name), {asha: "Queued", chitra: "Held"})
		self.assertFalse(frappe.db.exists("Payment Request", {"reference_name": chitra}))

	def test_address_of_today_counts(self):
		invoice = self.make_invoice(self.bala)
		self.set_address(self.bala, "bala@gamil.com")
		name = self.make_run(invoice)
		row = self.rows(name)[invoice]
		self.assertEqual(row.status, "Held")
		self.assertIn("bala@gamil.com", row.reason)

		self.set_address(self.bala, "bala.new@example.com")
		actions.check_again(name)
		row = self.rows(name)[invoice]
		self.assertEqual((row.status, row.email_to, row.reason), ("Ready", "bala.new@example.com", None))

	def test_one_wrong_address_does_not_hold_the_other_parent(self):
		invoice = self.make_invoice(self.asha)
		self.set_address(self.asha, "asha.a@gmail.con")
		row = self.rows(self.make_run(invoice))[invoice]
		self.assertEqual((row.status, row.email_to), ("Ready", "asha.b@example.com"))
		self.assertIn("asha.a@gmail.con", row.note)

	def test_link_that_has_ended_is_held(self):
		invoice = self.make_invoice(self.bala, set_posting_time=1, posting_date=add_days(nowdate(), -20))
		frappe.db.set_value("Sales Invoice", invoice, "due_date", add_days(nowdate(), -1))
		name = self.make_run(invoice)
		self.assertEqual(self.statuses(name), {invoice: "Held"})

		run = frappe.get_doc(RUN, name)
		run.expiry_date = add_days(nowdate(), 5)
		run.save()
		self.assertEqual(self.statuses(name), {invoice: "Ready"})
		self.send(name)
		request = frappe.get_doc("Payment Request", self.rows(name)[invoice].payment_request)
		self.assertEqual(getdate(request.expiry_date), getdate(run.expiry_date))

	def receive(self, invoice, amount):
		"""Money of the family on the ledger that is not matched with an invoice."""
		doc = frappe.get_doc("Sales Invoice", invoice)
		cash = frappe.db.get_value("Account", {"company": COMPANY, "account_type": "Cash", "is_group": 0})
		receipt = frappe.get_doc(
			{
				"doctype": "Payment Entry",
				"payment_type": "Receive",
				"company": COMPANY,
				"party_type": "Customer",
				"party": doc.customer,
				"paid_from": doc.debit_to,
				"paid_to": cash,
				"paid_amount": amount,
				"received_amount": amount,
				"source_exchange_rate": 1,
				"target_exchange_rate": 1,
			}
		)
		receipt.insert()
		receipt.submit()

	def pay(self, invoice, amount):
		"""The same money, matched with the invoice."""
		self.receive(invoice, amount)
		left = flt(frappe.db.get_value("Sales Invoice", invoice, "outstanding_amount")) - amount
		frappe.db.set_value("Sales Invoice", invoice, "outstanding_amount", left)

	def test_request_for_more_than_the_family_owes_is_held(self):
		invoice, other = self.make_invoice(self.asha), self.make_invoice(self.bala)
		self.receive(invoice, 400)

		name = self.make_run(invoice, other)
		row = self.rows(name)[invoice]
		self.assertEqual(self.statuses(name), {invoice: "Held", other: "Ready"})
		self.assertIn("1,000", row.reason)
		self.assertIn("600", row.reason)

		actions.send_anyway([row.name])
		self.assertEqual(self.statuses(name), {invoice: "Ready", other: "Ready"})
		self.send(name)
		self.assertEqual(self.statuses(name), {invoice: "Queued", other: "Queued"})

	def use_previous_dues(self, account):
		values = {"enable_prevoius_amount": 1, "outstanding_receivable_account": account}
		frappe.db.set_value("Company", COMPANY, values)

	def test_credit_that_is_deducted_already_holds_nothing(self):
		invoice = self.make_invoice(self.asha)
		self.receive(invoice, 400)
		self.use_previous_dues(frappe.db.get_value("Sales Invoice", invoice, "debit_to"))
		frappe.db.set_value("Sales Invoice", invoice, "custom_previous_outstanding_amount", -400)

		name = self.make_run(invoice)
		row = self.rows(name)[invoice]
		self.assertEqual((row.status, row.reason), ("Ready", None))
		self.assertEqual(flt(row.amount), 609)

	def test_previous_dues_on_another_account_hold_nothing(self):
		"""Full Year invoices are on an account of their own, previous dues on the one of the installments."""
		default = frappe.db.get_value("Company", COMPANY, "default_receivable_account")
		other = frappe.copy_doc(frappe.get_doc("Account", default))
		other.account_name = "_Test BILL-28 Full Year"
		other.insert()
		self.use_previous_dues(default)
		self.make_invoice(self.asha, rate=500)
		invoice = self.make_invoice(self.asha, "Full Year", debit_to=other.name)

		name = self.make_run(invoice)
		row = self.rows(name)[invoice]
		self.assertEqual((row.status, row.reason), ("Ready", None))
		self.assertEqual(
			flt(row.amount), 1500 if not frappe.db.get_value(RUN, name, "add_gateway_charge") else 1522.5
		)

	def test_cancelled_invoice_and_credit_note_are_left_out(self):
		cancelled = self.make_invoice(self.asha)
		name = self.make_run(cancelled)
		frappe.get_doc("Sales Invoice", cancelled).cancel()
		actions.check_again(name)
		self.assertEqual(self.statuses(name), {cancelled: "Left Out"})

	def test_run_that_cannot_work_is_not_started(self):
		name = self.make_run(self.make_invoice(self.asha))
		self.assertEqual(actions.get_state(name)["problems"], [])
		frappe.db.delete("Payment Gateway Account", {"company": COMPANY})
		frappe.db.set_value("Email Account", {"default_outgoing": 1}, "enable_outgoing", 0)
		self.assertEqual(len(actions.get_state(name)["problems"]), 2)
		self.assertRaises(frappe.ValidationError, actions.send, name)

	# ------------------------------------------------------------ collecting

	def test_full_year_and_installment_become_two_runs(self):
		term, year = self.make_invoice(self.asha), self.make_invoice(self.asha, "Full Year")
		runs = [frappe.get_doc(RUN, name) for name in actions.make_runs([term, year])]
		self.assertEqual(
			{run.installment_type: (run.total, run.add_gateway_charge) for run in runs},
			{"Installment I": (1, 1), "Full Year": (1, 0)},
		)

	def test_find_invoices(self):
		requested, new, other = (
			self.make_invoice(self.asha, "Installment II"),
			self.make_invoice(self.bala, "Installment II"),
			self.make_invoice(self.dinesh, "Installment III"),
		)
		self.send(self.make_run(requested))
		run = frappe.get_doc({"doctype": RUN, "company": COMPANY, "installment_type": "Installment II"})
		run.update({"from_date": nowdate(), "to_date": nowdate()})
		run.insert()
		self.assertEqual(actions.find_invoices(run.name), 1)
		self.assertEqual(self.statuses(run.name), {new: "Ready"})
		self.assertEqual(actions.find_invoices(run.name), 0)
		self.assertNotIn(other, self.rows(run.name))

	def test_drafts_that_are_left_are_counted(self):
		self.make_invoice(self.asha, "Installment II")
		run = frappe.get_doc(
			{"doctype": RUN, "company": COMPANY, "installment_type": "Installment II"}
		).insert()
		drafts = [self.make_invoice(self.bala, "Installment II", submit=False)]
		drafts.append(self.make_invoice(self.dinesh, "Installment II", submit=False))
		self.make_invoice(self.dinesh, "Installment III", submit=False)
		self.assertEqual(actions.get_state(run.name)["drafts"], 0)  # a run of chosen bills has no period
		run.update({"from_date": nowdate(), "to_date": nowdate()})
		run.save()
		self.assertEqual(actions.find_invoices(run.name), 1)
		self.assertEqual(actions.get_state(run.name)["drafts"], 2)

		frappe.get_doc("Sales Invoice", drafts[0]).submit()
		self.assertEqual(actions.find_invoices(run.name), 1)
		self.assertEqual(actions.get_state(run.name)["drafts"], 1)

	# ------------------------------------------------------------ request and mail

	def test_request_and_mail(self):
		invoice = self.make_invoice(self.asha)
		name = self.make_run(invoice)
		self.assertEqual(flt(self.rows(name)[invoice].amount), 1015)
		self.send(name)

		row = self.rows(name)[invoice]
		request = frappe.get_doc("Payment Request", row.payment_request)
		self.assertEqual(request.docstatus, 1)
		self.assertEqual((flt(request.grand_total), flt(request.without_charges)), (1015, 1000))
		self.assertEqual(getdate(request.expiry_date), getdate(add_days(nowdate(), 10)))
		self.assertEqual(request.print_format, "TermFee")
		self.assertEqual(request.email_to, "asha.a@example.com, asha.b@example.com")
		self.assertTrue(request.payment_url)

		mail = frappe.get_doc("Email Queue", row.email_queue)
		self.assertEqual(mail.status, "Not Sent")
		self.assertEqual(self.recipients(row), {"asha.a@example.com", "asha.b@example.com", OFFICE})
		self.assertIn("bill.pdf", mail.message)
		self.assertEqual(frappe.db.count("Email Queue", {"reference_name": request.name}), 1)

	def test_full_year_has_no_charge_although_the_company_adds_one(self):
		invoice = self.make_invoice(self.bala, "Full Year")
		name = self.make_run(invoice)
		self.send(name)
		request = frappe.get_doc("Payment Request", self.rows(name)[invoice].payment_request)
		self.assertEqual((flt(request.grand_total), flt(request.without_charges)), (1000, 0))
		self.assertEqual(request.print_format, "FY-FEE-PD")

	def test_each_kind_of_run_has_its_own_text(self):
		for title in ("Year", "Term"):
			frappe.get_doc(
				{
					"doctype": "Email Template",
					"name": f"_BILL28 {title}",
					"subject": title + " fees of {{ doc.student_name }}",
					"response": title + " {{ payment_url }}",
				}
			).insert()
		term, year = self.make_invoice(self.asha), self.make_invoice(self.bala, "Full Year")
		for name in actions.make_runs([term, year]):
			run = frappe.get_doc(RUN, name)
			title = "Year" if run.installment_type == "Full Year" else "Term"
			run.email_template = f"_BILL28 {title}"
			run.save()
			self.send(name)
			(row,) = self.rows(name).values()
			request = frappe.get_doc("Payment Request", row.payment_request)
			self.assertEqual(request.subject, f"{title} fees of {row.student_name}")
			self.assertTrue(request.get_message().startswith(f"{title} https://"))
			# The next run of this kind starts with the same text.
			defaults = actions.get_defaults(COMPANY, run.installment_type)
			self.assertEqual(defaults["email_template"], f"_BILL28 {title}")

	def test_nothing_to_pay(self):
		invoice = self.make_invoice(self.bala)
		self.pay(invoice, 1000)
		name = self.make_run(invoice)
		self.assertEqual(flt(self.rows(name)[invoice].amount), 0)
		self.send(name)
		request = frappe.get_doc("Payment Request", self.rows(name)[invoice].payment_request)
		self.assertEqual(flt(request.grand_total), 0)
		self.assertIn("Nothing to pay for Bala", request.get_message())

	def test_preview_and_test_mail_save_no_request(self):
		invoice = self.make_invoice(self.asha)
		name = self.make_run(invoice)
		mail = actions.preview(self.rows(name)[invoice].name)
		self.assertEqual(mail["to"], "asha.a@example.com, asha.b@example.com")
		self.assertIn(f"Pay {invoice} at #", mail["message"])
		before = frappe.db.count("Email Queue Recipient", {"recipient": "asha.a@example.com"})
		actions.send_test_mail(name)
		self.assertFalse(frappe.db.exists("Payment Request", {"reference_name": invoice}))
		self.assertEqual(
			frappe.db.count("Email Queue Recipient", {"recipient": "asha.a@example.com"}), before
		)
		self.assertEqual(self.statuses(name), {invoice: "Ready"})

	# ------------------------------------------------------------ nothing twice, nothing lost

	def test_second_run_makes_no_second_request(self):
		invoice = self.make_invoice(self.asha)
		first, second = self.make_run(invoice), self.make_run(invoice)
		self.send(first)
		self.send_quietly(second)
		self.assertEqual(self.statuses(second), {invoice: "Left Out"})
		self.assertIn("Already requested", self.rows(second)[invoice].reason)
		self.assertEqual(frappe.db.count("Payment Request", {"reference_name": invoice}), 1)

	def send_quietly(self, name):
		"""The job of a run that was started before the other one had made its request."""
		frappe.db.set_value(RUN, name, {"sending": 1, "sent_by": "Administrator", "status": "Sending"})
		self.work(name)

	def test_job_that_runs_twice_sends_once(self):
		invoice = self.make_invoice(self.asha)
		name = self.make_run(invoice)
		self.send(name)
		sending.send_invoice(frappe.get_doc(RUN, name), self.rows(name)[invoice].name)
		self.send_quietly(name)
		request = self.rows(name)[invoice].payment_request
		self.assertEqual(frappe.db.count("Payment Request", {"reference_name": invoice}), 1)
		self.assertEqual(frappe.db.count("Email Queue", {"reference_name": request}), 1)

	def test_job_that_stopped_after_the_request_goes_on_with_it(self):
		invoice = self.make_invoice(self.asha)
		name = self.make_run(invoice)
		with patch.object(sending, "queue_mail", side_effect=ValueError("stopped")):
			run, row = frappe.get_doc(RUN, name), self.rows(name)[invoice].name
			self.assertRaises(ValueError, sending.send_invoice, run, row)
		self.assertEqual(self.statuses(name), {invoice: "Ready"})
		self.send(name)
		self.assertEqual(self.statuses(name), {invoice: "Queued"})
		self.assertEqual(frappe.db.count("Payment Request", {"reference_name": invoice}), 1)

	def test_conflict_with_the_run_of_another_school_is_no_failure(self):
		invoices = [self.make_invoice(self.asha), self.make_invoice(self.bala)]
		name = self.make_run(*invoices)
		queue_mail, conflicts = sending.queue_mail, [frappe.QueryDeadlockError("1020")] * 2

		def queue(*args):
			if conflicts:
				raise conflicts.pop()
			return queue_mail(*args)

		with patch.object(transactions.time, "sleep"), patch.object(sending, "queue_mail", queue):
			self.send(name)
		self.assertEqual(self.statuses(name), dict.fromkeys(invoices, "Queued"))
		for invoice in invoices:
			self.assertEqual(frappe.db.count("Payment Request", {"reference_name": invoice}), 1)

	def test_unfinished_request_is_replaced_and_a_submitted_one_kept(self):
		invoice = self.make_invoice(self.asha)
		name = self.make_run(invoice)
		row = self.rows(name)[invoice].name
		draft = sending.build_request(frappe.get_doc(RUN, name), frappe.get_doc(ROW, row)).insert()
		frappe.db.set_value(ROW, row, "payment_request", draft.name)
		self.pay(invoice, 400)
		self.unfinished = [invoice]
		self.send(name)
		self.assertEqual(frappe.db.count("Payment Request", {"reference_name": invoice}), 1)
		request = frappe.get_doc("Payment Request", self.rows(name)[invoice].payment_request)
		self.assertEqual(flt(request.grand_total), 609)
		self.assertEqual(flt(frappe.db.get_value("Sales Invoice", invoice, "custom_net_payable")), 600)

		# The parent has this request. When the amount changes, staff decide.
		self.mail_result(self.rows(name)[invoice], "Error")
		sending.sync()
		self.pay(invoice, 500)
		self.failure = f"Request {request.name} is for 609.0, but the amount is 101.5 now. Cancel the request, then try again."
		actions.try_again(name)
		self.work(name)
		self.assertEqual(self.statuses(name), {invoice: "Failed"})

	def test_failure_stays_with_its_invoice(self):
		asha, bala = self.make_invoice(self.asha), self.make_invoice(self.bala)
		self.broken = [asha]
		name = self.make_run(asha, bala)
		self.send(name)
		rows = self.rows(name)
		self.assertEqual((rows[asha].status, rows[asha].reason), ("Failed", "printer is broken"))
		self.assertEqual(rows[bala].status, "Queued")
		# Without the PDF there is no request and no mail.
		self.assertFalse(rows[asha].payment_request)
		self.assertFalse(frappe.db.exists("Payment Request", {"reference_name": asha}))

		self.broken = []
		actions.try_again(name)
		self.work(name)
		self.assertEqual(self.statuses(name), {asha: "Queued", bala: "Queued"})

	def test_no_mail_without_payment_link(self):
		invoice = self.make_invoice(self.asha)
		name = self.make_run(invoice)
		self.failure = "No payment link could be made: check the Payment Gateway Account."
		with patch.object(CustomPaymentRequest, "get_payment_url", lambda request: None):
			self.send(name)
		row = self.rows(name)[invoice]
		self.assertEqual((row.status, row.reason, row.email_queue), ("Failed", self.failure, None))

	def test_run_stops_when_nothing_works(self):
		invoices = [self.make_invoice(student) for student in (self.asha, self.bala, self.dinesh)]
		self.broken = invoices
		name = self.make_run(*invoices)
		with patch.object(sending, "MAX_FAILURES", 2):
			self.send(name)
		self.assertEqual(sorted(self.statuses(name).values()), ["Failed", "Failed", "Ready"])
		self.assertEqual(frappe.db.get_value(RUN, name, ["status", "sending"]), ("Needs Attention", 0))
		self.assertTrue(frappe.db.exists("Notification Log", {"document_name": name}))

	def test_stop(self):
		asha, bala = self.make_invoice(self.asha), self.make_invoice(self.bala)
		name = self.make_run(asha, bala)
		actions.send(name)
		self.assertEqual(frappe.db.get_value(RUN, name, "status"), "Sending")
		actions.stop(name)
		self.work(name)
		self.assertEqual(self.statuses(name), {asha: "Ready", bala: "Ready"})
		self.assertEqual(frappe.db.get_value(RUN, name, "status"), "Draft")

	def test_invoice_with_a_debit_booked_against_it(self):
		invoice = self.make_invoice(self.asha)
		doc = frappe.get_doc("Sales Invoice", invoice)
		frappe.get_doc(
			{
				"doctype": "GL Entry",
				"name": "_test-bill-28",
				"company": COMPANY,
				"posting_date": nowdate(),
				"account": doc.debit_to,
				"party_type": "Customer",
				"party": doc.customer,
				"debit": 50,
				"against_voucher_type": "Sales Invoice",
				"against_voucher": invoice,
				"voucher_type": "Journal Entry",
				"voucher_no": "_test",
			}
		).db_insert()
		frappe.db.set_value("Sales Invoice", invoice, "outstanding_amount", 1050)
		name = self.make_run(invoice)
		self.send(name)
		self.assertEqual(self.statuses(name), {invoice: "Queued"})

	def test_nothing_is_added_while_sending(self):
		"""What gets ready while the job runs would go out without anybody confirming it."""
		asha, bala, late = (self.make_invoice(s) for s in (self.asha, self.bala, self.chitra))
		name = self.make_run(asha, bala, late)
		self.assertEqual(self.statuses(name)[late], "Held")
		rows = self.rows(name)
		actions.leave_out([rows[bala].name], "Not now")
		actions.send(name)

		run = frappe.get_doc(RUN, name)
		run.add_gateway_charge = 0
		for action in (
			run.save,
			lambda: actions.find_invoices(name),
			lambda: actions.check_again(name),
			lambda: actions.try_again(name),
			lambda: actions.send(name),
			lambda: actions.put_back([rows[bala].name]),
			lambda: actions.send_anyway([rows[late].name]),
		):
			self.assertRaisesRegex(frappe.ValidationError, "is sending", action)

		actions.leave_out([rows[asha].name], "The parent has called")
		self.work(name)
		self.assertEqual(self.statuses(name), {asha: "Left Out", bala: "Left Out", late: "Held"})
		self.assertFalse(frappe.db.exists("Payment Request", {"reference_name": ["in", [asha, bala, late]]}))

	# ------------------------------------------------------------ what became of the mails

	def test_result_of_the_mails(self):
		asha, bala = self.make_invoice(self.asha), self.make_invoice(self.bala)
		name = self.make_run(asha, bala)
		self.send(name)
		rows = self.rows(name)
		self.mail_result(rows[bala], "Sent", ["bala@example.com", OFFICE])
		self.mail_result(
			rows[asha], "Error", ["asha.b@example.com"], "Traceback\nRefused: 550 unknown user\n"
		)
		sending.sync()

		after = self.rows(name)
		self.assertEqual(after[bala].status, "Sent")
		self.assertTrue(after[bala].sent_on)
		self.assertEqual(after[asha].status, "Failed")
		self.assertIn("asha.a@example.com", after[asha].reason)
		self.assertIn("550 unknown user", after[asha].reason)
		self.assertNotIn("asha.b@example.com", after[asha].reason)
		self.assertEqual(frappe.db.get_value(RUN, name, "status"), "Needs Attention")
		self.assertTrue(
			frappe.db.exists("Notification Log", {"document_name": name, "for_user": "Administrator"})
		)

		# The office corrects the address: only the parent who has nothing yet gets the mail.
		self.set_address(self.asha, "asha.new@example.com")
		actions.try_again(name)
		self.work(name)
		row = self.rows(name)[asha]
		self.assertEqual(row.status, "Queued")
		self.assertNotEqual(row.email_queue, rows[asha].email_queue)
		self.assertEqual(self.recipients(row), {"asha.new@example.com", OFFICE})
		self.assertEqual(row.payment_request, rows[asha].payment_request)

		self.mail_result(row, "Sent")
		sending.sync()
		run = frappe.get_doc(RUN, name)
		self.assertEqual((run.status, run.total, run.sent), ("Completed", 2, 2))

	def test_refused_address_is_named_with_the_ones_behind_it(self):
		invoice = self.make_invoice(self.asha)
		name = self.make_run(invoice)
		self.send(name)
		error = "Traceback\nsmtplib.SMTPRecipientsRefused: {'asha.a@example.com': (550, b'unknown user')}\n"
		self.mail_result(self.rows(name)[invoice], "Error", [OFFICE], error)
		sending.sync()
		self.assertEqual(
			self.rows(name)[invoice].reason,
			"The mail server refused asha.a@example.com. Correct it in Guardian, then use Try Again. "
			"Not sent yet because of it: asha.b@example.com.",
		)

	def test_amount_is_what_goes_out(self):
		ready, held = self.make_invoice(self.asha), self.make_invoice(self.bala)
		self.set_address(self.bala, "bala@gamil.com")
		name = self.make_run(ready, held)
		self.assertEqual(self.statuses(name), {ready: "Ready", held: "Held"})
		amount = self.rows(name)[ready].amount
		self.assertGreater(amount, 0)
		self.assertEqual(frappe.db.get_value(RUN, name, "amount"), amount)
		self.assertEqual(actions.get_state(name)["ready_amount"], amount)

	def test_deleted_mail_record_is_not_taken_for_sent(self):
		invoice = self.make_invoice(self.bala)
		name = self.make_run(invoice)
		self.send(name)
		frappe.db.delete("Email Queue", {"name": self.rows(name)[invoice].email_queue})
		sending.sync()
		self.assertEqual(self.statuses(name), {invoice: "Failed"})

	def test_run_is_complete_only_when_every_row_is_settled(self):
		asha, chitra = self.make_invoice(self.asha), self.make_invoice(self.chitra)
		name = self.make_run(asha, chitra)
		self.send(name)
		self.mail_result(self.rows(name)[asha], "Sent")
		sending.sync()
		self.assertEqual(frappe.db.get_value(RUN, name, "status"), "Needs Attention")

		held = [self.rows(name)[chitra].name]
		self.assertRaises(frappe.ValidationError, actions.leave_out, held, " ")
		actions.leave_out(held, "Handed over on paper")
		self.assertEqual(self.rows(name)[chitra].reason, "Handed over on paper")
		self.assertEqual(frappe.db.get_value(RUN, name, "status"), "Completed")
		actions.put_back(held)
		self.assertEqual(self.statuses(name)[chitra], "Held")
		# What was sent cannot be left out.
		self.assertRaises(frappe.ValidationError, actions.leave_out, [self.rows(name)[asha].name], "Mistake")

	# ------------------------------------------------------------ rights and proof

	def test_sending_needs_the_right_to_submit_requests(self):
		name = self.make_run(self.make_invoice(self.asha))
		user = "clerk28@example.com"
		if not frappe.db.exists("User", user):
			frappe.get_doc(
				{"doctype": "User", "email": user, "first_name": "Clerk", "send_welcome_email": 0}
			).insert()
		invoice = next(iter(self.rows(name)))
		frappe.set_user(user)
		self.assertRaises(frappe.PermissionError, actions.make_runs, [invoice])
		self.assertRaises(frappe.PermissionError, actions.send, name)
		self.assertRaises(frappe.PermissionError, actions.get_state, name)

		frappe.set_user("Administrator")
		frappe.get_doc("User", user).add_roles("Accounts User")
		frappe.set_user(user)
		actions.check_again(name)
		self.assertRaises(frappe.PermissionError, actions.send, name)

	def test_run_with_requests_stays_as_proof(self):
		invoice = self.make_invoice(self.asha)
		draft, sent = self.make_run(invoice), self.make_run(invoice)
		self.send(sent)
		frappe.delete_doc(RUN, draft)
		self.assertFalse(frappe.db.exists(ROW, {"bill_run": draft}))
		self.assertRaises(frappe.ValidationError, frappe.delete_doc, RUN, sent)

	def test_amount_check_works_with_older_and_newer_erpnext(self):
		"""UPG-01: ERPNext after 15.65 passes the document to the check. Without it no request could be saved."""
		invoice = frappe.get_doc("Sales Invoice", self.make_invoice(self.bala))
		request = sending.build_payment_request(
			{"dt": invoice.doctype, "dn": invoice.name, "party_type": "Customer", "party": invoice.customer}
		)
		request.validate_payment_request_amount()
		request.validate_payment_request_amount(invoice)

	def test_single_request_logs_no_false_failure(self):
		"""BILL-26: each mail of a single request was logged as failed, because of a field that does not exist."""
		invoice = frappe.get_doc("Sales Invoice", self.make_invoice(self.bala))
		self.unfinished = [invoice.name]  # v16 mails before the request is written as submitted
		request = sending.build_payment_request(
			{"dt": invoice.doctype, "dn": invoice.name, "party_type": "Customer", "party": invoice.customer}
		)
		request.insert()
		with patch.object(frappe, "sendmail") as sendmail, patch.object(frappe, "log_error") as log_error:
			request.submit()
		sendmail.assert_called_once()
		log_error.assert_not_called()
