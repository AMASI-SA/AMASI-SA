"""Bounded JSON parsing with private, stable error responses."""
import json
import math

from fastapi import HTTPException

PRIVATE_HEADERS = {"Cache-Control": "private, no-store", "Vary": "Cookie, Authorization"}


def api_error(status, code):
    return HTTPException(status, detail={"code": code}, headers=PRIVATE_HEADERS)


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def _constant(value):
    raise ValueError


def _finite(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError
    return number


async def read_payload(request, *, max_bytes):
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "application/json":
        raise api_error(415, "observatory_json_required")
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > max_bytes:
            raise api_error(413, "observatory_payload_too_large")
        chunks.append(chunk)
    try:
        value = json.loads(b"".join(chunks).decode("utf-8"),
                           object_pairs_hook=_object, parse_constant=_constant, parse_float=_finite)
        if not isinstance(value, dict):
            raise ValueError
        return value
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise api_error(422, "observatory_invalid_payload") from None
