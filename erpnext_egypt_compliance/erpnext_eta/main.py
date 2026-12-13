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
from frappe.query_builder.functions import CombineDatetime, IfNull
from frappe.utils import add_days, add_to_date, getdate, now_datetime, nowdate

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
    

def _batch_candidates(company, window, delay):
    """Signed, unsent invoices of the company posted inside ETA's issuance window and past the
    connector's delay, the oldest first. Both cutoffs are in the query (final review m3), so
    invoices outside them never take the batch's places."""
    si = frappe.qb.DocType("Sales Invoice")
    posted = CombineDatetime(si.posting_date, si.posting_time)
    now = now_datetime()
    oldest = add_to_date(now, hours=-window)
    query = (
        frappe.qb.from_(si)
        .select(si.name)
        .where(
            (si.company == company)
            & (si.docstatus == 1)
            & (IfNull(si.eta_signature, "") != "")
            & (IfNull(si.eta_status, "") == "")
            & (IfNull(si.eta_submission_id, "") == "")
            & (si.posting_date >= getdate(oldest))  # the date index; the exact cut is next
            & (posted >= oldest)
        )
        .orderby(si.posting_date)
        .orderby(si.posting_time)
    )
    if delay and delay > 0:
        query = query.where(posted <= add_to_date(now, hours=-delay))
    return query.run(pluck=True)


def get_batch_invoices(company):
    try:
        connector = get_company_eta_connector(company, throw_if_no_connector=False)
        if not connector:
            return

        if connector.submission_mode=="Manual":
            return

        batch_size = connector.eta_batch_size or 10
        # not only today's: an invoice held for a missing gift price and released on a later day is
        # sent while ETA still accepts it, the oldest first. Only names, inside the window: the
        # loop below takes the first batch_size that build, so failing ones never stall the batch.
        docs = _batch_candidates(company, _issuance_window_hours(connector), connector.delay_in_hours)
    except Exception:
        frappe.log_error(title="Auto Submission Error", message=frappe.get_traceback())
        return

    einvoices = []
    for docname in docs:
        if len(einvoices) >= batch_size:
            break
        try:
            einvoices.append(get_invoice_asjson(docname, as_dict=True))
        except Exception:
            # one invoice that cannot be built is logged and skipped: the rest still go out
            frappe.log_error(
                title="Auto Submission Error",
                message=frappe.get_traceback(),
                reference_doctype="Sales Invoice",
                reference_name=docname,
            )

    if not einvoices:
        frappe.logger().info(f"No invoices to submit for {company}")
        return

    try:
        submit_einvoice_background_logger(einvoices, connector, submitted_by="Agent")
    except Exception:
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
