from __future__ import annotations

import itertools

from .base import AssistantChannel, Inbound, Outbound, SendResult


class MemoryChannel(AssistantChannel):
    """In-process channel used by tests and `chief demo`."""

    name = "memory"
    _ids = itertools.count(1)

    def __init__(self):
        self.inbox: list[Inbound] = []
        self.sent: list[tuple[str, Outbound]] = []

    def push(self, msg: Inbound) -> None:
        self.inbox.append(msg)

    def poll(self) -> list[Inbound]:
        out, self.inbox = self.inbox, []
        return out

    def send(self, out: Outbound) -> SendResult:
        mid = f"OUT{next(self._ids)}"
        self.sent.append((mid, out))
        return SendResult(True, mid, "sent")
