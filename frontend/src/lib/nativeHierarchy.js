function trackedAd(order, report) {
    if (!report?.ads?.length || report.commerce_scope === "salla_utm_label") return null;
    const sources = [order, order?.source, order?.utm, order?.source_details, order?.attribution, order?.marketing];
    if (sources.some(s => s?.match_status === "conflicted")) return null;
    const values = key => [...new Set(sources.map(s => String(s?.[key] ?? "").trim()).filter(Boolean))];
    const ids = values("ad_id"), groups = values("ad_squad_id");
    const raw = order?.source?.utm_raw;
    const tags = [...new Set([...values("utm_content"), raw?.content, raw?.utm_content].filter(Boolean))];
    if (ids.length > 1 || groups.length > 1 || (!ids.length && tags.length !== 1)) return null;
    const matches = report.ads.filter(ad => ids.length ? ad.ad_id === ids[0]
        : ad.ad_id === tags[0] || (ad.unique_name && ad.ad_name === tags[0]));
    const ad = matches.length === 1 ? matches[0] : null;
    if (!ad?.orders || !ad.ad_name || ad.ad_name === ad.ad_id || (groups.length && groups[0] !== ad.group_id)) return null;
    return ad;
}

export function nativeHierarchy(order, campaign, report) {
    if (order?.source?.match_status === "conflicted") return { displayName: "اسم الحملة غير متوفر", ad: null };
    const ad = trackedAd(order, report);
    const nativeName = report?.commerce_scope !== "salla_utm_label" && report?.campaign_name !== report?.campaign_id
        ? report?.campaign_name : null;
    const fallback = campaign?.campaignName || campaign?.campaignDisplay;
    const rawLabel = order?.source?.utm_raw?.campaign || order?.source?.utm_raw?.utm_campaign;
    const displayName = nativeName || ((campaign?.campaignId || campaign?.campaignName) && fallback !== rawLabel && fallback !== campaign.rawCampaign
        && fallback !== campaign.campaignId ? fallback : null) || "اسم الحملة غير متوفر";
    return { displayName, ad };
}
