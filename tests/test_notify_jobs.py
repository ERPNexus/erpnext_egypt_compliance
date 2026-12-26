import frappe
import pytest

from erpnext_egypt_compliance.erpnext_eta import utils


def _no_connector_setup(monkeypatch):
    logs = []
    monkeypatch.setattr(frappe, "log_error", lambda *a, **k: logs.append(a))
    monkeypatch.setattr(frappe, "get_all", lambda *a, **k: ["Co A"])
    monkeypatch.setattr(frappe.db, "commit", lambda *a, **k: None)
    seen = []

    def connector(company, throw_if_no_connector=True):
        seen.append(throw_if_no_connector)
        if throw_if_no_connector:
            frappe.throw("No Default Connector Set.")

    monkeypatch.setattr(utils, "get_company_eta_connector", connector)
    return logs, seen


def test_unsigned_notify_logs_nothing_without_connector(monkeypatch):
    logs, seen = _no_connector_setup(monkeypatch)
    utils.check_unsigned_invoices_and_notify()
    assert logs == [] and seen == [False]


def test_not_submitted_notify_logs_nothing_without_connector(monkeypatch):
    logs, seen = _no_connector_setup(monkeypatch)
    utils.check_not_submitted_invoices_and_notify()
    assert logs == [] and seen == [False]


def test_autofetch_status_skips_company_without_connector(monkeypatch):
    logs, seen = _no_connector_setup(monkeypatch)
    utils.autofetch_eta_status("Co A")
    assert logs == [] and seen == [False]


def test_autofetch_status_only_takes_the_connectors_company_invoices(monkeypatch):
    seen = {}
    monkeypatch.setattr(utils, "get_company_eta_connector", lambda company, throw_if_no_connector=True: frappe._dict(name="c"))
    monkeypatch.setattr(frappe.db, "commit", lambda *a, **k: None)

    def fake_get_all(doctype, filters=None, **kw):
        seen["filters"] = filters
        return []

    monkeypatch.setattr(frappe, "get_all", fake_get_all)
    utils.autofetch_eta_status("Co A")
    assert ["company", "=", "Co A"] in seen["filters"]


@pytest.mark.parametrize(
    "check, flag",
    [
        ("check_unsigned_invoices_and_notify", "notify_unsigned_invoices_every_hour"),
        ("check_not_submitted_invoices_and_notify", "notify_not_submitted_every_hour"),
    ],
)
def test_the_mails_leave_out_opening_balances(monkeypatch, check, flag):
    seen = {}
    connector = frappe._dict(submission_mode="Manual", **{flag: 1})
    monkeypatch.setattr(utils, "get_company_eta_connector", lambda *a, **k: connector)

    def fake_get_all(doctype, filters=None, **kw):
        if doctype == "Company":
            return ["Co A"]
        seen["filters"] = filters
        return []

    monkeypatch.setattr(frappe, "get_all", fake_get_all)
    getattr(utils, check)()
    assert ["is_opening", "!=", "Yes"] in seen["filters"]


def test_the_signer_is_not_given_opening_balances(monkeypatch):
    from erpnext_egypt_compliance.erpnext_eta import eta_signer

    seen = {}
    monkeypatch.setattr(frappe, "has_permission", lambda *a, **k: True)
    monkeypatch.setattr(
        eta_signer, "get_company_eta_connector", lambda *a, **k: frappe._dict(signature_start_date="2026-01-01")
    )
    monkeypatch.setattr(frappe, "get_list", lambda doctype, filters=None, **k: seen.update(filters=filters))
    eta_signer.get_invoice_names_to_sign("Co A")
    assert ["is_opening", "!=", "Yes"] in seen["filters"]
