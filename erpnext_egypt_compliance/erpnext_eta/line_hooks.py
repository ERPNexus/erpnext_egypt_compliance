import frappe
from frappe.utils import flt, nowdate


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
