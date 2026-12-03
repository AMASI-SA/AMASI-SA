"""Opt-in typed Google actions through Mezan's existing approval gateway.

No raw Google operations, credentials, identity or delegation inputs are exposed.
Discovery does not import the write stack unless the operator enables it.
"""
from .google_ads import GOOGLE_READ_SCOPE, GOOGLE_WRITE_SCOPE, resolve_actor, write_enabled

NAMES = frozenset("mezan_google_ads_" + suffix for suffix in
                  ("save_draft", "preview", "execute", "reconcile", "proposal"))
PROPOSAL_ID = {"type": "string", "pattern": "^[a-f0-9]{32}$", "minLength": 32, "maxLength": 32}
DIGEST = {"type": "string", "pattern": "^[a-f0-9]{64}$", "minLength": 64, "maxLength": 64}
KEY = {"type": "string", "pattern": "^[A-Za-z0-9_-]{1,128}$", "minLength": 1, "maxLength": 128}


def descriptors(tool_factory):
    if not write_enabled():
        return []
    from integrations_control_center.google_ads_routes import DraftCreate
    from integrations_control_center.google_ads_campaign_contract import GoogleCampaignActionInput

    draft_schema = DraftCreate.model_json_schema()
    preview_schema = GoogleCampaignActionInput.model_json_schema()
    preview_schema["properties"]["idempotency_key"] = KEY
    preview_schema["required"] = [*preview_schema["required"], "idempotency_key"]
    descriptions = [
        ("save_draft", "Save Google campaign draft",
         "Save an account-scoped typed draft in Mezan. Does not create a Google campaign. Reuse the idempotency key only for identical input; use a new key for a revised draft.", draft_schema),
        ("preview", "Preview Google campaign change",
         "Prepare a native Mezan proposal and run Google's validate-only preflight. No live campaign write. Show the exact action, account, before/planned settings, currency, budget and expiry to the user. Retain proposal_id and confirmation_digest for approval. New campaigns are created PAUSED; enable is a separate proposal.", preview_schema),
        ("execute", "Execute approved Google change",
         "Changes live Google Ads and may affect spending or remove entities. Execute only the exact proposal the user approved, using its returned confirmation_digest. Never invent approval or substitute another proposal. Existing delegation, budget bounds, expiry, credential epoch, stale-state and idempotency checks apply. After an unknown outcome call proposal/reconcile, not a replacement mutation.",
         {"type": "object", "properties": {"proposal_id": PROPOSAL_ID, "confirmation_digest": DIGEST}, "required": ["proposal_id", "confirmation_digest"], "additionalProperties": False}),
        ("reconcile", "Reconcile Google change result",
         "Read back an uncertain native proposal and update Mezan's execution record. Never resubmits the Google mutation. A pending result remains uncertain until verified; respect reconcile_after.",
         {"type": "object", "properties": {"proposal_id": PROPOSAL_ID}, "required": ["proposal_id"], "additionalProperties": False}),
        ("proposal", "Read Google change proposal",
         "Read a tenant-scoped proposal, planned settings, budget, digest and latest execution outcome. This does not authorize or execute it.",
         {"type": "object", "properties": {"proposal_id": PROPOSAL_ID}, "required": ["proposal_id"], "additionalProperties": False}),
    ]
    tools = []
    for suffix, title, description, schema in descriptions:
        tool = tool_factory("mezan_google_ads_" + suffix, title, description)
        tool["inputSchema"] = schema
        tool["annotations"].update(readOnlyHint=suffix == "proposal", destructiveHint=suffix == "execute",
                                   idempotentHint=True, openWorldHint=suffix in {"preview", "execute", "reconcile"})
        for scheme in tool["securitySchemes"]:
            scheme["scopes"] += [GOOGLE_READ_SCOPE, GOOGLE_WRITE_SCOPE]
        tools.append(tool)
    return tools


async def invoke(db, name, principal, arguments, *, client_factory=None):
    from integrations_control_center.google_ads_client import GoogleAdsClient
    from integrations_control_center.google_ads_campaign_contract import GoogleCampaignActionInput
    from integrations_control_center.google_ads_routes import DraftCreate, Approval, save_draft
    from integrations_control_center.google_ads_management import (
        preview_google_action, execute_google_proposal, reconcile_google_proposal, get_proposal, public_proposal,
    )

    actor = await resolve_actor(db, principal, write=True)
    factory = client_factory or GoogleAdsClient
    if name == "mezan_google_ads_save_draft":
        return await save_draft(db, actor, DraftCreate.model_validate(dict(arguments)))
    if name == "mezan_google_ads_preview":
        body = GoogleCampaignActionInput.model_validate(dict(arguments))
        if not body.idempotency_key:
            raise ValueError("idempotency_key is required")
        return await preview_google_action(db, actor, body, client_factory=factory)
    if name == "mezan_google_ads_execute":
        approval = Approval.model_validate({"confirmation_digest": arguments["confirmation_digest"]})
        return await execute_google_proposal(db, actor, arguments["proposal_id"], approval.confirmation_digest, client_factory=factory)
    if name == "mezan_google_ads_reconcile":
        return await reconcile_google_proposal(db, actor, arguments["proposal_id"], client_factory=factory)
    if name == "mezan_google_ads_proposal":
        return public_proposal(await get_proposal(db, actor["user_id"], arguments["proposal_id"]))
    raise ValueError("Unknown Google Ads write tool")
