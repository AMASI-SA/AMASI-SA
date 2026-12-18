"""Route every existing saved operational incident into separate Monitoring.

These are source incidents, not certified missing journals or commands to
retry a financial writer. Original balances and source records are read only.
"""
from datetime import datetime
import re
from operational_monitor_projection_integrity import MAX_PROJECTION_ROWS
from operational_monitor_snapshot_publisher import VALID_CATEGORIES, fingerprint
from operational_monitor_saved_shipping_issues import shipping_issue

LABELS = {
    "canonical_salla_source_missing": "نسخة الطلب الأصلية من سلة غير متاحة؛ يلزم جلب المصدر قبل التحقق من أثره",
    "canonical_salla_refresh_required": "بيانات الطلب المحفوظة أقدم من مصدر سلة؛ يلزم تحديث المصدر الأصلي",
    "mz2_product_cost_incomplete": "تكلفة المنتج أو قطعة المورد غير مكتملة؛ استكمل دليل التكلفة دون إيقاف أصل تحصيل الطلب",
    "operational_shipping_original_date_unproven": "تاريخ استحقاق أجرة الشحن الأصلي غير مثبت؛ يلزم دليل التاريخ قبل قيد الأجرة",
    "operational_prepaid_shipping_original_date_unproven": "تاريخ أجرة الشحن المدفوعة غير مثبت في المصدر الأصلي",
    "operational_delivery_current_shipment_required": "لا توجد شحنة حالية مثبتة للطلب؛ راجع ربط الشحنة الأصلية",
    "operational_delivery_driver_assignment_required": "تعيين المندوب غير مثبت؛ استكمل ربطه بالتوصيل الأصلي",
    "operational_delivery_courier_identity_ambiguous": "هوية شركة الشحن ملتبسة؛ يلزم تحديدها من دليل الشحنة",
    "operational_delivery_shipment_inactive": "الشحنة المرتبطة غير نشطة؛ يلزم تحديد الشحنة الصحيحة",
    "operational_delivery_shipment_source_missing": "مصدر الشحنة الأصلية غير متاح؛ لا يمكن إثبات استحقاق أجرتها",
    "operational_delivery_order_waybill_unproven": "ربط بوليصة الشحن بالطلب غير مثبت",
    "operational_return_waybill_native_evidence_required": "يلزم دليل بوليصة الإرجاع الأصلي قبل احتساب أجرة الإرجاع",
    "operational_prepaid_shipping_completion_timestamp_missing": "وقت اكتمال الشحن غير محفوظ؛ يلزم إثبات وقت استحقاق الأجرة",
    "operational_prepaid_shipping_source_stale": "دليل الشحن المدفوع قديم؛ يلزم مصدر حديث مطابق للشحنة",
    "operational_prepaid_shipping_evidence_incomplete": "دليل الشحن المدفوع غير مكتمل؛ استكمل المصدر قبل قيد الأجرة",
    "shipping_identity_or_rate_incomplete": "هوية شركة الشحن أو التعرفة غير مكتملة؛ استكمل دليل الأجرة",
    "courier_cod_collection_proof_required": "دليل تحصيل شركة الشحن للدفع عند الاستلام غير مكتمل",
    "shipping_cod_amount_unavailable": "مبلغ التحصيل عند الاستلام غير مثبت في مصدر الشحنة",
    "driver_fee_evidence_conflict": "دليل أجرة المندوب متعارض؛ راجع الأجرة منفصلة عن أصل التحصيل",
    "provider_refund_execution_evidence_required": "طلب الاسترداد لا يثبت تنفيذه؛ يلزم مرجع تنفيذ الاسترداد الأصلي",
    "provider_payment_method_unknown": "مزود الدفع غير محدد من دليل الدفع الأصلي",
    "provider_payment_method_conflict": "طرق الدفع المحفوظة متعارضة؛ يلزم تحديد التحصيل الصحيح",
    "provider_capture_original_basis_required": "أساس تحصيل الطلب الأصلي غير مكتمل؛ يلزم دليل المبلغ وتاريخ التحصيل",
    "provider_capture_acquisition_pending": "قراءة دليل التحصيل الأصلي ما زالت معلقة",
    "provider_capture_evidence_incomplete": "دليل التحصيل غير مكتمل؛ استكمل إثبات أصل المبلغ",
    "provider_fee_policy_incomplete_or_ambiguous": "سياسة العمولة غير مكتملة؛ تعالج العمولة منفصلة عن أصل تحصيل الطلب المثبت",
    "provider_original_capture_date_unproven": "تاريخ تحصيل مزود الدفع الأصلي غير مثبت",
    "provider_statement_order_total_conflict": "إجمالي الطلب في كشف المزود لا يطابق المصدر؛ راجع الربط دون إنشاء قيد مكرر",
    "provider_statement_identity_conflict": "هوية العملية في كشف المزود متعارضة مع المصدر",
    "provider_statement_overlap_ambiguous": "توجد تغطية متداخلة في كشوف المزود؛ يلزم إزالة الالتباس قبل اعتمادها",
}

HOLD_LABELS = {
    "prospective_native_read_forbidden": "قراءة معاملات الدفع من سلة متوقفة أو مرفوضة؛ تحقق من إذن القراءة قبل استئناف جلب الدليل",
    "prospective_native_authentication_required": "ربط سلة يحتاج إعادة توثيق قبل قراءة دليل الدفع",
    "prospective_native_rate_limited": "سلة حدّت سرعة قراءة معاملات الدفع؛ ينتظر الجلب موعد المحاولة المسموح",
    "prospective_native_read_unavailable": "تعذر جلب معاملات الدفع من سلة؛ يلزم استعادة قراءة المصدر",
    "prospective_current_paid_basis_missing": "إثبات أصل الدفع الحالي غير مكتمل في المصدر؛ العمولة تعالج بصورة مستقلة",
    "prospective_order_clock_or_cutoff_invalid": "تاريخ الطلب أو التحصيل لا يطابق فترة بدء الأرصدة؛ يلزم إثبات التاريخ الأصلي",
}


def issue_label(code):
    return LABELS.get(code, "حالة محفوظة تحتاج مراجعة دليل المصدر وربطه بالقيد الأصلي دون إنشاء قيد مكرر")


def issue_category(issue):
    code = issue.get("code", "")
    if shipping_issue(issue):return "shipping"
    if code.startswith("canonical_salla_"):return "orders"
    if code.startswith("mz2_product_cost_"):return "inventory"
    if code.startswith("supplier_"):return "suppliers"
    if code.startswith("provider_statement_"):return "settlements"
    if code.startswith("provider_refund_"):return "refund_sources"
    if code.startswith("provider_fee_"):return "gateway_fees"
    if code.startswith(("provider_", "operational_order_bank_")):return "order_payments"
    if code.startswith("employee_salary_"):return "payroll"
    if code.startswith("ad_fx_"):return "fx"
    if code.startswith(("ad_", "advertising_")):return "advertising"
    return "other"


def prepared_saved_source_issues(snapshot, *, owner_id):
    if (not isinstance(snapshot,dict) or snapshot.get("_id")!=owner_id
            or snapshot.get("owner_id")!=owner_id or snapshot.get("status")!="active"):
        raise ValueError("saved operational issue owner snapshot unavailable")
    engine=snapshot.get("engine")
    issues=engine.get("issues") if isinstance(engine,dict) else None
    if not isinstance(issues,list) or len(issues)>MAX_PROJECTION_ROWS:
        raise ValueError("saved operational issue inventory unavailable")
    try:
        stamp=datetime.fromisoformat(engine["as_of"].replace("Z","+00:00"))
        if stamp.utcoffset() is None:raise ValueError("unzoned")
    except (KeyError,ValueError,TypeError,AttributeError) as exc:
        raise ValueError("saved operational issue observation time unavailable") from exc
    by_category={name:[] for name in VALID_CATEGORIES};seen=set()
    for ordinal,issue in enumerate(issues):
        if not isinstance(issue,dict) or not isinstance(issue.get("code"),str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,79}",issue["code"]):
            raise ValueError("saved operational issue code invalid")
        category,code=issue_category(issue),issue["code"]
        source=issue.get("source_id")
        # This exact identified subset is already collected by the dedicated
        # shipping reader. Retain anonymous/overlong incidents here as unknown
        # source cases, rather than losing them or inventing shipping entries.
        if (category=="shipping" and isinstance(source,str) and 0<len(source)<=130
                and len("shipping_issue:"+source+":"+code)<=180):
            continue
        number=issue.get("order_number")
        number=str(number) if type(number) in (str,int) else ""
        number=number if number.isascii() and number.isdecimal() and len(number)<=150 else ""
        identity=fingerprint(["saved-operational-issue-v1",owner_id,category,code,
                              str(source) if type(source) in (str,int) else None,
                              number,issue.get("component") if type(issue.get("component")) is str else None,
                              ordinal if source is None and not number else None])
        if identity in seen:continue
        seen.add(identity)
        by_category[category].append({
            "source_id":"saved-issue:"+identity,
            "reference":number or "حالة مصدر محفوظة "+identity[:12],
            "source_type":"saved_operational_source_incident",
            "status":"needs_review" if source is not None or number else "source_unavailable",
            "reason_code":code,"reason_label":issue_label(code),
        })
    return {category:{"category":category,"coverage":"partial","count":None,
            "observed_count":len(rows),"findings":rows,"source_reads_performed":True,
            "financial_posting_performed":False,
            "provenance":"saved_operational_source_incidents_not_committed_ledger_inventory"}
            for category,rows in by_category.items()}


async def collect_saved_source_issues(db, owner_id):
    from operational_state_pages import read_view
    state=await read_view(db,{"_id":owner_id,"owner_id":owner_id},
                          {"_id":1,"owner_id":1,"status":1,"engine.as_of":1,"engine.issues":1})
    return prepared_saved_source_issues(state,owner_id=owner_id)
