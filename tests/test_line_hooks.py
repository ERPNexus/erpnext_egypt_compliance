import pytest
import frappe

from erpnext_egypt_compliance.erpnext_eta import line_hooks
from erpnext_egypt_compliance.erpnext_eta.line_hooks import item_list_rate


def _prices(monkeypatch, rows, stock_uom="Nos"):
    """Fake Item Price rows (item_code/price_list already matched) and the item's stock uom."""
    monkeypatch.setattr(line_hooks, "nowdate", lambda: "2026-12-01")
    monkeypatch.setattr(frappe.db, "get_value", lambda *a, **k: stock_uom)
    monkeypatch.setattr(frappe, "get_all", lambda *a, **k: rows)


def test_list_rate_uses_price_list_and_uom(monkeypatch):
    _prices(monkeypatch, [{"uom": "Box", "price_list_rate": 100}, {"uom": "Nos", "price_list_rate": 10}])
    assert item_list_rate({"item_code": "X", "uom": "Box", "conversion_factor": 12}, "Standard Selling") == 100


def test_list_rate_falls_back_to_stock_uom_times_factor(monkeypatch):
    _prices(monkeypatch, [{"uom": "Nos", "price_list_rate": 10}])
    assert item_list_rate({"item_code": "X", "uom": "Box", "conversion_factor": 12}, "Standard Selling") == 120


def test_list_rate_stock_uom_price_with_blank_uom(monkeypatch):
    _prices(monkeypatch, [{"uom": None, "price_list_rate": 10}])
    assert item_list_rate({"item_code": "X", "uom": "Nos", "conversion_factor": 1}, "Standard Selling") == 10


def test_list_rate_zero_when_no_price(monkeypatch):
    _prices(monkeypatch, [])
    assert item_list_rate({"item_code": "X", "uom": "Box", "conversion_factor": 12}, "Standard Selling") == 0.0


def test_list_rate_zero_without_price_list(monkeypatch):
    _prices(monkeypatch, [{"uom": "Nos", "price_list_rate": 10}])
    assert item_list_rate({"item_code": "X", "uom": "Nos"}, None) == 0.0


def test_list_rate_prefers_customer_price_and_honours_dates(monkeypatch):
    _prices(
        monkeypatch,
        [
            {"uom": "Nos", "price_list_rate": 10, "valid_from": "2026-01-01"},
            {"uom": "Nos", "price_list_rate": 8, "customer": "C1", "valid_from": "2026-01-01"},
            {"uom": "Nos", "price_list_rate": 7, "customer": "C2"},
            {"uom": "Nos", "price_list_rate": 5, "customer": "C1", "valid_upto": "2026-06-30"},
        ],
    )
    row = {"item_code": "X", "uom": "Nos"}
    assert item_list_rate(row, "PL", customer="C1", on_date="2026-12-01") == 8
    assert item_list_rate(row, "PL", customer="C3", on_date="2026-12-01") == 10
    assert item_list_rate(row, "PL", customer="C1", on_date="2025-12-01") == 5


def _hooks(monkeypatch, fns):
    """Register fake eta_invoice_line hooks: a dict of dotted path -> callable."""
    monkeypatch.setattr(frappe, "get_hooks", lambda name, *a, **k: list(fns) if name == "eta_invoice_line" else [])
    monkeypatch.setattr(frappe, "get_attr", lambda path: fns[path])


_LINE = {
    "unit_value": 100.0,
    "sales_total": 100.0,
    "net_total": 90.0,
    "discount_rate": 10.0,
    "discount_amount": 10.0,
    "items_discount": 0.0,
}


def test_no_hook_returns_line_unchanged(monkeypatch):
    _hooks(monkeypatch, {})
    assert line_hooks.apply_line_hooks({}, {}, dict(_LINE)) == _LINE


def test_hook_overrides_are_merged_in_order(monkeypatch):
    seen = []

    def first(invoice, item, line):
        seen.append(dict(line))
        return {"net_total": 50.0, "items_discount": 5.0}

    def second(invoice, item, line):
        seen.append(dict(line))
        return {"net_total": 60.0}

    _hooks(monkeypatch, {"a.first": first, "a.second": second})
    out = line_hooks.apply_line_hooks({"name": "INV"}, {"item_code": "X"}, dict(_LINE))
    assert out == {**_LINE, "net_total": 60.0, "items_discount": 5.0}
    assert seen[1]["net_total"] == 50.0  # the second hook sees the first one's result


def test_hook_none_leaves_line(monkeypatch):
    _hooks(monkeypatch, {"a.none": lambda *a: None})
    assert line_hooks.apply_line_hooks({}, {}, dict(_LINE)) == _LINE


def test_hook_exception_propagates(monkeypatch):
    def boom(*a):
        raise RuntimeError("hook failed")

    _hooks(monkeypatch, {"a.boom": boom})
    with pytest.raises(RuntimeError, match="hook failed"):
        line_hooks.apply_line_hooks({}, {}, dict(_LINE))
