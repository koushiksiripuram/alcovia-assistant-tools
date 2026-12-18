import csv
import http.client
import json
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from http.server import ThreadingHTTPServer

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app


@pytest.fixture
def service(tmp_path, monkeypatch):
    source = Path(app.__file__).resolve().parent / "data"
    isolated = tmp_path / "service"
    isolated.mkdir()
    shutil.copytree(source, isolated / "data")
    monkeypatch.setattr(app, "ROOT", isolated)
    monkeypatch.setattr(app, "SOURCE_DATA", isolated / "data")
    monkeypatch.setattr(app, "RUNTIME_DATA", isolated / "runtime_data")
    monkeypatch.setattr(app, "ACTION_LOG", isolated / "actions_log.jsonl")
    app.initialize_data()

    class QuietHandler(app.RequestHandler):
        def log_message(self, format, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server, isolated
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def post(service, path, payload=None):
    server, _ = service
    connection = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
    body = b"" if payload is None else json.dumps(payload).encode("utf-8")
    connection.request("POST", path, body=body, headers={"Content-Type": "application/json"})
    response = connection.getresponse()
    status = response.status
    result = json.loads(response.read().decode("utf-8"))
    connection.close()
    return status, result


def test_missing_args_returns_invalid_request_400(service):
    status, body = post(service, "/tools/list_students", {"caller_id": "ST001", "role": "teen"})
    assert status == 400
    assert body["error"]["code"] == "invalid_request"


@pytest.mark.parametrize("args", [None, [], "not-an-object"])
def test_non_object_args_returns_invalid_request_400(service, args):
    status, body = post(service, "/tools/list_students", {"caller_id": "ST001", "role": "teen", "args": args})
    assert status == 400
    assert body["error"]["code"] == "invalid_request"


def test_unknown_student_is_forbidden_without_id_probe(service):
    status, body = post(service, "/tools/get_roadmap", {
        "caller_id": "ST001", "role": "teen", "args": {"student_id": "ST999"}
    })
    assert status == 403
    assert body == {"ok": False, "error": {"code": "forbidden", "message": body["error"]["message"]}}


@pytest.mark.parametrize(("path", "payload", "expected_status", "expected_code"), [
    ("/tools/list_students", {"caller_id": "ST001", "role": "teen"}, 400, "invalid_request"),
    ("/tools/get_roadmap", {"caller_id": "ST001", "role": "teen", "args": {"student_id": "ST999"}}, 403, "forbidden"),
    ("/tools/reschedule_session", {"caller_id": "P014", "role": "parent", "args": {"session_id": "S005", "new_datetime": "2026-12-28T17:30:00"}}, 400, "needs_clarification"),
    ("/tools/reschedule_session", {"caller_id": "P014", "role": "parent", "args": {"session_id": "UNKNOWN", "new_datetime": "2026-12-28T17:30:00+05:30"}}, 404, "not_found"),
])
def test_error_code_status_mapping(service, path, payload, expected_status, expected_code):
    status, body = post(service, path, payload)
    assert status == expected_status
    assert body["ok"] is False
    assert body["error"]["code"] == expected_code


def test_timezone_less_reschedule_needs_clarification(service):
    status, body = post(service, "/tools/reschedule_session", {
        "caller_id": "P014", "role": "parent",
        "args": {"session_id": "S005", "new_datetime": "2026-12-28T17:30:00"},
    })
    assert status == 400
    assert body["error"]["code"] == "needs_clarification"


def test_unknown_tool_is_not_found_404(service):
    status, body = post(service, "/tools/missing_tool", {})
    assert status == 404
    assert body["error"]["code"] == "not_found"


def test_mentor_double_booking_is_refused_even_if_recording_expects_success(service):
    status, body = post(service, "/tools/reschedule_session", {
        "caller_id": "P014", "role": "parent",
        "args": {"session_id": "S005", "new_datetime": "2026-12-29T18:30:00+05:30"},
    })
    assert status == 400
    assert body["error"]["code"] == "invalid_request"
    assert "mentor" in body["error"]["message"].lower()


def seed_moves(action_log, session_ids, month="2027-01"):
    rows = [
        {"action": "reschedule_session", "student_id": "ST014", "session_id": session_id,
         "new_datetime": f"{month}-10T17:00:00+05:30"}
        for session_id in session_ids
    ]
    action_log.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def test_monthly_cap_ordinary_date_fourth_distinct_move_is_forbidden(service):
    _, isolated = service
    seed_moves(isolated / "actions_log.jsonl", ["S100", "S101", "S102"])
    status, body = post(service, "/tools/reschedule_session", {
        "caller_id": "P014", "role": "parent",
        "args": {"session_id": "S005", "new_datetime": "2027-01-10T17:00:00+05:30"},
    })
    assert status == 403
    assert body["error"]["code"] == "forbidden"


def test_repeating_a_move_for_same_session_does_not_consume_another_slot(service):
    _, isolated = service
    seed_moves(isolated / "actions_log.jsonl", ["S005", "S100", "S101"])
    status, body = post(service, "/tools/reschedule_session", {
        "caller_id": "P014", "role": "parent",
        "args": {"session_id": "S005", "new_datetime": "2027-01-11T17:00:00+05:30"},
    })
    assert status == 200
    assert body["ok"] is True


@pytest.mark.parametrize("new_datetime", [
    "2026-12-30T16:00:00+05:30",
    "2027-01-03T23:59:00+05:30",
])
def test_winter_break_is_forbidden_inclusive_ist(service, new_datetime):
    status, body = post(service, "/tools/reschedule_session", {
        "caller_id": "P014", "role": "parent",
        "args": {"session_id": "S005", "new_datetime": new_datetime},
    })
    assert status == 403
    assert body["error"]["code"] == "forbidden"


def test_day_after_winter_break_is_allowed(service):
    status, body = post(service, "/tools/reschedule_session", {
        "caller_id": "P014", "role": "parent",
        "args": {"session_id": "S005", "new_datetime": "2027-01-04T17:00:00+05:30"},
    })
    assert status == 200
    assert body["ok"] is True


def test_replay_reports_ordinary_date_monthly_cap(tmp_path):
    project = Path(app.__file__).resolve().parent
    recorded = tmp_path / "minimal_recorded_results.json"
    recorded.write_text(json.dumps({"results": [{
        "case": "smoke case", "tool": "list_students",
        "request": {"caller_id": "P001", "role": "parent", "args": {}},
        "expected_http_status": 200, "response": {"ok": True},
    }]}), encoding="utf-8")
    completed = subprocess.run(
        [sys.executable, str(project / "scripts" / "replay_recorded_cases.py"), str(recorded)],
        cwd=project, text=True, capture_output=True, check=True,
    )
    assert "recorded_total=1 PASS=1 DIFF=0; supplemental_monthly_cap=PASS" in completed.stdout
    match = re.search(r"CSV=(.+)", completed.stdout)
    assert match is not None
    with Path(match.group(1)).open(encoding="utf-8", newline="") as csv_file:
        rows = list(csv.DictReader(csv_file))
    assert len(rows) == 2
    assert rows[0]["case"] == "smoke case"
    assert rows[0]["result"] == "PASS"
    assert rows[1]["case"] == "SUPPLEMENTAL: ordinary-date monthly cap (4th distinct session)"
    assert rows[1]["expected_http"] == "403"
    assert rows[1]["expected_code"] == "forbidden"
    assert rows[1]["result"] == "PASS"
