frappe.ui.form.on("Website Registration", {
	refresh(frm) {
		// Kept by the fetch: staff only read it, open the applicant or try again.
		frm.disable_save();
		if (frm.doc.student_applicant) {
			frm.add_custom_button(__("Open Applicant"), () =>
				frappe.set_route("Form", "Student Applicant", frm.doc.student_applicant)
			).addClass("btn-primary");
		}
		if (["New", "Needs Attention"].includes(frm.doc.status)) {
			frm.add_custom_button(__("Try Again"), () =>
				frappe
					.xcall("thirvusoft_bpm.thirvusoft_bpm.website_admissions.fetch.try_again", {
						name: frm.doc.name,
					})
					.then(() => frm.reload_doc())
			).addClass("btn-primary");
		}
	},
});
