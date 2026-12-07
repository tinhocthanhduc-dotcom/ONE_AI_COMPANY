"""Read-only GitHub issue source for the dev dispatcher. Only GET requests; never writes."""
import json
import os
import urllib.error
import urllib.request

from dev_dispatch import Issue

API = "https://api.github.com"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow redirects: urllib would forward the Authorization header to the new host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "redirect refused", headers, fp)


_OPENER = urllib.request.build_opener(_NoRedirect())


class GitHubIssueSource:
    def __init__(self, token=None, *, timeout=10, opener=_OPENER.open):
        self._token = token
        self._timeout = timeout
        self._opener = opener

    @classmethod
    def from_env(cls):
        # A fine-grained token with read-only Issues access; never logged or passed to runners.
        return cls(os.environ.get("DEV_DISPATCH_GITHUB_TOKEN") or None)

    def __repr__(self):
        return "GitHubIssueSource(token=***)" if self._token else "GitHubIssueSource()"

    def get(self, repo, number):
        owner, _, name = repo.partition("/")
        if not owner or not name or "/" in name or not isinstance(number, int) or number <= 0:
            return None
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        request = urllib.request.Request(f"{API}/repos/{owner}/{name}/issues/{number}", headers=headers, method="GET")
        with self._opener(request, timeout=self._timeout) as response:
            data = json.loads(response.read(1_000_000))
        if "pull_request" in data:
            return None  # pull requests are never tickets
        return Issue(repo=repo, number=number, state=data.get("state", ""), title=data.get("title") or "",
                     body=data.get("body") or "", labels=tuple(label["name"] for label in data.get("labels", [])))
