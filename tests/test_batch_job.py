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
