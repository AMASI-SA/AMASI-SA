#!/usr/bin/env python3
"""Read-only deployed discovery/metadata checks; never calls advertising writes."""
import argparse
import json
import urllib.request

REQUIRED = {"capabilities", "accounts", "profiles", "pixels", "search_products", "targeting_options",
            "workspace", "campaign", "save_draft", "preview", "execute", "publication", "review", "reconcile",
            "upload_file_video", "media_status", "change_preview", "change_execute", "change_proposal", "change_reconcile"}


def verify(base_url):
    base = base_url.rstrip("/")
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}).encode()
    request = urllib.request.Request(base + "/api/ai/mcp", data=body,
        headers={"Content-Type": "application/json", "Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=30) as response:
        payload = json.load(response)
    tools = {t["name"]: t for t in payload["result"]["tools"]}
    expected = {"mezan_snapchat_" + s for s in REQUIRED}
    missing = sorted(expected - tools.keys())
    if missing:
        raise ValueError("Snapchat tools missing or runtime gates disabled: " + ", ".join(missing))
    upload = tools["mezan_snapchat_upload_file_video"]
    if upload.get("_meta", {}).get("openai/fileParams") != ["file"]:
        raise ValueError("ChatGPT file transfer extension missing")
    for name in expected:
        if "mezan:snapchat_ads:read" not in tools[name]["securitySchemes"][0]["scopes"]:
            raise ValueError("Snapchat read scope missing")
    if not tools["mezan_snapchat_execute"]["annotations"]["destructiveHint"]:
        raise ValueError("Paid execution annotation missing")
    with urllib.request.urlopen(base + "/api/.well-known/oauth-protected-resource", timeout=30) as response:
        metadata = json.load(response)
    if not {"mezan:snapchat_ads:read", "mezan:snapchat_ads:write"} <= set(metadata["scopes_supported"]):
        raise ValueError("Snapchat OAuth scopes not advertised")
    return {"discovery_verified": True, "snapchat_tool_count": len(expected),
            "authenticated_account_reads_verified": False, "paid_publication_tested": False,
            "note": "Discovery is not proof of owner grant, provider access, video upload or paid delivery."}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="https://mezansalla.com")
    args = parser.parse_args()
    print(json.dumps(verify(args.url), ensure_ascii=False))
