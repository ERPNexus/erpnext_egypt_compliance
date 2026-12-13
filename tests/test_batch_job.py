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
    monkeypatch.setattr(main, "_batch_candidates", lambda company, *a: seen.setdefault("company", company) and [])
    main.get_batch_invoices("Co A")
    assert seen["company"] == "Co A"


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


# --- review E2 / final review m3: the window and the delay are cut in the query, and one invoice
# that cannot be built never stops the batch ---------------------------------------------------


@pytest.fixture
def signed():
    """A real Sales Invoice made a signed, unsent one (rolled back by the test transaction)."""
    name = frappe.get_all("Sales Invoice", {"docstatus": 1}, pluck="name", limit=1)
    if not name:
        pytest.skip("no submitted Sales Invoice on this site")
    frappe.db.set_value(
        "Sales Invoice", name[0], {"eta_signature": "sig", "eta_status": "", "eta_submission_id": ""},
        update_modified=False,
    )
    return name[0], frappe.db.get_value("Sales Invoice", name[0], "company")


def _posted(name, hours_ago):
    from frappe.utils import add_to_date, now_datetime

    at = add_to_date(now_datetime(), hours=-hours_ago)
    frappe.db.set_value(
        "Sales Invoice", name, {"posting_date": at.date(), "posting_time": at.time()}, update_modified=False
    )


@pytest.mark.parametrize(
    "hours_ago,window,delay,listed",
    [
        (24 * 3, 168, 0, True),  # released days later, still inside ETA's 7 days
        (24 * 8, 168, 0, False),  # past the window: never takes a place in the batch
        (169, 168, 0, False),  # past it by the hour, on the window's first day
        (49, 48, 0, False),  # the connector's grace period is the window
        (1, 168, 2, False),  # younger than the connector's delay
        (3, 168, 2, True),
    ],
)
def test_the_batch_takes_only_invoices_inside_the_window(signed, hours_ago, window, delay, listed):
    name, company = signed
    _posted(name, hours_ago)
    assert (name in main._batch_candidates(company, window, delay)) is listed


def test_an_invoice_that_cannot_be_built_never_stops_the_batch(monkeypatch):
    connector = frappe._dict(submission_mode="Auto", eta_batch_size=2, delay_in_hours=0)
    monkeypatch.setattr(main, "get_company_eta_connector", lambda company, throw_if_no_connector=True: connector)
    monkeypatch.setattr(main, "_batch_candidates", lambda *a: ["BAD", "A", "B", "C"])
    logged, sent = _log_calls(monkeypatch), []

    def build(name, as_dict=False):
        if name == "BAD":
            raise ValueError("no ETA code")
        return {"n": name}

    monkeypatch.setattr(main, "get_invoice_asjson", build)
    monkeypatch.setattr(main, "submit_einvoice_background_logger", lambda docs, *a, **k: sent.extend(docs))
    main.get_batch_invoices("Co A")
    assert sent == [{"n": "A"}, {"n": "B"}]  # the batch size, from the invoices that build
    assert [k.get("reference_name") for _a, k in logged] == ["BAD"]
