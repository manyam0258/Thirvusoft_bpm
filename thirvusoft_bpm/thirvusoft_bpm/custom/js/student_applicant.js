// ADM-01: Admit, one step from an approved applicant to a student.
const ADMIT_API = "thirvusoft_bpm.thirvusoft_bpm.website_admissions.admit";

frappe.ui.form.on("Student Applicant", {
	refresh(frm) {
		if (frm.is_new() || frm.doc.application_status !== "Approved") return;
		const applicant = frm.doc.name;
		frappe.xcall(`${ADMIT_API}.get_schools`).then((schools) => {
			const school = frm.doc.custom_edu_branch;
			if (frm.doc.name !== applicant || !(school ? schools.includes(school) : schools.length)) return;
			frm.add_custom_button(__("Admit"), () => start_admit(frm, schools)).addClass("btn-primary");
		});
	},

	// CLN-04: Education's button "Enroll" opens a new Student with these details. Its own way cannot work
	// here, because the ID of a student is the admission number that staff choose in the form.
	enroll(frm) {
		const same = [
			"first_name",
			"last_name",
			"student_email_id",
			"student_mobile_number",
			"date_of_birth",
			"gender",
			"academic_year",
			"program",
			"address_line_1",
			"pincode",
		];
		frappe.route_options = { student_applicant: frm.doc.name, grade_joined: frm.doc.program };
		same.forEach((field) => (frappe.route_options[field] = frm.doc[field]));
		frappe.new_doc("Student");
	},
});

function start_admit(frm, schools) {
	if (frm.is_dirty()) {
		frappe.msgprint(__("Save the applicant first."));
		return;
	}
	if (frm.doc.custom_edu_branch) {
		show_admit_dialog(frm, frm.doc.custom_edu_branch);
		return;
	}
	// Typed in by staff: the registration number usually begins with the school.
	const typed = (frm.doc.custom_registration_no || "").split("-")[0].trim().toUpperCase();
	frappe.prompt(
		{
			fieldname: "school",
			fieldtype: "Select",
			label: __("School"),
			options: schools,
			default: schools.includes(typed) ? typed : "",
			reqd: 1,
		},
		({ school }) => show_admit_dialog(frm, school),
		__("Admit to Which School?"),
		__("Next")
	);
}

function show_admit_dialog(frm, school) {
	const args = { applicant: frm.doc.name, school };
	frappe.xcall(`${ADMIT_API}.get_details`, args).then((details) => {
		if (details.problems.length) {
			frappe.msgprint({
				title: __("Not Ready to Admit"),
				message: details.problems.map((problem) => frappe.utils.escape_html(problem)),
				as_list: true,
				indicator: "orange",
			});
			return;
		}
		const middle = Math.ceil(details.fields.length / 2);
		const dialog = new frappe.ui.Dialog({
			title: __("Admit {0}", [frm.doc.first_name]),
			size: "large",
			fields: [
				{ fieldname: "summary", fieldtype: "HTML" },
				{
					fieldname: "academic_year",
					fieldtype: "Link",
					label: __("Academic Year"),
					options: "Academic Year",
					default: details.academic_year,
					reqd: 1,
				},
				{ fieldtype: "Column Break" },
				{
					fieldname: "joining_date",
					fieldtype: "Date",
					label: __("Joining Date"),
					default: frappe.datetime.get_today(),
					reqd: 1,
				},
				{ fieldtype: "Section Break" },
				...details.fields.slice(0, middle),
				{ fieldtype: "Column Break" },
				...details.fields.slice(middle),
			],
			primary_action_label: __("Admit"),
			primary_action(values) {
				frappe
					.call({
						method: `${ADMIT_API}.admit`,
						args: { ...args, number: details.number, values },
						freeze: true,
						freeze_message: __("Admitting. This takes a few seconds..."),
					})
					.then(({ message }) => {
						dialog.hide();
						frappe.show_alert({
							message: __("{0} is admitted. Check the enrollment and submit it.", [message.student]),
							indicator: "green",
						});
						frm.reload_doc();
						frappe.set_route("Form", "Program Enrollment", message.enrollment);
					});
			},
		});
		const lines = [`<h4>${__("Admission number")}: ${frappe.utils.escape_html(details.student)}</h4>`];
		if (!details.has_guardians) {
			lines.push(`<p class="text-warning">${__("No parents in Relations yet. Fee emails need them.")}</p>`);
		}
		dialog.fields_dict.summary.$wrapper.html(lines.join(""));
		dialog.show();
	});
}
