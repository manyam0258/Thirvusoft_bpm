// BILL-35: the button that creates the bills of a schedule. Education's own one is missing for accounts on v16 (it
// reads Education Settings), and after a run that failed or was interrupted.
// BILL-31: bills for chosen students, for example a child who joined after the bill run.
// BILL-22: a Full Year schedule makes Sales Orders, every other schedule with an installment Sales Invoices.

const makes_orders = (frm) => frm.doc.__onload?.bill_doctype === 'Sales Order'
const get_create_label = (frm) => (makes_orders(frm) ? __('Create Sales Order') : __('Create Sales Invoice'))
const can_create = (frm) =>
  frm.doc.docstatus === 1 && frappe.model.can_create(makes_orders(frm) ? 'Sales Order' : 'Sales Invoice')

frappe.ui.form.on('Fee Schedule', {
  setup(frm) {
    // Education adds its button later than this script runs. With the same label there is only one: ours.
    const add_custom_button = frm.add_custom_button.bind(frm)
    frm.add_custom_button = (label, ...args) => {
      const is_create_button = [__('Create Sales Invoice'), __('Create Sales Order')].includes(label)
      if (is_create_button && !can_create(frm)) return
      return add_custom_button(is_create_button ? get_create_label(frm) : label, ...args)
    }
  },

  refresh(frm) {
    if (!can_create(frm)) return
    const interrupted = frm.doc.status === 'In Process' && !frm.doc.__onload?.is_creating
    if (frm.doc.status === 'In Process' && !interrupted) return
    if (interrupted) {
      frm.set_intro(
        __('The work stopped before every child had a bill. Click {0} again: only the missing ones are created.', [
          get_create_label(frm).bold(),
        ]),
        'orange'
      )
    }
    if (interrupted || ['Invoice Pending', 'Order Pending', 'Failed'].includes(frm.doc.status)) {
      frm.add_custom_button(get_create_label(frm), () =>
        frappe.call({ method: 'create_fees', doc: frm.doc, freeze: true, callback: () => frm.refresh() })
      )
    }
    frm.add_custom_button(makes_orders(frm) ? __('Orders for Students') : __('Invoices for Students'), () =>
      open_student_invoices_dialog(frm)
    )
  },
})

function open_student_invoices_dialog(frm) {
  const today = frappe.datetime.get_today()
  const dialog = new frappe.ui.Dialog({
    title: makes_orders(frm) ? __('Orders for Students') : __('Invoices for Students'),
    fields: [
      {
        fieldname: 'students',
        fieldtype: 'MultiSelectList',
        label: __('Students'),
        reqd: 1,
        get_data: (txt) =>
          frappe.xcall('thirvusoft_bpm.thirvusoft_bpm.custom.py.student_invoices.get_students', {
            fee_schedule: frm.doc.name,
            txt,
          }),
      },
      {
        fieldtype: 'HTML',
        options: `<p class="text-muted small">${__(
          'Children enrolled in {0} for {1} who have no bill for this yet. The bills are created as drafts.',
          [frappe.utils.escape_html(frm.doc.program), frappe.utils.escape_html(frm.doc.academic_year)]
        )}</p>`,
      },
      { fieldtype: 'Section Break' },
      { fieldname: 'posting_date', fieldtype: 'Date', label: __('Posting Date'), reqd: 1, default: today },
      { fieldtype: 'Column Break' },
      {
        fieldname: 'due_date',
        fieldtype: 'Date',
        label: __('Due Date'),
        reqd: 1,
        default: frm.doc.due_date >= today ? frm.doc.due_date : null,
      },
    ],
    primary_action_label: __('Create Drafts'),
    primary_action(values) {
      frappe.call({
        method: 'thirvusoft_bpm.thirvusoft_bpm.custom.py.student_invoices.create_invoices',
        args: { fee_schedule: frm.doc.name, ...values },
        freeze: true,
        freeze_message: __('Creating the drafts'),
        callback(r) {
          if (!r.message) return
          dialog.hide()
          show_student_invoices(r.message)
          frm.reload_doc()
        },
      })
    },
  })
  dialog.show()
}

function show_student_invoices({ doctype, created, failed }) {
  const who = (row) => frappe.utils.escape_html([row.student, row.student_name].filter(Boolean).join(' '))
  const list = (rows, text) => `<ul>${rows.map((row) => `<li>${who(row)}: ${text(row)}</li>`).join('')}</ul>`
  const parts = []
  if (created.length) {
    parts.push(
      `<p>${__('Drafts created: {0}', [created.length])}</p>`,
      list(created, (row) => frappe.utils.get_form_link(doctype, row.invoice, true))
    )
  }
  if (failed.length) {
    parts.push(
      `<p>${__('Not created: {0}', [failed.length])}</p>`,
      list(failed, (row) => frappe.utils.escape_html(row.reason))
    )
  }
  frappe.msgprint({
    title: doctype === 'Sales Order' ? __('Orders for Students') : __('Invoices for Students'),
    message: parts.join(''),
    indicator: failed.length ? 'orange' : 'green',
  })
}
