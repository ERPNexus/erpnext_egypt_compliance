import json
import os

import frappe
import pytest

from erpnext_egypt_compliance import hooks
from erpnext_egypt_compliance.erpnext_eta import einvoice_schema, utils

from test_e2e_final_fixes import _customer  # noqa: F401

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


@pytest.mark.parametrize("fields,total,code", [
    ({"eta_receiver_type": "B"}, 100, "business_tax_id"),
    ({"eta_receiver_type": "B", "tax_id": "12345"}, 100, "business_tax_id"),  # compliance rule
    ({"eta_receiver_type": "P"}, 25000, "person_national_id"),  # compliance rule
    ({"eta_receiver_type": "P", "tax_id": "123"}, 45000, "person_national_id"),
    ({"eta_receiver_type": "F"}, 100, "foreign_tax_id"),
    ({"eta_receiver_type": "F", "tax_id": "X1"}, 100, "foreign_address"),
])
def test_each_receiver_rule_names_what_is_missing(monkeypatch, fields, total, code):
    _customer(monkeypatch, **fields)
    einvoice_schema.INVOICE_RAW_DATA["grand_total"] = total
    with pytest.raises(einvoice_schema.ReceiverNotReady) as e:
        einvoice_schema.validate_receiver_compliance(einvoice_schema.get_receiver())
    assert e.value.missing == [code]


@pytest.mark.parametrize("address,code", [
    ({"state": None, "city": "C"}, "governorate"),
    ({"state": "Cairo", "city": None}, "address"),
])
def test_an_incomplete_address_is_a_receiver_error(monkeypatch, address, code):
    _customer(monkeypatch, eta_receiver_type="B", tax_id="123456789", customer_primary_address="ADDR-1")
    fields = {"country": "Egypt", "address_line1": "S", "building_number": None, **address}
    real = frappe.get_doc

    def get_doc(doctype, *a, **k):
        if doctype == "Address":
            return frappe._dict(fields)
        return real(doctype, *a, **k)

    monkeypatch.setattr(frappe, "get_doc", get_doc)
    monkeypatch.setattr(frappe.db, "get_value", lambda *a, **k: "EG")
    with pytest.raises(einvoice_schema.ReceiverNotReady) as e:
        einvoice_schema.get_receiver()
    assert e.value.missing == [code]


def test_a_person_under_the_threshold_is_ready(monkeypatch):
    _customer(monkeypatch, eta_receiver_type="P")
    einvoice_schema.INVOICE_RAW_DATA["grand_total"] = 24999.99
    assert einvoice_schema.validate_receiver_compliance(einvoice_schema.get_receiver()) is True


def test_a_receiver_error_is_still_a_validation_error():
    assert issubclass(einvoice_schema.ReceiverNotReady, frappe.ValidationError)
