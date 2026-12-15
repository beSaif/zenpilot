"""Chats on disk, encrypted with the storage key the host keeps in the keychain, kept 7 days.

Each chat is one file, AES-256-GCM over its JSON (title included), so nothing about a chat can be
read without the key. Without a key, or with "don't save chats", nothing is written.
"""

import hashlib
import json
import os
import secrets
import time
from pathlib import Path

from .. import safety

KEEP_DAYS = 7
AAD = b"zenpilot-chat-v1"


def folder() -> Path:
    return safety.STATE_DIR / "engine" / "chats"


class Store:
    def __init__(self, key_hex: str | None, where: Path | None = None):
        self.where = where or folder()
        self._aes = None
        if key_hex:
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM

            try:
                key = bytes.fromhex(key_hex)
            except ValueError:
                key = key_hex.encode()
            self._aes = AESGCM(key if len(key) == 32 else hashlib.sha256(key).digest())

    @property
    def usable(self) -> bool:
        return self._aes is not None

    def _path(self, chat: str) -> Path:
        if not chat.isalnum():
            raise ValueError(f"not a chat id: {chat!r}")
        return self.where / f"{chat}.chat"

    def save(self, record: dict) -> None:
        if not self._aes:
            return
        self.where.mkdir(parents=True, exist_ok=True, mode=0o700)
        nonce = secrets.token_bytes(12)
        data = nonce + self._aes.encrypt(nonce, json.dumps(record).encode(), AAD)
        path = self._path(record["chat"])
        tmp = path.with_suffix(f".{os.getpid()}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        tmp.replace(path)

    def load(self, chat: str) -> dict | None:
        if not self._aes:
            return None
        try:
            data = self._path(chat).read_bytes()
            return json.loads(self._aes.decrypt(data[:12], data[12:], AAD))
        except Exception:  # missing, damaged, or written with another key (InvalidTag)
            return None

    def prune(self) -> None:
        """Delete chats not updated in KEEP_DAYS days."""
        cutoff = time.time() - KEEP_DAYS * 86400
        for path in self.where.glob("*.chat") if self.where.exists() else []:
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink()
            except OSError:
                pass

    def list(self) -> list[dict]:
        """[{chat, title, updated, cost}], newest first."""
        self.prune()
        items = []
        for path in self.where.glob("*.chat") if self.where.exists() else []:
            if record := self.load(path.stem):
                items.append({k: record.get(k) for k in ("chat", "title", "updated", "cost")})
        return sorted(items, key=lambda r: r["updated"] or 0, reverse=True)

    def delete(self, chat: str) -> None:
        paths = list(self.where.glob("*.chat")) if chat == "*" and self.where.exists() else [self._path(chat)]
        for path in paths:
            try:
                path.unlink()
            except OSError:
                pass
