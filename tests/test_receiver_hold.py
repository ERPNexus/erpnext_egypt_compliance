import json
import os

import frappe

from erpnext_egypt_compliance import hooks
from erpnext_egypt_compliance.erpnext_eta import utils

FIELD = "Sales Invoice-eta_hold_reason"


def test_hold_records_its_reason():
    doc = frappe._dict(doctype="Sales Invoice", name="SINV-RH1")
    utils.hold(doc, utils.HELD, reason=utils.RECEIVER)
    assert (doc.eta_status, doc.eta_hold_reason) == ("Held", "receiver")


def test_a_hold_with_no_error_calls_no_gift_listener(monkeypatch):
    called = []
    monkeypatch.setattr(frappe, "get_hooks", lambda name, *a, **k: ["x"] if name == "eta_document_held" else [])
    monkeypatch.setattr(frappe, "get_attr", lambda path: lambda *a: called.append(a))
    utils.hold(frappe._dict(doctype="Sales Invoice", name="SINV-RH2"), utils.HELD, reason=utils.RECEIVER)
    assert called == []


def test_a_pending_return_has_no_reason():
    doc = frappe._dict(doctype="Sales Invoice", name="SINV-RH3")
    utils.hold(doc, utils.PENDING)
    assert not doc.get("eta_hold_reason")


def test_hold_writes_no_reason_where_the_column_is_missing(monkeypatch):
    writes = []
    monkeypatch.setattr(frappe.db, "has_column", lambda dt, col: False)
    monkeypatch.setattr(frappe.db, "set_value", lambda dt, name, field, value=None, **k: writes.append(field))
    utils.hold(frappe._dict(doctype="POS Invoice", name="POS-1"), utils.HELD, write=True, reason=utils.GIFT_PRICE)
    assert writes == ["eta_status"]


def test_the_reason_field_is_in_the_fixture_and_its_filter():
    path = os.path.join(os.path.dirname(hooks.__file__), "fixtures", "custom_field.json")
    with open(path) as f:
        row = next(r for r in json.load(f) if r["name"] == FIELD)
    assert row["options"] == "\ngift_price\nreceiver"
    assert row["read_only"] == 1 and row["no_copy"] == 1
    custom = next(f for f in hooks.fixtures if isinstance(f, dict) and f.get("dt") == "Custom Field")
    assert FIELD in custom["filters"][0][2]
