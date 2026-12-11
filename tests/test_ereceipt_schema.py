import json

import frappe
import pytest

from erpnext_egypt_compliance.erpnext_eta import ereceipt_schema


_real_get_hooks, _real_get_attr = frappe.get_hooks, frappe.get_attr


@pytest.fixture(autouse=True)
def _no_installed_line_hook(monkeypatch):
    """An installed app (MODAR) registers `eta_invoice_line`; these unit tests pin this app's own lines."""
    _line_hooks(monkeypatch, [])


def _line_hooks(monkeypatch, fns):
    paths = [f"fake.hook{i}" for i in range(len(fns))]
    monkeypatch.setattr(
        frappe,
        "get_hooks",
        lambda hook=None, *a, **k: paths if hook == "eta_invoice_line" else _real_get_hooks(hook, *a, **k),
    )
    monkeypatch.setattr(
        frappe, "get_attr", lambda path: fns[paths.index(path)] if path in paths else _real_get_attr(path)
    )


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


# --- free rows (promotion gifts) ------------------------------------------------------------
# A POS receipt must declare a giveaway the way the e-invoice already does: at its LIST price
# with a 100% discount, so the row's value is visible to the tax authority. ERPNext zeroes a
# free row's net_rate, net_amount and price_list_rate, so a receipt built straight from the row
# declared unitPrice 0, netSale 0 and totalSale 0 -- goods given away worth nothing on paper.


def test_free_row_declares_its_list_price_not_zero(monkeypatch):
    """The defect: a free row went out at unit price 0."""
    row = _row(is_free_item=1, net_rate=0, net_amount=0, discount_amount=0, base_price_list_rate=100)
    _setup(monkeypatch, [row])
    m = ereceipt_schema._get_item_metrics(row)
    assert m["unit_price"] == 100, "a giveaway must carry its list price"
    assert m["total_sale"] == 1000, "10 units at a list price of 100"
    assert m["net_sale"] == 0, "the customer pays nothing: net stays 0"


def test_free_row_discount_is_the_whole_list_value(monkeypatch):
    """totalSale - netSale must equal the gift's full value, so the line reconciles."""
    row = _row(is_free_item=1, net_rate=0, net_amount=0, discount_amount=0, base_price_list_rate=100)
    _setup(monkeypatch, [row])
    m = ereceipt_schema._get_item_metrics(row)
    assert m["total_sale"] - m["net_sale"] == 1000


def test_a_paid_row_is_untouched_by_the_free_row_path(monkeypatch):
    """The control: the ordinary row keeps the numbers the other tests pin."""
    row = _row()
    _setup(monkeypatch, [row])
    m = ereceipt_schema._get_item_metrics(row)
    assert (m["unit_price"], m["net_sale"], m["total_sale"]) == (95, 950, 1000)


def test_a_free_row_with_no_price_anywhere_is_not_guessed(monkeypatch):
    """No list price on the row and none resolvable: declare 0 rather than invent a value."""
    row = _row(is_free_item=1, net_rate=0, net_amount=0, discount_amount=0, base_price_list_rate=0)
    _setup(monkeypatch, [row])
    monkeypatch.setattr(ereceipt_schema, "item_list_rate", lambda *a, **k: 0.0)
    m = ereceipt_schema._get_item_metrics(row)
    assert m["unit_price"] == 0


# --- eta_invoice_line hook on the receipt (van) path -------------------------------------------
# The e-invoice already lets an app restate a line; a POS receipt now does the same, so a
# promotion's D11 option reaches a van sale too.


def test_no_hook_leaves_the_receipt_line_as_built(monkeypatch):
    row = _row()
    _setup(monkeypatch, [row], 14)
    (line,) = ereceipt_schema.get_pos_receipt_item_data()
    assert (line.unitPrice, line.netSale, line.totalSale, line.total) == (95, 950, 1000, 1083)


def test_hook_answering_none_leaves_the_line(monkeypatch):
    row = _row()
    _setup(monkeypatch, [row], 14)
    _line_hooks(monkeypatch, [lambda invoice, item, line: None])
    (line,) = ereceipt_schema.get_pos_receipt_item_data()
    assert (line.unitPrice, line.netSale, line.totalSale, line.total) == (95, 950, 1000, 1083)


def test_hook_sees_the_line_in_egp_with_the_t1_rate(monkeypatch):
    row = _row()
    _setup(monkeypatch, [row], 14)
    seen = []
    _line_hooks(monkeypatch, [lambda invoice, item, line: seen.append(line)])
    ereceipt_schema.get_pos_receipt_item_data()
    assert seen == [
        {
            "unit_value": 95,
            "sales_total": 1000,
            "net_total": 950,
            "discount_rate": 5.0,
            "discount_amount": 50.0,
            "items_discount": 0.0,
            "vat_rate": 14,
        }
    ]


def test_hook_restates_the_line_and_the_tax_follows_the_net(monkeypatch):
    """Option 2 on a paid row: VAT on the full list value, the promotion after tax."""
    row = _row()
    _setup(monkeypatch, [row], 14)
    _line_hooks(
        monkeypatch,
        [
            lambda invoice, item, line: {
                "unit_value": 100,
                "sales_total": 1000,
                "net_total": 1000,
                "discount_rate": 0,
                "discount_amount": 0,
                "items_discount": 50,
            }
        ],
    )
    (line,) = ereceipt_schema.get_pos_receipt_item_data()
    assert (line.unitPrice, line.netSale, line.totalSale) == (100, 1000, 1000)
    assert line.taxableItems[0].amount == 140, "14% of the restated net, not of 950"
    assert line.total == 1090, "1000 + 140 tax - 50 itemsDiscount"
