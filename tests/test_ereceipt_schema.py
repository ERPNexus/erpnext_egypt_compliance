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
    # owner decision #11: tracked as pending (POS Invoice has no eta_status field: nothing written)
    assert msgs == [] and logs == []


def test_return_receipt_skipped_in_before_submit_validation(monkeypatch):
    from erpnext_egypt_compliance.erpnext_eta import pre_validation

    msgs, logs = _record(monkeypatch)
    _no_send(monkeypatch)
    doc = frappe._dict(name="POS-1", doctype="POS Invoice", is_return=1)
    pre_validation._validate_ereceipt_before_submit(doc)
    assert doc.eta_status == "Pending" and msgs == [] and logs == []


def test_normal_receipt_is_still_built_and_sent(monkeypatch):
    msgs, logs = _record(monkeypatch)
    sent = []

    class Built:
        def model_dump(self, **kw):
            assert kw == {"exclude_none": True}, "an unused optional field must not go out as null"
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
    # unitPrice is the pre-discount price: ETA rule 11, totalSale = quantity x unitPrice
    assert (m["unit_price"], m["net_sale"], m["total_sale"]) == (100, 950, 1000)


def test_a_free_row_with_no_price_anywhere_is_held_like_the_e_invoice(monkeypatch):
    """Owner decision #10 (review E-02): no list price anywhere -> MissingListPrice, the same
    outcome as the e-invoice path, never a silent 0."""
    from erpnext_egypt_compliance.erpnext_eta.line_hooks import MissingListPrice

    row = _row(is_free_item=1, net_rate=0, net_amount=0, discount_amount=0, base_price_list_rate=0)
    _setup(monkeypatch, [row])
    monkeypatch.setattr(ereceipt_schema, "item_list_rate", lambda *a, **k: 0.0)
    monkeypatch.setattr(frappe, "get_hooks", lambda *a, **k: [])
    with pytest.raises(MissingListPrice):
        ereceipt_schema._get_item_metrics(row)


# --- eta_invoice_line hook on the receipt (van) path -------------------------------------------
# The e-invoice already lets an app restate a line; a POS receipt now does the same, so a
# promotion's D11 option reaches a van sale too.


def test_no_hook_leaves_the_receipt_line_as_built(monkeypatch):
    row = _row()
    _setup(monkeypatch, [row], 14)
    (line,) = ereceipt_schema.get_pos_receipt_item_data()
    assert (line.unitPrice, line.netSale, line.totalSale, line.total) == (100, 950, 1000, 1083)


def test_hook_answering_none_leaves_the_line(monkeypatch):
    row = _row()
    _setup(monkeypatch, [row], 14)
    _line_hooks(monkeypatch, [lambda invoice, item, line: None])
    (line,) = ereceipt_schema.get_pos_receipt_item_data()
    assert (line.unitPrice, line.netSale, line.totalSale, line.total) == (100, 950, 1000, 1083)


def test_hook_sees_the_line_in_egp_with_the_t1_rate(monkeypatch):
    row = _row()
    _setup(monkeypatch, [row], 14)
    seen = []
    _line_hooks(monkeypatch, [lambda invoice, item, line: seen.append(line)])
    ereceipt_schema.get_pos_receipt_item_data()
    assert seen == [
        {
            "unit_value": 100,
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


# --- the receipt declares its discounts (ETA receipt v1.2) --------------------------------------
# sdk.invoicing.eta.gov.eg/main-calculations (receipt rules, +-0.5 tolerance; checked here at 0.01):
# 11 totalSale = quantity x unitPrice; 13 netSale = totalSale - sum(commercialDiscountData.amount);
# 42 T1 = rate x (netSale + ...); 17 total = netSale + taxes - sum(itemDiscountData.amount);
# 23-27, 29 the receipt totals are the sums of the lines. 8/39 discount amounts >= 0.


def _broken_rules(lines, totals):
    off = lambda a, b: abs(a - b) > 0.01  # noqa: E731
    bad = []
    lines = [ln.model_dump(exclude_none=True) for ln in lines]
    for d in lines:
        commercial = [x["amount"] for x in d.get("commercialDiscountData", [])]
        items = [x["amount"] for x in d.get("itemDiscountData", [])]
        taxes = d.get("taxableItems") or []
        if off(d["totalSale"], d["quantity"] * d["unitPrice"]):
            bad.append(11)
        if off(d["netSale"], d["totalSale"] - sum(commercial)):
            bad.append(13)
        if off(d["total"], d["netSale"] + sum(t["amount"] for t in taxes) - sum(items)):
            bad.append(17)
        if any(t["taxType"] == "T1" and off(t["amount"], t["rate"] / 100 * d["netSale"]) for t in taxes):
            bad.append(42)
        if any(a < 0 for a in commercial + items):
            bad.append(8)
    s = lambda f: sum(f(d) for d in lines)  # noqa: E731
    if off(totals["totalSales"], s(lambda d: d["totalSale"])):
        bad.append(23)
    if off(totals.get("totalCommercialDiscount") or 0, s(lambda d: sum(x["amount"] for x in d.get("commercialDiscountData", [])))):
        bad.append(24)
    if off(totals["netAmount"], s(lambda d: d["netSale"])):
        bad.append(25)
    if off(totals.get("totalItemsDiscount") or 0, s(lambda d: sum(x["amount"] for x in d.get("itemDiscountData", [])))):
        bad.append(27)
    t1 = sum(t.amount for t in totals["taxTotals"] if t.taxType == "T1")
    if off(t1, s(lambda d: sum(t["amount"] for t in d.get("taxableItems") or [] if t["taxType"] == "T1"))):
        bad.append(26)
    if off(totals["totalAmount"], s(lambda d: d["total"])):
        bad.append(29)
    return bad


def _receipt():
    lines = ereceipt_schema.get_pos_receipt_item_data()
    return lines, ereceipt_schema._receipt_totals(lines)


def test_discounted_row_declares_its_commercial_discount(monkeypatch):
    _setup(monkeypatch, [_row()], 14)
    lines, totals = _receipt()
    d = lines[0].model_dump(exclude_none=True)
    assert [x["amount"] for x in d["commercialDiscountData"]] == [50]
    assert totals["totalCommercialDiscount"] == 50
    assert _broken_rules(lines, totals) == []


def test_free_row_declares_its_whole_value_as_commercial_discount(monkeypatch):
    row = _row(is_free_item=1, net_rate=0, net_amount=0, discount_amount=0, base_price_list_rate=100)
    _setup(monkeypatch, [row], 14)
    lines, totals = _receipt()
    d = lines[0].model_dump(exclude_none=True)
    assert (d["unitPrice"], d["totalSale"], d["netSale"], d["total"]) == (100, 1000, 0, 0)
    assert [x["amount"] for x in d["commercialDiscountData"]] == [1000]
    assert _broken_rules(lines, totals) == []


def test_undiscounted_row_sends_no_discount_field(monkeypatch):
    """Optional fields stay out of the JSON (and the UUID hash) when there is nothing to declare."""
    _setup(monkeypatch, [_row(net_rate=100, net_amount=1000, discount_amount=0)], 14)
    lines, totals = _receipt()
    d = lines[0].model_dump(exclude_none=True)
    assert "commercialDiscountData" not in d and "itemDiscountData" not in d
    assert "totalCommercialDiscount" not in totals and "totalItemsDiscount" not in totals
    assert _broken_rules(lines, totals) == []


def test_odd_price_row_still_adds_up(monkeypatch):
    row = _row(qty=3, net_rate=30.33, net_amount=91, discount_amount=3)
    _setup(monkeypatch, [row], 14)
    lines, totals = _receipt()
    assert _broken_rules(lines, totals) == []


def _option_two(invoice, item, line):
    """D11 option 2 on a paid row: no line discount, VAT on the list value, the promotion after tax."""
    return {**line, "net_total": line["sales_total"], "discount_rate": 0, "discount_amount": 0,
            "items_discount": line["discount_amount"]}  # fmt: skip


def test_option_two_declares_the_items_discount(monkeypatch):
    """Option 2 is carried by itemDiscountData (non-taxable items discount, rules 17 and 27):
    netAmount and taxTotals stay on the full value, only the line total drops."""
    _setup(monkeypatch, [_row()], 14)
    _line_hooks(monkeypatch, [_option_two])
    lines, totals = _receipt()
    d = lines[0].model_dump(exclude_none=True)
    assert "commercialDiscountData" not in d
    assert [x["amount"] for x in d["itemDiscountData"]] == [50]
    assert (d["netSale"], d["taxableItems"][0]["amount"], d["total"]) == (1000, 140, 1090)
    assert (totals["netAmount"], totals["totalItemsDiscount"], totals["totalAmount"]) == (1000, 50, 1090)
    assert _broken_rules(lines, totals) == []


def test_option_one_hook_line_adds_up(monkeypatch):
    _setup(monkeypatch, [_row()], 14)
    _line_hooks(monkeypatch, [lambda invoice, item, line: {**line, "unit_value": 100.0}])
    lines, totals = _receipt()
    assert _broken_rules(lines, totals) == []


# --- a foreign-currency receipt is declared in EGP, as the e-invoice declares its EGP amounts ---


def _usd(monkeypatch, rows, **raw):
    _setup(monkeypatch, rows, 14)
    ereceipt_schema.POS_INVOICE_RAW_DATA.update(currency="USD", conversion_rate=50, plc_conversion_rate=50, **raw)


def test_usd_receipt_line_is_in_egp(monkeypatch):
    # 10 x 2 USD list, 0.1 USD off per unit; 1 USD = 50 EGP
    row = _row(net_rate=1.9, net_amount=19, discount_amount=0.1, price_list_rate=2, base_price_list_rate=100)
    _usd(monkeypatch, [row])
    lines, totals = _receipt()
    d = lines[0].model_dump(exclude_none=True)
    assert (d["unitPrice"], d["totalSale"], d["netSale"]) == (100, 1000, 950)
    assert d["taxableItems"][0]["amount"] == 133
    assert d["total"] == 1083
    assert _broken_rules(lines, totals) == []


def test_usd_receipt_hook_sees_egp_and_its_answer_stays_egp(monkeypatch):
    row = _row(net_rate=1.9, net_amount=19, discount_amount=0.1, price_list_rate=2, base_price_list_rate=100)
    _usd(monkeypatch, [row])
    seen = []
    _line_hooks(monkeypatch, [lambda invoice, item, line: seen.append(dict(line)) or _option_two(invoice, item, line)])
    lines, totals = _receipt()
    assert (seen[0]["unit_value"], seen[0]["sales_total"], seen[0]["net_total"]) == (100, 1000, 950)
    d = lines[0].model_dump(exclude_none=True)
    assert (d["netSale"], d["taxableItems"][0]["amount"], d["total"]) == (1000, 140, 1090)
    assert _broken_rules(lines, totals) == []


def test_usd_free_row_from_item_price_is_converted_to_egp(monkeypatch):
    row = _row(is_free_item=1, net_rate=0, net_amount=0, discount_amount=0, base_price_list_rate=0)
    _usd(monkeypatch, [row])
    monkeypatch.setattr(ereceipt_schema, "item_list_rate", lambda *a, **k: 2.0)  # price list in USD
    (line,) = ereceipt_schema.get_pos_receipt_item_data()
    assert (line.unitPrice, line.totalSale, line.netSale) == (100, 1000, 0)


def test_usd_receipt_header_is_in_egp(monkeypatch):
    import datetime

    _usd(monkeypatch, [_row()], name="POS-1", posting_date=datetime.date(2026, 12, 1),
         posting_time=datetime.timedelta(hours=10))  # fmt: skip
    assert ereceipt_schema.get_pos_ereceipt_header().currency == "EGP"


def test_exact_row_with_a_repeating_unit_price_declares_no_discount(monkeypatch):
    """net 200 for 3: unitPrice 66.66667 makes totalSale 200.00001; that is rounding, not a discount."""
    _setup(monkeypatch, [_row(qty=3, net_rate=66.67, net_amount=200, discount_amount=0)], 14)
    lines, totals = _receipt()
    assert "commercialDiscountData" not in lines[0].model_dump(exclude_none=True)
    assert "totalCommercialDiscount" not in totals
    assert _broken_rules(lines, totals) == []


def test_usd_receipt_buyer_id_threshold_is_in_egp(monkeypatch):
    """ETA's 150000 EGP national-ID threshold: 4000 USD x 50 is 200000 EGP."""
    _usd(monkeypatch, [_row()], customer="C", grand_total=4000, base_grand_total=200000)
    monkeypatch.setattr(frappe.db, "get_value", lambda *a, **k: "")
    with pytest.raises(frappe.ValidationError):
        ereceipt_schema.ReceiptBuyer(type="P", id="", name="C")


def test_built_receipt_sends_the_discount_totals_and_hashes_what_it_sends(monkeypatch):
    """The whole build_erceipt_json (master data stubbed): one discounted row, one D11 option 2 row."""
    import datetime

    rows = [_row(), _row(item_code="Y", item_name="Y")]
    _setup(monkeypatch, rows, 14)
    ereceipt_schema.POS_INVOICE_RAW_DATA.update(
        name="POS-1", posting_date=datetime.date(2026, 12, 1), posting_time=datetime.timedelta(hours=10),
        taxes=[frappe._dict(item_wise_tax_detail=json.dumps({"X": [14, 0], "Y": [14, 0]}))],
    )  # fmt: skip
    _line_hooks(monkeypatch, [lambda invoice, item, line: _option_two(invoice, item, line) if item.item_code == "Y" else None])
    monkeypatch.setattr(ereceipt_schema, "set_global_raw_data", lambda *a: None)
    monkeypatch.setattr(
        ereceipt_schema, "get_pos_receipt_seller",
        lambda: ereceipt_schema.ReceiptSeller.model_construct(rin="1", companyTradeName="S", branchCode="0", activityCode="1"),
    )  # fmt: skip
    monkeypatch.setattr(
        ereceipt_schema, "get_pos_receipt_buyer", lambda: ereceipt_schema.ReceiptBuyer.model_construct(type="P", id="", name="B")
    )
    built = ereceipt_schema.build_erceipt_json("POS-1", "POS Invoice")
    sent = built.model_dump(exclude_none=True)
    (receipt,) = sent["receipts"]
    assert "None" not in json.dumps(sent) and "null" not in json.dumps(sent)
    assert (receipt["totalCommercialDiscount"], receipt["totalItemsDiscount"]) == (50, 50)
    assert (receipt["netAmount"], receipt["totalAmount"]) == (1950, 1083 + 1090)
    assert receipt["header"]["currency"] == "EGP"
    unhashed = {**receipt, "header": {**receipt["header"], "uuid": ""}}  # hashed with an empty uuid
    assert receipt["header"]["uuid"] == ereceipt_schema.validate_and_generate_uuid(unhashed)


# --- review E-04: a cash/non-trade Grand Total discount on a receipt ---------------------------


def test_a_cash_grand_total_discount_is_the_extra_receipt_discount(monkeypatch):
    """ERPNext leaves rows and VAT whole for a cash discount: 100 + 14 - 10 = 104."""
    row = _row(net_rate=100, net_amount=100, discount_amount=0, qty=1)
    _setup(monkeypatch, [row], 14)
    ereceipt_schema.POS_INVOICE_RAW_DATA.update(
        apply_discount_on="Grand Total", is_cash_or_non_trade_discount=1, discount_amount=10, base_discount_amount=10
    )
    monkeypatch.setattr(frappe, "get_hooks", lambda *a, **k: [])
    lines = ereceipt_schema.get_pos_receipt_item_data()
    totals = ereceipt_schema._receipt_totals(lines)
    assert totals["totalAmount"] == 104
    assert [d.amount for d in totals["extraReceiptDiscountData"]] == [10]


def test_a_spread_discount_is_never_an_extra_receipt_discount(monkeypatch):
    row = _row(net_rate=100, net_amount=100, discount_amount=0, qty=1)
    _setup(monkeypatch, [row], 14)
    ereceipt_schema.POS_INVOICE_RAW_DATA.update(apply_discount_on="Grand Total", discount_amount=10)
    monkeypatch.setattr(frappe, "get_hooks", lambda *a, **k: [])
    totals = ereceipt_schema._receipt_totals(ereceipt_schema.get_pos_receipt_item_data())
    assert "extraReceiptDiscountData" not in totals and totals["totalAmount"] == 114


# --- review E-05: each tax row keeps its ETA type; withholding (T4) is subtracted --------------


def test_withholding_is_subtracted_and_keeps_its_type(monkeypatch):
    row = _row(net_rate=100, net_amount=100, discount_amount=0, qty=1)
    _setup(monkeypatch, [row])
    ereceipt_schema.POS_INVOICE_RAW_DATA["taxes"] = [
        frappe._dict(eta_tax_type="T1", eta_tax_sub_type="V009", item_wise_tax_detail=json.dumps({"X": [14, 0]})),
        frappe._dict(eta_tax_type="T4", eta_tax_sub_type="W010", item_wise_tax_detail=json.dumps({"X": [1, 0]})),
        frappe._dict(disable_eta=1, eta_tax_type="T1", item_wise_tax_detail=json.dumps({"X": [5, 0]})),
    ]
    m = ereceipt_schema._get_item_metrics(row)
    assert [(t.taxType, t.subType, t.amount) for t in m["taxable_items"]] == [("T1", "V009", 14), ("T4", "W010", 1)]
    assert m["item_total"] == 113


def test_any_eta_sub_type_of_the_tax_tables_is_accepted(monkeypatch):
    """E-05 must not refuse a receipt whose tax row has another ETA type (T2 table tax, Tbl01)."""
    row = _row(net_rate=100, net_amount=100, discount_amount=0, qty=1)
    _setup(monkeypatch, [row])
    ereceipt_schema.POS_INVOICE_RAW_DATA["taxes"] = [
        frappe._dict(eta_tax_type="T2", eta_tax_sub_type="Tbl01", item_wise_tax_detail=json.dumps({"X": [5, 0]})),
    ]
    m = ereceipt_schema._get_item_metrics(row)
    assert [(t.taxType, t.subType, t.amount) for t in m["taxable_items"]] == [("T2", "Tbl01", 5)]
    with pytest.raises(Exception):
        ereceipt_schema.SingleTaxableItems(taxType="T1", subType="NOPE", amount=1, rate=1)


def test_a_priceless_gift_on_submit_ereceipt_holds_and_alerts(monkeypatch):
    """Owner decision #10 on the receipt path: not an Error Log only. Held + alert on both doctypes
    (POS Invoice has eta_status from this app's fixture, final review M2)."""
    from erpnext_egypt_compliance.erpnext_eta.line_hooks import MissingListPrice

    def missing(*a, **k):
        raise MissingListPrice("X", "PL")

    written, told = [], []
    monkeypatch.setattr(ereceipt_schema, "check_invoice_permission", lambda *a, **k: None)
    monkeypatch.setattr(frappe.db, "get_value", lambda *a, **k: 0)
    monkeypatch.setattr(frappe.db, "has_column", lambda *a, **k: True)
    monkeypatch.setattr(frappe, "msgprint", lambda *a, **k: None)
    monkeypatch.setattr(frappe.db, "set_value", lambda dt, dn, f, v, **k: written.append((dt, f, v)))
    monkeypatch.setattr(ereceipt_schema, "build_erceipt_json", missing)
    monkeypatch.setattr(frappe, "get_hooks", lambda name, *a, **k: ["h"] if name == "eta_document_held" else [])
    monkeypatch.setattr(frappe, "get_attr", lambda p: lambda doc, e: told.append((doc.doctype, e.item_code)))
    ereceipt_schema.submit_ereceipt("SINV-1", "P", "Sales Invoice")
    ereceipt_schema.submit_ereceipt("POS-1", "P", "POS Invoice")
    assert written == [
        ("Sales Invoice", "eta_status", "Held"),
        ("Sales Invoice", "eta_hold_reason", "gift_price"),
        ("POS Invoice", "eta_status", "Held"),
        ("POS Invoice", "eta_hold_reason", "gift_price"),
    ]
    assert told == [("Sales Invoice", "X"), ("POS Invoice", "X")]
