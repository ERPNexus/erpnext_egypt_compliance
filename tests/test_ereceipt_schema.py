import json

import frappe
import pytest

from erpnext_egypt_compliance.erpnext_eta import ereceipt_schema


def _row(**kw):
    row = frappe._dict(
        item_code="X", item_name="X", qty=10, net_rate=95, net_amount=950, discount_amount=5, uom="Nos"
    )
    row.update(kw)
    return row


def _setup(monkeypatch, rows, rate=None):
    taxes = []
    if rate is not None:
        taxes = [frappe._dict(item_wise_tax_detail=json.dumps({"X": [rate, 0]}))]
    monkeypatch.setattr(ereceipt_schema, "POS_INVOICE_RAW_DATA", frappe._dict(items=rows, taxes=taxes))
    monkeypatch.setattr(frappe, "get_value", lambda *a, **k: "EA")


def test_total_sale_multiplies_discount_by_qty(monkeypatch):
    row = _row()
    _setup(monkeypatch, [row], 14)
    assert ereceipt_schema._get_item_metrics(row)["total_sale"] == 1000


def test_item_total_uses_row_tax_rate(monkeypatch):
    row = _row()
    _setup(monkeypatch, [row], 5)
    assert ereceipt_schema._get_item_metrics(row)["item_total"] == 997.5


def test_no_tax_rows_means_no_tax(monkeypatch):
    row = _row()
    _setup(monkeypatch, [row])
    assert ereceipt_schema._get_item_metrics(row)["item_total"] == 950


def test_item_tax_rate_fallback_when_no_tax_rows(monkeypatch):
    row = _row(tax_rate=5)
    _setup(monkeypatch, [row])
    assert ereceipt_schema._get_item_metrics(row)["item_total"] == 997.5


def test_14_percent_unchanged_for_standard_rows(monkeypatch):
    row = _row()
    _setup(monkeypatch, [row], 14)
    assert ereceipt_schema._get_item_metrics(row)["item_total"] == 1083


def test_return_row_is_normalised_to_positive(monkeypatch):
    row = _row(qty=-10, net_amount=-950, discount_amount=-5)
    _setup(monkeypatch, [row], 14)
    (line,) = ereceipt_schema.get_pos_receipt_item_data()
    assert line.quantity == 10
    assert line.netSale == 950
    assert line.totalSale == 1000
    assert line.total == 1083
    assert line.taxableItems[0].amount == 133


def _record(monkeypatch):
    msgs, logs = [], []
    monkeypatch.setattr(frappe, "msgprint", lambda *a, **k: msgs.append(a))
    monkeypatch.setattr(frappe, "log_error", lambda *a, **k: logs.append(a))
    return msgs, logs


def _no_send(monkeypatch):
    def fail(*a, **k):
        raise AssertionError("must not build or send")

    monkeypatch.setattr(ereceipt_schema, "build_erceipt_json", fail)
    monkeypatch.setattr(ereceipt_schema, "EReceiptSubmitter", fail)


def test_return_receipt_is_not_built_or_sent(monkeypatch):
    msgs, logs = _record(monkeypatch)
    _no_send(monkeypatch)
    monkeypatch.setattr(frappe.db, "get_value", lambda *a, **k: 1)
    ereceipt_schema.submit_ereceipt("POS-1", "Profile", "POS Invoice")
    assert len(msgs) == 1 and logs == []


def test_return_receipt_skipped_in_before_submit_validation(monkeypatch):
    from erpnext_egypt_compliance.erpnext_eta import pre_validation

    msgs, logs = _record(monkeypatch)
    _no_send(monkeypatch)
    pre_validation._validate_ereceipt_before_submit(
        frappe._dict(name="POS-1", doctype="POS Invoice", is_return=1)
    )
    assert len(msgs) == 1 and logs == []


def test_normal_receipt_is_still_built_and_sent(monkeypatch):
    msgs, logs = _record(monkeypatch)
    sent = []

    class Built:
        def model_dump(self):
            return {"a": 1}

    class Sub:
        def __init__(self, connector):
            pass

        def submit_ereceipt(self, data, doctype):
            sent.append(data)

    monkeypatch.setattr(frappe.db, "get_value", lambda *a, **k: 0)
    monkeypatch.setattr(ereceipt_schema, "build_erceipt_json", lambda *a: Built())
    monkeypatch.setattr(frappe, "get_doc", lambda *a: frappe._dict(name="c"))
    monkeypatch.setattr(ereceipt_schema, "EReceiptSubmitter", Sub)
    ereceipt_schema.submit_ereceipt("POS-1", "Profile", "POS Invoice")
    assert sent == [{"a": 1}] and msgs == []


def test_row_missing_from_tax_detail_has_no_tax(monkeypatch):
    row = _row(item_code="Y")
    _setup(monkeypatch, [row], 14)  # tax detail only knows item X
    assert ereceipt_schema._get_taxable_items(row) == []
