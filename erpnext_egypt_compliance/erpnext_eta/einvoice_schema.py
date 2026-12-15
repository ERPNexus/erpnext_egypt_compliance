import collections
import json
import re

from typing import List, Dict, NoReturn, Optional

import pydantic
from pydantic import BaseModel, validator, Field, root_validator

import frappe
from frappe import _
from erpnext_egypt_compliance.erpnext_eta.utils import (
    cash_discount,
    eta_datetime_issued_format,
    validate_allowed_values,
    eta_round,
)
from erpnext_egypt_compliance.erpnext_eta.ereceipt_schema import ItemWiseTaxDetails
from erpnext_egypt_compliance.erpnext_eta.legacy_einvoice import _abs_values
from erpnext_egypt_compliance.erpnext_eta.line_hooks import apply_line_hooks, free_row_list_price, item_list_rate
INVOICE_RAW_DATA = {}
COMPANY_DATA = {}
# Whether item-level discounts are shown on the ETA tax invoice for the current
# invoice. Resolved per invoice in set_global_raw_data(); see _resolve_show_discount.
SHOW_DISCOUNT = True


class Signature(BaseModel):
    signatureType: str = Field(default="I")
    value: str = Field(...)


class TaxTotals(BaseModel):
    taxType: str
    amount: float = Field(default=0.0)

    @validator("amount")
    def apply_eta_round_tax_totals(cls, value, values):
        return eta_round(value)


class TaxableItem(BaseModel):
    taxType: str = Field(...)
    subType: str = Field(...)
    amount: float = Field(default=0.0)
    rate: float = Field(default=14)


class Discount(BaseModel):
    rate: float = Field(default=0.0)
    amount: float = Field(default=0.0)


class Value(BaseModel):
    currencySold: str = Field(...)
    amountEGP: float = Field(...)
    amountSold: float = Field(default=None)
    currencyExchangeRate: float = Field(default=None)

    @validator("amountEGP")
    def apply_eta_round_amount_egp(cls, value, values):
        return eta_round(value)


class InvoiceLine(BaseModel):
    description: str
    itemType: str
    itemCode: str
    internalCode: str = Field(default=None)
    unitType: str
    quantity: float
    salesTotal: float
    netTotal: float
    total: float
    discount: Optional[List[Discount]] = Field(default=None)
    taxableItems: List[TaxableItem]
    unitValue: Value
    valueDifference: float = Field(default=0.0)
    totalTaxableFees: float = Field(default=0.0)
    itemsDiscount: float = Field(default=0.0)

    @root_validator(pre=True)
    def validate_mandatories(cls, values):
        return validate_mandatory_fields(cls, values)

    @validator("quantity")
    def quantity_must_not_be_zero(cls, value):
        # Returns (credit notes) carry negative qty until _abs_values; only zero is refused.
        if value == 0:
            raise ValueError("quantity must be larger than 0")
        return value

    @validator("itemType")
    def item_type_must_be_one_of(cls, value, values):
        allowed_types = ["GS1", "EGS"]
        return validate_allowed_values(value, allowed_types)

    @validator("salesTotal", "netTotal", "total")
    def apply_eta_round_sales_total(cls, value, values):
        return eta_round(value)

    @validator("taxableItems")
    def apply_eta_round_taxable_items(cls, value, values):
        for tax in value:
            tax.amount = eta_round(tax.amount)
        return value


class Delivery(BaseModel):
    approach: Optional[str] = Field(default=None)
    packaging: Optional[str] = Field(default=None)
    dateValidity: Optional[str] = Field(default=None)
    exportPort: Optional[str] = Field(default=None)
    countryOfOrigin: Optional[str] = Field(default=None)
    grossWeight: Optional[float] = Field(default=None)
    netWeight: Optional[float] = Field(default=None)
    terms: Optional[str] = Field(default=None)


    @classmethod
    def get_delivery_data(cls, invoice):
        from datetime import date, datetime
        from frappe.core.utils import html2text

        if not invoice.get("custom_eta_more_details", []):
            return cls()

        delivery = invoice.get("custom_eta_more_details")[0]
        
        date_validity = delivery.get("date_validity")

        if isinstance(date_validity, str):
            date_validity = datetime.strptime(date_validity, "%Y-%m-%d").strftime("%Y-%m-%dT%H:%M:%SZ")
        elif isinstance(date_validity, date):
            date_validity = date_validity.strftime("%Y-%m-%dT%H:%M:%SZ")
        else:
            date_validity = None

        # strip terms
        if delivery.get("terms"):
            terms = frappe.get_value("Terms and Conditions", delivery.get("terms"), "terms", as_dict=True)
            if terms:
                delivery["terms"] = html2text(terms.get("terms"))


        return cls(
            approach=delivery.get("approach"),
            packaging=delivery.get("packaging"),
            dateValidity=date_validity,
            exportPort=delivery.get("export_port"),
            countryOfOrigin=delivery.get("country_of_origin"),
            grossWeight=delivery.get("gross_weight"),
            netWeight=delivery.get("net_weight"),
            terms=delivery.get("terms"),
        )
    

class Payment(BaseModel):
    bankName: Optional[str] = Field(default=None)
    bankAddress: Optional[str] = Field(default=None)
    bankAccountNo: Optional[str] = Field(default=None)
    bankAccountIBAN: Optional[str] = Field(default=None)
    swiftCode: Optional[str] = Field(default=None)
    terms: Optional[str] = Field(default=None)

    @validator("swiftCode", pre=True)
    def validate_swift_code(cls, v):
        if not v:
            return v

        v = v.strip().upper()

        # Validate SWIFT code format
        pattern = re.compile(r"^[A-Z]{6}[A-Z0-9]{2}([A-Z0-9]{3})?$")
        if not pattern.match(v):
            raise ValueError("Invalid SWIFT code format.")
        return v

    @classmethod
    def get_payment_data(cls, bank_account: str, terms: str | None = None):
        from frappe.utils import strip_html
        from frappe.contacts.doctype.address.address import get_address_display

        bank_account_data = frappe.get_value("Bank Account", bank_account, ["bank", "bank_account_no", "iban",], as_dict=True)
        swift_number = frappe.get_value("Bank", bank_account_data.get("bank"), "swift_number")
        # strip terms
        if terms:
            terms = strip_html(terms)

        # get Bank Address
        address_name = frappe.get_all(
            "Dynamic Link",
            filters={
                "link_doctype": "Bank",
                "link_name": bank_account_data.get("bank"),
                "parenttype": "Address",
                "parentfield": "links"
            },
            fields=["parent"],
            limit=1
        )

        bank_address = None
        if address_name:
            bank_address = frappe.get_doc("Address", address_name[0].parent)
            bank_address = get_address_display(bank_address.as_dict()).replace("<br>", " ")

        return cls(
            bankName=bank_account_data.bank,
            bankAddress=bank_address,
            bankAccountNo=bank_account_data.bank_account_no,
            bankAccountIBAN=bank_account_data.iban,
            swiftCode=swift_number,
            terms=terms,
        )


class ReceiverAddress(BaseModel):
    country: str
    governate: str
    regionCity: str
    street: str
    buildingNumber: str
    # postalCode: str
    # floor: str
    # room: str
    # landmark: str
    # additionalInformation: str


class Receiver(BaseModel):
    type: str
    id: Optional[str] = None
    name: str = Field(...)
    address: ReceiverAddress = Field(...)

    @validator("type")
    def type_must_be_receiver(cls, value, values):
        allowed_types = ["B", "P", "F"]
        return validate_allowed_values(value, allowed_types)

    @validator("id", pre=True, always=True)
    def normalize_id(cls, value):
        """Strip dashes/spaces, allow None if missing"""
        if not value:
            return None
        return re.sub(r"[^A-Za-z0-9]", "", value)

    @validator("name")
    def name_default_values(cls, value, values):
        if values.get("type") == "P":
            return "Walkin Customer"
        return value


class IssuerAddress(BaseModel):
    branchId: str = Field(...)
    country: str = Field(default="EG")
    governate: str = Field(...)
    regionCity: str = Field(...)
    street: str = Field(...)
    buildingNumber: str = Field(...)
    postalCode: Optional[str] = None
    floor: Optional[str] = None
    room: Optional[str] = None
    landmark: Optional[str] = None
    additionalInformation: Optional[str] = None

    @root_validator(pre=True)
    def validate_mandatories(cls, values):
        return validate_mandatory_fields(cls, values)



class Issuer(BaseModel):
    id: str = Field(...)
    type: str = Field(default="B")
    name: str = Field(...)
    address: IssuerAddress = Field(...)

    @root_validator(pre=True)
    def validate_mandatories(cls, values):
        return validate_mandatory_fields(cls, values)

    @validator("type")
    def type_must_be_issuer(cls, value, values):
        allowed_types = ["B", "P", "F"]
        return validate_allowed_values(value, allowed_types)


class Invoice(BaseModel):
    issuer: Issuer
    receiver: Receiver
    documentType: str = Field(default="I")
    documentTypeVersion: str = Field(default="1.0")
    dateTimeIssued: str = Field(...)
    taxpayerActivityCode: str = Field(...)
    internalID: str = Field(...)
    invoiceLines: List[InvoiceLine]
    totalDiscountAmount: Optional[float] = Field(default=0.0)
    totalSalesAmount: float = Field(default=0.0)
    netAmount: float = Field(default=0.0)
    totalAmount: float = Field(default=0.0)
    taxTotals: List[TaxTotals]
    signatures: List[Signature] = Field(default=None)

    extraDiscountAmount: float = Field(default=0.0)
    totalItemsDiscountAmount: float = Field(default=0.0)
    purchaseOrderReference: str = Field(default=None)
    purchaseOrderDescription: str = Field(default=None)
    salesOrderReference: str = Field(default=None)
    salesOrderDescription: str = Field(default=None)
    proformaInvoiceNumber: str = Field(default=None)
    payment: Payment = Field(default=None)
    delivery: Delivery = Field(default=None)

    @root_validator(pre=True)
    def validate_mandatories(cls, values):
        return validate_mandatory_fields(cls, values)

    @validator("dateTimeIssued", pre=True, always=True)
    def eta_datetime_format(cls, value):
        seconds = INVOICE_RAW_DATA.get("posting_time").seconds
        return eta_datetime_issued_format(value, seconds)

    @validator(
        "totalSalesAmount", "netAmount", "totalAmount", "totalDiscountAmount",
        "totalItemsDiscountAmount", "extraDiscountAmount",
    )
    def apply_eta_round_total_sales_amount(cls, value, values):
        return eta_round(value)

    def json(self, **kwargs):
        return json.dumps(self.dict(exclude_none=True, exclude_unset=True), **kwargs)


def get_invoice_asjson(docname: str, as_dict: bool=False):
    # Get the raw data from the database
    set_global_raw_data(docname)

    issuer = get_issuer()
    receiver = get_receiver()
    validate_receiver_compliance(receiver)
    document_type = "C" if INVOICE_RAW_DATA.get("is_return") else "I"
    document_type_version = "1.0" if INVOICE_RAW_DATA.eta_signature else "0.9"
    date_time_issued = INVOICE_RAW_DATA.get("posting_date")
    taxpayer_activity_code = COMPANY_DATA.get("eta_default_activity_code")
    internal_id = INVOICE_RAW_DATA.get("name")
    first_row = INVOICE_RAW_DATA.get("custom_eta_more_details")[0] if INVOICE_RAW_DATA.get("custom_eta_more_details") else {}
    purchase_order_reference = INVOICE_RAW_DATA.get("po_no")
    purchase_order_description = first_row.get("purchase_order_description") if INVOICE_RAW_DATA.get("custom_eta_more_details") else ""
    sales_order_reference = first_row.get("sales_order_reference") if INVOICE_RAW_DATA.get("custom_eta_more_details") else ""
    sales_order_description = first_row.get("sales_order_description") if INVOICE_RAW_DATA.get("custom_eta_more_details") else ""
    proforma_invoice_number = first_row.get("proforma_invoice_number") if INVOICE_RAW_DATA.get("custom_eta_more_details") else ""
    bank_acc = first_row.get("bank_account") if INVOICE_RAW_DATA.get("custom_eta_more_details") else None
    payment = None
    if bank_acc:
        payment = Payment.get_payment_data(bank_account=bank_acc, terms=INVOICE_RAW_DATA.get("terms"))
    invoice_lines = get_invoice_lines()
    total_discount_amount = calculate_total_discount_amount(invoice_lines)
    total_sales_amount = sum([line.salesTotal for line in invoice_lines])
    net_amount, __legacy_total_amount = get_net_total_amount(invoice_lines)
    extra_discount_amount = get_extra_discount_amount()
    total_amount = sum(line.total for line in invoice_lines) - extra_discount_amount
    tax_totals = get_tax_totals(invoice_lines)
    signatures = get_signatures()

    invoice = Invoice(
        issuer=issuer,
        receiver=receiver,
        documentType=document_type,
        documentTypeVersion=document_type_version,
        dateTimeIssued=date_time_issued,
        taxpayerActivityCode=taxpayer_activity_code,
        internalID=internal_id,
        purchaseOrderReference=purchase_order_reference or "",
        purchaseOrderDescription=purchase_order_description or "",
        salesOrderReference=sales_order_reference or "",
        salesOrderDescription=sales_order_description or "",
        proformaInvoiceNumber=proforma_invoice_number or "",
        payment=payment.model_dump() if payment else {},
        delivery=Delivery.get_delivery_data(INVOICE_RAW_DATA).model_dump(),
        invoiceLines=invoice_lines,
        totalDiscountAmount=total_discount_amount,
        extraDiscountAmount=extra_discount_amount,
        totalSalesAmount=total_sales_amount,
        netAmount=net_amount,
        totalAmount=total_amount,
        totalItemsDiscountAmount=calculate_total_items_discount_amount(invoice_lines),
        taxTotals=tax_totals,
        signatures=signatures,
    )

    return invoice.json(indent=4, ensure_ascii=False) if not as_dict else _abs_values(invoice.model_dump(exclude_none=True, exclude_unset=True))


def _resolve_show_discount(company_data: Dict, selling_price_list: Optional[str]) -> bool:
    """Resolve whether item-level discounts are shown on the ETA tax invoice.

    The Company `show_discount_on_tax_invoice` checkbox is the default. If the
    invoice's selling Price List has the checkbox ticked it turns the discount on
    regardless of the Company setting; an unticked Price List falls back to the
    Company setting.
    """
    company_flag = bool(company_data.get("show_discount_on_tax_invoice"))
    price_list_flag = False
    if selling_price_list:
        price_list_flag = bool(
            frappe.get_value("Price List", selling_price_list, "show_discount_on_tax_invoice")
        )
    return company_flag or price_list_flag


def set_global_raw_data(docname: str) -> None:
    """Get the raw POS data from the database."""

    def _pos_total_qty():
        """Add _total_qty to the POS Invoice Item."""
        total = collections.defaultdict(int)
        for item in INVOICE_RAW_DATA.get("items"):
            total[item.get("item_code")] += item.get("qty")
        INVOICE_RAW_DATA["_total_qty"] = total

    def _add_branch_data():
        """Add branch data to the POS Invoice."""
        branch = frappe.get_doc("Branch", COMPANY_DATA.get("eta_default_branch"))
        branch_address = frappe.get_doc("Address", branch.get("eta_branch_address"))
        INVOICE_RAW_DATA["branch_data"] = {
            **branch.as_dict(),
            **branch_address.as_dict(),
        }

    global INVOICE_RAW_DATA
    global COMPANY_DATA
    global SHOW_DISCOUNT

    # Set the global POS data
    INVOICE_RAW_DATA = frappe.get_doc("Sales Invoice", docname).as_dict()

    # Set the global company data
    COMPANY_DATA = frappe.get_doc("Company", INVOICE_RAW_DATA.get("company")).as_dict()

    # Resolve whether item-level discounts are shown on the ETA tax invoice
    SHOW_DISCOUNT = _resolve_show_discount(
        COMPANY_DATA, INVOICE_RAW_DATA.get("selling_price_list")
    )

    _pos_total_qty()
    _add_branch_data()


def get_issuer():
    """Get the invoice issuer."""
    return Issuer(
        type=COMPANY_DATA.get("eta_issuer_type"),
        id=COMPANY_DATA.get("eta_tax_id"),
        name=COMPANY_DATA.get("eta_issuer_name"),
        address=IssuerAddress(
            branchId=INVOICE_RAW_DATA.get("branch_data").get("eta_branch_id"),
            country=frappe.db.get_value("Country", COMPANY_DATA.get("country"), "code"),
            governate=INVOICE_RAW_DATA.get("branch_data").get("state"),
            regionCity=INVOICE_RAW_DATA.get("branch_data").get("city"),
            street=INVOICE_RAW_DATA.get("branch_data").get("address_line1"),
            buildingNumber=INVOICE_RAW_DATA.get("branch_data").get("building_number"),
            postalCode=COMPANY_DATA.get("postal_code", None),
            floor=COMPANY_DATA.get("floor", None),
            room=COMPANY_DATA.get("room", None),
            landmark=COMPANY_DATA.get("landmark", None),
            additionalInformation=COMPANY_DATA.get("additional_information", None),
        ),
    )


class ReceiverNotReady(frappe.ValidationError):
    """The shop's tax data is incomplete; `missing` names what (codes)."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.missing = []


def receiver_not_ready(code: str, message: str) -> NoReturn:
    try:
        frappe.throw(message, exc=ReceiverNotReady, title=_("ETA Validation"))
    except ReceiverNotReady as e:
        e.missing = [code]
        raise


def get_receiver():
    """Get the invoice receiver."""
    customer = frappe.get_doc("Customer", INVOICE_RAW_DATA.get("customer")).as_dict()
    customer_type = customer.get("eta_receiver_type") or "P"
    customer_label = customer.get("customer_name") or customer.get("name")
    # a shop with no Tax ID has tax_id None (not missing): sent as a person with no id (ETA allows it
    # under the threshold checked below)
    customer_id = (customer.get("tax_id") or "").replace("-", "")

    # TODO Investigate a better pydantic way to do this validation
    if customer_type == "B":
        if not customer_id:
            receiver_not_ready(
                "business_tax_id",
                _("Customer {0} must have a Tax ID to be used as Business receiver.").format(customer_label),
            )
    if customer_type == "P" and INVOICE_RAW_DATA.get("grand_total") >= 45000 and not re.match(r"^\d{14}$", customer_id):
        receiver_not_ready(
            "person_national_id",
            _("Customer {0} must have a valid Tax ID (14 digits) to be used as Business receiver for invoices with grand total equal or above 45,000 EGP.").format(customer_label),
        )
    if customer_type == "F" and not customer_id:
        receiver_not_ready(
            "foreign_tax_id",
            _("Customer {0} must have a Tax ID to be used as Foreign receiver.").format(customer_label),
        )

    # no primary address (a person may have none): ETA's placeholder address, as before
    address = ReceiverAddress(
        country="EG",
        governate="Egypt",
        regionCity="EG City",
        street="Street 1",
        buildingNumber="B0",
    )

    customer_address_name = customer.get("customer_primary_address")
    if customer_type == "F" and not customer_address_name:
        receiver_not_ready(
            "foreign_address",
            _("Customer {0} must have a primary address.").format(customer_label),
        )

    if customer_address_name:
        customer_address = frappe.get_doc("Address", customer_address_name)
        try:
            address = ReceiverAddress(
                country=frappe.db.get_value("Country", customer_address.country, "code"),
                governate=customer_address.state,
                regionCity=customer_address.city,
                street=customer_address.address_line1,
                buildingNumber=customer_address.building_number or "B0"
                # postalCode=customer_address.pincode or None,
                # floor=customer_address.floor or None,
                # room=customer_address.room or None,
                # landmark=customer_address.landmark or None,
                # additionalInformation=customer_address.address_line2 or None,
            )
        except pydantic.ValidationError as e:
            if any(err["loc"] and err["loc"][0] == "governate" for err in e.errors()):
                receiver_not_ready(
                    "governorate", _("The address of customer {0} has no governorate").format(customer_label)
                )
            receiver_not_ready("address", _("The address of customer {0} is incomplete").format(customer_label))

    try:
        eta_receiver = Receiver(
            type=customer_type,
            id=customer_id,
            name=customer.get("customer_name"),
            address=address,
        )
    except pydantic.ValidationError:
        receiver_not_ready("name", _("Customer {0} has no name").format(customer_label))
    return eta_receiver

def validate_receiver_compliance(receiver: Receiver):
    """Validate ETA compliance rules for receiver before submission."""

    if receiver.type == "B":
        if not receiver.id or not re.fullmatch(r"\d{9}", receiver.id):
            receiver_not_ready("business_tax_id", _("Business customers must have a valid 9-digit Tax ID"))

    elif receiver.type == "P":
        if INVOICE_RAW_DATA.get("grand_total") >= 25000:
            if not receiver.id or not re.fullmatch(r"\d{14}", receiver.id):
                receiver_not_ready(
                    "person_national_id",
                    _("Individuals with invoices ≥ 25,000 EGP must have a valid 14-digit Tax ID"),
                )

    # Foreign ("F") → no strict rule for now
    return True


def _get_item_total(_net_total: float, _taxable_items) -> float:
    return sum([_net_total, sum(tax.amount for tax in _taxable_items)])


def _get_tax_amount(item_tax_detail: float, net_rate: float, qty: float, _exchange_rate: float) -> float:
    return item_tax_detail * net_rate * qty * _exchange_rate


def _get_item_taxable_items(_item_data: Dict, net_total: float):
    """Calculate taxable items - use net_total as tax base."""
    taxable_items = []
    if INVOICE_RAW_DATA.get("taxes"):
        for tax in INVOICE_RAW_DATA.get("taxes"):
            if tax.get("disable_eta"):
                continue

            tax_type = tax.get("eta_tax_type")
            sub_type = tax.get("eta_tax_sub_type")

            item_wise_tax_detail_asjson = json.loads(tax.get("item_wise_tax_detail"))
            items_tax_detail_list = ItemWiseTaxDetails(data=item_wise_tax_detail_asjson)
            item_tax_detail = items_tax_detail_list.data.get(_item_data.get("item_code"))

            rate = item_tax_detail[0]

            # HOTFIX: Use net_total (already in EGP) as tax base
            # TODO: Test & Support the Tax Price inclusive.
            amount = eta_round(net_total * rate / 100)

            taxable_items.append(
                TaxableItem(
                    taxType=tax_type,
                    amount=amount,
                    subType=sub_type,
                    rate=rate,
                )
            )
    return taxable_items


def _item_vat_rate(_item_data: Dict) -> float:
    """The row's VAT rate: the T1 tax row's detail for the item, else the first enabled row that has
    one, else 0."""
    rates = []
    for tax in INVOICE_RAW_DATA.get("taxes") or []:
        if tax.get("disable_eta"):
            continue
        detail = ItemWiseTaxDetails(data=json.loads(tax.get("item_wise_tax_detail"))).data.get(
            _item_data.get("item_code")
        )
        if detail:
            if tax.get("eta_tax_type") == "T1":
                return detail[0]
            rates.append(detail[0])
    return rates[0] if rates else 0


def _free_row_list_rates(_item_data: Dict):
    """(amountEGP, amountSold) of a free row's list price, or None for a paid row.

    A free row (promotion gift) must go out at its list price with a 100% discount. ERPNext
    resets its price_list_rate to 0, so the price comes from Item Price. Item Price is in the
    PRICE LIST currency; ERPNext's own relation turns it into company currency (EGP) with
    plc_conversion_rate, and into the invoice currency with conversion_rate. A free row that
    already carries a list price keeps it. A free row with no price anywhere raises
    MissingListPrice: the submit hook holds the ETA document (never 0 to the tax authority)."""
    if not _item_data.get("is_free_item"):
        return None
    egp = _item_data.get("base_price_list_rate") or 0.0
    if egp:
        sold = _item_data.get("price_list_rate") or egp / (INVOICE_RAW_DATA.get("conversion_rate") or 1)
        return egp, sold
    price = free_row_list_price(INVOICE_RAW_DATA, _item_data, item_list_rate)
    egp = price * (INVOICE_RAW_DATA.get("plc_conversion_rate") or 1)
    return egp, egp / (INVOICE_RAW_DATA.get("conversion_rate") or 1)


def _has_document_discount() -> bool:
    return bool(INVOICE_RAW_DATA.get("discount_amount") or INVOICE_RAW_DATA.get("additional_discount_percentage"))


def _net_total_discount() -> bool:
    """A document discount ERPNext spreads into the rows: Net Total, or Grand Total without the
    cash flag. The rows' net_amount and the taxes already carry it, so the lines carry it too."""
    return _has_document_discount() and not cash_discount(INVOICE_RAW_DATA)


def get_extra_discount_amount() -> float:
    """A cash/non-trade discount on the Grand Total comes after tax in ERPNext (rows and taxes are
    not reduced). ETA's extraDiscountAmount is exactly that, in EGP."""
    if not _has_document_discount() or not cash_discount(INVOICE_RAW_DATA):
        return 0.0
    base = INVOICE_RAW_DATA.get("base_discount_amount")
    if base is None:
        base = (INVOICE_RAW_DATA.get("discount_amount") or 0.0) * (INVOICE_RAW_DATA.get("conversion_rate") or 1)
    # abs(): ERPNext negates the document discount on a return
    # (sales_and_purchase_return.py: `doc.discount_amount = -1 * source.discount_amount`), and the
    # document total is `sum(line.total) - extraDiscountAmount`, so a raw negative ADDED the
    # discount. A credit note of 2280 with a 228 discount declared 2508 instead of 2052, and
    # _abs_values then hid the sign so the document still looked plausible. ETA credit notes carry
    # positive amounts, exactly as the lines already do.
    return abs(eta_round(base))


def _get_sales_and_net_totals(_item_data: Dict):

    item_base_amount = _item_data.get("base_amount")
    item_exchange_rate = INVOICE_RAW_DATA.get("conversion_rate") or _item_data.get("_exchange_rate") or 1
    item_net_amount = _item_data.get("net_amount")
    base_list_rate = _item_data.get("base_price_list_rate") or 0.0
    qty = _item_data.get("qty") or 0.0

    if _net_total_discount():
        # A document discount on the Net Total: base_amount is before it, ERPNext's own distribution of it
        # is in net_amount (base_net_amount in EGP). The lines carry it, so the document
        # totals stay the sum of the lines and extraDiscountAmount stays 0.
        base_net = _item_data.get("base_net_amount")
        _net_total = base_net if base_net is not None else item_net_amount * item_exchange_rate
    elif INVOICE_RAW_DATA.get("currency") == "EGP":
        _net_total = item_base_amount
    else:
        _net_total = item_net_amount * item_exchange_rate

    # salesTotal is the pre-discount total; collapse it to netTotal when the
    # discount is not shown so ETA receives salesTotal == netTotal (no discount).
    free = _free_row_list_rates(_item_data)
    if free:
        # list price x qty regardless of SHOW_DISCOUNT: net stays 0, so the discount is 100%
        _sales_total = free[0] * qty
    elif SHOW_DISCOUNT and base_list_rate:
        _sales_total = base_list_rate * qty
    else:
        _sales_total = _net_total

    return _sales_total, _net_total


def _get_item_unit_value(_item_data: Dict):
    """Get the item unit value."""
    # When the discount is not shown, ignore the price list rate so amountEGP
    # falls back to the net rate (the actual sale price, no discount declared).
    base_list_rate = (_item_data.get("base_price_list_rate") or 0.0) if SHOW_DISCOUNT else 0.0
    free = _free_row_list_rates(_item_data)
    free_rate = 0.0
    if free:
        base_list_rate, free_rate = free
    # review E-08: under a spread document discount salesTotal is base_net_amount, so the unit
    # value is base_net_amount / qty (5 decimals), never the cent-rounded net_rate
    spread_unit = None
    if not base_list_rate and _net_total_discount() and _item_data.get("qty"):
        base_net = _item_data.get("base_net_amount")
        if base_net is not None:
            spread_unit = round(abs(base_net / _item_data["qty"]), 5)

    if INVOICE_RAW_DATA.get("currency") == "EGP":
        return Value(
            currencySold="EGP",
            amountEGP=base_list_rate if base_list_rate else (spread_unit or _item_data.get("net_rate")),
        )

    else:
        currency_sold = INVOICE_RAW_DATA.get("currency")
        currency_exchange_rate = _exchange_rate = INVOICE_RAW_DATA.get("conversion_rate")
        list_rate = free_rate or ((_item_data.get("price_list_rate") or 0.0) if SHOW_DISCOUNT else 0.0)
        amount_egp = base_list_rate if base_list_rate else (
            spread_unit or _item_data.get("net_rate") * (_exchange_rate or 1)
        )
        amount_sold = list_rate if list_rate else _item_data.get("rate")

        return Value(
            currencySold=currency_sold,
            amountEGP=amount_egp,
            amountSold=amount_sold,
            currencyExchangeRate=currency_exchange_rate
        )

def _get_item_code_and_type(_item_data: Dict):
    # default item code and type
    _code = _item_data.get("eta_item_code") or frappe.get_value("ETA Settings", "ETA Settings", "eta_item_code")
    _type = _item_data.get("eta_code_type", "GS1")

    if _item_data.get("eta_inherit_brand"):
        _code = frappe.get_value("Brand", _item_data.get("brand"), "eta_item_code")
        _type = frappe.get_value("Brand", _item_data.get("brand"), "eta_code_type")
    elif _item_data.get("eta_inherit_item_group"):
        _code = frappe.get_value("Item Group", _item_data.get("item_group"), "eta_item_code")
        _type = frappe.get_value("Item Group", _item_data.get("item_group"), "eta_code_type")

    return _code, _type


def _get_item_data(_item_data: Dict):
    _item_doc = frappe.get_doc("Item", _item_data.get("item_code")).as_dict()
    _eta_item_code, _eta_item_type = _get_item_code_and_type(_item_doc)
    unit_type = frappe.get_value("UOM", _item_data.get("uom"), "eta_uom") or frappe.get_value(
        "ETA Settings", "ETA Settings", "eta_uom"
    )
    unit_value = _get_item_unit_value(_item_data)
    sales_total, net_total = _get_sales_and_net_totals(_item_data)
    # A credit note's rows are negative; ETA carries positive amounts (document type C), so the line
    # goes out exactly like the sale's. Compare the discount on positive values (it would never be > 0).
    sales_total, net_total = abs(sales_total), abs(net_total)
    discount_amt = eta_round(sales_total - net_total)
    shown = (SHOW_DISCOUNT or _item_data.get("is_free_item")) and discount_amt > 0
    line = apply_line_hooks(
        INVOICE_RAW_DATA,
        _item_data,
        {
            "unit_value": unit_value.amountEGP,
            "sales_total": sales_total,
            "net_total": net_total,
            "discount_rate": round(discount_amt / sales_total * 100, 5) if shown else 0.0,
            "discount_amount": discount_amt if shown else 0.0,
            "items_discount": 0.0,
            "vat_rate": _item_vat_rate(_item_data),
        },
    )
    if line["unit_value"] != unit_value.amountEGP:
        changes = {"amountEGP": line["unit_value"]}
        if unit_value.amountSold is not None and unit_value.currencyExchangeRate:
            # sold x rate must keep equalling EGP
            changes["amountSold"] = line["unit_value"] / unit_value.currencyExchangeRate
        unit_value = Value(**{**unit_value.dict(exclude_none=True), **changes})
    sales_total, net_total = line["sales_total"], line["net_total"]
    # taxes follow the final net total (a hook may have changed it)
    taxable_items = _get_item_taxable_items(_item_data, net_total)
    item_total = eta_round(_get_item_total(net_total, taxable_items) - line["items_discount"])
    if line["discount_amount"] > 0:
        item_discount = [Discount(rate=line["discount_rate"], amount=line["discount_amount"])]
    else:
        item_discount = None

    return {
        "description": _item_data.get("item_name"),
        "eta_item_type": _eta_item_type,
        "eta_item_code": _eta_item_code,
        "unit_type": unit_type,
        "quantity": _item_data.get("qty"),
        "internal_code": _item_data.get("item_code"),
        "unit_value": unit_value,
        "sales_total": sales_total,
        "net_total": net_total,
        "eta_taxable_items": taxable_items,
        "total": item_total,
        "discount": item_discount,
        "items_discount": line["items_discount"],
    }


def get_invoice_lines():
    invoice_lines = []
    for item in INVOICE_RAW_DATA.get("items"):
        item_data = _get_item_data(item)
        invoice_lines.append(
            InvoiceLine(
                description=item_data.get("description"),
                itemType=item_data.get("eta_item_type"),
                itemCode=item_data.get("eta_item_code"),
                internalCode=item_data.get("internal_code"),
                unitType=item_data.get("unit_type"),
                quantity=item_data.get("quantity"),
                salesTotal=item_data.get("sales_total"),
                netTotal=item_data.get("net_total"),
                total=item_data.get("total"),
                discount=item_data.get("discount"),
                unitValue=item_data.get("unit_value"),
                taxableItems=item_data.get("eta_taxable_items"),
                valueDifference=0.0,
                totalTaxableFees=0.0,
                itemsDiscount=item_data.get("items_discount"),
            )
        )
    return invoice_lines


def calculate_total_discount_amount(_invoice_lines):
    invoice_discounts_list = [line.discount for line in _invoice_lines]
    return sum([sum([d.amount for d in discount]) for discount in invoice_discounts_list if discount])


def calculate_total_items_discount_amount(_invoice_lines):
    """The sum of the lines' itemsDiscount (not the commercial discounts)."""
    return sum(line.itemsDiscount or 0.0 for line in _invoice_lines)


def get_net_total_amount(_invoice_lines):
    """(netAmount, legacy total). netAmount is the sum of the lines' netTotal, so a document
    discount carried by the lines can never make the totals disagree."""
    _net_amount = eta_round(sum(line.netTotal for line in _invoice_lines))
    if INVOICE_RAW_DATA.get("currency") == "EGP":
        _total_amount = INVOICE_RAW_DATA.get("base_grand_total")
    else:
        _total_amount = INVOICE_RAW_DATA.get("base_total")
    return _net_amount, _total_amount


def get_tax_totals(invoice_lines):
    """Calculate tax totals by summing line-level taxableItems amounts."""                                                            
    tax_sums = {}                                                      
    for line in invoice_lines:                                         
        for tax_item in line.taxableItems:                             
            tax_type = tax_item.taxType                                
            if tax_type not in tax_sums:                               
                tax_sums[tax_type] = 0.0                               
            tax_sums[tax_type] += tax_item.amount                      
                                                                        
    return [TaxTotals(taxType=tax_type, amount=eta_round(amount))      
            for tax_type, amount in tax_sums.items()] 


def get_signatures():
    return [
        Signature(
            signatureType="I",
            value=INVOICE_RAW_DATA.get("eta_signature") if INVOICE_RAW_DATA.get("eta_signature") else "ANY",
        )
    ]

def validate_mandatory_fields(cls, values):
    required_fields = [
        name for name, field in cls.model_fields.items() 
        if field.is_required()
    ]

    error_fields = []
    for field_name, value in values.items():

        if isinstance(value, str):
            value = value.strip()

        # 0 and 0.0 are values (a free item has a zero net total); only None,
        # blank strings and empty lists/dicts are missing.
        is_missing = value is None or (not value and not isinstance(value, (int, float)))
        if field_name in required_fields and is_missing:
            error_fields.append(f"Field '{field_name}' is required")

    if error_fields:
        error_fields = "<ul>" + "".join(f"<li>{error}</li>" for error in error_fields) + "</ul>"
        raise ValueError(error_fields)
    return values