"""Owner decision #14 (review E-07): every ETA action checks the user's permission on that invoice,
before any side effect (a write, a commit, a call to ETA). Real permissions: Guest has none."""

import frappe
import pytest

import erpnext_egypt_compliance.erpnext_eta.einvoice_schema as einvoice_schema
import erpnext_egypt_compliance.erpnext_eta.ereceipt_schema as ereceipt_schema
import erpnext_egypt_compliance.erpnext_eta.eta_signer as eta_signer
import erpnext_egypt_compliance.erpnext_eta.main as main


@pytest.fixture
def invoice():
    name = frappe.get_all("Sales Invoice", pluck="name", limit=1)
    if not name:
        pytest.skip("no Sales Invoice on this site")
    return name[0]


@pytest.fixture
def no_side_effects(monkeypatch):
    def fail(*args, **kwargs):
        raise AssertionError("a side effect ran before the permission check")

    for mod in (main, eta_signer):
        monkeypatch.setattr(mod, "get_invoice_asjson", fail)
        monkeypatch.setattr(mod, "get_company_eta_connector", fail)
    monkeypatch.setattr(ereceipt_schema, "set_global_raw_data", fail)
    monkeypatch.setattr(frappe, "set_value", fail)
    monkeypatch.setattr(frappe.db, "commit", fail)


@pytest.fixture
def guest():
    frappe.set_user("Guest")
    yield
    frappe.set_user("Administrator")


CALLS = [
    lambda n: main.download_eta_inv_json(n),
    lambda n: main.get_eta_pdf(n),
    lambda n: main.fetch_eta_status(n),
    lambda n: main.submit_eta_invoice(n),
    lambda n: main.cancel_eta_invoice(n, "reason"),
    lambda n: main.check_existing_eta_logs(n),
    lambda n: eta_signer.get_eta_invoice_for_signer(n),
    lambda n: eta_signer.set_invoice_signature(n, "c2ln"),
    lambda n: ereceipt_schema.download_ereceipt_json(n, "Sales Invoice"),
    lambda n: ereceipt_schema.submit_ereceipt(n, "any", "Sales Invoice"),
    lambda n: ereceipt_schema.fetch_ereceipt_status(n, doctype="Sales Invoice"),
]


@pytest.mark.parametrize("call", CALLS)
def test_a_user_without_access_is_refused_before_anything_runs(call, invoice, guest, no_side_effects):
    with pytest.raises(frappe.PermissionError):
        call(invoice)


def test_the_receipt_builder_is_not_an_rpc():
    assert ereceipt_schema.build_erceipt_json not in frappe.whitelisted


def test_set_invoice_signature_writes_only_to_an_invoice(invoice, no_side_effects):
    with pytest.raises(frappe.PermissionError):
        eta_signer.set_invoice_signature(invoice, "c2ln", doctype="User")


def test_a_permitted_user_gets_past_the_check(invoice, monkeypatch):
    """Administrator: the check passes and the builder runs (stubbed here)."""
    seen = []
    monkeypatch.setattr(main, "get_invoice_asjson", lambda name, *a, **k: seen.append(name) or "{}")
    monkeypatch.setattr(main, "download_eta_invoice_json", lambda name, content: None)
    main.download_eta_inv_json(invoice)
    assert seen == [invoice]


def test_the_batch_job_builds_without_a_session_check(invoice, monkeypatch):
    """The scheduler's paths call the builder directly: no permission check, no session user needed."""
    frappe.set_user("Guest")
    try:
        monkeypatch.setattr(einvoice_schema, "set_global_raw_data", lambda name: (_ for _ in ()).throw(RuntimeError("built")))
        with pytest.raises(RuntimeError, match="built"):
            main.autosubmit_eta_live_submission(invoice, None)
    finally:
        frappe.set_user("Administrator")
