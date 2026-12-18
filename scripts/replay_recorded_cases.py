"""Replay recorded API requests against an isolated local service instance."""

import argparse
import csv
from datetime import datetime
import http.client
import json
from http.server import ThreadingHTTPServer
from pathlib import Path
import shutil
import sys
import tempfile
import threading

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app


def response_code(body):
    if body.get("ok") is False:
        return body.get("error", {}).get("code", "")
    return ""


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("recorded_results", type=Path)
    args = parser.parse_args()
    project_root = Path(__file__).resolve().parents[1]
    recorded_path = args.recorded_results.resolve()
    cases = json.loads(recorded_path.read_text(encoding="utf-8"))["results"]
    reports = project_root / "test_reports"
    reports.mkdir(exist_ok=True)
    stamp = datetime.now().astimezone().strftime("%Y%m%d_%H%M%S_%f")[:-3]
    csv_path = reports / f"replay_{stamp}.csv"

    with tempfile.TemporaryDirectory(prefix="alcovia_replay_") as temp_name:
        isolated = Path(temp_name)
        shutil.copytree(project_root / "data", isolated / "data")
        app.ROOT = isolated
        app.SOURCE_DATA = isolated / "data"
        app.RUNTIME_DATA = isolated / "runtime_data"
        app.ACTION_LOG = isolated / "actions_log.jsonl"
        app.initialize_data()

        class QuietHandler(app.RequestHandler):
            def log_message(self, format, *handler_args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        port = server.server_address[1]
        rows = []
        try:
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            connection.request("POST", "/reset", body=b"")
            reset_response = connection.getresponse()
            reset_body = json.loads(reset_response.read().decode("utf-8"))
            connection.close()
            if reset_response.status != 200 or reset_body.get("ok") is not True:
                raise RuntimeError("Service reset failed before replay.")

            for case in cases:
                tool = case["tool"]
                payload = json.dumps(case["request"], ensure_ascii=False).encode("utf-8")
                connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                connection.request("POST", f"/tools/{tool}", body=payload,
                                   headers={"Content-Type": "application/json"})
                response = connection.getresponse()
                actual_http = response.status
                actual_body = json.loads(response.read().decode("utf-8"))
                connection.close()

                expected_body = case["response"]
                expected_http = case["expected_http_status"]
                expected_code = response_code(expected_body)
                actual_code = response_code(actual_body)
                same = (
                    actual_http == expected_http
                    and actual_body.get("ok") == expected_body.get("ok")
                    and actual_code == expected_code
                )
                rows.append({
                    "case": case["case"], "tool": tool,
                    "expected_http": expected_http, "actual_http": actual_http,
                    "expected_code": expected_code, "actual_code": actual_code,
                    "result": "PASS" if same else "DIFF",
                })

            # Keep the recorded corpus unchanged, then show the ordinary-date
            # monthly-cap policy as a clearly labeled supplemental replay case.
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            connection.request("POST", "/reset", body=b"")
            reset_response = connection.getresponse()
            reset_body = json.loads(reset_response.read().decode("utf-8"))
            connection.close()
            if reset_response.status != 200 or reset_body.get("ok") is not True:
                raise RuntimeError("Service reset failed before supplemental monthly-cap check.")

            prior_moves = [
                {"action": "reschedule_session", "student_id": "ST014", "session_id": session_id,
                 "new_datetime": "2027-01-10T17:00:00+05:30"}
                for session_id in ("S100", "S101", "S102")
            ]
            app.ACTION_LOG.write_text(
                "".join(json.dumps(action) + "\n" for action in prior_moves), encoding="utf-8"
            )
            cap_payload = json.dumps({
                "caller_id": "P014", "role": "parent",
                "args": {"session_id": "S005", "new_datetime": "2027-01-10T17:00:00+05:30"},
            }).encode("utf-8")
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            connection.request("POST", "/tools/reschedule_session", body=cap_payload,
                               headers={"Content-Type": "application/json"})
            cap_response = connection.getresponse()
            cap_http = cap_response.status
            cap_body = json.loads(cap_response.read().decode("utf-8"))
            connection.close()
            cap_expected_http, cap_expected_code = 403, "forbidden"
            cap_code = response_code(cap_body)
            cap_matches = (
                cap_http == cap_expected_http
                and cap_body.get("ok") is False
                and cap_code == cap_expected_code
            )
            rows.append({
                "case": "SUPPLEMENTAL: ordinary-date monthly cap (4th distinct session)",
                "tool": "reschedule_session",
                "expected_http": cap_expected_http, "actual_http": cap_http,
                "expected_code": cap_expected_code, "actual_code": cap_code,
                "result": "PASS" if cap_matches else "DIFF",
            })
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    with csv_path.open("w", newline="", encoding="utf-8") as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=[
            "case", "tool", "expected_http", "actual_http", "expected_code", "actual_code", "result"
        ])
        writer.writeheader()
        writer.writerows(rows)
    recorded_rows = rows[:-1]
    supplemental_row = rows[-1]
    passed = sum(row["result"] == "PASS" for row in recorded_rows)
    diffs = len(recorded_rows) - passed
    supplemental_status = supplemental_row["result"]
    print(f"Replay: recorded_total={len(recorded_rows)} PASS={passed} DIFF={diffs}; "
          f"supplemental_monthly_cap={supplemental_status}; CSV={csv_path}")
    if diffs:
        for row in recorded_rows:
            if row["result"] == "DIFF":
                print(f"DIFF: {row['case']}: expected HTTP/code {row['expected_http']}/{row['expected_code']}; "
                      f"actual {row['actual_http']}/{row['actual_code']}")
    if supplemental_status == "DIFF":
        print(f"DIFF: {supplemental_row['case']}: expected HTTP/code "
              f"{supplemental_row['expected_http']}/{supplemental_row['expected_code']}; "
              f"actual {supplemental_row['actual_http']}/{supplemental_row['actual_code']}")


if __name__ == "__main__":
    main()
