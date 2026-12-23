import frappe


def update_student_table(name):
    """Rebuild the TS Student Guardian list on a Guardian (internal; called from Student validate)."""
    if name:
        gd_doc = frappe.get_doc("Guardian",name)
        gd_doc.ts_students = []
        # parenttype: guardians are on Student Applicants too, and those are not students yet
        students = frappe.get_all(
            "Student Guardian", filters={"guardian": gd_doc.name, "parenttype": "Student"}, fields=["parent"]
        )
        for student in students:
            gd_doc.append("ts_students",
                {
                    "student": student.parent,
                    "student_name": frappe.db.get_value("Student", student.parent, "student_name"),
                }
            )
        # gd_doc.update({'ts_students':table_list})
        gd_doc.save()
        gd_doc.reload()
    return 1
        
