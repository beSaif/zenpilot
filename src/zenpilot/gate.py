"""The effect gate: which requests of the agent's tabs may send something a site could act on.

Requests it holds are failed at once, never left held (Zen sends a request still held when the
session ends), and the action that sent them is redone once the user approves the endpoint.
Approval covers that endpoint (origin and path) for the rest of the chat.

Held, while an action of the agent's runs or within WINDOW_SECONDS after it:
- a form submit (a navigation that isn't a GET);
- a same-site request that isn't a GET;
- a request carrying text the agent typed this chat: any that isn't a GET, or a GET to another site.
A same-site GET with typed text (a search) passes, as do known analytics endpoints and beacons
without typed text.
"""

import functools
import ipaddress
import re
import time
from contextlib import suppress
from dataclasses import dataclass, field
from urllib.parse import unquote_plus, urlsplit

from publicsuffixlist import PublicSuffixList

from .safety import domain_of

WINDOW_SECONDS = 2.0  # after an agent click, Enter or submit, requests it caused are still held
CARD_WAIT = 1.0  # an action's call waits this long after it for what it sends; later ones are asked at the next call
MIN_TYPED = 4  # shorter typed text (a quantity, "yes") matches too much to say anything
PAYLOAD_CHARS = 2000  # of a request body an approval card shows
ANALYTICS = (
    "google-analytics.com",
    "googletagmanager.com",
    "doubleclick.net",
    "segment.io",
    "segment.com",
    "sentry.io",
    "hotjar.com",
    "hotjar.io",
    "mixpanel.com",
    "amplitude.com",
    "clarity.ms",
    "plausible.io",
    "datadoghq.com",
    "newrelic.com",
    "nr-data.net",
    "fullstory.com",
)
URL_RE = re.compile(  # URLs and bare sites in a message: example.com/x, https://a.b/c, localhost:8000, 127.0.0.1:5000
    r"(?i)\b(?:https?://)?(?:(?:[a-z0-9-]+\.)+[a-z]{2,}|\d{1,3}(?:\.\d{1,3}){3}|localhost)(?::\d+)?(?:/[^\s\"'<>]*)?"
)


def urls(text: str) -> list[str]:
    """The URLs and sites a message names, without the punctuation after them."""
    return [u.rstrip(".,;:!?)") for u in URL_RE.findall(text)]


@functools.cache
def _suffixes() -> PublicSuffixList:
    return PublicSuffixList()  # the list bundled with the package: nothing is fetched


def site(url: str) -> str:
    """The site a URL belongs to, for same-site checks: its registrable domain (api.github.com: github.com)."""
    host = domain_of(url).removeprefix("www.")
    with suppress(ValueError):
        ipaddress.ip_address(host)
        return host
    return _suffixes().privatesuffix(host) or host


def endpoint(url: str) -> tuple[str, str]:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}", parts.path or "/"


def _bare(url: str) -> str:
    """A URL without its scheme, www. or trailing slash, lowercased, to compare with what the user wrote."""
    url = re.sub(r"(?i)^[a-z]+://", "", url.strip()).removeprefix("www.")
    return url.rstrip("/").lower()


def _analytics(url: str) -> bool:
    d = domain_of(url)
    return any(d == a or d.endswith("." + a) for a in ANALYTICS)


@dataclass
class Gate:
    """One chat's gate: what the agent typed, which endpoints the user approved, and what was stopped."""

    typed: list[str] = field(default_factory=list)
    approved: set[tuple[str, str]] = field(default_factory=set)
    named: list[str] = field(default_factory=list)  # URLs the user's own messages named
    tabs: set[str] = field(default_factory=set)  # tab contexts the agent works in this task
    failed: list[dict] = field(default_factory=list)  # cards for requests stopped during the current call
    acted: float = 0.0  # time.monotonic() when the agent's latest click, Enter or submit ended
    acting: bool = False  # one is running
    stopped: int = 0  # requests stopped this chat, for the record
    last: tuple | None = None  # the latest action's call (function, kwargs), to redo once approved
    step: int = 0  # the step of a steps call that is running (1-based), else 0
    redo_from: int = 0  # the step the first stopped request came from: a redo starts there, not re-ticking boxes

    def user_said(self, text: str) -> None:
        """Remember the URLs in a message of the user's: the agent may go there with a query."""
        self.named += [_bare(u) for u in urls(text)]

    def agent_typed(self, text: str) -> None:
        text = text.strip()
        if len(text) >= MIN_TYPED and text not in self.typed:
            self.typed.append(text)

    def in_window(self, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        return self.acting or now - self.acted < WINDOW_SECONDS

    def _carries_typed(self, *texts: str) -> bool:
        hay = " ".join(t for t in texts if t)
        hay = (hay + " " + unquote_plus(hay)).lower()
        hay += " " + hay.replace("\\u0020", " ")
        return any(t.lower() in hay for t in self.typed)

    def reason(
        self, method: str, url: str, page: str, navigation: bool, body: str | None = None, initiator: str = ""
    ) -> str | None:
        """Why a request of an agent's tab is held, or None if it may go."""
        if urlsplit(url).scheme not in ("http", "https") or not self.in_window():
            return None
        if endpoint(url) in self.approved:
            return None
        get = method.upper() in ("GET", "HEAD", "OPTIONS")
        same = bool(page) and site(url) == site(page)
        typed = self._carries_typed(url, body or "")
        if typed and (not get or not same):
            return "it carries text zenpilot typed"
        if (_analytics(url) or initiator == "beacon") and not typed:
            return None
        if navigation and not get:
            return "it submits a form"
        if same and not get:
            return f"zenpilot's last action sent it to {site(url)}"
        return None

    def leak(self, url: str, from_url: str) -> bool:
        """Whether going to url from a page on from_url, in a navigation of the agent's, needs approval.

        A page can ask the agent to open another site with what it read in the query; the user's own
        messages naming the URL, or an earlier approval of it, let it through.
        """
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not (parts.query or parts.fragment):
            return False
        if from_url and site(url) == site(from_url):
            return False
        if endpoint(url) in self.approved:
            return False
        bare = _bare(url)  # named with its query (or fragment), not just the site
        return not any(bare == n or (("?" in n or "#" in n) and bare.startswith(n)) for n in self.named)

    def stop(self, card: dict) -> None:
        """Record a stopped request for the approval card, once per endpoint per call."""
        self.stopped += 1
        if not self.failed:
            self.redo_from = self.step
        if not any((c["origin"], c["path"]) == (card["origin"], card["path"]) for c in self.failed):
            self.failed.append(card)

    def take_failed(self) -> list[dict]:
        cards, self.failed = self.failed, []
        return cards


def card(kind: str, method: str, url: str, reason: str, payload: str | None = None) -> dict:
    """An approval card, as the sidebar protocol's approval message has it (without chat and id)."""
    origin, path = endpoint(url)
    out = {"kind": kind, "origin": origin, "path": path, "method": method, "reason": reason}
    if payload:
        out["payload"] = payload if len(payload) <= PAYLOAD_CHARS else payload[: PAYLOAD_CHARS - 1] + "…"
    return out
