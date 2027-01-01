"""Local browser review only: synthetic login/storage, loopback, no env files.

This entry point is not imported or mounted by the real application. It cannot
authenticate production users or connect to a database/provider. The normal
application still uses its existing current_user and persisted page grants.
"""
import argparse
from contextlib import asynccontextmanager
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "backend"))

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from mongomock_motor import AsyncMongoMockClient
import uvicorn

from marketplace_hub.contract import CHANNELS
from marketplace_hub.demo import run_demo
from marketplace_hub.routes import make_marketplace_hub_router
from marketplace_hub.store import StagingStore


def make_review_app(build_dir):
    db = AsyncMongoMockClient()["marketplace_hub_synthetic_browser_review"]
    user = {"id": "synthetic-review-owner", "name": "مراجعة اصطناعية", "role": "owner",
            "is_owner": True, "is_active": True, "email": "synthetic@example.invalid"}

    @asynccontextmanager
    async def lifespan(app):
        store = StagingStore(db)
        await store.initialize()
        for channel in CHANNELS:
            await store.register_account(user["id"], channel, "synthetic-seller-a", "حساب العرض الاصطناعي")
            for scenario in ("baseline", "partial_return", "shared_component"):
                await run_demo(store, user["id"], channel, "synthetic-seller-a", scenario)
        yield

    app = FastAPI(lifespan=lifespan)

    async def synthetic_user():
        return dict(user)

    @app.get("/api/auth/me")
    async def me():
        return dict(user)

    @app.get("/api/financial-provider-apps/accounting-module/access")
    async def accounting_access():
        return {"user_id": user["id"], "is_owner": True, "permissions": []}

    app.include_router(make_marketplace_hub_router(db, synthetic_user), prefix="/api")
    app.mount("/assets", StaticFiles(directory=build_dir / "assets"))

    @app.get("/")
    @app.get("/marketplace-hub")
    async def page():
        return FileResponse(build_dir / "index.html")

    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build-dir", type=Path, required=True)
    parser.add_argument("--port", type=int, default=8897)
    args = parser.parse_args()
    build = args.build_dir.resolve()
    if not (build / "index.html").is_file() or not (build / "assets").is_dir():
        parser.error("A local Vite build with index.html and assets is required")
    uvicorn.run(make_review_app(build), host="127.0.0.1", port=args.port, access_log=False)
