"""Optional signed staff-sales economics read, never an order or quote writer.

The worker supplies a source-derived merchandise estimate, not a model-set
price. Exact Salla product/quantity/option identity is independently checked.
The response is private advisory context; no payable amount is certified.
"""
import asyncio
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json

if __package__:
    from .whatsapp_stage_service_auth import (
        OFFER_ECONOMICS_PATH, StageServiceUnauthorized, verify_stage_service_request,
    )
else:
    from whatsapp_stage_service_auth import (
        OFFER_ECONOMICS_PATH, StageServiceUnauthorized, verify_stage_service_request,
    )

from whatsapp_offer_economics import (
    APPROVED_RATES, OfferUnavailable, _decimal, _pid, _round, estimate_offers,
    read_selected_cart_costs,
)

MAX_BODY = 2048
MAX_PRODUCTS = 10
CARRIERS = {"iMile": "imile", "SMSA": "smsa"}
PAYMENT_PREFERENCES = ("bank_transfer", "staff_payment_link", "undecided")


def _unique(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise OfferUnavailable("duplicate_request_field")
        out[key] = value
    return out


def parse_request(body):
    if type(body) is not bytes or not 0 < len(body) <= MAX_BODY:
        raise OfferUnavailable("invalid_economics_request")
    data = json.loads(body, object_pairs_hook=_unique,
                      parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
    if (type(data) is not dict or set(data) != {
            "action", "lines", "merchandise_gross_estimate_sar", "carrier",
            "payment_preference", "destination"}
            or data["action"] != "estimate"
            or data["destination"] != "SA"
            or data["carrier"] not in CARRIERS
            or data["payment_preference"] not in PAYMENT_PREFERENCES
            or type(data["lines"]) is not list or not 1 <= len(data["lines"]) <= MAX_PRODUCTS):
        raise OfferUnavailable("invalid_economics_request")
    gross = data["merchandise_gross_estimate_sar"]
    if type(gross) is not str or (amount := _decimal(gross)) is None or amount <= 0 or _round(amount) != amount:
        raise OfferUnavailable("invalid_estimated_merchandise")
    seen = set()
    counts = {}
    for line in data["lines"]:
        if (type(line) is not dict or set(line) != {"product_id", "quantity", "choice_ids", "filled_option_ids"}
                or type(line["product_id"]) is not str or type(line["quantity"]) is not int
                or not 1 <= line["quantity"] <= 99):
            raise OfferUnavailable("invalid_economics_line")
        pid = _pid(line["product_id"])
        for key in ("choice_ids", "filled_option_ids"):
            values = line[key]
            if (type(values) is not list or len(values) > 8
                    or any(type(value) is not str or _pid(value) != value for value in values)
                    or len(set(values)) != len(values)):
                raise OfferUnavailable("invalid_economics_options")
        identity = (pid, tuple(sorted(line["choice_ids"])), tuple(sorted(line["filled_option_ids"])))
        if identity in seen:
            raise OfferUnavailable("combine_identical_cart_lines")
        seen.add(identity)
        counts[pid] = counts.get(pid, 0) + line["quantity"]
        if counts[pid] > 99:
            raise OfferUnavailable("invalid_economics_quantity")
    return data


def selected_native_products(lines, catalog):
    """Map only source-known option identities, not personal text."""
    from salla_order_creation.payload import Product
    result = []
    for line in lines:
        pid = int(line["product_id"])
        source = catalog[pid]
        choices = set(line["choice_ids"])
        filled = set(line["filled_option_ids"])
        options = []
        for option in source.get("options") or []:
            oid = str(option["option_id"])
            if option.get("type") in ("text", "textarea"):
                if oid in filled:
                    options.append({"id": int(oid), "value": ["x"]})
                    filled.remove(oid)
            else:
                selected = [str(value["value_id"]) for value in option.get("values") or []
                            if str(value["value_id"]) in choices]
                if selected:
                    options.append({"id": int(oid), "value": selected})
                    choices.difference_update(selected)
        if choices or filled:
            raise OfferUnavailable("unverified_economics_option")
        result.append(Product(identifier_type="id", identifier=pid,
                              quantity=line["quantity"], options=options))
    return result


async def configured_carrier_expense(db, owner_id, carrier):
    """Use the shipping SSOT only on an explicit current tariff."""
    from shipping_companies import normalize_shipping_company
    from shipping_cost_ssot import shipping_breakdown
    row = await db.settings.find_one({"user_id": owner_id},
                                    {"_id": 0, "shipping_companies": 1}) or {}
    candidates = [value for value in row.get("shipping_companies", [])
                  if type(value) is dict and type(value.get("name")) is str
                  and normalize_shipping_company(value["name"])[0] == CARRIERS[carrier]]
    if len(candidates) != 1:
        return None
    cfg = candidates[0]
    base = _decimal(cfg.get("cost_per_order") if cfg.get("cost_per_order") is not None else cfg.get("cost"))
    rate = _decimal(cfg.get("vat_rate"), maximum=Decimal(1))
    pct = _decimal(cfg.get("vat_percent"), maximum=Decimal(100))
    if base is None or base <= 0 or (rate is None and pct is None):
        return None
    if rate is not None and pct is not None and rate != pct / 100:
        return None
    name = cfg["name"]
    normalized = {**cfg, "cost_per_order": float(base),
                  "vat_rate": float(rate if rate is not None else pct / 100)}
    result = shipping_breakdown({"shipping_company": name}, {name: normalized})
    return _decimal(result["total"]) if result.get("source") == "company_config" else None


class OfferEconomicsService:
    """Separate key scope, bounded reads, explicitly configured fee assumptions.

    The injected approved_fee_terms maps a specific payment preference to
    (all-in percent, all-in fixed SAR). An unspecified electronic rail is
    unknown unless an operator has reviewed that particular estimate basis.
    Additional cost and VAT assumptions are likewise reviewed host settings.
    """

    def __init__(self, db, *, fixed_owner_id, active_keys, claim_nonce, rate_limit,
                 clock, approved_fee_terms=None, vat_percent=None,
                 extra_direct_cost_sar=None, authorized_rates=APPROVED_RATES):
        if (type(fixed_owner_id) is not str or not 1 <= len(fixed_owner_id) <= 200
                or type(active_keys) is not dict or not active_keys
                or any(type(k) is not str or type(v) is not bytes or len(v) < 32
                       for k, v in active_keys.items())
                or not callable(claim_nonce) or not callable(rate_limit) or not callable(clock)):
            raise ValueError("offer_economics_unconfigured")
        self.db, self.owner = db, fixed_owner_id
        self.keys, self.claim_nonce, self.rate_limit = dict(active_keys), claim_nonce, rate_limit
        self.clock = clock
        terms = {} if approved_fee_terms is None else approved_fee_terms
        if (type(terms) is not dict or any(k not in PAYMENT_PREFERENCES
                or type(v) is not tuple or len(v) != 2
                or _decimal(v[0], maximum=Decimal(100)) is None
                or _decimal(v[1]) is None for k, v in terms.items())):
            raise ValueError("offer_fee_terms_unverified")
        self.terms = dict(terms)
        self.tax = vat_percent
        self.extra = extra_direct_cost_sar
        self.rates = authorized_rates

    async def _estimate(self, data):
        from salla_order_creation.readers import read_exact_product
        started = self.clock()
        facts = {}
        for pid in dict.fromkeys(int(line["product_id"]) for line in data["lines"]):
            facts[pid] = await read_exact_product(self.db, self.owner, pid)
        products = selected_native_products(data["lines"], facts)
        evidence = await read_selected_cart_costs(
            self.db, self.owner, products, catalog_by_product_id=facts,
            checked_at=started, now=self.clock(),
        )
        shipping = await configured_carrier_expense(self.db, self.owner, data["carrier"])
        percent, fixed = self.terms.get(data["payment_preference"], (None, None))
        plan = estimate_offers(
            merchandise_gross_sar=data["merchandise_gross_estimate_sar"],
            cost_evidence=evidence, carrier_expense_sar=shipping,
            payment_percent_all_in=percent, payment_fixed_all_in_sar=fixed,
            vat_percent=self.tax, extra_direct_cost_sar=self.extra,
            authorized_rates=self.rates,
        )
        return {"schema": "whatsapp_offer_economics_v1", "currency": "SAR",
                "source_as_of": self.clock().astimezone(timezone.utc).isoformat(),
                "cost_revision": evidence["revision"], "cost_lines": evidence["lines"],
                "merchandise_basis": "host_catalog_estimate_not_final_price",
                "payment_fee_basis": "reviewed_estimate" if percent is not None else "unknown",
                **plan}

    async def read(self, *, method, path, body, timestamp, nonce, key_id, signature):
        now = self.clock()
        if not isinstance(now, datetime) or now.tzinfo is None:
            raise OfferUnavailable("offer_economics_unavailable")
        await asyncio.to_thread(verify_stage_service_request, method=method, path=path,
            body=body, timestamp=timestamp, nonce=nonce, key_id=key_id, signature=signature,
            active_keys=self.keys, claim_nonce=self.claim_nonce, now=int(now.timestamp()),
            expected_path=OFFER_ECONOMICS_PATH)
        try:
            if await asyncio.to_thread(self.rate_limit, key_id) is not True:
                return {"status": "unavailable"}
            data = parse_request(body)
            plan = await asyncio.wait_for(self._estimate(data), timeout=8)
            return {**plan, "request_digest": hashlib.sha256(body).hexdigest()}
        except Exception:
            # Optional commercial awareness, no retries, source error or PII.
            return {"status": "unavailable"}


def make_offer_economics_router(service):
    """Host must explicitly mount with separate keys. No startup side effect."""
    from fastapi import APIRouter, HTTPException, Request
    from fastapi.responses import JSONResponse
    if type(service) is not OfferEconomicsService:
        raise ValueError("offer_economics_unconfigured")
    router = APIRouter(tags=["internal-whatsapp"])

    @router.post("/internal/whatsapp/offer-economics/read")
    async def read_economics(request: Request):
        body = bytearray()
        try:
            async for chunk in request.stream():
                body.extend(chunk)
                if len(body) > MAX_BODY:
                    raise StageServiceUnauthorized("service_unauthorized")
            value = await service.read(method=request.method, path=request.url.path, body=bytes(body),
                timestamp=request.headers.get("x-amasi-timestamp", ""),
                nonce=request.headers.get("x-amasi-nonce", ""),
                key_id=request.headers.get("x-amasi-key-id", ""),
                signature=request.headers.get("x-amasi-signature", ""))
        except StageServiceUnauthorized:
            raise HTTPException(401, "service_unauthorized", headers={"Cache-Control": "no-store"}) from None
        except OfferUnavailable:
            raise HTTPException(503, "offer_economics_unavailable", headers={"Cache-Control": "no-store"}) from None
        return JSONResponse(value, headers={"Cache-Control": "no-store"})

    return router
