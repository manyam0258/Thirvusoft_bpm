// ENR-01: a disabled enrollment (student left) says so at the top of the form.
frappe.ui.form.on("Program Enrollment", {
	refresh(frm) {
		if (frm.doc.docstatus === 1 && frm.doc.custom_disabled) {
			frm.set_intro(
				__("Disabled: the student left. Not in the student groups or bill runs of {0}.", [
					frm.doc.academic_year,
				]),
				"orange"
			);
		}
	},
});
