frappe.query_reports["Data Exceptions Summary"] = {
	filters: [
		{
			fieldname: "area",
			label: __("Area"),
			fieldtype: "Select",
			options: ["", "Enrollment", "Billing", "Payments", "Transfer Certificate", "System"],
		},
		{ fieldname: "edu_branch", label: __("School"), fieldtype: "Link", options: "Edu Branch" },
		{ fieldname: "company", label: __("Company"), fieldtype: "Link", options: "Company" },
	],

	// The count of open rows opens the list with the same filters.
	formatter(value, row, column, data, default_formatter) {
		const text = default_formatter(value, row, column, data);
		if (column.fieldname !== "open" || !data?.open) return text;
		const filters = { exception_check: data.exception_check, status: "Open" };
		for (const field of ["edu_branch", "company"]) {
			const wanted = frappe.query_report.get_filter_value(field);
			if (wanted) filters[field] = wanted;
		}
		return `<a href="/app/data-exception?${new URLSearchParams(filters)}">${text}</a>`;
	},
};
