"""Final E2E pass (2026-12-12): G-01 a shop with no Tax ID, G-02 a shop with no primary address,
G-03 an accepted van e-receipt is recorded as sent and never resent by a bulk run, G-04 the POS
connector lookup works (it filtered on a "disabled" field the doctype does not have)."""

import frappe
import pytest

import erpnext_egypt_compliance.erpnext_eta.einvoice_schema as einvoice_schema
import erpnext_egypt_compliance.erpnext_eta.pre_validation as pre_validation
from erpnext_egypt_compliance.erpnext_eta import eta_patches
from erpnext_egypt_compliance.erpnext_eta.ereceipt_submitter import EReceiptSubmitter

from test_holds import pos_invoice  # noqa: F401 (fixture)


def _customer(monkeypatch, **fields):
    shop = frappe._dict(name="SHOP-1", customer_name="Shop", tax_id=None, customer_primary_address=None)
    shop.update(fields)
    real = frappe.get_doc

    def get_doc(doctype, *a, **k):
        if doctype == "Customer":
            return frappe._dict(as_dict=lambda: shop)
        return real(doctype, *a, **k)

    monkeypatch.setattr(frappe, "get_doc", get_doc)
    monkeypatch.setattr(einvoice_schema, "INVOICE_RAW_DATA", {"customer": "SHOP-1", "grand_total": 1140})


def test_a_shop_with_no_tax_id_is_a_receiver_with_no_id(monkeypatch):
    _customer(monkeypatch, eta_receiver_type="P")  # tax_id is None on the Customer, not missing
    receiver = einvoice_schema.get_receiver()
    assert receiver.type == "P" and receiver.id is None


def test_a_shop_with_no_receiver_type_and_no_tax_id_is_a_person(monkeypatch):
    _customer(monkeypatch, eta_receiver_type=None)
    assert einvoice_schema.get_receiver().type == "P"


def test_a_shop_with_no_primary_address_gets_the_placeholder_address(monkeypatch):
    _customer(monkeypatch, eta_receiver_type="B", tax_id="123-456-789")
    receiver = einvoice_schema.get_receiver()
    assert receiver.id == "123456789"
    assert receiver.address.country == "EG" and receiver.address.buildingNumber == "B0"


def _accept(invoice, monkeypatch):
    log = frappe.get_doc(
        {
            "doctype": "ETA Log",
            "from_doctype": "POS Invoice",
            "pos_profile": "any",
            "documents": [{"reference_doctype": "POS Invoice", "reference_document": invoice}],
        }
    )
    monkeypatch.setattr(type(log), "save", lambda self, *a, **k: self)
    answer = {
        "submissionId": "SUB-1",
        "acceptedDocuments": [{"receiptNumber": invoice, "uuid": "U-1", "longId": "L-1"}],
        "rejectedDocuments": [],
    }
    receipts = {"receipts": [{"header": {"receiptNumber": invoice}}]}
    EReceiptSubmitter.__new__(EReceiptSubmitter)._handle_success_response(answer, receipts, log, "POS Invoice")
    return log


def test_an_accepted_van_receipt_is_marked_sent(pos_invoice, monkeypatch):  # noqa: F811
    log = _accept(pos_invoice, monkeypatch)
    assert frappe.db.get_value("POS Invoice", pos_invoice, "eta_status") == "Submitted"
    row = log.documents[0]
    assert row.accepted and row.uuid == "U-1" and row.long_id == "L-1"


def test_a_bulk_run_does_not_resend_an_accepted_van_receipt(pos_invoice, monkeypatch):  # noqa: F811
    _accept(pos_invoice, monkeypatch)
    sent = []
    monkeypatch.setattr(eta_patches, "submit_ereceipt", lambda name, *a: sent.append(name))
    eta_patches.submit_bulk_ereceipts("POS Invoice", {"name": pos_invoice})
    assert sent == []


def test_the_pos_connector_lookup_writes_no_error_log(monkeypatch):
    def no_log(*a, **k):
        raise AssertionError(f"Error Log written: {a} {k}")

    monkeypatch.setattr(frappe, "log_error", no_log)
    assert pre_validation._get_eta_pos_connector_for_profile("no such POS profile") is None


def test_the_pos_connector_of_a_profile_is_found():
    profiles = frappe.get_all("ETA POS Connector", pluck="pos_profile", limit=1)
    if not profiles:
        pytest.skip("no ETA POS Connector on this site")
    assert pre_validation._get_eta_pos_connector_for_profile(profiles[0]).pos_profile == profiles[0]
