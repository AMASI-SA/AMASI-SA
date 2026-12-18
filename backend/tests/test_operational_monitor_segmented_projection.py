"""Large saved queues retain every case, generation seal and atomic publication."""
import asyncio
from copy import deepcopy
from types import SimpleNamespace
import pytest

from operational_monitor_partial_candidate_bridge import publish_partial_candidates
from operational_monitor_projection_integrity import MAX_SNAPSHOT_ROWS, valid_segments
from operational_monitor_read_model import overview, section
from operational_monitor_snapshot_publisher import HEADERS, ITEMS, ProjectionConflict


def candidate(count=4507):
    return {"category":"orders", "coverage":"partial", "count":None,
        "source_reads_performed":True,"financial_posting_performed":False,
        "observed_count":count,"provenance":"synthetic-only-saved-cases",
        "findings":[{"source_id":f"source-{i:06}","reference":f"order-{i}",
                     "status":"needs_review","reason_code":"payment_source_unverified",
                     "customer_phone":"MUST-NOT-ESCAPE"} for i in range(count)]}


def matches(row, query):
    return all(row.get(k) in v["$in"] if isinstance(v,dict) and "$in" in v
               else row.get(k)==v for k,v in query.items())


class Cursor:
    def __init__(self, rows):self.rows=rows;self.offset=0;self.cap=10**9
    def sort(self, spec):
        for key,direction in reversed(spec):self.rows.sort(key=lambda r:r.get(key),reverse=direction<0)
        return self
    def skip(self,n):self.offset=n;return self
    def limit(self,n):self.cap=n;return self
    async def to_list(self,n):return deepcopy(self.rows[self.offset:self.offset+min(n,self.cap)])


class Collection:
    def __init__(self):self.rows={};self.writes=0;self.fail_segment=False
    def find(self,q,projection):return Cursor([r for r in self.rows.values() if matches(r,q)])
    async def find_one(self,q,projection=None):
        return deepcopy(next((r for r in self.rows.values() if matches(r,q)),None))
    async def update_one(self,q,update,*,upsert):
        assert set(update)=={"$setOnInsert"} and upsert is True
        self.writes+=1;self.rows.setdefault(q["_id"],deepcopy(update["$setOnInsert"]))
    async def insert_one(self,row):
        if self.fail_segment and row.get("category","").startswith("_segments:"):
            raise RuntimeError("simulated manifest write outage")
        assert row["_id"] not in self.rows
        self.writes+=1;self.rows[row["_id"]]=deepcopy(row)
    async def replace_one(self,q,row):
        if any(matches(r,q) for r in self.rows.values()):
            self.writes+=1;self.rows[row["_id"]]=deepcopy(row)
            return SimpleNamespace(matched_count=1)
        return SimpleNamespace(matched_count=0)


def database():return {HEADERS:Collection(),ITEMS:Collection()}


async def publish(db,value,expected=None):
    return await publish_partial_candidates(db,"owner",value,
        observed_at="2026-12-18T00:00:00+00:00",expected_generation=expected)


def test_every_large_queue_page_and_last_case_round_trip_without_certifying_finance():
    async def scenario():
        db=database();value=candidate()
        result=await publish(db,value)
        assert result["published"] and result["count"] is None
        assert not result["booked_effect_coverage_certified"]
        root=next(r for r in db[HEADERS].rows.values() if r["category"]=="orders")
        assert valid_segments(root)
        assert all(len(r["row_digests"])<=MAX_SNAPSHOT_ROWS for r in db[HEADERS].rows.values()
                   if r["category"].startswith("_segments:"))
        offset,ids=0,[]
        while True:
            page=await section(db,"owner","orders",offset,25,expected_generation=result["generation"])
            assert page["coverage"]=="partial" and page["count"] is None
            assert "MUST-NOT-ESCAPE" not in repr(page)
            ids.extend(r["source_id"] for r in page["items"])
            if page["next_offset"] is None:break
            offset=page["next_offset"]
        assert len(ids)==len(set(ids))==value["observed_count"]
        assert set(ids)=={r["source_id"] for r in value["findings"]}
        public=await overview(db,"owner")
        header=next(r for r in public["categories"] if r["category"]=="orders")
        assert header["observed_count"]==len(ids) and header["count"] is None
        assert "segment_digests" not in repr(public)
        assert (await publish(db,value,result["generation"]))["reason"]=="already_published"
    asyncio.run(scenario())


@pytest.mark.parametrize("corrupt",["missing_segment","changed_digest","changed_row","foreign_owner"])
def test_missing_or_changed_manifest_never_returns_an_empty_clean_page(corrupt):
    async def scenario():
        db=database();result=await publish(db,candidate(2001))
        segment=next(r for r in db[HEADERS].rows.values() if r.get("ordinal")==1)
        if corrupt=="missing_segment":del db[HEADERS].rows[segment["_id"]]
        elif corrupt=="changed_digest":segment["row_digests"][0]="f"*64
        elif corrupt=="foreign_owner":segment["owner_id"]="other"
        else:
            next(r for r in db[ITEMS].rows.values() if r["sort_key"]==2000)["reference"]="changed"
        page=await section(db,"owner","orders",expected_generation=result["generation"])
        assert page["coverage"]=="invalid_projection" and page["count"] is None and page["items"]==[]
    asyncio.run(scenario())


def test_staging_outage_keeps_prior_published_generation_and_its_rows_visible():
    async def scenario():
        db=database();old=await publish(db,candidate(2));db[HEADERS].fail_segment=True
        with pytest.raises(RuntimeError,match="outage"):
            await publish(db,candidate(2001),old["generation"])
        page=await section(db,"owner","orders",expected_generation=old["generation"])
        assert page["generation"]==old["generation"] and len(page["items"])==2
        assert page["observed_count"]==2
    asyncio.run(scenario())


def test_changed_generation_rejects_old_page_request_and_stale_publisher():
    async def scenario():
        db=database();old=await publish(db,candidate(2001));new=await publish(db,candidate(2002),old["generation"])
        page=await section(db,"owner","orders",25,25,expected_generation=old["generation"])
        assert page["coverage"]=="generation_changed" and page["items"]==[]
        writes=db[ITEMS].writes
        with pytest.raises(ProjectionConflict):await publish(db,candidate(2003),old["generation"])
        assert writes==db[ITEMS].writes
        assert (await section(db,"owner","orders"))["generation"]==new["generation"]
    asyncio.run(scenario())


def test_duplicate_case_across_segments_is_rejected_before_any_write():
    async def scenario():
        db=database();value=candidate(2001);value["findings"][-1]=value["findings"][0]
        with pytest.raises(ValueError,match="duplicated"):
            await publish(db,value)
        assert not db[HEADERS].writes and not db[ITEMS].writes
    asyncio.run(scenario())
