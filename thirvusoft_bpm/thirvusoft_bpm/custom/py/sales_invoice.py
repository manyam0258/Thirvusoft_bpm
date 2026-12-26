import frappe
from frappe import _
from frappe.utils import flt, round_based_on_smallest_currency_fraction

from thirvusoft_bpm.thirvusoft_bpm.custom.py import fee_advances

@frappe.whitelist()
def update_advance(list_of_docs, accounts):
    """Set Advance, from the list and from the form (BILL-29)."""
    accounts = [row.get("account") for row in frappe.parse_json(accounts) if row.get("account")]
    return fee_advances.set_advance(frappe.parse_json(list_of_docs), accounts)

@frappe.whitelist()
def guardian_emails(student):
    """Form helper for Sales Invoice: guardian emails + latest enrollment of a student."""
    allowed = frappe.has_permission("Sales Invoice", "create") or (
        frappe.db.exists("Student", student) and frappe.has_permission("Student", "read", student)
    )
    if not allowed:
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    return get_guardian_details(student)


def get_enrollment(student, fee_schedule=None):
    """The enrollment a bill is for: the one of the year of its Fee Schedule. The latest one is wrong as soon as
    the child is promoted, and for a child with two enrollments in one year (BILL-35)."""
    enrollments = frappe.get_all(
        "Program Enrollment",
        {"student": student},
        ["name", "program", "academic_year", "docstatus", "custom_disabled"],
        order_by='creation desc',
    )
    schedule = fee_schedule and frappe.db.get_value(
        "Fee Schedule", fee_schedule, ["academic_year", "program"], as_dict=True
    )
    if not enrollments or not schedule:
        return enrollments[0] if enrollments else frappe._dict()
    # max takes the first one of equals, so the latest
    return max(enrollments, key=lambda row: (
        row.academic_year == schedule.academic_year,
        row.docstatus == 1,
        row.program == schedule.program,
        not row.custom_disabled,
    ))


def get_guardian_details(student, fee_schedule=None):
    enrollment = get_enrollment(student, fee_schedule)

    emails = frappe.db.sql("""
        SELECT g.email_address AS student_emails
        FROM `tabStudent` s
        JOIN `tabStudent Guardian` sg ON sg.parent = s.name
        JOIN `tabGuardian` g ON sg.guardian = g.name
        WHERE s.name = %s AND s.enabled = 1
        GROUP BY g.name
    """, (student,), as_dict=1)

    concatenated_emails = ",".join([entry["student_emails"] for entry in emails if entry["student_emails"]])

    return {
        "program_enrollment": enrollment.get("name") or "",
        "program": enrollment.get("program") or "",
        "concatenated_emails": concatenated_emails
    }

def after_insert(doc, method=None):
    fetch_discount(doc)

def validate(doc, method=None):
    if doc.is_new() and fetch_discount(doc):
        # ERPNext has added up before. Without this the draft kept the full amount until somebody saved it again.
        doc.calculate_taxes_and_totals()
        doc.set_payment_schedule()
    fee_advances.take_advances(doc)
    fetch_guardian_email(doc)
    fetch_previous_outstanding_amount(doc)

def fetch_guardian_email(doc):
    if doc.is_new():  # Only set values when the document is create
        values = get_guardian_details(doc.student, doc.get("fee_schedule"))
        doc.student_email = values.get("concatenated_emails")
        doc.program_enrollment = values.get("program_enrollment")
        doc.program = values.get("program")
"""
def fetch_previous_outstanding_amount(doc):
    if not doc.is_new():
        if doc.outstanding_amount == frappe.db.get_value("Sales Invoice", doc.name, "outstanding_amount"):
            return

    if frappe.get_value("Company", doc.company, "enable_prevoius_amount"):
        doc.custom_previous_outstanding_amount = get_outstanding_amount(
            doc.debit_to, doc.customer
        )
        # custom_net_payable = (doc.rounded_total + doc.custom_previous_outstanding_amount) - doc.total_advance
        custom_net_payable = (doc.custom_previous_outstanding_amount + doc.outstanding_amount)
        doc.custom_net_payable = round_based_on_smallest_currency_fraction(
            custom_net_payable, doc.currency, doc.precision("custom_net_payable")
        )
    else:
        # custom_net_payable = doc.rounded_total - doc.total_advance
        custom_net_payable = doc.outstanding_amount
        doc.custom_net_payable = round_based_on_smallest_currency_fraction(
            custom_net_payable, doc.currency, doc.precision("custom_net_payable")
        )
"""
# Chatgpt fix
# def fetch_previous_outstanding_amount(doc):
#     if not doc.is_new():
#         # Ensure previous outstanding amount is not updated after creation
#         existing_previous_outstanding = frappe.db.get_value("Sales Invoice", doc.name, "custom_previous_outstanding_amount")
        
#         if existing_previous_outstanding is not None:
#             doc.custom_previous_outstanding_amount = existing_previous_outstanding
#             return  # Prevent recalculation

#     # Only fetch outstanding balance during creation
#     if frappe.get_value("Company", doc.company, "enable_prevoius_amount"):
#         doc.custom_previous_outstanding_amount = get_outstanding_amount(
#             doc.debit_to, doc.customer
#         )
#         doc.custom_net_payable = round_based_on_smallest_currency_fraction(
#             doc.custom_previous_outstanding_amount + doc.outstanding_amount,
#             doc.currency, doc.precision("custom_net_payable")
#         )
#     else:
#         doc.custom_previous_outstanding_amount = 0
#         doc.custom_net_payable = round_based_on_smallest_currency_fraction(
#             doc.outstanding_amount,
#             doc.currency, doc.precision("custom_net_payable")
#         )

import frappe
from frappe.utils import flt

def fetch_previous_outstanding_amount(doc):
    # Case 1: If invoice already exists in DB, just pull stored value
    if not doc.is_new():
        existing_previous_outstanding = frappe.db.get_value(
            "Sales Invoice", doc.name, "custom_previous_outstanding_amount"
        )
        if existing_previous_outstanding is not None:
            doc.custom_previous_outstanding_amount = flt(
                existing_previous_outstanding,
                doc.precision("custom_previous_outstanding_amount")
            )
            return

    # Get company setting for previous amount calculation
    if frappe.db.get_value("Company", doc.company, "enable_prevoius_amount"):
        # Always take account from Company.doctype → outstanding_receivable_account
        receivable_account = frappe.db.get_value(
            "Company", doc.company, "outstanding_receivable_account"
        )

        # If company has not set the account, default to 0
        if not receivable_account:
            frappe.throw(f"Outstanding Receivable Account is not set for company {doc.company}")

        # Fetch previous outstanding from GL Entry
        previous_outstanding = frappe.db.sql("""
            SELECT IFNULL(SUM(debit) - SUM(credit), 0)
            FROM `tabGL Entry`
            WHERE party_type = 'Customer'
              AND party = %s
              AND company = %s
              AND account = %s
              AND is_cancelled = 0
        """, (doc.customer, doc.company, receivable_account))[0][0] or 0

        # Set fields with precision handling
        doc.custom_previous_outstanding_amount = flt(
            previous_outstanding,
            doc.precision("custom_previous_outstanding_amount")
        )
        doc.custom_net_payable = flt(
            previous_outstanding + flt(doc.outstanding_amount),
            doc.precision("custom_net_payable")
        )

    else:
        # Setting disabled → no previous outstanding considered
        doc.custom_previous_outstanding_amount = 0
        doc.custom_net_payable = flt(
            flt(doc.outstanding_amount),
            doc.precision("custom_net_payable")
        )



def get_outstanding_invoices(customer, company, account):
    # Fetch all outstanding Sales Invoices for this customer & account
    invoices = frappe.get_all(
        "Sales Invoice",
        filters={
            "customer": customer,
            "company": company,
            "debit_to": account,
            "docstatus": 1,
            "outstanding_amount": [">", 0]
        },
        fields=["outstanding_amount"]
    )

    # Sum and round each value before adding, then round the total once
    total = sum(round(flt(inv.outstanding_amount), 2) for inv in invoices)
    return round(total, 2)





# def update_custom_net_payable(doc, method):
#     # Get the latest outstanding amount after submission
#     latest_outstanding = frappe.db.get_value("Sales Invoice", doc.name, "outstanding_amount")

#     if frappe.get_value("Company", doc.company, "enable_prevoius_amount"):
#         doc.custom_previous_outstanding_amount = get_outstanding_amount(doc.debit_to, doc.customer)
#         doc.custom_net_payable = round_based_on_smallest_currency_fraction(
#             doc.custom_previous_outstanding_amount + latest_outstanding,
#             doc.currency, doc.precision("custom_net_payable")
#         )
#     else:
#         doc.custom_net_payable = round_based_on_smallest_currency_fraction(
#             latest_outstanding,
#             doc.currency, doc.precision("custom_net_payable")
#         )

#     doc.db_update()  # Save the updated custom_net_payable value

def before_insert(doc, method):
    """Set previous outstanding amount only at the time of creation."""
    if frappe.get_value("Company", doc.company, "enable_prevoius_amount"):
        doc.custom_previous_outstanding_amount = get_outstanding_amount(doc.debit_to, doc.customer)
    else:
        doc.custom_previous_outstanding_amount = 0

def update_custom_net_payable(doc, method=None):
    """on_change: Net Payable = previous dues as they were on the draft + the open amount of now.

    Only this one field is written. Before, the whole invoice was written from memory: with a receipt that
    came between draft and submit, the open amount and the status of the draft replaced the right ones.
    """
    stored = frappe.db.get_value(
        "Sales Invoice",
        doc.name,
        ["outstanding_amount", "status", "custom_previous_outstanding_amount"],
        as_dict=True,
    )
    if not stored:
        return

    doc.outstanding_amount = stored.outstanding_amount
    doc.status = stored.status
    payable = flt(stored.outstanding_amount)
    if frappe.get_value("Company", doc.company, "enable_prevoius_amount"):
        payable += flt(stored.custom_previous_outstanding_amount)
    doc.custom_net_payable = round_based_on_smallest_currency_fraction(
        payable, doc.currency, doc.precision("custom_net_payable")
    )
    frappe.db.set_value(
        "Sales Invoice", doc.name, "custom_net_payable", doc.custom_net_payable, update_modified=False
    )


def fetch_discount(doc):
    """True if a line has a concession."""
    if not doc.customer:
        return
    
    if not frappe.get_value("Company", doc.company, "custom_enable_discount"):
        return

    dis_doc = frappe.get_all("Discount", filters={"customer": doc.customer}, pluck="name")
    date = doc.get("posting_date") or doc.get("transaction_date")  # a Full Year order has the second one

    found = False
    for item in doc.items:
        comp_dis = frappe.get_all(
            "Component Discount",
            filters={
                "parent": ["in", dis_doc],
                "start_date": ["<=", date],
                "end_date": [">=", date],
                "fee_components": item.item_code
            },
            pluck="discount_percentage",
            order_by="creation desc",
            limit=1
        )

        if comp_dis:
            item.discount_percentage = comp_dis[0]
            item.discount_amount = (item.rate / 100) * comp_dis[0]
            item.rate -= item.discount_amount
            item.amount = item.rate * item.qty
            found = True
    return found

def get_outstanding_amount(account, party):
    """
    Fetch the correct outstanding balance from GL Entry.
    """
    outstanding_amount = frappe.db.sql("""
        SELECT SUM(debit_in_account_currency) - SUM(credit_in_account_currency)
        FROM `tabGL Entry`
        WHERE account = %s AND party = %s AND docstatus = 1
    """, (account, party))

    return flt(outstanding_amount[0][0]) if outstanding_amount and outstanding_amount[0][0] else 0.0
