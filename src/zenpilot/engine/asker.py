"""Askers (server.Asker) for the chat: the sidebar, with OS popups when no sidebar is open, and the terminal.

server.py calls ask, choose and approve from a worker thread; the sidebar one reaches the event loop
with anyio.from_thread.
"""

import anyio.from_thread

from .. import dialogs


class Sidebar:
    """Questions and approval cards go to the most recently active sidebar; with none open, to OS popups."""

    TIMEOUT = 600  # seconds a question in the sidebar waits; the chat has no 60 s tool call limit

    def __init__(self, engine):
        self.engine = engine

    def available(self) -> bool:
        return bool(self.engine.clients) or dialogs.available()

    def ask(self, message: str, buttons: list[str], default: str, cancel: str | None = None) -> str | None:
        if self.engine.clients:
            answer = anyio.from_thread.run(self.engine.question, message, "choice", buttons, self.TIMEOUT)
            if answer is not Ellipsis:  # ... : the sidebar closed while asking
                return answer
        return dialogs.ask(message, buttons, default, cancel)

    def choose(self, message: str, items: list[str]) -> str | None:
        if self.engine.clients:
            answer = anyio.from_thread.run(self.engine.question, message, "choice", items, self.TIMEOUT)
            if answer is not Ellipsis:
                return answer
        return dialogs.choose(message, items)

    def approve(self, card: dict) -> bool | None:
        if self.engine.clients:
            answer = anyio.from_thread.run(self.engine.approval, card, self.TIMEOUT)
            if answer is not Ellipsis:
                return answer
        send = "Send"
        what = f"{card['method']} {card['origin']}{card['path']}\n\nzenpilot stopped it because {card['reason']}."
        answer = dialogs.ask(f"Let zenpilot send this?\n\n{what}", ["Don't Send", send], "Don't Send", "Don't Send")
        return None if answer is None else answer == send

    def notify(self, message: str, subtitle: str = "") -> None:
        dialogs.notify(message, subtitle)


class Terminal:
    """For `zenpilot chat`: questions on the terminal. With auto set, approvals get that answer and questions
    their default, and both are counted."""

    TIMEOUT = 3600

    def __init__(self, auto: bool | None = None, out=print):
        self.auto, self.out = auto, out
        self.asked: list[str] = []
        self.approvals: list[dict] = []

    def available(self) -> bool:
        return True

    def ask(self, message: str, buttons: list[str], default: str, cancel: str | None = None) -> str | None:
        self.asked.append(message)
        self.out(f"\n? {message}")
        if self.auto is not None:
            answer = default if self.auto else (cancel or default)
            self.out(f"  -> {answer}")
            return answer
        for i, b in enumerate(buttons, 1):
            self.out(f"  {i}. {b}")
        try:
            got = input(f"  choose 1-{len(buttons)} [{buttons.index(default) + 1}]: ").strip()
        except EOFError:
            return None
        return buttons[int(got) - 1] if got.isdigit() and 1 <= int(got) <= len(buttons) else default

    def choose(self, message: str, items: list[str]) -> str | None:
        return self.ask(message, items, items[0])

    def approve(self, card: dict) -> bool | None:
        self.approvals.append(card)
        self.out(f"\n! Approval: {card['method']} {card['origin']}{card['path']} ({card['reason']})")
        if card.get("payload"):
            self.out("  payload: " + card["payload"][:300].replace("\n", " "))
        if self.auto is not None:
            self.out(f"  -> {'allowed' if self.auto else 'declined'}")
            return self.auto
        try:
            return input("  send it? [y/N]: ").strip().lower() in ("y", "yes")
        except EOFError:
            return None

    def notify(self, message: str, subtitle: str = "") -> None:
        self.out(f"\n(i) {message}")
