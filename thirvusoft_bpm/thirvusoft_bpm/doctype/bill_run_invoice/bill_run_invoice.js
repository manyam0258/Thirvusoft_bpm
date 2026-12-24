frappe.ui.form.on("Bill Run Invoice", {
	refresh(frm) {
		// Written by the run only: staff look at the mail, leave the invoice out or put it back.
		frm.disable_save();
		const { doc } = frm;
		frm.add_custom_button(__("Show Mail"), () => frm.trigger("show_mail"));
		if (["Ready", "Held", "Failed"].includes(doc.status)) {
			frm.add_custom_button(__("Leave Out"), () =>
				leave_out([doc.name], () => frm.reload_doc())
			);
		}
		const change = (method) =>
			frappe
				.xcall(`thirvusoft_bpm.thirvusoft_bpm.bill_runs.run.${method}`, { rows: [doc.name] })
				.then(() => frm.reload_doc());
		if (doc.status === "Held" && !doc.send_anyway) {
			frm.add_custom_button(__("Send Anyway"), () => change("send_anyway"));
		}
		if (doc.status === "Left Out") {
			frm.add_custom_button(__("Put Back"), () => change("put_back"));
		}
	},

	show_mail(frm) {
		frappe
			.xcall("thirvusoft_bpm.thirvusoft_bpm.bill_runs.run.preview", { row: frm.doc.name })
			.then((mail) => {
				const escape = frappe.utils.escape_html;
				const dialog = new frappe.ui.Dialog({
					title: escape(mail.subject),
					size: "large",
					fields: [{ fieldname: "mail", fieldtype: "HTML" }],
					primary_action_label: __("Open PDF"),
					primary_action: () => {
						const args = new URLSearchParams({
							doctype: "Sales Invoice",
							name: mail.sales_invoice,
							format: mail.print_format || "",
						});
						window.open(`/api/method/frappe.utils.print_format.download_pdf?${args}`);
					},
				});
				// The text holds names from outside, so it is shown without scripts.
				const frame = $('<iframe sandbox="" style="width: 100%; height: 55vh; border: 0"></iframe>');
				frame.attr("srcdoc", mail.message || "");
				dialog.fields_dict.mail.$wrapper
					.append(`<p>${__("To")}: ${escape(mail.to || "-")}</p>`)
					.append(frame);
				dialog.show();
			});
	},
});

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
