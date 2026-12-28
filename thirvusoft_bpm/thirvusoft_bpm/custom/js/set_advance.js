// BILL-29: Set Advance, for the drafts selected in the list and for one draft on its form.
// It starts with the Company's advance account. The Outstanding Receivable Account is not offered: its balance is
// on the bill already, as Previous Outstanding Amount.

frappe.provide('thirvusoft_bpm')

thirvusoft_bpm.set_advance = async function (company, invoices, done) {
  const { message: settings } = await frappe.db.get_value('Company', company, [
    'default_advance_received_account',
    'outstanding_receivable_account',
  ])
  const advance = settings.default_advance_received_account
  const previous = settings.outstanding_receivable_account
  const rows = advance ? [{ account: advance }] : []

  const dialog = new frappe.ui.Dialog({
    title: __('Set Advance'),
    fields: [
      {
        fieldname: 'accounts',
        fieldtype: 'Table',
        label: __('Take advances from'),
        reqd: 1,
        data: rows,
        get_data: () => rows,
        fields: [
          {
            fieldname: 'account',
            fieldtype: 'Link',
            options: 'Account',
            label: __('Account'),
            in_list_view: 1,
            get_query: () => ({
              filters: { company, is_group: 0, ...(previous ? { name: ['!=', previous] } : {}) },
            }),
          },
        ],
      },
      {
        fieldtype: 'HTML',
        options: previous
          ? `<p class="text-muted small">${__(
              'The balance of {0} is on the bill already, as Previous Outstanding Amount.',
              [frappe.utils.escape_html(previous)]
            )}</p>`
          : '',
      },
    ],
    primary_action_label:
      invoices.length > 1 ? __('Set Advance on {0} drafts', [invoices.length]) : __('Set Advance'),
    async primary_action(values) {
      const accounts = (values.accounts || []).filter((row) => row.account)
      if (!accounts.length) frappe.throw(__('Choose the account with the advances.'))
      dialog.hide()
      const total = { with_advance: 0, amount: 0, without: 0, skipped: [] }
      try {
        // In parts, so that a whole class does not run into the time limit of one request.
        for (let start = 0; start < invoices.length; start += 20) {
          frappe.dom.freeze(__('Setting advances: {0} of {1}', [start, invoices.length]))
          const part = await frappe
            .xcall('thirvusoft_bpm.thirvusoft_bpm.custom.py.sales_invoice.update_advance', {
              list_of_docs: invoices.slice(start, start + 20),
              accounts,
            })
            .finally(() => frappe.dom.unfreeze())
          total.with_advance += part.with_advance
          total.amount += part.amount
          total.without += part.without
          total.skipped.push(...part.skipped)
        }
        show_set_advance_result(company, total)
      } finally {
        done && done()
      }
    },
  })
  dialog.show()
}

function show_set_advance_result(company, total) {
  const currency = frappe.get_doc(':Company', company)?.default_currency
  const lines = [
    __('Drafts with an advance: {0}, together {1}', [
      total.with_advance,
      format_currency(total.amount, currency),
    ]),
    __('Drafts without an advance: {0}', [total.without]),
  ]
  if (total.skipped.length) lines.push(__('Not changed: {0}', [total.skipped.length]))
  const skipped = total.skipped
    .map(
      (row) =>
        `<li>${frappe.utils.get_form_link('Sales Invoice', row.invoice, true)}: ${frappe.utils.escape_html(
          row.reason
        )}</li>`
    )
    .join('')
  frappe.msgprint({
    title: __('Set Advance'),
    message: lines.map((line) => `<p>${line}</p>`).join('') + (skipped ? `<ul>${skipped}</ul>` : ''),
    indicator: total.skipped.length ? 'orange' : 'green',
  })
}
