import pytest

import frappe

from erpnext_egypt_compliance.erpnext_eta.utils import eta_round
import erpnext_egypt_compliance.erpnext_eta.einvoice_schema as einvoice_schema
from erpnext_egypt_compliance.erpnext_eta.einvoice_schema import (
    Discount,
    calculate_total_discount_amount,
    _get_item_code_and_type,
    _get_item_unit_value,
    _get_sales_and_net_totals,
    _resolve_show_discount,
    get_net_total_amount,
    Value,
)


def test_eta_round(db_transaction):
    # The default is 5 decimals (ETA's rule, since 7b6f2f11); only decimal=0 falls back to the net_rate precision.
    assert eta_round(1.2345) == 1.2345
    assert eta_round(1.234567) == 1.23457
    assert eta_round(1.2345, 0) == 1.23
    assert eta_round(1.2355, 0) == 1.24
    assert eta_round(1.2345, 3) == 1.234
    assert eta_round(1.2355, 3) == 1.236
    assert eta_round(1.2345, 4) == 1.2345
    assert eta_round(1.2355, 4) == 1.2355
    assert eta_round(1.23456789, 9) == 1.23457  # never more than 5


@pytest.mark.parametrize(
    "item_data, expected",
    [
        (
            {
                "eta_item_code": "123",
                "eta_code_type": "EGS",
                "eta_inherit_brand": False,
                "eta_inherit_item_group": False,
            },
            ("123", "EGS"),
        ),
        (
            {
                "eta_item_code": None,
                "eta_code_type": "EGS",
                "eta_inherit_brand": False,
                "eta_inherit_item_group": False,
            },
            ("456", "EGS"),
        ),
        (
            {
                "eta_item_code": "123",
                "eta_code_type": "EGS",
                "eta_inherit_brand": True,
                "eta_inherit_item_group": False,
            },
            ("Brand_code", "Brand_type"),
        ),
        (
            {
                "eta_item_code": "123",
                "eta_code_type": "EGS",
                "eta_inherit_brand": False,
                "eta_inherit_item_group": True,
            },
            ("Item_group_code", "Item_group_type"),
        ),
    ],
)
def test_get_item_code_and_type(monkeypatch, item_data, expected, db_transaction):
    mock_values = {
        ("ETA Settings", "ETA Settings", "eta_item_code"): "456",
        ("Brand", None, "eta_item_code"): "Brand_code",
        ("Brand", None, "eta_code_type"): "Brand_type",
        ("Item Group", None, "eta_item_code"): "Item_group_code",
        ("Item Group", None, "eta_code_type"): "Item_group_type",
    }

    def _mocked_get_value(*args, **kwargs):
        return mock_values.get(args)

    monkeypatch.setattr(frappe, "get_value", _mocked_get_value)
    assert _get_item_code_and_type(item_data) == expected


@pytest.mark.parametrize(
    "invoice_data, item_data, expected",
    [
        # EGP invoice, item has a price list rate (discount case) — amountEGP must be pre-discount
        (
            {"currency": "EGP"},
            {"net_rate": 90.0, "base_price_list_rate": 100.0},
            Value(currencySold="EGP", amountEGP=100.0),
        ),
        # EGP invoice, no price list rate (manual price entry, no discount) — falls back to net_rate
        (
            {"currency": "EGP"},
            {"net_rate": 100.0, "base_price_list_rate": 0.0},
            Value(currencySold="EGP", amountEGP=100.0),
        ),
        # Foreign currency invoice, item has a price list rate — amountEGP uses base_price_list_rate
        (
            {"currency": "USD", "conversion_rate": 30.0},
            {"net_rate": 3.0, "rate": 3.0, "price_list_rate": 3.5, "base_price_list_rate": 105.0},
            Value(currencySold="USD", amountEGP=105.0, amountSold=3.5, currencyExchangeRate=30.0),
        ),
        # Foreign currency invoice, no price list rate — falls back to net_rate * conversion_rate
        (
            {"currency": "USD", "conversion_rate": 30.0},
            {"net_rate": 3.0, "rate": 3.0, "price_list_rate": 0.0, "base_price_list_rate": 0.0},
            Value(currencySold="USD", amountEGP=90.0, amountSold=3.0, currencyExchangeRate=30.0),
        ),
    ],
)
def test_get_item_unit_value(monkeypatch, item_data, expected, invoice_data):
    monkeypatch.setattr(einvoice_schema, "INVOICE_RAW_DATA", invoice_data)
    assert _get_item_unit_value(item_data) == expected


@pytest.mark.parametrize(
    "invoice_data, item_data, expected",
    [
        # EGP invoice, item has a discount — salesTotal (pre-discount) != netTotal (post-discount)
        (
            {"currency": "EGP"},
            {"base_amount": 90.0, "net_amount": 90.0, "qty": 1.0, "base_price_list_rate": 100.0},
            (100.0, 90.0),
        ),
        # EGP invoice, no price list rate — salesTotal falls back to netTotal (no discount)
        (
            {"currency": "EGP"},
            {"base_amount": 100.0, "net_amount": 100.0, "qty": 1.0, "base_price_list_rate": 0.0},
            (100.0, 100.0),
        ),
        # Foreign currency invoice, item has a discount
        (
            {"currency": "USD", "conversion_rate": 30.0},
            {"base_amount": 2700.0, "net_amount": 90.0, "qty": 1.0, "base_price_list_rate": 3300.0},
            (3300.0, 2700.0),
        ),
        # Foreign currency invoice, no price list rate — falls back to net_amount * conversion_rate
        (
            {"currency": "USD", "conversion_rate": 30.0},
            {"base_amount": 3000.0, "net_amount": 100.0, "qty": 1.0, "base_price_list_rate": 0.0},
            (3000.0, 3000.0),
        ),
    ],
)
def test_get_sales_and_net_totals(monkeypatch, invoice_data, item_data, expected):
    monkeypatch.setattr(einvoice_schema, "INVOICE_RAW_DATA", invoice_data)
    assert _get_sales_and_net_totals(item_data) == expected


def test_discount_object_construction():
    """Discount object is built from the salesTotal/netTotal split, not from discount_percentage."""
    # item with 20% discount: list price 100, sold at 80
    sales_total = 100.0
    net_total = 80.0
    discount_amt = eta_round(sales_total - net_total)
    discount_rate = round(discount_amt / sales_total * 100, 5)
    item_discount = [Discount(rate=discount_rate, amount=discount_amt)] if discount_amt > 0 else None

    assert item_discount is not None
    assert len(item_discount) == 1
    assert item_discount[0].amount == 20.0
    assert item_discount[0].rate == 20.0

    # item with no discount: salesTotal == netTotal → discount is None (absent from JSON)
    sales_total = 100.0
    net_total = 100.0
    discount_amt = eta_round(sales_total - net_total)
    item_discount = [Discount(rate=round(discount_amt / sales_total * 100, 5), amount=discount_amt)] if discount_amt > 0 else None

    assert item_discount is None


@pytest.mark.parametrize(
    "invoice_data, expected",
    [
        (
            {
                "currency": "USD",
                "base_total": 10,
                "net_total": 30,
                "base_grand_total": 20,
                "_exchange_rate": 5,
            },
            (10, 10),
        ),
        (
            {
                "currency": "EGP",
                "base_total": 10,
                "net_total": 30,
                "base_grand_total": 20,
                "_exchange_rate": 5,
            },
            (30 * 5, 20),
        ),
    ],
)
def test_get_net_total_amount(monkeypatch, invoice_data, expected, db_transaction):
    monkeypatch.setattr(einvoice_schema, "INVOICE_RAW_DATA", invoice_data)

    # netAmount is the sum of the lines' netTotal; the legacy second value is unchanged
    lines = [frappe._dict(netTotal=expected[0])]
    assert get_net_total_amount(lines) == expected


@pytest.mark.parametrize(
    "invoice_data, item_data, expected",
    [
        # EGP invoice with a price list rate, but discount OFF — salesTotal collapses to netTotal
        (
            {"currency": "EGP"},
            {"base_amount": 90.0, "net_amount": 90.0, "qty": 1.0, "base_price_list_rate": 100.0},
            (90.0, 90.0),
        ),
        # Foreign currency invoice with a price list rate, discount OFF — salesTotal collapses to netTotal
        (
            {"currency": "USD", "conversion_rate": 30.0},
            {"base_amount": 2700.0, "net_amount": 90.0, "qty": 1.0, "base_price_list_rate": 3300.0},
            (2700.0, 2700.0),
        ),
    ],
)
def test_get_sales_and_net_totals_discount_off(monkeypatch, invoice_data, item_data, expected):
    """When SHOW_DISCOUNT is False, salesTotal == netTotal regardless of the price list rate."""
    monkeypatch.setattr(einvoice_schema, "INVOICE_RAW_DATA", invoice_data)
    monkeypatch.setattr(einvoice_schema, "SHOW_DISCOUNT", False)
    assert _get_sales_and_net_totals(item_data) == expected


@pytest.mark.parametrize(
    "invoice_data, item_data, expected",
    [
        # EGP invoice, discount OFF — amountEGP falls back to net_rate even though a price list rate exists
        (
            {"currency": "EGP"},
            {"net_rate": 90.0, "base_price_list_rate": 100.0},
            Value(currencySold="EGP", amountEGP=90.0),
        ),
        # Foreign currency invoice, discount OFF — amountEGP uses net_rate * rate, amountSold uses rate
        (
            {"currency": "USD", "conversion_rate": 30.0},
            {"net_rate": 3.0, "rate": 3.0, "price_list_rate": 3.5, "base_price_list_rate": 105.0},
            Value(currencySold="USD", amountEGP=90.0, amountSold=3.0, currencyExchangeRate=30.0),
        ),
    ],
)
def test_get_item_unit_value_discount_off(monkeypatch, invoice_data, item_data, expected):
    """When SHOW_DISCOUNT is False, the price list rate is ignored (net_rate / rate used instead)."""
    monkeypatch.setattr(einvoice_schema, "INVOICE_RAW_DATA", invoice_data)
    monkeypatch.setattr(einvoice_schema, "SHOW_DISCOUNT", False)
    assert _get_item_unit_value(item_data) == expected


@pytest.mark.parametrize(
    "company_flag, price_list_flag, selling_price_list, expected",
    [
        # Company ON, price list OFF → company default applies → shown
        (1, 0, "Wholesale", True),
        # Company OFF, price list ON → price list override turns it on
        (0, 1, "Retail", True),
        # Company OFF, price list OFF → not shown
        (0, 0, "Wholesale", False),
        # Company ON, price list ON → shown
        (1, 1, "Retail", True),
        # Company ON, invoice has no selling price list → company default applies → shown
        (1, 0, None, True),
        # Company OFF, invoice has no selling price list → not shown
        (0, 0, None, False),
    ],
)
def test_resolve_show_discount(monkeypatch, company_flag, price_list_flag, selling_price_list, expected):
    """show = company OR price_list; a missing selling price list falls back to the Company flag."""
    monkeypatch.setattr(frappe, "get_value", lambda *args, **kwargs: price_list_flag)
    company_data = {"show_discount_on_tax_invoice": company_flag}
    assert _resolve_show_discount(company_data, selling_price_list) is expected


# --- "0 is not missing" -----------------------------------------------------

def _line_values(**overrides):
    values = dict(
        description="Item",
        itemType="EGS",
        itemCode="EG-1-1",
        unitType="EA",
        quantity=1,
        salesTotal=10.0,
        netTotal=10.0,
        total=11.4,
        taxableItems=[{"taxType": "T1", "subType": "V009", "amount": 1.4, "rate": 14}],
        unitValue={"currencySold": "EGP", "amountEGP": 10.0},
    )
    values.update(overrides)
    return values


def _line(**overrides):
    return einvoice_schema.InvoiceLine(**_line_values(**overrides))


def test_zero_is_not_missing():
    line = _line(netTotal=0.0, salesTotal=0.0, total=0.0, quantity=1)
    assert line.netTotal == 0.0
    assert line.salesTotal == 0.0
    assert line.total == 0.0


def test_blank_and_none_still_missing():
    with pytest.raises(ValueError, match="description"):
        _line(description="")
    with pytest.raises(ValueError, match="itemCode"):
        _line(itemCode=None)


def test_empty_list_still_missing():
    with pytest.raises(ValueError, match="taxableItems"):
        _line(taxableItems=[])


def test_zero_quantity_is_refused():
    # ETA invoice v1.0: quantity must be larger than 0 (the old "not value" check used to refuse 0).
    with pytest.raises(ValueError, match="quantity"):
        _line(quantity=0)


def test_return_line_negative_quantity_is_accepted():
    # ERPNext return rows carry negative qty; _abs_values normalises the sign afterwards.
    line = _line(quantity=-2, salesTotal=-20.0, netTotal=-20.0, total=-22.8)
    assert line.quantity == -2
    assert einvoice_schema._abs_values(line.model_dump())["quantity"] == 2


_FREE_ROW = {
    "item_code": "X",
    "uom": "Nos",
    "qty": 1.0,
    "is_free_item": 1,
    "base_price_list_rate": 0.0,
    "price_list_rate": 0.0,
    "net_rate": 0.0,
    "rate": 0.0,
    "base_amount": 0.0,
    "net_amount": 0.0,
}


def test_free_row_gets_list_price_when_show_discount_off(monkeypatch):
    monkeypatch.setattr(einvoice_schema, "INVOICE_RAW_DATA", {"currency": "EGP", "selling_price_list": "PL"})
    monkeypatch.setattr(einvoice_schema, "SHOW_DISCOUNT", False)
    monkeypatch.setattr(einvoice_schema, "item_list_rate", lambda *a, **k: 100.0)
    row = dict(_FREE_ROW)
    assert _get_item_unit_value(row) == Value(currencySold="EGP", amountEGP=100.0)
    assert _get_sales_and_net_totals(row) == (100.0, 0.0)

    monkeypatch.setattr(frappe, "get_doc", lambda *a, **k: frappe._dict(as_dict=lambda: {}))
    monkeypatch.setattr(einvoice_schema, "_get_item_code_and_type", lambda d: ("EG-1", "EGS"))
    monkeypatch.setattr(frappe, "get_value", lambda *a, **k: "EA")
    monkeypatch.setattr(einvoice_schema, "_get_item_taxable_items", lambda *a: [])
    monkeypatch.setattr(frappe, "get_hooks", lambda *a, **k: [])  # no installed app's line hook
    data = einvoice_schema._get_item_data(row)
    assert data["sales_total"] == 100.0
    assert data["net_total"] == 0.0
    assert data["discount"] == [Discount(rate=100, amount=100)]


def test_free_row_foreign_currency_uses_conversion_rate(monkeypatch):
    inv = {"currency": "USD", "conversion_rate": 30.0, "plc_conversion_rate": 30.0, "selling_price_list": "PL"}
    monkeypatch.setattr(einvoice_schema, "INVOICE_RAW_DATA", inv)
    monkeypatch.setattr(einvoice_schema, "item_list_rate", lambda *a, **k: 3.0)
    row = {**_FREE_ROW, "qty": 2.0}
    assert _get_item_unit_value(row) == Value(
        currencySold="USD", amountEGP=90.0, amountSold=3.0, currencyExchangeRate=30.0
    )
    assert _get_sales_and_net_totals(row) == (180.0, 0.0)


def test_free_row_without_any_price_is_held(monkeypatch):
    """Owner decision #10: MissingListPrice (the submit hook holds the ETA document on it)."""
    from erpnext_egypt_compliance.erpnext_eta.line_hooks import MissingListPrice

    monkeypatch.setattr(einvoice_schema, "INVOICE_RAW_DATA", {"currency": "EGP", "selling_price_list": "PL"})
    monkeypatch.setattr(einvoice_schema, "item_list_rate", lambda *a, **k: 0.0)
    monkeypatch.setattr(frappe, "get_hooks", lambda *a, **k: [])
    with pytest.raises(MissingListPrice, match="X"):
        _get_sales_and_net_totals(dict(_FREE_ROW))
    with pytest.raises(MissingListPrice, match="X"):
        _get_item_unit_value(dict(_FREE_ROW))


def test_a_stamped_free_row_price_wins_over_live_item_price(monkeypatch):
    """Review E-06: an app's eta_free_row_list_price hook (MODAR's price stamped at submit) is read,
    never the live Item Price, so a price edited after signing cannot change the signed document.
    E-09: resolved once per row."""
    inv = {"currency": "EGP", "selling_price_list": "PL", "plc_conversion_rate": 1.0}
    monkeypatch.setattr(einvoice_schema, "INVOICE_RAW_DATA", inv)
    monkeypatch.setattr(einvoice_schema, "SHOW_DISCOUNT", False)
    monkeypatch.setattr(einvoice_schema, "item_list_rate", lambda *a, **k: 1 / 0)
    calls = []
    monkeypatch.setattr(frappe, "get_hooks", lambda name, *a, **k: ["stamp"] if name == "eta_free_row_list_price" else [])
    monkeypatch.setattr(frappe, "get_attr", lambda path: lambda invoice, item: calls.append(1) or 80.0)
    row = dict(_FREE_ROW)
    assert _get_item_unit_value(row) == Value(currencySold="EGP", amountEGP=80.0)
    assert _get_sales_and_net_totals(row) == (80.0, 0.0)
    assert calls == [1]


def test_item_price_is_read_once_per_free_row(monkeypatch):
    """Review E-09: the unit value and the totals share one lookup."""
    monkeypatch.setattr(einvoice_schema, "INVOICE_RAW_DATA", {"currency": "EGP", "selling_price_list": "PL"})
    monkeypatch.setattr(frappe, "get_hooks", lambda *a, **k: [])
    calls = []
    monkeypatch.setattr(einvoice_schema, "item_list_rate", lambda *a, **k: calls.append(1) or 100.0)
    row = dict(_FREE_ROW)
    _get_item_unit_value(row)
    _get_sales_and_net_totals(row)
    assert calls == [1]


def test_priced_free_row_and_paid_rows_are_unchanged(monkeypatch):
    monkeypatch.setattr(einvoice_schema, "INVOICE_RAW_DATA", {"currency": "EGP"})
    monkeypatch.setattr(einvoice_schema, "item_list_rate", lambda *a, **k: 1 / 0)
    paid = {"base_amount": 90.0, "net_amount": 90.0, "qty": 1.0, "base_price_list_rate": 100.0}
    assert _get_sales_and_net_totals(paid) == (100.0, 90.0)
    row = {**_FREE_ROW, "base_price_list_rate": 100.0}  # priced already: no lookup
    assert _get_sales_and_net_totals(row) == (100.0, 0.0)


def test_free_row_usd_price_list_on_egp_invoice(monkeypatch):
    inv = {"currency": "EGP", "conversion_rate": 1.0, "plc_conversion_rate": 30.0, "selling_price_list": "PL"}
    monkeypatch.setattr(einvoice_schema, "INVOICE_RAW_DATA", inv)
    monkeypatch.setattr(einvoice_schema, "item_list_rate", lambda *a, **k: 3.0)  # USD
    row = {**_FREE_ROW, "qty": 2.0}
    assert _get_item_unit_value(row) == Value(currencySold="EGP", amountEGP=90.0)
    assert _get_sales_and_net_totals(row) == (180.0, 0.0)


def test_free_row_egp_price_list_on_usd_invoice(monkeypatch):
    inv = {"currency": "USD", "conversion_rate": 30.0, "plc_conversion_rate": 1.0, "selling_price_list": "PL"}
    monkeypatch.setattr(einvoice_schema, "INVOICE_RAW_DATA", inv)
    monkeypatch.setattr(einvoice_schema, "item_list_rate", lambda *a, **k: 90.0)  # EGP
    row = {**_FREE_ROW, "qty": 2.0}
    assert _get_item_unit_value(row) == Value(
        currencySold="USD", amountEGP=90.0, amountSold=3.0, currencyExchangeRate=30.0
    )
    assert _get_sales_and_net_totals(row) == (180.0, 0.0)


def test_free_row_with_its_own_list_price_skips_item_price_and_is_a_100_percent_discount(monkeypatch):
    monkeypatch.setattr(einvoice_schema, "INVOICE_RAW_DATA", {"currency": "EGP"})
    monkeypatch.setattr(einvoice_schema, "SHOW_DISCOUNT", False)
    monkeypatch.setattr(einvoice_schema, "item_list_rate", lambda *a, **k: 1 / 0)
    row = {**_FREE_ROW, "base_price_list_rate": 100.0}
    assert _get_item_unit_value(row) == Value(currencySold="EGP", amountEGP=100.0)
    monkeypatch.setattr(frappe, "get_doc", lambda *a, **k: frappe._dict(as_dict=lambda: {}))
    monkeypatch.setattr(einvoice_schema, "_get_item_code_and_type", lambda d: ("EG-1", "EGS"))
    monkeypatch.setattr(frappe, "get_value", lambda *a, **k: "EA")
    monkeypatch.setattr(einvoice_schema, "_get_item_taxable_items", lambda *a: [])
    monkeypatch.setattr(frappe, "get_hooks", lambda *a, **k: [])  # no installed app's line hook
    data = einvoice_schema._get_item_data(row)
    assert (data["sales_total"], data["net_total"]) == (100.0, 0.0)
    assert data["discount"] == [Discount(rate=100, amount=100)]


def _line_env(monkeypatch, invoice, hook=None):
    """Everything _get_item_data touches except the line maths, faked; an optional hook."""
    monkeypatch.setattr(einvoice_schema, "INVOICE_RAW_DATA", invoice)
    monkeypatch.setattr(einvoice_schema, "SHOW_DISCOUNT", True)
    monkeypatch.setattr(frappe, "get_doc", lambda *a, **k: frappe._dict(as_dict=lambda: {}))
    monkeypatch.setattr(einvoice_schema, "_get_item_code_and_type", lambda d: ("EG-1", "EGS"))
    monkeypatch.setattr(frappe, "get_value", lambda *a, **k: "EA")
    fns = {"t.hook": hook} if hook else {}
    monkeypatch.setattr(frappe, "get_hooks", lambda name, *a, **k: list(fns) if name == "eta_invoice_line" else [])
    monkeypatch.setattr(frappe, "get_attr", lambda path: fns[path])


_TAX = {
    "eta_tax_type": "T1",
    "eta_tax_sub_type": "V009",
    "item_wise_tax_detail": '{"X": [14, 14]}',
}


def test_option_two_line_totals(monkeypatch):
    def hook(invoice, item, line):
        return {"unit_value": 100.0, "sales_total": 100.0, "net_total": 100.0,
                "discount_rate": 0.0, "discount_amount": 0.0, "items_discount": 114.0}

    _line_env(monkeypatch, {"currency": "EGP", "taxes": [_TAX]}, hook)
    row = {"item_code": "X", "uom": "Nos", "qty": 1.0, "net_rate": 100.0, "net_amount": 100.0,
           "base_amount": 100.0, "base_price_list_rate": 100.0}
    data = einvoice_schema._get_item_data(row)
    assert data["items_discount"] == 114.0
    assert [t.amount for t in data["eta_taxable_items"]] == [14.0]
    assert data["total"] == 0.0
    assert data["discount"] is None
    assert data["unit_value"] == Value(currencySold="EGP", amountEGP=100.0)


def test_foreign_currency_line_override_is_converted(monkeypatch):
    got = {}

    def hook(invoice, item, line):
        got.update(line)
        return {"unit_value": 120.0, "sales_total": 120.0, "net_total": 100.0,
                "discount_rate": 16.66667, "discount_amount": 20.0}

    _line_env(monkeypatch, {"currency": "USD", "conversion_rate": 50.0}, hook)
    row = {"item_code": "X", "uom": "Nos", "qty": 1.0, "net_rate": 2.0, "rate": 2.0, "net_amount": 2.0,
           "base_amount": 100.0, "price_list_rate": 2.0, "base_price_list_rate": 100.0}
    data = einvoice_schema._get_item_data(row)
    assert (got["unit_value"], got["sales_total"], got["net_total"]) == (100.0, 100.0, 100.0)  # EGP in
    assert data["unit_value"].amountEGP == 120.0  # EGP out, unchanged
    # sold x rate must still equal EGP once the hook changed the unit value
    assert data["unit_value"].amountSold == 2.4 and data["unit_value"].currencyExchangeRate == 50.0
    assert (data["sales_total"], data["net_total"]) == (120.0, 100.0)
    assert data["discount"] == [Discount(rate=16.66667, amount=20.0)]


def test_no_hook_free_row_keeps_task_2_behaviour(monkeypatch):
    _line_env(monkeypatch, {"currency": "EGP", "selling_price_list": "PL", "taxes": [_TAX]})
    monkeypatch.setattr(einvoice_schema, "item_list_rate", lambda *a, **k: 100.0)
    data = einvoice_schema._get_item_data({**_FREE_ROW})
    assert (data["sales_total"], data["net_total"], data["total"], data["items_discount"]) == (100.0, 0.0, 0.0, 0.0)
    assert data["discount"] == [Discount(rate=100, amount=100)]
    assert [(t.rate, t.amount) for t in data["eta_taxable_items"]] == [(14, 0.0)]


def test_foreign_currency_unit_value_untouched_by_hook_keeps_amount_sold(monkeypatch):
    _line_env(monkeypatch, {"currency": "USD", "conversion_rate": 50.0}, lambda i, it, line: {"items_discount": 1.0})
    row = {"item_code": "X", "uom": "Nos", "qty": 1.0, "net_rate": 2.0, "rate": 2.0, "net_amount": 2.0,
           "base_amount": 100.0, "price_list_rate": 2.0, "base_price_list_rate": 100.0}
    assert einvoice_schema._get_item_data(row)["unit_value"].amountSold == 2.0


def test_line_total_is_rounded(monkeypatch):
    _line_env(monkeypatch, {"currency": "EGP"}, lambda i, it, line: {"net_total": 10.123456789})
    row = {"item_code": "X", "uom": "Nos", "qty": 1.0, "net_rate": 10.0, "net_amount": 10.0,
           "base_amount": 10.0, "base_price_list_rate": 10.0}
    assert einvoice_schema._get_item_data(row)["total"] == 10.12346


def _lines(*pairs):
    """Invoice-line stand-ins: (discount amount, itemsDiscount) per line."""
    return [
        frappe._dict(discount=[Discount(rate=1, amount=d)] if d else None, itemsDiscount=i) for d, i in pairs
    ]


def test_total_items_discount_is_sum_of_line_items_discount():
    lines = _lines((100, 0), (0, 0), (0, 114))
    assert einvoice_schema.calculate_total_items_discount_amount(lines) == 114
    assert calculate_total_discount_amount(lines) == 100


def test_total_items_discount_zero_with_line_discount_only():
    assert einvoice_schema.calculate_total_items_discount_amount(_lines((100, 0), (20, 0))) == 0


_DOC_DISCOUNT_ROW = {"item_code": "X", "uom": "Nos", "qty": 1.0, "net_rate": 900.0, "rate": 900.0,
                     "net_amount": 900.0, "base_net_amount": 900.0, "base_amount": 1000.0,
                     "price_list_rate": 1000.0, "base_price_list_rate": 1000.0}


def test_document_discount_goes_into_line_net(monkeypatch):
    """2 lines of 1000, 10% document discount: base_amount is pre-discount, net_amount post."""
    inv = {"currency": "EGP", "additional_discount_percentage": 10.0, "net_total": 1800.0}
    monkeypatch.setattr(einvoice_schema, "INVOICE_RAW_DATA", inv)
    monkeypatch.setattr(einvoice_schema, "SHOW_DISCOUNT", False)
    nets = [_get_sales_and_net_totals(_DOC_DISCOUNT_ROW)[1] for _ in range(2)]
    assert nets == [900.0, 900.0]
    lines = [frappe._dict(netTotal=n) for n in nets]
    assert get_net_total_amount(lines)[0] == 1800.0


def test_document_discount_foreign_currency_uses_base_net_amount(monkeypatch):
    inv = {"currency": "USD", "conversion_rate": 30.0, "discount_amount": 3.0}
    monkeypatch.setattr(einvoice_schema, "INVOICE_RAW_DATA", inv)
    monkeypatch.setattr(einvoice_schema, "SHOW_DISCOUNT", False)
    row = {"qty": 1.0, "net_amount": 30.0, "base_net_amount": 900.0, "base_amount": 1000.0}
    assert _get_sales_and_net_totals(row) == (900.0, 900.0)
    row = {"qty": 1.0, "net_amount": 30.0, "base_amount": 1000.0}  # no base_net_amount: net x rate
    assert _get_sales_and_net_totals(row) == (900.0, 900.0)


def test_no_document_discount_is_unchanged(monkeypatch):
    monkeypatch.setattr(einvoice_schema, "INVOICE_RAW_DATA", {"currency": "EGP"})
    monkeypatch.setattr(einvoice_schema, "SHOW_DISCOUNT", False)
    # base_amount is used, even if a (stale) net figure differs
    row = {"qty": 1.0, "net_amount": 900.0, "base_net_amount": 900.0, "base_amount": 1000.0}
    assert _get_sales_and_net_totals(row) == (1000.0, 1000.0)


def test_document_discount_with_show_discount(monkeypatch):
    _line_env(monkeypatch, {"currency": "EGP", "additional_discount_percentage": 10.0})
    data = einvoice_schema._get_item_data(_DOC_DISCOUNT_ROW)
    assert (data["sales_total"], data["net_total"]) == (1000.0, 900.0)
    assert data["discount"] == [Discount(rate=10.0, amount=100.0)]


def test_document_discount_leaves_free_row_at_zero_net(monkeypatch):
    _line_env(monkeypatch, {"currency": "EGP", "selling_price_list": "PL", "discount_amount": 50.0, "taxes": [_TAX]})
    monkeypatch.setattr(einvoice_schema, "item_list_rate", lambda *a, **k: 100.0)
    data = einvoice_schema._get_item_data({**_FREE_ROW, "base_net_amount": 0.0})
    assert (data["sales_total"], data["net_total"], data["total"]) == (100.0, 0.0, 0.0)
    assert data["discount"] == [Discount(rate=100, amount=100)]


def test_document_discount_reaches_the_hook_as_line_net(monkeypatch):
    seen = {}
    _line_env(monkeypatch, {"currency": "EGP", "additional_discount_percentage": 10.0},
              lambda i, it, line: seen.update(line))
    einvoice_schema._get_item_data(_DOC_DISCOUNT_ROW)
    assert seen["net_total"] == 900.0


def _invoice_env(monkeypatch, overrides):
    """get_invoice_asjson end to end with two rows of 1000 at 14% VAT; only the DB-backed
    pieces (issuer, receiver, global load) are faked."""
    inv = frappe._dict(
        {
            "currency": "EGP", "name": "INV-1", "posting_date": __import__("datetime").date(2026, 12, 3),
            "posting_time": __import__("datetime").timedelta(hours=10), "eta_signature": None,
            "is_return": 0, "grand_total": 1000, "custom_eta_more_details": [], "selling_price_list": "PL",
            "taxes": [_TAX_XY], "items": [], "apply_discount_on": "Net Total",
            "net_total": 2000.0, "base_total": 2000.0, "base_grand_total": 2280.0,
        }
    )
    inv.update(overrides)
    inv["items"] = [
        {"item_code": code, "uom": "Nos", "qty": 1.0, "rate": 1000.0, "net_rate": 1000.0,
         "price_list_rate": 1000.0, "base_price_list_rate": 1000.0, "net_amount": 1000.0,
         "base_net_amount": 1000.0, "base_amount": 1000.0, "item_name": code}
        for code in ("X", "Y")
    ]
    if inv.get("discount_amount") and not einvoice_schema.cash_discount(inv):
        for row in inv["items"]:  # ERPNext's own distribution of a Net Total (or non-cash Grand Total) discount
            row["net_amount"] = row["base_net_amount"] = row["net_rate"] = row["rate"] = 900.0
    _line_env(monkeypatch, inv)
    monkeypatch.setattr(einvoice_schema, "SHOW_DISCOUNT", True)
    monkeypatch.setattr(einvoice_schema, "COMPANY_DATA", {"eta_default_activity_code": "4620"})
    monkeypatch.setattr(einvoice_schema, "set_global_raw_data", lambda docname: None)
    monkeypatch.setattr(einvoice_schema, "get_issuer", lambda: einvoice_schema.Issuer.model_construct(id="1", name="I"))
    monkeypatch.setattr(einvoice_schema, "get_receiver", lambda: einvoice_schema.Receiver.model_construct(type="P", name="R"))
    monkeypatch.setattr(einvoice_schema, "validate_receiver_compliance", lambda r: True)
    return einvoice_schema.get_invoice_asjson("INV-1", as_dict=True)


_TAX_XY = {"eta_tax_type": "T1", "eta_tax_sub_type": "V009",
           "item_wise_tax_detail": '{"X": [14, 14], "Y": [14, 14]}'}


def test_grand_total_discount_is_extra_discount_after_tax(monkeypatch):
    doc = _invoice_env(monkeypatch, {"apply_discount_on": "Grand Total", "is_cash_or_non_trade_discount": 1, "discount_amount": 228.0,
                                     "base_discount_amount": 228.0})
    assert [l["netTotal"] for l in doc["invoiceLines"]] == [1000.0, 1000.0]
    assert doc["taxTotals"] == [{"taxType": "T1", "amount": 280.0}]
    assert doc["extraDiscountAmount"] == 228.0
    assert doc["totalAmount"] == 2052.0
    assert doc["netAmount"] == 2000.0


def test_grand_total_discount_without_the_cash_flag_is_on_the_lines(monkeypatch):
    """Review E-01: ERPNext spreads a non-cash Grand Total discount into the rows (and the VAT)."""
    doc = _invoice_env(monkeypatch, {"apply_discount_on": "Grand Total", "discount_amount": 228.0,
                                     "base_discount_amount": 228.0})
    assert [l["netTotal"] for l in doc["invoiceLines"]] == [900.0, 900.0]
    assert doc["taxTotals"] == [{"taxType": "T1", "amount": 252.0}]
    assert doc["extraDiscountAmount"] == 0
    assert doc["totalAmount"] == 2052.0


def test_grand_total_discount_on_a_credit_note_reduces_the_total(monkeypatch):
    """A credit note's Grand Total discount must come OFF the total, as on the sale.

    ERPNext negates the document discount on a return (sales_and_purchase_return.py:
    `doc.discount_amount = -1 * source.discount_amount`), and the document total is
    built as `sum(line.total) - extra_discount_amount`. Passing the raw negative through
    therefore ADDED the discount: a credit note of 900 net with a 50 discount declared
    totalAmount 1076 instead of 976, overstating the credit by twice the discount, and
    _abs_values then hid the negative sign so the document looked plausible.
    """
    doc = _invoice_env(monkeypatch, {"apply_discount_on": "Grand Total", "is_cash_or_non_trade_discount": 1, "is_return": 1,
                                     "discount_amount": -228.0, "base_discount_amount": -228.0})
    assert doc["extraDiscountAmount"] == 228.0
    assert doc["totalAmount"] == sum(l["total"] for l in doc["invoiceLines"]) - 228.0 == 2052.0


def test_grand_total_discount_falls_back_to_discount_amount_times_rate(monkeypatch):
    doc = _invoice_env(monkeypatch, {"apply_discount_on": "Grand Total", "is_cash_or_non_trade_discount": 1, "discount_amount": 2.0,
                                     "conversion_rate": 50.0, "base_discount_amount": None})
    assert doc["extraDiscountAmount"] == 100.0


def test_extra_discount_is_rounded(monkeypatch):
    doc = _invoice_env(monkeypatch, {"apply_discount_on": "Grand Total", "is_cash_or_non_trade_discount": 1, "discount_amount": 0.123456789,
                                     "base_discount_amount": 0.123456789})
    assert doc["extraDiscountAmount"] == 0.12346


def test_net_total_discount_totals_equal_the_sum_of_lines(monkeypatch):
    doc = _invoice_env(monkeypatch, {"discount_amount": 200.0, "base_discount_amount": 200.0,
                                     "additional_discount_percentage": 10.0, "net_total": 1800.0})
    lines = doc["invoiceLines"]
    assert [l["netTotal"] for l in lines] == [900.0, 900.0]
    assert doc["extraDiscountAmount"] == 0
    assert doc["totalSalesAmount"] == sum(l["salesTotal"] for l in lines) == 2000.0
    assert doc["totalDiscountAmount"] == sum(d["amount"] for l in lines for d in l["discount"]) == 200.0
    assert doc["netAmount"] == sum(l["netTotal"] for l in lines) == 1800.0
    assert doc["totalItemsDiscountAmount"] == sum(l["itemsDiscount"] for l in lines) == 0
    assert doc["taxTotals"] == [{"taxType": "T1", "amount": sum(t["amount"] for l in lines for t in l["taxableItems"])}]
    assert doc["taxTotals"][0]["amount"] == 252.0
    assert doc["totalAmount"] == sum(l["total"] for l in lines) - doc["extraDiscountAmount"] == 2052.0


def test_hook_line_carries_the_rows_vat_rate(monkeypatch):
    got = {}

    def hook(invoice, item, line):
        got.update(line)

    _line_env(monkeypatch, {"currency": "EGP", "taxes": [_TAX]}, hook)
    row = {"item_code": "X", "uom": "Nos", "qty": 1.0, "net_rate": 100.0, "net_amount": 100.0,
           "base_amount": 100.0, "base_price_list_rate": 100.0}
    einvoice_schema._get_item_data(row)
    assert got["vat_rate"] == 14


def test_hook_line_vat_rate_is_zero_without_taxes(monkeypatch):
    got = {}
    _line_env(monkeypatch, {"currency": "EGP"}, lambda i, it, line: got.update(line))
    row = {"item_code": "X", "uom": "Nos", "qty": 1.0, "net_rate": 100.0, "net_amount": 100.0,
           "base_amount": 100.0, "base_price_list_rate": 100.0}
    einvoice_schema._get_item_data(row)
    assert got["vat_rate"] == 0


def test_hook_line_vat_rate_prefers_the_t1_tax_row(monkeypatch):
    got = {}
    table = {"eta_tax_type": "T4", "eta_tax_sub_type": "W010", "item_wise_tax_detail": '{"X": [1, 1]}'}
    _line_env(monkeypatch, {"currency": "EGP", "taxes": [table, _TAX]}, lambda i, it, line: got.update(line))
    row = {"item_code": "X", "uom": "Nos", "qty": 1.0, "net_rate": 100.0, "net_amount": 100.0,
           "base_amount": 100.0, "base_price_list_rate": 100.0}
    einvoice_schema._get_item_data(row)
    assert got["vat_rate"] == 14


def test_hook_line_vat_rate_falls_back_to_first_enabled_row(monkeypatch):
    got = {}
    t2 = {"eta_tax_type": "T2", "eta_tax_sub_type": "Tbl01", "item_wise_tax_detail": '{"X": [5, 5]}'}
    off = {**_TAX, "disable_eta": 1, "item_wise_tax_detail": '{"X": [9, 9]}'}
    _line_env(monkeypatch, {"currency": "EGP", "taxes": [off, t2]}, lambda i, it, line: got.update(line))
    row = {"item_code": "X", "uom": "Nos", "qty": 1.0, "net_rate": 100.0, "net_amount": 100.0,
           "base_amount": 100.0, "base_price_list_rate": 100.0}
    einvoice_schema._get_item_data(row)
    assert got["vat_rate"] == 5


def test_hook_changing_an_egp_unit_value_keeps_the_amount_sold_empty(monkeypatch):
    """An EGP invoice has no amountSold / currencyExchangeRate (None): changing amountEGP must not break."""
    _line_env(monkeypatch, {"currency": "EGP"}, lambda i, it, line: {"unit_value": 100.0})
    monkeypatch.setattr(einvoice_schema, "SHOW_DISCOUNT", False)  # the fork's own unit value is the net 90
    row = {"item_code": "X", "uom": "Nos", "qty": 1.0, "net_rate": 90.0, "net_amount": 90.0,
           "base_amount": 90.0, "base_price_list_rate": 100.0}
    data = einvoice_schema._get_item_data(row)
    assert data["unit_value"] == Value(currencySold="EGP", amountEGP=100.0)


def test_hook_changing_a_foreign_unit_value_recomputes_amount_sold(monkeypatch):
    """USD invoice, SHOW_DISCOUNT off (unit is the net 90 EGP = 1.8 USD): the hook's 100 EGP gives 2 USD."""
    _line_env(monkeypatch, {"currency": "USD", "conversion_rate": 50.0}, lambda i, it, line: {"unit_value": 100.0})
    monkeypatch.setattr(einvoice_schema, "SHOW_DISCOUNT", False)
    row = {"item_code": "X", "uom": "Nos", "qty": 1.0, "net_rate": 1.8, "rate": 1.8, "net_amount": 1.8,
           "base_amount": 90.0, "price_list_rate": 2.0, "base_price_list_rate": 100.0}
    value = einvoice_schema._get_item_data(row)["unit_value"]
    assert (value.amountEGP, value.amountSold, value.currencyExchangeRate) == (100.0, 2.0, 50.0)


def _credit_note_lines(monkeypatch, rows):
    """get_invoice_lines of a credit note (is_return, negative quantities), as the document carries them
    after the fork's _abs_values (ETA credit notes carry positive amounts, document type C)."""
    inv = {"currency": "EGP", "is_return": 1, "taxes": [_TAX], "selling_price_list": "PL"}
    _line_env(monkeypatch, inv)
    monkeypatch.setattr(einvoice_schema, "item_list_rate", lambda *a, **k: 100.0)
    inv["items"] = rows
    return [einvoice_schema._abs_values(ln.model_dump(exclude_none=True)) for ln in einvoice_schema.get_invoice_lines()]


def test_credit_note_ten_percent_line_goes_out_like_the_sale(monkeypatch):
    # return 5 of an item listed at 100 and sold at 90: ERPNext's row amounts are negative
    row = {"item_code": "X", "uom": "Nos", "qty": -5.0, "rate": 90.0, "net_rate": 90.0, "net_amount": -450.0,
           "base_net_amount": -450.0, "base_amount": -450.0, "price_list_rate": 100.0,
           "base_price_list_rate": 100.0, "item_name": "X"}
    (line,) = _credit_note_lines(monkeypatch, [row])
    assert line["quantity"] == 5
    assert line["unitValue"]["amountEGP"] == 100
    assert (line["salesTotal"], line["netTotal"]) == (500, 450)
    assert line["discount"] == [{"rate": 10, "amount": 50}]
    assert line["taxableItems"][0]["amount"] == 63
    assert line["total"] == 513
    assert line["salesTotal"] - line["discount"][0]["amount"] == line["netTotal"]


def test_credit_note_free_line_goes_out_like_the_sale(monkeypatch):
    row = {**_FREE_ROW, "item_code": "X", "qty": -1.0, "item_name": "X"}
    (line,) = _credit_note_lines(monkeypatch, [row])
    assert line["unitValue"]["amountEGP"] == 100
    assert (line["salesTotal"], line["netTotal"]) == (100, 0)
    assert line["discount"] == [{"rate": 100, "amount": 100}]
    assert line["taxableItems"][0]["amount"] == 0
    assert line["total"] == 0


def test_credit_note_document_totals_are_the_line_sums(monkeypatch):
    paid = {"item_code": "X", "uom": "Nos", "qty": -5.0, "rate": 90.0, "net_rate": 90.0, "net_amount": -450.0,
            "base_net_amount": -450.0, "base_amount": -450.0, "price_list_rate": 100.0,
            "base_price_list_rate": 100.0, "item_name": "X"}
    free = {**_FREE_ROW, "item_code": "X", "qty": -1.0, "item_name": "X"}
    lines = _credit_note_lines(monkeypatch, [paid, free])
    assert sum(ln["salesTotal"] for ln in lines) == 600
    assert sum(ln["netTotal"] for ln in lines) == 450
    assert sum(ln["discount"][0]["amount"] for ln in lines) == 150
    assert all(ln["salesTotal"] - ln["discount"][0]["amount"] == ln["netTotal"] for ln in lines)


def test_net_total_discount_without_show_discount_unit_value_times_qty_is_the_sales_total(monkeypatch):
    """Review E-08: 3 units, 111.12 less a 11.12 Net Total discount: net 100.00, net_rate 33.33.
    The unit value is base_net_amount / qty, so quantity x unitValue = salesTotal."""
    inv = {"currency": "EGP", "discount_amount": 11.12, "apply_discount_on": "Net Total"}
    monkeypatch.setattr(einvoice_schema, "INVOICE_RAW_DATA", inv)
    monkeypatch.setattr(einvoice_schema, "SHOW_DISCOUNT", False)
    row = {"item_code": "X", "qty": 3.0, "net_rate": 33.33, "rate": 37.04, "base_amount": 111.12,
           "net_amount": 100.0, "base_net_amount": 100.0, "base_price_list_rate": 37.04}
    sales, net = _get_sales_and_net_totals(row)
    unit = _get_item_unit_value(row).amountEGP
    assert (sales, net) == (100.0, 100.0)
    assert abs(unit * 3 - sales) < 1e-4
