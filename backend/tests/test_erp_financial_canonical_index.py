"""Portable index-selection contracts; real ambiguity is proved separately in Mongo."""
import asyncio
from copy import deepcopy
import logging
from types import SimpleNamespace

from pymongo.errors import OperationFailure
import pytest

from erp_order_source.financial_order_service import MongoCanonicalOrderReader, ORDER_INDEX
from erp_order_source.service import SourceUnavailable


PRIVATE = "synthetic-private-exception-query-or-credential"
DEFAULT_INDEX = "user_id_1_order_number_1"


class Cursor:
    def __init__(self, rows):
        self.rows = rows

    async def to_list(self, *, length):
        assert length == 2
        return deepcopy(self.rows)


class Collection:
    def __init__(self, indexes, *, rows=None, metadata_error=None, aggregate_error=None):
        self.indexes = indexes
        self.rows = [{"_id": "synthetic-order", "source": {"order_number": "60002"}}] if rows is None else rows
        self.metadata_error, self.aggregate_error = metadata_error, aggregate_error
        self.hints, self.metadata_reads = [], 0

    async def index_information(self, *, session=None, comment=None):
        # Actual Motor/PyMongo signature: maxTimeMS is not accepted here.
        self.metadata_reads += 1
        if self.metadata_error:
            raise self.metadata_error
        return deepcopy(self.indexes)

    def aggregate(self, pipeline, *, hint, maxTimeMS, allowDiskUse):
        self.hints.append(hint)
        assert type(hint) is str, "existing_index_name_required"
        assert pipeline[0] == {"$match": {"user_id": "synthetic-owner", "order_number": "60002"}}
        assert pipeline[1] == {"$limit": 2}
        assert maxTimeMS == 1500 and allowDiskUse is False
        if self.aggregate_error:
            raise self.aggregate_error
        return Cursor(self.rows)


def read(collection):
    return asyncio.run(MongoCanonicalOrderReader(SimpleNamespace(unified_orders=collection)).read(
        "synthetic-owner", "60002"))


def documented_indexes():
    return {DEFAULT_INDEX: {"key": ORDER_INDEX, "unique": True}, "uo_num": {"key": ORDER_INDEX}}


def test_two_documented_existing_indexes_are_addressed_by_unique_index_name():
    collection = Collection(documented_indexes())
    assert read(collection) == {"order_number": "60002"}
    assert collection.hints == [DEFAULT_INDEX]
    assert collection.metadata_reads == 1


def test_selection_is_deterministic_and_rechecks_metadata_before_each_read():
    indexes = {"z_valid": {"key": ORDER_INDEX}, "a_valid": {"key": ORDER_INDEX}}
    collection = Collection(indexes)
    reader = MongoCanonicalOrderReader(SimpleNamespace(unified_orders=collection))
    async def scenario():
        await reader.read("synthetic-owner", "60002")
        collection.indexes = dict(reversed(list(indexes.items())))
        await reader.read("synthetic-owner", "60002")
    asyncio.run(scenario())
    assert collection.hints == ["a_valid", "a_valid"]
    assert collection.metadata_reads == 2


def test_suitable_existing_nonunique_index_is_allowed_but_duplicate_rows_are_not():
    collection = Collection({"uo_num": {"key": ORDER_INDEX}})
    assert read(collection) == {"order_number": "60002"}
    assert collection.hints == ["uo_num"]
    collection.rows *= 2
    with pytest.raises(SourceUnavailable):
        read(collection)


@pytest.mark.parametrize("spec", [
    {"key": ORDER_INDEX, "hidden": True},
    {"key": ORDER_INDEX, "sparse": True},
    {"key": ORDER_INDEX, "partialFilterExpression": {}},
    {"key": ORDER_INDEX, "partialFilterExpression": {"user_id": {"$exists": True}}},
    {"key": ORDER_INDEX, "collation": {"locale": "en", "strength": 2}},
    {"key": ORDER_INDEX, "collation": "simple"},
    {"key": ORDER_INDEX, "expireAfterSeconds": 60},
    {"key": list(reversed(ORDER_INDEX))},
    {"key": ORDER_INDEX + [("other", 1)]},
    {"key": [("user_id", 1), ("order_number", -1)]},
])
def test_unsuitable_indexes_never_fall_back_to_an_aggregate_or_collection_scan(spec):
    collection = Collection({"unusable": spec})
    with pytest.raises(SourceUnavailable):
        read(collection)
    assert collection.hints == []


@pytest.mark.parametrize("indexes", [{}, {str(i): {"key": ORDER_INDEX} for i in range(65)}, []])
def test_missing_or_over_capacity_index_metadata_is_rejected_without_reading_business_rows(indexes):
    collection = Collection(indexes)
    with pytest.raises(SourceUnavailable):
        read(collection)
    assert collection.hints == []


@pytest.mark.parametrize("stage", ["metadata", "aggregate"])
def test_runtime_diagnostics_are_closed_and_do_not_include_exception_text_or_query(stage, caplog):
    error = OperationFailure(PRIVATE, code=27, details={"errmsg": PRIVATE, "query": PRIVATE})
    collection = Collection(documented_indexes(), **{stage + "_error": error})
    with caplog.at_level(logging.WARNING), pytest.raises(SourceUnavailable):
        read(collection)
    assert "stage=canonical_" + ("index_metadata" if stage == "metadata" else "aggregate") in caplog.text
    assert "exception_class=OperationFailure code=27" in caplog.text
    assert PRIVATE not in caplog.text
    assert "synthetic-owner" not in caplog.text and "60002" not in caplog.text


def test_index_metadata_has_a_supported_api_and_explicit_deadline(monkeypatch, caplog):
    async def deadline(awaitable, *, timeout):
        assert timeout == 1.5
        awaitable.close()
        raise TimeoutError(PRIVATE)
    monkeypatch.setattr(asyncio, "wait_for", deadline)
    collection = Collection(documented_indexes())
    with caplog.at_level(logging.WARNING), pytest.raises(SourceUnavailable):
        read(collection)
    assert "stage=canonical_index_metadata exception_class=TimeoutError code=None" in caplog.text
    assert PRIVATE not in caplog.text and collection.hints == []


def test_metadata_cancellation_propagates_without_logging_or_aggregate(caplog):
    collection = Collection(documented_indexes(), metadata_error=asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        read(collection)
    assert collection.hints == [] and caplog.text == ""


@pytest.mark.parametrize("rows,expected", [([], None), ([{"source": None}], "rejected")])
def test_absence_remains_absence_and_oversized_projection_remains_unavailable(rows, expected):
    collection = Collection(documented_indexes(), rows=rows)
    if expected == "rejected":
        with pytest.raises(SourceUnavailable):
            read(collection)
    else:
        assert read(collection) is None
