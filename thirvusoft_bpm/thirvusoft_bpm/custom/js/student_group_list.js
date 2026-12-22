// BILL-25: create or update the bill-run Transport groups of a school and year in one go.
frappe.listview_settings["Student Group"] = {
	onload(listview) {
		if (!frappe.model.can_create("Student Group")) return;
		listview.page.add_inner_button(__("Create Transport Groups"), () =>
			open_transport_groups_dialog(listview)
		);
	},
};

function open_transport_groups_dialog(listview) {
	const api = "thirvusoft_bpm.thirvusoft_bpm.custom.py.student_group.create_transport_groups";
	const bands = ["0", "1", "2", "3", "4", "5", "6"];
	let previewed = null; // the inputs of the last preview

	const dialog = new frappe.ui.Dialog({
		title: __("Create Transport Groups"),
		size: "extra-large",
		fields: [
			{
				fieldname: "edu_branch",
				fieldtype: "Link",
				options: "Edu Branch",
				label: __("Edu Branch"),
				reqd: 1,
			},
			{
				fieldname: "academic_year",
				fieldtype: "Link",
				options: "Academic Year",
				label: __("Academic Year"),
				reqd: 1,
			},
			{ fieldtype: "Column Break" },
			{
				fieldname: "programs",
				fieldtype: "MultiSelectList",
				label: __("Programs"),
				description: __("Leave empty for every program with enrollments."),
				get_data: (txt) => frappe.db.get_link_options("Program", txt),
			},
			{ fieldtype: "Section Break", label: __("Transport Bands") },
			{
				fieldname: "bands",
				fieldtype: "MultiCheck",
				columns: 7,
				options: bands.map((band) => ({ label: `TB${band}`, value: band, checked: 1 })),
			},
			{ fieldtype: "Section Break", label: __("Late Joiners"), collapsible: 1 },
			{
				fieldname: "enrolled_from",
				fieldtype: "Date",
				label: __("Enrolled On or After"),
				description: __("Only students enrolled on or after this day, in separate groups."),
			},
			{ fieldtype: "Column Break" },
			{
				fieldname: "name_suffix",
				fieldtype: "Data",
				label: __("Name Suffix"),
				description: __("Added after the program: 1 gives NSG-2027-LKG1-TB0."),
			},
			{ fieldtype: "Section Break" },
			{ fieldname: "result", fieldtype: "HTML" },
		],
		primary_action_label: __("Preview"),
		primary_action: run,
	});

	// Saves only when the inputs are those of the last preview; otherwise previews again.
	function run(values) {
		if (!values.bands || !values.bands.length) {
			frappe.msgprint(__("Select at least one transport band."));
			return;
		}
		const inputs = JSON.stringify(values);
		const apply = previewed === inputs;
		frappe
			.call({
				method: api,
				args: {
					edu_branch: values.edu_branch,
					academic_year: values.academic_year,
					programs: values.programs && values.programs.length ? values.programs : null,
					bands: values.bands,
					enrolled_from: values.enrolled_from,
					name_suffix: values.name_suffix,
					preview: apply ? 0 : 1,
				},
				freeze: true,
				freeze_message: apply ? __("Creating and updating groups...") : __("Checking enrollments..."),
			})
			.then((r) => {
				render_result(dialog, r.message || [], apply);
				if (apply) {
					previewed = null;
					dialog.set_primary_action(__("Close"), () => dialog.hide());
					listview.refresh();
				} else {
					previewed = inputs;
					dialog.set_primary_action(__("Create / Update Groups"), run);
				}
			});
	}

	dialog.show();
}

function render_result(dialog, rows, applied) {
	const labels = {
		Create: applied ? __("Created") : __("Create"),
		Update: applied ? __("Updated") : __("Update"),
		"No change": __("No change"),
		Skip: __("Skipped"),
		Error: __("Error"),
	};
	const esc = frappe.utils.escape_html;
	// For existing groups, name the students who come in or go out, so they can be checked first.
	const changes = (row) =>
		row.action === "Update"
			? [
					...(row.added_students || []).map((s) => `+ ${s}`),
					...(row.removed_students || []).map((s) => `− ${s}`),
			  ].join(", ")
			: "";
	const body = rows
		.map(
			(row) => `<tr>
				<td>${esc(row.group)}</td>
				<td>${esc(labels[row.action] || row.action)}</td>
				<td class="text-right">${row.students ?? ""}</td>
				<td class="text-right">${row.added ?? ""}</td>
				<td class="text-right">${row.removed ?? ""}</td>
				<td>${esc(row.note || "")}<span class="text-muted small">${esc(changes(row))}</span></td>
			</tr>`
		)
		.join("");
	dialog.fields_dict.result.$wrapper.html(
		rows.length
			? `<p class="text-muted">${
					applied
						? __("Done.")
						: __("Preview: nothing is saved until you click Create / Update Groups.")
			  }</p>
			<table class="table table-bordered table-sm">
				<thead><tr>
					<th>${__("Group")}</th><th>${__("Action")}</th><th class="text-right">${__("Students")}</th>
					<th class="text-right">${__("Added")}</th><th class="text-right">${__("Set Inactive")}</th>
					<th>${__("Note / Students In (+) and Out (−)")}</th>
				</tr></thead>
				<tbody>${body}</tbody>
			</table>`
			: `<p class="text-muted">${__("No enrollments match: nothing to create.")}</p>`
	);
}
