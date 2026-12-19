import json
import os

import frappe
import pytest

from erpnext_egypt_compliance import hooks
from erpnext_egypt_compliance.erpnext_eta import einvoice_schema, pre_validation, utils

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
    assert row["print_hide"] == 1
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


def test_hold_writes_the_status_and_the_reason_where_the_column_exists(monkeypatch):
    writes = []
    monkeypatch.setattr(frappe.db, "has_column", lambda dt, col: True)
    monkeypatch.setattr(frappe.db, "set_value", lambda dt, name, field, value=None, **k: writes.append((field, value)))
    utils.hold(frappe._dict(doctype="Sales Invoice", name="SINV-W1"), utils.HELD, write=True, reason=utils.RECEIVER)
    assert writes == [("eta_status", "Held"), ("eta_hold_reason", "receiver")]


@pytest.mark.parametrize("has_column,fields", [(True, ["eta_status", "eta_hold_reason"]), (False, ["eta_status"])])
def test_clear_hold_resets_the_reason_only_where_the_column_exists(monkeypatch, has_column, fields):
    writes = []
    monkeypatch.setattr(frappe.db, "has_column", lambda dt, col: has_column)
    monkeypatch.setattr(frappe.db, "set_value", lambda dt, name, field, value=None, **k: writes.append((field, value)))
    utils.clear_hold("Sales Invoice", "X")
    assert writes == [(f, "") for f in fields]


def test_a_customer_with_no_name_is_a_receiver_error_named_name(monkeypatch):
    _customer(monkeypatch, eta_receiver_type="P", customer_name=None)
    with pytest.raises(einvoice_schema.ReceiverNotReady) as e:
        einvoice_schema.get_receiver()
    assert e.value.missing == ["name"]


def _hold_env(monkeypatch, builder, signature_start_date=None, paths=None):
    monkeypatch.setattr(frappe, "get_value", lambda doctype, *a, **k: "Co" if doctype == "Sales Invoice" else 0)
    monkeypatch.setattr(
        pre_validation, "get_company_eta_connector", lambda *a, **k: frappe._dict(signature_start_date=signature_start_date)
    )
    monkeypatch.setattr(pre_validation, "get_invoice_asjson", builder)
    monkeypatch.setattr(frappe, "get_hooks", lambda name, *a, **k: (paths or {}).get(name, []))


def test_no_connector_means_no_hold_and_no_hook(monkeypatch):  # design 13: e-invoicing OFF
    monkeypatch.setattr(frappe, "get_value", lambda doctype, *a, **k: "Co" if doctype == "Sales Invoice" else 0)
    monkeypatch.setattr(pre_validation, "get_company_eta_connector", lambda *a, **k: None)
    monkeypatch.setattr(pre_validation, "get_invoice_asjson", lambda *a, **k: 1 / 0)  # never built
    called = []
    monkeypatch.setattr(pre_validation, "notify_receiver_held", lambda *a: called.append(a))
    doc = frappe._dict(name="SINV-OFF", doctype="Sales Invoice", posting_date="2026-12-12")
    pre_validation.validate_eta_before_submit(doc)
    assert not doc.get("eta_status") and not doc.get("eta_hold_reason") and called == []


def test_before_the_signature_start_date_nothing_is_held(monkeypatch):
    _hold_env(monkeypatch, lambda *a, **k: 1 / 0, signature_start_date="2027-01-01")
    called = []
    monkeypatch.setattr(pre_validation, "notify_receiver_held", lambda *a: called.append(a))
    doc = frappe._dict(name="SINV-EARLY", doctype="Sales Invoice", posting_date="2026-12-12")
    pre_validation.validate_eta_before_submit(doc)
    assert not doc.get("eta_status") and not doc.get("eta_hold_reason") and called == []


def test_a_receiver_hold_leaves_no_message(monkeypatch):
    def not_ready(*a, **k):
        einvoice_schema.receiver_not_ready("governorate", "m")

    _hold_env(monkeypatch, not_ready)
    frappe.clear_messages()
    doc = frappe._dict(name="SINV-MSG", doctype="Sales Invoice", posting_date="2026-12-12")
    pre_validation.validate_eta_before_submit(doc)
    assert doc.eta_status == "Held" and frappe.get_message_log() == []


def test_a_muted_receiver_hold_keeps_the_earlier_message(monkeypatch):
    def not_ready(*a, **k):
        einvoice_schema.receiver_not_ready("governorate", "m")

    _hold_env(monkeypatch, not_ready)
    frappe.clear_messages()
    frappe.msgprint("earlier")
    monkeypatch.setattr(frappe.flags, "mute_messages", True)
    doc = frappe._dict(name="SINV-MUTE", doctype="Sales Invoice", posting_date="2026-12-12")
    pre_validation.validate_eta_before_submit(doc)
    assert doc.eta_status == "Held"
    assert [m["message"] for m in map(frappe.parse_json, frappe.get_message_log())] == ["earlier"]
    frappe.clear_messages()


def test_a_bare_receiver_error_has_no_missing_codes_and_still_holds(monkeypatch):
    assert einvoice_schema.ReceiverNotReady("x").missing == []

    def bare(*a, **k):
        raise einvoice_schema.ReceiverNotReady("x")

    _hold_env(monkeypatch, bare, paths={"eta_receiver_held": ["good"]})
    calls = []
    monkeypatch.setattr(frappe, "get_attr", lambda path: lambda doc, missing: calls.append(missing))
    doc = frappe._dict(name="SINV-BARE", doctype="Sales Invoice", posting_date="2026-12-12")
    pre_validation.validate_eta_before_submit(doc)
    assert doc.eta_hold_reason == "receiver" and calls == [[]]


def test_receiver_wins_over_a_priceless_gift(monkeypatch):
    def not_ready(*a, **k):
        einvoice_schema.receiver_not_ready("address", "m")  # the real builder checks the receiver before the lines

    _hold_env(monkeypatch, not_ready, paths={"eta_document_held": ["gift"]})
    gifts = []
    monkeypatch.setattr(frappe, "get_attr", lambda path: lambda *a: gifts.append(a))
    doc = frappe._dict(name="SINV-RW", doctype="Sales Invoice", posting_date="2026-12-12")
    pre_validation.validate_eta_before_submit(doc)
    assert doc.eta_hold_reason == "receiver" and gifts == []


def test_a_failing_listener_never_blocks_the_submit(monkeypatch):
    def not_ready(*a, **k):
        einvoice_schema.receiver_not_ready("name", "m")

    _hold_env(monkeypatch, not_ready, paths={"eta_receiver_held": ["bad", "good"]})
    calls, logged = [], []

    def bad(doc, missing):
        raise RuntimeError("boom")

    handlers = {"bad": bad, "good": lambda doc, missing: calls.append((doc.name, missing))}
    monkeypatch.setattr(frappe, "get_attr", lambda path: handlers[path])
    monkeypatch.setattr(frappe, "log_error", lambda *a, **k: logged.append(k.get("title", a[0] if a else None)))
    doc = frappe._dict(name="SINV-BAD", doctype="Sales Invoice", posting_date="2026-12-12")
    pre_validation.validate_eta_before_submit(doc)
    assert doc.eta_status == "Held"
    assert calls == [("SINV-BAD", ["name"])]
    assert logged == ["eta_receiver_held"]
