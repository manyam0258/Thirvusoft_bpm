frappe.ui.form.on("Data Exception", {
	refresh(frm) {
		// The rows are kept by the checks: staff only accept, reopen or check again.
		frm.disable_save();
		frm.trigger("show_how_to_fix");

		if (frm.doc.reference_doctype && frm.doc.reference_name) {
			frm.add_custom_button(__("Open Record"), () =>
				frappe.set_route("Form", frm.doc.reference_doctype, frm.doc.reference_name)
			).addClass("btn-primary");
		}
		if (frm.doc.status === "Open") {
			frm.add_custom_button(__("Accept"), () => frm.trigger("accept"));
		}
		if (frm.doc.status === "Accepted") {
			frm.add_custom_button(__("Reopen"), () => frm.events.change(frm, "reopen"));
		}
		if (frm.doc.status !== "Closed") {
			frm.add_custom_button(__("Check Again"), () => frm.trigger("check_again"));
		}
	},

	show_how_to_fix(frm) {
		const name = frm.doc.name;
		frappe.db
			.get_value("Data Exception Check", frm.doc.exception_check, "how_to_fix")
			.then(({ message }) => {
				// Another row may have been opened meanwhile.
				if (message?.how_to_fix && frm.doc.name === name) {
					frm.set_intro("");
					frm.set_intro(frappe.utils.escape_html(__(message.how_to_fix)), "blue");
				}
			});
	},

	accept(frm) {
		frappe.prompt(
			{
				fieldname: "reason",
				fieldtype: "Small Text",
				label: __("Why is this right as it is?"),
				reqd: 1,
			},
			({ reason }) => frm.events.change(frm, "accept", { reason }),
			__("Accept"),
			__("Accept")
		);
	},

	change(frm, method, args) {
		return frappe
			.xcall(`thirvusoft_bpm.thirvusoft_bpm.data_exceptions.register.${method}`, {
				names: [frm.doc.name],
				...args,
			})
			.then(() => frm.reload_doc());
	},

	check_again(frm) {
		frappe
			.call({
				method: "thirvusoft_bpm.thirvusoft_bpm.data_exceptions.register.check_again",
				args: { name: frm.doc.name },
				freeze: true,
				freeze_message: __("Checking"),
			})
			.then(({ message }) => {
				frm.reload_doc();
				if (message === "Closed") {
					frappe.show_alert({
						message: __("Solved. The exception is closed."),
						indicator: "green",
					});
				} else {
					frappe.show_alert({
						message: __("The problem is still there."),
						indicator: "orange",
					});
				}
			});
	},
});
