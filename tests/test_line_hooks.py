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
