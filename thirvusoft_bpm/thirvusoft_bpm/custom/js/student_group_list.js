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
	let rows = []; // its result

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

	// Saves the ticked rows when the inputs are those of the last preview; otherwise previews again.
	function run(values) {
		if (!values.bands || !values.bands.length) {
			frappe.msgprint(__("Select at least one transport band."));
			return;
		}
		const inputs = JSON.stringify(values);
		const apply = previewed === inputs;
		const groups = apply ? get_ticked_groups(dialog, rows) : null;
		if (apply && !groups.length) {
			frappe.msgprint(__("Tick at least one group."));
			return;
		}
		if (apply && groups.some((row) => !row.group)) {
			frappe.msgprint(__("Give every ticked group a Student Group Name."));
			return;
		}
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
					groups: groups,
				},
				freeze: true,
				freeze_message: apply ? __("Creating and updating groups...") : __("Checking enrollments..."),
			})
			.then((r) => {
				rows = r.message || [];
				render_result(dialog, rows, apply);
				if (apply || !rows.some(can_save)) {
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

const can_save = (row) => ["Create", "Update"].includes(row.action);

function get_ticked_groups(dialog, rows) {
	return dialog.fields_dict.result.$wrapper
		.find("tbody .group-tick:checked")
		.toArray()
		.map((tick) => {
			const row = rows[tick.dataset.row];
			const $name = $(tick).closest("tr").find(".group-name");
			return {
				program: row.program,
				band: row.band,
				group: $name.length ? $name.val().trim() : row.group,
			};
		});
}

function render_result(dialog, rows, applied) {
	const labels = {
		Create: applied ? __("Created") : __("Create"),
		Update: applied ? __("Updated") : __("Update"),
		"No change": __("No change"),
		Skip: __("Not created"),
		Error: __("Error"),
	};
	const esc = frappe.utils.escape_html;
	const $wrapper = dialog.fields_dict.result.$wrapper;
	if (!rows.length) {
		$wrapper.html(`<p class="text-muted">${__("No enrollments match: nothing to create.")}</p>`);
		return;
	}

	// For existing groups, name the students who come in or go out, so they can be checked first.
	const changes = (row) =>
		row.action === "Update"
			? [
					...(row.added_students || []).map((s) => `+ ${s}`),
					...(row.removed_students || []).map((s) => `− ${s}`),
			  ].join(", ")
			: "";
	// A new group whose students are already in another group starts unticked: billing both charges twice.
	const tick = (row, i) =>
		can_save(row)
			? `<input type="checkbox" class="group-tick" data-row="${i}" aria-label="${esc(row.group)}"
				${row.action === "Create" && row.overlap ? "" : "checked"}>`
			: "";
	const name = (row) => {
		if (!applied && row.action === "Create") {
			return `<input type="text" class="form-control input-xs group-name" maxlength="140"
				aria-label="${__("Student Group Name")}" value="${esc(row.group)}">`;
		}
		return applied && ["Skip", "Error"].includes(row.action)
			? esc(row.group)
			: `<a href="${frappe.utils.get_form_link("Student Group", row.group)}" target="_blank">${esc(
					row.group
			  )}</a>`;
	};
	const body = rows
		.map(
			(row, i) => `<tr>
				${applied ? "" : `<td class="text-center">${tick(row, i)}</td>`}
				<td style="min-width: 320px">${name(row)}</td>
				<td>${esc(labels[row.action] || row.action)}</td>
				<td class="text-right">${row.students ?? ""}</td>
				<td class="text-right">${row.added ?? ""}</td>
				<td class="text-right">${row.removed ?? ""}</td>
				<td>${esc(row.note || "")} <span class="text-muted small">${esc(changes(row))}</span></td>
			</tr>`
		)
		.join("");

	const count = (action) => rows.filter((row) => row.action === action).length;
	const intro = applied
		? __("{0} created, {1} updated, {2} not saved.", [
				count("Create"),
				count("Update"),
				count("Skip") + count("Error"),
		  ])
		: __(
				"Nothing is saved yet. Tick the groups to save and change the names if needed. New groups whose students are already in another group start unticked: billing both groups would charge them twice."
		  );
	$wrapper.html(`<p class="text-muted">${intro}</p>
		<table class="table table-bordered table-sm">
			<thead><tr>
				${
					applied
						? ""
						: `<th class="text-center"><input type="checkbox" class="tick-all"
							aria-label="${__("Tick all groups")}"></th>`
				}
				<th>${__("Student Group Name")}</th><th>${__("Action")}</th>
				<th class="text-right">${__("Students")}</th>
				<th class="text-right">${__("Added")}</th><th class="text-right">${__("Set Inactive")}</th>
				<th>${__("Note / Students In (+) and Out (−)")}</th>
			</tr></thead>
			<tbody>${body}</tbody>
		</table>`);

	const $ticks = $wrapper.find(".group-tick");
	const $all = $wrapper.find(".tick-all").prop("disabled", !$ticks.length);
	const update_all = () => $all.prop("checked", $ticks.length > 0 && !$ticks.is(":not(:checked)"));
	$all.on("change", () => $ticks.prop("checked", $all.prop("checked")));
	$ticks.on("change", update_all);
	update_all();
}
