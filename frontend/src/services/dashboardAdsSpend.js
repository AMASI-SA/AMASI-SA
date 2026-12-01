import { loadDashboardPlatformSpend } from "../lib/dashboardPlatformSpendClient";

const ISO_DATE_RE = /^\d{4}-\d{2}-\d{2}$/;
const HOUR_RE = /^(?:[01]\d|2[0-3]):00$/;
export const DASHBOARD_ADS_PROVIDERS = Object.freeze([
    "snapchat",
    "meta",
    "tiktok",
    "google",
]);

function nonnegative(value) {
    if (value === null || value === undefined || value === "") return null;
    const parsed = Number(value);
    return Number.isFinite(parsed) && parsed >= 0 ? parsed : null;
}

function knownAmount(value) {
    if (!(typeof value === "number" || typeof value === "string" && value.trim() !== "")) return null;
    return nonnegative(value);
}

// Display evidence only: this partial amount never supplies a financial total.
export function googleKnownIncompleteAmount(evidence) {
    const known = knownAmount(evidence?.known_total_sar);
    return evidence?.connected === true && evidence?.amount_available === false
        && (evidence?.status === "incomplete" || evidence?.data_state === "unknown_incomplete")
        && known !== null && known > 0 ? known : null;
}

// Native TikTok can prove a positive subset without covering every account/day.
// This is display evidence only; no full spend, profit or ratio uses this value.
export function tiktokKnownIncompleteAmount(evidence) {
    const known = knownAmount(evidence?.known_total_sar);
    const fullCoverageUnknown = [evidence?.amount_complete, evidence?.coverage_complete]
        .every((flag) => flag === undefined || flag === false);
    return evidence?.connected === true && evidence?.full_total_explicitly_unknown === true
        && evidence?.total_sar === null && evidence?.daily_source === "native_account_facts"
        && evidence?.data_quality === "incomplete" && evidence?.amount_available === false
        && fullCoverageUnknown && known !== null && known > 0 ? known : null;
}

// A missing portfolio total is not evidence that each provider is missing.
// This separate, display-only admission requires an explicit selected-period
// provider amount. It must never be used to complete the portfolio.
const invalidIndependentState = (value) => [
    "incomplete", "unknown_incomplete", "partial", "unknown", "error",
    "failed", "not_required", "not_connected", "confirmed_no_data",
].includes(value);

function independentProvisional(state) {
    return state?.provisional === true || state?.status === "provisional"
        || state?.data_quality === "provisional";
}

export function dashboardIndependentProviderAmount(snapshot, provider, range) {
    if (!DASHBOARD_ADS_PROVIDERS.includes(provider)
        || !dashboardSpendPeriodMatches(snapshot, range)
        || snapshot.timezone !== "Asia/Riyadh"
        || snapshot.total_sar !== null
        || snapshot.spend_quality?.status !== "incomplete"
        || snapshot.spend_quality?.amount_available !== false) return null;
    const state = snapshot.providers?.[provider];
    const current = knownAmount(snapshot.provider_totals_sar?.[provider]);
    if (state?.connected !== true || state.daily_available !== true
        || current === null || knownAmount(state.total_sar) !== current
        || [state.status, state.data_state, state.data_quality].some(invalidIndependentState)
        || state.amount_available === false
        || (provider !== "meta" && state.amount_available !== true)
        || (provider === "tiktok" && state.daily_source !== "native_account_facts")
        || (!independentProvisional(state)
            && (state.coverage_complete === false || state.amount_complete === false))) return null;
    return current;
}

export function dashboardIndependentProviderSpendMatches(executiveBreakdown, snapshot, provider, range) {
    const current = dashboardIndependentProviderAmount(snapshot, provider, range);
    const row = executiveBreakdown?.providers?.[provider];
    const state = snapshot?.providers?.[provider];
    if (current === null || !row || (row.provider != null && row.provider !== provider)
        || knownAmount(row.spend_sar) !== current
        || [row.status, row.data_state, row.data_quality].some(invalidIndependentState)
        || row.amount_available === false) return false;
    // An explicitly provisional provider is usable under its existing amount
    // authority, but contradictory or unknown canonical coverage is not.
    if (row.coverage_complete === false || row.amount_complete === false) {
        if (!independentProvisional(state)
            || !["provisional", "provisional_data", "provisional_zero"].includes(row.data_state)) return false;
    }
    return true;
}

// Both dashboard cards display this saved subtotal. It never supplies a full
// expense, profit, CPA or ROAS, and must belong to the selected period.
export function dashboardSpendPeriodMatches(snapshot, { fromDate, toDate } = {}) {
    const from = safeDate(fromDate);
    const to = safeDate(toDate || fromDate);
    return Boolean(from && to && snapshot?.date_from === from && snapshot?.date_to === to);
}

export function dashboardAvailableAmount(snapshot, range) {
    const quality = snapshot?.spend_quality;
    const amount = knownAmount(snapshot?.total_sar);
    return dashboardSpendPeriodMatches(snapshot, range) && amount !== null
        && ["complete", "provisional"].includes(quality?.status)
        && (quality?.amount_available === true || quality?.amount_complete === true) ? amount : null;
}

// Compare the saved financial reader's provider and account basis. A display
// snapshot attached by the page loader is not evidence of recalculated fees.
export function dashboardCanonicalSpendMatches(data, snapshot) {
    const total = knownAmount(snapshot?.total_sar);
    if (total === null || knownAmount(data?.totals?.total_ads_cost) !== total) return false;
    const ads = data?.ads_v2 || {};
    for (const provider of DASHBOARD_ADS_PROVIDERS) {
        const current = knownAmount(snapshot?.provider_totals_sar?.[provider]);
        const canonical = knownAmount(ads.breakdown?.[provider === "google" ? "google_transitional" : provider])
            ?? knownAmount(ads.executive_breakdown?.providers?.[provider]?.spend_sar)
            ?? knownAmount(ads.providers?.[provider]?.spend);
        if (canonical !== null && (current === null ? canonical > 0 : canonical !== current)) return false;
    }
    if (ads.spend_quality?.status && snapshot?.spend_quality?.status
        && ads.spend_quality.status !== snapshot.spend_quality.status) return false;
    const displayedAccounts = snapshot?.providers?.snapchat?.accounts;
    const feeAccounts = ads.bank_commissions?.accounts;
    if (Array.isArray(displayedAccounts) && Array.isArray(feeAccounts)) {
        const canonical = new Map(feeAccounts.filter((row) => row.provider === "snapchat_ads")
            .map((row) => [row.external_account_id, row]));
        for (const row of displayedAccounts) {
            const amount = knownAmount(row.total_sar);
            const basis = canonical.get(row.account_id);
            if (amount === null || (!basis && amount > 0)) return false;
            if (basis && (knownAmount(basis.spend_sar) !== amount
                || knownAmount(basis.spend_native) !== knownAmount(row.total_native)
                || basis.native_currency !== row.currency)) return false;
            canonical.delete(row.account_id);
        }
        if ([...canonical.values()].some((row) => knownAmount(row.spend_sar) > 0)) return false;
    }
    return true;
}

export function dashboardKnownIncompleteAmount(snapshot, { fromDate, toDate } = {}) {
    const quality = snapshot?.spend_quality;
    const known = knownAmount(snapshot?.known_total_sar);
    if (!dashboardSpendPeriodMatches(snapshot, { fromDate, toDate })
        || snapshot?.total_sar !== null || quality?.status !== "incomplete"
        || quality?.amount_available !== false || known === null) return null;
    // A default zero with no observed provider amount is still unknown.
    const observedZero = DASHBOARD_ADS_PROVIDERS.some((provider) =>
        knownAmount(snapshot?.provider_totals_sar?.[provider]) === 0)
        || (Number.isSafeInteger(snapshot?.providers?.snapchat?.known_account_count)
            && snapshot.providers.snapchat.known_account_count > 0
            && knownAmount(snapshot.providers.snapchat.known_total_sar) === 0);
    return known > 0 || observedZero ? known : null;
}

function accountCount(value) {
    return Number.isSafeInteger(value) && value >= 0 ? value : null;
}

function safeDate(value) {
    return ISO_DATE_RE.test(value || "") ? value : null;
}

function normalizePoint(point = {}, hourly = false) {
    const base = {
        date: safeDate(point.date),
        ...Object.fromEntries(
            DASHBOARD_ADS_PROVIDERS.map((provider) => [
                provider,
                nonnegative(point?.[provider]),
            ]),
        ),
    };
    if (!hourly) return base;
    const hourIndex = Math.trunc(Number(point.hour_index));
    if (!Number.isInteger(hourIndex) || hourIndex < 0 || hourIndex > 23) {
        return null;
    }
    return {
        ...base,
        hour_index: hourIndex,
        hour: HOUR_RE.test(point.hour || "")
            ? point.hour
            : `${String(hourIndex).padStart(2, "0")}:00`,
    };
}

function normalizeProvider(provider, value = {}, providerTotal) {
    const row = value && typeof value === "object" ? value : {};
    return {
        provider,
        integration_provider: String(row.integration_provider || ""),
        connection_status: String(row.connection_status || "not_connected"),
        connected: row.connected === true,
        daily_available: row.daily_available === true,
        hourly_available: row.hourly_available === true,
        hourly_source: String(row.hourly_source || ""),
        total_sar: nonnegative(row.total_sar),
        data_quality: row.data_quality ? String(row.data_quality) : null,
        ...(provider === "snapchat" ? {
            data_state: typeof row.data_state === "string" ? row.data_state : null,
            provisional: row.provisional === true,
            amount_available: typeof row.amount_available === "boolean" ? row.amount_available : null,
            amount_complete: typeof row.amount_complete === "boolean" ? row.amount_complete : null,
            coverage_complete: typeof row.coverage_complete === "boolean" ? row.coverage_complete : null,
            known_total_sar: knownAmount(row.known_total_sar),
            known_account_count: accountCount(row.known_account_count),
            incomplete_account_count: accountCount(row.incomplete_account_count),
            reason_codes: Array.isArray(row.reason_codes)
                ? row.reason_codes.filter((code) => typeof code === "string").slice(0, 20)
                : [],
        } : {}),
        ...(provider === "google" ? {
            status: typeof row.status === "string" ? row.status : null,
            data_state: typeof row.data_state === "string" ? row.data_state : null,
            amount_available: typeof row.amount_available === "boolean" ? row.amount_available : null,
            amount_complete: typeof row.amount_complete === "boolean" ? row.amount_complete : null,
            coverage_complete: typeof row.coverage_complete === "boolean" ? row.coverage_complete : null,
            provisional: row.provisional === true,
            expected: typeof row.expected === "boolean" ? row.expected : null,
            known_total_sar: knownAmount(row.known_total_sar),
            account_count: accountCount(row.account_count),
            observed_days: accountCount(row.observed_days),
            requested_days: accountCount(row.requested_days),
            reason_codes: Array.isArray(row.reason_codes)
                ? row.reason_codes.filter((code) => typeof code === "string").slice(0, 20)
                : [],
        } : {}),
        ...(provider === "tiktok" ? {
            daily_source: typeof row.daily_source === "string" ? row.daily_source : null,
            amount_available: typeof row.amount_available === "boolean" ? row.amount_available : null,
            known_total_sar: knownAmount(row.known_total_sar),
            // Preserve raw explicit-null evidence through generic normalization.
            // An omitted/malformed full value must not authorize a partial label.
            full_total_explicitly_unknown: providerTotal === null && row.total_sar === null,
            ...Object.fromEntries(["amount_complete", "coverage_complete"]
                .filter((key) => Object.prototype.hasOwnProperty.call(row, key))
                .map((key) => [key, typeof row[key] === "boolean" ? row[key] : null])),
            reason_codes: Array.isArray(row.reason_codes)
                ? row.reason_codes.filter((code) => typeof code === "string").slice(0, 20)
                : [],
        } : {}),
        last_sync_at: row.last_sync_at ? String(row.last_sync_at) : null,
        data_delay_minutes: nonnegative(row.data_delay_minutes),
    };
}


function normalizeSnapchatAccounts(rows, from, to) {
    const seen = new Set();
    const inPeriod = (day) => Boolean(safeDate(day) && from && to && day >= from && day <= to);
    const numericHour = (value) => (typeof value === "number" || typeof value === "string" && value.trim() !== "")
        && Number.isInteger(Number(value)) && Number(value) >= 0 && Number(value) <= 23 ? Number(value) : null;
    const validHourStates = new Set(["provisional", "confirmed_data", "confirmed_zero", "confirmed", "reconciled"]);
    const validDayStates = new Set(["provisional_data", "provisional_zero", "confirmed_data", "confirmed_zero"]);
    return rows.flatMap((row) => {
        if (!row || typeof row !== "object" || Array.isArray(row)
            || typeof row.account_id !== "string" || !row.account_id.trim()
            || row.account_id.length > 512 || seen.has(row.account_id)) return [];
        seen.add(row.account_id);
        const raw = row.quality && typeof row.quality === "object" && !Array.isArray(row.quality) ? row.quality : {};
        const total = knownAmount(row.total_sar);
        const available = Boolean(from && to && row.projection_timezone === "Asia/Riyadh"
            && raw.amount_available === true && raw.connected !== false
            && ["complete", "provisional"].includes(raw.status)
            && raw.data_state !== "unknown_incomplete" && total !== null);
        const currency = typeof row.currency === "string" && /^[A-Z]{3}$/.test(row.currency) ? row.currency : null;
        const daily = {}, states = {}, hourly = {};
        if (row.daily_sar && typeof row.daily_sar === "object" && !Array.isArray(row.daily_sar)) {
            Object.entries(row.daily_sar).forEach(([day, value]) => {
                if (!inPeriod(day)) return;
                const state = typeof row.daily_state?.[day] === "string" ? row.daily_state[day] : "unknown_incomplete";
                daily[day] = available && validDayStates.has(state) ? knownAmount(value) : null;
                states[day] = available ? state : "unknown_incomplete";
            });
        }
        if (row.hourly_sar && typeof row.hourly_sar === "object" && !Array.isArray(row.hourly_sar)) {
            Object.entries(row.hourly_sar).forEach(([day, series]) => {
                if (!inPeriod(day) || !Array.isArray(series)) return;
                const points = new Map();
                series.forEach((point) => {
                    const index = numericHour(point?.hour_index);
                    if (index === null || safeDate(point?.date) !== day) return;
                    if (points.has(index)) {
                        points.get(index).spend_sar = null;
                        points.get(index).spend_native = null;
                        points.get(index).status = "unknown_incomplete";
                        return;
                    }
                    const status = typeof point.status === "string" ? point.status : "unknown_incomplete";
                    points.set(index, { date: day, hour_index: index,
                        hour: HOUR_RE.test(point.hour || "") ? point.hour : String(index).padStart(2, "0") + ":00",
                        spend_sar: available && validHourStates.has(status) ? knownAmount(point.spend_sar) : null,
                        spend_native: available && currency && validHourStates.has(status) ? knownAmount(point.spend_native) : null,
                        status: available ? status : status === "future" ? "future" : "unknown_incomplete" });
                });
                hourly[day] = [...points.values()].sort((a, b) => a.hour_index - b.hour_index);
            });
        }
        const observed = typeof raw.observed_at === "string" && /^\d{4}-\d{2}-\d{2}T/.test(raw.observed_at)
            && Number.isFinite(Date.parse(raw.observed_at)) ? raw.observed_at : null;
        return [{ account_id: row.account_id,
            display_name: typeof row.display_name === "string" ? row.display_name.trim().slice(0, 240) : "",
            currency, timezone: typeof row.timezone === "string" ? row.timezone : null,
            projection_timezone: row.projection_timezone === "Asia/Riyadh" ? row.projection_timezone : null,
            total_native: available && currency ? knownAmount(row.total_native) : null,
            total_sar: available ? total : null, daily_sar: daily, daily_state: states, hourly_sar: hourly,
            quality: { status: available ? raw.status : "incomplete",
                data_state: available && typeof raw.data_state === "string" ? raw.data_state : "unknown_incomplete",
                amount_available: available, amount_complete: available && raw.amount_complete === true,
                complete: available && raw.complete === true, coverage_complete: available && raw.coverage_complete === true,
                provisional: available && (raw.provisional === true || raw.status === "provisional"),
                connected: raw.connected === true, observed_at: observed,
                reason_codes: Array.isArray(raw.reason_codes) ? raw.reason_codes.filter((x) => typeof x === "string").slice(0, 20) : [] } }];
    });
}

export function normalizeDashboardAdsSpend(payload = {}) {
    const value = payload && typeof payload === "object" ? payload : {};
    const providers = Object.fromEntries(
        DASHBOARD_ADS_PROVIDERS.map((provider) => [
            provider,
            normalizeProvider(provider, value?.providers?.[provider], value?.provider_totals_sar?.[provider]),
        ]),
    );
    if (Array.isArray(value?.providers?.snapchat?.accounts)) {
        providers.snapchat.accounts = normalizeSnapchatAccounts(value.providers.snapchat.accounts,
            safeDate(value.date_from), safeDate(value.date_to));
    }
    const daily = Array.isArray(value.daily_spend)
        ? value.daily_spend
            .map((point) => normalizePoint(point, false))
            .filter((point) => point?.date)
        : [];
    const hourly = Array.isArray(value.hourly_spend)
        ? value.hourly_spend
            .map((point) => normalizePoint(point, true))
            .filter(Boolean)
            .sort((left, right) => left.hour_index - right.hour_index)
        : [];
    const totals = Object.fromEntries(
        DASHBOARD_ADS_PROVIDERS.map((provider) => [
            provider,
            knownAmount(value?.provider_totals_sar?.[provider]),
        ]),
    );
    return {
        date_from: safeDate(value.date_from),
        date_to: safeDate(value.date_to),
        timezone: value.timezone === "Asia/Riyadh" ? value.timezone : "Asia/Riyadh",
        chart_granularity: value.chart_granularity === "hour" ? "hour" : "day",
        daily_spend: daily,
        hourly_spend: hourly,
        providers,
        provider_totals_sar: totals,
        total_sar: knownAmount(value.total_sar),
        known_total_sar: knownAmount(value.known_total_sar),
        spend_quality: value.spend_quality && typeof value.spend_quality === "object"
            && !Array.isArray(value.spend_quality) ? {
                status: typeof value.spend_quality.status === "string" ? value.spend_quality.status : null,
                provisional: value.spend_quality.provisional === true,
                amount_available: typeof value.spend_quality.amount_available === "boolean"
                    ? value.spend_quality.amount_available : null,
                amount_complete: typeof value.spend_quality.amount_complete === "boolean"
                    ? value.spend_quality.amount_complete : null,
            } : null,
        refresh: value.refresh && typeof value.refresh === "object"
            ? value.refresh
            : null,
        source_only: value.source_only === true,
        provider_write_reached: false,
        campaign_write_reached: false,
        accounting_write_reached: false,
        qoyod_write_reached: false,
    };
}

// Backwards-compatible export retained for the focused test suite.
export function normalizeDashboardAdsHourlySpend(payload = {}) {
    const normalized = normalizeDashboardAdsSpend({
        ...payload,
        hourly_spend: payload.hourly_spend || payload.hourly || [],
    });
    return {
        ...normalized,
        date: normalized.date_from || safeDate(payload.date),
        granularity: "hour",
        hourly: normalized.hourly_spend,
    };
}

function errorMessage(requestError, fallback) {
    const detail = requestError?.response?.data?.detail;
    return (
        (typeof detail === "object" ? detail?.message : detail)
        || requestError?.message
        || fallback
    );
}

export async function getDashboardAdsSpend({
    dateFrom,
    dateTo,
    refresh = false,
} = {}) {
    const safeFrom = safeDate(dateFrom);
    const safeTo = safeDate(dateTo || dateFrom);
    if (!safeFrom || !safeTo) {
        throw new Error("invalid_dashboard_ads_date_range");
    }

    let responseData = null;
    let refreshError = "";
    if (refresh) {
        try {
            responseData = await loadDashboardPlatformSpend({
                dateFrom: safeFrom,
                dateTo: safeTo,
                refresh: true,
                maxAgeMs: 0,
            });
        } catch (requestError) {
            refreshError = errorMessage(
                requestError,
                "تعذر تحديث إحدى منصات الإعلانات؛ سيتم عرض آخر بيانات محفوظة.",
            );
        }
    }

    if (!responseData) {
        responseData = await loadDashboardPlatformSpend({
            dateFrom: safeFrom,
            dateTo: safeTo,
            refresh: false,
            maxAgeMs: 0,
        });
    }

    return {
        ...normalizeDashboardAdsSpend(responseData),
        refresh_error: refreshError,
    };
}
