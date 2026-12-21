"""One-shot jobs in the existing isolated application background process."""
import asyncio
import logging

from .service import OutreachService
from .store import OutreachStore

log = logging.getLogger(__name__)


async def run(db):
    store, service = OutreachStore(db), OutreachService(db)
    await store.ensure_indexes()
    while True:
        try:
            async for settings in store.rows.find({"kind": "settings", "enabled": True}, {"owner": 1}):
                for _ in range(10):
                    result = await service.process_one(settings["owner"])
                    if result in {"idle", "held"}:
                        break
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("whatsapp_outreach_cycle_failed type=%s", type(exc).__name__)
        await asyncio.sleep(60)
