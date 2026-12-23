frappe.listview_settings["Website Registration"] = {
	add_fields: ["status"],

	get_indicator(doc) {
		const colors = {
			New: "blue",
			Created: "green",
			"Already There": "gray",
			"Needs Attention": "orange",
		};
		return [__(doc.status), colors[doc.status], `status,=,${doc.status}`];
	},

	onload(listview) {
		listview.page.add_inner_button(__("Fetch Now"), () =>
			frappe
				.xcall("thirvusoft_bpm.thirvusoft_bpm.website_admissions.fetch.fetch_now")
				.then(() => frappe.show_alert(__("Fetching. The list refreshes when it is done.")))
		);
		frappe.realtime.on("website_registrations_fetched", ({ message }) => {
			frappe.show_alert(frappe.utils.escape_html(message), 10);
			listview.refresh();
		});
	},
};
