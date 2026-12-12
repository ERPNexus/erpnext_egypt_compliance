import frappe
from frappe import _
from frappe.utils import flt, nowdate


class MissingListPrice(frappe.ValidationError):
    """A free row with no list price anywhere: its ETA document is held until the price is fixed
    (owner decision #10); the invoice itself is never blocked."""

    def __init__(self, item_code, price_list):
        self.item_code, self.price_list = item_code, price_list
        super().__init__(_("No list price for item {0} in price list {1}").format(item_code, price_list))


def free_row_list_price(invoice: dict, item: dict, lookup) -> float:
    """A free row's list price, in the PRICE LIST currency, resolved once per row (cached on the
    row). An app's `eta_free_row_list_price` hook, fn(invoice, item) -> price or None, answers
    first: a price it stamped at submit, so a later Item Price edit never changes a signed
    document. Otherwise `lookup` (Item Price, on the posting date). None anywhere: MissingListPrice."""
    if "_eta_list_price" not in item:
        price = 0.0
        for path in frappe.get_hooks("eta_free_row_list_price") or []:
            price = flt(frappe.get_attr(path)(invoice, item))
            if price:
                break
        if not price:
            price = flt(
                lookup(
                    item,
                    invoice.get("selling_price_list"),
                    customer=invoice.get("customer"),
                    on_date=invoice.get("posting_date"),
                )
            )
        item["_eta_list_price"] = price
    if not item["_eta_list_price"]:
        raise MissingListPrice(item.get("item_code"), invoice.get("selling_price_list"))
    return item["_eta_list_price"]


def item_list_rate(item: dict, price_list: str | None, customer: str | None = None, on_date=None) -> float:
    """The list price of an invoice row, from Item Price, in the PRICE LIST currency (the caller
    converts it: plc_conversion_rate to company currency).

    ERPNext resets price_list_rate to 0 on free rows (is_free_item), but the Item Price still
    holds the list price. Look it up by (item, price list, row uom); when the row's uom has no
    price, take the stock-uom price times the row's conversion factor. A price made for this
    customer wins over the general one; only prices valid on the date count. Returns 0.0 when
    nothing is found. Read-only, no permission checks.
    """
    code = item.get("item_code")
    if not code or not price_list:
        return 0.0

    today = str(on_date or nowdate())
    stock_uom = frappe.db.get_value("Item", code, "stock_uom")
    prices = frappe.get_all(
        "Item Price",
        filters={"item_code": code, "price_list": price_list},
        fields=["uom", "price_list_rate", "valid_from", "valid_upto", "customer"],
        order_by="valid_from desc",
    )

    def best(uom):
        live = [
            p
            for p in prices
            if (p.get("uom") or stock_uom) == uom
            and (not p.get("valid_from") or str(p["valid_from"]) <= today)
            and (not p.get("valid_upto") or str(p["valid_upto"]) >= today)
            and (not p.get("customer") or p["customer"] == customer)
        ]
        live.sort(key=lambda p: p.get("customer") != customer)  # stable: latest valid_from stays first
        return flt(live[0]["price_list_rate"]) if live else None

    price = best(item.get("uom") or stock_uom)
    if price is None:
        base = best(stock_uom)
        price = base * flt(item.get("conversion_factor") or 1) if base is not None else 0.0
    return flt(price)


LINE_KEYS = ("unit_value", "sales_total", "net_total", "discount_rate", "discount_amount", "items_discount")


def apply_line_hooks(invoice: dict, item: dict, line: dict) -> dict:
    """Let other apps override a line: every dotted path in the `eta_invoice_line` hook is
    called as fn(invoice, item, line). `line` holds the app's computed values, all in EGP
    (LINE_KEYS), plus read-only `vat_rate` (the row's VAT %). A hook returns None (leave as is) or a dict with any subset of those keys,
    merged in order, so a later hook sees an earlier one's result. Amounts are EGP: for a
    foreign-currency invoice the hook returns EGP already (invoice["conversion_rate"] is
    there to convert with). Exceptions propagate, so a failing hook fails the submit loudly.
    With no hook registered the line comes back unchanged."""
    for path in frappe.get_hooks("eta_invoice_line") or []:
        result = frappe.get_attr(path)(invoice, item, dict(line))
        if result:
            line = {**line, **{k: v for k, v in result.items() if k in LINE_KEYS}}
    return line
