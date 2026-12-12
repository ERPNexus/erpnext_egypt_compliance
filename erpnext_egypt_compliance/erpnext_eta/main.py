import json

import frappe
from frappe import _
from erpnext_egypt_compliance.erpnext_eta.einvoice_schema import get_invoice_asjson

from erpnext_egypt_compliance.erpnext_eta.legacy_einvoice import (
    get_eta_inv_datetime_diff )

from erpnext_egypt_compliance.erpnext_eta.utils import (
    check_invoice_permission, download_eta_invoice_json, update_eta_docstatus
)
from erpnext_egypt_compliance.erpnext_eta.doctype.eta_log.einvoice_logging_utils import submit_einvoice_feedback_logger, submit_einvoice_background_logger
from erpnext_egypt_compliance.erpnext_eta.utils import get_company_eta_connector
from erpnext_egypt_compliance.erpnext_eta.einvoice_submitter import EInvoiceSubmitter
from frappe.utils import add_days, nowdate

# ETA refuses a document issued more than 7 days ago (SDK: document validation, dateTimeIssued);
# a connector's E-Invoice Submission Grace Period (hours) narrows it
ETA_ISSUANCE_DAYS = 7


def _issuance_window_hours(connector) -> float:
    return connector.get("einvoice_submission_grace_period") or ETA_ISSUANCE_DAYS * 24

@frappe.whitelist()
def download_eta_inv_json(docname):
    check_invoice_permission(docname)
    try:
        file_content = get_invoice_asjson(docname)

        return download_eta_invoice_json(docname, file_content)
    except Exception as e:
        frappe.throw(_("{0}").format(str(e)), title=_("ETA Validation"))

@frappe.whitelist()
def get_eta_pdf(docname):
    check_invoice_permission(docname)
    try:
        sinv_doc_company = frappe.get_value("Sales Invoice", docname, "company")
        if not sinv_doc_company:
            frappe.throw(_("Company not found for the Sales Invoice"))

        connector = get_company_eta_connector(sinv_doc_company)
        if not connector:
            frappe.throw(_("ETA Connector not found for company {0}").format(sinv_doc_company))

        einvoice_submitter = EInvoiceSubmitter(connector)
        return einvoice_submitter.download_eta_pdf(docname)

    except Exception as e:
        frappe.log_error(f"ETA PDF Download Error for invoice {docname}: {str(e)}")
        frappe.throw(f"Error downloading PDF: {str(e)}")

@frappe.whitelist()
def fetch_eta_status(docname):
    check_invoice_permission(docname)
    company = frappe.get_value("Sales Invoice", docname, "company")
    connector = get_company_eta_connector(company)
    return update_eta_docstatus(connector, docname)
    

def get_batch_invoices(company):
    try:
        
        einvoices=[]
        connector = get_company_eta_connector(company, throw_if_no_connector=False)
        if not connector:
            return

        if connector.submission_mode=="Manual":
            return

        batch_size=connector.eta_batch_size or 10
        window = _issuance_window_hours(connector)
        # not only today's: an invoice held for a missing gift price and released on a later day is
        # sent while ETA still accepts it, the oldest first
        docs = frappe.get_all(
            "Sales Invoice",
            filters=[
                ["company", "=", company],
                ["eta_signature", "!=", ""],
                ["docstatus", "=", 1],
                ["eta_status", "=", ""],
                ["eta_submission_id", "=", ""],
                ["posting_date", ">=", add_days(nowdate(), -int(-(-window // 24)))],
            ],
            order_by="posting_date asc, posting_time asc",
            pluck="name",
            limit=batch_size,
        )

        for docname in docs:
            submit_inv = True
            time_diff = get_eta_inv_datetime_diff(docname)
            
            if connector.delay_in_hours > 0:
                if time_diff < connector.delay_in_hours:
                    submit_inv = False
            if time_diff > window:
                submit_inv = False  # past ETA's issuance window: ETA would reject it

            # if connector.enable_eta_grace_period_validation and time_diff > connector.einvoice_submission_grace_period:
            #     submit_inv = False

            if submit_inv:
                inv = get_invoice_asjson(docname, as_dict=True)
                einvoices.append(inv)

        if not einvoices:
            frappe.logger().info(f"No invoices to submit for {company}")
            return  
        
        submit_einvoice_background_logger(einvoices, connector , submitted_by="Agent")
               
                 
    except Exception as e:
        frappe.log_error(title="Auto Submission Error", message=frappe.get_traceback())
        

def autosubmit_eta_batch_process():
    
    companies = frappe.get_all("Company", pluck="name")
    for company in companies:
        try:
            get_batch_invoices(company)
        except Exception as e:
            frappe.log_error(title="Auto Submission Error", message=frappe.get_traceback())


def autosubmit_eta_live_submission(docname, connector):
    inv = get_invoice_asjson(docname, as_dict=True)
    submit_einvoice_background_logger(inv, connector, submitted_by="Agent")


@frappe.whitelist()
def submit_eta_invoice(docname, submission_reason=None):
    check_invoice_permission(docname, "write")
    try:
       
        submitted_by = frappe.session.user
        company = frappe.get_value("Sales Invoice", docname, "company")
        connector= get_company_eta_connector(company)
        inv = get_invoice_asjson(docname, as_dict=True)
        submit_einvoice_feedback_logger(inv, connector, submitted_by, submission_reason)

    except Exception as e:
        frappe.throw(_("Error submitting ETA invoice: {0}").format(str(e)), title=_("ETA Validation"))


@frappe.whitelist()
def check_existing_eta_logs(docname):
    """Check if there are existing ETA logs for this invoice"""
    check_invoice_permission(docname)
    try:
        existing_logs = frappe.get_all(
            "ETA Log Documents",
            filters={
                "reference_doctype": "Sales Invoice",
                "reference_document": docname
            },
            
            fields=["parent"],
            limit=1
        )
        
        return {"has_existing_logs": len(existing_logs) > 0}
        
    except Exception as e:
        frappe.log_error(f"Error checking existing ETA logs: {str(e)}")
        return {"has_existing_logs": False}


@frappe.whitelist()
def cancel_eta_invoice(docname, reason):
    check_invoice_permission(docname, "write")
    try:
        doc = frappe.get_doc("Sales Invoice", docname)
        connector = get_company_eta_connector(doc.company)
        if not connector:
            frappe.throw(_("ETA Connector not found for company {0}").format(doc.company))
            
        einvoice_submitter = EInvoiceSubmitter(connector)
        response = einvoice_submitter.cancel_document(doc.eta_uuid, reason)
        
        if response.get("status_code") == 200:
            doc.eta_status = "Cancelled"
            doc.eta_cancellation_reason = reason
            doc.save()
            return {"status": "success"}
        
        # Handle error responses
        error_message = "An unknown error occurred"
        
        if isinstance(response, dict):
            if response.get("error"):
                error = response.get("error")
                if isinstance(error, dict) and error.get("details"):
                    details = error.get("details")
                    if isinstance(details, list) and details and isinstance(details[0], dict):
                        error_message = details[0].get("message") or error_message
                elif isinstance(error, dict) and error.get("message"):
                    error_message = error.get("message")
                elif isinstance(error, str):
                    error_message = error
            elif response.get("message"):
                error_message = response.get("message")
        
        frappe.log_error(f"ETA Cancellation Error: {str(response)}", "ETA Cancellation Error")
        return {"status": "error", "message": error_message}
        
    except Exception as e:
        frappe.log_error(f"ETA Invoice Cancellation Error: {str(e)}")
        return {"status": "error", "message": str(e)}
