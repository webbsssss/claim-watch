import unittest
import urllib.error
from email.message import Message
from unittest.mock import patch

from claim_watch import GitHubClient, GitHubError, check, security_or_mention


class RecordedClient:
    """Fixed API-shaped data: no network is used in these tests."""
    def get(self, path, query=None):
        if path == "/user":
            return {"login": "student"}
        return {"state": "open", "labels": [{"name": "good first issue"}],
                "assignees": [{"login": "student"}]}

    def pages(self, path, query=None):
        if path == "/notifications":
            return [{"id": "n1", "updated_at": "2026-01-02T00:00:00Z", "reason": "mention",
                     "repository": {"full_name": "acme/demo"},
                     "subject": {"type": "Issue", "title": "Please reply"}}]
        return [{"id": 7, "body": "Could you add a test?", "created_at": "2026-01-01T00:00:00Z",
                 "user": {"login": "maintainer", "type": "User"}},
                {"id": 8, "body": "Thanks", "created_at": "2026-01-01T00:00:00Z",
                 "user": {"login": "dependabot[bot]", "type": "Bot"}}]


class ClaimWatchTests(unittest.TestCase):
    claims = [{"repo": "acme/demo", "number": 3, "note": ""}]

    def test_first_run_is_a_baseline(self):
        report, state = check(RecordedClient(), self.claims, {"claims": {}, "notifications": {}})
        self.assertTrue(report["baseline"])
        self.assertEqual(report["new"], [])
        self.assertEqual(state["claims"]["acme/demo#3"]["comment_ids"], [7, 8])

    def test_new_comments_and_notifications_are_reported_after_baseline(self):
        _, state = check(RecordedClient(), self.claims, {"claims": {}, "notifications": {}})
        client = RecordedClient()
        client.pages = lambda path, query=None: ([{"id": 7, "body": "old", "created_at": "2026-01-01T00:00:00Z", "user": {"login": "maintainer", "type": "User"}}, {"id": 9, "body": "new reply", "created_at": "2026-01-02T00:00:00Z", "user": {"login": "bot[bot]", "type": "Bot"}}] if path != "/notifications" else [])
        report, _ = check(client, self.claims, state)
        self.assertFalse(report["baseline"])
        self.assertEqual(report["new"][0]["changes"][0]["items"][0]["author"], "bot[bot]")

    def test_security_and_mentions_are_highlighted(self):
        self.assertTrue(security_or_mention({"reason": "mention", "subject": {}}))
        self.assertTrue(security_or_mention({"reason": "subscribed", "subject": {"title": "Security advisory"}}))

    def test_configured_normal_user_is_displayed_as_a_bot(self):
        client = RecordedClient()
        client.pages = lambda path, query=None: ([] if path == "/notifications" else [{
            "id": 20, "body": "Automated reminder", "created_at": "2026-01-01T00:00:00Z",
            "user": {"login": "churchcrm-hazel", "type": "User"},
        }])
        claims = [{"repo": "acme/demo", "number": 3, "note": "", "bots": ["churchcrm-hazel"]}]
        report, _ = check(client, claims, {"claims": {}, "notifications": {}})
        self.assertTrue(report["baseline_items"][0]["comments"][0]["bot"])

    def test_connection_reset_is_retried_before_a_successful_response(self):
        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return b'{"login": "student"}'

        with patch("claim_watch.urllib.request.urlopen", side_effect=[
            ConnectionResetError(10054, "connection reset"),
            ConnectionResetError(10054, "connection reset"),
            Response(),
        ]) as urlopen, patch("claim_watch.time.sleep") as sleep:
            self.assertEqual(GitHubClient("not-a-real-token").get("/user"), {"login": "student"})
        self.assertEqual(urlopen.call_count, 3)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [0.5, 1.0])

    def test_forbidden_access_is_not_called_a_rate_limit_unless_exhausted(self):
        def forbidden(remaining):
            headers = Message()
            headers["X-RateLimit-Remaining"] = remaining
            return urllib.error.HTTPError("https://api.github.com/user", 403, "Forbidden", headers, None)

        with patch("claim_watch.urllib.request.urlopen", side_effect=forbidden("12")):
            with self.assertRaisesRegex(GitHubError, "cannot read this resource"):
                GitHubClient("not-a-real-token").get("/user")
        with patch("claim_watch.urllib.request.urlopen", side_effect=forbidden("0")):
            with self.assertRaisesRegex(GitHubError, "rate limit"):
                GitHubClient("not-a-real-token").get("/user")

    def test_issue_created_by_me_counts_as_checkin_activity(self):
        class IssueAuthorClient(RecordedClient):
            def get(self, path, query=None):
                if path == "/user":
                    return {"login": "student"}
                return {"state": "open", "labels": [], "assignees": [],
                        "user": {"login": "student"}, "created_at": "2026-01-01T00:00:00Z"}

            def pages(self, path, query=None):
                return []

        with patch("claim_watch.days_since", return_value=6) as days:
            report, state = check(IssueAuthorClient(), self.claims, {"claims": {}, "notifications": {}})
        self.assertEqual(days.call_args.args[0], "2026-01-01T00:00:00Z")
        self.assertEqual(report["checkins_due"][0]["last_activity_at"], "2026-01-01T00:00:00Z")
        self.assertEqual(state["claims"]["acme/demo#3"]["last_my_activity_at"], "2026-01-01T00:00:00Z")


if __name__ == "__main__":
    unittest.main()
