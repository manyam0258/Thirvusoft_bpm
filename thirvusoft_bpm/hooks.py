from . import __version__ as app_version

app_name = "thirvusoft_bpm"
app_title = "Thirvusoft Bpm"
app_publisher = "BPM"
app_description = "BPM"
app_icon = "octicon octicon-file-directory"
app_color = "grey"
app_email = "thirvusoft@gmail.com"
app_license = "MIT"

# Includes in <head>
# ------------------

# include js, css files in header of desk.html
# app_include_css = "/assets/thirvusoft_bpm/css/thirvusoft_bpm.css"
# app_include_js = "/assets/thirvusoft_bpm/js/thirvusoft_bpm.js"

# include js, css files in header of web template
# web_include_css = "/assets/thirvusoft_bpm/css/thirvusoft_bpm.css"
# web_include_js = "/assets/thirvusoft_bpm/js/thirvusoft_bpm.js"

# include custom scss in every website theme (without file extension ".scss")
# website_theme_scss = "thirvusoft_bpm/public/scss/website"

# include js, css files in header of web form
# webform_include_js = {"doctype": "public/js/doctype.js"}
# webform_include_css = {"doctype": "public/css/doctype.css"}

# include js in page
# page_js = {"page" : "public/js/file.js"}

# include js in doctype views
doctype_js = {
				"Fees" : "thirvusoft_bpm/custom/js/fees.js",
				"Company" : "thirvusoft_bpm/custom/js/company.js",
				"Payment Entry":"thirvusoft_bpm/custom/js/payment_entry.js",
				"Sales Invoice": ["thirvusoft_bpm/custom/js/set_advance.js", "thirvusoft_bpm/custom/js/sales_invoice.js"],
				"Sales Order": "thirvusoft_bpm/custom/js/sales_order.js",
				"Fee Schedule": "thirvusoft_bpm/custom/js/fee_schedule.js",
				"Fee Structure": "thirvusoft_bpm/custom/js/fee_structure.js",
				"Program Enrollment": "thirvusoft_bpm/custom/js/program_enrollment.js",
				"Student Group": "thirvusoft_bpm/custom/js/student_group.js",
				"Student Applicant": "thirvusoft_bpm/custom/js/student_applicant.js",
				"Student": "thirvusoft_bpm/custom/js/student.js",
			}
doctype_list_js = {
	"Fees" : "thirvusoft_bpm/custom/js/fees_list.js",
	"Sales Invoice": ["thirvusoft_bpm/custom/js/set_advance.js", "thirvusoft_bpm/custom/js/sales_invoice_list.js"],
	"Sales Order": "thirvusoft_bpm/custom/js/sales_order_list.js",
	"Program Enrollment": "thirvusoft_bpm/custom/js/program_enrollment_list.js",
	"Student Group": "thirvusoft_bpm/custom/js/student_group_list.js",
	}
# doctype_tree_js = {"doctype" : "public/js/doctype_tree.js"}
# doctype_calendar_js = {"doctype" : "public/js/doctype_calendar.js"}

# Home Pages
# ----------

# application home page (will override Website Settings)
# home_page = "login"

# website user home page (by Role)
# role_home_page = {
#	"Role": "home_page"
# }

# Generators
# ----------

# automatically create page for each record of this doctype
# website_generators = ["Web Page"]

# Installation
# ------------

# before_install = "thirvusoft_bpm.install.before_install"
# after_install = "thirvusoft_bpm.install.after_install"

# after_migrate is defined once, further below.

# Uninstallation
# ------------

# before_uninstall = "thirvusoft_bpm.uninstall.before_uninstall"
# after_uninstall = "thirvusoft_bpm.uninstall.after_uninstall"

# Desk Notifications
# ------------------
# See frappe.core.notifications.get_notification_config

# notification_config = "thirvusoft_bpm.notifications.get_notification_config"

# Permissions
# -----------
# Permissions evaluated in scripted ways

# permission_query_conditions = {
#	"Event": "frappe.desk.doctype.event.event.get_permission_query_conditions",
# }
#
# has_permission = {
#	"Event": "frappe.desk.doctype.event.event.has_permission",
# }

# DocType Class
# ---------------
# Override standard doctype classes

# override_doctype_class = {
# 	"Payment Gateway Account": "thirvusoft_bpm.thirvusoft_bpm.custom.py.payment_gateway_account.Autoname",
#     "Program Enrollment Tool": "thirvusoft_bpm.thirvusoft_bpm.custom.py.program_enrollment.CustomEnrollment",
# 	# "Payment Entry":{
#  #    	"thirvusoft_bpm.thirvusoft_bpm.custom.py.payment_entry.CustomPayment",
#  #    	"thirvusoft_bpm.thirvusoft_bpm.custom.py.payment_entry.CustomPaymentEntry"
# 	# },
# 	"Payment Entry": "thirvusoft_bpm.thirvusoft_bpm.custom.py.payment_entry.CustomPaymentEntry"
# 	'Payment Request': "thirvusoft_bpm.thirvusoft_bpm.custom.py.payment_request.CustomPaymentRequest",
# 	"Student" : "thirvusoft_bpm.thirvusoft_bpm.custom.py.student.CustomStudent"

# }
override_doctype_class = {
    "Payment Gateway Account": "thirvusoft_bpm.thirvusoft_bpm.custom.py.payment_gateway_account.Autoname",
    "Program Enrollment Tool": "thirvusoft_bpm.thirvusoft_bpm.custom.py.program_enrollment.CustomEnrollment",
    "Payment Entry": "thirvusoft_bpm.thirvusoft_bpm.custom.py.payment_entry.CustomPaymentEntry",
    "Payment Request": "thirvusoft_bpm.thirvusoft_bpm.custom.py.payment_request.CustomPaymentRequest",
    "Student": "thirvusoft_bpm.thirvusoft_bpm.custom.py.student.CustomStudent",
    # BILL-29, BILL-31: checks before the invoices of a schedule are made
    "Fee Schedule": "thirvusoft_bpm.thirvusoft_bpm.custom.py.fee_schedule.CustomFeeSchedule",
}

# Document Events
# ---------------
# Hook on document methods and events

doc_events = {
	"Payment Request": {
		"validate": "thirvusoft_bpm.thirvusoft_bpm.custom.py.payment_request.get_advance_entries",
	},
    "Fees": {
		"validate": "thirvusoft_bpm.thirvusoft_bpm.custom.py.fees.previous_outstanding_amount",
		"on_change": "thirvusoft_bpm.thirvusoft_bpm.custom.py.fees.previous_outstanding_amount",


	},
    "Journal Entry": {
		# A duplicate "on_submit" key (update_fees) was silently ignored by Python; only this one ever ran.
		"on_submit": "thirvusoft_bpm.thirvusoft_bpm.custom.py.journal_entry.update_sales_invoice_allocated_amount",
		"on_cancel": "thirvusoft_bpm.thirvusoft_bpm.custom.py.journal_entry.update_fees",


	},
    "Payment Entry": {
		"before_validate": "thirvusoft_bpm.thirvusoft_bpm.custom.py.full_year.receipt_before_validate",
		"validate":"thirvusoft_bpm.thirvusoft_bpm.custom.py.payment_entry.update_letter_head",
		"before_submit": "thirvusoft_bpm.thirvusoft_bpm.custom.py.full_year.receipt_before_submit",
		"on_submit": [
			"thirvusoft_bpm.thirvusoft_bpm.custom.py.payment_entry.on_submit",
			"thirvusoft_bpm.thirvusoft_bpm.custom.py.full_year.receipt_on_submit",
		],
		"on_cancel": "thirvusoft_bpm.thirvusoft_bpm.custom.py.full_year.receipt_on_cancel",
	},
	"Sales Order": {
		"before_validate": "thirvusoft_bpm.thirvusoft_bpm.custom.py.full_year.before_validate",
		"validate": "thirvusoft_bpm.thirvusoft_bpm.custom.py.full_year.validate",
	},
    "Student": {
	 	"validate": ["thirvusoft_bpm.thirvusoft_bpm.custom.py.student.validate_wapp_enable" 
                ],
		"before_save": "thirvusoft_bpm.thirvusoft_bpm.custom.py.student.use_applicant_customer",
	},
    "Fee Schedule": {
        # BILL-21: installment type, cost center and Full Year discount decided on the schedule
        "validate": "thirvusoft_bpm.thirvusoft_bpm.custom.py.bill_run.fee_schedule_validate",
        "before_submit": "thirvusoft_bpm.thirvusoft_bpm.custom.py.bill_run.fee_schedule_before_submit",
    },
    "Sales Invoice": {
        # "after_insert": "thirvusoft_bpm.thirvusoft_bpm.custom.py.sales_invoice.after_insert",
        # BILL-21: Debit To and Full Year discount from the Fee Schedule, before totals are computed
        # BILL-29: advances of fee bills only from the Company's advance account
        "before_validate": [
            "thirvusoft_bpm.thirvusoft_bpm.custom.py.full_year.stop_billing",
            "thirvusoft_bpm.thirvusoft_bpm.custom.py.bill_run.sales_invoice_before_validate",
            "thirvusoft_bpm.thirvusoft_bpm.custom.py.fee_advances.before_validate",
        ],
        "validate": "thirvusoft_bpm.thirvusoft_bpm.custom.py.sales_invoice.validate",
        "on_change": "thirvusoft_bpm.thirvusoft_bpm.custom.py.sales_invoice.update_custom_net_payable"
        
	},
    "Integration Request": {
		"validate": "thirvusoft_bpm.thirvusoft_bpm.custom.py.integration_request.update_expiry_date",

	},
    "Transfer Certificate Request": {
        "on_update": "thirvusoft_bpm.thirvusoft_bpm.doctype.transfer_certificate_request.transfer_certificate_request.send_tcr_guardian_mail"
    },
    "Student Applicant": {
        "after_insert": "thirvusoft_bpm.thirvusoft_bpm.website_admissions.applicant.after_insert",
    },
    "Program Enrollment": {
        "validate": "thirvusoft_bpm.thirvusoft_bpm.custom.py.program_enrollment.stop_retained_seat",
        # ENR-01: a disabled enrollment (student left) takes the student out of the year's groups
        "on_update_after_submit": "thirvusoft_bpm.thirvusoft_bpm.custom.py.program_enrollment.on_update_after_submit",
    },
    "Student Group": {
        # BILL-25: Transport groups fill from the enrollments; ENR-01: no active student who left
        "before_validate": "thirvusoft_bpm.thirvusoft_bpm.custom.py.student_group.before_validate",
        "validate": "thirvusoft_bpm.thirvusoft_bpm.custom.py.student_group.validate",
    },
}

# Scheduled Tasks
# ---------------

# scheduler_events = {
#	"all": [
#		"thirvusoft_bpm.tasks.all"
#	],
#	"daily": [
#		"thirvusoft_bpm.tasks.daily"
#	],
#	"hourly": [
#		"thirvusoft_bpm.tasks.hourly"
#	],
#	"weekly": [
#		"thirvusoft_bpm.tasks.weekly"
#	]
#	"monthly": [
#		"thirvusoft_bpm.tasks.monthly"
#	]
# }

# Testing
# -------

# Test bootstrap: creates "_Test Company" (INR/India) via the setup wizard, as Education does.
before_tests = "education.education.test_utils.before_tests"

# Overriding Methods
# ------------------------------
#
override_whitelisted_methods = {
	# "frappe.desk.doctype.event.event.get_events": "thirvusoft_bpm.event.get_events"
	"erpnext.accounts.doctype.payment_request.payment_request.make_payment_request" : "thirvusoft_bpm.thirvusoft_bpm.custom.py.payment_request.custom_make_payment_request",
    "education.education.doctype.fee_schedule.fee_schedule.get_fee_structure": "thirvusoft_bpm.thirvusoft_bpm.custom.py.fee_schedule.get_fee_structure",
    "education.education.doctype.fee_structure.fee_structure.make_fee_schedule": "thirvusoft_bpm.thirvusoft_bpm.custom.py.fee_structure.make_fee_schedule"
}



#
# each overriding function accepts a `data` argument;
# generated from the base implementation of the doctype dashboard,
# along with any modifications made in other Frappe apps
override_doctype_dashboards = {
	"Student Applicant": "thirvusoft_bpm.thirvusoft_bpm.website_admissions.dashboard.get_applicant_dashboard"
}

# exempt linked doctypes from being automatically cancelled
#
# auto_cancel_exempted_doctypes = ["Auto Repeat"]


# User Data Protection
# --------------------

# Personal-data deletion mapping (DPDP). Intentionally empty until the portal
# phase defines it; the previous template placeholders were invalid.
user_data_fields = []

# Authentication and authorization
# --------------------------------

# auth_hooks = [
#	"thirvusoft_bpm.auth.validate"
# ]
#

# override_doctype_class = {
#     "Payment Entry": "thirvusoft_bpm.thirvusoft_bpm.custom.py.payment_entry.CustomPaymentEntry"
# }




after_migrate = [
    "thirvusoft_bpm.patches.custom_razorpay_setting.monkey_patch_razorpay",
    "thirvusoft_bpm.thirvusoft_bpm.data_exceptions.setup.after_migrate",
]

# RPT-01: exceptions register. A user sees the rows of the checks their roles handle, and a row never
# stops staff from deleting the record it reports.
permission_query_conditions = {
    "Data Exception": "thirvusoft_bpm.thirvusoft_bpm.data_exceptions.register.get_permission_query_conditions",
}
has_permission = {
    "Data Exception": "thirvusoft_bpm.thirvusoft_bpm.data_exceptions.register.has_permission",
}
scheduler_events = {
    "cron": {
        "0 6 * * *": ["thirvusoft_bpm.thirvusoft_bpm.data_exceptions.digest.morning_run"],
        "0 5 * * *": ["thirvusoft_bpm.thirvusoft_bpm.custom.py.full_year.close_orders"],
        # BILL-28: result of the mails of running Bill Runs
        "*/5 * * * *": [
            "thirvusoft_bpm.thirvusoft_bpm.bill_runs.sending.sync",
            "thirvusoft_bpm.thirvusoft_bpm.custom.py.online_receipts.prepare_receipts",
        ],
        # ADM-02: does nothing until it is switched on in Website Admission Settings
        "*/15 * * * *": ["thirvusoft_bpm.thirvusoft_bpm.website_admissions.fetch.run"],
    },
}
ignore_links_on_delete = ["Data Exception"]

# hooks.py

# hooks.py



# doc_events = {
#     "Transfer Certificate Request": {
#         "on_update": "thirvusoft_bpm.thirvusoft_bpm.doctype.transfer_certificate_request.transfer_certificate_request.send_tcr_guardian_mail"
#     }
# }

