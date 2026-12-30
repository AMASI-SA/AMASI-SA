"""Browser-page boundaries layered on the existing per-account financial scopes."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import re

from fastapi import HTTPException

BASE = "/operational-balances"
API = "/api" + BASE
ASSETS = frozenset({"bank", "cash", "provider", "pos_receivable", "ad_account"})
PROVIDERS = frozenset({"tabby", "tamara", "salla", "emkan", "paypal"})
WRITE_ENTRY = "تسجيل الحركات الممنوحة على الحسابات والجهات المحددة"


def _page(key, label, url=None, *, write=None):
    return {"id": "balances." + key, "label": label, "section": "balances", "section_label": "الأرصدة التشغيلية",
            "to": url or f"{BASE}?view={key}",
            **({"write_label": write} if write else {})}


OPERATIONAL_WEB_PAGES = (
    _page("home", "رئيسية الأرصدة التشغيلية", BASE),
    _page("assets", "الأصول والحسابات"), _page("parties", "الأشخاص والجهات"),
    _page("log", "سجل الحركات المالية", BASE + "/daily-movements", write="عكس حركة مالية ضمن الصلاحيات الممنوحة"),
    _page("entry", "حركة مالية جديدة", write=WRITE_ENTRY),
    _page("refund", "رد مبلغ لعميل برقم الطلب", write="تسجيل ومتابعة رد المبلغ حسب صلاحيات الحساب"),
    _page("customer-collections", "تحصيل متبقي طلب عميل", write="توثيق التحصيل المنفذ وعمولته على الحساب المصرح به"),
    _page("review", "الطلبات التي تحتاج مراجعة", BASE + "?view=reviews"),
    _page("collections", "مراجعة تحصيلات الموصلين", write="اعتماد أو رفض الإيصالات المخصصة"),
    _page("position", "المركز المالي للحسابات المخصصة"),
    _page("tools", "العمليات والكشوف"),
    _page("statements", "كشوف منصات الدفع ومطابقتها", BASE + "/provider-statements",
          write="رفع كشف المنصة المخصصة واعتماد مطابقته"),
    _page("fees", "إعداد عمولات المنصات", BASE + "/provider-fees"),
    _page("reports", "المركز المالي الشامل والتقارير التفصيلية", BASE + "/financial-position"),
    _page("returns", "مرتجعات الأصناف", BASE + "/customer-returns"),
    _page("exchanges", "استبدال الأصناف", BASE + "/customer-exchanges"),
    _page("specialized", "الأرصدة الافتتاحية والإعدادات المتخصصة"),
    _page("access", "تحديد حسابات وعمليات الموظفين", BASE + "/access"),
)
# These existing source-evidence approvals require the native bank_manage owner
# boundary. They are separate from assignable employee pages: balances.review
# grants scoped order issues, not authority to approve historical source facts.
# The shared context and receipt APIs retain their own existing policies.
OPERATIONAL_OWNER_REVIEW_PAGES = (
    {"id": "balances.shipping_review", "to": BASE + "/shipping-review",
     "owner_only": True, "owner_permission": "bank_manage",
     "api_paths": ("/completed-shipping-fees/preview", "/completed-shipping-fees/approve")},
    {"id": "balances.provider_history", "to": BASE + "/provider-history",
     "owner_only": True, "owner_permission": "bank_manage",
     "api_paths": ("/provider-history-reviews", "/provider-history-reviews/approve")},
)
_OWNER_REVIEW_API_PATHS = frozenset(path for page in OPERATIONAL_OWNER_REVIEW_PAGES for path in page["api_paths"])
_OWNER_EVIDENCE_API_PATHS = frozenset({'/driver-delivery-adoptions/preview', '/driver-delivery-adoptions/confirm',
    '/cancelled-delivery-reviews/preview', '/cancelled-delivery-reviews/confirm'})
SCOPE_REPORTS = frozenset({"reports", "specialized", "access"})
WORKSPACE = frozenset(p["id"] for p in OPERATIONAL_WEB_PAGES if p["id"] != "balances.statements" and p["id"].split(".")[1] not in SCOPE_REPORTS)


def _deny():
    raise HTTPException(403, detail={"code": "web_page_permission_required"})


def _allow(modes, *keys, write=False):
    if not any(modes.get("balances." + key) in (("write",) if write else ("read", "write")) for key in keys):
        _deny()


def enforce_operational_web_pages(modes, path, method, query=None):
    if modes is None or not path.startswith(API + "/"):
        return
    path = path[len(API):].rstrip("/")
    query = query or {}
    if path in _OWNER_REVIEW_API_PATHS | _OWNER_EVIDENCE_API_PATHS:
        # No employee page grant delegates these owner approvals. Owners and
        # unmanaged clients still pass through the canonical router's scope.
        _deny()
    if path == "/inventory" or path.startswith(("/inventory-", "/standalone-inventory/")):
        # The product workspace catalogue applies its own exact route and method checks.
        return
    # This saved projection is separately restricted to the owner by its
    # route. Staff page grants never authorize its contents.
    if (path == "/workspace/monitoring"
            or re.fullmatch(r"/workspace/monitoring/[a-z_]+", path)
            or path == "/workspace/monitoring/orders/native-salla-gaps"
            or path == "/workspace/monitoring/settlements/receipt-preview"):
        if method == "GET":
            return
        _deny()
    if path in {"/workspace/context", "/workspace/bootstrap"} and method == "GET":
        if not modes.keys() & (WORKSPACE - {"balances.returns", "balances.exchanges", "balances.fees"}):
            _deny()
        if str(query.get("home_preview", "")).lower() in {"true", "1", "on", "yes", "y", "t"}:
            _allow(modes, "home")
        return
    if path == "/workspace/home" and method == "GET":
        return _allow(modes, "home")
    if path == "/workspace/directory" and method == "GET":
        return _allow(modes, "assets" if query.get("group") == "assets" else "parties")
    if path == "/workspace/position" and method == "GET":
        return _allow(modes, "position")
    if path == "/workspace/report" and method == "GET":
        return _allow(modes, "reports", "position", "specialized")
    if path == "/workspace/options" and method == "GET":
        operation = query.get("operation")
        if operation == "filter":
            return _allow(modes, "log", "review")
        if operation == "courier.review":
            return _allow(modes, "collections")
        return _allow(modes, "entry")
    match = re.fullmatch(r"/workspace/(?:selection|resource)/([^/]+)/[^/]+", path)
    if match and method == "GET":
        return _allow(modes, "entry", "log", "review", "collections", "assets" if match[1] in ASSETS else "parties")
    if re.fullmatch(r"/workspace/read-demand/[a-f0-9]{64}", path) and method == "DELETE":
        # Cancels only this authenticated actor/tenant's existing consumer lease.
        if not modes.keys() & WORKSPACE:
            _deny()
        return
    if path == "/workspace/parties" and method == "GET":
        kind = query.get("kind")
        return _allow(modes, "assets" if kind in ASSETS else "parties") if kind else _allow(modes, "assets", "parties")
    if re.fullmatch(r"/workspace/supplier-invoices/[^/]+/[^/]+", path) and method == "GET":
        return _allow(modes, "parties", "log")
    if re.fullmatch(r"/workspace/movements/[^/]+/reverse", path) and method == "POST":
        return _allow(modes, "log", write=True)
    if path == "/workspace/movements" and method == "GET":
        return _allow(modes, "log")
    match = re.fullmatch(r"/workspace/specialist/(returns|exchanges|fees|reports|specialized|access)", path)
    if match and method == "GET":
        return _allow(modes, match[1])
    if path == "/workspace/order-issues" and method == "GET":
        return _allow(modes, "review")
    match = re.fullmatch(r"/workspace/(?:ledger|statements|history)/([^/]+)/[^/]+", path)
    if match and method == "GET":
        return _allow(modes, "assets" if match[1] in ASSETS else "parties")
    if re.fullmatch(r"/workspace/courier-months/[^/]+(?:/(?:entries|archive))?", path) and method == "GET":
        return _allow(modes, "parties", "collections")
    if re.fullmatch(r"/workspace/courier-months/[^/]+/(?:rollover|\d{4}-\d{2}/close)", path) and method == "POST":
        return _allow(modes, "collections", write=True)
    if path in {"/workspace/entries", "/workspace/ad-funding-quote"} and method == "POST":
        return _allow(modes, "entry", write=True)
    if re.fullmatch(r"/workspace/pending-commands/[^/]+", path) and method in {"GET", "POST", "DELETE"}:
        # Exact action is checked against the actor-bound stored command inside the handler.
        return _allow(modes, "entry", "refund", "customer-collections", write=True)
    if (path == "/workspace/refunds" or path.startswith("/workspace/refunds/")
            or path == "/workspace/mobile-refunds" or path.startswith("/workspace/mobile-refunds/")):
        return _allow(modes, "refund", write=method != "GET")
    if path == "/workspace/customer-adjustments" and method == "GET":
        direction = query.get("direction")
        return _allow(modes, "refund" if direction == "refund" else "customer-collections") if direction in {"refund", "collection"} else _allow(modes, "refund", "customer-collections")
    if path == "/workspace/refund-receipts" or path.startswith("/workspace/refund-receipts/"):
        return _allow(modes, "refund", "customer-collections", write=method != "GET")
    if path == "/workspace/customer-collections" or path.startswith("/workspace/customer-collections/"):
        return _allow(modes, "customer-collections", write=method != "GET")
    if path == "/workspace/reviews" or path.startswith("/workspace/reviews/"):
        return _allow(modes, "collections", write=method != "GET")
    if path == "/provider-statements" or path.startswith("/provider-statements/"):
        return _allow(modes, "statements", write=method != "GET")
    _deny()


@dataclass
class BrowserRequest:
    path: str
    method: str
    query: dict
    provider: str | None = None
    web_revision: tuple | None = None
    managed: bool = False


_CURRENT = ContextVar("operational_web_page_request", default=None)


@contextmanager
def bind_page_request(user, request):
    from customer_refund_access import bind_customer_refund_request
    web = user.get("_session_client") != "amasi_mobile" and not user.get("_mobile_actor_id")
    statement_mobile = request.url.path.rstrip("/").startswith(API + "/provider-statements/mobile")
    token = _CURRENT.set(BrowserRequest(request.url.path, request.method, dict(request.query_params)) if web or statement_mobile else None)
    try:
        with bind_customer_refund_request(request):
            yield
    finally:
        _CURRENT.reset(token)


def request_modes(actor):
    request = _CURRENT.get()
    if request is None:
        return None
    if "web_page_access" not in actor and not request.managed:
        return None
    from web_page_access import configured_page_modes
    modes = configured_page_modes(actor)
    request.managed = modes is not None
    grant = actor.get("web_page_access")
    revision = (actor.get("id"), actor.get("created_by"), isinstance(grant, dict),
                grant.get("revision") if isinstance(grant, dict) else None)
    if request.web_revision is None:
        request.web_revision = revision
    elif request.web_revision != revision:
        raise HTTPException(409, detail={"code": "operational_access_changed"})
    enforce_operational_web_pages(modes, request.path, request.method, request.query)
    return modes


def limit_workspace_policy(policy):
    """Apply the union of granted page capabilities to the already-scoped account policy."""
    from dataclasses import replace
    request = _CURRENT.get()
    if request is None or not request.path.startswith(API + "/workspace/") or policy.owner_override:
        return policy
    modes = request_modes(policy.actor)
    if modes is None:
        return policy
    if request.path.rstrip("/").rsplit("/", 1)[-1] in SCOPE_REPORTS and "/workspace/specialist/" in request.path:
        # This endpoint projects only the current employee's detailed financial policy.
        return policy
    pages = {p.split(".", 1)[1] for p in modes if p in WORKSPACE}
    if pages & {"home", "log", "position", "entry"}:
        kinds = None
    else:
        from operational_balance_access import RESOURCE_KINDS
        kinds = set()
        if "assets" in pages:
            kinds.update(ASSETS)
        if "parties" in pages:
            kinds.update(RESOURCE_KINDS - ASSETS)
        if "returns" in pages:
            kinds.update(("bank", "provider", "courier", "store_driver"))
        if "exchanges" in pages:
            kinds.update(("bank", "supplier", "courier", "store_driver"))
        if "fees" in pages:
            kinds.add("provider")
        if pages & {"refund", "customer-collections"}:
            kinds.update(("bank", "provider"))
        if "collections" in pages:
            kinds.update(("bank", "store_driver", "pos_receivable"))
        if "review" in pages:
            kinds.update(("provider", "courier", "store_driver"))
    if request.path.endswith("/workspace/parties"):
        from operational_balance_access import RESOURCE_KINDS
        kinds = (ASSETS if "assets" in pages else frozenset()) | (RESOURCE_KINDS - ASSETS if "parties" in pages else frozenset())
    resources = [r for r in policy.resources if kinds is None or r["kind"] in kinds]
    if request.path.rstrip("/").endswith("/workspace/context"):
        # Entry pickers and case review need account names, not the directory balances.
        whole = bool(pages & {"home", "position", "log"})
        resources = [row if whole or ("assets" if row["kind"] in ASSETS else "parties") in pages else
                     {**row, "balance": False, "report": False, "print": False} for row in resources]
    # Page grants for view/entry are further intersected with native operation permissions.
    operations = tuple(op for op in policy.operations if (
        (op.startswith("customer.refund") and "refund" in pages) or
        (op == "customer.collection" and "customer-collections" in pages) or
        (op == "courier.review" and "collections" in pages) or
        (op == "movements.reverse" and modes.get("balances.log") == "write") or
        (not op.startswith(("customer.refund", "provider.statement_")) and op not in {"courier.review", "customer.collection", "movements.reverse"} and modes.get("balances.entry") == "write")))
    if resources == policy.resources and operations == policy.operations:
        return policy
    return replace(policy, resources=resources, operations=operations)


def enforce_pending_action(actor, action):
    modes = request_modes(actor)
    if modes is not None:
        _allow(modes, "entry" if action == "entry" else "customer-collections" if action == "customer.collection" else "refund", write=True)


def bind_statement_provider(provider):
    request = _CURRENT.get()
    if request is not None and request.managed:
        if provider not in PROVIDERS or (request.provider is not None and request.provider != provider):
            _deny()
        request.provider = provider


async def statement_access(db, owner, actor):
    """Fresh identity, exact provider reports, page mode and financial operation on each check."""
    from operational_balance_access import load_access
    from operational_balance_store import fail
    policy = await load_access(db, {"id": actor}, owner)
    from provider_statement_access import _active
    owner_account = policy.actor if policy.owner_override else await db['users'].find_one({'id': owner}, {'_id': 0})
    if not _active(policy.actor) or not _active(owner_account):
        fail('provider_statement_account_inactive', 'الحساب أو حساب المالك غير متاح', 403)
    if policy.owner_override:
        return PROVIDERS, PROVIDERS, PROVIDERS
    request = _CURRENT.get()
    modes = request_modes(policy.actor)
    if not modes or not request or not request.path.startswith(API + "/provider-statements"):
        fail("provider_statement_owner_required", "لا توجد صلاحية لكشوف المنصات", 403)
    _allow(modes, "statements", write=request.method != "GET")
    policy.require_enabled()
    from provider_statement_access import shared_statement_grant
    shared = await shared_statement_grant(db, policy.actor, owner)
    if shared is not None:
        if shared["mode"] == "none":
            _deny()
        readable = frozenset(shared["providers"])
        uploadable = readable if shared["mode"] == "write" else frozenset()
        # The independent upload grant never delegates confirmation or legacy
        # saved-file reuse. Existing explicit confirm scopes remain separate.
        confirmable = frozenset(provider for provider in readable if shared["mode"] == "write"
            and policy.can_operation("provider.statement_confirm")
            and all(policy.resource("provider", provider)[key] for key in ("use", "report", "balance"))
            and policy.resource("provider", provider)["movements"] == "all")
        if "/saved-files" in request.path:
            _deny()
        permitted = readable if request.method == "GET" else confirmable if request.path.rstrip("/").endswith("/confirm") else uploadable
        if not permitted or request.provider is not None and request.provider not in permitted:
            _deny()
        return readable, uploadable, confirmable
    readable, uploadable, confirmable = set(), set(), set()
    for provider in PROVIDERS:
        resource = policy.resource("provider", provider)
        if resource["movements"] == "all" and resource["report"] and resource["balance"]:
            readable.add(provider)
            if resource["use"] and modes.get("balances.statements") == "write":
                if policy.can_operation("provider.statement_upload"):
                    uploadable.add(provider)
                if policy.can_operation("provider.statement_confirm"):
                    confirmable.add(provider)
    permitted = readable
    if request.method != "GET":
        permitted = confirmable if request.path.rstrip("/").endswith("/confirm") else uploadable
    if not permitted or (request.provider is not None and request.provider not in permitted):
        _deny()
    return frozenset(readable), frozenset(uploadable), frozenset(confirmable)
