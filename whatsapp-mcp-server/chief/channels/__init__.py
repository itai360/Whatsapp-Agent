"""Assistant channels: how the owner talks to the agent.

self_chat - the owner's own "Message Yourself" chat via the bridge (no notifications on her phone)
number    - the agent's own WhatsApp number on a second bridge: a separate contact that notifies her
meta      - a dedicated business number via the official WhatsApp Cloud API
console   - local terminal (development / setup)
memory    - in-process, for tests
"""

from .base import AssistantChannel, Inbound, Outbound


def make_channel(cfg, db, provider):
    kind = cfg.assistant_channel
    if kind == "self_chat":
        from .selfchat import SelfChatChannel

        return SelfChatChannel(db, provider)
    if kind == "number":
        from .number import NumberChannel

        return NumberChannel(cfg, db, provider)
    if kind == "meta":
        from .meta import MetaChannel

        return MetaChannel(cfg, db)
    if kind == "console":
        from .console import ConsoleChannel

        return ConsoleChannel()
    if kind == "memory":
        from .memory import MemoryChannel

        return MemoryChannel()
    raise ValueError(f"unknown ASSISTANT_CHANNEL {kind}")


__all__ = ["AssistantChannel", "Inbound", "Outbound", "make_channel"]
