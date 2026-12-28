frappe.listview_settings['Sales Invoice'] = {
    	add_fields: [
		"customer",
		"customer_name",
		"base_grand_total",
		"outstanding_amount",
		"due_date",
		"company",
		"currency",
		"is_return",
	],
	get_indicator: function (doc) {
		const status_colors = {
			Draft: "grey",
			Unpaid: "orange",
			Paid: "green",
			Return: "gray",
			"Credit Note Issued": "gray",
			"Unpaid and Discounted": "orange",
			"Partly Paid and Discounted": "yellow",
			"Overdue and Discounted": "red",
			Overdue: "red",
			"Partly Paid": "yellow",
			"Internal Transfer": "darkgrey",
		};
		return [__(doc.status), status_colors[doc.status], "status,=," + doc.status];
	},
	right_column: "grand_total",
    onload: function(list_view) {
        list_view.page.add_actions_menu_item(__("Bulk Payment Request"), function() {
            const selected_docs = list_view.get_checked_items();
            const list_of_docs = list_view.get_checked_items(true);
            for (let doc of selected_docs) {
                if (doc.docstatus !== 1) {
                    frappe.throw(__("Payment Request can only be generated from a submitted document"));
                }
            }
			frappe.call({
				method: "thirvusoft_bpm.thirvusoft_bpm.bill_runs.run.make_runs",
				args: { invoices: list_of_docs },
				freeze: true,
				freeze_message: __("Checking the invoices"),
			}).then(({ message: runs }) => {
				if (runs.length === 1) {
					frappe.set_route("Form", "Bill Run", runs[0]);
				} else {
					// Full Year and each installment become a run of their own.
					frappe.set_route("List", "Bill Run", { name: ["in", runs] });
				}
			});
        })
		list_view.page.add_actions_menu_item(__("Set Advance"), function() {
            const selected_docs = list_view.get_checked_items();
            const list_of_docs = list_view.get_checked_items(true);
            for (let doc of selected_docs) {
                if (doc.docstatus != 0) {
                    frappe.throw(__("We can set Advance only for Draft Sales Invoice."));
                }
				if (selected_docs[0].company != doc.company){
					frappe.throw(__("Select invoices of one company."));
				}
            }
			thirvusoft_bpm.set_advance(selected_docs[0].company, list_of_docs, () => list_view.refresh());
        })
    }
}
