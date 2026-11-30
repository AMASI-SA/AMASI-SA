"""Actual Mongo CAS/replay evidence for the lossless overflow representation."""
import asyncio
from copy import deepcopy
from decimal import Decimal

import pytest
from fastapi import HTTPException
from pymongo.errors import AutoReconnect

import operational_balance_store as store
from operational_balance_archive import AUDIT_PAGES
from operational_balance_service import create_movement, report
from operational_financial_position_state import read_financial_position_state
from operational_party_projection_state import directory_cash_positions
from operational_state_pages import PAGED, read_view
from test_operational_balance_integration import NOW, movement, run, started
from test_operational_balance_overflow_roundtrip import noise


@pytest.fixture(autouse=True)
def enable_reviewed_page_writes(monkeypatch):
    monkeypatch.setenv("OPERATIONAL_STATE_PAGES_WRITE_ENABLED", "true")


def test_repeated_growth_replays_once_and_preserves_bank_and_projected_reports(monkeypatch):
    monkeypatch.setattr(store, "MAX_STATE_BYTES", 8_000)

    async def scenario(db):
        await started(db)
        commands = [dict(movement(), request_id=f"growth-{i:04d}", amount="1.00", note=p)
                    for i, p in enumerate(noise(48, 300))]
        results = [await create_movement(db, "owner", "owner", command, clock=NOW) for command in commands]
        raw = await db[store.STATES].find_one({"_id": "owner"})
        assert "movements" in raw[PAGED]["fields"]
        before = await store.read(db, "owner")
        replayed = await asyncio.gather(*(create_movement(db, "owner", "owner", commands[-1], clock=NOW)
                                          for _ in range(3)))
        assert replayed == [results[-1]] * 3
        assert await store.read(db, "owner") == before
        assert len(before["movements"]) == 48
        expected = Decimal("952.00")  # Independent: initial 1000 minus forty-eight one-riyal payments.
        full = report(before)
        assert next(p for p in full["parties"] if p["party_type"] == "bank" and p["party_id"] == "bank")["actual"] == "952.00"
        financial = await read_financial_position_state(db, "owner")
        assert report(financial) == full
        projection = {"_id": 0, "movements.id": 1, "movements.amount": 1}
        selected = await read_view(db, {"_id": "owner", "owner_id": "owner"}, projection)
        assert selected == {"movements": [{"id": row["id"], "amount": row["amount"]} for row in before["movements"]]}
        cash = await directory_cash_positions(db, "owner", "bank", [
            {"id": "bank", "currency": "SAR", "access": {"balance": True}}])
        assert cash[("bank", "bank", "SAR")]["actual"] == expected
        assert await db.general_ledger.count_documents({}) == 0
        # Distinct writers race on the same paged revision: neither payment
        # may be lost, and a committed replay must use its stored receipt.
        other = [dict(movement(), request_id='distinct-' + str(i), amount=amount)
                 for i, amount in enumerate(('1.00', '2.00'))]
        await asyncio.gather(*(create_movement(db, 'owner', 'owner', command, clock=NOW)
                              for command in other))
        after = await store.read(db, 'owner')
        assert len(after['movements']) == 50
        assert report(after)['summary']['actual_liquidity'] == '949.00'
        import operational_balance_service as service
        async def must_replay(*args, **kwargs):
            pytest.fail('A committed paged receipt must not enter the money callback')
        with monkeypatch.context() as patch:
            patch.setattr(service, 'mutate', must_replay)
            await create_movement(db, 'owner', 'owner', other[0], clock=NOW)
        # A reader which already obtained the previous root can still finish.
        from operational_balance_archive import unpack
        assert await unpack(db, 'owner', raw) == before

    run(scenario)


def test_failed_page_staging_never_commits_money_and_same_command_recovers_once(monkeypatch):
    monkeypatch.setattr(store, "MAX_STATE_BYTES", 8_000)

    async def scenario(db):
        await started(db)
        async def fill(state):
            state["audit"].extend({"id": f"old-{i}", "proof": text} for i, text in enumerate(noise(24)))
        await store.mutate(db, "owner", fill)
        before = await store.read(db, "owner")
        head = await db[store.STATES].find_one({"_id": "owner"})
        original_stage = store.stage_pages
        async def interrupted(database, pages):
            assert pages
            await original_stage(database, pages[:1])
            raise AutoReconnect("injected interruption before owner CAS")
        command = dict(movement(), request_id="recover-same-command", amount="1.00")
        with monkeypatch.context() as patch:
            patch.setattr(store, "stage_pages", interrupted)
            with pytest.raises(AutoReconnect):
                await create_movement(db, "owner", "owner", command, clock=NOW)
        assert await db[store.STATES].find_one({"_id": "owner"}) == head
        assert await store.read(db, "owner") == before
        first, second = await asyncio.gather(*(create_movement(db, "owner", "owner", command, clock=NOW)
                                               for _ in range(2)))
        assert first == second
        after = await store.read(db, "owner")
        assert len(after["movements"]) == 1
        assert report(after)["summary"]["actual_liquidity"] == "999.00"
        assert await db.general_ledger.count_documents({}) == 0

    run(scenario)


def test_corrupt_page_blocks_reports_and_writers_before_a_financial_commit(monkeypatch):
    monkeypatch.setattr(store, "MAX_STATE_BYTES", 8_000)

    async def scenario(db):
        await started(db)
        async def fill(state):
            state["movements"].extend({"id": f"old-{i}", "proof": text} for i, text in enumerate(noise(24)))
        await store.mutate(db, "owner", fill)
        original = await db[store.STATES].find_one({"_id": "owner"})
        page = await db[AUDIT_PAGES].find_one({"kind": "state_leaf_v1", "owner_id": "owner"})
        await db[AUDIT_PAGES].update_one({"_id": page["_id"]}, {"$set": {"data": b"invalid"}})
        for action in (lambda: store.read(db, "owner"), lambda: read_financial_position_state(db, "owner")):
            with pytest.raises(HTTPException) as failure:
                await action()
            assert failure.value.status_code == 503
        async def must_not_run(state):
            pytest.fail("Storage must be verified before a financial callback")
        with pytest.raises(HTTPException):
            await store.mutate(db, "owner", must_not_run)
        assert await db[store.STATES].find_one({"_id": "owner"}) == original

    run(scenario)


def test_financial_report_checks_audit_root_without_fetching_full_history(monkeypatch):
    monkeypatch.setattr(store, 'MAX_STATE_BYTES', 8000)
    async def scenario(db):
        await started(db)
        async def fill(state):
            state['engine']['audit'] = [{'id': 'old-event', 'proof': ''.join(noise(24))}]
        await store.mutate(db, 'owner', fill)
        raw = await db[store.STATES].find_one({'_id': 'owner'})
        assert 'engine.audit' in raw[PAGED]['fields']
        page = await db[AUDIT_PAGES].find_one({'path': 'engine.audit', 'kind': 'state_leaf_v1'})
        await db[AUDIT_PAGES].update_one({'_id': page['_id']}, {'$set': {'data': b'unreadable audit history'}})
        financial = await read_financial_position_state(db, 'owner')
        assert report(financial)['summary']['actual_liquidity'] == '1000.00'
        assert 'audit' not in financial['engine']
        with pytest.raises(HTTPException) as rejected:
            await store.read(db, 'owner')
        assert rejected.value.status_code == 503
        assert await db[store.STATES].find_one({'_id': 'owner'}) == raw
    run(scenario)


def test_notification_queue_can_be_drained_without_reading_external_financial_history(monkeypatch):
    import employee_finance_notifications as notices
    from operational_state_pages import hydrate
    monkeypatch.setattr(store, "MAX_STATE_BYTES", 8_000)

    async def scenario(db):
        await started(db)
        async def fill(state):
            state["requests"]["old-receipt"] = {"hash": "existing", "result": {"proof": "".join(noise(30))}}
            state[notices.PENDING] = [{"id": "fn_" + store.digest(["queue", i]), "merchant_id": "owner",
                                       "recipient_id": "recipient", "body": p} for i, p in enumerate(noise(24))]
            state[notices.PENDING_ACTIVE] = True
        await store.mutate(db, "owner", fill)
        before = await db[store.STATES].find_one({"_id": "owner"})
        assert "requests" in before[PAGED]["fields"] and notices.PENDING in before[PAGED]["fields"]
        financial = await db[AUDIT_PAGES].find_one({"path": "requests", "kind": "state_leaf_v1"})
        await db[AUDIT_PAGES].update_one({"_id": financial["_id"]}, {"$set": {"data": b"deliberately unreadable"}})
        assert await notices._drain_committed_intents(db) == notices.BATCH_SIZE
        after = await db[store.STATES].find_one({"_id": "owner"})
        assert after[PAGED]["fields"]["requests"] == before[PAGED]["fields"]["requests"]
        assert after["revision"] == before["revision"] + 1
        assert after["openings"] == before["openings"]
        queue = await hydrate(db, "owner", after, selected={notices.PENDING})
        assert len(queue[notices.PENDING]) == 24 - notices.BATCH_SIZE
        assert await db[notices.NOTICES].count_documents({}) == notices.BATCH_SIZE
        assert await db.general_ledger.count_documents({}) == 0

    run(scenario)


def test_a_legacy_actor_request_stays_bound_to_its_original_owner_after_paging(monkeypatch):
    from operational_state_pages import legacy_claim_key

    async def scenario(db):
        await started(db)
        async def legacy(state):
            state["movements"].append({**movement(), "id": "committed-legacy", "actor_id": "owner",
                                       "request_id": "legacy-request", "proof": "".join(noise(24))})
        await store.mutate(db, "owner", legacy)
        monkeypatch.setattr(store, "MAX_STATE_BYTES", 8_000)
        async def retain(state):
            state["audit"].append({"id": "retention", "action": "keep_history"})
        await store.mutate(db, "owner", retain)
        head = await db[store.STATES].find_one({"_id": "owner"})
        assert "movements" in head[PAGED]["fields"]
        evidence = await db[AUDIT_PAGES].find_one({"_id": legacy_claim_key("owner", "legacy-request")})
        assert evidence["owner_id"] == "owner"
        with pytest.raises(HTTPException) as rejected:
            await create_movement(db, "other", "owner", dict(movement(), request_id="legacy-request"), clock=NOW)
        assert rejected.value.detail["code"] == "operational_request_scope_conflict"
        assert await db[store.STATES].find_one({"_id": "owner"}) == head
        assert await db[store.STATES].find_one({"_id": "other"}) is None

    run(scenario)


def test_driver_review_remains_transactional_and_replay_safe_on_paged_state(monkeypatch):
    from tests.test_operational_driver_review_mongo import run as driver_run
    from tests.test_store_delivery_noncash_review import seed, NOW as REVIEW_NOW
    import operational_driver_payment_review as review
    monkeypatch.setattr(store, "MAX_STATE_BYTES", 16_000)
    monkeypatch.setattr(review, "MAX_STATE_BYTES", 16_000)

    async def scenario(db):
        assignment, payload = await seed(db, "bank_transfer")
        async def retain(state):
            state["audit"].extend({"id": f"retained-{i}", "proof": text} for i, text in enumerate(noise(24)))
        await store.mutate(db, "owner", retain)
        before = await store.read(db, "owner")
        first = await review.review_payment(db, owner="owner", actor="owner", assignment_id=assignment,
                                            payload=payload, clock=REVIEW_NOW)
        after = await store.read(db, "owner")
        second = await review.review_payment(db, owner="owner", actor="owner", assignment_id=assignment,
                                             payload=payload, clock=REVIEW_NOW)
        assert first == second
        assert await store.read(db, "owner") == after
        assert after["audit"][:len(before["audit"])] == before["audit"]
        assert len(after["movements"]) == len(before["movements"]) + 1
        assert after["revision"] == before["revision"] + 1
        assert await db.general_ledger.count_documents({}) == 0

    driver_run(scenario)


@pytest.mark.parametrize('coverage_rows', ['valid', 'oversized', 'malformed'])
def test_actual_mongo_freshness_projection_keeps_inline_shape_and_rejects_missing_manifest(monkeypatch, coverage_rows):
    import operational_balance_archive as archive
    import operational_balance_freshness as health
    import operational_source_freshness as source_health
    from operational_entity_freshness import FIELD, MAX_ENTITIES
    from test_operational_balance_paged_format import coverage_state, encode
    from test_operational_balance_freshness import NOW as HEALTH_NOW, OWNER, sources

    async def read_sources(*args, **kwargs):
        return sources()
    monkeypatch.setattr(source_health, 'read_source_freshness', read_sources)

    async def scenario(db):
        state = coverage_state()
        if coverage_rows == 'oversized':
            state['engine'][FIELD]['rows'] *= 20
        elif coverage_rows == 'malformed':
            state['engine'][FIELD]['rows'] = {'invalid': True}
            state['engine'][FIELD]['untrusted_private_payload'] = ''.join(noise(15))
        await db[store.STATES].insert_one(state)
        expected_header = await db[store.STATES].find_one({'_id': OWNER, 'owner_id': OWNER}, health._HEADER)
        expected = await health.read_freshness(db, OWNER, OWNER, now=HEALTH_NOW)
        head, documents = encode(state)
        assert 'engine.' + FIELD in head[PAGED]['fields'] and 'requests' in head[PAGED]['fields']
        await archive.stage_pages(db, documents)
        await db[store.STATES].replace_one({'_id': OWNER}, head)
        # This unrelated historical tree is intentionally unreadable. A health
        # metadata read must neither fetch it nor weaken its integrity checks.
        unrelated = await db[AUDIT_PAGES].find_one({'owner_id': OWNER, 'path': 'requests', 'kind': 'state_leaf_v1'})
        await db[AUDIT_PAGES].update_one({'_id': unrelated['_id']}, {'$set': {'data': b'unreadable unrelated history'}})
        assert await read_view(db, {'_id': OWNER, 'owner_id': OWNER}, health._HEADER) == expected_header
        assert await health.read_freshness(db, OWNER, OWNER, now=HEALTH_NOW) == expected
        if coverage_rows == 'valid':
            assert expected['freshness']['state'] == 'stale' and len(expected['entity_coverage']['rows']) == 20
        elif coverage_rows == 'oversized':
            assert len(expected_header['engine'][FIELD]['rows']) == MAX_ENTITIES + 1
        else:
            assert expected_header['engine'][FIELD]['rows'] == {'invalid': True}
            assert expected['entity_coverage']['state'] == 'unknown'
        await db[store.STATES].update_one({'_id': OWNER}, {'$unset': {PAGED: ''}})
        for projection in (health._HEADER, {'_id': 0}, {'_id': 0, archive.SNAPSHOT: 0, 'owner_id': 0, 'revision': 0}):
            with pytest.raises(HTTPException) as rejected:
                await read_view(db, {'_id': OWNER, 'owner_id': OWNER}, projection)
            assert rejected.value.status_code == 503
        assert await db.general_ledger.count_documents({}) == 0

    run(scenario)
