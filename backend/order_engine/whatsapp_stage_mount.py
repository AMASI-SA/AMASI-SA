"""Explicit opt-in registration of verified WhatsApp stage lookup in Mezan.

Default OFF. Never accept runtime configuration from HTTP or a language model.
Must be deployed only with paired pinned CE read verifier and reviewed secrets.
"""
from __future__ import annotations

from datetime import datetime, timezone, timedelta
import os
import re
import time

from pymongo import MongoClient, ReturnDocument
from pymongo.errors import DuplicateKeyError, PyMongoError

from .repository import MongoOrderRepository
from .whatsapp_stage_route import make_whatsapp_stage_router
from .whatsapp_stage_attested_route import make_whatsapp_attested_stage_router
from .whatsapp_order_number_stage_route import make_whatsapp_order_number_stage_router
from .whatsapp_order_number_stage_live import make_live_stage_reader
from .whatsapp_order_details_route import make_whatsapp_order_details_router
from .whatsapp_order_details_live import make_live_order_details_reader
from .whatsapp_sender_orders_route import make_whatsapp_sender_orders_router, MongoSenderOrderNumbers
from .whatsapp_catalog_route import make_whatsapp_catalog_router
from .whatsapp_sender_reader import ChatwootVerifiedSenderReader

FRESH_SECONDS = 24 * 3600


class MongoNonceClaim:
    """Cross-worker atomic nonce reservation; never stores raw nonce or PII."""
    def __init__(self, mongo_url: str, db_name: str):
        self._client=MongoClient(mongo_url,serverSelectionTimeoutMS=1500,
                                 socketTimeoutMS=1500)
        self._collection=self._client[db_name]["wa_order_stage_nonces_v1"]
        self._collection.create_index("expires_at",expireAfterSeconds=0)

    def __call__(self, digest: str, ttl_seconds: int) -> bool:
        if (type(digest) is not str or
                re.fullmatch(r"[a-f0-9]{64}",digest) is None
                or type(ttl_seconds) is not int or not 600<=ttl_seconds<=1800):
            return False
        expiry=datetime.now(timezone.utc)+timedelta(seconds=ttl_seconds)
        try:
            self._collection.insert_one({"_id":digest,"expires_at":expiry})
            return True
        except DuplicateKeyError:
            return False
        except PyMongoError:
            return False


class MongoAssistantRateLimit:
    """Atomic shared per-service request ceiling. No customer identifiers."""
    def __init__(self,mongo_url: str,db_name: str,*,max_per_minute=30):
        self._client=MongoClient(mongo_url,serverSelectionTimeoutMS=1500,
                                 socketTimeoutMS=1500)
        self._collection=self._client[db_name]["wa_assistant_rate_limit_v1"]
        self._collection.create_index("expires_at",expireAfterSeconds=0)
        self._max=max_per_minute

    def __call__(self,key_id: str) -> bool:
        if type(key_id) is not str or len(key_id)>64:
            return False
        import hashlib
        bucket=int(time.time())//60
        marker=hashlib.sha256((key_id+":"+str(bucket)).encode()).hexdigest()
        try:
            row=self._collection.find_one_and_update(
                {"_id":marker},
                {"$inc":{"count":1},"$setOnInsert":{
                    "expires_at":datetime.now(timezone.utc)+timedelta(seconds=180)
                }},
                upsert=True,return_document=ReturnDocument.AFTER)
            return bool(row and row["count"]<=self._max)
        except PyMongoError:
            return False


async def _fresh_salla_source(dto) -> bool:
    """Do not confuse Mezan's local updated_at with upstream Salla freshness."""
    fetched=getattr(getattr(dto,"source",None),"fetched_at",None)
    if not isinstance(fetched,datetime) or fetched.tzinfo is None:
        return False
    now=datetime.now(timezone.utc)
    age=(now-fetched.astimezone(timezone.utc)).total_seconds()
    return -300<=age<=FRESH_SECONDS


COMMERCIAL_COLLECTION = "wa_commercial_summary_v1"
OPTIONAL_SALES_SCOPES = ("COMMERCIAL", "OFFER_ECONOMICS", "PRODUCT_COMMERCIAL")


def _mount_optional_sales_reads(api_router, db):
    """Read-only sales context is independently opt-in and merchant-bound.

    Separate keys for tracking, commercial aggregates and cart economics.
    No new order, payment, dashboard refresh or customer identity authority.
    The optional routes can be enabled without legacy Chatwoot credentials.
    """
    modes = {name: os.environ.get("AMASI_WHATSAPP_" + name + "_ENABLED", "0")
             for name in OPTIONAL_SALES_SCOPES}
    if any(value not in ("0", "1") for value in modes.values()):
        raise RuntimeError("invalid_whatsapp_sales_context_flag")
    enabled = [name for name, value in modes.items() if value == "1"]
    if not enabled:
        return False

    mongo_url, db_name = os.environ.get("MONGO_URL"), os.environ.get("DB_NAME")
    if not mongo_url or not db_name:
        raise RuntimeError("missing_whatsapp_sales_context_configuration")
    stage_prefix = "AMASI_WHATSAPP_STAGE_"
    stage_id = os.environ.get(stage_prefix + "KEY_ID", "")
    stage_owner = os.environ.get(stage_prefix + "OWNER_ID", "")
    try:
        stage_key = bytes.fromhex(os.environ.get(stage_prefix + "KEY_HEX", ""))
    except ValueError:
        raise RuntimeError("invalid_whatsapp_sales_context_key") from None
    used_keys = {stage_key} if stage_key else set()
    used_ids = {stage_id} if stage_id else set()
    owner = stage_owner or None
    settings = []
    for name in enabled:
        prefix = "AMASI_WHATSAPP_" + name + "_"
        current_owner = os.environ.get(prefix + "OWNER_ID", "")
        kid = os.environ.get(prefix + "KEY_ID", "")
        try:
            key = bytes.fromhex(os.environ.get(prefix + "KEY_HEX", ""))
        except ValueError:
            raise RuntimeError("invalid_whatsapp_sales_context_key") from None
        if (not 1 <= len(current_owner) <= 200 or not 32 <= len(key) <= 128
                or re.fullmatch(r"[A-Za-z0-9_-]{1,64}", kid) is None):
            raise RuntimeError("missing_whatsapp_sales_context_configuration")
        if key in used_keys or kid in used_ids:
            raise RuntimeError("distinct_whatsapp_sales_context_keys_required")
        if owner is not None and owner != current_owner:
            raise RuntimeError("whatsapp_sales_context_owner_mismatch")
        owner = current_owner
        used_keys.add(key)
        used_ids.add(kid)
        settings.append((name, current_owner, kid, key))

    nonce = MongoNonceClaim(mongo_url, db_name)
    limit = MongoAssistantRateLimit(mongo_url, db_name)
    for name, current_owner, kid, key in settings:
        common = dict(fixed_owner_id=current_owner, active_keys={kid: key},
                      claim_nonce=nonce, rate_limit=limit,
                      clock=lambda: datetime.now(timezone.utc))
        if name == "COMMERCIAL":
            from .whatsapp_commercial_service import CommercialReadService, make_commercial_router
            # An explicit opt-in cache, not an accounting collection.
            with MongoClient(mongo_url, serverSelectionTimeoutMS=1500,
                             socketTimeoutMS=1500) as client:
                client[db_name][COMMERCIAL_COLLECTION].create_index("expires_at", expireAfterSeconds=0)
            service = CommercialReadService(db[COMMERCIAL_COLLECTION], **common)
            api_router.include_router(make_commercial_router(service))
        elif name == "PRODUCT_COMMERCIAL":
            from .whatsapp_product_commercial_cache import COLLECTION as PRODUCT_COLLECTION
            from .whatsapp_product_commercial_service import ProductCommercialReadService, make_product_commercial_router
            with MongoClient(mongo_url, serverSelectionTimeoutMS=1500,
                             socketTimeoutMS=1500) as client:
                client[db_name][PRODUCT_COLLECTION].create_index("expires_at", expireAfterSeconds=0)
            service = ProductCommercialReadService(db[PRODUCT_COLLECTION], **common)
            api_router.include_router(make_product_commercial_router(service))
        else:
            from .whatsapp_offer_economics_service import OfferEconomicsService, make_offer_economics_router
            # Owner-approved standard Saudi VAT. Unknown payment rails and
            # unconfigured direct expenses stay unknown, not zero.
            service = OfferEconomicsService(db, vat_percent="15", **common)
            api_router.include_router(make_offer_economics_router(service))
    return True


def mount_if_enabled(api_router, db):
    """Register read-only endpoints independently, preserving strict auth.

    Catalog-only mode needs signed HMAC and fixed owner but does NOT need
    Chatwoot buyer lookup credentials. Order-stage requires both. The legacy
    stage flag continues to mount catalog + stage together.
    """
    stage_mode=os.environ.get("AMASI_WHATSAPP_ORDER_STAGE_ENABLED","0")
    catalog_mode=os.environ.get("AMASI_WHATSAPP_CATALOG_ENABLED","0")
    attested_mode=os.environ.get("AMASI_WHATSAPP_ORDER_STAGE_ATTESTED_ENABLED","0")
    sender_mode=os.environ.get("AMASI_WHATSAPP_SENDER_ORDERS_ENABLED","0")
    details_mode=os.environ.get("AMASI_WHATSAPP_ORDER_DETAILS_ENABLED","0")
    if stage_mode=="0" and catalog_mode=="0" and attested_mode=="0" and sender_mode=="0" and details_mode=="0":
        return _mount_optional_sales_reads(api_router, db)
    if any(value not in ("0","1") for value in (
            stage_mode,catalog_mode,attested_mode,sender_mode,details_mode)):
        raise RuntimeError("invalid_whatsapp_readonly_flag")
    stage_on=stage_mode=="1"
    attested_on=attested_mode=="1"
    sender_orders_on=sender_mode=="1"
    details_on=details_mode=="1"
    if sender_orders_on and not attested_on:
        raise RuntimeError("sender_orders_requires_attested_stage")
    # Never run the broken reverse-Chatwoot and new one-way verification
    # together: each path must be explicitly and separately reviewed.
    if stage_on and attested_on:
        raise RuntimeError("conflicting_whatsapp_stage_modes")
    catalog_on=catalog_mode=="1" or stage_on
    names=[
        "AMASI_WHATSAPP_STAGE_OWNER_ID",
        "AMASI_WHATSAPP_STAGE_KEY_ID",
        "AMASI_WHATSAPP_STAGE_KEY_HEX",
        "MONGO_URL",
        "DB_NAME",
    ]
    if stage_on:
        names.extend(("AMASI_CHATWOOT_HOST","AMASI_CHATWOOT_BOT_TOKEN"))
    fields={name:os.environ.get(name,"") for name in names}
    if any(not val for val in fields.values()):
        raise RuntimeError("missing_whatsapp_readonly_configuration")
    try:
        key=bytes.fromhex(fields["AMASI_WHATSAPP_STAGE_KEY_HEX"])
    except ValueError:
        raise RuntimeError("invalid_whatsapp_stage_key") from None
    if len(key)<32 or len(key)>128:
        raise RuntimeError("invalid_whatsapp_stage_key")
    active_keys={fields["AMASI_WHATSAPP_STAGE_KEY_ID"]:key}
    nonce=MongoNonceClaim(fields["MONGO_URL"],fields["DB_NAME"])
    limit=MongoAssistantRateLimit(fields["MONGO_URL"],fields["DB_NAME"])
    if details_on:
        api_router.include_router(make_whatsapp_order_details_router(
            repository=MongoOrderRepository(db),
            fixed_owner_id=fields["AMASI_WHATSAPP_STAGE_OWNER_ID"],
            active_keys=active_keys, claim_nonce=nonce, rate_limit=limit,
            live_details_reader=make_live_order_details_reader(db, fields["AMASI_WHATSAPP_STAGE_OWNER_ID"]),
        ))
    if catalog_on:
        api_router.include_router(make_whatsapp_catalog_router(
            db=db,
            fixed_owner_id=fields["AMASI_WHATSAPP_STAGE_OWNER_ID"],
            active_keys=active_keys,
            claim_nonce=nonce,
            rate_limit=limit,
        ))
    if stage_on:
        host=fields["AMASI_CHATWOOT_HOST"]
        reader=ChatwootVerifiedSenderReader(
            base_url="https://"+host,approved_hostname=host,
            agentbot_token=fields["AMASI_CHATWOOT_BOT_TOKEN"])
        router=make_whatsapp_stage_router(
            repository=MongoOrderRepository(db),
            fixed_owner_id=fields["AMASI_WHATSAPP_STAGE_OWNER_ID"],
            active_keys=active_keys,
            claim_nonce=nonce,
            rate_limit=limit,
            resolve_verified_sender=reader,
            source_freshness=_fresh_salla_source,
        )
        api_router.include_router(router)
    if attested_on:
        live_stage_reader = make_live_stage_reader(db, fields["AMASI_WHATSAPP_STAGE_OWNER_ID"])
        # The owner permits minimal status by a supplied reference regardless
        # of sender ownership. Keep this a separately versioned signed route;
        # the existing buyer-attested and sender-discovery paths stay strict.
        api_router.include_router(make_whatsapp_order_number_stage_router(
            repository=MongoOrderRepository(db),
            fixed_owner_id=fields["AMASI_WHATSAPP_STAGE_OWNER_ID"],
            active_keys=active_keys,
            claim_nonce=nonce,
            rate_limit=limit,
            source_freshness=_fresh_salla_source,
            live_stage_reader=live_stage_reader,
        ))
        api_router.include_router(make_whatsapp_attested_stage_router(
            repository=MongoOrderRepository(db),
            fixed_owner_id=fields["AMASI_WHATSAPP_STAGE_OWNER_ID"],
            active_keys=active_keys,
            claim_nonce=nonce,
            rate_limit=limit,
            source_freshness=_fresh_salla_source,
        ))
        if sender_orders_on:
            api_router.include_router(make_whatsapp_sender_orders_router(
                repository=MongoOrderRepository(db),
                fixed_owner_id=fields["AMASI_WHATSAPP_STAGE_OWNER_ID"],
                active_keys=active_keys,
                claim_nonce=nonce,
                rate_limit=limit,
                sender_order_numbers=MongoSenderOrderNumbers(db.unified_orders),
                source_freshness=_fresh_salla_source,
                live_stage_reader=live_stage_reader,
            ))
    _mount_optional_sales_reads(api_router, db)
    return True
