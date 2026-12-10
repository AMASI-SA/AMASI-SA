"""Existing owner-bound encrypted Salla credential composed with a bounded scan."""
import asyncio
import time

from . import period_wire as wire
from .period_reader import SallaPeriodReader
from .service import OriginalSourceService, SourceUnavailable


SERVICE_SECONDS = 112  # leaves room inside the route's 120-second total deadline


class PeriodSourceService:
    def __init__(self, db, config, *, decrypt=None, reader_factory=None, clock=None,
                 monotonic=None):
        self.config = config
        self._binding_service = OriginalSourceService(db, config, decrypt=decrypt, clock=clock)
        self._reader_factory = reader_factory or SallaPeriodReader
        self._tick = monotonic or time.monotonic

    def now(self):
        return self._binding_service.now()

    async def read(self, request):
        token = None
        try:
            wire._request(request)
            if any(request[k] != v for k, v in self.config.expected_scope().items()):
                raise SourceUnavailable("erp_source_binding_unavailable")
            async with asyncio.timeout(SERVICE_SECONDS):
                deadline = self._tick() + SERVICE_SECONDS
                before = await self._binding_service._binding()
                token = self._binding_service._decrypt(before.integration["access_token_encrypted"])
                reader = self._reader_factory(store_id=self.config.store_id, credential=token,
                                               clock=self.now, monotonic=self._tick)

                async def still_bound():
                    return await self._binding_service._binding() == before

                inventory = await reader.read(request["period"], still_bound=still_bound, deadline=deadline)
                # Revoked/ambiguous owners deny the whole response. A still-valid
                # binding with a rotated token may retain partial evidence only.
                after = await self._binding_service._binding()
                if after != before:
                    inventory.update(complete=False, reason="source_binding_changed")
                exported = self.now()
                if not -wire.MAX_SKEW_SECONDS <= (exported - wire.instant(request["requested_at"])).total_seconds() <= wire.MAX_AGE_SECONDS:
                    raise SourceUnavailable("erp_source_observation_unavailable")
                raw = wire.seal_period_response(request, inventory, key_id=self.config.key_id,
                    secret=self.config.secret, exported_at=exported.isoformat(timespec="microseconds"))
                # The same pure consumer boundary must accept what we export.
                wire.verify_period_response(raw, expected_request=request, key_id=self.config.key_id,
                                            secret=self.config.secret, now=exported)
                return raw
        except asyncio.CancelledError:
            raise
        except SourceUnavailable:
            raise
        except BaseException:
            raise SourceUnavailable("erp_source_observation_unavailable") from None
        finally:
            token = None


__all__ = ["PeriodSourceService"]
