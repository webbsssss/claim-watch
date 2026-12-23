#!/usr/bin/env python3
"""Watch claimed GitHub issues for changes.  Requires Python 3.11+."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any


API = "https://api.github.com"
USER_AGENT = "claim-watch/1.0"


class GitHubError(Exception):
    """A friendly API failure."""


class GitHubClient:
    def __init__(self, token: str) -> None:
        self.token = token

    def get(self, path: str, query: dict[str, str] | None = None) -> Any:
        url = API + path
        if query:
            url += "?" + urllib.parse.urlencode(query)
        request = urllib.request.Request(url, headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {self.token}",
            "User-Agent": USER_AGENT,
            "X-GitHub-Api-Version": "2022-11-28",
        })
        for attempt in range(3):
            try:
                with urllib.request.urlopen(request, timeout=20) as response:
                    return json.loads(response.read().decode("utf-8"))
            except urllib.error.HTTPError as error:
                rate_limited = error.code == 429 or (
                    error.code == 403 and error.headers.get("X-RateLimit-Remaining") == "0"
                )
                if rate_limited:
                    reset = error.headers.get("X-RateLimit-Reset")
                    message = "GitHub rate limit reached"
                    if reset and reset.isdigit():
                        when = dt.datetime.fromtimestamp(int(reset), dt.timezone.utc)
                        message += f"; try again after {when:%Y-%m-%d %H:%M UTC}"
                    raise GitHubError(message) from None
                if error.code == 401:
                    raise GitHubError("GitHub rejected the token. Run 'gh auth login' or set GITHUB_TOKEN.") from None
                if error.code in (403, 404):
                    raise GitHubError("GitHub token cannot read this resource. Check its scopes and repository access.") from None
                raise GitHubError(f"GitHub API returned HTTP {error.code}.") from None
            except (urllib.error.URLError, TimeoutError, OSError) as error:
                if attempt == 2:
                    detail = error.reason if hasattr(error, "reason") else str(error)
                    raise GitHubError(f"Could not reach GitHub after 3 attempts: {detail}") from None
                time.sleep(0.5 * (2 ** attempt))

    def pages(self, path: str, query: dict[str, str] | None = None) -> list[Any]:
        # GitHub's normal issue/comment pagination is sufficient for this small CLI.
        items: list[Any] = []
        page = 1
        while True:
            params = dict(query or {})
            params.update({"per_page": "100", "page": str(page)})
            batch = self.get(path, params)
            if not isinstance(batch, list):
                raise GitHubError("GitHub returned an unexpected response.")
            items.extend(batch)
            if len(batch) < 100:
                return items
            page += 1


def get_token() -> str:
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if token:
        return token
    try:
        result = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, timeout=10)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        result = None
    if result and result.returncode == 0 and result.stdout.strip():
        return result.stdout.strip()
    raise GitHubError("No GitHub token found. Set GITHUB_TOKEN or authenticate with 'gh auth login'.")


def read_claims(path: Path) -> list[dict[str, Any]]:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise GitHubError(f"Configuration file not found: {path}") from None
    except tomllib.TOMLDecodeError as error:
        raise GitHubError(f"Invalid TOML in {path}: {error}") from None
    claims = data.get("claims")
    if not isinstance(claims, list) or not claims:
        raise GitHubError("claims.toml needs at least one [[claims]] entry.")
    bots = data.get("bots", [])
    if not isinstance(bots, list) or not all(isinstance(login, str) and login for login in bots):
        raise GitHubError("bots must be a list of GitHub login strings.")
    valid = []
    for claim in claims:
        repo, number = claim.get("repo"), claim.get("number")
        if not isinstance(repo, str) or repo.count("/") != 1 or not isinstance(number, int):
            raise GitHubError("Each claim needs repo = 'owner/name' and an integer number.")
        valid.append({"repo": repo, "number": number, "note": claim.get("note", ""), "bots": bots})
    return valid


def load_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"version": 1, "claims": {}, "notifications": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("claims"), dict):
            return data
    except (OSError, json.JSONDecodeError):
        pass
    raise GitHubError(f"State file is invalid: {path}. Move it aside and run again.")


def save_state(path: Path, state: dict[str, Any]) -> None:
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(path)


def issue_key(claim: dict[str, Any]) -> str:
    return f"{claim['repo']}#{claim['number']}"


def issue_snapshot(issue: dict[str, Any]) -> dict[str, Any]:
    return {
        "state": issue.get("state"),
        "labels": sorted(label.get("name", "") for label in issue.get("labels", []) if isinstance(label, dict)),
        "assignees": sorted(person.get("login", "") for person in issue.get("assignees", []) if isinstance(person, dict)),
    }


def is_bot(comment: dict[str, Any], configured_bots: set[str] | None = None) -> bool:
    user = comment.get("user") or {}
    login = str(user.get("login", ""))
    return user.get("type") == "Bot" or login.endswith("[bot]") or login in (configured_bots or set())


def comment_view(comment: dict[str, Any], configured_bots: set[str] | None = None) -> dict[str, Any]:
    body = " ".join(str(comment.get("body") or "").split())
    return {"id": comment.get("id"), "author": (comment.get("user") or {}).get("login", "unknown"),
            "bot": is_bot(comment, configured_bots), "text": body[:200], "created_at": comment.get("created_at")}


def days_since(date_text: str | None) -> int | None:
    if not date_text:
        return None
    try:
        then = dt.datetime.fromisoformat(date_text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return max(0, (dt.datetime.now(dt.timezone.utc) - then).days)


def security_or_mention(notification: dict[str, Any]) -> bool:
    subject = notification.get("subject") or {}
    text = (str(subject.get("type", "")) + " " + str(subject.get("title", ""))).lower()
    return notification.get("reason") == "mention" or "security" in text or "vulnerability" in text


def check(client: GitHubClient, claims: list[dict[str, Any]], state: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return report and next state. Kept separate from output for testability."""
    user = client.get("/user").get("login")
    if not user:
        raise GitHubError("GitHub did not return the authenticated login.")
    old_claims = state.get("claims", {})
    first_run = not old_claims and not state.get("initialized")
    events: list[dict[str, Any]] = []
    quiet: list[str] = []
    checkins: list[dict[str, Any]] = []
    baseline_items: list[dict[str, Any]] = []
    next_claims: dict[str, Any] = {}
    repos = {claim["repo"] for claim in claims}
    configured_bots = {login for claim in claims for login in claim.get("bots", [])}

    for claim in claims:
        key = issue_key(claim)
        issue = client.get(f"/repos/{claim['repo']}/issues/{claim['number']}")
        comments = client.pages(f"/repos/{claim['repo']}/issues/{claim['number']}/comments")
        snap = issue_snapshot(issue)
        prior = old_claims.get(key)
        known = set(prior.get("comment_ids", []) if prior else [])
        comment_ids = [c.get("id") for c in comments if c.get("id") is not None]
        new_comments = [comment_view(c, configured_bots) for c in comments if c.get("id") not in known] if prior else []
        changes: list[dict[str, Any]] = []
        if prior:
            for field in ("state", "labels", "assignees"):
                if prior.get(field) != snap[field]:
                    changes.append({"field": field, "before": prior.get(field), "after": snap[field]})
        if new_comments:
            changes.append({"field": "comments", "items": new_comments})
        if changes:
            events.append({"issue": key, "note": claim["note"], "assigned_to_me": user in snap["assignees"], "changes": changes})
        else:
            quiet.append(key)
        if first_run:
            baseline_items.append({"issue": key, "note": claim["note"], "assigned_to_me": user in snap["assignees"],
                                   "state": snap["state"], "labels": snap["labels"], "assignees": snap["assignees"],
                                   "comments": [comment_view(c, configured_bots) for c in comments]})
        my_activity = [c.get("created_at", "") for c in comments if (c.get("user") or {}).get("login") == user]
        if (issue.get("user") or {}).get("login") == user:
            my_activity.append(issue.get("created_at", ""))
        last_activity = max(my_activity, default=None)
        age = days_since(last_activity)
        if age is not None and age >= 6:
            checkins.append({"issue": key, "days": age, "last_activity_at": last_activity})
        next_claims[key] = {**snap, "comment_ids": comment_ids, "last_my_activity_at": last_activity}

    notices = client.pages("/notifications")
    matching = [n for n in notices if ((n.get("repository") or {}).get("full_name") in repos)]
    old_notices = state.get("notifications", {})
    notification_events = []
    next_notices = dict(old_notices)
    for notice in matching:
        ident, updated = str(notice.get("id")), notice.get("updated_at")
        if not first_run and old_notices.get(ident) != updated:
            notification_events.append({"id": ident, "repo": (notice.get("repository") or {}).get("full_name"),
                                        "reason": notice.get("reason"), "title": (notice.get("subject") or {}).get("title"),
                                        "highlight": security_or_mention(notice)})
        next_notices[ident] = updated
    if notification_events:
        events.append({"notifications": notification_events})
    report = {"baseline": first_run, "login": user, "new": events, "nothing_new": quiet,
              "checkins_due": checkins, "unread_notifications": matching, "baseline_items": baseline_items}
    next_state = {"version": 1, "initialized": True, "claims": next_claims, "notifications": next_notices,
                  "last_run_at": dt.datetime.now(dt.timezone.utc).isoformat()}
    return report, next_state


def text_report(report: dict[str, Any]) -> str:
    lines = ["claim-watch"]
    if report["baseline"]:
        lines.append("BASELINE: recorded current state; future changes will be reported.")
        for item in report["baseline_items"]:
            assigned = " [ASSIGNED TO YOU]" if item["assigned_to_me"] else ""
            lines.append(f"  {item['issue']}: {item['state']}; labels={item['labels']}; assignees={item['assignees']}{assigned}")
            for comment in item["comments"]:
                kind = "bot" if comment["bot"] else "person"
                lines.append(f"    baseline comment by {comment['author']} ({kind}): {comment['text']}")
    elif report["new"]:
        lines.append("NEW")
        for event in report["new"]:
            if "notifications" in event:
                for n in event["notifications"]:
                    mark = " [SECURITY/MENTION]" if n["highlight"] else ""
                    lines.append(f"  notification {n['repo']}: {n['title']} ({n['reason']}){mark}")
                continue
            assigned = " [ASSIGNED TO YOU]" if event["assigned_to_me"] else ""
            lines.append(f"  {event['issue']}{assigned}")
            for change in event["changes"]:
                if change["field"] == "comments":
                    for comment in change["items"]:
                        kind = "bot" if comment["bot"] else "person"
                        lines.append(f"    comment by {comment['author']} ({kind}): {comment['text']}")
                else:
                    lines.append(f"    {change['field']}: {change['before']} -> {change['after']}")
    else:
        lines.append("NEW: none")
    if report["nothing_new"]:
        lines.append("NOTHING NEW: " + ", ".join(report["nothing_new"]))
    if report["checkins_due"]:
        lines.append("CHECK-INS DUE")
        lines.extend(f"  {item['issue']}: last activity {item['days']} days ago" for item in report["checkins_due"])
    if report["unread_notifications"]:
        lines.append("UNREAD NOTIFICATIONS")
        for notice in report["unread_notifications"]:
            subject = notice.get("subject") or {}
            mark = " [SECURITY/MENTION]" if security_or_mention(notice) else ""
            lines.append(f"  {(notice.get('repository') or {}).get('full_name')}: {subject.get('title')} ({notice.get('reason')}){mark}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    # Python's legacy Windows console encoding cannot represent all GitHub text.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Watch your claimed GitHub issues.")
    parser.add_argument("--config", type=Path, default=Path("claims.toml"), help="claims TOML file (default: claims.toml)")
    parser.add_argument("--json", action="store_true", help="print machine-readable JSON")
    args = parser.parse_args(argv)
    try:
        config = args.config.resolve()
        claims, state_path = read_claims(config), config.with_name("state.json")
        report, next_state = check(GitHubClient(get_token()), claims, load_state(state_path))
        save_state(state_path, next_state)
    except (GitHubError, OSError) as error:
        print(f"claim-watch: {error}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2) if args.json else text_report(report))
    return 10 if report["new"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
