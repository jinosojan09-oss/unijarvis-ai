import base64
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from wsgiref.util import setup_testing_defaults

from portal.app import Portal
from portal.store import now


class PortalTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.settings = {
            "DATABASE_URL": os.getenv("TEST_DATABASE_URL") or str(Path(directory.name) / "portal.db"),
            "PROFESSOR_INVITE": "professor-code",
            "STUDENT_INVITE": "student-code",
            "GROQ_API_KEY": "test-key",
            "TELEGRAM_WEBHOOK_SECRET": "test-webhook",
        }
        self.results = []
        self.portal = Portal(self.settings, lambda *_: self.results.pop(0))
        if os.getenv("TEST_DATABASE_URL"):
            with self.portal.db.connect() as query:
                query("TRUNCATE users, sessions, posts, audit, proposals, auth_limits, telegram_updates")
        self.password = "example-test-password"

    def request(self, path, payload=None, cookie="", verified=True, telegram=False):
        env = {}
        setup_testing_defaults(env)
        env.update(PATH_INFO=path, HTTP_COOKIE=cookie)
        if payload is not None:
            data = json.dumps(payload).encode()
            env.update(REQUEST_METHOD="POST", CONTENT_LENGTH=str(len(data)),
                       CONTENT_TYPE="application/json")
            env["wsgi.input"] = io.BytesIO(data)
        if verified:
            env["HTTP_X_UNIJARVIS"] = "1"
        if telegram:
            env["HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN"] = self.settings["TELEGRAM_WEBHOOK_SECRET"]
        response = []
        body = b"".join(self.portal(env, lambda status, headers: response.extend([status, dict(headers)])))
        status, headers = response
        if headers["Content-Type"].startswith("application/json"):
            body = json.loads(body)
        return int(status.split()[0]), body, headers

    def account(self, role="professor", prefix="account"):
        status, _, headers = self.request("/api/register", {
            "email": f"{prefix}@example.edu", "role": role, "invite": role + "-code", "password": self.password
        })
        self.assertEqual(status, 200)
        return headers["Set-Cookie"].split(";")[0]

    def post(self, path, cookie, **payload):
        return self.request("/api/" + path, payload, cookie)

    def test_authentication(self):
        self.assertEqual(self.request("/")[0], 200)
        self.assertEqual(self.request("/app.js")[2]["Content-Type"], "text/javascript; charset=utf-8")
        self.assertEqual(self.request("/healthz")[1], {"ok": True})
        self.assertEqual(self.request("/api/dashboard")[0], 401)
        self.assertEqual(self.request("/api/register", {}, verified=False)[0], 403)
        self.assertEqual(self.request("/api/register", {
            "role": "professor", "email": "account@example.edu", "password": self.password,
            "invite": "student-code",
        })[0], 403)
        cookie = self.account()
        self.assertEqual(self.accounting_role(cookie), "professor")
        self.assertEqual(self.post("logout", cookie)[0], 200)
        self.assertEqual(self.request("/api/dashboard", cookie=cookie)[0], 401)
        self.assertEqual(self.request("/api/login", {
            "email": "account@example.edu", "password": "wrong"
        })[0], 401)
        self.assertEqual(self.request("/api/login", {
            "email": "account@example.edu", "password": self.password
        })[0], 200)

    def accounting_role(self, cookie):
        return self.request("/api/dashboard", cookie=cookie)[1]["role"]

    def test_posts_roles_attachments_and_logs(self):
        professor = self.account()
        student = self.account("student", "student")
        other = self.account("professor", "other")
        homework = dict(action="homework", title="Lab 1", body="Read chapter 1.", due="2027-01-20")
        self.assertEqual(self.post("post", student, **homework)[0], 403)
        self.assertEqual(self.post("post", professor, **(homework | {"due": "2027-02-31"}))[0], 400)
        status, result, _ = self.post("post", professor, **homework, filename="lab.txt",
                                      attachment=base64.b64encode(b"worksheet").decode())
        self.assertEqual(status, 200)
        target = result["id"]
        self.assertEqual(self.post("post", other, action="delete", id=target)[0], 400)
        self.assertEqual(self.post("post", professor, action="deadline", id=target, due="2027-02-01")[0], 200)
        self.assertEqual(self.post("post", professor, action="announcement", title="Welcome", body="Room 4")[0], 200)
        status, dashboard, _ = self.request("/api/dashboard", cookie=student)
        self.assertEqual(status, 200)
        self.assertEqual(list(dashboard["agents"]), ["calendar", "faq", "study", "digest"])
        self.assertEqual(next(p for p in dashboard["posts"] if p["id"] == target)["due"], "2027-02-01")
        self.assertEqual(self.request("/api/file/" + target)[0], 401)
        self.assertEqual(self.request("/api/file/" + target, cookie=student)[1], b"worksheet")
        self.assertEqual(self.post("post", professor, action="edit", id=target, due="2027-03-01",
                                   title="New title", body="Updated body")[0], 200)
        self.assertEqual(self.post("post", professor, action="delete", id=target)[0], 200)
        self.assertEqual(self.request("/api/file/" + target, cookie=student)[0], 404)
        logs = self.request("/api/dashboard", cookie=professor)[1]["activity"]
        self.assertIn("deadline", {item["action"] for item in logs})

    def test_ai_confirmation_is_bound_to_role_account_and_expiry(self):
        professor = self.account()
        student = self.account("student", "student")
        other = self.account("professor", "other")
        self.assertEqual(len(self.request("/api/dashboard", cookie=professor)[1]["agents"]), 7)
        self.results += [{"agent": "homework"}, {"title": "Design", "body": "Build a bridge.", "due": "2027-02-01"}]
        status, draft, _ = self.post("assist", professor, agent="auto", message="Create a bridge assignment.")
        self.assertEqual(status, 200)
        proposal = draft["proposal"]
        self.assertEqual(self.request("/api/dashboard", cookie=student)[1]["posts"], [])
        self.assertEqual(self.post("confirm", other, proposal=proposal)[0], 400)
        self.assertEqual(self.post("confirm", professor, proposal=proposal)[0], 200)
        self.assertEqual(self.post("confirm", professor, proposal=proposal)[0], 400)
        self.assertEqual(self.post("assist", student, agent="homework", message="Create a homework.")[0], 400)
        self.results += [{"answer": "Start with a bridge sketch."}]
        self.assertIsNone(self.post("assist", student, agent="study", message="How should I start?")[1]["proposal"])
        self.results += [{"title": "Notice", "body": "Read the brief."}]
        draft = self.post("assist", professor, agent="announcement", message="Create a notice.")[1]
        with self.portal.db.connect() as query:
            query("UPDATE proposals SET expires = ? WHERE id = ?", (now() - 1, draft["proposal"]))
        self.assertEqual(self.post("confirm", professor, proposal=draft["proposal"])[0], 400)

    def test_automatic_routing_falls_back_to_read_only(self):
        student = self.account("student")
        for route in ({"answer": "No coursework yet."}, {"agent": "deadline"}, {"agent": ["calendar"]}):
            with self.subTest(route=route):
                self.results += [route, {"answer": "No coursework yet."}]
                status, result, _ = self.post(
                    "assist", student, agent="auto", message="What coursework is due soon?"
                )
                self.assertEqual(status, 200)
                self.assertEqual(result, {"answer": "No coursework yet.", "proposal": None})
        dashboard = self.request("/api/dashboard", cookie=student)[1]
        self.assertIn("agent:faq", {item["action"] for item in dashboard["activity"]})

    def test_telegram_link_and_retry(self):
        professor = self.account()
        code = self.post("link", professor)[1]["code"]

        def update(number, text, trusted=True, chat_type="private"):
            message = {"chat": {"id": 20, "type": chat_type}, "from": {"id": 20}, "text": text}
            return self.request("/telegram", {"update_id": number, "message": message}, telegram=trusted)

        self.assertEqual(update(1, "/start " + code, False)[0], 403)
        self.assertEqual(update(2, "/start " + code, chat_type="group")[1], {"ok": True})
        self.assertIn("is linked", update(3, "/start " + code)[1]["text"])
        self.results += [{"agent": "announcement"}, {"title": "Room change", "body": "Meet in room 7."}]
        message = update(4, "Announce we meet in room 7.")[1]["text"]
        command = "/confirm " + message.rsplit(" ", 1)[-1]
        self.assertIn("Published", update(5, command)[1]["text"])
        self.assertEqual(update(5, command)[1], {"ok": True})
        dashboard = self.request("/api/dashboard", cookie=professor)[1]
        self.assertTrue(dashboard["linked"])
        self.assertEqual(len(dashboard["posts"]), 1)
        self.assertTrue(any(event["channel"] == "telegram" for event in dashboard["activity"]))
        self.assertEqual(self.post("unlink", professor)[0], 200)
        self.assertFalse(self.request("/api/dashboard", cookie=professor)[1]["linked"])


if __name__ == "__main__":
    unittest.main()
