"""Isolated HTTP contract for the actual cached-cost GET, with MongoMock Motor.

Only the source handler, lookup, index helper, constants and router shell are
compiled. Application imports, other endpoints and repository conftest are not
executed. This is not a full-app or real-Mongo deployment test.
"""

import ast
import asyncio
import builtins
from datetime import datetime
import io
import os
from pathlib import Path
import socket
from typing import Any, Callable

from fastapi import APIRouter, Depends, FastAPI, HTTPException
import httpx
from mongomock.collection import Collection
from mongomock_motor import AsyncMongoMockClient
from pymongo import ASCENDING
import pytest


SOURCE = Path(os.environ.get(
    "AMASI_COST_READER_SOURCE",
    str(Path(__file__).resolve().parents[1] / "product_v2_details_routes.py"),
))
PRODUCTS = "mezan_products_v2"  # product_v2_routes.PRODUCTS at source 04f39db.
COST_PROFILES = "mezan_product_cost_profiles_v2"
COLLECTIONS = (
    PRODUCTS, COST_PROFILES, "mezan_product_image_profiles_v2",
    "mezan_product_image_profile_log_v2",
)
MUTATIONS = (
    "create_index", "create_indexes", "drop_index", "drop_indexes",
    "insert_one", "insert_many", "update_one", "update_many", "replace_one",
    "delete_one", "delete_many", "find_one_and_update", "find_one_and_replace",
    "find_one_and_delete", "bulk_write", "drop", "rename",
)


def _app_from_source(db, owner, blocked):
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"), filename=str(SOURCE))
    factory = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
                   and n.name == "make_product_v2_details_router")
    router_assignment = next(n for n in factory.body if isinstance(n, ast.Assign)
                             and any(isinstance(t, ast.Name) and t.id == "router"
                                     for t in n.targets))
    handler = next(n for n in factory.body if isinstance(n, ast.AsyncFunctionDef)
                   and n.name == "get_product_costs")
    router_return = factory.body[-1]
    assert isinstance(router_return, ast.Return)
    assert isinstance(router_return.value, ast.Name)
    assert router_return.value.id == "router"
    # Preserve the complete handler AST, decorator, lookup and real index helper.
    factory.body = [router_assignment, handler, router_return]
    names = {"COST_PROFILES", "IMAGE_PROFILES", "IMAGE_PROFILE_LOG"}
    nodes = [n for n in tree.body if
             (isinstance(n, ast.Assign) and any(isinstance(t, ast.Name)
              and t.id in names for t in n.targets)) or
             (isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
              and n.name in {"_product_lookup", "ensure_detail_indexes"})]
    scope = dict(Any=Any, Callable=Callable, APIRouter=APIRouter, Depends=Depends,
                 HTTPException=HTTPException, ASCENDING=ASCENDING,
                 PRODUCTS=PRODUCTS, call_salla=blocked)
    exec(compile(ast.Module(body=[*nodes, factory], type_ignores=[]),
                 str(SOURCE), "exec"), scope)

    async def current_user():
        return {"id": owner}

    app = FastAPI()
    app.include_router(scope[factory.name](db, current_user), prefix="/api")
    return app


def _request(monkeypatch, products, profiles=(), product_id="mpv2_101"):
    async def exercise():
        client = AsyncMongoMockClient()
        db = client["cost_reader_readonly_contract"]
        if products:
            await db[PRODUCTS].insert_many(products)
        if profiles:
            await db[COST_PROFILES].insert_many(profiles)

        async def snapshot():
            return {name: (await db[name].find({}).to_list(length=None),
                           await db[name].index_information())
                    for name in COLLECTIONS}

        before = await snapshot()
        attempts = []

        def blocked(*args, **kwargs):
            attempts.append("external_io")
            raise AssertionError("cached-cost GET attempted external I/O")

        original_import = builtins.__import__
        original_open, original_io_open = builtins.open, io.open

        def guarded_import(name, *args, **kwargs):
            if name.split(".")[0] in {"server", "dotenv"}:
                raise AssertionError("application/server/.env imports are forbidden")
            return original_import(name, *args, **kwargs)

        def guarded_open(original):
            def open_file(file, *args, **kwargs):
                if isinstance(file, (str, bytes, os.PathLike)):
                    name = Path(os.fsdecode(file)).name
                    if name == ".env" or name.startswith(".env."):
                        raise AssertionError(".env file reads are forbidden")
                return original(file, *args, **kwargs)
            return open_file

        try:
            # The asyncio loop already exists; ASGI transport needs no sockets.
            with monkeypatch.context() as guard:
                guard.setattr(builtins, "__import__", guarded_import)
                guard.setattr(builtins, "open", guarded_open(original_open))
                guard.setattr(io, "open", guarded_open(original_io_open))
                for name in MUTATIONS:
                    def reject(*args, _method=name, **kwargs):
                        attempts.append("database." + _method)
                        raise AssertionError("read-only GET attempted database mutation: " + _method)
                    guard.setattr(Collection, name, reject)
                for name in ("getaddrinfo", "create_connection"):
                    guard.setattr(socket, name, blocked)
                for name in ("connect", "connect_ex", "bind"):
                    guard.setattr(socket.socket, name, blocked)
                app = _app_from_source(db, "owner-a", blocked)
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://asgi.invalid",
                ) as http:
                    response = await http.get(f"/api/products-v2/{product_id}/costs")
            assert attempts == []
            return response
        finally:
            assert await snapshot() == before, "GET changed documents or indexes"
            client.close()

    return asyncio.run(exercise())


def _product(**values):
    return dict(user_id="owner-a", id="row-101", mezan_product_id="mpv2_101",
                salla_product_id="101", cost_price_from_salla=19.25,
                variants=[], **values)


def _profile(**values):
    return {"user_id": "owner-a", "salla_product_id": "101", **values}


@pytest.mark.parametrize("product_id", ["row-101", "mpv2_101", "101"])
def test_full_payload_and_lookup_aliases_are_readonly(monkeypatch, product_id):
    response = _request(monkeypatch, [_product()], [_profile(
        base_cost=12.5, variant_costs={"v-one": 0, "v-two": 4.75},
        notes="Synthetic contract fixture", updated_at=datetime(2026, 12, 26, 12),
    )], product_id)
    assert response.status_code == 200
    assert response.json() == {
        "salla_product_id": "101", "cost_price_from_salla": 19.25,
        "base_cost": 12.5, "variant_costs": {"v-one": 0, "v-two": 4.75},
        "notes": "Synthetic contract fixture", "updated_at": "2026-12-26T12:00:00",
    }


def test_missing_profile_keeps_unknown_cost_null(monkeypatch):
    response = _request(monkeypatch, [_product()])
    assert response.status_code == 200
    assert response.json() == {
        "salla_product_id": "101", "cost_price_from_salla": 19.25,
        "base_cost": None, "variant_costs": {}, "notes": "", "updated_at": None,
    }


def test_explicit_zero_is_not_replaced_by_salla_cost(monkeypatch):
    response = _request(monkeypatch, [_product()], [_profile(base_cost=0)])
    assert response.status_code == 200
    assert response.json()["base_cost"] == 0
    assert response.json()["cost_price_from_salla"] == 19.25


def test_existing_profile_without_cost_keeps_null(monkeypatch):
    product = {**_product(), "cost_price_from_salla": None}
    response = _request(monkeypatch, [product], [_profile(notes="No approved cost")])
    assert response.status_code == 200
    assert response.json()["base_cost"] is None
    assert response.json()["cost_price_from_salla"] is None


def test_duplicate_owner_profiles_are_refused_without_writes(monkeypatch):
    response = _request(monkeypatch, [_product()], [
        _profile(base_cost=1), _profile(base_cost=2),
    ])
    assert response.status_code == 409
    assert response.json() == {"detail": {"code": "product_cost_profile_ambiguous"}}


def test_other_owner_duplicates_do_not_affect_owner_profile(monkeypatch):
    response = _request(monkeypatch, [_product()], [
        _profile(base_cost=7), _profile(user_id="owner-b", base_cost=90),
        _profile(user_id="owner-b", base_cost=91),
    ])
    assert response.status_code == 200
    assert response.json()["base_cost"] == 7


def test_other_owner_product_is_not_readable(monkeypatch):
    product = {**_product(), "user_id": "owner-b"}
    response = _request(monkeypatch, [product], [_profile(user_id="owner-b", base_cost=8)])
    assert response.status_code == 404
    assert response.json() == {"detail": {"code": "product_v2_not_found"}}
