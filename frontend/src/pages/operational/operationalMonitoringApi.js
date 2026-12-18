import http from '../../lib/api';

// No monitoring request is made by assets, reports, or financial posting.
// These endpoints read only a saved owner-scoped monitoring projection.
const base = '/operational-balances/workspace/monitoring';
const unwrap = response => response.data;
export const operationalMonitoringApi = {
  overview: signal => http.get(base, { signal, timeout: 15000 }).then(unwrap),
  partyGroups: (category, partyKey, offset, generation, signal) => http.get(
    base + '/' + encodeURIComponent(category) + '/parties',
    { params: { offset, ...(partyKey ? { party_key: partyKey } : {}), ...(generation ? { generation } : {}) },
      signal, timeout: 30000 },
  ).then(unwrap),
  section: (category, offset, signal, generation) => http.get(
    base + '/' + encodeURIComponent(category),
    { params: { offset, limit: 25, ...(generation ? { generation } : {}) }, signal, timeout: 15000 },
  ).then(unwrap),
  nativeSallaGaps: signal => http.get(
    base + '/orders/native-salla-gaps',
    { signal, timeout: 15000 },
  ).then(unwrap),
  // Explicit owner-triggered preview only. The HTTP + native source switches
  // independently default OFF; this call never posts or publishes monitoring.
  receiptPreview: (offset, manifestDigest, signal) => http.get(
    base + '/settlements/receipt-preview',
    { params: { offset, ...(manifestDigest ? { manifest_digest: manifestDigest } : {}) },
      signal, timeout: 90000 },
  ).then(unwrap),
};
