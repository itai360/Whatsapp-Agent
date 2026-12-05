from __future__ import annotations

import itertools

from .base import AssistantChannel, Outbound, SendResult


class ConsoleChannel(AssistantChannel):
    """Prints agent replies to the terminal (used by `chief chat`)."""

    name = "console"
    _ids = itertools.count(1)

    def send(self, out: Outbound) -> SendResult:
        print("\n" + "-" * 40)
        print(out.text)
        if out.attachment:
            print(f"[קובץ: {out.attachment['filename']}]")
        if out.media:
            print(f"[קובץ מצורף: {out.media.get('message_id')}]")
        print("-" * 40)
        return SendResult(True, f"CONSOLE{next(self._ids)}", "sent")
