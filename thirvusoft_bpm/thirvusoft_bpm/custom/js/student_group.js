// BILL-25: Transport groups take their students from the Program Enrollments.
const STUDENT_GROUP_API = "thirvusoft_bpm.thirvusoft_bpm.custom.py.student_group";

frappe.ui.form.on("Student Group", {
	refresh(frm) {
		set_transport_requirements(frm);
	},

	group_based_on(frm) {
		set_transport_requirements(frm);
		suggest_transport_group_name(frm);
	},

	academic_year: suggest_transport_group_name,
	program: suggest_transport_group_name,
	custom_edu_branch: suggest_transport_group_name,
	custom_transport_band: suggest_transport_group_name,

	custom_update_students(frm) {
		if (frm.is_dirty()) {
			frappe.msgprint(__("Save the group first."));
			return;
		}
		frappe
			.call({
				method: `${STUDENT_GROUP_API}.update_transport_group`,
				args: { student_group: frm.doc.name },
				freeze: true,
				freeze_message: __("Updating students from the enrollments..."),
			})
			.then((r) => {
				const result = r.message;
				frm.reload_doc();
				frappe.show_alert({
					message: result.changed
						? __("{0} students: {1} added, {2} set inactive.", [
								result.students,
								result.added,
								result.removed,
						  ])
						: __("No change: the group matches the enrollments."),
					indicator: result.changed ? "green" : "blue",
				});
			});
	},
});

function set_transport_requirements(frm) {
	if (frm.doc.group_based_on === "Transport") {
		frm.set_df_property("program", "reqd", 1);
		frm.set_df_property("course", "reqd", 0);
	}
}

// New Transport group: propose the usual name (e.g. PPG-2027-GRADE II-TB2) unless the user typed one.
function suggest_transport_group_name(frm) {
	const doc = frm.doc;
	if (!frm.is_new() || doc.group_based_on !== "Transport") return;
	if (!(doc.custom_edu_branch && doc.academic_year && doc.program && doc.custom_transport_band)) return;
	if (doc.student_group_name && doc.student_group_name !== frm.suggested_group_name) return;

	frappe
		.call({
			method: `${STUDENT_GROUP_API}.get_transport_group_name`,
			args: {
				edu_branch: doc.custom_edu_branch,
				academic_year: doc.academic_year,
				program: doc.program,
				band: doc.custom_transport_band,
			},
		})
		.then((r) => {
			frm.suggested_group_name = r.message;
			frm.set_value("student_group_name", r.message);
		});
}
