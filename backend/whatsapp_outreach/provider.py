"""Fixed-origin Meta client. A send is exactly one HTTP attempt."""
import hashlib
import re

import httpx

from .policy import TEMPLATES

GRAPH = "https://graph.facebook.com/v27.0"


class ProviderUnavailable(ValueError):
    pass


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4,30}", value):
        raise ValueError("invalid_provider_identifier")
    return value


class MetaProvider:
    def __init__(self, token: str, *, transport=None):
        if not isinstance(token, str) or not 16 <= len(token) <= 4096:
            raise ValueError("access_token_required")
        self.token = token
        self.transport = transport

    async def _request(self, method, path, *, params=None, body=None):
        # No redirects, retries, token-in-URL, or arbitrary provider origin.
        async with httpx.AsyncClient(
            timeout=10, follow_redirects=False, transport=self.transport,
            limits=httpx.Limits(max_connections=2),
        ) as client:
            return await client.request(method, GRAPH + path, params=params, json=body,
                                        headers={"Authorization": "Bearer " + self.token})

    async def _get(self, path, params):
        try:
            response = await self._request("GET", path, params=params)
            if response.status_code != 200:
                raise ProviderUnavailable("meta_read_failed")
            result = response.json()
            if not isinstance(result, dict):
                raise ValueError
            return result
        except (httpx.HTTPError, ValueError):
            raise ProviderUnavailable("meta_read_failed") from None

    async def binding(self, waba_id: str, phone_id: str):
        account = await self._get("/" + identifier(waba_id), {"fields": "id,currency"})
        if str(account.get("id")) != waba_id or account.get("currency") not in {"SAR", "USD"}:
            raise ProviderUnavailable("billing_currency_not_priced")
        rows = (await self._get("/" + identifier(waba_id) + "/phone_numbers",
                               {"fields": "id,display_phone_number", "limit": 100})).get("data")
        if not isinstance(rows, list):
            raise ProviderUnavailable("phone_binding_unverified")
        matches = [r for r in rows if isinstance(r, dict) and str(r.get("id")) == identifier(phone_id)]
        if len(matches) != 1:
            raise ProviderUnavailable("phone_binding_unverified")
        digits = re.sub(r"\D", "", str(matches[0].get("display_phone_number", "")))
        if not re.fullmatch(r"9665[0-9]{8}", digits):
            raise ProviderUnavailable("sender_binding_unverified")
        return digits[-4:]

    async def approved_template(self, settings, kind):
        name = TEMPLATES[kind]["name"]
        result = await self._get("/" + identifier(settings["waba_id"]) + "/message_templates",
                                 {"name": name, "fields": "id,name,language,status,category,components", "limit": 100})
        rows = result.get("data")
        if not isinstance(rows, list):
            return False
        matches = [r for r in rows if isinstance(r, dict) and r.get("name") == name and r.get("language") == "ar"]
        if len(matches) != 1 or matches[0].get("status") != "APPROVED":
            return False
        if matches[0].get("category") not in ({"MARKETING"} if kind == "cart" else {"UTILITY", "MARKETING"}):
            return False
        components = matches[0].get("components", [])
        if not isinstance(components, list):
            return False
        bodies = [c.get("text") for c in components if isinstance(c, dict) and c.get("type") == "BODY"]
        if bodies != [TEMPLATES[kind]["body_text"]]:
            return False
        buttons = [c.get("buttons") for c in components if isinstance(c, dict) and c.get("type") == "BUTTONS"]
        if len(buttons) != 1 or not isinstance(buttons[0], list) or len(buttons[0]) != 2:
            return False
        url, stop = buttons[0]
        if not isinstance(url, dict) or not isinstance(stop, dict):
            return False
        return (url.get("type") == "URL"
                and url.get("url") == settings["store_origin"] + "/{{1}}"
                and stop.get("type") == "QUICK_REPLY" and stop.get("text") == "إيقاف الرسائل")

    async def send_once(self, phone_id: str, body: dict):
        # Even an HTTP error with an unreadable ACK is terminal for retries.
        try:
            response = await self._request("POST", "/" + identifier(phone_id) + "/messages", body=body)
            if response.status_code >= 500 or 300 <= response.status_code < 400:
                return {"state": "uncertain", "reason": "provider_ack_unknown"}
            if not 200 <= response.status_code < 300:
                return {"state": "failed", "reason": "provider_rejected"}
            data = response.json()
            messages = data.get("messages", []) if isinstance(data, dict) else []
            value = messages[0].get("id") if len(messages) == 1 and isinstance(messages[0], dict) else None
            if not isinstance(value, str) or not 7 <= len(value) <= 512 or not value.startswith("wamid."):
                raise ValueError
            return {"state": "accepted", "reason": "provider_accepted",
                    "provider_message_key": hashlib.sha256(value.encode()).hexdigest()}
        except (httpx.HTTPError, ValueError):
            return {"state": "uncertain", "reason": "provider_ack_unknown"}
