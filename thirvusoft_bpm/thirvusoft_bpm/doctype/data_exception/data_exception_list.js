frappe.listview_settings["Data Exception"] = {
	add_fields: ["status", "severity"],
	filters: [["status", "=", "Open"]],
	hide_name_column: true,

	get_indicator(doc) {
		const colors = {
			Open: doc.severity === "High" ? "red" : "orange",
			Accepted: "blue",
			Closed: "green",
		};
		return [__(doc.status), colors[doc.status], `status,=,${doc.status}`];
	},

	onload(listview) {
		const register = "thirvusoft_bpm.thirvusoft_bpm.data_exceptions.register";

		listview.page.add_inner_button(__("Check Now"), () =>
			frappe.xcall(`${register}.check_now`).then(() =>
				frappe.show_alert(__("Checking. The list refreshes when it is done."))
			)
		);
		frappe.realtime.on("data_exceptions_checked", () => listview.refresh());

		const change = (method, args, message) =>
			frappe
				.xcall(`${register}.${method}`, { names: listview.get_checked_items(true), ...args })
				.then((count) => {
					frappe.show_alert({ message: __(message, [count]), indicator: "green" });
					listview.clear_checked_items();
					listview.refresh();
				});

		listview.page.add_actions_menu_item(__("Accept"), () =>
			frappe.prompt(
				{
					fieldname: "reason",
					fieldtype: "Small Text",
					label: __("Why is this right as it is?"),
					reqd: 1,
				},
				({ reason }) => change("accept", { reason }, "{0} accepted."),
				__("Accept"),
				__("Accept")
			)
		);
		listview.page.add_actions_menu_item(__("Reopen"), () => change("reopen", {}, "{0} opened again."));
	},
};
