import collections
import functools
import hashlib
import json
import os
from datetime import datetime
from typing import Dict, List, Optional
from uuid import uuid4

import frappe
import frappe.utils
import pytz
from pydantic import BaseModel, Field, conint, validator

from frappe.utils import flt

from erpnext_egypt_compliance.erpnext_eta.line_hooks import (
    MissingListPrice,
    apply_line_hooks,
    free_row_list_price,
    item_list_rate,
)
from erpnext_egypt_compliance.erpnext_eta.utils import (
    GIFT_PRICE,
    HELD,
    PENDING,
    cash_discount,
    check_invoice_permission,
    clear_hold,
    eta_datetime_issued_format,
    hold,
    get_company_eta_connector,
)
from frappe import _
from erpnext_egypt_compliance.erpnext_eta.ereceipt_submitter import EReceiptSubmitter

POS_INVOICE_RAW_DATA = {}
COMPANY_DATA = {}


def convert_datetime_to_utc_with_z_suffix(date_time: datetime) -> str:
    return (
        pytz.timezone("Africa/Cairo")
        .localize(date_time, is_dst=None)
        .astimezone(pytz.utc)
        .strftime("%Y-%m-%dT%H:%M:%SZ")
    )


def serialize(document_structure):
    """
    Serialize a document structure to a normalized string.
    see https://sdk.preprod.invoicing.eta.gov.eg/document-serialization-approach/
    """
    if isinstance(document_structure, dict):
        
        serialized_string = ""

        for name, value in document_structure.items():
            if isinstance(value, list):
                list_key = name
                serialized_string += '"' + list_key.upper() + '"'
                for item in value:
                    serialized_string += '"' + name.upper() + '"'
                    serialized_string += serialize(item)

            else:
                serialized_string += '"' + name.upper() + '"'
                serialized_string += serialize(value)
        return serialized_string
    else:
         return '"' + str(document_structure) + '"'


class Beneficiary(BaseModel):
    amount: float = Field(default=0.0, description="Amount of the beneficiary.")
    rate: float = Field(default=0.0, description="Rate of the beneficiary.")


class Contractor(BaseModel):
    name: str = Field(default="", description="Contractor name.")
    amount: float = Field(default=0.0, description="Amount of the contractor.")
    rate: float = Field(default=0.0, description="Rate of the contractor.")


class SingleTaxTotal(BaseModel):
    taxType: str
    amount: float

    @validator("amount")
    def round_float_values(cls, value):
        return frappe.utils.flt(value, 5)


class SingleExtraReceiptDiscountData(BaseModel):
    amount: float
    description: str


@functools.cache
def _eta_sub_types() -> list:
    """The ETA sub type codes (non-group rows of fixtures/eta_tax_type.json)."""
    path = os.path.join(os.path.dirname(__file__), "..", "fixtures", "eta_tax_type.json")
    with open(path) as f:
        return [row["name"] for row in json.load(f) if not row.get("is_group")]


class SingleTaxableItems(BaseModel):
    taxType: str = Field(..., description="Tax type.")
    amount: float = Field(default=0.0)
    subType: str = Field(default="", description="Sub type.")
    rate: int = conint(ge=0, le=100)

    @validator("taxType")
    def validate_tax_types(cls, value, values):
        allowed_taxable_types = [
            "T1",
            "T2",
            "T3",
            "T4",
            "T5",
            "T6",
            "T7",
            "T8",
            "T9",
            "T10",
            "T11",
            "T12",
        ]
        if value not in allowed_taxable_types:
            raise ValueError(f"Invalid tax type. Allowed types are {allowed_taxable_types}")
        return value

    @validator("subType")
    def validate_sub_types(cls, value, values):
        allowed_sub_types = [
            "V001",
            "V002",
            "V003",
            "V004",
            "V005",
            "V006",
            "V007",
            "V008",
            "V009",
            "V010",
        ]
        # review E-05: a row's own ETA type is sent, so every sub type of ETA's tables is allowed
        allowed_sub_types += _eta_sub_types()
        if value not in allowed_sub_types:
            raise ValueError(f"Invalid sub type. Allowed types are {allowed_sub_types}")
        return value


class SingleItemDiscountData(BaseModel):
    amount: float = Field(default=0.0, description="Amount of the discount.")
    description: str = Field(default="", description="Description of the discount.")


class SingleCommercialDiscountData(BaseModel):
    amount: float = Field(default=0.0, description="Amount of the discount.")
    description: str = Field(default="", description="Description of the discount.")


class SingleItemData(BaseModel):
    internalCode: str = Field(..., description="Internal code of the item.")
    description: str = Field(..., description="Description of the item.")
    itemType: str = Field(..., description="Item type.")
    itemCode: str = Field(..., description="Item code.")
    unitType: str = Field(..., description="Unit type.")
    quantity: float = Field(..., description="Number of units of the defined unit type being sold.")
    unitPrice: float = Field(..., description="cost per quantity of the product.")
    netSale: float = Field(..., description="Total amount for the receipt line after applying discount.")
    taxableItems: Optional[List[SingleTaxableItems]] = Field(
        description="Structure representing the taxableItems information."
    )
    totalSale: float = Field(..., description="Total amount for the receipt line after applying discount.")
    total: float = Field(..., description="Total amount for the receipt line after applying discount.")
    # Receipt v1.2 Discount objects, sent only when there is a discount (dumped with exclude_none).
    # main-calculations rule 13: netSale = totalSale - sum(commercialDiscountData.amount);
    # rule 17: total = netSale + taxes - sum(itemDiscountData.amount) (after tax, outside the T1 base).
    commercialDiscountData: Optional[List[SingleCommercialDiscountData]] = None
    itemDiscountData: Optional[List[SingleItemDiscountData]] = None
    # valueDifference: Optional[float] = Field(
    #     default=0, description="Value difference when selling goods already taxed."
    # )
    @validator('quantity')
    def quantity_must_not_be_zero(cls, value):
        if value == 0:
            raise ValueError("quantity must be larger than 0")
        return value

    @validator('netSale', 'quantity', 'unitPrice', 'totalSale', 'total', pre=True, always=True)
    def round_float_values(cls, value):
        return frappe.utils.flt(value, 5)


class ReceiptBuyer(BaseModel):
    type: str = Field(
        default="P",
        description="Buyer Type Codes. B:business in Egypt, P:natural person, F:foreigner.",
    )
    id: str = Field(default="", description="Buyer ID.")
    name: str = Field(
        default="",
        description="Registration name of the company or name and surname of the person.",
    )
    mobileNumber: str = Field(default="", description="Mobile number.")
    paymentNumber: str = Field(default="", description="Payment number.")

    @validator("type")
    def validate_type(cls, value):
        allowed_types = ["B", "P", "F"]
        if value not in allowed_types:
            raise ValueError(f"Invalid type. Allowed types are {allowed_types}")
        return value

    @validator("id")
    def validate_id(cls, value, values):
        # TODO: P/F cases
        customer = POS_INVOICE_RAW_DATA.get("customer")
        customer_tax_id = frappe.db.get_value("Customer", customer, "tax_id") or ""

        if values.get("type") == "B":
            # Company Registration No. (RIN)
            if not customer_tax_id or len(str(customer_tax_id)) != 14:
                frappe.throw(
                _("Customer {0} must have a valid 14-digit Tax ID for business receipts.").format(customer),
                title=_("ETA Validation"),
            )
            return customer_tax_id
        
        # ETA's threshold is 150000 EGP of the receipt's totalAmount, which is declared in EGP
        grand_total_egp = flt(POS_INVOICE_RAW_DATA.get("base_grand_total")) or flt(
            POS_INVOICE_RAW_DATA.get("grand_total")
        ) * _conversion_rate()
        if values.get("type") == "P" and grand_total_egp >= 150000:
            if not customer_tax_id or len(str(customer_tax_id)) != 14:
                frappe.throw(
                    _("Customer {0} must have a valid Tax ID (14 digits) for e-receipts with grand total equal or above 150,000 EGP.").format(customer),
                    title=_("ETA Validation"),
                )
            return customer_tax_id

        return customer_tax_id or ""


    @validator("name")
    def get_default_name(cls, value, values):
        value = POS_INVOICE_RAW_DATA.get("customer_name") or "Walk-in Customer"
        return value


class BranchAddress(BaseModel):
    country: str = Field(default="EG", description="Country represented by ISO-3166-2 2 symbol code.")
    governate: str = Field(..., description="Governate.")
    regionCity: str = Field(..., description="Region and city information.")
    street: str = Field(..., description="Street information.")
    buildingNumber: str = Field(..., description=" Building information (number, name or both).")
    postalCode: str = Field(default="", description="Postal code.")
    floor: str = Field(default="", description="Floor information.")
    room: str = Field(default="", description="Room information.")
    landmark: str = Field(default="", description="Landmark information.")
    additionalInformation: str = Field(default="", description="Additional information.")


class ReceiptSeller(BaseModel):
    rin: str = Field(..., description="Registration number.")
    companyTradeName: str = Field(..., description="Registration name of the company.")
    branchCode: str = Field(..., description="Branch code as registered with tax authority")
    # TODO: deviceSerialNumber, syndicateLicenseNumber
    deviceSerialNumber: str = Field(default="", description="This is the POS serial number.")
    syndicateLicenseNumber: str = Field(default="", description="This is the syndicate license number.")
    activityCode: str = Field(..., description="Activity types define the allowed activities for the company.")
    branchAddress: BranchAddress = Field(..., description="Structure representing the branchAddress information.")


class ReceiptDocumentType(BaseModel):
    receiptType: str = Field(default="s", description="Receipt Type Codes. s: Sale Receipt")
    typeVersion: str = Field(default="1.2", description="SDK Version")


class ReceiptHeader(BaseModel):
    dateTimeIssued: datetime = Field(..., description="Date and time of the receipt issue")
    receiptNumber: str = Field(..., description="Receipt Number. Unique per branch within the same submission")
    uuid: str = Field(default_factory="", description="Unique ID for the receipt")
    previousUUID: str = Field(default="", description="When receipt type is return")
    referenceOldUUID: str = Field(
        default="",
        description="validation failure and requirement to change something.",
    )
    currency: str = Field(default="EGP", description="Currency Code")
    # exchangeRate: float = Field(default=1.0, description="Exchange rate of the currency to EGP")
    sOrderNameCode: Optional[str] = Field(
        default="",
        description="Reference to the sales order for informational purposes.",
    )
    orderdeliveryMode: str = Field(default="FC", description="Order Delivery Mode Codes.")
    grossWeight: float = Field(default=0.0, description="Total weight of the goods delivered. Unit: KG")
    netWeight: float = Field(default=0.0, description="Net weight of the goods delivered. . Unit: KG")

    @validator("dateTimeIssued", pre=True, always=True)
    def eta_datetime_format(cls, value):
        seconds = POS_INVOICE_RAW_DATA.get("posting_time").seconds
        return eta_datetime_issued_format(value, seconds)


    # @validator("exchangeRate")
    # def exchange_rate_required(cls, value, values):
    # 	# exchange rate is required if currency is not EGP.
    # 	return POS_INVOICE_RAW_DATA.get("conversion_rate") or value or 1.0

    @validator("orderdeliveryMode")
    def check_orderdelivery_mode(cls, value):
        allowed_values = ["FC", "TO", "TC"]
        # FC, default value
        if not value:
            value = "FC"
        if value not in allowed_values:
            raise ValueError(f"orderdeliveryMode must be one of {allowed_values}")
        return value

# @validator("uuid", pre=True, always=True)
def validate_and_generate_uuid(ereceipt):
    # Serialize and normalize the receipt object
    document_structure = {key: value for key, value in ereceipt.items() if key != "uuid"}
    serialized_text = serialize(document_structure)
    
    # Hash the normalized text using SHA256
    hash_value = hashlib.sha256(serialized_text.encode("utf-8")).digest()
    # Convert the hash value to a hexadecimal string of 64 characters
    uuid = hash_value.hex()

    return uuid

class Receipt(BaseModel):
    header: ReceiptHeader
    documentType: ReceiptDocumentType
    seller: ReceiptSeller
    buyer: ReceiptBuyer
    itemData: List[SingleItemData]
    totalSales: float
    totalCommercialDiscount: Optional[float] = None
    totalItemsDiscount: Optional[float] = None
    extraReceiptDiscountData: Optional[List[SingleExtraReceiptDiscountData]] = None
    netAmount: float
    # feesAmount: float
    totalAmount: float
    taxTotals: List[SingleTaxTotal]
    paymentMethod: str
    # adjustment: float
    contractor: Contractor
    beneficiary: Beneficiary


class SingleSignature(BaseModel):
    signatureType: str = Field(default="T", description="Signature Type Codes.")
    value: str = Field(default="ANY", description="Signature value.")


class ReceiptsResponse(BaseModel):
    receipts: List[Receipt]
    # signatures: List[SingleSignature]


class ItemWiseTaxDetails(BaseModel):
    """
    `__root__` is used to indicate that the model's structure is a simple dictionary with no additional named fields.
    """

    data : Dict[str, List[float]]


def build_erceipt_json(docname: str, doctype: str):
    """Entry point for creating the POS E-Receipt json. Not an RPC: the download and submit RPCs
    check the user's permission on the invoice, then build it."""

    # Set the global raw data: POS_INVOICE_RAW_DATA, COMPANY_DATA
    set_global_raw_data(docname, doctype)

    header: ReceiptHeader = get_pos_ereceipt_header()
    document_type: ReceiptDocumentType = ReceiptDocumentType()
    seller: ReceiptSeller = get_pos_receipt_seller()
    buyer: ReceiptBuyer = get_pos_receipt_buyer()
    item_data: List[SingleItemData] = get_pos_receipt_item_data()
    # TODO make payment method dynamic
    payment_method: str = "C"
    adjustment: float = 0.0
    contractor: Contractor = Contractor()
    beneficiary: Beneficiary = Beneficiary()

    # total_commercial_discount: float = get_pos_receipt_total_commercial_discount()
    # total_items_discount: float = get_pos_receipt_total_items_discount()
    # extra_receipt_discount_data: List[SingleExtraReceiptDiscountData] = get_extra_receipt_discount_data()
    # fees_amount: float = get_pos_receipt_fees_amount()
    
    receipts: List[Receipt] = []
    receipt = Receipt(
            header=header,
            documentType=document_type,
            seller=seller,
            buyer=buyer,
            itemData=item_data,
            **_receipt_totals(item_data),
            paymentMethod=payment_method,
            adjustment=adjustment,
            contractor=contractor,
            beneficiary=beneficiary,
        )
    
    seconds = POS_INVOICE_RAW_DATA.get("posting_time").seconds
    date_formated = eta_datetime_issued_format(POS_INVOICE_RAW_DATA.get("posting_date"), seconds)
    receipt.header.dateTimeIssued = date_formated
    uuid = validate_and_generate_uuid(receipt.model_dump(exclude_none=True))
    receipt.header.uuid = uuid
    receipts.append(receipt)
    # signatures: List[SingleSignature] = [SingleSignature()]
    receipts_response: ReceiptsResponse = ReceiptsResponse(receipts=receipts)

    receipts_response: str = receipts_response
    
    return receipts_response

@frappe.whitelist()
def download_ereceipt_json(docname, doctype):
    check_invoice_permission(docname, "read", doctype)
    if frappe.db.get_value(doctype, docname, "is_return"):
        frappe.throw(_("Return receipts are not sent to ETA yet"), title=_("Download e-Receipt Failed"))
    try:
        file_content = build_erceipt_json(docname, doctype)
        ereceipt_as_json = file_content.model_dump_json(exclude_none=True)
        return download_eta_ereceipt_json(docname, ereceipt_as_json)
    except ValueError as e:
        frappe.log_error(title="Download E-Receipt", message=e, reference_doctype="POS Invoice", reference_name=docname)
        frappe.throw(
                _(str(e)),
                title=_("Download e-Receipt Failed"),
            )
    
def download_eta_ereceipt_json(docname, file_content):
    frappe.local.response.filename = f"eReceipt-{docname}.json"
    frappe.local.response.filecontent = file_content
    frappe.local.response.type = "download"


@frappe.whitelist()
def submit_ereceipt(docname, pos_profile, doctype, raise_throw=True) -> None:
    """Submit the POS E-Receipt to the API."""
    check_invoice_permission(docname, "write", doctype)
    # Sales Invoice always has eta_status; POS Invoice has it from this app's fixture (final review M2)
    has_status = frappe.db.has_column(doctype, "eta_status")
    if frappe.db.get_value(doctype, docname, "is_return"):
        # owner decision #11: tracked as pending until return receipts (type r) exist
        if has_status:
            hold(frappe._dict(doctype=doctype, name=docname), PENDING, write=True)
        return
    fields = ["company", "customer", "customer_name"] + (["eta_status"] if has_status else [])
    doc = frappe._dict(frappe.db.get_value(doctype, docname, fields, as_dict=True) or {}, doctype=doctype, name=docname)
    try:
        ereceipt = build_erceipt_json(docname, doctype)
        if doc.get("eta_status") == HELD:  # its price came in another way: no longer held
            clear_hold(doctype, docname)
        connector = frappe.get_doc("ETA POS Connector", pos_profile)
        if connector:
            eta_submitter = EReceiptSubmitter(connector)
            processed_docs = eta_submitter.submit_ereceipt(ereceipt.model_dump(exclude_none=True), doctype)
    except MissingListPrice as e:
        # owner decision #10: the sale stands, only its e-receipt is held. The apps are told once, when
        # it first becomes held: a click or a bulk run on a held receipt alerts nobody again.
        if doc.get("eta_status") != HELD:
            hold(doc, HELD, e, write=has_status, reason=GIFT_PRICE)
        if raise_throw:
            frappe.msgprint(
                _("This e-receipt is on hold because the free item {0} has no list price. It can be sent once its price is added").format(
                    frappe.db.get_value("Item", e.item_code, "item_name") or e.item_code
                ),
                title=_("e-Receipt on hold"),
                indicator="orange",
            )
    except Exception as e:
        frappe.log_error(title="Submit E-Receipt", message=e, reference_doctype="POS Invoice", reference_name=docname)
        if raise_throw:
            frappe.throw(
                    _(e),
                    title=_("Submitting e-Receipt Failed"),)
        
@frappe.whitelist()      
def fetch_ereceipt_status(docname, raise_throw=True, doctype="POS Invoice"):
    check_invoice_permission(docname, "read", doctype)
    try:
        pos_profile = frappe.db.get_value(doctype, docname, "pos_profile")
        connector = frappe.get_doc("ETA POS Connector", pos_profile)
        if connector:
            result = connector.get_receipt_submission(docname)
            if raise_throw:
                frappe.msgprint(_(str(result)))
    except Exception as e:
        frappe.log_error(title="Fetch e-Receipt Status", message=e, reference_doctype="POS Invoice", reference_name=docname)
        if raise_throw:
            frappe.throw(
                    _(e),
                    title=_("Fetch e-Receipt Failed"),)


def _pos_total_qty():
    """Add _total_qty to the POS Invoice Item."""
    total = collections.defaultdict(int)
    for item in POS_INVOICE_RAW_DATA.get("items"):
        total[item.get("item_code")] += item.get("qty")
    POS_INVOICE_RAW_DATA["_total_qty"] = total


def set_global_raw_data(docname: str, doctype: str) -> None:
    """Get the raw POS data from the database."""
    global POS_INVOICE_RAW_DATA
    global COMPANY_DATA

    # Set the global POS data
    POS_INVOICE_RAW_DATA = frappe.get_doc(doctype, docname).as_dict()
    _pos_total_qty()

    # Set the global company data
    COMPANY_DATA = frappe.get_doc("Company", POS_INVOICE_RAW_DATA.get("company")).as_dict()


def get_pos_ereceipt_header() -> ReceiptHeader:
    """Get the POS E-Receipt header."""
    header = ReceiptHeader(
        dateTimeIssued=POS_INVOICE_RAW_DATA.get("posting_date"),
        receiptNumber=POS_INVOICE_RAW_DATA.get("name"),
        # Every amount is built in EGP (company currency, as the e-invoice's amountEGP), so the
        # receipt says EGP: a foreign currency would also need exchangeRate (main-calculations 37).
        currency="EGP",
        uuid=""
    )
    return header


def get_pos_receipt_seller() -> ReceiptSeller:
    """Get the POS E-Receipt Seller."""
    branch = frappe.get_doc("Branch", COMPANY_DATA.get("eta_default_branch")).as_dict()
    branch_address = frappe.get_doc("Address", branch.get("eta_branch_address")).as_dict()
    country_code = frappe.db.get_value("Country", branch_address.country, "code")
    device_serial = str(frappe.db.get_value("ETA POS Connector", POS_INVOICE_RAW_DATA.get("pos_profile"), "serial_number"))
    seller = ReceiptSeller(
        rin=COMPANY_DATA.get("eta_tax_id"),
        companyTradeName=COMPANY_DATA.get("eta_issuer_name"),
        branchCode=branch.get("eta_branch_id"),
        deviceSerialNumber=device_serial,
        # syndicateLicenseNumber=company.get("company"),
        activityCode=COMPANY_DATA.get("eta_default_activity_code"),
        branchAddress=BranchAddress(
            country=country_code,
            governate=branch_address.get("state"),
            regionCity=branch_address.get("city"),
            street=branch_address.get("address_line1"),
            buildingNumber=branch_address.get("building_number"),
            # postalCode=company.get("company"),
            # floor=company.get("company"),
            # room=company.get("company"),
            # landmark=company.get("company"),
            # additionalInformation=company.get("company"),
        ),
    )
    return seller


def get_pos_receipt_buyer() -> ReceiptBuyer:
    """Get the POS E-Receipt Buyer."""
    customer = frappe.get_doc("Customer", POS_INVOICE_RAW_DATA.get("customer")).as_dict()
        
    buyer = ReceiptBuyer(
        type=customer.get("eta_receiver_type"),
        id=customer.get("tax_id"),
        name=customer.get("customer_name") or "Walk-in Customer"
    )
    return buyer


def _calculate_item_total(_item: dict, _net_sale: float, _taxable_items: List[SingleTaxableItems]) -> float:
    """Get the item total."""
    calculation_parts = [_net_sale]
    calculation_parts.extend([tax.amount for tax in _taxable_items])
    _item_total = sum(calculation_parts)
    return _eta_round(_item_total)


def _get_tax_amount(item_tax_detail: float, net_rate: float, qty: float, _exchange_rate: float) -> float:
    # Returns carry negative quantities; ETA wants positive amounts (the e-invoice does the same via _abs_values).
    return _eta_round(abs(item_tax_detail * net_rate * qty * _exchange_rate))


def _get_taxable_items(_item: dict) -> List[SingleTaxableItems]:
    """Get the item tax data."""
    taxable_items = []
    if POS_INVOICE_RAW_DATA.get("taxes"):
        for tax in POS_INVOICE_RAW_DATA.get("taxes"):
            if tax.get("disable_eta"):
                continue
            item_wise_tax_detail_asjson = json.loads(tax.item_wise_tax_detail)
            items_tax_detail_list = ItemWiseTaxDetails(data=item_wise_tax_detail_asjson)

            item_tax_detail = items_tax_detail_list.data.get(_item.get("item_code"))
            if not item_tax_detail:
                continue
            amount = _get_tax_amount(
                (item_tax_detail[0] / 100),
                _item.get("net_rate"),
                _item.get("qty"),
                _item.get("_exchange_rate") or 1,
            )
            taxable_items.append(
                SingleTaxableItems(
                    taxType=tax.get("eta_tax_type") or "T1",
                    subType=tax.get("eta_tax_sub_type") or "V001",
                    amount=amount,
                    rate=item_tax_detail[0],
                )
            )

    return taxable_items


def _eta_round(_value: float, decimal: int = 2) -> float:
    """
    Round unit price to the specified number of decimal places, with a maximum of 5 decimal places.
    If the precision is not provided, it is fetched from the precision settings for "Sales Invoice Item net_rate".
    """
    if not decimal:
        decimal = frappe.get_precision("Sales Invoice Item", "net_rate") or 2

    precision = min(decimal, 5)  # Ensure decimal places is not more than 5
    return round(_value, precision)


def _conversion_rate() -> float:
    """Receipt currency -> EGP, the way the e-invoice reads INVOICE_RAW_DATA's conversion_rate."""
    return flt(POS_INVOICE_RAW_DATA.get("conversion_rate")) or 1


def _free_row_list_rate(_item: dict) -> float:
    """A free row's list price in EGP (company currency), or 0.0 for a paid row.

    A promotion gift must be declared at its LIST price with the whole value discounted, the
    way the e-invoice path already does it (einvoice_schema._free_row_list_rates). ERPNext
    zeroes a free row's net_rate, net_amount and price_list_rate, so a receipt built straight
    from the row declared unitPrice 0 -- goods given away worth nothing to the tax authority.
    A row that still carries a list price keeps it; otherwise it comes from Item Price, which is
    in the price list currency (plc_conversion_rate turns it into EGP, as on the e-invoice).
    With no price anywhere it raises MissingListPrice, as the e-invoice does: the document is
    held until the price is fixed (owner decision #10), never declared at 0."""
    if not _item.get("is_free_item"):
        return 0.0
    egp = flt(_item.get("base_price_list_rate"))
    if egp:
        return egp
    price = free_row_list_price(POS_INVOICE_RAW_DATA, _item, item_list_rate)
    return flt(price) * (flt(POS_INVOICE_RAW_DATA.get("plc_conversion_rate")) or 1)


def _taxes_on(_item: dict, net_egp: float, qty: float) -> List[SingleTaxableItems]:
    """The row's taxes on an EGP net total (_get_taxable_items works from net_rate x qty)."""
    return _get_taxable_items({**_item, "net_rate": net_egp / qty if qty else 0, "qty": qty, "_exchange_rate": 1})


def _line_amounts(_item: dict, unit_price: float, net_sale: float, items_discount: float, taxable_items) -> Dict:
    """One receipt line that adds up per ETA (sdk.invoicing.eta.gov.eg/main-calculations):
    rule 11 totalSale = quantity x unitPrice, rule 13 netSale = totalSale - commercial discounts,
    rule 17 total = netSale + taxes - item discounts. All EGP. The commercial discount is what is
    left between the two; under a cent it is unitPrice rounding (net 200 / 3), not a discount, so
    none is declared (and never below 0, rule 8). That gap stays inside ETA's +-0.5."""
    qty = abs(flt(_item.get("qty")))
    unit_price = flt(unit_price, 5)
    total_sale = flt(qty * unit_price, 5)
    net_sale = flt(net_sale, 5)
    commercial = flt(total_sale - net_sale, 5)
    if taxable_items:
        # withholding (T4) is taken off the line total, every other tax is added
        item_total = net_sale + sum(-t.amount if t.taxType == "T4" else t.amount for t in taxable_items)
    else:
        # No tax rows: the row's own rate if it has one, otherwise no tax.
        item_total = net_sale * (1 + (_item.get("tax_rate") or 0) / 100)
    return {
        "unit_price": unit_price,
        "total_sale": total_sale,
        "net_sale": net_sale,
        "commercial_discount": commercial if commercial >= 0.01 else 0.0,
        "items_discount": flt(items_discount, 5),
        "taxable_items": taxable_items,
        "item_total": _eta_round(item_total - flt(items_discount), 5),
    }


def _get_item_metrics(_item: dict) -> Dict:
    """The receipt line in EGP. unitPrice is the price BEFORE the line discount (the free row's
    list price), so the discount is declared, not folded into the price."""
    qty = abs(flt(_item.get("qty")))
    rate = _conversion_rate()
    net_sale = abs(flt(_item.get("net_amount"))) * rate
    # ERPNext's item discount_amount is per unit, in the receipt currency.
    # A free row has no net and no per-unit discount, so its whole list value is the discount.
    unit_price = _free_row_list_rate(_item) or (
        (net_sale / qty if qty else 0) + abs(flt(_item.get("discount_amount"))) * rate
    )

    item_unit_type = frappe.get_value("UOM", _item.get("uom"), "eta_uom") or frappe.get_value(
        "ETA Settings", "ETA Settings", "eta_uom"
    )
    item_code = (
        _item.get("eta_item_code")
        or frappe.get_value("Item", _item.get("item_code"), "eta_item_code")
        or _item.get("item_code")
    )
    return {
        **_line_amounts(_item, unit_price, net_sale, 0, _taxes_on(_item, net_sale, qty)),
        "item_unit_type": item_unit_type,
        "item_code": item_code,
    }


def _apply_receipt_line_hooks(_item: dict, metrics: Dict) -> Dict:
    """Let an app restate one receipt line through the `eta_invoice_line` hook, as the e-invoice
    does (line_hooks.apply_line_hooks). Without it a promotion app's choices (the D11
    items_discount / absorb_vat options) never reached a POS receipt.

    The hook sees this line in EGP (unit_value, sales_total, net_total, discount, vat_rate) and
    answers in EGP. When it changes nothing the metrics come back untouched. When it does, the
    taxes follow the new net total; its itemsDiscount (D11 option 2) is the receipt's
    itemDiscountData, after tax, and the commercial discount is whatever sales - net leaves."""
    if not frappe.get_hooks("eta_invoice_line"):
        return metrics
    sales, net = metrics["total_sale"], metrics["net_sale"]
    discount = metrics["commercial_discount"]
    line = {
        "unit_value": metrics["unit_price"],
        "sales_total": sales,
        "net_total": net,
        "discount_rate": round(discount / sales * 100, 5) if sales and discount > 0 else 0.0,
        "discount_amount": discount,
        "items_discount": 0.0,
    }
    t1 = next((t.rate for t in metrics["taxable_items"] if t.taxType == "T1"), None)
    vat_rate = flt(t1 if t1 is not None else _item.get("tax_rate"))
    out = apply_line_hooks(POS_INVOICE_RAW_DATA, _item, {**line, "vat_rate": vat_rate})
    if all(out[k] == v for k, v in line.items()):
        return metrics

    net = abs(flt(out["net_total"]))
    qty = abs(flt(_item.get("qty")))
    amounts = _line_amounts(_item, flt(out["unit_value"]), net, abs(flt(out["items_discount"])), _taxes_on(_item, net, qty))
    return {**metrics, **amounts}


def _discount(model, amount: float, description: str):
    return [model(amount=amount, description=description)] if amount > 0 else None


def get_pos_receipt_item_data() -> List[SingleItemData]:
    """Get the POS E-Receipt ItemData."""
    item_data = []
    for item in POS_INVOICE_RAW_DATA.get("items"):
        item_metrics = _apply_receipt_line_hooks(item, _get_item_metrics(item))
        item_data.append(
            SingleItemData(
                internalCode=item.get("item_code"),
                description=item.get("item_name"),
                itemType=item.get("eta_code_type", "EGS"),
                quantity=abs(item.get("qty") or 0),
                itemCode=item_metrics.get("item_code"),
                unitType=item_metrics.get("item_unit_type"),
                unitPrice=item_metrics.get("unit_price"),
                netSale=item_metrics.get("net_sale"),
                totalSale=item_metrics.get("total_sale"),
                taxableItems=item_metrics.get("taxable_items"),
                total=item_metrics.get("item_total"),
                commercialDiscountData=_discount(
                    SingleCommercialDiscountData, item_metrics["commercial_discount"], "Discount"
                ),
                itemDiscountData=_discount(SingleItemDiscountData, item_metrics["items_discount"], "Items discount"),
            )
        )
    return item_data


def _receipt_totals(item_data: List[SingleItemData]) -> Dict:
    """The receipt totals, each the sum of its line field (main-calculations rules 23-27, 29).
    The two discount totals are optional and left out when 0, like the line fields."""
    s = lambda values: flt(sum(values), 5)  # noqa: E731
    totals = {
        "totalSales": s(i.totalSale for i in item_data),
        "netAmount": s(i.netSale for i in item_data),
        "totalAmount": s(i.total for i in item_data),
        "taxTotals": get_pos_receipt_tax_totals([t for i in item_data for t in i.taxableItems or []]),
    }
    commercial = s(d.amount for i in item_data for d in i.commercialDiscountData or [])
    items = s(d.amount for i in item_data for d in i.itemDiscountData or [])
    if commercial:
        totals["totalCommercialDiscount"] = commercial
    if cash_discount(POS_INVOICE_RAW_DATA):
        # review E-04: ERPNext kept rows and VAT whole; the discount comes off the total once
        extra = abs(flt(POS_INVOICE_RAW_DATA.get("base_discount_amount")
                        or flt(POS_INVOICE_RAW_DATA.get("discount_amount")) * _conversion_rate()))
        if extra:
            totals["extraReceiptDiscountData"] = [SingleExtraReceiptDiscountData(amount=extra, description="Discount")]
            totals["totalAmount"] = flt(totals["totalAmount"] - extra, 5)
    if items:
        totals["totalItemsDiscount"] = items
    return totals

def get_pos_receipt_tax_totals(taxableItems):
    total = collections.defaultdict(int)
    for item in taxableItems:
        total[item.taxType] += frappe.utils.flt(item.amount, 5)

    tax_totals = []
    for tax_type, amount in total.items():
        tax_totals.append(SingleTaxTotal(
            taxType=tax_type,
            amount=amount
        )) 
    return tax_totals