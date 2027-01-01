"""Offline adapters; no credentials, transport, polling or provider writes."""
from . import amazon, noon, trendyol

ADAPTERS = {module.CHANNEL: module for module in (amazon, noon, trendyol)}
