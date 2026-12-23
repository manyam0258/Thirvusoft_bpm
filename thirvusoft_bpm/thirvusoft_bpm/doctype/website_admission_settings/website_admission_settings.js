frappe.ui.form.on("Website Admission Settings", {
	refresh(frm) {
		frm.add_custom_button(__("Registrations"), () => frappe.set_route("List", "Website Registration"));
	},
});
