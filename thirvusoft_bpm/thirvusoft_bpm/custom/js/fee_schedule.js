// BILL-35: totals, progress and the button that creates the bills of a schedule, in place of Education's "refresh".
// That one reads Education Settings, which accounts may not do on v16 (a message on every schedule, and no button),
// and has no button after a run that failed or was interrupted.
// BILL-31: bills for chosen students, for example a child who joined after the bill run.
// BILL-22: a Full Year schedule makes Sales Orders, every other schedule with an installment Sales Invoices.

frappe.ui.form.off('Fee Schedule', 'refresh')

const makes_orders = (frm) => frm.doc.__onload?.bill_doctype === 'Sales Order'

frappe.ui.form.on('Fee Schedule', {
  refresh(frm) {
    show_totals(frm)
    if (frm.doc.status === 'In Process' && frm.doc.__onload?.is_creating) {
      frm.dashboard.add_progress('Fee Creation Status', '0') // the name that Education's progress messages move
      return
    }
    if (frm.doc.docstatus !== 1) return
    if (!frappe.model.can_create(makes_orders(frm) ? 'Sales Order' : 'Sales Invoice')) return
    add_create_button(frm)
    frm.add_custom_button(makes_orders(frm) ? __('Orders for Students') : __('Invoices for Students'), () =>
      open_student_invoices_dialog(frm)
    )
  },
})

function show_totals(frm) {
  const info = frm.doc.__onload?.dashboard_info
  if (frm.is_new() || !info || !['Order Created', 'Invoice Created'].includes(frm.doc.status)) return
  frm.dashboard.add_indicator(
    __('Total Collected: {0}', [format_currency(info.total_paid, info.currency)]),
    'blue'
  )
  frm.dashboard.add_indicator(
    __('Total Outstanding: {0}', [format_currency(info.total_unpaid, info.currency)]),
    info.total_unpaid ? 'orange' : 'green'
  )
}

function add_create_button(frm) {
  if (!['Invoice Pending', 'Order Pending', 'Failed', 'In Process'].includes(frm.doc.status)) return
  const label = makes_orders(frm) ? __('Create Sales Order') : __('Create Sales Invoice')
  if (frm.doc.status === 'Failed') {
    frm.set_intro(
      __('Some children have no bill. The reason is in {0} at the end of this page. Correct it and click {1} again: only the missing ones are created.', [
        __('Error Log').bold(),
        label.bold(),
      ]),
      'red'
    )
  } else if (frm.doc.status === 'In Process') {
    // Nothing is working on it any more.
    frm.set_intro(
      __('The work stopped before every child had a bill. Click {0} again: only the missing ones are created.', [
        label.bold(),
      ]),
      'orange'
    )
  }
  frm.add_custom_button(label, () =>
    frappe.call({ method: 'create_fees', doc: frm.doc, freeze: true, callback: () => frm.refresh() })
  )
}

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
