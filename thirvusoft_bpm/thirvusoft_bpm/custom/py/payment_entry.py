import frappe
from frappe import _, throw
from frappe.utils.background_jobs import enqueue
from erpnext.accounts.party import get_party_account
from hrms.overrides.employee_payment_entry import EmployeePaymentEntry



class CustomPayment(EmployeePaymentEntry):
    def validate_transaction_reference(self):
        bank_account = self.paid_to if self.payment_type == "Receive" else self.paid_from
        bank_account_type = frappe.db.get_value("Account", bank_account, "account_type")

        # if bank_account_type == "Bank":
        # 	if not self.reference_no or not self.reference_date:
        # 		frappe.throw(_("Reference No and Reference Date is mandatory for Bank transaction"))
    
def set_liability_account(self):
	# Auto setting liability account should only be done during 'draft' status
	if self.docstatus > 0 or self.payment_type == "Internal Transfer":
		return

	self.book_advance_payments_in_separate_party_account = False

	if self.party_type not in ("Customer", "Supplier"):
		self.is_opening = "No"
		return

	# Only apply logic if Customer Group is 'Student'
	if self.party_type == "Customer":
		customer_group = frappe.db.get_value("Customer", self.party, "customer_group")
		if customer_group != "Student":
			self.is_opening = "No"
			return

	# Company setting check
	if not frappe.db.get_value(
		"Company", self.company, "book_advance_payments_in_separate_party_account"
	):
		self.is_opening = "No"
		return

	# Important to set this flag for the gl building logic to work properly
	self.book_advance_payments_in_separate_party_account = True

	account_type = frappe.get_value(
		"Account", {"name": self.party_account, "company": self.company}, "account_type"
	)

	if (account_type == "Payable" and self.party_type == "Customer") or (
		account_type == "Receivable" and self.party_type == "Supplier"
	):
		self.is_opening = "No"
		return

	if self.references:
		allowed_types = frozenset(["Sales Order", "Purchase Order"])
		reference_types = set([x.reference_doctype for x in self.references])

		# If there are references other than `allowed_types`, treat this as a normal payment entry
		if reference_types - allowed_types:
			self.book_advance_payments_in_separate_party_account = False
			self.is_opening = "No"
			return

	accounts = get_party_account(self.party_type, self.party, self.company, include_advance=True)

	liability_account = accounts[1] if len(accounts) > 1 else None
	fieldname = (
		"default_advance_received_account"
		if self.party_type == "Customer"
		else "default_advance_paid_account"
	)

	if not liability_account:
		throw(
			_("Please set default {0} in Company {1}").format(
				frappe.bold(frappe.get_meta("Company").get_label(fieldname)), frappe.bold(self.company)
			)
		)

	self.set(self.party_account_field, liability_account)

	frappe.msgprint(
		_(
			"Book Advance Payments as Liability option is chosen. Paid From account changed from {0} to {1}."
		).format(
			frappe.bold(self.party_account),
			frappe.bold(liability_account),
		),
		alert=True,
	)


def update_letter_head(doc,event):
    doc.letter_head = frappe.get_value('Payment Letter Head',{'parent':doc.company,'party_type':doc.party_type},'letter_head')
    

def on_submit(doc, method=None):
    send_payment_mail(doc)


import frappe
from frappe.utils.background_jobs import enqueue
from frappe import _, throw

def send_payment_mail(doc, method=None):
    # Fetch Payment Gateway Account using the company
    payment_gateway_account = frappe.db.get_value(
        "Payment Gateway Account",
        {"company": doc.company},
        ["name", "confirmation_message"],
        as_dict=True
    )

    if not payment_gateway_account:
        frappe.log_error(f"Payment Gateway Account not found for company {doc.company}", "send_payment_mail")
        return  # Exit if no gateway settings exist

    # Fetch Email Recipients
    student_email = frappe.get_value("Student", doc.party, "student_email_id")
    guardian_emails = frappe.db.sql("""
        SELECT g.email_address as guardian_email 
        FROM `tabStudent Guardian` sg
        JOIN `tabGuardian` g ON sg.guardian = g.name
        WHERE sg.parent = %s
        GROUP BY g.name
    """, (doc.party,), as_dict=True)

    guardian_email_list = [entry["guardian_email"] for entry in guardian_emails if entry["guardian_email"]]

    # Prepare email recipients
    recipients = guardian_email_list if guardian_email_list else []
    if not recipients:
        return  # Exit if no valid emails found

    # ✅ Add BCC email from Company
    bcc_email = frappe.db.get_value("Company", doc.company, "default_email")
    bcc_list = [bcc_email] if bcc_email else []

    # Set Subject and Message
    subject = _("Thanks for Payment - Payment Entry {0}").format(doc.name)
    message = _("We acknowledge the receipt of {0} paid by you.").format(doc.paid_amount)

    # ✅ Get Print Format ONLY from Company Doctype
    print_format = frappe.db.get_value("Company", doc.company, "custom_payment_print_format") or doc.meta.default_print_format or "Standard"

    try:
        attachments = [
            frappe.attach_print(
                doc.doctype,
                doc.name,
                doc=doc,
                print_format=print_format,
                letterhead=doc.letter_head or None
            )
        ]
    except Exception as e:
        frappe.log_error(f"Failed to generate attachment for {doc.name}: {str(e)}", "send_payment_mail")
        attachments = []

    # ✅ Include BCC in email arguments
    email_args = {
        "recipients": recipients,
        "bcc": bcc_list,  # Add BCC
        "sender": None,
        "subject": subject,
        "message": message,
        "now": True,
        "attachments": attachments,
    }

    # Enqueue email sending
    try:
        enqueue(method=frappe.sendmail, queue="short", timeout=300, is_async=True, **email_args)
    except Exception as e:
        frappe.log_error(f"Failed to send email for {doc.name}: {str(e)}", "send_payment_mail")


import frappe
from frappe import _
from erpnext.accounts.doctype.payment_entry.payment_entry import (
    PaymentEntry as BasePaymentEntry,
    get_party_account,
)

# import frappe
# from frappe import _
# from erpnext.accounts.doctype.payment_entry.payment_entry import (
#     PaymentEntry as BasePaymentEntry,
#     get_party_account,
# )
# from hrms.overrides.employee_payment_entry import EmployeePaymentEntry


# class CustomPaymentEntry(EmployeePaymentEntry, BasePaymentEntry):
#     """Custom Payment Entry that combines ERPNext PaymentEntry + EmployeePaymentEntry + Student logic"""

#     def set_liability_account(self):
#         # Handle Internal Transfer and submitted docs as per ERPNext
#         if self.docstatus > 0 or self.payment_type == "Internal Transfer":
#             return super().set_liability_account()

#         # Only apply custom logic if Customer Group is 'Student'
#         if self.party_type == "Customer":
#             customer_group = frappe.db.get_value("Customer", self.party, "customer_group")
#             if customer_group == "Student":
#                 return self._set_student_liability_account()

#         # For everything else → fallback to ERPNext/Employee logic
#         return super().set_liability_account()

#     def _set_student_liability_account(self):
#         """Custom logic for Student Customers only"""

#         self.book_advance_payments_in_separate_party_account = False

#         if not frappe.db.get_value(
#             "Company", self.company, "book_advance_payments_in_separate_party_account"
#         ):
#             self.is_opening = "No"
#             return

#         # Important to set this flag for GL building logic
#         self.book_advance_payments_in_separate_party_account = True

#         account_type = frappe.get_value(
#             "Account", {"name": self.party_account, "company": self.company}, "account_type"
#         )

#         if account_type == "Payable":
#             self.is_opening = "No"
#             return

#         # For Student customers we only allow Sales Order references
#         if self.references:
#             allowed_types = frozenset(["Sales Order"])
#             reference_types = {x.reference_doctype for x in self.references}

#             # If there are references other than allowed, treat as normal PE
#             if reference_types - allowed_types:
#                 self.book_advance_payments_in_separate_party_account = False
#                 self.is_opening = "No"
#                 return

#         accounts = get_party_account(
#             self.party_type, self.party, self.company, include_advance=True
#         )
#         liability_account = accounts[1] if len(accounts) > 1 else None

#         fieldname = "default_advance_received_account"

#         if not liability_account:
#             frappe.throw(
#                 _("Please set default {0} in Company {1}").format(
#                     frappe.bold(frappe.get_meta("Company").get_label(fieldname)),
#                     frappe.bold(self.company),
#                 )
#             )

#         self.set(self.party_account_field, liability_account)

#         frappe.msgprint(
#             _(
#                 "Book Advance Payments as Liability option is chosen. "
#                 "Paid From account changed from {0} to {1}."
#             ).format(
#                 frappe.bold(self.party_account),
#                 frappe.bold(liability_account),
#             ),
#             alert=True,
#         )

import frappe
from frappe import _
from erpnext.accounts.doctype.payment_entry.payment_entry import (
    PaymentEntry as BasePaymentEntry,
    get_party_account,
)


class CustomPaymentEntry(EmployeePaymentEntry, BasePaymentEntry):
    def set_liability_account(self):
        # Skip if submitted or internal transfer
        if self.docstatus > 0 or self.payment_type == "Internal Transfer":
            return

        # Handle EMPLOYEE separately — don’t use Customer/Supplier logic
        if self.party_type == "Employee":
            # Use ERPNext’s standard Employee logic
            return super(EmployeePaymentEntry, self).set_liability_account()

        self.book_advance_payments_in_separate_party_account = False

        # Only Customer or Supplier logic below
        if self.party_type not in ("Customer", "Supplier"):
            self.is_opening = "No"
            return

        # Custom rule: apply special logic only for Student Customers
        if self.party_type == "Customer":
            customer_group = frappe.db.get_value("Customer", self.party, "customer_group")
            if customer_group != "Student":
                self.is_opening = "No"
                return

        # Company setting must allow separate advance accounts
        if not frappe.db.get_value(
            "Company", self.company, "book_advance_payments_in_separate_party_account"
        ):
            self.is_opening = "No"
            return

        self.book_advance_payments_in_separate_party_account = True

        account_type = frappe.get_value(
            "Account", {"name": self.party_account, "company": self.company}, "account_type"
        )

        if (account_type == "Payable" and self.party_type == "Customer") or (
            account_type == "Receivable" and self.party_type == "Supplier"
        ):
            self.is_opening = "No"
            return

        if self.references:
            allowed_types = frozenset([
                "Sales Order",
                "Purchase Order"
            ])
            reference_types = {x.reference_doctype for x in self.references}

            if reference_types - allowed_types:
                self.book_advance_payments_in_separate_party_account = False
                self.is_opening = "No"
                return

        accounts = get_party_account(
            self.party_type, self.party, self.company, include_advance=True
        )
        liability_account = accounts[1] if len(accounts) > 1 else None

        fieldname = (
            "default_advance_received_account"
            if self.party_type == "Customer"
            else "default_advance_paid_account"
        )

        if not liability_account:
            frappe.throw(
                _("Please set default {0} in Company {1}").format(
                    frappe.bold(frappe.get_meta("Company").get_label(fieldname)),
                    frappe.bold(self.company),
                )
            )

        old_account = self.party_account
        self.set(self.party_account_field, liability_account)

        frappe.msgprint(
            _(
                "Book Advance Payments as Liability option is chosen. "
                "Party account changed from {0} to {1}."
            ).format(
                frappe.bold(old_account),
                frappe.bold(liability_account),
            ),
            alert=True,
        )
