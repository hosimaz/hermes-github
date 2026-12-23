"""A small GitHub REST client (standard library only).

The token goes only in the ``Authorization`` header, only to the configured API
host. Redirects are followed only to that same scheme, host and port (GitHub answers 301/307 for
a renamed or moved repository); anything else is refused, so the token can never
be sent elsewhere. Errors carry GitHub's message, never the token.
"""
from __future__ import annotations

import json
import ssl
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode, urljoin, urlparse

VERSION = "1.0.2"
API_VERSION = "2022-11-28"
USER_AGENT = f"hermes-github/{VERSION}"


class GitHubError(Exception):
    """A GitHub API error. ``status`` is the HTTP status (0 for network errors)."""

    def __init__(self, message: str, status: int = 0, kind: str = "error"):
        super().__init__(message)
        self.status = status
        self.kind = kind


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


class Client:
    def __init__(self, api_url: str, token: str, timeout: float = 60.0):
        self.api_url = api_url.rstrip("/")
        self._token = token
        self.timeout = timeout
        self._origin = _origin(self.api_url)
        self._opener = urllib.request.build_opener(
            _NoRedirect(), urllib.request.HTTPSHandler(context=ssl.create_default_context()))
        self.last_headers: Dict[str, str] = {}

    def __repr__(self) -> str:  # never show the token
        return f"Client({self.api_url!r})"

    # ------------------------------------------------------------------ core
    def request(self, method: str, path: str, *, params: Optional[Dict[str, Any]] = None,
                body: Optional[Dict[str, Any]] = None, accept: str = "application/vnd.github+json") -> Any:
        url = path if path.startswith(("http://", "https://")) else self.api_url + "/" + path.lstrip("/")
        if params:
            clean = {k: v for k, v in params.items() if v is not None and v != ""}
            if clean:
                url += ("&" if "?" in url else "?") + urlencode(clean)
        data = json.dumps(body).encode() if body is not None else None
        for _ in range(4):  # same-host redirects only
            if _origin(url) != self._origin:
                raise GitHubError(f"refusing to send the token to another host ({urlparse(url).netloc})",
                                  kind="redirect")
            req = urllib.request.Request(url, data=data, method=method.upper())
            req.add_header("Authorization", f"Bearer {self._token}")
            req.add_header("Accept", accept)
            req.add_header("X-GitHub-Api-Version", API_VERSION)
            req.add_header("User-Agent", USER_AGENT)
            if data is not None:
                req.add_header("Content-Type", "application/json")
            try:
                with self._opener.open(req, timeout=self.timeout) as resp:
                    self.last_headers = {k.lower(): v for k, v in resp.headers.items()}
                    raw = resp.read()
                    if resp.status == 204 or not raw:
                        return None
                    text = raw.decode("utf-8", errors="replace")
                    return json.loads(text) if "json" in resp.headers.get("Content-Type", "") else text
            except urllib.error.HTTPError as exc:
                self.last_headers = {k.lower(): v for k, v in (exc.headers or {}).items()}
                if exc.code in (301, 302, 307, 308) and exc.headers.get("Location"):
                    url = urljoin(url, exc.headers["Location"])
                    if exc.code in (301, 302) and method.upper() not in ("GET", "HEAD"):
                        raise GitHubError("GitHub moved this resource; repeat the request at its new name",
                                          status=exc.code, kind="moved") from None
                    continue
                raise _error(exc) from None
            except urllib.error.URLError as exc:
                raise GitHubError(f"cannot reach GitHub at {self.api_url}: {exc.reason}") from None
            except TimeoutError:
                raise GitHubError(f"GitHub did not answer within {self.timeout:.0f}s") from None
        raise GitHubError("too many redirects", kind="redirect")

    def get(self, path: str, **params: Any) -> Any:
        return self.request("GET", path, params=params)

    def post(self, path: str, body: Dict[str, Any]) -> Any:
        return self.request("POST", path, body=body)

    def paged(self, path: str, params: Dict[str, Any], limit: int) -> List[Any]:
        """Up to ``limit`` items of a list endpoint, following ``Link: rel=next`` on the same host."""
        items: List[Any] = []
        url: Optional[str] = path
        query: Optional[Dict[str, Any]] = {**params, "per_page": min(100, max(1, limit))}
        while url and len(items) < limit:
            page = self.request("GET", url, params=query)
            query = None  # the next link carries the query
            if isinstance(page, dict):  # search endpoints wrap the list
                page = page.get("items") or []
            if not isinstance(page, list) or not page:
                break
            items.extend(page)
            url = _next_link(self.last_headers.get("link", ""))
        return items[:limit]

    def scopes(self) -> Tuple[Optional[List[str]], Optional[str]]:
        """OAuth scopes of a classic token (None for fine-grained) and the token's expiry, from the last answer."""
        raw = self.last_headers.get("x-oauth-scopes")
        scopes = None if raw is None else [s.strip() for s in raw.split(",") if s.strip()]
        return scopes, self.last_headers.get("github-authentication-token-expiration")


def _origin(url: str) -> Tuple[str, str, int]:
    """Scheme, host and port: the token goes only where all three match the configured API."""
    parsed = urlparse(url)
    scheme = (parsed.scheme or "").lower()
    try:
        port = parsed.port or (443 if scheme == "https" else 80)
    except ValueError:
        port = -1
    return scheme, (parsed.hostname or "").lower(), port


def _next_link(header: str) -> Optional[str]:
    for part in header.split(","):
        bits = [b.strip() for b in part.split(";")]
        if len(bits) >= 2 and 'rel="next"' in bits[1:] and bits[0].startswith("<") and bits[0].endswith(">"):
            return bits[0][1:-1]
    return None


def _error(exc: urllib.error.HTTPError) -> GitHubError:
    try:
        payload = json.loads(exc.read().decode("utf-8", errors="replace") or "{}")
    except Exception:
        payload = {}
    message = str(payload.get("message") or exc.reason or "error")
    details = payload.get("errors")
    if isinstance(details, list) and details:
        bits = []
        for d in details[:5]:
            if isinstance(d, dict):
                bits.append(str(d.get("message") or " ".join(str(d.get(k, "")) for k in ("resource", "field",
                                                                                        "code")).strip()))
            else:
                bits.append(str(d))
        message += " (" + "; ".join(b for b in bits if b) + ")"
    headers = {k.lower(): v for k, v in (exc.headers or {}).items()}
    if exc.code == 401:
        return GitHubError("GitHub rejected this profile's token (expired or revoked?): " + message, 401, "auth")
    if exc.code in (403, 429) and (headers.get("x-ratelimit-remaining") == "0" or "rate limit" in message.lower()):
        reset = headers.get("x-ratelimit-reset", "")
        return GitHubError(f"GitHub rate limit reached{' (resets at unix ' + reset + ')' if reset else ''}: "
                           + message, exc.code, "rate_limit")
    if exc.code == 403:
        return GitHubError("this agent's GitHub account or token may not do that: " + message, 403, "forbidden")
    if exc.code == 404:
        return GitHubError("not found, or this agent's GitHub account cannot see it: " + message, 404, "not_found")
    if exc.code == 422:
        return GitHubError("GitHub refused the request: " + message, 422, "invalid")
    return GitHubError(f"GitHub answered {exc.code}: {message}", exc.code)
