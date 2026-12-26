# put this at top of file (single import block)
import frappe
from frappe import _
from frappe.utils import flt, nowdate

from erpnext.accounts.doctype.payment_request.payment_request import (
    PaymentRequest,
    get_existing_payment_request_amount,
    get_amount,
    get_gateway_details,
    get_dummy_message,
    get_party_bank_account,
)
#from erpnext.accounts.party import get_party_account, get_party_bank_account as party_bank_account
from erpnext.accounts.doctype.accounting_dimension.accounting_dimension import get_accounting_dimensions

from thirvusoft_bpm.thirvusoft_bpm.custom.py import full_year


def is_for_full_year_order(request):
    return request.reference_doctype == "Sales Order" and bool(
        request.reference_name
        and frappe.db.get_value("Sales Order", request.reference_name, "custom_installment_type")
        == full_year.FULL_YEAR
    )


# --- Custom class ---
class CustomPaymentRequest(PaymentRequest):
    def validate_payment_request_amount(self, *args):  # ERPNext v16 passes the document
        if not is_for_full_year_order(self):  # there, previous dues come on top of the order
            super().validate_payment_request_amount(*args)

    def validate(self):
        # keep base validations
        super().validate()

        # for Sales Invoice (and the Full Year order, BILL-22) reference only when new
        if self.is_new() and (
            (self.reference_doctype == "Sales Invoice" and self.reference_name) or is_for_full_year_order(self)
        ):
            # Prefer to call ERPNext's updated setter if present
            try:
                # In v15 some logic moved — calling parent's missing-values helper to be safe
                if hasattr(super(), "set_missing_values"):
                    super().set_missing_values()
            except Exception:
                # fallback to your custom gateway setter
                pass

            # call the custom setter (now defined as a real method)
            self.set_gateway_account()

    def get_message(self):
        """return message with payment gateway link"""
        if self.party_type == 'Student':
            context = {
                "doc": frappe.get_doc(self.reference_doctype, self.reference_name),
                "payment_url": self.payment_url,
                'student_balance': getattr(self, "student_balance", None),
                'virtual_account': frappe.get_value('Student', self.party, 'virtual_account') or "--"
            }
        elif self.party_type == 'Customer':
            context = {
                "doc": frappe.get_doc(self.reference_doctype, self.reference_name),
                "payment_url": self.payment_url,
                'student_balance': getattr(self, "student_balance", None),
            }
            if is_for_full_year_order(self):
                full_year.prepare_for_mail(context["doc"])
            context["virtual_account"] = context["doc"].get("virtual_account") or "--"
        else:
            context = {
                "doc": frappe.get_doc(self.reference_doctype, self.reference_name),
                "payment_url": self.payment_url,
                'student_balance': getattr(self, "student_balance", None),
            }

        if self.message:
            return frappe.render_template(self.message, context)
        return None

    def send_email(self):
        """Send Payment Request email with customer email + company default_email in BCC"""

        # --------------------------
        # 1️⃣ Identify Company
        # --------------------------
        company = None

        if self.reference_doctype == "Fees":
            company = frappe.db.get_value("Fees", self.reference_name, "company")
        elif self.reference_doctype in ("Sales Invoice", "Sales Order"):
            company = frappe.db.get_value(self.reference_doctype, self.reference_name, "company")

        if not company:
            frappe.throw("Company not found for Payment Request")

        # --------------------------
        # 2️⃣ Get Company BCC Email
        # --------------------------
        bcc_email = frappe.db.get_value("Company", company, "default_email")

        if not bcc_email:
            frappe.throw(f"DEFAULT EMAIL NOT SET in Company: {company}")

        # --------------------------
        # 3️⃣ Build RECIPIENT LIST
        # --------------------------
        recipient_list = []

        if self.email_to:
            for r in self.email_to.split(","):
                if r.strip():
                    recipient_list.append(r.strip())

        # Add company finance email as BCC only (NOT as main recipient)
        bcc_list = [bcc_email]

        # -----------------------------------
        # Remove duplicates / safety cleanup
        # -----------------------------------
        recipient_list = list(set(recipient_list))
        bcc_list = list(set(bcc_list))

        if not recipient_list:
            frappe.throw("No valid customer email found in Payment Request")

        # --------------------------
        # 4️⃣ Build Email
        # --------------------------
        subject = self.subject
        message = self.get_message()   # REAL MESSAGE, not test text

        attachments = []
        if not self.bulk_transaction:
            try:
                attachments = [
                    frappe.attach_print(
                        self.reference_doctype,
                        self.reference_name,
                        file_name=self.reference_name,
                        print_format=self.print_format,
                    )
                ]
            except Exception as e:
                frappe.log_error(
                    f"Attachment generation failed for {self.name}: {str(e)}",
                    "PaymentRequest Email"
                )

        email_args = {
            "recipients": recipient_list,
            "bcc": bcc_list,
            "subject": subject,
            "message": message,
            "attachments": attachments,
            "now": True,
            "reference_doctype": self.doctype,
            "reference_name": self.name,
        }

        # --------------------------
        # 5️⃣ Send Email
        # --------------------------
        try:
            frappe.sendmail(**email_args)

        except Exception as e:
            frappe.log_error(
                f"FAILED to send Payment Request email {self.name}: {str(e)}",
                "PaymentRequest Email"
            )

        frappe.db.commit()


    def set_gateway_account(self):
        """Find and set Payment Gateway Account for the reference company's Payment Gateway Account"""
        reference_company = frappe.db.get_value(self.reference_doctype, self.reference_name, "company")

        if not reference_company:
            frappe.throw(_("Company not found for {0}: {1}").format(self.reference_doctype, self.reference_name))

        # Verify accounts and select first matching for that company
        payment_gateway_account_doc = frappe.get_all(
            "Payment Gateway Account",
            filters={"company": reference_company},
            fields=["name", "payment_account", "message"],
            order_by="creation ASC",
            limit=1
        )

        if not payment_gateway_account_doc:
            frappe.throw(_("No Payment Gateway Account found for company {0}").format(reference_company))

        payment_gateway_account = payment_gateway_account_doc[0].name
        payment_account = payment_gateway_account_doc[0].payment_account
        message = payment_gateway_account_doc[0].message


        # Assign to current doc
        self.company = reference_company
        self.payment_gateway_account = payment_gateway_account
        self.payment_account = payment_account
        if not self.flags.keep_message:  # a Bill Run brings its own text
            self.message = message or ""
        # Note: in v15 you don't need to call set_payment_gateway_details (deprecated)





    # def validate_payment_request_amount(self):
    #     existing_payment_request_amount = flt(
    #         get_existing_payment_request_amount(self.reference_doctype, self.reference_name)
    #     )

    #     ref_doc = frappe.get_doc(self.reference_doctype, self.reference_name)
    #     if not hasattr(ref_doc, "order_type") or ref_doc.order_type != "Shopping Cart":
    #         ref_amount = get_amount(ref_doc, self.payment_account)

    #         if self.reference_doctype not in ["Sales Invoice","Fees"] and existing_payment_request_amount + flt(self.grand_total) > ref_amount:
    #             frappe.throw(
    #                 _("Total Payment Request amount cannot be greater than {0} amount").format(
    #                     self.reference_doctype
    #                 )
    #             )    


from erpnext.accounts.doctype.payment_request.payment_request import PaymentRequest

def custom_validate_payment_request_amount(self):
    if self.reference_doctype and self.reference_name:
        ref_doc = frappe.get_doc(self.reference_doctype, self.reference_name)
        existing_payment_request_amount = get_existing_payment_request_amount(ref_doc)

    ref_doc = frappe.get_doc(self.reference_doctype, self.reference_name)
    if not hasattr(ref_doc, "order_type") or ref_doc.order_type != "Shopping Cart":
        ref_amount = get_amount(ref_doc, self.payment_account)

        if self.reference_doctype not in ["Sales Invoice", "Fees"] and existing_payment_request_amount + flt(self.grand_total) > ref_amount:
            frappe.msgprint(
                _("Note: Total Payment Request amount exceeds {0} amount. Please verify if this is intentional.").format(
                    self.reference_doctype
                )
            )

# Monkey patch
PaymentRequest.validate_payment_request_amount = custom_validate_payment_request_amount





def get_advance_entries(doc,event):
    # if doc.party_type == "Student" and doc.party and frappe.db.get_value('Student',doc.party,'virtual_account'):
    #     doc.virtual_account  = frappe.db.get_value('Student',doc.party,'virtual_account')
    if doc.reference_doctype == 'Fees' and doc.reference_name:
        fees = frappe.get_doc('Fees',doc.reference_name)
        gl_entry = frappe.get_all('GL Entry',{'debit':['>',0],'is_cancelled':0,'credit':0,'party_type':doc.party_type,'party':doc.party,'against_voucher':doc.reference_name,'voucher_no':['!=',doc.reference_name]},['account','debit'])
        doc.advance_payments = []
        doc.total_advance_payment = 0
        fees.advance_payments = []
        fees.total_advance_payment = 0
        for entry in gl_entry:
            doc.append('advance_payments',{
                'account':entry['account'],
                'amount':entry['debit']
            })
            fees.append('advance_payments',{
                'account':entry['account'],
                'amount':entry['debit']
            })
            doc.total_advance_payment += entry['debit']
            fees.total_advance_payment += entry['debit']
        fees.save()
        invoice_doc = fees
    elif doc.reference_doctype == 'Sales Invoice' and doc.reference_name:
        invoice = frappe.get_doc('Sales Invoice',doc.reference_name)
        gl_entry = frappe.get_all('GL Entry',{'debit':['>',0],'is_cancelled':0,'credit':0,'party_type':doc.party_type,'party':doc.party,'against_voucher':doc.reference_name,'voucher_no':['!=',doc.reference_name]},['account','debit'])
        doc.advance_payments = []
        doc.total_advance_payment = 0
        # Only the old Fees have this table: without the check such an invoice could never get a request (BILL-28).
        has_table = invoice.meta.has_field('advance_payments')
        if has_table:
            invoice.advance_payments = []
        invoice.total_advance_payment = 0
        for entry in gl_entry:
            doc.append('advance_payments',{
                'account':entry['account'],
                'amount':entry['debit']
            })
            if has_table:
                invoice.append('advance_payments',{
                    'account':entry['account'],
                    'amount':entry['debit']
                })
            doc.total_advance_payment += entry['debit']
            invoice.total_advance_payment += entry['debit']
        invoice.save()
        invoice_doc = invoice

    
    for_order = is_for_full_year_order(doc)
    if for_order:
        invoice_doc = frappe._dict(company=doc.company)
    if doc.reference_doctype  in  ["Sales Invoice","Fees"] or for_order:
        # A Bill Run decides itself whether the gateway charge is added, else the Company does.
        add_charge = doc.flags.gateway_charge
        if add_charge is None and not for_order:  # Full Year links carry no charge
            add_charge = frappe.db.get_value('Company',invoice_doc.company,'charges_applicable')
        #1.5 discount percentage
        if doc.grand_total > 0 and add_charge and not doc.without_charges:
            doc.without_charges = doc.grand_total
            doc.grand_total =  ( doc.without_charges * (frappe.db.get_value('Company',invoice_doc.company,'razorpay_charges')/100)) + doc.without_charges
        elif doc.grand_total > 0 and not add_charge and doc.without_charges:
            doc.grand_total =  doc.without_charges
        #Non Payment Message
        if doc.flags.keep_message:
            pass
        elif doc.grand_total <= 0 and doc.payment_gateway_account:
            doc.message = frappe.db.get_value('Payment Gateway Account',doc.payment_gateway_account,'non_payment_message')
        elif doc.bulk_transaction:
            doc.message = frappe.db.get_value('Payment Gateway Account',doc.payment_gateway_account,'default_message_for_bulk_payment_remainder')


# def background_submit(doc,event):
#     global submit
#     if not submit:
#         frappe.msgprint('Submission has been moved to Background.. Kindly check after some time..')
#         submit = True
#     frappe.enqueue(whatsapp_message, doc=doc, queue="long")
# def custom_get_amount(ref_doc, payment_account=None):
#     """get amount based on doctype"""
#     dt = ref_doc.doctype
#     if dt in ["Sales Order", "Purchase Order"]:
#         grand_total = flt(ref_doc.rounded_total) or flt(ref_doc.grand_total)
#     elif dt in ["Purchase Invoice"]:
#         if not ref_doc.get("is_pos"):
#             if ref_doc.party_account_currency == ref_doc.currency:
#                 grand_total = flt(ref_doc.grand_total)
#             else:
#                 grand_total = flt(ref_doc.base_grand_total) / ref_doc.conversion_rate
#         elif dt == "POS Invoice":
#             for pay in ref_doc.payments:
#                 if pay.type == "Phone" and pay.account == payment_account:
#                     grand_total = pay.amount
#                     break
#     elif dt == "Fees":
#         grand_total = ref_doc.outstanding_amount

#     elif dt == "Sales Invoice":
#         # grand_total = ref_doc.outstanding_amount
#         return ref_doc.custom_net_payable

#     if grand_total > 0:
#         return grand_total
#     else:
#         frappe.throw(_("Payment Entry is already created"))
def custom_get_amount(ref_doc, payment_account=None):
    """Get amount based on doctype, ensuring custom_net_payable is used when applicable."""
    dt = ref_doc.doctype

    if dt == "Sales Invoice":
        custom_amount = flt(ref_doc.get("custom_net_payable", 0))
        if custom_amount != 0:
            return custom_amount  # Use custom_net_payable if it exists
        return flt(ref_doc.get("outstanding_amount", 0))  # Default to outstanding amount

    elif dt in ["Sales Order", "Purchase Order"]:
        return flt(ref_doc.rounded_total) or flt(ref_doc.grand_total)

    elif dt == "Purchase Invoice":
        if not ref_doc.get("is_pos"):
            if ref_doc.party_account_currency == ref_doc.currency:
                return flt(ref_doc.grand_total)
            return flt(ref_doc.base_grand_total) / ref_doc.conversion_rate
        elif dt == "POS Invoice":
            for pay in ref_doc.payments:
                if pay.type == "Phone" and pay.account == payment_account:
                    return pay.amount

    elif dt == "Fees":
        return flt(ref_doc.outstanding_amount)

    frappe.throw(_("Payment Entry is already created or no payable amount available"))






# @frappe.whitelist(allow_guest=True)
# def custom_make_payment_request(**args):
#     """Make payment request"""

#     args = frappe._dict(args)

#     ref_doc = frappe.get_doc(args.dt, args.dn)
#     gateway_account = get_gateway_details(args) or frappe._dict()

#     grand_total = custom_get_amount(ref_doc, gateway_account.get("payment_account"))

#     if args.loyalty_points and args.dt == "Sales Order":
#         from erpnext.accounts.doctype.loyalty_program.loyalty_program import validate_loyalty_points

#         loyalty_amount = validate_loyalty_points(ref_doc, int(args.loyalty_points))
#         frappe.db.set_value(
#             "Sales Order", args.dn, "loyalty_points", int(args.loyalty_points), update_modified=False
#         )
#         frappe.db.set_value("Sales Order", args.dn, "loyalty_amount", loyalty_amount, update_modified=False)
#         grand_total = grand_total - loyalty_amount

#     bank_account = (
#         get_party_bank_account(args.get("party_type"), args.get("party")) if args.get("party_type") else ""
#     )

#     draft_payment_request = frappe.db.get_value(
#         "Payment Request",
#         {"reference_doctype": args.dt, "reference_name": args.dn, "docstatus": 0},
#     )

#     # existing_payment_request_amount = get_existing_payment_request_amount(args.dt, args.dn)
#     # ref_doc = frappe.get_doc(args.dt, args.dn)
#     existing_payment_request_amount = get_existing_payment_request_amount(ref_doc)
#     ref_doc = frappe.get_doc(args.dt, args.dn)

#     if existing_payment_request_amount:
#         grand_total -= existing_payment_request_amount

#     if draft_payment_request:
#         frappe.db.set_value(
#             "Payment Request", draft_payment_request, "grand_total", grand_total, update_modified=False
#         )
#         pr = frappe.get_doc("Payment Request", draft_payment_request)
#     else:
#         pr = frappe.new_doc("Payment Request")
#         if args.get("dt") == "Sales Invoice":
#             args.recipient_id = ref_doc.student_email

#         if not args.get("payment_request_type"):
#             args["payment_request_type"] = (
#                 "Outward" if args.get("dt") in ["Purchase Order", "Purchase Invoice"] else "Inward"
#             )

#         pr.update(
#             {
#                 "payment_gateway_account": gateway_account.get("name"),
#                 "payment_gateway": gateway_account.get("payment_gateway"),
#                 "payment_account": gateway_account.get("payment_account"),
#                 "payment_channel": gateway_account.get("payment_channel"),
#                 "payment_request_type": args.get("payment_request_type"),
#                 "currency": ref_doc.currency,
#                 "grand_total": grand_total,
#                 "mode_of_payment": args.mode_of_payment,
#                 "email_to": args.recipient_id or ref_doc.owner,
#                 "subject": _("Payment Request for {0}").format(args.dn),
#                 "message": gateway_account.get("message") or get_dummy_message(ref_doc),
#                 "reference_doctype": args.dt,
#                 "reference_name": args.dn,
#                 "party_type": args.get("party_type") or "Customer",
#                 "party": args.get("party") or ref_doc.get("customer"),
#                 "bank_account": bank_account,
#             }
#         )

#         # Update dimensions
#         pr.update(
#             {
#                 "cost_center": ref_doc.get("cost_center"),
#                 "project": ref_doc.get("project"),
#             }
#         )

#         for dimension in get_accounting_dimensions():
#             pr.update({dimension: ref_doc.get(dimension)})

#         if args.order_type == "Shopping Cart" or args.mute_email:
#             pr.flags.mute_email = True

#         pr.insert(ignore_permissions=True)
#         if args.submit_doc:
#             pr.submit()

#     if args.order_type == "Shopping Cart":
#         frappe.db.commit()
#         frappe.local.response["type"] = "redirect"
#         frappe.local.response["location"] = pr.get_payment_url()

#     if args.return_doc:
#         return pr

#     return pr.as_dict()                

@frappe.whitelist()
def custom_make_payment_request(**args):
    """HTTP entry point (overrides core make_payment_request via hooks).

    Applies the same guards as core ERPNext: allowed reference doctypes,
    `dn` type check, create permission on Payment Request and read permission
    on the reference document. Server-side callers use `make_payment_request_for`.
    """
    from erpnext.accounts.doctype.payment_request.payment_request import (
        ALLOWED_DOCTYPES_FOR_PAYMENT_REQUEST,
    )

    args = frappe._dict(args or {})

    if args.dt not in ALLOWED_DOCTYPES_FOR_PAYMENT_REQUEST:
        frappe.throw(_("Payment Requests cannot be created against: {0}").format(frappe.bold(args.dt)))

    if not args.dn or not isinstance(args.dn, str):
        frappe.throw(_("Invalid parameter. 'dn' should be of type str"))

    frappe.has_permission("Payment Request", "create", throw=True)
    frappe.has_permission(args.dt, "read", args.dn, throw=True)

    return make_payment_request_for(**args)


def make_payment_request_for(**args):
    """Create a Payment Request using the reference company's gateway account
    and its net payable amount. Not whitelisted: callers must have already
    checked permissions (HTTP wrapper above, or a permission-checked bulk job)."""
    args = frappe._dict(args or {})
    if args.dt == "Sales Order":
        order = frappe.get_doc(args.dt, args.dn)
        if full_year.is_full_year_order(order):
            full_year.stop_after_installment(order)
            full_year.update_amounts(order)
    pr = build_payment_request(args)
    if args.get("mute_email") or args.get("order_type") == "Shopping Cart":
        pr.flags.mute_email = True

    pr.insert(ignore_permissions=True)
    if args.get("submit_doc"):
        pr.submit()

    if args.get("order_type") == "Shopping Cart":
        frappe.db.commit()
        frappe.local.response["type"] = "redirect"
        frappe.local.response["location"] = pr.get_payment_url()

    return pr if args.get("return_doc") else pr.as_dict()


def get_fee_print_format(bill):
    """Name of the format that fits the bill: Full Year or installment, with or without a concession. None for
    other bills. The Bill Run and a single request use the same one."""
    if full_year.is_full_year_order(bill):
        return full_year.get_print_format(bill)
    installment_type = (bill.get("custom_installment_type") or "").strip()
    if bill.doctype != "Sales Invoice" or not installment_type:
        return None
    concession = frappe.db.exists("Discount", {"customer": bill.customer})
    if installment_type == full_year.FULL_YEAR:
        return "DISC-FEE-PD-FY" if concession else "FY-FEE-PD"
    return "TM-FEE-DISC-PD" if concession else "TermFee"


def build_payment_request(args):
    """The new Payment Request of `make_payment_request_for`, not saved yet."""
    from frappe.utils import flt
    from erpnext.accounts.doctype.accounting_dimension.accounting_dimension import get_accounting_dimensions
    from erpnext.accounts.doctype.payment_request.payment_request import get_party_bank_account
    from erpnext.accounts.doctype.payment_request.payment_request import get_dummy_message

    args = frappe._dict(args)
    ref_doc = frappe.get_doc(args.dt, args.dn)
    args.company = ref_doc.company
    for_order = full_year.is_full_year_order(ref_doc)

    # Get payment gateway account
    gateway_account_doc = frappe.get_all(
        "Payment Gateway Account",
        filters={"company": ref_doc.company},
        fields=["name", "payment_gateway", "payment_account", "payment_channel", "message"],
        order_by="creation ASC",
        limit=1
    )
    if not gateway_account_doc:
        frappe.throw(_("No Payment Gateway Account found for company {0}").format(ref_doc.company))

    gateway_account = frappe._dict(gateway_account_doc[0])

    # # Cancel/delete only unpaid and unprocessed PRs (skip partially paid or completed)
    # existing_prs = frappe.get_all(
    #     "Payment Request",
    #     filters={
    #         "reference_doctype": args.dt,
    #         "reference_name": args.dn,
    #         "docstatus": ["<", 2],  # Draft or Submitted
    #         "status": ["!=", "Paid"]
    #     },
    #     fields=["name", "docstatus", "status"]
    # )
    # for pr in existing_prs:
    #     pr_doc = frappe.get_doc("Payment Request", pr.name)

    #     # Skip partially paid or processed requests
    #     if pr_doc.status in ["Partially Paid", "Completed", "Authorized"]:
    #         continue

    #     # Cancel or delete only fully unused drafts or submitted
    #     if pr_doc.docstatus == 1:
    #         pr_doc.cancel()
    #     else:
    #         pr_doc.delete()

    # Determine payment amount: prioritize args.amount, then custom_net_payable, then outstanding_amount
    payment_amount = (
        flt(args.get("amount"))
        or flt(ref_doc.get("custom_net_payable"))
        or flt(ref_doc.get("outstanding_amount"))
    )


    # Prepare new PR
    pr = frappe.new_doc("Payment Request")

    args["payment_request_type"] = args.get("payment_request_type") or (
        "Outward" if args.get("dt") in ["Purchase Order", "Purchase Invoice"] else "Inward"
    )

    recipient = ref_doc.get("student_email") or ref_doc.get("email_id") or ref_doc.owner
    if for_order:
        full_year.prepare_for_mail(ref_doc)
        payment_amount = flt(args.get("amount")) or flt(ref_doc.custom_net_payable)
        recipient = full_year.get_parent_addresses(ref_doc)

    pr.update({
        "payment_gateway_account": gateway_account.name,
        "payment_gateway": gateway_account.payment_gateway,
        "payment_account": gateway_account.payment_account,
        "payment_channel": gateway_account.payment_channel,
        "payment_request_type": args.payment_request_type,
        "currency": ref_doc.currency,
        "grand_total": payment_amount,
        "mode_of_payment": args.get("mode_of_payment"),
        "email_to": recipient,
        "subject": _("Payment Request for {0}").format(args.dn),
        "message": gateway_account.message or get_dummy_message(ref_doc),
        "reference_doctype": args.dt,
        "reference_name": args.dn,
        "party_type": args.get("party_type") or "Customer",
        "party": args.get("party") or ref_doc.get("customer"),
        "bank_account": get_party_bank_account(args.get("party_type"), args.get("party")) if args.get("party_type") else "",
        "company": ref_doc.company,
        "cost_center": ref_doc.get("cost_center"),
        "project": ref_doc.get("project"),
    })

    for dim in get_accounting_dimensions():
        pr.update({dim: ref_doc.get(dim)})
    # The default of the site is a format for invoices. ERPNext v16 refuses a format of another document, and one
    # that the site does not have. The Bill Run sets the format itself and stops there.
    choices = [name for name in (get_fee_print_format(ref_doc), pr.print_format) if name]
    usable = frappe.get_all("Print Format", {"name": ["in", choices], "doc_type": args.dt}, pluck="name")
    # Empty and not None: with None the insert takes the default again.
    pr.print_format = next((name for name in choices if name in usable), "")

    return pr
