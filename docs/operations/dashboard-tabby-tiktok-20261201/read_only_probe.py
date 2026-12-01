"""Owner-operated, bounded, read-only production diagnosis; never a deployment input."""
import argparse
import asyncio
import importlib.util
import json
import logging
import os
from pathlib import Path
import re
import traceback
from datetime import date

from dotenv import load_dotenv

load_dotenv("/app/backend/.env")
logging.disable(logging.CRITICAL)

import httpx
from motor.motor_asyncio import AsyncIOMotorClient

import dashboard_payment_fees as old
from dashboard_ads_costs import DashboardAdsCostCollector
from dashboard_v2_routes import _filtered_orders, split_financial_cohort
from dashboard_tiktok_coverage import tiktok_reporting_coverage
from integrations_control_center import tiktok_native_reporting as tk


def emit(label, data):
    print(label, json.dumps(data, ensure_ascii=False, default=str), flush=True)


def safe_error(error):
    text = str(error)
    return {"type": type(error).__name__,
            "reason": text if re.fullmatch(r"[a-zA-Z0-9_:-]{1,140}", text) else None,
            "stack": [{"file": Path(x.filename).name, "function": x.name, "line": x.lineno}
                      for x in traceback.extract_tb(error.__traceback__)[-12:]]}


def write_stage(value):
    if isinstance(value, dict):
        return any(k in ("$out", "$merge") or write_stage(v) for k, v in value.items())
    if isinstance(value, (tuple, list)):
        return any(write_stage(v) for v in value)
    return False


class ReadOnlyCollection:
    def __init__(self, collection):
        self._collection = collection

    def aggregate(self, pipeline, *args, **kwargs):
        if write_stage(pipeline):
            raise RuntimeError("READ_ONLY_AGGREGATE_BLOCKED")
        return self._collection.aggregate(pipeline, *args, **kwargs)

    def __getattr__(self, name):
        if name in {"find", "find_one", "count_documents", "distinct", "estimated_document_count",
                    "index_information", "list_indexes", "name", "full_name"}:
            return getattr(self._collection, name)
        raise RuntimeError("READ_ONLY_METHOD_BLOCKED:" + name)


class ReadOnlyDatabase:
    def __init__(self, db):
        self._db = db

    def __getitem__(self, name):
        return ReadOnlyCollection(self._db[name])

    def get_collection(self, name, *args, **kwargs):
        return ReadOnlyCollection(self._db.get_collection(name, *args, **kwargs))

    async def list_collection_names(self, *args, **kwargs):
        return await self._db.list_collection_names(*args, **kwargs)

    def __getattr__(self, name):
        if name == "name":
            return self._db.name
        if name in {"client", "delegate", "command", "create_collection", "drop_collection",
                    "watch", "with_options", "get_default_database"} or name.startswith("_"):
            raise AttributeError(name)
        return self[name]


async def check_tabby(db, owner, day, number, new):
    count = await db.unified_orders.count_documents({"user_id": owner, "order_date": day}, limit=501)
    if count > 500:
        raise RuntimeError("DAY_COHORT_LIMIT_EXCEEDED")
    collector = DashboardAdsCostCollector()
    orders = await _filtered_orders(
        db, owner, from_date=day, to_date=day, payment_methods=None, shipping_companies=None,
        include_marketing_attribution=True, cost_collector=collector, persist_settings=False)
    orders, _ = split_financial_cohort(orders)
    tabby = [o for o in orders if old._provider(old._method(o)) == "tabby"]
    context, settings = collector.fee_context, collector.payment_settings
    target = next((o for o in tabby if str(o.get("order_number")) == number), None)
    if target is None:
        emit("TABBY_TARGET", {"found_in_cohort": False})
    else:
        raw = target.get("_dashboard_fee_source") or {}
        payment = raw.get("payment") or {}
        methods = raw.get("payment_methods")
        methods = methods if isinstance(methods, list) else []
        emit("PAYMENT_SHAPE", {"total": target.get("total_amount"),
             "plan_present": bool(payment.get("plan_id")),
             "methods": [{"method": row.get("payment_method"),
                          "amount": row.get("amount") if isinstance(row.get("amount"), (int, float, str)) else None,
                          "plan_present": bool(row.get("plan_id"))}
                         for row in methods[:20] if isinstance(row, dict)]})
        for label, engine in (("TARGET_BEFORE", old), ("TARGET_AFTER", new)):
            try:
                result = engine._override(target, context)
                emit(label, {"result": list(result[:3]) if result else None})
            except Exception as error:
                emit(label, safe_error(error))
    for label, engine in (("BEFORE", old), ("AFTER", new)):
        result = await engine.dashboard_fee_breakdown(tabby, settings, context)
        emit(label, {"orders": len(tabby), "complete": result["payment_fees_complete"],
                     "estimated": result.get("estimated_orders_count"),
                     "fees": result["total_payment_fees"], "reasons": result["fee_review_reasons"]})


def report_params(aid, day, campaign=False):
    params = {"advertiser_id": aid, "report_type": "BASIC",
              "data_level": "AUCTION_CAMPAIGN" if campaign else "AUCTION_ADVERTISER",
              "dimensions": json.dumps(["campaign_id", "stat_time_day"] if campaign else ["advertiser_id"]),
              "metrics": json.dumps(["spend", "impressions", "clicks", "conversion"]),
              "start_date": day, "end_date": day, "page": 1, "page_size": 100 if campaign else 10}
    if campaign:
        params["filtering"] = json.dumps([{"field_name": "campaign_status", "filter_type": "IN",
                                            "filter_value": json.dumps(["STATUS_ALL"])}])
    return params


async def observe(http, token, aid, day, campaign=False):
    response = await http.get(tk.TIKTOK_REPORT_URL, headers={"Access-Token": token},
                              params=report_params(aid, day, campaign))
    payload = response.json()
    data = payload.get("data") or {}
    rows = data.get("list")
    page = data.get("page_info") or {}
    result = {"http_status": response.status_code, "provider_code": payload.get("code"),
              "page_info": {k: page.get(k) for k in ("page", "total_page", "total_number", "page_size")}
                           if isinstance(page, dict) else None,
              "row_count": len(rows) if isinstance(rows, list) else None}
    if not campaign:
        result["evidence"] = tk.tiktok_evidence(data, aid)
        result["rows"] = [{"dimensions": row.get("dimensions"), "metrics": row.get("metrics")}
                          for row in (rows or [])[:10] if isinstance(row, dict)] if isinstance(rows, list) else None
    else:
        result["spend_metrics"] = [(row.get("metrics") or {}).get("spend")
                                   for row in rows[:100] if isinstance(row, dict)] if isinstance(rows, list) else None
    return result


async def check_tiktok(db, owner, day):
    accounts = await tk._accounts(db, owner)
    if len(accounts) > 20:
        raise RuntimeError("DIAGNOSTIC_ACCOUNT_LIMIT_EXCEEDED")
    token = await tk._credential(db, owner)
    authorized = None
    try:
        from integrations_control_center.tiktok_account_refresh import authorized_advertiser_ids
        authorized = set(await authorized_advertiser_ids(token))
        emit("AUTHORIZED_ACCOUNT_COUNT", len(authorized))
    except Exception as error:
        emit("AUTHORIZATION_CHECK_ERROR", safe_error(error))
    async with httpx.AsyncClient(timeout=25) as http:
        for account in accounts:
            aid = account["ad_account_id"]
            saved = await db[tk.TIKTOK_REPORTING_COLLECTION].find(
                {"user_id": owner, "ad_account_id": aid, "date": day}, {"_id": 0}
            ).limit(3).to_list(3)
            coverage = tiktok_reporting_coverage([aid], day, day, saved)
            result = {"account": aid, "name": account.get("display_name"),
                      "authorized": aid in authorized if authorized is not None else None,
                      "saved_coverage": coverage,
                      "saved": [{"spend_native": r.get("spend_native"), "spend_sar": r.get("spend_sar"),
                                 "empty_provider_row": r.get("empty_provider_row"),
                                 "proof": {k: (r.get("source_close_proof") or {}).get(k)
                                           for k in ("complete", "complete_response", "provider_row_count",
                                                     "explicit_spend_present", "zero_confirmed", "reason", "observed_at")}}
                                for r in saved]}
            try:
                result["live"] = await observe(http, token, aid, day)
                if result["live"].get("row_count") == 0 or not coverage.get("coverage_complete"):
                    result["all_campaigns_crosscheck"] = await observe(http, token, aid, day, campaign=True)
            except Exception as error:
                result["error"] = safe_error(error)
            emit("TIKTOK_ACCOUNT", result)


async def main(args):
    spec = importlib.util.spec_from_file_location("candidate_fee_engine", args.candidate)
    new = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(new)
    client = AsyncIOMotorClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=10000,
                               maxPoolSize=3, connectTimeoutMS=10000)
    try:
        db = ReadOnlyDatabase(client[os.environ["DB_NAME"]])
        numbers = [args.order] + ([int(args.order)] if args.order.isdecimal() else [])
        # Database identity and a caller-supplied known advertiser are an
        # independent scope check. Never select a tenant by an unscoped order
        # number, or use a preview database as proof of production.
        uri = os.environ["MONGO_URL"]
        local = bool(re.search(r"(?:localhost|127\\.0\\.0\\.1|\\[::1\\])(?=[:/,?]|$)", uri))
        db_name = os.environ["DB_NAME"]
        account_rows = await db.mezan_integration_accounts_v2.find(
            {"provider": tk.TIKTOK_PROVIDER_ID, "connection_status": "connected",
             "connection_provenance": "api_connection",
             "$or": [{"ad_account_id": args.account}, {"external_account_id": args.account}]},
            {"_id": 0, "user_id": 1}).limit(3).to_list(3)
        owners = {str(row["user_id"]) for row in account_rows if row.get("user_id")}
        emit("DATABASE_SCOPE", {"database": db_name, "mongo_local": local,
             "expected_database": db_name == args.expected_db,
             "account_matches": len(account_rows), "account_owner_count": len(owners)})
        if local or db_name != args.expected_db:
            print("STOP_NOT_CONFIRMED_PRODUCTION_DATABASE", flush=True)
            return
        if len(account_rows) != 1 or len(owners) != 1:
            print("STOP_ADVERTISER_OWNER_NOT_UNIQUE", flush=True)
            return
        owner = account_rows[0]["user_id"]
        matches = await db.unified_orders.find(
            {"user_id": owner, "order_number": {"$in": numbers}},
            {"_id": 0, "user_id": 1, "order_date": 1}).limit(3).to_list(3)
        emit("ORDER_SCOPE", {"matches": len(matches),
                             "date_matches": sum(row.get("order_date") == args.day for row in matches)})
        # The independently bound account owner remains valid for TikTok even
        # if the order is absent; fee diagnostics must stop in that case.
        checks = [("TIKTOK", lambda: check_tiktok(db, owner, args.day))]
        if len(matches) == 1 and matches[0].get("order_date") == args.day:
            checks.insert(0, ("TABBY", lambda: check_tabby(db, owner, args.day, args.order, new)))
        else:
            emit("TABBY_SKIPPED", {"reason": "OWNER_SCOPED_ORDER_NOT_UNIQUE_FOR_DAY"})
        for label, call in checks:
            try:
                await call()
            except Exception as error:
                emit(label + "_ERROR", safe_error(error))
        print("READ_ONLY_DIAGNOSIS_COMPLETE", flush=True)
    finally:
        client.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--candidate", required=True)
    parser.add_argument("--day", required=True)
    parser.add_argument("--order", required=True)
    parser.add_argument("--account", required=True)
    parser.add_argument("--expected-db", required=True)
    args = parser.parse_args()
    date.fromisoformat(args.day)
    asyncio.run(main(args))
