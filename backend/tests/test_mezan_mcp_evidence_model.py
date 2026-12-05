"""Resume and publish tests on isolated real Mongo, with no source writes."""
from copy import deepcopy
import json
import pytest
import pytest_asyncio

from tests.test_mezan_mcp_finance_read import h, OWNER, payload, error, records
from tests.test_google_ads_management import mongo_uri
from mezan_mcp import finance_evidence_model as model
from mezan_mcp import finance_read as reads
from operational_balance_store import initial
import operational_finance_read_model as budgets


@pytest_asyncio.fixture
async def evidence(h, monkeypatch):
    monkeypatch.setenv("MEZAN_FINANCE_EVIDENCE_READ_MODEL_ENABLED","true")
    monkeypatch.setattr(model,"INTERVAL",0)
    monkeypatch.setattr(budgets,"resource_sample",lambda:10000000)
    return h


async def complete(h):
    for _ in range(100):
        result = await model.build_once(h.db)
        if result == "updated":
            return
        assert result in {"progress","cleanup","revision_restarted"}, (
            result, await h.db[model.COLLECTION].find_one({"_id":OWNER}))
    pytest.fail("evidence did not complete")


@pytest.mark.asyncio
@pytest.mark.parametrize("fmt",["inline","paged","packed","audit"])
async def test_resume_current_only_and_read_only(evidence, monkeypatch, fmt):
    h=evidence
    state=deepcopy(h.state)
    if fmt=="paged":
        from operational_state_pages import prepare
        stored,pages=prepare(OWNER,initial(OWNER),initial(OWNER),state,5000)
    elif fmt=="packed":
        from operational_balance_archive import compact_financial_snapshot
        stored,pages=compact_financial_snapshot(state,1000000),[]
    elif fmt=="audit":
        import operational_balance_archive as archive
        state["movements"]=[]
        monkeypatch.setattr(archive,"PAGE_TARGET",2048)
        stored,pages=archive.prepare(OWNER,initial(OWNER),initial(OWNER),state,5000)
    else:
        stored,pages=state,[]
    await h.db[reads.STATES].replace_one({"_id":OWNER},stored)
    if pages:
        await h.db[reads.PAGES].insert_many(pages)
    before=await records(h.db)
    assert not payload(await h.call())["snapshot_complete"]
    assert await model.build_once(h.db)=="progress"
    assert error(await h.call("records",section="openings",expected_revision=7))=="finance_mcp_evidence_snapshot_not_current"
    checkpoint=(await h.db[model.COLLECTION].find_one({"_id":OWNER}))["staging"]
    assert checkpoint["section_index"]==1
    await complete(h)
    manifest=payload(await h.call())
    assert manifest["snapshot_complete"] and manifest["revision"]==7
    assert manifest["native_exported_sections_integrity_verified"] and not manifest["native_logical_state_verified"]
    saved=(await h.db[model.COLLECTION].find_one({"_id":OWNER}))["ready"]
    assert saved["generation"]==checkpoint["generation"]
    now=await records(h.db)
    assert {k:v for k,v in now.items() if k not in {model.COLLECTION,model.PAGES}}==before
    opening=payload(await h.call("records",section="openings",expected_revision=7))["records"][0]["value"]
    assert opening["amount"]=="9007199254740993.01"
    audit=payload(await h.call("records",section="reconciliation_audit",expected_revision=7,limit=50))
    assert len(audit["records"])==41
    data=payload(await h.call("records",section="movements",expected_revision=7,offset=20 if fmt!="audit" else 0,limit=50))
    assert len(data["records"])==(50 if fmt!="audit" else 0)
    assert "private@example.test" not in json.dumps(data["records"]) and "secret" not in json.dumps(data["records"])
    assert await records(h.db)==now
    await h.db[reads.STATES].update_one({"_id":OWNER},{"$inc":{"revision":1}})
    assert not payload(await h.call())["snapshot_complete"]
    assert error(await h.call("records",section="openings",expected_revision=7))=="finance_mcp_revision_changed"


@pytest.mark.asyncio
async def test_duplicate_movement_across_slices_rejected(evidence):
    h=evidence
    state=deepcopy(h.state)
    state["movements"][30]["id"]=state["movements"][0]["id"]
    await h.db[reads.STATES].replace_one({"_id":OWNER},state)
    for _ in range(10):
        if await model.build_once(h.db)=="failed":
            break
    else:
        pytest.fail("duplicate movement accepted")
    status=payload(await h.call())
    assert not status["snapshot_complete"]
    assert status["last_error_code"]=="finance_mcp_movement_identity_invalid"


@pytest.mark.asyncio
async def test_rehashed_private_cache_page_is_rejected(evidence):
    h=evidence
    await complete(h)
    ready=(await h.db[model.COLLECTION].find_one({"_id":OWNER}))["ready"]
    query={"_id":model.key(OWNER,ready["generation"],"movements",0)}
    page=await h.db[model.PAGES].find_one(query)
    page["rows"][0]["value"]["notes"]="private@example.test"
    await h.db[model.PAGES].update_one(query,{"$set":{"rows":page["rows"],"content_sha256":model.digest(page["rows"])}})
    assert error(await h.call("records",section="movements",expected_revision=7))=="finance_mcp_evidence_page_invalid"


@pytest.mark.asyncio
async def test_burst_persists_each_slice_and_uses_one_claim(evidence, monkeypatch):
    h = evidence
    original = model.source_batch
    checkpoints = []
    async def observed(db, owner, revision, staging, deadline):
        live = await db[model.COLLECTION].find_one({"_id": owner})
        assert live["staging"] == staging
        checkpoints.append((live["build_token"], staging["section_index"], staging["offset"]))
        return await original(db, owner, revision, staging, deadline)
    monkeypatch.setattr(model, "source_batch", observed)
    before = await records(h.db)
    assert await model.build_once(h.db, max_slices=4) == "progress"
    assert len(checkpoints) == 4
    assert len({token for token, _, _ in checkpoints}) == 1
    assert [pair[1:] for pair in checkpoints] == [(0,0),(1,0),(1,25),(1,50)]
    saved = await h.db[model.COLLECTION].find_one({"_id": OWNER})
    assert saved["staging"]["section_index"] == 1 and saved["staging"]["offset"] == 75
    assert saved["build_metrics"]["slices_completed"] == 4
    assert saved["build_metrics"]["records_processed"] == 76
    assert not payload(await h.call())["snapshot_complete"]
    assert error(await h.call("records",section="movements",expected_revision=7)) == "finance_mcp_evidence_snapshot_not_current"
    await complete(h)
    assert payload(await h.call())["snapshot_complete"]
    after = await records(h.db)
    assert {k:v for k,v in after.items() if k not in {model.COLLECTION,model.PAGES}} == before


@pytest.mark.asyncio
async def test_burst_failure_resumes_from_last_durable_page(evidence, monkeypatch):
    h = evidence
    original = model.source_batch
    count = 0
    async def interrupted(*args, **kwargs):
        nonlocal count
        count += 1
        if count == 3:
            reads.fail("test_interruption", 503)
        return await original(*args, **kwargs)
    monkeypatch.setattr(model, "source_batch", interrupted)
    assert await model.build_once(h.db, max_slices=4) == "failed"
    saved = await h.db[model.COLLECTION].find_one({"_id": OWNER})
    assert saved["staging"]["section_index"] == 1 and saved["staging"]["offset"] == 25
    assert not payload(await h.call())["snapshot_complete"]
    monkeypatch.setattr(model, "source_batch", original)
    await complete(h)
    data = payload(await h.call("records",section="movements",expected_revision=7,limit=50))
    assert [row["index"] for row in data["records"]] == list(range(50))
    assert len({row["erpnext_source_key"] for row in data["records"]}) == 50


@pytest.mark.asyncio
async def test_burst_abandons_revision_that_changes_between_pages(evidence, monkeypatch):
    h = evidence
    original = model.source_batch
    count = 0
    async def changed(*args, **kwargs):
        nonlocal count
        count += 1
        result = await original(*args, **kwargs)
        if count == 2:
            await h.db[reads.STATES].update_one({"_id":OWNER},{"$inc":{"revision":1}})
        return result
    monkeypatch.setattr(model, "source_batch", changed)
    assert await model.build_once(h.db, max_slices=4) == "failed"
    saved = await h.db[model.COLLECTION].find_one({"_id":OWNER})
    assert saved["staging"]["revision"] == 7 and saved["staging"]["section_index"] == 1
    assert not payload(await h.call())["snapshot_complete"]
    monkeypatch.setattr(model, "source_batch", original)
    await complete(h)
    assert payload(await h.call())["revision"] == 8


@pytest.mark.asyncio
async def test_movement_page_persists_private_preparatory_fragment_not_mcp_output(evidence):
    h = evidence
    from mezan_mcp.finance_projection import alias
    await complete(h)
    ready = (await h.db[model.COLLECTION].find_one({"_id":OWNER}))["ready"]
    page = await h.db[model.PAGES].find_one({"_id":model.key(OWNER,ready["generation"],"movements",0)})
    fragment = page["report_fragment"]
    assert fragment["supported"] and fragment["count"] == 25
    assert fragment["allocations"] == [{"obligation_ref":alias(OWNER,"obligation-1"),"amount":"300.25"}]
    assert page["report_fragment_sha256"] == model.digest(fragment)
    assert "private@example.test" not in json.dumps(fragment)
    public = payload(await h.call("records",section="movements",expected_revision=7,limit=25))
    assert "report_fragment" not in json.dumps(public)
    section = next(s for s in ready["sections"] if s["section"] == "movements")
    count = section["records"]
    from mezan_mcp.finance_report_fragments import reduce_slice
    expected = None
    for offset in range(0, count, model.PAGE_SIZE):
        stored = await h.db[model.PAGES].find_one(
            {"_id": model.key(OWNER, ready["generation"], "movements", offset // model.PAGE_SIZE)})
        expected = reduce_slice([stored["report_fragment"]], offset=offset, previous=expected)
    assert expected["next_offset"] == count
    assert stored["final_allocations"] == expected
    assert stored["final_allocations_sha256"] == model.digest(expected)
    last = payload(await h.call("records", section="movements", expected_revision=7,
                                offset=offset, limit=model.PAGE_SIZE))
    assert "final_allocations" not in json.dumps(last)


@pytest.mark.asyncio
@pytest.mark.parametrize("storage", ["paged", "packed", "inline"])
async def test_provider_fee_children_resume_by_order_and_parent_does_not_decode_map(evidence, storage):
    from mezan_mcp import finance_archive_batches as batches
    from mezan_mcp.finance_projection import alias
    from operational_balance_archive import compact_financial_snapshot
    from operational_state_pages import PAGED, prepare
    import time
    h = evidence
    state = deepcopy(h.state)
    # Paged case exceeds the 13,214,044-byte production fee input group.
    size = 205_000 if storage == "paged" else 8000
    orders = {str(i): {"currency":"SAR", "confirmed":str(i), "note":"x"*size}
              for i in range(67)}
    state["engine"]["provider_fee_inputs"] = {"orders":orders,"policies":[],"source_mode":"legacy_settings"}
    stored, pages = state, []
    if storage == "paged":
        stored, pages = prepare(OWNER, initial(OWNER), initial(OWNER), state, 1024 * 1024)
        assert stored[PAGED]["fields"]["engine.provider_fee_inputs"]["size"] > 13_214_044
    elif storage == "packed":
        stored = compact_financial_snapshot(state, 1024 * 1024)
        from operational_balance_archive import SNAPSHOT
        assert "provider_fee_inputs" in stored[SNAPSHOT]["fields"]
    await h.db[reads.STATES].replace_one({"_id":OWNER}, stored)
    if pages:
        await h.db[reads.PAGES].insert_many(pages)
    parent = {"section_index":model.NAMES.index("provider_fees"),"offset":0}
    part,_ = await model.source_batch(h.db, OWNER, 7, parent, time.monotonic()+8)
    assert part["done"]
    marker = next(r for r in part["records"] if r.get("nested_section") == "provider_fee_orders")
    assert marker == {"key_ref":alias(OWNER,"orders"),"value":None,"nested_section":"provider_fee_orders"}
    model.validate_rows("provider_fees",part["records"],0)
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as rejected:
        model.validate_rows("facts", [marker], 0)
    assert rejected.value.detail["code"] == "finance_mcp_evidence_page_invalid"
    checkpoint={"section_index":model.NAMES.index("provider_fee_orders"),"offset":0}
    found=[]
    for _ in range(4):
        part,_ = await model.source_batch(h.db, OWNER, 7, checkpoint, time.monotonic()+12)
        assert 0 < len(part["records"]) <= batches.PAGE_ROWS
        assert part.get("metrics",{}).get("native_decoded_bytes",0) <= batches.MAX_BATCH_BYTES
        assert all(set(r["value"]) == {"currency","confirmed"} for r in part["records"])
        found += [(r["key_ref"], r["value"]["confirmed"]) for r in part["records"]]
        checkpoint = {**checkpoint,"offset":part["next_offset"],"cursor":part["cursor"],
                      "packet_index":part.get("packet_index")}
        if part["done"]:
            break
    assert len(found) == 67 and found == [(alias(OWNER,str(i)),str(i)) for i in range(67)]


@pytest.mark.asyncio
@pytest.mark.parametrize("storage", ["inline", "paged", "packed", "tiny_leaves"])
async def test_native_order_join_resumes_and_fences(evidence, storage):
    from decimal import Decimal
    from fastapi import HTTPException
    from mezan_mcp import finance_order_pages as join
    from mezan_mcp.finance_projection import alias
    from operational_balance_archive import compact_financial_snapshot
    from operational_state_pages import prepare
    h = evidence
    state = deepcopy(h.state)
    # Only two of the four pages contain this order. Positions are not adjacent.
    oid = "sensitive-test-order"
    mark = "PII-DO-NOT-PERSIST"
    engine = state["engine"]
    engine["facts"] = {"capture:fixture:"+str(i): {"evidence":{"order_id":oid if i in {4,8,66} else "other"},
                        "provider":"tamara","amount":"1.27","note":mark*150} for i in range(80)}
    engine["obligations"] = {"provider:"+oid+":tamara":{"id":"provider:"+oid+":tamara",
                             "kind":"provider","party_id":"tamara","confirmed":"3.81"},
                             "credit:provider:"+oid:{"id":"credit:provider:"+oid,"kind":"provider",
                             "party_id":"tamara","derived_credit":True}}
    engine["provider_fee_inputs"] = {"orders":{oid:{"currency":"SAR","payment":{"provider":"tamara","gross":"3.81"}}}}
    stored, pages = state, []
    if storage in {"paged", "tiny_leaves"}:
        stored, pages = prepare(OWNER, initial(OWNER), initial(OWNER), state,
                                5000 if storage == "tiny_leaves" else 64*1024)
    elif storage == "packed":
        stored = compact_financial_snapshot(state, 1000000)
    await h.db[reads.STATES].replace_one({"_id":OWNER},stored)
    if pages:
        await h.db[reads.PAGES].insert_many(pages)
    for _ in range(100):
        built = await model.build_once(h.db, max_slices=4)
        if built == "updated":
            break
        status = await h.db[model.COLLECTION].find_one({"_id":OWNER})
        if storage == "tiny_leaves" and built == "failed":
            assert status["last_error_code"] == "finance_mcp_archive_batch_page_capacity"
            assert status.get("ready") is None
            return
        assert built == "progress", (status.get("last_error_code"), status["staging"]["section_index"], status["staging"]["offset"])
    else:
        pytest.fail("index incomplete")
    assert storage != "tiny_leaves"
    ref = alias(OWNER, oid)
    seen = []
    def visit(key, row):
        seen.append((key, Decimal(row["amount"])))
    first = await join.visit_order(h.db,h.identity,7,ref,"facts",visit)
    assert first["next_after"] == 0 and first["visited"] == 2
    with pytest.raises(HTTPException):
        await join.visit_order(h.db,h.identity,7,ref,"facts",visit,after=0,generation="0"*32)
    last = await join.visit_order(h.db,h.identity,7,ref,"facts",visit,after=0,generation=first["generation"])
    assert last["next_after"] is None and last["visited"] == 1
    assert [k for k,_ in seen] == ["capture:fixture:"+str(i) for i in (4,8,66)]
    assert sum(v for _,v in seen) == Decimal("3.81")
    fees, claims = [], []
    await join.visit_order(h.db,h.identity,7,ref,"provider_fee_orders",lambda k,v:fees.append(v["payment"]["gross"]))
    await join.visit_order(h.db,h.identity,7,ref,"obligations",lambda k,v:claims.append(v["confirmed"]))
    assert fees == claims == ["3.81"]
    public = payload(await h.call("records",section="facts",expected_revision=7))
    assert "report_order" not in json.dumps(public) and oid not in json.dumps(public)
    for page in await h.db[model.PAGES].find({"report_order_refs":ref}).to_list(length=10):
        assert mark not in repr(page) and oid not in repr(page) and "_native_pairs" not in page
    pointer = (await join.for_order(h.db,h.identity,7,ref,"facts"))["pages"][-1]
    assert pointer["positions"] == [66]
    await h.db[model.PAGES].update_one({"_id":model.key(OWNER,first["generation"],"facts",2)},
                                         {"$set":{"report_order_cursor":300}})
    with pytest.raises(HTTPException) as bad:
        await join.for_order(h.db,h.identity,7,ref,"facts",after=0,generation=first["generation"])
    assert bad.value.detail["code"] == "finance_mcp_report_order_page_invalid"
    await h.db[reads.STATES].update_one({"_id":OWNER},{"$inc":{"revision":1}})
    with pytest.raises(HTTPException) as stale:
        await join.for_order(h.db,h.identity,7,ref,"facts")
    assert stale.value.detail["code"] == "finance_mcp_revision_changed"
