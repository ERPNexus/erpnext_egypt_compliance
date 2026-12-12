import frappe
import pytest

from erpnext_egypt_compliance.erpnext_eta import main


def _log_calls(monkeypatch):
    calls = []
    monkeypatch.setattr(frappe, "log_error", lambda *a, **k: calls.append((a, k)) or frappe._dict())
    return calls


def test_batch_job_logs_nothing_for_company_without_connector(monkeypatch):
    calls = _log_calls(monkeypatch)
    monkeypatch.setattr(main, "get_company_eta_connector", lambda company, throw_if_no_connector=True: None)
    main.get_batch_invoices("Co A")
    assert calls == []


def test_batch_job_only_takes_the_connectors_company_invoices(monkeypatch):
    seen = {}
    connector = frappe._dict(submission_mode="Auto", eta_batch_size=5, delay_in_hours=0)
    monkeypatch.setattr(main, "get_company_eta_connector", lambda company, throw_if_no_connector=True: connector)

    def fake_get_all(doctype, **kw):
        seen.update(kw)
        return []

    monkeypatch.setattr(frappe, "get_all", fake_get_all)
    main.get_batch_invoices("Co A")
    assert ["company", "=", "Co A"] in seen["filters"]


def test_error_handler_logs_without_attribute_error(monkeypatch):
    calls = _log_calls(monkeypatch)

    def boom(company, throw_if_no_connector=True):
        raise ValueError("boom")

    monkeypatch.setattr(main, "get_company_eta_connector", boom)
    main.get_batch_invoices("Co A")
    assert len(calls) == 1
    assert calls[0][1]["title"] == "Auto Submission Error"


def test_outer_loop_logs_without_attribute_error(monkeypatch):
    calls = _log_calls(monkeypatch)
    monkeypatch.setattr(frappe, "get_all", lambda *a, **k: ["Co A"])

    def boom(company):
        raise ValueError("boom")

    monkeypatch.setattr(main, "get_batch_invoices", boom)
    main.autosubmit_eta_batch_process()
    assert len(calls) == 1
    assert calls[0][1]["title"] == "Auto Submission Error"


# --- review E2: a held invoice released on a later day is still batched, inside ETA's window ----


def _batch(monkeypatch, connector, docs, ages):
    seen, built = {}, []
    monkeypatch.setattr(main, "get_company_eta_connector", lambda company, throw_if_no_connector=True: connector)

    def fake_get_all(doctype, **kw):
        seen.update(kw)
        return docs

    monkeypatch.setattr(frappe, "get_all", fake_get_all)
    monkeypatch.setattr(main, "get_eta_inv_datetime_diff", lambda name: ages[name])
    monkeypatch.setattr(main, "get_invoice_asjson", lambda name, as_dict=False: built.append(name) or {"n": name})
    monkeypatch.setattr(main, "submit_einvoice_background_logger", lambda *a, **k: None)
    main.get_batch_invoices("Co A")
    return seen, built


def test_the_batch_takes_released_invoices_still_inside_the_window(monkeypatch):
    from frappe.utils import add_days, nowdate

    connector = frappe._dict(submission_mode="Auto", eta_batch_size=5, delay_in_hours=0)
    seen, built = _batch(monkeypatch, connector, ["OLD", "IN", "NEW"], {"OLD": 24 * 8, "IN": 24 * 3, "NEW": 1})
    assert ["posting_date", ">=", add_days(nowdate(), -main.ETA_ISSUANCE_DAYS)] in seen["filters"]
    assert not any(f[0] == "posting_date" and f[1] == "=" for f in seen["filters"])
    assert seen["order_by"] == "posting_date asc, posting_time asc"  # the oldest first, before it expires
    assert built == ["IN", "NEW"]


def test_the_connectors_grace_period_sets_the_window(monkeypatch):
    from frappe.utils import add_days, nowdate

    connector = frappe._dict(
        submission_mode="Auto", eta_batch_size=5, delay_in_hours=0, einvoice_submission_grace_period=48
    )
    seen, built = _batch(monkeypatch, connector, ["A", "B"], {"A": 50, "B": 47})
    assert ["posting_date", ">=", add_days(nowdate(), -2)] in seen["filters"]
    assert built == ["B"]
