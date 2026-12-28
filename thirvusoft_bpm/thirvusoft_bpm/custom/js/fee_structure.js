// BILL-21: Create Fee Schedule with an Installment Type per row.
// Education's dialog (education/.../fee_structure.js) plus a required "Installment Type" column. The type is
// copied to the Fee Schedule and from there to every invoice, so drafts need no bulk edit.
// Structures with an Academic Term keep Education's term-wise path; the type is then set on the schedule form.

const BILL_RUN_INSTALLMENTS = ['Installment I', 'Installment II', 'Installment III', 'Full Year']

frappe.ui.form.on('Fee Structure', {
  refresh(frm) {
    if (frm.doc.docstatus !== 1 || frm.doc.academic_term) return
    frm.remove_custom_button(__('Create Fee Schedule'))
    frm.add_custom_button(__('Create Fee Schedule'), () => open_bill_run_fee_schedule_dialog(frm))
  },
})

function open_bill_run_fee_schedule_dialog(frm) {
  frappe
    .xcall('thirvusoft_bpm.thirvusoft_bpm.custom.py.bill_run.get_suggested_installment_type', {
      fee_structure: frm.doc.name,
    })
    .then((suggested) => make_bill_run_fee_schedule_dialog(frm, suggested))
}

function next_installment(suggested, offset) {
  if (!suggested || suggested === 'Full Year') return suggested || ''
  const terms = BILL_RUN_INSTALLMENTS.slice(0, 3)
  return terms[terms.indexOf(suggested) + offset] || ''
}

function make_bill_run_fee_schedule_dialog(frm, suggested) {
  const distribution_fields = [
    { fieldname: 'term', fieldtype: 'Link', in_list_view: 1, label: __('Term'), read_only: 1, hidden: 1 },
    { fieldname: 'due_date', fieldtype: 'Date', in_list_view: 1, label: __('Due Date'), reqd: 1 },
    {
      fieldname: 'installment_type',
      fieldtype: 'Select',
      in_list_view: 1,
      label: __('Installment Type'),
      options: ['', ...BILL_RUN_INSTALLMENTS].join('\n'),
      // Required for installment structures only; Annual Fee structures have no installment.
      reqd: frm.doc.custom_installment ? 1 : 0,
    },
    { fieldname: 'amount', fieldtype: 'Float', in_list_view: 1, label: __('Amount') },
  ]

  const dialog = new frappe.ui.Dialog({
    title: __('Create Fee Schedule'),
    fields: [
      {
        label: __('Select Fee Plan'),
        fieldname: 'fee_plan',
        fieldtype: 'Select',
        reqd: 1,
        options: ['Monthly', 'Quarterly', 'Semi-Annually', 'Annually', 'Term-Wise'],
        change: () => load_distribution(frm, dialog, suggested),
      },
      {
        fieldname: 'distribution',
        label: __('Distribution'),
        fieldtype: 'Table',
        in_place_edit: false,
        data: [],
        cannot_add_rows: true,
        reqd: 1,
        fields: distribution_fields,
      },
      {
        label: __('Select Student Groups'),
        fieldname: 'student_groups',
        fieldtype: 'Table',
        in_place_edit: false,
        reqd: 1,
        data: [],
        fields: [
          {
            fieldname: 'student_group',
            fieldtype: 'Link',
            in_list_view: 1,
            label: __('Student Group'),
            options: 'Student Group',
            get_query: () => ({
              filters: {
                program: frm.doc.program,
                academic_year: frm.doc.academic_year,
                academic_term: frm.doc.academic_term,
                student_category: frm.doc.student_category,
              },
            }),
          },
        ],
      },
    ],
    primary_action_label: __('Create'),
    primary_action: () => create_fee_schedules(frm, dialog),
  })
  frm.dialog = dialog
  dialog.show()
}

function load_distribution(frm, dialog, suggested) {
  const fee_plan = dialog.get_value('fee_plan')
  dialog.fields_dict.distribution.df.data = []
  dialog.refresh()

  frappe.call({
    method:
      'education.education.doctype.fee_structure.fee_structure.get_amount_distribution_based_on_fee_plan',
    args: {
      fee_plan: fee_plan,
      total_amount: frm.doc.total_amount,
      components: frm.doc.components,
      academic_year: frm.doc.academic_year,
    },
    callback(r) {
      if (!r.message) return
      const table = dialog.fields_dict.distribution
      table.grid.docfields[0].hidden = fee_plan !== 'Term-Wise'
      // Not with grid.add_new_row(): v16 adds nothing to a table with cannot_add_rows.
      table.df.data = r.message.distribution.map((row, idx) => ({
        idx: idx + 1,
        __islocal: true,
        term: row.term,
        due_date: row.due_date,
        amount: row.amount,
        installment_type: next_installment(suggested, idx),
      }))
      dialog.refresh()
    },
  })
}

function create_fee_schedules(frm, dialog) {
  const values = dialog.get_values()
  if (!values) return
  const { distribution, student_groups } = values

  if (student_groups.some((row) => !row.student_group)) {
    frappe.throw(__('Student Group is mandatory'))
  }
  if (frm.doc.custom_installment && distribution.some((row) => !row.installment_type)) {
    frappe.throw(__('Set the Installment Type on every row'))
  }
  const total = distribution.reduce((sum, row) => sum + flt(row.amount), 0)
  if (flt(frm.doc.total_amount) !== flt(total)) {
    frappe.throw(__('Total amount in the table should be equal to the total amount from fee structure'))
  }

  frappe.call({
    method: 'thirvusoft_bpm.thirvusoft_bpm.custom.py.fee_structure.make_fee_schedule',
    args: {
      source_name: frm.doc.name,
      dialog_values: values,
      total_amount: frm.doc.total_amount,
      per_component_amount: frm.doc.components,
    },
    freeze: true,
    callback(r) {
      if (r.message) {
        frappe.msgprint(__('{0} Fee Schedule(s) created', [r.message]))
        dialog.hide()
      }
    },
  })
}
