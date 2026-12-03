"""Read authentic Salla choices without exporting private customer fields.

Only the Mezan service decrypts the destination. Exact country/city metadata
matching supplies provider IDs; ambiguous/unknown cities require clarification.
All provider calls are GETs through Mezan's existing refreshing OAuth client.
Shipping prices are estimates. These reads authorize neither creation nor payment.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
import asyncio
import unicodedata

from .city_catalog import read_city_catalog, recheck_city_catalog_entry
from .options_action import SignedOrderOptions
from .bank_receipt_source import CLASSIFICATION_POLICY
from .private_fields import (
    PrivateOrderFieldDenied, load_private_order_fields, require_unchanged_private_vault,
)
from .readers import (
    SourceUnavailable, _resolve_salla_readers, _scope,
    read_exact_product, read_shipping_rate_candidates, read_checkout_payment_methods,
)


class OrderOptionsDenied(ValueError):
    pass


OPTIONS_TIMEOUT_SECONDS = 18


def _name(value: Any) -> str:
    if type(value) is not str or not value.strip() or len(value) > 180:
        return ""
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def _page_number(value):
    """A bounded numeric field; never coerce booleans, floats or arbitrary text."""
    if type(value) is int and 0 < value <= 999999999:
        return value
    if (type(value) is str and 0 < len(value) <= 9 and value.isascii()
            and value.isdecimal() and value[0] != "0"):
        return int(value)
    return None


class DestinationPaginationDenied(OrderOptionsDenied):
    """Only fixed, non-secret pagination diagnostics for the owner probe."""

    def __init__(self, path, page, pagination, reason):
        super().__init__("salla_destination_pagination_unverified")
        fields = pagination if type(pagination) is dict else {}
        known = ("currentPage", "totalPages", "current", "current_page",
                 "last_page", "total_pages", "count", "total", "perPage")
        self.diagnostic = {
            "endpoint": ("countries" if path == "/countries" else
                         "districts" if path.endswith("/districts") else "cities"),
            "requested_page": page,
            "reason": reason,
            "pagination_kind": (
                "object" if type(pagination) is dict else
                "array" if type(pagination) is list else
                "absent" if pagination is None else "other"
            ),
            "numeric_fields": {key: _page_number(fields[key]) for key in known if key in fields},
            "has_next": "next" in fields,
            "next_kind": (
                "absent" if "next" not in fields else
                "end" if fields["next"] in (None, "") else
                "string" if type(fields["next"]) is str else "other"
            ),
        }


async def _metadata(db, owner_id, path, request, *, per_page=None, parent=None,
                    max_pages=100, inter_page_delay=0, include_page=False, only_page=None):
    """Read verified pages on the fixed provider path; never follow next URLs."""
    seen_ids = set()
    previous_mode = None
    expected_total = None
    pages = (only_page,) if only_page is not None else range(1, max_pages + 1)
    for page in pages:
        if page > 1 and inter_page_delay:
            await asyncio.sleep(inter_page_delay)
        params = {"page": page}
        if per_page is not None:
            params["per_page"] = per_page
        response = await request(db, owner_id, "GET", path, params=params)
        if (type(response) is not dict or response.get("success") is False
                or type(response.get("data")) is not list
                or len(response["data"]) > 100):
            raise OrderOptionsDenied("salla_destination_metadata_unavailable")
        if parent is not None:
            key, identifier = parent
            if key in response:
                context = response[key]
                if (type(context) is not dict or type(context.get("id")) is not int
                        or context["id"] != identifier):
                    raise OrderOptionsDenied("salla_destination_metadata_invalid")
        data = response["data"]
        pagination = response.get("pagination")
        mode, total = None, None
        if pagination is None and page == 1:
            done = True
        elif type(pagination) is not dict:
            raise DestinationPaginationDenied(path, page, pagination, "pagination_shape")
        elif "currentPage" in pagination or "totalPages" in pagination:
            mode = "numbered"
            current = _page_number(pagination.get("currentPage"))
            total = _page_number(pagination.get("totalPages"))
            if current != page or total is None or total < page:
                raise DestinationPaginationDenied(path, page, pagination, "page_range")
            if total > max_pages:
                raise DestinationPaginationDenied(path, page, pagination, "page_limit")
            if "current" in pagination and _page_number(pagination["current"]) != current:
                raise DestinationPaginationDenied(path, page, pagination, "conflicting_page")
            done = page == total
        elif "current" in pagination and "next" in pagination:
            # Salla also uses this shape on other Merchant API list endpoints.
            # Use the next value only as a continuation hint, not a URL.
            mode = "continuation"
            nxt = pagination["next"]
            if _page_number(pagination["current"]) != page:
                raise DestinationPaginationDenied(path, page, pagination, "page_range")
            if nxt in (None, ""):
                done = True
            elif type(nxt) is str and 0 < len(nxt.strip()) <= 2048:
                done = False
            else:
                raise DestinationPaginationDenied(path, page, pagination, "next_shape")
        else:
            raise DestinationPaginationDenied(path, page, pagination, "unknown_fields")
        if page > 1 and only_page is None and (mode != previous_mode or total != expected_total):
            raise DestinationPaginationDenied(path, page, pagination, "pagination_changed")
        if not done and not data:
            raise DestinationPaginationDenied(path, page, pagination, "empty_continuation")
        previous_mode, expected_total = mode, total
        for row in data:
            if (type(row) is not dict or type(row.get("id")) is not int
                    or not 0 < row["id"] < 2**63 or row["id"] in seen_ids):
                raise OrderOptionsDenied("salla_destination_metadata_invalid")
            seen_ids.add(row["id"])
            yield (page, row) if include_page else row
        if done or only_page is not None:
            return
    raise OrderOptionsDenied("salla_destination_pagination_limit")


async def resolve_private_destination(db, owner_id: str, *, country_code: str,
                                      city_name: str, request=None,
                                      integration_reader=None) -> dict:
    """Match private city text to exact provider metadata, never guess IDs.

    Official localization endpoints require metadata.read. This code does not
    change OAuth requests or infer a grant from another connected Salla app.
    """
    city_text = _name(city_name)
    if country_code not in {"SA", "QA", "KW", "AE", "BH", "OM"} or not city_text:
        raise OrderOptionsDenied("private_destination_city_required")
    request, integration_reader = _resolve_salla_readers(request, integration_reader)
    await _scope(db, owner_id, "metadata.read", integration_reader)
    countries = [row async for row in _metadata(db, owner_id, "/countries", request)
                 if row.get("code") == country_code]
    if len(countries) != 1:
        raise OrderOptionsDenied("salla_destination_country_ambiguous")
    country_id = countries[0]["id"]
    catalog = await read_city_catalog(db, owner_id, country_code, country_id)
    if catalog is None:
        cities = [row async for row in _metadata(
            db, owner_id, f"/countries/{country_id}/cities", request, parent=("country", country_id),
        ) if city_text in {_name(row.get("name")), _name(row.get("name_en"))}]
    else:
        cities = [row for row in catalog
                  if city_text in {_name(row.get("name")), _name(row.get("name_en"))}]
    if (len(cities) != 1 or type(cities[0].get("country_id")) is not int
            or cities[0]["country_id"] != country_id):
        raise OrderOptionsDenied("salla_destination_city_ambiguous")
    if catalog is not None:
        await recheck_city_catalog_entry(db, owner_id, country_id, cities[0], request)
    return {"receiver_country_code": country_code, "country_id": country_id,
            "city_id": cities[0]["id"], "district_id": None}


# Owner pilot uses the same six country codes as assisted orders. IDs and
# labels are never fabricated; they are read from the merchant's Salla metadata.
MANUAL_COUNTRY_CODES = frozenset({"SA", "QA", "KW", "AE", "BH", "OM"})
MANUAL_LOCATION_MAX_ID = 9007199254740991


def _manual_location_id(value):
    return type(value) is int and 0 < value <= MANUAL_LOCATION_MAX_ID


def _manual_location_label(row):
    for key in ("name", "name_en"):
        value = row.get(key)
        if type(value) is str and 0 < len(value.strip()) <= 180:
            return value.strip()
    raise OrderOptionsDenied("salla_destination_metadata_invalid")


async def read_manual_country_choices(db, owner_id, *, request=None, integration_reader=None):
    request, integration_reader = _resolve_salla_readers(request, integration_reader)
    await _scope(db, owner_id, "metadata.read", integration_reader)
    choices, codes = [], set()
    async for row in _metadata(db, owner_id, "/countries", request, per_page=60):
        code = row.get("code")
        if type(code) is not str or code not in MANUAL_COUNTRY_CODES:
            continue
        if code in codes or not _manual_location_id(row["id"]):
            raise OrderOptionsDenied("salla_destination_country_ambiguous")
        codes.add(code)
        choices.append({"id": row["id"], "code": code, "name": _manual_location_label(row)})
    return choices


def _validate_manual_country(country_code, country_id):
    if (type(country_code) is not str or country_code not in MANUAL_COUNTRY_CODES
            or not _manual_location_id(country_id)):
        raise OrderOptionsDenied("salla_destination_country_ambiguous")


async def read_manual_city_choices(db, owner_id, *, country_code, country_id,
                                   request=None, integration_reader=None):
    _validate_manual_country(country_code, country_id)
    request, integration_reader = _resolve_salla_readers(request, integration_reader)
    countries = await read_manual_country_choices(
        db, owner_id, request=request, integration_reader=integration_reader,
    )
    if not any(row["code"] == country_code and row["id"] == country_id for row in countries):
        raise OrderOptionsDenied("salla_destination_country_ambiguous")
    catalog = await read_city_catalog(db, owner_id, country_code, country_id)
    if catalog is not None:
        return [{"id": row["id"], "country_id": country_id, "name": _manual_location_label(row)}
                for row in catalog]
    choices = []
    async for row in _metadata(
        db, owner_id, f"/countries/{country_id}/cities", request,
        per_page=60, parent=("country", country_id),
    ):
        if (not _manual_location_id(row["id"])
                or type(row.get("country_id")) is not int
                or row["country_id"] != country_id):
            raise OrderOptionsDenied("salla_destination_metadata_invalid")
        choices.append({
            "id": row["id"], "country_id": country_id, "name": _manual_location_label(row),
        })
    return choices


async def read_manual_district_choices(db, owner_id, *, country_code, country_id, city_id,
                                       request=None, integration_reader=None):
    _validate_manual_country(country_code, country_id)
    if not _manual_location_id(city_id):
        raise OrderOptionsDenied("salla_destination_city_ambiguous")
    request, integration_reader = _resolve_salla_readers(request, integration_reader)
    countries = await read_manual_country_choices(
        db, owner_id, request=request, integration_reader=integration_reader,
    )
    if not any(row["code"] == country_code and row["id"] == country_id for row in countries):
        raise OrderOptionsDenied("salla_destination_country_ambiguous")
    catalog = await read_city_catalog(db, owner_id, country_code, country_id)
    if catalog is not None:
        city = next((row for row in catalog if row["id"] == city_id), None)
        if city is None:
            raise OrderOptionsDenied("salla_destination_city_ambiguous")
        await recheck_city_catalog_entry(db, owner_id, country_id, city, request)
    else:
        city = None
        async for row in _metadata(
            db, owner_id, f"/countries/{country_id}/cities", request,
            per_page=60, parent=("country", country_id),
        ):
            if (not _manual_location_id(row["id"]) or type(row.get("country_id")) is not int
                    or row["country_id"] != country_id):
                raise OrderOptionsDenied("salla_destination_metadata_invalid")
            _manual_location_label(row)
            if row["id"] == city_id:
                city = row
        if city is None:
            raise OrderOptionsDenied("salla_destination_city_ambiguous")
    choices = []
    async for row in _metadata(
        db, owner_id, f"/cities/{city_id}/districts", request,
        per_page=60, parent=("city", city_id),
    ):
        # The documented district rows need not contain city_id. The verified
        # fixed endpoint is already bound to the selected city. Reject any
        # explicit contradictory parent instead of guessing.
        if (not _manual_location_id(row["id"])
                or ("city_id" in row and (type(row["city_id"]) is not int
                                         or row["city_id"] != city_id))):
            raise OrderOptionsDenied("salla_destination_metadata_invalid")
        choices.append({"id": row["id"], "city_id": city_id, "name": _manual_location_label(row)})
    return choices


async def resolve_selected_destination(db, owner_id, *, country_code, country_id, city_id,
                                       district_id, request=None, integration_reader=None):
    """Re-read the source and validate the complete selected identity chain."""
    if district_id is not None and not _manual_location_id(district_id):
        raise OrderOptionsDenied("salla_destination_district_ambiguous")
    districts = await read_manual_district_choices(
        db, owner_id, country_code=country_code, country_id=country_id,
        city_id=city_id, request=request, integration_reader=integration_reader,
    )
    if districts:
        if not any(row["id"] == district_id for row in districts):
            raise OrderOptionsDenied("salla_destination_district_ambiguous")
    elif district_id is not None:
        raise OrderOptionsDenied("salla_destination_district_ambiguous")
    return {"receiver_country_code": country_code, "country_id": country_id,
            "city_id": city_id, "district_id": district_id}


async def _public_bank_choices(db, owner_id, request):
    """Bank identity only, never receiving IBAN/account or receipt contents.

    List Banks has two documented pagination shapes. Both advance a bounded
    numeric page on our fixed path; provider-supplied URLs are never fetched.
    Detailed beneficiary verification still runs during receipt staging.
    """
    result, seen = [], set()
    for page in range(1, 101):
        response = await request(db, owner_id, "GET", "/payment/banks",
                                 params={"page": page, "status": "active"})
        if (type(response) is not dict or response.get("success") is False
                or type(response.get("data")) is not list
                or len(response["data"]) > 100):
            raise OrderOptionsDenied("payment_bank_choices_unavailable")
        for bank in response["data"]:
            if (type(bank) is not dict or type(bank.get("id")) is not int
                    or not 0 < bank["id"] < 2**63 or bank["id"] in seen):
                raise OrderOptionsDenied("payment_bank_choices_unverified")
            seen.add(bank["id"])
            if bank.get("status") == "active":
                name = bank.get("bank_name")
                if type(name) is not str or not name.strip() or len(name) > 120:
                    raise OrderOptionsDenied("payment_bank_name_unavailable")
                result.append({"bank_id": bank["id"], "bank_name": name.strip()})
        pagination = response.get("pagination")
        if pagination is None:
            return result
        if type(pagination) is not dict:
            raise OrderOptionsDenied("payment_bank_pagination_unverified")
        if "totalPages" in pagination:
            current, total = pagination.get("currentPage"), pagination["totalPages"]
            if type(current) is not int or current != page or type(total) is not int or not page <= total <= 100:
                raise OrderOptionsDenied("payment_bank_pagination_unverified")
            if page == total:
                return result
        elif type(pagination.get("current")) is int and pagination["current"] == page:
            if pagination.get("next") in (None, ""):
                return result
            if not response["data"] or type(pagination.get("next")) is not str:
                raise OrderOptionsDenied("payment_bank_pagination_unverified")
        else:
            raise OrderOptionsDenied("payment_bank_pagination_unverified")
    raise OrderOptionsDenied("payment_bank_pagination_limit")


async def _read_private_order_options(
    db: Any, *, owner_id: str, action: SignedOrderOptions,
    enabled: bool = False, request=None, integration_reader=None,
    now: datetime | None = None, bank_visible_amount_enabled: bool = False,
) -> dict:
    if not enabled:
        raise OrderOptionsDenied("order_options_read_disabled")
    clock = now or datetime.now(timezone.utc)
    if clock.tzinfo is None:
        raise OrderOptionsDenied("order_options_clock_untrusted")
    clock = clock.astimezone(timezone.utc)
    if not isinstance(action, SignedOrderOptions):
        raise OrderOptionsDenied("signed_order_options_required")
    request, integration_reader = _resolve_salla_readers(request, integration_reader)
    try:
        private = await load_private_order_fields(
            db, owner_id=owner_id, account_id=action.account_id,
            inbox_id=action.inbox_id, conversation_id=action.conversation_id,
            intent_id=action.intent_id, contact_id=action.source_contact_id,
            now=clock, with_revision=True,
        )
        if (type(private.get("last_message_id")) is not int
                or private["last_message_id"] > action.source_message_id):
            raise OrderOptionsDenied("stale_options_customer_message")
        destination = await resolve_private_destination(
            db, owner_id, country_code=action.receiver_country_code,
            city_name=private["fields"].get("city_name"),
            request=request, integration_reader=integration_reader,
        )
        products = [await read_exact_product(
            db, owner_id, product_id, request=request,
            integration_reader=integration_reader,
        ) for product_id in action.product_ids]
        rates = await read_shipping_rate_candidates(
            db, owner_id, country_id=destination["country_id"],
            city_id=destination["city_id"],
            postal_code=private["fields"].get("postal_code"),
            request=request, integration_reader=integration_reader,
        )
        methods = await read_checkout_payment_methods(
            db, owner_id, request=request, integration_reader=integration_reader,
        )
        if not rates:
            raise OrderOptionsDenied("no_verified_shipping_choices")
        # Never broaden the order builder's reviewed enum to a provider slug.
        supported = [method for method in
                     methods["eligible_create_order_method_candidates"]
                     if method in ("mada", "credit_card", "bank")]
        if not supported:
            raise OrderOptionsDenied("no_verified_payment_choices")
        # Explicitly enabled simplified bank intake requires no bank choice or
        # beneficiary GET. The method itself must still come from the current
        # provider or previously approved payment-history contract.
        amount_policy = bank_visible_amount_enabled is True and "bank" in supported
        banks = (await _public_bank_choices(db, owner_id, request)
                 if "bank" in supported and not amount_policy else [])
        if "bank" in supported and not banks and not amount_policy:
            supported.remove("bank")
        if not supported:
            raise OrderOptionsDenied("no_verified_payment_choices")
        # A simultaneous customer edit invalidates these choices. No stale
        # private destination can be paired with a later vault revision.
        await require_unchanged_private_vault(
            db, owner_id=owner_id, account_id=action.account_id,
            inbox_id=action.inbox_id, conversation_id=action.conversation_id,
            intent_id=action.intent_id, contact_id=action.source_contact_id,
            expected_revision=private["revision"],
            expected_vault_ref=private["vault_ref"], now=clock,
        )
    except (PrivateOrderFieldDenied, SourceUnavailable):
        # Omit underlying values/provider errors from HTTP/logging responses.
        raise OrderOptionsDenied("private_order_options_unavailable") from None
    finished = clock if now is not None else datetime.now(timezone.utc)
    if finished - clock > timedelta(minutes=2):
        raise OrderOptionsDenied("order_options_sources_stale")
    return {
        "state": "options_ready", "read_only": True,
        "products": products, "shipping_rates": rates,
        "payment_methods": supported,
        "payment_bank_ids": [bank["bank_id"] for bank in banks],
        "payment_bank_choices": banks,
        **({"bank_receipt_policy": CLASSIFICATION_POLICY} if amount_policy else {}),
        "vault_ref": private["vault_ref"], "vault_revision": private["revision"],
        "destination": destination,
        "final_total_sar": None, "pricing_mode": "salla_post_create",
        "expires_at": (finished + timedelta(minutes=5)).isoformat(),
    }


async def read_private_order_options(db: Any, **kwargs) -> dict:
    """One bounded native read, including all metadata pages and OAuth reads."""
    try:
        async with asyncio.timeout(OPTIONS_TIMEOUT_SECONDS):
            return await _read_private_order_options(db, **kwargs)
    except TimeoutError:
        raise OrderOptionsDenied("order_options_read_deadline") from None
