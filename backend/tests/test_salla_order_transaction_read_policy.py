"""An independently verified grant opens one owner's bounded order reads only."""
import asyncio
from copy import deepcopy
from hashlib import sha256
from types import SimpleNamespace

import pytest

from salla_integration.order_transaction_read_policy import (
    BLOCK_FIELD, GRANT_ENV, authorize_order_transaction_read,
    binding_fingerprint, deny_order_transaction_grant,
)


OWNER = "fixture-owner"
BINDING = {"_id": "binding-one", "user_id": OWNER, "store_id": "12345",
           "merchant_binding_key": "12345", "status": "connected",
           "scope": "orders.read_write transactions.read", "token_revision": 7,
           "access_token_encrypted": "PRIVATE CREDENTIAL"}
ACTOR = {"id": OWNER, "role": "owner", "is_active": True}


class Cursor:
    def __init__(self, rows): self.rows = rows
    def limit(self, count): self.rows = self.rows[:count]; return self
    async def to_list(self, length): return deepcopy(self.rows[:length])


class Collection:
    def __init__(self, rows): self.rows = deepcopy(rows); self.updates = []
    def find(self, query, projection):
        return Cursor([{k: v for k, v in row.items() if projection.get(k)}
                       for row in self.rows if all(row.get(k) == v for k, v in query.items())])
    async def find_one(self, query, projection):
        rows = await self.find(query, projection).to_list(1)
        return rows[0] if rows else None
    async def update_one(self, query, update):
        self.updates.append((deepcopy(query), deepcopy(update)))
        def matches_value(row, key, value):
            if isinstance(value, dict) and set(value) == {"$exists"}:
                return (key in row) == value["$exists"]
            return row.get(key) == value
        matches = [row for row in self.rows if all(matches_value(row, k, v) for k, v in query.items())]
        for row in matches: row.update(deepcopy(update["$set"]))
        return SimpleNamespace(matched_count=len(matches))


class Database:
    def __init__(self, bindings=None, actor=None):
        self.users = Collection([ACTOR if actor is None else actor])
        self.salla_integrations = Collection([BINDING] if bindings is None else bindings)


def configure(monkeypatch, binding=BINDING, nonce="a" * 32):
    fingerprint = binding_fingerprint(OWNER, binding)
    assert fingerprint
    value = "v1:" + fingerprint + ":" + nonce
    monkeypatch.setenv(GRANT_ENV, value)
    return value


def authorize(db, *, owner=OWNER, path="/transactions", params=None):
    return asyncio.run(authorize_order_transaction_read(
        db, owner, path, {"order_id": "98765", "page": 1} if params is None else params))


def test_default_and_malformed_grant_stop_before_database_or_transport(monkeypatch):
    for value in ("", "true", "1", "v1:wrong:nonce", " v1:" + "a" * 64 + ":" + "b" * 32):
        monkeypatch.setenv(GRANT_ENV, value)
        assert authorize(object()) is None


def test_proven_configuration_allows_only_same_owner_merchant_and_scope(monkeypatch):
    configure(monkeypatch)
    context = authorize(Database())
    assert context is not None and context.owner == OWNER
    assert "PRIVATE" not in repr(context)
    assert "access_token" not in repr(context)
    assert authorize(Database(), owner="another-owner") is None
    for changes in ({"store_id": "54321", "merchant_binding_key": "54321"},
                    {"scope": "orders.read_write"}, {"status": "needs_reauth"},
                    {"merchant_binding_key": "wrong"}):
        assert authorize(Database(bindings=[{**BINDING, **changes}])) is None
    assert authorize(Database(bindings=[BINDING, {**BINDING, "_id": "duplicate"}])) is None


@pytest.mark.parametrize("changes", [
    {"role": "staff"}, {"disabled": True}, {"is_active": False}, {"deleted_at": "saved"},
])
def test_disabled_staff_or_deleted_owner_cannot_use_read_grant(monkeypatch, changes):
    configure(monkeypatch)
    assert authorize(Database(actor={**ACTOR, **changes})) is None


@pytest.mark.parametrize("path,params", [
    ("/shipments", {"order_id": "98765"}),
    ("/transactions?order_id=98765", {"order_id": "98765"}),
    ("/transactions/", {"order_id": "98765"}),
    ("/transactions", {}), ("/transactions", {"order_id": True}),
    ("/transactions", {"order_id": "0"}),
    ("/transactions", {"order_id": "098765"}),
    ("/transactions", {"order_id": "98765", "keyword": "any-store"}),
    ("/transactions", {"order_id": "98765", "page": 0}),
    ("/transactions", {"order_id": "98765", "page": True}),
    ("/transactions", {"order_id": "98765", "page": 4}),
    ("/transactions", {"order_id": "98765", "per_page": 101}),
])
def test_general_lists_path_queries_and_unbounded_pages_remain_paused(monkeypatch, path, params):
    configure(monkeypatch)
    assert authorize(object(), path=path, params=params) is None


def test_actual_permission_denial_stops_later_replicas_without_token_rotation_clearing_it(monkeypatch):
    value = configure(monkeypatch)
    db = Database()
    context = authorize(db)
    assert asyncio.run(deny_order_transaction_grant(db, context))
    blocked = db.salla_integrations.rows[0][BLOCK_FIELD]
    assert blocked["grant_sha256"] == sha256(value.encode()).hexdigest()
    assert "PRIVATE" not in repr(db.salla_integrations.updates)
    assert authorize(Database(bindings=db.salla_integrations.rows)) is None
    db.salla_integrations.rows[0]["token_revision"] += 1
    assert authorize(db) is None
    configure(monkeypatch, nonce="b" * 32)  # A separately verified operator grant.
    assert authorize(db) is not None


def test_stale_denial_cannot_modify_a_changed_binding(monkeypatch):
    configure(monkeypatch)
    db = Database()
    context = authorize(db)
    db.salla_integrations.rows[0]["store_id"] = "changed"
    assert not asyncio.run(deny_order_transaction_grant(db, context))
    assert BLOCK_FIELD not in db.salla_integrations.rows[0]


def test_transport_performs_one_scoped_get_without_financial_or_credential_write(monkeypatch):
    import httpx
    import respx
    from unittest.mock import AsyncMock
    from salla_integration import service
    configure(monkeypatch)
    db = Database()
    ensure = AsyncMock(return_value="fixture-access")
    monkeypatch.setattr(service, "ensure_fresh_access_token", ensure)
    with respx.mock:
        route = respx.get(service.SALLA_API_BASE + "/transactions",
                          params={"order_id": "98765", "page": 1}).mock(
            return_value=httpx.Response(200, json={"success": True, "data": []}))
        result = asyncio.run(service.call_salla(
            db, OWNER, "GET", "/transactions", params={"order_id": "98765", "page": 1}))
    assert result == {"success": True, "data": []}
    assert route.call_count == 1 and ensure.await_count == 1
    assert db.salla_integrations.updates == []


def test_transport_discards_a_result_if_owner_is_revoked_during_read(monkeypatch):
    import httpx
    import respx
    from unittest.mock import AsyncMock
    from salla_integration import service
    configure(monkeypatch)
    db = Database()
    monkeypatch.setattr(service, "ensure_fresh_access_token", AsyncMock(return_value="fixture-access"))
    def revoke(request):
        db.users.rows[0]["disabled"] = True
        return httpx.Response(200, json={"data": ["PRIVATE SOURCE"]})
    with respx.mock:
        route = respx.get(service.SALLA_API_BASE + "/transactions").mock(side_effect=revoke)
        with pytest.raises(service.SallaError) as caught:
            asyncio.run(service.call_salla(db, OWNER, "GET", "/transactions", params={"order_id": "98765"}))
    assert caught.value.status_code == 403 and "PRIVATE" not in str(caught.value)
    assert route.call_count == 1 and db.salla_integrations.updates == []


def test_transport_rechecks_configuration_after_oauth_before_sending(monkeypatch):
    from unittest.mock import AsyncMock, Mock
    from salla_integration import service
    configure(monkeypatch)
    db = Database()
    async def changed(*args, **kwargs):
        configure(monkeypatch, nonce="b" * 32)
        return "fixture-access"
    ensure = AsyncMock(side_effect=changed)
    client = Mock(side_effect=AssertionError("changed grant reached HTTP"))
    monkeypatch.setattr(service, "ensure_fresh_access_token", ensure)
    monkeypatch.setattr(service.httpx, "AsyncClient", client)
    with pytest.raises(service.SallaError) as caught:
        asyncio.run(service.call_salla(db, OWNER, "GET", "/transactions", params={"order_id": "98765"}))
    assert caught.value.status_code == 403
    ensure.assert_awaited_once()
    client.assert_not_called()


@pytest.mark.parametrize("status,payload", [
    (403, {"message": "Forbidden"}),
    (401, {"message": "Token does not have required scope transactions.read"}),
])
@pytest.mark.parametrize("rotate_before_denial", [False, True])
def test_transport_endpoint_denial_is_saved_and_future_replicas_stop_before_oauth(monkeypatch, status, payload, rotate_before_denial):
    import httpx
    import respx
    from unittest.mock import AsyncMock
    from salla_integration import service
    configure(monkeypatch)
    db = Database()
    ensure = AsyncMock(return_value="fixture-access")
    monkeypatch.setattr(service, "ensure_fresh_access_token", ensure)
    def denied(request):
        if rotate_before_denial:
            db.salla_integrations.rows[0]["token_revision"] += 1
        return httpx.Response(status, json=payload)
    with respx.mock:
        route = respx.get(service.SALLA_API_BASE + "/transactions").mock(
            side_effect=denied)
        for _ in range(2):
            with pytest.raises(service.SallaError) as caught:
                asyncio.run(service.call_salla(db, OWNER, "GET", "/transactions", params={"order_id": "98765"}))
            assert caught.value.status_code == 403 and caught.value.needs_reauth is False
    assert route.call_count == 1 and ensure.await_count == 1
    assert db.salla_integrations.rows[0]["status"] == "connected"
    assert len(db.salla_integrations.updates) == 1
