import { paymentFeeEstimateLabel } from "./paymentFeeRows";

const finiteAmount = (value) => {
    if (!(typeof value === "number" || typeof value === "string" && value.trim() !== "")) return null;
    const parsed = Number(value);
    return Number.isFinite(parsed) ? parsed : null;
};

/** An explicit incomplete fee total must never become a zero-fee profit. */
export function paymentFeeCompleteness(totals = {}, { legacySummary = false } = {}) {
    // The original summary can send null alongside its itemized fee amounts.
    // Modern summaries use null as an explicit refusal to certify the total.
    const components = ["other_payment_fees", "tamara_fees", "tabby_fees",
        "emkan_fees", "bank_fees", "ad_bank_commission_fees"]
        .filter(key => Object.prototype.hasOwnProperty.call(totals, key));
    const itemizedLegacyTotal = legacySummary && totals.total_payment_fees_complete === undefined
        && components.length > 0 && components.every(key => Number.isFinite(totals[key]));
    // Merchant fee authority can be complete while the combined total (including
    // ad-bank fees) is explicitly unavailable. Omitted legacy fields retain
    // their prior behavior; an observed zero remains a valid total.
    const complete = totals.payment_fees_complete !== false
        && totals.total_payment_fees_complete !== false
        && totals.ad_bank_commission_fees !== null
        && (totals.total_payment_fees !== null || itemizedLegacyTotal);
    const gateway = totals.payment_fees_complete === false && totals.sales_currency_conversion_complete === true
        ? finiteAmount(totals.known_gateway_fees_sar) : null;
    const bank = finiteAmount(totals.ad_bank_commission_fees);
    const knownFees = gateway === null ? null : bank === null ? gateway : Math.round((gateway + bank) * 100) / 100;
    const provisionalProfit = gateway !== null && bank !== null && totals.product_cost_complete === true
        && totals.ads_spend_amount_available === true ? finiteAmount(totals.profit_before_missing_fees_sar) : null;
    const reportedNetProfit = finiteAmount(totals.net_profit);
    const reportedFees = finiteAmount(totals.total_payment_fees);
    const partial = !complete && totals.payment_fees_complete === true
        && totals.ad_bank_commission_fees === null && reportedFees !== null;
    // Missing ad-bank policy does not cancel a server-owned net based on the
    // known deductions. It never certifies the combined fee total or permits
    // a client calculation of an absent/null net.
    const allowsReportedProfit = complete || partial && reportedNetProfit !== null;
    const reasons = Array.isArray(totals.payment_fee_review_reasons)
        ? totals.payment_fee_review_reasons : [];
    const awaitingCollection = reasons.includes("payment_awaiting_collection");
    const splitPaymentReview = reasons.includes("provider_split_payment_review_required");
    const otherReasons = reasons.some((reason) => reason !== "payment_awaiting_collection"
        && reason !== "provider_split_payment_review_required");
    const pendingActions = [];
    if (awaitingCollection) pendingActions.push("تحصيل بعض الطلبات");
    if (splitPaymentReview) pendingActions.push(awaitingCollection
        ? "مطابقة الدفعات المتعددة" : "مطابقة الدفعات المتعددة لبعض الطلبات");
    if (otherReasons || pendingActions.length === 0) pendingActions.push(pendingActions.length
        ? "استكمال بيانات عمولات الدفع" : "اكتمال بيانات عمولات الدفع");
    const hint = complete ? null : partial
        ? "بعض العمولات البنكية للإعلانات غير مكتملة؛ المعروض هو الرسوم المثبتة فقط"
        : `بانتظار ${pendingActions.join(" و")}`;
    const estimated = totals.payment_fees_estimated === true;
    const estimateSources = estimated && Array.isArray(totals.payment_fee_estimate_sources)
        ? totals.payment_fee_estimate_sources : [];
    return { complete, partial, knownFees, provisionalProfit, gatewayOnly: bank === null, knownSubtotal: partial ? reportedFees : null,
        reportedNetProfit, allowsReportedProfit, hint, estimated, estimateSources,
        estimateLabel: estimated ? paymentFeeEstimateLabel(estimateSources) : null };
}

/** Cohort review blocks final profit without inventing a missing commission. */
export function financialCohortCompleteness(totals = {}, cohort = null) {
    const complete = totals.financial_cohort_complete !== false && cohort?.complete !== false;
    const excluded = cohort?.excluded_unpaid_orders ?? totals.excluded_unpaid_orders;
    const excludedOrders = typeof excluded === "number" && Number.isInteger(excluded) && excluded > 0 ? excluded : 0;
    const deferred = (cohort?.review_reason_counts?.awaiting_payment_history_deferred ?? 0) > 0;
    return { complete, excludedOrders, hint: complete ? null : deferred
        ? "فحص تاريخ الطلبات معلّق؛ راجع الأرصدة التشغيلية. صافي الربح غير مؤكد"
        : "بانتظار مراجعة الإثبات المالي للطلبات" };
}
