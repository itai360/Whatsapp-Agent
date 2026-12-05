"""WhatsApp data providers: where messages come from and how approved
messages leave. Separate from the assistant channel (how the owner talks to
the agent)."""

from .base import WhatsAppDataProvider


def make_provider(cfg, db):
    if cfg.data_provider == "mock":
        from .mock import MockProvider

        return MockProvider(db, cfg)
    from .bridge import BridgeProvider

    return BridgeProvider(cfg)


__all__ = ["WhatsAppDataProvider", "make_provider"]
