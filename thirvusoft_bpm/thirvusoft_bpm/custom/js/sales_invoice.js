frappe.ui.form.on('Sales Invoice', {
    refresh : function(frm){
        // BILL-29: a Full Year invoice is an offer and takes no advance.
        const is_offer = frm.doc.custom_installment_type === "Full Year"
        if (frm.is_new() || frm.doc.docstatus !== 0 || frm.doc.is_return || is_offer) return
        frm.add_custom_button(__("Set Advance"), () => {
            if (frm.is_dirty()) frappe.throw(__("Save the invoice first."))
            thirvusoft_bpm.set_advance(frm.doc.company, [frm.doc.name], () => frm.reload_doc())
        })
    },
    customer : function(frm){
        if (frm.doc.customer){
            frappe.db.get_value("Student",{"customer":frm.doc.customer,"enabled":1},["name","virtual_account"]).then( result => {
                if (result.message){
                    frm.set_value("student",result.message.name)
                    // frm.set_value("custom_virtual_account",result.message.virtual_account)
                    frm.refresh_fields(["student"])
                }
            })
        }
    },
    student : function(frm){
        if (frm.doc.student){
            guardian_emails(frm)
        }
    }
})


function guardian_emails(frm){
    frappe.call({
        method: "thirvusoft_bpm.thirvusoft_bpm.custom.py.sales_invoice.guardian_emails",
        args : {
            student : frm.doc.student
        },
        callback(r) {
            if (r.message)
                frm.set_value("student_email",r.message.concatenated_emails)
                frm.set_value("program_enrollment",r.message.program_enrollment)
                frm.set_value("program",r.message.program)
                frm.refresh_fields(["student_email","program_enrollment","program"])
        }

    })
}
