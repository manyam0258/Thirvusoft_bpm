// ENR-01: disabled enrollments (student left) stand out in the list.
frappe.listview_settings["Program Enrollment"] = {
	add_fields: ["custom_disabled"],
	get_indicator(doc) {
		if (doc.docstatus === 1 && doc.custom_disabled) {
			return [__("Disabled"), "gray", "custom_disabled,=,1"];
		}
	},
};
