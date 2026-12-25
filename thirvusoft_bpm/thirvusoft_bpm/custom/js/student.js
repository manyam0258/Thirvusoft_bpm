// CLN-04: a student who left with a retained seat says so at the top of the form.
frappe.ui.form.on("Student", {
	refresh(frm) {
		if (frm.is_new() || !frappe.model.can_read("Transfer Certificate Request")) return;
		const student = frm.doc.name;
		frappe.db
			.get_list("Transfer Certificate Request", {
				filters: { admission_no: student, docstatus: 1, seat_retained: 1 },
				fields: ["custom_seat_retain_upto"],
				limit: 1,
			})
			.then(([request]) => {
				if (!request || frm.doc.name !== student) return;
				const until = request.custom_seat_retain_upto;
				frm.set_intro(
					until
						? __("Has left. Seat retained until {0}: no new enrollment.", [
								frappe.datetime.str_to_user(until),
						  ])
						: __("Has left with a retained seat."),
					"orange"
				);
			});
	},
});
