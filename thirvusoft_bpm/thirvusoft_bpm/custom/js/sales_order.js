// BILL-22: a Full Year order is an offer. It is never delivered or billed, so only the buttons that fit it are
// shown. All other orders stay as ERPNext shows them.
(() => {
	const is_full_year = (frm) => frm.doc.custom_installment_type === "Full Year";
	const FITTING = ["Payment Request", "Payment", "Hold", "Resume", "Close", "Re-open"];

	frappe.ui.form.on("Sales Order", {
		setup(frm) {
			// ERPNext adds its buttons after this script has run.
			const add_custom_button = frm.add_custom_button.bind(frm);
			frm.add_custom_button = (label, ...args) =>
				is_full_year(frm) && !FITTING.some((name) => __(name) === label)
					? $()
					: add_custom_button(label, ...args);
			frm.set_df_property(
				"student_info_section",
				"collapsible_depends_on",
				"eval:doc.custom_installment_type=='Full Year'" // then the section is open
			);
		},

		refresh(frm) {
			if (!is_full_year(frm)) return;
			if (frm.doc.docstatus === 1 && !frm.doc.custom_paid_on && frm.doc.status !== "Closed") {
				frm.set_intro(
					frm.doc.custom_allow_after_installment
						? __(
								"Full Year offer, also after Installment I (exception): the family pays the net payable in full. The money is an advance for the installments that are left."
						  )
						: __(
								"Full Year offer: the family pays the net payable in full, or takes Installment I. The money is an advance for Installment I, II and III."
						  ),
					"blue"
				);
			}
		},
	});
})();
