import frappe
from frappe import _
from education.education.doctype.student.student import Student

def validate_wapp_enable(doc,event):
    check = 0
    for i in doc.guardians:
        if i.enable_whatsapp_message == 1:
            check = 1
            break
    # if check == 0:
    #     frappe.throw('Kindly enable atleast one guardian for Whatsapp Message')


def use_applicant_customer(doc, method=None):
	"""doc_events: Student.before_save (CLN-04, before a Server Script). The applicant's Customer becomes the
	student's: it gets the student's ID and keeps all its entries. Admit (ADM-01) has done it already.

	Two customers stay two when one with the student's ID exists: Data Exceptions lists them for accounts.
	"""
	if not doc.student_applicant:
		return
	customer = frappe.db.get_value("Customer", {"custom_student_applicant": doc.student_applicant})
	if not customer:
		return
	if customer != doc.name:
		if not frappe.db.exists("Customer", doc.name):
			frappe.rename_doc("Customer", customer, doc.name, force=True)
		customer = doc.name
	doc.customer = customer
	if frappe.db.get_value("Customer", customer, "customer_group") != "Student":
		frappe.db.set_value("Customer", customer, "customer_group", "Student")


### Override class because we need if customer is created then customer id equal to student id
class CustomStudent(Student):
    def create_customer(self):
        customer = frappe.get_doc(
            {
                "doctype": "Customer",
                "customer_name": self.student_name,
                "customer_group": self.customer_group
                or frappe.db.get_single_value("Selling Settings", "customer_group"),
                "customer_type": "Individual",
                "image": self.image,
                "name" : self.name
            }
        ).insert()

        frappe.db.set_value("Student", self.name, "customer", customer.name)
        frappe.msgprint(
            _("Customer {0} created and linked to Student").format(customer.name), alert=True
        )