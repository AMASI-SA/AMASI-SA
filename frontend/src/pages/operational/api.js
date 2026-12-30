import api from '../../lib/api';
import { demandRead } from '../../lib/demandRead';
const base = '/operational-balances';
const data = promise => promise.then(response => response.data);
export const operationalApi = {
  orderSourceVerification: (config = {}) => data(api.get(`${base}/order-source-verification`, {timeout: 12000, ...config})),
  verifyNextOrderSourceBatch: (body, config = {}) => data(api.post(`${base}/order-source-verification`, body, {timeout: 12000, ...config})),
  adCorrectionPreview: (params, config = {}) => data(api.get(`${base}/ad-spend-corrections/preview`, {timeout: 30000, ...config, params})),
  adCorrectionReceipt: (id, params, config = {}) => data(api.get(`${base}/ad-spend-corrections/receipts/${encodeURIComponent(id)}`, {timeout: 15000, ...config, params})),
  previewDeliveryAfterStart: (body, config = {}) => data(api.post(`${base}/delivery-after-start/preview`, body, {timeout: 30000, ...config})),
  confirmDeliveryAfterStart: body => data(api.post(`${base}/delivery-after-start/confirm`, body)),
  previewDriverAdoption: (body, config = {}) => data(api.post(`${base}/driver-delivery-adoptions/preview`, body, {timeout: 40000, ...config})),
  confirmDriverAdoption: body => data(api.post(`${base}/driver-delivery-adoptions/confirm`, body, {timeout: 45000})),
  previewExecutorReview: (body, config = {}) => data(api.post(`${base}/delivery-executor-reviews/preview`, body, {timeout: 40000, ...config})),
  confirmExecutorReview: body => data(api.post(`${base}/delivery-executor-reviews/confirm`, body, {timeout: 45000})),
  previewCancelledDelivery: (body, config = {}) => data(api.post(`${base}/cancelled-delivery-reviews/preview`, body, {timeout: 40000, ...config})),
  confirmCancelledDelivery: body => data(api.post(`${base}/cancelled-delivery-reviews/confirm`, body, {timeout: 45000})),
  customerWalletContext: (config = {}) => data(api.get(`${base}/customer-wallet/context`, config)),
  saveCustomerWalletSnapshot: body => data(api.post(`${base}/customer-wallet/snapshot`, body)),
  receivingInvoiceCoverage: (config = {}) => data(api.get(`${base}/supplier-invoice-review`, {...config, params: {...config.params, receiving_only: true}})),
  receivingCorrectionPreview: (invoiceId, asOf, revision, config = {}) => data(api.get(
    `${base}/supplier-invoice-review/receiving/${encodeURIComponent(invoiceId)}/correction-preview`,
    {...config, params: {...config.params, expected_as_of: asOf, expected_revision: revision}})),
  repairReceivingCurrency: body => data(api.post(`${base}/supplier-invoice-review/receiving/currency-repair`, body, {timeout: 60000})),
  supplierInvoiceReview: (config = {}) => data(api.get(`${base}/supplier-invoice-review`, config)),
  providerHistoryReviews: (config = {}) => data(api.get(`${base}/provider-history-reviews`, config)),
  approveProviderHistory: body => data(api.post(`${base}/provider-history-reviews/approve`, body)),
  providerStatements: (config = {}) => data(api.get(`${base}/provider-statements`, {timeout: 30000, ...config})),
  providerStatementSavedFiles: (config = {}) => data(api.get(`${base}/provider-statements/saved-files`, {timeout: 30000, ...config})),
  useSavedProviderStatement: (id, body, config = {}) => data(api.post(`${base}/provider-statements/saved-files/${encodeURIComponent(id)}/use`, body, {timeout: 60000, ...config})),
  providerStatementReview: (id, config = {}) => data(api.get(`${base}/provider-statements/${encodeURIComponent(id)}/review`, {timeout: 30000, ...config})),
  providerStatementOriginal: (id, params, config = {}) => api.get(`${base}/provider-statements/${encodeURIComponent(id)}/original`,
    {timeout: 12000, ...config, responseType: 'blob', params}),
  uploadProviderStatement: (file, body, config = {}) => {
    const form = new FormData();
    form.append('file', file);
    form.append('request_id', body.request_id);
    form.append('expected_session_scope', body.expected_session_scope);
    form.append('expected_started_at', body.expected_started_at);
    return data(api.post(`${base}/provider-statements/upload`, form, {timeout: 60000, ...config}));
  },
  confirmProviderStatement: (id, body, config = {}) => data(api.post(`${base}/provider-statements/${encodeURIComponent(id)}/confirm`, body, {timeout: 30000, ...config})),
  approveProviderStatementPaymentProof: (id, body, config = {}) => data(api.post(`${base}/provider-statements/${encodeURIComponent(id)}/approve-payment-proof`, body, {timeout: 30000, ...config})),
  postSallaStatementPayments: (id, body, config = {}) => data(api.post(`${base}/provider-statements/${encodeURIComponent(id)}/post-salla-payments`, body, {timeout: 90000, ...config})),
  nativePurchaseCandidates: (id, config = {}) => data(api.get(`${base}/native-purchase-links/${encodeURIComponent(id)}/candidates`, config)),
  previewNativePurchaseLink: (body, config = {}) => data(api.post(`${base}/native-purchase-links/preview`, body, config)),
  approveNativePurchaseLink: body => data(api.post(`${base}/native-purchase-links/approve`, body)),
  salaryStartContext: (config = {}) => data(api.get(`${base}/salary-start/context`, config)),
  previewSalaryStart: (body, config = {}) => data(api.post(`${base}/salary-start/preview`, body, config)),
  approveSalaryStart: body => data(api.post(`${base}/salary-start/approve`, body)),
  tiktokReportedSpend: (config = {}) => data(api.get('/dashboard-v2/tiktok-accounts-reporting-summary', {timeout: 30000, ...config})),
  adFundingSettings: (config = {}) => data(api.get(`${base}/ad-funding-settings`, config)),
  saveAdFundingSettings: body => data(api.post(`${base}/ad-funding-settings`, body)),
  inventoryOpeningContext: (config = {}) => data(api.get(`${base}/inventory-opening/context`, config)),
  previewInventoryOpening: (body, config = {}) => data(api.post(`${base}/inventory-opening/preview`, body, config)),
  approveInventoryOpening: body => data(api.post(`${base}/inventory-opening/approve`, body)),
  adAccountSelection: (config = {}) => data(api.get(`${base}/ad-account-selection`, config)),
  saveAdAccountSelection: body => data(api.post(`${base}/ad-account-selection`, body)),
  inventoryAvailability: (config = {}) => data(api.get(`${base}/inventory`, config)),
  supplierAdjustmentEntry: (supplier,number,config = {}) => data(api.get(`${base}/supplier-adjustments/entry/${encodeURIComponent(supplier)}/${encodeURIComponent(number)}`, config)),
  saveSupplierAdjustment: body => data(api.post(`${base}/supplier-adjustments`,body)),
  preparationRules: id => data(api.get(`${base}/inventory-products/${encodeURIComponent(id)}/preparation`)),
  savePreparation: (id, body) => data(api.put(`${base}/inventory-products/${encodeURIComponent(id)}/preparation`, body)),
  sallaReview: () => data(api.get(`${base}/standalone-inventory/salla`)),
  sallaDecision: body => data(api.post(`${base}/standalone-inventory/salla/decision`, body)),
  sallaCheck: params => data(api.post(`${base}/standalone-inventory/salla/check`, {}, {params})),
  standaloneInventoryContext: () => data(api.get(`${base}/standalone-inventory/context`)),
  standaloneInventoryControl: body => data(api.post(`${base}/standalone-inventory/control`, body)),
  previewStandaloneInventory: body => data(api.post(`${base}/standalone-inventory/preview`, body)),
  saveStandaloneInventory: body => data(api.post(`${base}/standalone-inventory/save`, body)),
  inventoryOptionRoles: (id, config = {}) => data(api.get(`${base}/inventory-products/${encodeURIComponent(id)}/option-roles`, config)),
  saveInventoryOptionRoles: (id, body, config = {}) => data(api.put(`${base}/inventory-products/${encodeURIComponent(id)}/option-roles`, body, config)),
  inventoryCatalog: (configured = false, config = {}) => data(api.get(`${base}/inventory-catalog${configured ? '?configured=true' : ''}`, config)),
  inventoryPurchaseEntry: (supplier,number,config = {}) => data(api.get(`${base}/inventory-purchases/entry/${encodeURIComponent(supplier)}/${encodeURIComponent(number)}`, config)),
  inventoryPurchases: (config = {}) => data(api.get(`${base}/inventory-purchases`, config)),
  saveInventoryPurchase: body => data(api.post(`${base}/inventory-purchases`,body)),
  inventoryPurchaseDrafts: (config = {}) => data(api.get(`${base}/inventory-purchase-drafts`,config)),
  inventoryPurchaseDraft: (id,config = {}) => data(api.get(`${base}/inventory-purchase-drafts/${encodeURIComponent(id)}`,config)),
  saveInventoryPurchaseDraft: body => data(api.post(`${base}/inventory-purchase-drafts`,body)),
  inventoryPurchaseReceivingContext: (id, config = {}) => data(api.get(`${base}/inventory-purchases/${encodeURIComponent(id)}/receiving-context`,config)),
  previewPurchaseReturn: (id,rid,body) => data(api.post(`${base}/inventory-purchases/${encodeURIComponent(id)}/receipts/${encodeURIComponent(rid)}/returns/preview`,body)),
  savePurchaseReturn: (id,rid,body) => data(api.post(`${base}/inventory-purchases/${encodeURIComponent(id)}/receipts/${encodeURIComponent(rid)}/returns/save`,body)),
  previewInventoryPurchaseReceipt: (id,body) => data(api.post(`${base}/inventory-purchases/${encodeURIComponent(id)}/receipts/preview`,body)),
  saveInventoryPurchaseReceipt: (id,body) => data(api.post(`${base}/inventory-purchases/${encodeURIComponent(id)}/receipts/save`,body)),
  inventoryPurchasePaymentCandidates: (supplier,config = {}) => data(api.get(`${base}/inventory-purchase-payment-candidates`,{...config,params:{...config.params,supplier_id:supplier}})),
  allocateInventoryPurchasePayment: (id,body) => data(api.post(`${base}/inventory-purchases/${encodeURIComponent(id)}/allocate-payment`,body)),
  exchangeOrder: (number, config = {}) => data(api.get(`${base}/customer-exchanges/order/${encodeURIComponent(number)}`, config)),
  customerExchanges: (config = {}) => data(api.get(`${base}/customer-exchanges`, config)),
  saveExchange: (body,id) => data(api.post(`${base}/customer-exchanges${id?'/'+encodeURIComponent(id)+'/actions':''}`,body)),
  returnOrder: (number, config = {}) => data(api.get(`${base}/customer-returns/order/${encodeURIComponent(number)}`, config)),
  customerReturns: (config = {}) => data(api.get(`${base}/customer-returns`, config)),
  saveCustomerReturn: (body, id) => data(api.post(`${base}/customer-returns${id ? '/'+encodeURIComponent(id)+'/confirm' : ''}`, body)),
  returnShippingQuote: (kind,id,orderNumber,config = {}) => data(api.get(`${base}/customer-returns/shipping-quote/${kind}/${encodeURIComponent(id)}`, {...config, params:{...config.params,order_number:orderNumber}})),
  supplierReturn: body => data(api.post(`${base}/supplier-returns`, body)),
  context: (config = {}) => data(api.get(`${base}/context`, {timeout: 30000, ...config})),
  entities: (kind, config = {}) => data(api.get(`${base}/entities/${kind}`, config)),
  addEntity: (kind, body) => data(api.post(`${base}/entities/${kind}`, body)),
  opening: body => data(api.post(`${base}/openings`, body)),
  finish: body => data(api.post(`${base}/finish`, body)),
  movements: (config = {}) => data(api.get(`${base}/movements`, config)),
  movement: body => data(api.post(`${base}/movements`, body)),
  receipt: file => {
    const body = new FormData();
    body.append('file', file);
    return data(api.post(`${base}/receipts`, body));
  },
  obligations: (party_type, party_id, config = {}) => data(api.get(`${base}/obligations`, {...config, params:{...config.params, party_type, party_id}})),
  receiptContent: id => data(api.get(`${base}/receipts/${encodeURIComponent(id)}`, {responseType:"blob"})),
  reports: (config = {}) => data(api.get(`${base}/reports`, {timeout: 45000, ...config})),
  refreshBalances: ({ courierOrderId, expectedSessionScope, adCorrectionApproval, ...config } = {}) => data(api.post(`${base}/refresh`, {
    visible: true,
    ...(courierOrderId !== undefined ? {courier_order_id: courierOrderId} : {}),
    ...(expectedSessionScope !== undefined ? {expected_session_scope: expectedSessionScope} : {}),
    ...(adCorrectionApproval !== undefined ? {ad_correction_approval: adCorrectionApproval} : {}),
  }, {timeout: 90000, ...config})),
  costExposure: (config = {}) => data(api.get(`${base}/cost-exposure`, {timeout: 45000, ...config})),
  financialPosition: ({ demand, readDemand, ...config } = {}) => demand
    ? demandRead(request => api.get(`${base}/workspace/report`, {
      ...request, params: { ...request.params, demand: true },
    }), { timeout: 60000, ...config, readDemand })
    : data(api.get(`${base}/financial-position`, {timeout: 60000, ...config})),
  dailyFinancialMovements: (params, config = {}) => data(api.get(`${base}/daily-financial-movements`, {timeout: 30000, ...config, params})),
  audit: (config = {}) => data(api.get(`${base}/audit`, {timeout: 30000, ...config}))
};
export const entityKinds = [['employee', 'موظفين'], ['employee_custody', 'عهد الموظفين'], ['provider', 'منصات دفع'], ['pos_receivable', 'ذمم شبكة سابقة'], ['courier', 'شركات شحن'], ['store_driver', 'مناديب المتجر'], ['ad_account', 'منصات إعلانية'], ['supplier', 'موردين'], ['external_person', 'جهات خارجية'], ['bank', 'بنوك وأجهزة الشبكة'], ['cash', 'صناديق'], ['operating_expense', 'مصروفات تشغيلية'], ['owner_withdrawal', 'سحوبات المالك/المدير']];
export const requestId = () => globalThis.crypto.randomUUID();
export const feeIncomplete = issue => /(?:fee.*(?:policy|treatment|incomplete)|(?:refund|cancellation)_fee)/i.test(typeof issue === 'string' ? issue : issue?.code || '');
export const messageFor = error => feeIncomplete(error?.response?.data?.detail) ? 'إعداد العمولة غير مكتمل' : typeof error?.response?.data?.detail?.message === 'string' ? error.response.data.detail.message : 'تعذر إتمام العملية. احتفظنا بالمدخلات؛ حاول مرة أخرى.';
