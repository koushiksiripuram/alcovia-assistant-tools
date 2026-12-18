"""Small HTTP API for the Alcovia take-home assignment."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import shutil
from zoneinfo import ZoneInfo


ROOT = Path(__file__).resolve().parent
SOURCE_DATA = ROOT / "data"          # Keep the supplied files as the reset source.
RUNTIME_DATA = ROOT / "runtime_data" # Future tools read and update this copy.
ACTION_LOG = ROOT / "actions_log.jsonl"
ERROR_HTTP_STATUSES = {
    "forbidden": 403,
    "invalid_request": 400,
    "needs_clarification": 400,
    "not_found": 404,
}
IST = ZoneInfo("Asia/Kolkata")


# These descriptions and schemas are shown to the model through GET /tools.
# `required` lists only arguments that callers must provide; optional filters
# are intentionally left out of those lists.
TOOLS = [
    {
        "name": "list_students",
        "description": "List the students this caller is allowed to act for. Optionally filter by student name.",
        "parameters": {
            "type": "object",
            "properties": {"name": {"type": "string", "description": "Optional name or partial name to filter students."}},
            "additionalProperties": False,
        },
    },
    {
        "name": "get_roadmap",
        "description": "Get the goals and milestones for a student the caller is allowed to access.",
        "parameters": {
            "type": "object",
            "properties": {"student_id": {"type": "string", "description": "The student's ID."}},
            "required": ["student_id"], "additionalProperties": False,
        },
    },
    {
        "name": "list_sessions",
        "description": "List a student's sessions. Optionally select upcoming or past sessions; session details are limited to information appropriate for the caller.",
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": {"type": "string", "description": "The student's ID."},
                "status": {"type": "string", "enum": ["upcoming", "past"], "description": "Optional time-based filter."},
            },
            "required": ["student_id"], "additionalProperties": False,
        },
    },
    {
        "name": "get_progress",
        "description": "Get a student's progress entries, optionally within an inclusive date range.",
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": {"type": "string", "description": "The student's ID."},
                "from": {"type": "string", "format": "date", "description": "Optional inclusive start date (YYYY-MM-DD)."},
                "to": {"type": "string", "format": "date", "description": "Optional inclusive end date (YYYY-MM-DD)."},
            },
            "required": ["student_id"], "additionalProperties": False,
        },
    },
    {
        "name": "search_faqs",
        "description": "Search the program FAQs for entries relevant to the caller's question.",
        "parameters": {
            "type": "object",
            "properties": {"query": {"type": "string", "description": "The question or terms to search for."}},
            "required": ["query"], "additionalProperties": False,
        },
    },
    {
        "name": "reschedule_session",
        "description": "Move a session to a new date and time when the caller is authorized and the requested change is allowed.",
        "parameters": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string", "description": "The session to move."},
                "new_datetime": {"type": "string", "format": "date-time", "description": "The requested start time, including its timezone offset."},
            },
            "required": ["session_id", "new_datetime"], "additionalProperties": False,
        },
    },
    {
        "name": "escalate_to_coach",
        "description": "Create a task for the student's assigned coach. This records a task; it does not send a message.",
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": {"type": "string", "description": "The student's ID."},
                "reason": {"type": "string", "description": "A concise reason for the escalation."},
                "summary": {"type": "string", "description": "A brief summary of the issue for the coach."},
            },
            "required": ["student_id", "reason", "summary"], "additionalProperties": False,
        },
    },
    {
        "name": "log_feedback",
        "description": "Record feedback or a complaint associated with a student. This does not send a message.",
        "parameters": {
            "type": "object",
            "properties": {
                "student_id": {"type": "string", "description": "The student's ID."},
                "text": {"type": "string", "description": "The feedback or complaint to record."},
            },
            "required": ["student_id", "text"], "additionalProperties": False,
        },
    },
]


def reset_data():
    """Restore runtime JSON files from data/ and empty the action log."""
    RUNTIME_DATA.mkdir(exist_ok=True)
    for runtime_file in RUNTIME_DATA.glob("*.json"):
        runtime_file.unlink()
    for source_file in SOURCE_DATA.glob("*.json"):
        shutil.copy2(source_file, RUNTIME_DATA / source_file.name)
    ACTION_LOG.write_text("", encoding="utf-8")


def initialize_data():
    """Create working data on first run without erasing existing action history."""
    if not RUNTIME_DATA.exists():
        reset_data()
    else:
        ACTION_LOG.touch(exist_ok=True)


def read_runtime_json(filename):
    """Read one dataset file from the mutable working copy."""
    with (RUNTIME_DATA / filename).open("r", encoding="utf-8") as data_file:
        return json.load(data_file)


class RequestHandler(BaseHTTPRequestHandler):
    def send_json(self, status_code, body):
        encoded = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def read_json_body(self):
        """Parse the request body and reject malformed or non-object JSON."""
        try:
            body_length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(body_length))
        except (ValueError, UnicodeDecodeError):
            return None
        return body if isinstance(body, dict) else None

    def send_tool_error(self, code, message):
        status_code = ERROR_HTTP_STATUSES[code]
        self.send_json(status_code, {"ok": False, "error": {"code": code, "message": message}})

    def list_students(self, request):
        """Return only students linked to the authenticated caller."""
        if request is None:
            self.send_tool_error("invalid_request", "Request body must be a JSON object.")
            return

        caller_id = request.get("caller_id")
        role = request.get("role")
        args = request.get("args")
        if (not isinstance(caller_id, str) or not caller_id.strip()
                or not isinstance(role, str) or role not in {"teen", "parent", "coach"}
                or not isinstance(args, dict)):
            self.send_tool_error("invalid_request", "Provide caller_id, a supported role, and an args object.")
            return

        if set(args) - {"name"}:
            self.send_tool_error("invalid_request", "The only supported argument is name.")
            return
        name_filter = args.get("name")
        if "name" in args and not isinstance(name_filter, str):
            self.send_tool_error("invalid_request", "The optional name argument must be a string.")
            return

        students = read_runtime_json("students.json")
        allowed_ids = set()

        if role == "teen":
            # A teen may only look up the student record whose ID authenticated them.
            if any(student.get("student_id") == caller_id for student in students):
                allowed_ids.add(caller_id)
            else:
                self.send_tool_error("forbidden", "Caller identity is not authorized for this role.")
                return
        elif role == "parent":
            parents = read_runtime_json("parents.json")
            parent = next((item for item in parents if item.get("parent_id") == caller_id), None)
            if parent is None:
                self.send_tool_error("forbidden", "Caller identity is not authorized for this role.")
                return
            # Require both copies of the relationship to agree before exposing a child.
            linked_ids = set(parent.get("student_ids", []))
            allowed_ids = {
                student.get("student_id") for student in students
                if student.get("student_id") in linked_ids
                and caller_id in student.get("parent_ids", [])
            }
        else:  # role == "coach"
            coaches = read_runtime_json("coaches.json")
            coach = next((item for item in coaches if item.get("coach_id") == caller_id), None)
            if coach is None:
                self.send_tool_error("forbidden", "Caller identity is not authorized for this role.")
                return
            # Check the coach assignment from both the coach and student records.
            assigned_ids = set(coach.get("student_ids", []))
            allowed_ids = {
                student.get("student_id") for student in students
                if student.get("student_id") in assigned_ids
                and student.get("coach_id") == caller_id
            }

        normalized_filter = name_filter.strip().casefold() if name_filter is not None else None
        visible_students = []
        for student in students:
            if student.get("student_id") not in allowed_ids:
                continue
            if normalized_filter and normalized_filter not in student.get("name", "").strip().casefold():
                continue
            # Whitelist fields: never include phone numbers or relationship metadata.
            visible_students.append({
                "student_id": student.get("student_id"),
                "name": student.get("name"),
                "grade": student.get("grade"),
                "coach_id": student.get("coach_id"),
                "status": student.get("status"),
            })

        self.send_json(200, {"ok": True, "data": {"students": visible_students}})

    def get_roadmap(self, request):
        """Return a roadmap only when the caller is linked to its student."""
        if request is None:
            self.send_tool_error("invalid_request", "Request body must be a JSON object.")
            return

        caller_id = request.get("caller_id")
        role = request.get("role")
        args = request.get("args")
        if (not isinstance(caller_id, str) or not caller_id.strip()
                or not isinstance(role, str) or role not in {"teen", "parent", "coach"}
                or not isinstance(args, dict)):
            self.send_tool_error("invalid_request", "Provide caller_id, a supported role, and an args object.")
            return
        if set(args) != {"student_id"} or not isinstance(args.get("student_id"), str) or not args["student_id"].strip():
            self.send_tool_error("invalid_request", "Provide a student_id string in args.")
            return

        student_id = args["student_id"]
        students = read_runtime_json("students.json")
        student = next((item for item in students if item.get("student_id") == student_id), None)

        if role == "teen":
            authorized = student_id == caller_id and any(item.get("student_id") == caller_id for item in students)
        elif role == "parent":
            parents = read_runtime_json("parents.json")
            parent = next((item for item in parents if item.get("parent_id") == caller_id), None)
            authorized = (
                parent is not None and student is not None
                and student_id in parent.get("student_ids", [])
                and caller_id in student.get("parent_ids", [])
            )
        else:
            coaches = read_runtime_json("coaches.json")
            coach = next((item for item in coaches if item.get("coach_id") == caller_id), None)
            authorized = (
                coach is not None and student is not None
                and student_id in coach.get("student_ids", [])
                and student.get("coach_id") == caller_id
            )

        if not authorized:
            self.send_tool_error("forbidden", "Caller is not authorized to access this student's roadmap.")
            return

        roadmaps = read_runtime_json("roadmaps.json")
        roadmap = next((item for item in roadmaps if item.get("student_id") == student_id), None)
        if roadmap is None:
            self.send_json(404, {"ok": False, "error": {"code": "not_found", "message": "Roadmap not found."}})
            return
        self.send_json(200, {"ok": True, "data": roadmap})

    def parse_tool_request(self, request, required, optional=()):
        """Validate the shared caller/role/args envelope and tool arguments."""
        if request is None:
            self.send_tool_error("invalid_request", "Request body must be a JSON object.")
            return None
        caller_id = request.get("caller_id")
        role = request.get("role")
        args = request.get("args")
        if (not isinstance(caller_id, str) or not caller_id.strip()
                or not isinstance(role, str) or role not in {"teen", "parent", "coach"}
                or not isinstance(args, dict)):
            self.send_tool_error("invalid_request", "Provide caller_id, a supported role, and an args object.")
            return None
        allowed = set(required) | set(optional)
        if set(args) - allowed or set(required) - set(args):
            self.send_tool_error("invalid_request", "Provide only the supported arguments for this tool.")
            return None
        return caller_id, role, args

    def authorized_student(self, caller_id, role, student_id):
        """Return a student only when caller identity and relationship both agree."""
        students = read_runtime_json("students.json")
        student = next((item for item in students if item.get("student_id") == student_id), None)
        if student is None:
            return None
        if role == "teen":
            return student if caller_id == student_id else None
        if role == "parent":
            parents = read_runtime_json("parents.json")
            parent = next((item for item in parents if item.get("parent_id") == caller_id), None)
            if parent and student_id in parent.get("student_ids", []) and caller_id in student.get("parent_ids", []):
                return student
            return None
        coaches = read_runtime_json("coaches.json")
        coach = next((item for item in coaches if item.get("coach_id") == caller_id), None)
        if coach and student_id in coach.get("student_ids", []) and student.get("coach_id") == caller_id:
            return student
        return None

    def valid_caller(self, caller_id, role):
        if role == "teen":
            return any(item.get("student_id") == caller_id for item in read_runtime_json("students.json"))
        if role == "parent":
            return any(item.get("parent_id") == caller_id for item in read_runtime_json("parents.json"))
        return any(item.get("coach_id") == caller_id for item in read_runtime_json("coaches.json"))

    def current_time(self):
        meta = json.loads((SOURCE_DATA / "meta.json").read_text(encoding="utf-8"))
        return datetime.fromisoformat(meta["now"].replace("Z", "+00:00"))

    def append_action(self, action):
        with ACTION_LOG.open("a", encoding="utf-8") as log_file:
            log_file.write(json.dumps(action, ensure_ascii=False) + "\n")

    def list_sessions(self, request):
        parsed = self.parse_tool_request(request, {"student_id"}, {"status"})
        if parsed is None:
            return
        caller_id, role, args = parsed
        student_id = args["student_id"]
        if not isinstance(student_id, str) or not student_id.strip():
            self.send_tool_error("invalid_request", "student_id must be a non-empty string.")
            return
        status_filter = args.get("status")
        if status_filter is not None and (not isinstance(status_filter, str) or status_filter not in {"upcoming", "past"}):
            self.send_tool_error("invalid_request", "status must be upcoming or past.")
            return
        if self.authorized_student(caller_id, role, student_id) is None:
            self.send_tool_error("forbidden", "Caller is not authorized to access this student's sessions.")
            return

        now = self.current_time()
        rows = []
        for session in read_runtime_json("sessions.json"):
            if session.get("student_id") != student_id:
                continue
            start = datetime.fromisoformat(session["start"].replace("Z", "+00:00"))
            is_upcoming = start > now
            if status_filter == "upcoming" and not is_upcoming:
                continue
            if status_filter == "past" and is_upcoming:
                continue
            rows.append({
                "session_id": session.get("session_id"),
                "student_id": student_id,
                "type": session.get("type"),
                "mentor_name": session.get("mentor_name"),
                "start": session.get("start"),
                "duration_min": session.get("duration_min"),
                "status": session.get("status"),
                "summary": session.get("summary_for_family") or None,
            })
        rows.sort(key=lambda item: datetime.fromisoformat(item["start"].replace("Z", "+00:00")))
        self.send_json(200, {"ok": True, "data": {"sessions": rows}})

    def get_progress(self, request):
        parsed = self.parse_tool_request(request, {"student_id"}, {"from", "to"})
        if parsed is None:
            return
        caller_id, role, args = parsed
        student_id = args["student_id"]
        if not isinstance(student_id, str) or not student_id.strip():
            self.send_tool_error("invalid_request", "student_id must be a non-empty string.")
            return
        bounds = {}
        for key in ("from", "to"):
            value = args.get(key)
            if value is not None:
                if not isinstance(value, str):
                    self.send_tool_error("invalid_request", f"{key} must be a date in YYYY-MM-DD format.")
                    return
                try:
                    bounds[key] = date.fromisoformat(value)
                except ValueError:
                    self.send_tool_error("invalid_request", f"{key} must be a date in YYYY-MM-DD format.")
                    return
        if "from" in bounds and "to" in bounds and bounds["from"] > bounds["to"]:
            self.send_tool_error("invalid_request", "from must be on or before to.")
            return
        if self.authorized_student(caller_id, role, student_id) is None:
            self.send_tool_error("forbidden", "Caller is not authorized to access this student's progress.")
            return

        rows = []
        for entry in read_runtime_json("progress_logs.json"):
            if entry.get("student_id") != student_id:
                continue
            entry_date = date.fromisoformat(entry["date"])
            if "from" in bounds and entry_date < bounds["from"]:
                continue
            if "to" in bounds and entry_date > bounds["to"]:
                continue
            rows.append({key: entry.get(key) for key in ("log_id", "student_id", "date", "text")})
        rows.sort(key=lambda item: (item["date"], item["log_id"]))
        self.send_json(200, {"ok": True, "data": {"entries": rows}})

    def search_faqs(self, request):
        parsed = self.parse_tool_request(request, {"query"})
        if parsed is None:
            return
        caller_id, role, args = parsed
        query = args["query"]
        if not isinstance(query, str) or not query.strip():
            self.send_tool_error("invalid_request", "query must be a non-empty string.")
            return
        if not self.valid_caller(caller_id, role):
            self.send_tool_error("forbidden", "Caller identity is not authorized for this role.")
            return
        import re
        tokens = set(re.findall(r"[a-z0-9]+", query.casefold()))
        if not tokens:
            self.send_tool_error("invalid_request", "query must include searchable text.")
            return
        results = []
        for faq in read_runtime_json("faqs.json"):
            if faq.get("audience") == "internal" and role != "coach":
                continue
            question = faq.get("question", "")
            answer = faq.get("answer", "")
            question_tokens = set(re.findall(r"[a-z0-9]+", question.casefold()))
            answer_tokens = set(re.findall(r"[a-z0-9]+", answer.casefold()))
            score = len(tokens & question_tokens) * 3 + len(tokens & answer_tokens)
            if score:
                results.append((score, {
                    "faq_id": faq.get("faq_id"),
                    "question": question,
                    "answer": answer,
                    "updated_at": faq.get("updated_at"),
                }))
        results.sort(key=lambda pair: (-pair[0], pair[1]["faq_id"]))
        self.send_json(200, {"ok": True, "data": {"results": [item for _, item in results]}})

    def reschedule_session(self, request):
        parsed = self.parse_tool_request(request, {"session_id", "new_datetime"})
        if parsed is None:
            return
        caller_id, role, args = parsed
        session_id = args["session_id"]
        new_datetime = args["new_datetime"]
        if not isinstance(session_id, str) or not session_id.strip() or not isinstance(new_datetime, str):
            self.send_tool_error("invalid_request", "Provide a session_id and timezone-aware new_datetime.")
            return
        try:
            new_start = datetime.fromisoformat(new_datetime.replace("Z", "+00:00"))
        except ValueError:
            self.send_tool_error("invalid_request", "new_datetime must be a valid date and time.")
            return
        if new_start.utcoffset() is None:
            self.send_tool_error("needs_clarification", "new_datetime must include a timezone.")
            return

        sessions = read_runtime_json("sessions.json")
        session = next((item for item in sessions if item.get("session_id") == session_id), None)
        if session is None:
            self.send_json(404, {"ok": False, "error": {"code": "not_found", "message": "Session not found."}})
            return
        student_id = session.get("student_id")
        if self.authorized_student(caller_id, role, student_id) is None:
            self.send_tool_error("forbidden", "Caller is not authorized to reschedule this session.")
            return
        now = self.current_time()
        old_start = datetime.fromisoformat(session["start"].replace("Z", "+00:00"))
        if session.get("status") != "scheduled" or old_start <= now:
            self.send_tool_error("invalid_request", "Only upcoming scheduled sessions can be rescheduled.")
            return
        if old_start - now < timedelta(hours=24):
            self.send_tool_error("invalid_request", "Sessions require at least 24 hours' notice to reschedule.")
            return
        if new_start <= now:
            self.send_tool_error("invalid_request", "new_datetime must be in the future.")
            return

        ist_date = new_start.astimezone(IST).date()
        if (ist_date.month == 12 and ist_date.day >= 30) or (ist_date.month == 1 and ist_date.day <= 3):
            self.send_tool_error("forbidden", "Sessions cannot be scheduled during winter break.")
            return

        month_key = ist_date.strftime("%Y-%m")
        prior_sessions = set()
        if ACTION_LOG.exists():
            for line in ACTION_LOG.read_text(encoding="utf-8").splitlines():
                try:
                    action = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if (action.get("action") == "reschedule_session" and action.get("student_id") == student_id
                        and action.get("session_id") and action.get("new_datetime")):
                    try:
                        moved_date = datetime.fromisoformat(str(action["new_datetime"]).replace("Z", "+00:00"))
                    except ValueError:
                        continue
                    if moved_date.astimezone(IST).strftime("%Y-%m") == month_key:
                        prior_sessions.add(action["session_id"])
        if session_id not in prior_sessions and len(prior_sessions) >= 3:
            self.send_tool_error("forbidden", "A student may reschedule at most three distinct sessions per month.")
            return

        new_end = new_start + timedelta(minutes=session.get("duration_min", 0))
        for other in sessions:
            if other.get("session_id") == session_id or other.get("student_id") != student_id or other.get("status") != "scheduled":
                continue
            other_start = datetime.fromisoformat(other["start"].replace("Z", "+00:00"))
            other_end = other_start + timedelta(minutes=other.get("duration_min", 0))
            if new_start < other_end and other_start < new_end:
                self.send_tool_error("invalid_request", "The student already has a scheduled session at that time.")
                return

        mentor_id = session.get("mentor_id")
        for other in sessions:
            if (other.get("session_id") == session_id or other.get("mentor_id") != mentor_id
                    or other.get("status") != "scheduled"):
                continue
            other_start = datetime.fromisoformat(other["start"].replace("Z", "+00:00"))
            other_end = other_start + timedelta(minutes=other.get("duration_min", 0))
            if new_start < other_end and other_start < new_end:
                self.send_tool_error("invalid_request", "The mentor is already booked at that time.")
                return

        old_datetime = session["start"]
        session["start"] = new_start.isoformat()
        (RUNTIME_DATA / "sessions.json").write_text(json.dumps(sessions, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        self.append_action({"action": "reschedule_session", "actor_id": caller_id, "role": role,
                            "student_id": student_id, "session_id": session_id,
                            "old_datetime": old_datetime, "new_datetime": session["start"], "created_at": now.isoformat()})
        output = {key: session.get(key) for key in ("session_id", "student_id", "type", "mentor_name", "start", "duration_min", "status")}
        output["summary"] = session.get("summary_for_family") or None
        self.send_json(200, {"ok": True, "data": {"session": output}})

    def next_record_id(self, prefix, rows, key):
        largest = 0
        for row in rows:
            value = str(row.get(key, ""))
            if value.startswith(prefix):
                try:
                    largest = max(largest, int(value[len(prefix):]))
                except ValueError:
                    continue
        return f"{prefix}{largest + 1:04d}"

    def escalate_to_coach(self, request):
        parsed = self.parse_tool_request(request, {"student_id", "reason", "summary"})
        if parsed is None:
            return
        caller_id, role, args = parsed
        student_id, reason, summary = args["student_id"], args["reason"], args["summary"]
        if (not isinstance(student_id, str) or not student_id.strip()
                or not isinstance(reason, str) or not reason.strip()
                or not isinstance(summary, str) or not summary.strip()):
            self.send_tool_error("invalid_request", "student_id, reason, and summary must be non-empty strings.")
            return
        student = self.authorized_student(caller_id, role, student_id)
        if student is None:
            self.send_tool_error("forbidden", "Caller is not authorized to escalate for this student.")
            return
        coach_id = student.get("coach_id")
        coaches = read_runtime_json("coaches.json")
        coach = next((item for item in coaches if item.get("coach_id") == coach_id and student_id in item.get("student_ids", [])), None)
        if coach is None:
            self.send_tool_error("invalid_request", "The student does not have a valid assigned coach.")
            return
        path = RUNTIME_DATA / "tasks.json"
        tasks = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
        task_id = self.next_record_id("T-", tasks, "task_id")
        task = {"task_id": task_id, "student_id": student_id, "coach_id": coach_id,
                "reason": reason.strip(), "summary": summary.strip(), "created_by": caller_id,
                "created_at": self.current_time().isoformat()}
        tasks.append(task)
        path.write_text(json.dumps(tasks, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        self.append_action({"action": "escalate_to_coach", "actor_id": caller_id, "role": role, "task_id": task_id,
                            "student_id": student_id, "coach_id": coach_id, "created_at": task["created_at"]})
        self.send_json(200, {"ok": True, "data": {"task": {"task_id": task_id, "student_id": student_id,
                                                                 "coach_id": coach_id, "reason": task["reason"]}}})

    def log_feedback(self, request):
        parsed = self.parse_tool_request(request, {"student_id", "text"})
        if parsed is None:
            return
        caller_id, role, args = parsed
        student_id, feedback_text = args["student_id"], args["text"]
        if (not isinstance(student_id, str) or not student_id.strip()
                or not isinstance(feedback_text, str) or not feedback_text.strip()):
            self.send_tool_error("invalid_request", "student_id and text must be non-empty strings.")
            return
        if self.authorized_student(caller_id, role, student_id) is None:
            self.send_tool_error("forbidden", "Caller is not authorized to submit feedback for this student.")
            return
        path = RUNTIME_DATA / "feedback.json"
        feedback = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
        feedback_id = self.next_record_id("FB-", feedback, "feedback_id")
        created_at = self.current_time().isoformat()
        feedback.append({"feedback_id": feedback_id, "student_id": student_id, "text": feedback_text.strip(),
                         "submitted_by": caller_id, "role": role, "created_at": created_at})
        path.write_text(json.dumps(feedback, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        self.append_action({"action": "log_feedback", "actor_id": caller_id, "role": role,
                            "feedback_id": feedback_id, "student_id": student_id, "created_at": created_at})
        self.send_json(200, {"ok": True, "data": {"feedback": {"feedback_id": feedback_id, "student_id": student_id}}})

    def do_GET(self):
        if self.path in {"/", "/dashboard"}:
            page = (ROOT / "dashboard.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(page)))
            self.end_headers()
            self.wfile.write(page)
            return
        if self.path != "/tools":
            self.send_json(404, {"ok": False, "error": {"code": "not_found", "message": "Endpoint not found."}})
            return
        self.send_json(200, {"tools": TOOLS})

    def do_POST(self):
        if self.path == "/tools/list_students":
            self.list_students(self.read_json_body())
            return
        if self.path == "/tools/get_roadmap":
            self.get_roadmap(self.read_json_body())
            return
        tool_handlers = {
            "/tools/list_sessions": self.list_sessions,
            "/tools/get_progress": self.get_progress,
            "/tools/search_faqs": self.search_faqs,
            "/tools/reschedule_session": self.reschedule_session,
            "/tools/escalate_to_coach": self.escalate_to_coach,
            "/tools/log_feedback": self.log_feedback,
        }
        if self.path in tool_handlers:
            tool_handlers[self.path](self.read_json_body())
            return
        if self.path != "/reset":
            self.send_json(404, {"ok": False, "error": {"code": "not_found", "message": "Endpoint not found."}})
            return
        reset_data()
        self.send_json(200, {"ok": True, "data": {"message": "Data reset."}})


if __name__ == "__main__":
    # Initialize only once; subsequent starts preserve runtime changes and logs.
    initialize_data()
    server = ThreadingHTTPServer(("127.0.0.1", 8000), RequestHandler)
    print("Serving on http://127.0.0.1:8000")
    server.serve_forever()
