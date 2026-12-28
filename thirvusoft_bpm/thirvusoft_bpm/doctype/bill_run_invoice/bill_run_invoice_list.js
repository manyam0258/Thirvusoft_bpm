frappe.listview_settings["Bill Run Invoice"] = {
	add_fields: ["status"],
	hide_name_column: true,

	get_indicator(doc) {
		const colors = {
			Ready: "blue",
			Held: "orange",
			Queued: "purple",
			Sent: "green",
			Failed: "red",
			"Left Out": "gray",
		};
		return [__(doc.status), colors[doc.status], `status,=,${doc.status}`];
	},

	onload(listview) {
		listview.page.add_actions_menu_item(__("Leave Out"), () =>
			leave_out(listview.get_checked_items(true), () => listview.refresh())
		);
		const change = (method) =>
			frappe
				.xcall(`thirvusoft_bpm.thirvusoft_bpm.bill_runs.run.${method}`, {
					rows: listview.get_checked_items(true),
				})
				.then(() => listview.refresh());
		listview.page.add_actions_menu_item(__("Send Anyway"), () => change("send_anyway"));
		listview.page.add_actions_menu_item(__("Put Back"), () => change("put_back"));
	},
};

function leave_out(rows, done) {
	frappe.prompt(
		{
			fieldname: "reason",
			fieldtype: "Small Text",
			label: __("Why is it not sent?"),
			reqd: 1,
		},
		({ reason }) =>
			frappe
				.xcall("thirvusoft_bpm.thirvusoft_bpm.bill_runs.run.leave_out", { rows, reason })
				.then(done),
		__("Leave Out"),
		__("Leave Out")
	);
}
