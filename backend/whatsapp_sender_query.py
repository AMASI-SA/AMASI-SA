"""Pure shared query shape for the live sender reader and synthetic preflight."""
from typing import Any


PHONE_FIELDS = (
    "customer_mobile",
    "raw_by_source.salla_direct.customer.mobile",
    "raw_by_source.salla_direct.customer.phone",
)


def sender_recent_filter(*, user_id: str, exact_values: list[Any],
                         oldest: str, tomorrow: str) -> dict[str, Any]:
    # Keep every tenant/date/source restriction in EVERY OR branch. Mongo7
    # can subplan these branches and merge the indexes in date/order order;
    # factoring the same predicates outside OR introduces a blocking sort.
    return {"$or": [
        {
            "user_id": user_id,
            "order_date": {"$gte": oldest, "$lt": tomorrow},
            "raw_by_source.salla_direct": {"$exists": True},
            field: {"$in": list(exact_values)},
        }
        for field in PHONE_FIELDS
    ]}
