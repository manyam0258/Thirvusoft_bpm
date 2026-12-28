frappe.listview_settings["Bill Run"] = {
	add_fields: ["status"],

	get_indicator(doc) {
		const colors = {
			Draft: "gray",
			Sending: "blue",
			"Needs Attention": "orange",
			Completed: "green",
		};
		return [__(doc.status), colors[doc.status], `status,=,${doc.status}`];
	},
};
