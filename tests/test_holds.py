"""Owner decisions #10 and #11: the Sales Invoice is never blocked for a shop or a free row. A free
row with no list price holds only its ETA document (eta_status "Held") and tells the apps
(eta_document_held hook); a shop whose tax data is incomplete holds it too (eta_hold_reason
"receiver") and tells them through eta_receiver_held; a return receipt is tracked as "Pending" until return receipts exist. Held and pending documents
are never signed, batched or downloaded."""

import frappe
import pytest

import erpnext_egypt_compliance.erpnext_eta.ereceipt_schema as ereceipt_schema
import erpnext_egypt_compliance.erpnext_eta.eta_signer as eta_signer
import erpnext_egypt_compliance.erpnext_eta.pre_validation as pre_validation
from erpnext_egypt_compliance.erpnext_eta.einvoice_schema import ReceiverNotReady
from erpnext_egypt_compliance.erpnext_eta.line_hooks import MissingListPrice
from erpnext_egypt_compliance.erpnext_eta.utils import NOT_TO_SEND


def _einvoice_env(monkeypatch, builder):
    monkeypatch.setattr(frappe, "get_value", lambda doctype, *a, **k: "Co" if doctype == "Sales Invoice" else 0)
    monkeypatch.setattr(
        pre_validation, "get_company_eta_connector", lambda *a, **k: frappe._dict(signature_start_date=None)
    )
    monkeypatch.setattr(pre_validation, "get_invoice_asjson", builder)
    held, receiver = [], []
    paths = {"eta_document_held": ["held"], "eta_receiver_held": ["receiver"]}
    monkeypatch.setattr(frappe, "get_hooks", lambda name, *a, **k: paths.get(name, []))
    recorders = {
        "held": lambda doc, error: held.append((doc.name, error.item_code)),
        "receiver": lambda doc, missing: receiver.append((doc.name, missing)),
    }
    monkeypatch.setattr(frappe, "get_attr", lambda path: recorders[path])
    return held, receiver


def test_a_priceless_gift_holds_the_eta_document_and_never_the_invoice(monkeypatch):
    def missing(*a, **k):
        raise MissingListPrice("X", "PL")

    held, _receiver = _einvoice_env(monkeypatch, missing)
    doc = frappe._dict(name="SINV-H1", posting_date="2026-12-12")
    pre_validation.validate_eta_before_submit(doc)  # no exception: the sale goes through
    assert doc.eta_status == "Held"
    assert held == [("SINV-H1", "X")]


def test_receiver_errors_hold_the_eta_document_and_never_the_invoice(monkeypatch):
    def not_ready(*a, **k):
        e = ReceiverNotReady("x")
        e.missing = ["business_tax_id"]
        raise e

    held, receiver = _einvoice_env(monkeypatch, not_ready)
    doc = frappe._dict(name="SINV-H2", doctype="Sales Invoice", posting_date="2026-12-12")
    pre_validation.validate_eta_before_submit(doc)  # no exception: the sale goes through
    assert (doc.eta_status, doc.eta_hold_reason) == ("Held", "receiver")
    assert receiver == [("SINV-H2", ["business_tax_id"])] and held == []


def test_issuer_errors_still_stop_the_submit(monkeypatch):
    from pydantic import BaseModel

    class _M(BaseModel):
        x: int

    _einvoice_env(monkeypatch, lambda *a, **k: _M(x="no"))
    monkeypatch.setattr(pre_validation, "parse_pydantic_errors", lambda e: ["x"])
    with pytest.raises(frappe.ValidationError):
        pre_validation.validate_eta_before_submit(frappe._dict(name="SINV-H2b", posting_date="2026-12-12"))


def test_a_priced_invoice_is_not_held(monkeypatch):
    held, _receiver = _einvoice_env(monkeypatch, lambda *a, **k: {})
    doc = frappe._dict(name="SINV-H3", posting_date="2026-12-12")
    pre_validation.validate_eta_before_submit(doc)
    assert not doc.get("eta_status") and held == []


def test_a_return_receipt_is_tracked_as_pending(monkeypatch):
    monkeypatch.setattr(pre_validation, "build_erceipt_json", lambda *a, **k: 1 / 0, raising=False)
    doc = frappe._dict(name="SINV-R1", doctype="Sales Invoice", is_return=1)
    pre_validation._validate_ereceipt_before_submit(doc)
    assert doc.eta_status == "Pending"


@pytest.fixture
def invoice():
    name = frappe.get_all("Sales Invoice", pluck="name", limit=1)
    if not name:
        pytest.skip("no Sales Invoice on this site")
    return name[0]


def test_a_return_receipt_is_never_downloaded_as_a_sale(invoice, monkeypatch):
    frappe.db.set_value("Sales Invoice", invoice, "is_return", 1, update_modified=False)
    monkeypatch.setattr(ereceipt_schema, "build_erceipt_json", lambda *a, **k: 1 / 0)
    with pytest.raises(frappe.ValidationError):
        ereceipt_schema.download_ereceipt_json(invoice, "Sales Invoice")


def test_submitting_a_return_receipt_marks_it_pending(invoice, monkeypatch):
    frappe.db.set_value("Sales Invoice", invoice, {"is_return": 1, "eta_status": ""}, update_modified=False)
    monkeypatch.setattr(ereceipt_schema, "build_erceipt_json", lambda *a, **k: 1 / 0)
    ereceipt_schema.submit_ereceipt(invoice, "any", "Sales Invoice")
    assert frappe.db.get_value("Sales Invoice", invoice, "eta_status") == "Pending"


@pytest.mark.parametrize("status,listed", [(None, True), ("", True), ("Held", False), ("Pending", False)])
def test_held_and_pending_documents_are_never_signed(invoice, status, listed):
    frappe.db.set_value(
        "Sales Invoice", invoice, {"eta_status": status, "eta_signature": ""}, update_modified=False
    )
    filters = [["name", "=", invoice], ["eta_status", "not in", NOT_TO_SEND]]
    assert bool(frappe.get_all("Sales Invoice", filters=filters)) is listed


# --- final review M2: a van e-receipt (POS Invoice) is held, recorded and alerted once -----------


def _pos_status_field():
    """POS Invoice-eta_status as this app's fixture makes it (a migrate syncs it); additive DDL."""
    if frappe.db.has_column("POS Invoice", "eta_status"):
        return
    import json, os

    path = os.path.join(os.path.dirname(ereceipt_schema.__file__), "..", "fixtures", "custom_field.json")
    field = [f for f in json.load(open(path)) if f["name"] == "POS Invoice-eta_status"][0]
    frappe.get_doc({k: v for k, v in field.items() if k not in ("modified",)}).insert(ignore_permissions=True)


@pytest.fixture
def pos_invoice():
    _pos_status_field()
    name = frappe.get_all("POS Invoice", {"docstatus": 1, "is_return": 0}, pluck="name", limit=1)
    if not name:
        pytest.skip("no POS Invoice on this site")
    frappe.db.set_value("POS Invoice", name[0], "eta_status", "", update_modified=False)
    return name[0]


def _priceless(monkeypatch):
    def missing(*a, **k):
        raise MissingListPrice("X", "PL")

    monkeypatch.setattr(ereceipt_schema, "build_erceipt_json", missing)
    monkeypatch.setattr(ereceipt_schema, "check_invoice_permission", lambda *a, **k: None)
    alerts, shown = [], []
    real_hooks = frappe.get_hooks
    monkeypatch.setattr(
        frappe, "get_hooks", lambda name, *a, **k: ["held"] if name == "eta_document_held" else real_hooks(name, *a, **k)
    )
    real_attr = frappe.get_attr
    monkeypatch.setattr(
        frappe, "get_attr", lambda path: (lambda doc, error: alerts.append(doc.name)) if path == "held" else real_attr(path)
    )
    monkeypatch.setattr(frappe, "msgprint", lambda *a, **k: shown.append(a))
    return alerts, shown


def test_a_held_van_receipt_is_recorded_and_alerted_once(pos_invoice, monkeypatch):
    alerts, shown = _priceless(monkeypatch)
    for _ in range(3):  # three clicks on "Submit e-Receipt", or three bulk runs
        ereceipt_schema.submit_ereceipt(pos_invoice, "any", "POS Invoice")
    assert frappe.db.get_value("POS Invoice", pos_invoice, "eta_status") == "Held"
    assert alerts == [pos_invoice]  # the bell once, when it first became held
    assert len(shown) == 3  # the clicker is told every time that it is held


def test_a_bulk_run_skips_held_van_receipts(pos_invoice, monkeypatch):
    from erpnext_egypt_compliance.erpnext_eta import eta_patches

    frappe.db.set_value("POS Invoice", pos_invoice, "eta_status", "Held", update_modified=False)
    sent = []
    monkeypatch.setattr(eta_patches, "submit_ereceipt", lambda name, *a: sent.append(name))
    eta_patches.submit_bulk_ereceipts("POS Invoice", {"name": pos_invoice})
    assert sent == []
