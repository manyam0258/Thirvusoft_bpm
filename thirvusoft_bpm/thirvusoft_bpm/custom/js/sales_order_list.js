// BILL-22: Full Year orders in the list of Sales Orders. All other orders stay as ERPNext shows them.
(() => {
	const FULL_YEAR = "Full Year";
	const settings = (frappe.listview_settings["Sales Order"] = frappe.listview_settings["Sales Order"] || {});
	const { get_indicator, onload } = settings;

	settings.add_fields = [
		...(settings.add_fields || []),
		"custom_installment_type",
		"custom_paid_on",
		"status",
		"docstatus",
	];

	settings.get_indicator = function (doc) {
		if (doc.custom_installment_type === FULL_YEAR && doc.docstatus === 1) {
			if (doc.custom_paid_on) {
				return [__("Full Year Paid"), "green", "custom_paid_on,is,set"];
			}
			// An offer is never delivered or billed, so ERPNext's "To Deliver and Bill" says nothing here.
			if (doc.status !== "Closed" && doc.status !== "On Hold") {
				return [__("Offered"), "blue", "custom_paid_on,is,not set|status,!=,Closed"];
			}
		}
		return get_indicator ? get_indicator.call(this, doc) : undefined;
	};

	settings.onload = function (listview) {
		if (onload) onload.call(this, listview);
		listview.page.add_actions_menu_item(__("Bulk Payment Request (Full Year)"), () => {
			const orders = listview.get_checked_items();
			if (orders.some((order) => order.custom_installment_type !== FULL_YEAR || order.docstatus !== 1)) {
				frappe.throw(__("Choose only submitted orders with the installment type Full Year."));
			}
			frappe
				.call({
					method: "thirvusoft_bpm.thirvusoft_bpm.bill_runs.run.make_runs",
					args: { invoices: orders.map((order) => order.name), doctype: "Sales Order" },
					freeze: true,
					freeze_message: __("Checking the orders"),
				})
				.then(({ message: runs }) => {
					if (runs.length === 1) {
						frappe.set_route("Form", "Bill Run", runs[0]);
					} else {
						frappe.set_route("List", "Bill Run", { name: ["in", runs] });
					}
				});
		});
	};
})();
