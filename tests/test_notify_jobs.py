import frappe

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
