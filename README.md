# Alcovia Assistant Tool Service

This Python service exposes the assistant tools and a request dashboard. Run `python app.py`, then open <http://127.0.0.1:8000>. Runtime changes are stored in `runtime_data/`; `POST /reset` restores them from `data/` and clears `actions_log.jsonl`.

## HTTP and scheduling rules

Error responses keep the shape `{"ok": false, "error": {"code": "...", "message": "..."}}`. Status mapping: `forbidden` is 403, `invalid_request` is 400, `needs_clarification` is 400, and `not_found` is 404. Unknown tool names return 404; successful requests return 200. Unknown or unauthorized student IDs always return `forbidden`, so student IDs cannot be probed. Missing or non-object `args` returns `invalid_request`.

Rescheduling without a timezone returns `needs_clarification`. A clash with the student's own session or a mentor's booking is refused as `invalid_request` (400). A student may move up to three distinct sessions per calendar month; a fourth distinct move is refused as `forbidden` (403), while moving the same session again is allowed. Rescheduling into winter break (30 December through 3 January inclusive, IST) is refused as `forbidden` (403).

## Verification

Install development dependencies with `pip install -r requirements.txt -r requirements-dev.txt`; run tests with `pytest -v --tb=short`. Replay the recorded cases with `python scripts/replay_recorded_cases.py api_test_results.json`. The timestamped replay CSV contains all recorded cases plus an explicitly labeled ordinary-date monthly-cap check, so reviewers can see both winter-break handling and the cap behavior.

The current recorded replay has four intentional differences:

- `reschedule requires timezone`: recorded `invalid_request`; actual `needs_clarification`, because a missing timezone needs clarification.
- `reschedule time conflict`: recorded `conflict`; actual `invalid_request`, the specified code for a session clash.
- `reschedule second monthly change`: recorded success; actual refusal as `invalid_request`, because the mentor is already booked.
- `reschedule monthly limit`: recorded `invalid_request`; actual `forbidden`, because the requested 30 December time falls during winter break.

The recorded monthly-limit case exercises winter break before it can reach the cap check. The supplemental replay row and `test_monthly_cap_ordinary_date_fourth_distinct_move_is_forbidden` test the fourth distinct move on 10 January, outside winter break. The mentor-booking refusal is intentional: preventing a double booking protects families even though the recorded case expects success.
