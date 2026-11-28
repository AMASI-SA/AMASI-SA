"""Search bounded pages of one actor's immutable directory generation.

Only display rows are indexed. The canonical snapshot, money reducers, fresh
authorization and source-revision fences remain owned by their existing paths.
"""
import re

from demand_read_store import (
    ROWS, InvalidReadSpec, ProjectionUnavailable, _ready_manifest,
)
from operational_workspace_read_builders import directory_search, selected_kinds


async def read_directory_page(db, spec, filters, *, offset=0, limit=24, snapshot=None):
    if (spec.get("family") != "operational_directory"
            or spec.get("filters") != {"group": filters.get("group")}
            or type(offset) is not int or offset < 0
            or type(limit) is not int or not 1 <= limit <= 24):
        raise InvalidReadSpec("read_directory_invalid")
    kinds = selected_kinds(filters, groups=True)
    manifest = await _ready_manifest(db, spec, snapshot)
    if manifest is None:
        return None
    if not manifest["paged"]:
        raise ProjectionUnavailable("read_directory_invalid")
    scope = {"projection_id": manifest["_id"], "generation": manifest["generation"],
             "owner_id": spec["owner_id"], "actor_id": spec["actor_id"]}
    # Filtering makes page ordinals non-contiguous. Prove the full immutable
    # generation is present before counting matches, including empty searches.
    complete = {**scope, "directory_kind": {"$in": list(selected_kinds(spec["filters"], groups=True))},
                "directory_name": {"$type": "string"}}
    if await db[ROWS].count_documents(complete) != manifest["total"]:
        raise ProjectionUnavailable("read_projection_incomplete")
    query = {**scope, "directory_kind": {"$in": list(kinds)}}
    term = directory_search(filters.get("q"))
    if term:
        # Preserve the former literal substring match, never user regex syntax.
        query["directory_name"] = {"$regex": re.escape(term)}
    total = await db[ROWS].count_documents(query)
    size = min(limit, max(0, total - offset))
    items = []
    if size:
        rows = await db[ROWS].find(query, {"_id": 0, "value": 1}).sort("ordinal", 1).skip(offset).limit(size).to_list(size)
        if len(rows) != size:
            raise ProjectionUnavailable("read_projection_incomplete")
        items = [row["value"] for row in rows]
    header = {**manifest["header"],
              "kinds": [kind for kind in manifest["header"]["kinds"] if kind in kinds],
              "has_cash": manifest["header"]["has_cash"] and "cash" in kinds}
    return {"header": header, "items": items, "total": total,
            "snapshot": manifest["generation"], "generated_at": manifest["generated_at"]}
