const BILL_RUN = "thirvusoft_bpm.thirvusoft_bpm.bill_runs.run";

frappe.ui.form.on("Bill Run", {
	setup(frm) {
		frm.set_query("company", () => ({ filters: { is_group: 0 } }));
	},

	onload(frm) {
		const reload = frappe.utils.debounce(() => {
			// Not while somebody is typing in the form.
			if (!frm.is_new() && !frm.is_dirty()) frm.reload_doc();
		}, 1000);
		frappe.realtime.off("bill_run_changed");
		frappe.realtime.on("bill_run_changed", reload);
	},

	refresh(frm) {
		frm.get_field("open_points").$wrapper.empty();
		if (frm.is_new()) return;

		frm.events.add_buttons(frm);
		frm.events.show_state(frm);
	},

	company(frm) {
		frm.events.set_defaults(frm);
	},

	installment_type(frm) {
		frm.events.set_defaults(frm);
	},

	set_defaults(frm) {
		if (!frm.is_new() || !frm.doc.company) return;
		const { company, installment_type } = frm.doc;
		frappe
			.xcall(`${BILL_RUN}.get_defaults`, { company, installment_type })
			.then((values) => frm.set_value(values));
	},

	add_buttons(frm) {
		const { doc } = frm;
		if (doc.sending) {
			frm.add_custom_button(__("Stop"), () => frm.events.run(frm, "stop"));
			frm.disable_save();
			frm.events.add_show_button(frm);
			return;
		}
		frm.enable_save();
		if (doc.ready) {
			frm.page.set_primary_action(__("Send {0} Mails", [doc.ready]), () => frm.trigger("send"));
		}
		if (doc.status !== "Completed" || !doc.total) {
			frm.add_custom_button(__("Find Invoices"), () => frm.trigger("find_invoices"));
		}
		if (doc.ready || doc.held) {
			frm.add_custom_button(__("Check Again"), () => frm.events.run(frm, "check_again"));
		}
		if (doc.failed) {
			frm.add_custom_button(__("Try Again"), () => frm.events.run(frm, "try_again"));
		}
		if (doc.ready) {
			frm.add_custom_button(__("Send Test Mail to Me"), () => frm.trigger("send_test_mail"));
		}
		frm.events.add_show_button(frm);
	},

	add_show_button(frm) {
		if (!frm.doc.total) return;
		frm.add_custom_button(__("Show Invoices"), () =>
			frappe.set_route("List", "Bill Run Invoice", { bill_run: frm.doc.name })
		);
	},

	run(frm, method) {
		return Promise.resolve(frm.is_dirty() ? frm.save() : null)
			.then(() =>
				frappe.call({
					method: `${BILL_RUN}.${method}`,
					args: { name: frm.doc.name },
					freeze: true,
				})
			)
			.then(({ message }) => frm.reload_doc().then(() => message));
	},

	find_invoices(frm) {
		frm.events.run(frm, "find_invoices").then((added) =>
			frappe.show_alert({ message: __("{0} bills added", [added]), indicator: "green" })
		);
	},

	send_test_mail(frm) {
		frm.events.run(frm, "send_test_mail").then((address) =>
			frappe.show_alert({
				message: __("Test mail on its way to {0}", [frappe.utils.escape_html(address)]),
				indicator: "green",
			})
		);
	},

	send(frm) {
		const { doc } = frm;
		frappe
			.xcall(`${BILL_RUN}.get_state`, { name: doc.name })
			.then(({ ready_amount, drafts }) => frm.events.confirm_send(frm, ready_amount, drafts));
	},

	confirm_send(frm, amount, drafts) {
		const { doc } = frm;
		const lines = [
			__("{0} bills, {1} in total.", [
				doc.ready,
				format_currency(amount, frappe.get_doc(":Company", doc.company)?.default_currency),
			]),
			doc.add_gateway_charge
				? __("The gateway charge is added.")
				: __("Without gateway charge."),
			doc.held ? __("{0} bills are held and stay behind.", [doc.held]) : "",
			drafts ? __("{0} bills are still drafts and stay behind.", [drafts]) : "",
			__("The mails go to the parents. This cannot be taken back."),
		];
		frappe.confirm(lines.filter(Boolean).join("<br>"), () => frm.events.run(frm, "send"));
	},

	show_state(frm) {
		const { name } = frm.doc;
		frappe
			.xcall(`${BILL_RUN}.get_state`, { name })
			.then(({ problems, drafts, rows }) => {
				if (frm.doc.name !== name) return;
				frm.set_intro("");
				problems.forEach((text) => frm.set_intro(frappe.utils.escape_html(text), "red"));
				if (drafts) {
					frm.set_intro(
						__(
							"{0} bills of this kind and period are still drafts, so they are not in this run. Submit them, then use Find Invoices again.",
							[drafts]
						),
						"orange"
					);
				}
				frm.get_field("open_points").$wrapper.html(get_table(rows, frm.doc));
			});
	},
});

function get_table(rows, doc) {
	if (!rows.length) {
		return `<p class="text-muted">${__("None.")}</p>`;
	}
	const escape = frappe.utils.escape_html;
	const link = (doctype, name, text) =>
		name ? `<a href="${frappe.utils.get_form_link(doctype, name)}">${escape(text || name)}</a>` : "";
	const body = rows
		.map(
			(row) => `<tr>
				<td>${link("Student", row.student, row.student_name)}</td>
				<td>${escape(row.program || "")}</td>
				<td>${
					row.sales_order
						? link("Sales Order", row.sales_order)
						: link("Sales Invoice", row.sales_invoice)
				}</td>
				<td>${__(row.status)}</td>
				<td>${escape(row.reason || "")}</td>
			</tr>`
		)
		.join("");
	const more = doc.held + doc.failed - rows.length;
	return `<table class="table table-bordered">
			<thead><tr>
				<th>${__("Student")}</th><th>${__("Program")}</th><th>${__("Bill")}</th>
				<th>${__("Status")}</th><th>${__("Reason")}</th>
			</tr></thead>
			<tbody>${body}</tbody>
		</table>
		${more > 0 ? `<p class="text-muted">${__("{0} more in Show Invoices.", [more])}</p>` : ""}`;
}
