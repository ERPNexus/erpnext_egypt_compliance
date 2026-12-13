
import frappe
from erpnext_egypt_compliance.erpnext_eta.ereceipt_schema import submit_ereceipt
from erpnext_egypt_compliance.erpnext_eta.utils import ALREADY_SENT, NOT_TO_SEND

def submit_bulk_ereceipts(doctype: str, filters: dict):
	args = frappe._dict(filters)
	if frappe.db.has_column(doctype, "eta_status"):
		# held (a gift with no price) or pending (a return): never sent, so never retried here; one
		# already accepted by ETA is not sent again
		args.setdefault("eta_status", ["not in", NOT_TO_SEND + ALREADY_SENT])
	douments = frappe.db.get_all(
		doctype,
		filters=args,
		fields=["name", "pos_profile"]
	)
	for doc in douments:
		print(f"Proccess {doc.name}")
		submit_ereceipt(doc.name, doc.get("pos_profile"), doctype, False)
	print("Done :)")