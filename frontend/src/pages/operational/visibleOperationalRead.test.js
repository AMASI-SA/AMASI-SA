import {visibleOperationalRead, refreshVisibleSnapshot, logOperationalRefreshTimeoutTimings, courierRecoveryMessage} from './visibleOperationalRead';

const primaryReadSample = () => ({
  collection: 'unified_orders', outcome: 'failed', cursor_kind: 'motor',
  queue_ms: 1, budget_ms: 15000, first_row_ms: null, rows_retained: 0,
  last_checkpoint_rows: 0, last_checkpoint_ms: null, read_elapsed_ms: 17000,
  cancel_join_ms: 1990, close_ms: 1,
});

const flush = async () => { for (let index = 0; index < 8; index += 1) await Promise.resolve(); };
const deferred = () => { let resolve, reject; const promise = new Promise((a, b) => {resolve = a; reject = b;}); return {promise, resolve, reject}; };
let visibility, online;
beforeEach(() => {
  visibility = jest.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible');
  online = jest.spyOn(navigator, 'onLine', 'get').mockReturnValue(true);
});
afterEach(() => jest.restoreAllMocks());

test.each([
  [{status: 'completed', selected: 0, outcomes: []}, 'لم تُجرَ محاولة جديدة'],
  [{status: 'deferred', reason: 'native_evidence_budget_exhausted'}, 'لم تكتمل محاولة'],
  [{status: 'completed', selected: 1, outcomes: [{order_id: '8101', status: 'blocked', reason: 'courier_native_shipment_mismatch'}]}, 'لم تتطابق البوليصة'],
  [{status: 'completed', selected: 1, outcomes: [{order_id: '8101', status: 'source_changed'}]}, 'تغيرت بيانات الطلب'],
  [{status: 'completed', selected: 1, outcomes: [{order_id: '8101', status: 'unavailable'}]}, 'تعذرت قراءة دليل'],
  [{status: 'completed', selected: 1, outcomes: [{order_id: 'another-order', status: 'saved'}]}, 'لم تصل نتيجة مؤكدة'],
])('aggregate success does not claim native matching from incomplete outcome %j', (courier, expected) => {
  const message = courierRecoveryMessage({status: 'refreshed', native_evidence: {courier}}, '8101');
  expect(message).toContain(expected);
  expect(message).not.toContain('تم التحقق من دليل الطلب وحفظه');
});

test('unknown blocked reason text is not rendered from the native response', () => {
  const message = courierRecoveryMessage({native_evidence: {courier: {outcomes: [
    {order_id: '8101', status: 'blocked', reason: 'PRIVATE_PROVIDER_RESPONSE'},
  ]}}}, '8101');
  expect(message).toContain('لا يستوفي شروط التحقق');
  expect(message).not.toContain('PRIVATE_PROVIDER_RESPONSE');
});

test('saved execution evidence and unchanged evidence are reported without asserting delivery', () => {
  const result = status => courierRecoveryMessage({native_evidence: {courier: {
    outcomes: [{order_id: '8101', status}],
  }}}, '8101');
  expect(result('saved')).toContain('تم التحقق من دليل الطلب وحفظه');
  expect(result('unchanged')).toContain('لم يحتج إلى تغيير');
  expect(result('unchanged')).not.toContain('وحفظه من سلة');
  for (const status of ['saved', 'unchanged']) expect(result(status)).not.toContain('دليل التوصيل');
});

test.each([
  ['saved', undefined, 'تم التحقق من دليل الطلب وحفظه'],
  ['unchanged', undefined, 'لم يحتج إلى تغيير'],
  ['already_eligible', undefined, 'مستوفٍ لهذا الفحص'],
  ['blocked', 'courier_native_shipment_mismatch', 'لم تتطابق البوليصة'],
  ['unavailable', undefined, 'تعذرت قراءة دليل'],
  ['source_changed', undefined, 'تغيرت بيانات الطلب'],
])('a failed aggregate preserves the %s native result without claiming recalculation', (status, reason, expected) => {
  const warning = 'تعذر تحديث المصادر؛ تُعرض آخر أرصدة محفوظة بتاريخها.';
  const message = courierRecoveryMessage({refresh_warning: warning, native_evidence: {courier: {
    status: 'completed', selected: 1, outcomes: [{order_id: '8101', status, reason}],
  }}}, '8101');
  expect(message).toContain(expected);
  expect(message).toContain(warning);
  expect(message).not.toMatch(/أُعيد احتساب الأرصدة|أُعيدت قراءة الأرصدة/);
});

test.each([[409, 'operational_source_setup_incomplete'], [408, 'operational_refresh_timeout']])(
  'a scoped %s failure retains only the selected native receipt', async (status, code) => {
    const native_evidence = {private_payload: 'PRIVATE-NATIVE', courier: {
      status: 'completed', selected: 1, private_payload: 'PRIVATE-COURIER',
      outcomes: [{order_id: '8101', status: 'blocked', reason: 'courier_native_shipment_mismatch', raw: 'PRIVATE-ORDER'}],
    }};
    const api = {refreshBalances: jest.fn().mockRejectedValue({response: {status, data: {detail: {
      code, message: 'تعذر احتساب التقرير', session_scope: 'a'.repeat(64), native_evidence,
    }}}})};
    const result = await refreshVisibleSnapshot(api, {courierOrderId: '8101', expectedSessionScope: 'a'.repeat(64)});
    expect(result.native_evidence).toEqual({courier: {status: 'completed', selected: 1,
      outcomes: [{order_id: '8101', status: 'blocked', reason: 'courier_native_shipment_mismatch'}]}});
    expect(result.refresh_warning).toContain('تعذر احتساب التقرير');
    expect(JSON.stringify(result)).not.toContain('PRIVATE');
    expect(api.refreshBalances).toHaveBeenCalledTimes(1);
  });

test.each(['scope_changed', 'scope_missing', 'not_targeted', 'other_order', 'duplicate', 'unknown_status', 'unknown_failure'])(
  'an error receipt with %s cannot become selected-order evidence', async variant => {
    const detail = {code: 'operational_source_setup_incomplete', session_scope: 'a'.repeat(64),
      native_evidence: {courier: {status: 'completed', selected: 1, outcomes: [{order_id: '8101', status: 'saved'}]}}};
    const config = {courierOrderId: '8101', expectedSessionScope: 'a'.repeat(64)};
    if (variant === 'scope_changed') detail.session_scope = 'b'.repeat(64);
    if (variant === 'scope_missing') delete detail.session_scope;
    if (variant === 'not_targeted') delete config.courierOrderId;
    if (variant === 'other_order') detail.native_evidence.courier.outcomes[0].order_id = 'other-order';
    if (variant === 'duplicate') detail.native_evidence.courier.outcomes.push({order_id: '8101', status: 'saved'});
    if (variant === 'unknown_status') detail.native_evidence.courier.outcomes[0].status = 'PRIVATE-STATUS';
    if (variant === 'unknown_failure') detail.code = 'operational_refresh_lease_lost';
    const api = {refreshBalances: jest.fn().mockRejectedValue({response: {status: 409, data: {detail}}})};
    const result = await refreshVisibleSnapshot(api, config);
    expect(result.native_evidence).toBeUndefined();
    expect(result.refresh_warning).toBeTruthy();
    expect(courierRecoveryMessage(result, '8101')).not.toContain('تم التحقق من دليل الطلب وحفظه');
  });

test.each([
  ['native_evidence_access_denied', 'رفضت سلة قراءة دليل هذا الطلب'],
  ['native_evidence_request_timeout', 'انتهت مهلة الاتصال بسلة'],
])('a scoped unavailable receipt explains %s without exposing provider text', async (reason, expected) => {
  const api = {refreshBalances: jest.fn().mockRejectedValue({response: {status: 409, data: {detail: {
    code: 'operational_source_setup_incomplete', session_scope: 'a'.repeat(64),
    native_evidence: {courier: {status: 'deferred', selected: 1, outcomes: [
      {order_id: '8101', status: 'unavailable', reason, message: 'PRIVATE-PROVIDER'},
    ]}},
  }}}})};
  const result = await refreshVisibleSnapshot(api, {courierOrderId: '8101', expectedSessionScope: 'a'.repeat(64)});
  expect(result.native_evidence.courier.outcomes[0].reason).toBe(reason);
  const message = courierRecoveryMessage(result, '8101');
  expect(message).toContain(expected);
  expect(message).toContain('لم تُثبت المطابقة');
  expect(message).not.toMatch(/PRIVATE|أُعيد احتساب الأرصدة|تم التحقق/);
  expect(api.refreshBalances).toHaveBeenCalledTimes(1);
});

test('hidden mount does no work; one visible completion never polls or refreshes on focus/visibility', async () => {
  visibility.mockReturnValue('hidden');
  const read = jest.fn().mockResolvedValue('saved'), onData = jest.fn();
  const stop = visibleOperationalRead(read, {onData});
  await flush(); expect(read).not.toHaveBeenCalled();
  visibility.mockReturnValue('visible'); document.dispatchEvent(new Event('visibilitychange'));
  await flush(); expect(read).toHaveBeenCalledTimes(1); expect(onData).toHaveBeenCalledWith('saved');
  visibility.mockReturnValue('hidden'); document.dispatchEvent(new Event('visibilitychange'));
  visibility.mockReturnValue('visible'); document.dispatchEvent(new Event('visibilitychange'));
  window.dispatchEvent(new Event('focus')); window.dispatchEvent(new Event('online'));
  await flush(); expect(read).toHaveBeenCalledTimes(1); stop();
});

test('hiding aborts a pending read and its result; cleanup prevents later visibility work', async () => {
  const pending = deferred(), read = jest.fn().mockReturnValue(pending.promise), onData = jest.fn();
  const stop = visibleOperationalRead(read, {onData}); await flush();
  const signal = read.mock.calls[0][0].signal;
  visibility.mockReturnValue('hidden'); document.dispatchEvent(new Event('visibilitychange'));
  expect(signal.aborted).toBe(true); pending.resolve('obsolete'); await flush();
  expect(onData).not.toHaveBeenCalled(); expect(read).toHaveBeenCalledTimes(1);
  stop(); visibility.mockReturnValue('visible'); document.dispatchEvent(new Event('visibilitychange'));
  await flush(); expect(read).toHaveBeenCalledTimes(1);
});

test('replacing a pending read waits for its cancellation and never displays its old scope', async () => {
  const old = deferred(), lane = {}, onOld = jest.fn(), onNew = jest.fn();
  const first = jest.fn().mockReturnValue(old.promise), second = jest.fn().mockResolvedValue('new');
  const stopFirst = visibleOperationalRead(first, {onData: onOld}, lane); await flush(); stopFirst();
  const stopSecond = visibleOperationalRead(second, {onData: onNew}, lane); await flush();
  expect(first.mock.calls[0][0].signal.aborted).toBe(true); expect(second).not.toHaveBeenCalled();
  old.resolve('old'); await flush();
  expect(onOld).not.toHaveBeenCalled(); expect(second).toHaveBeenCalledTimes(1); expect(onNew).toHaveBeenCalledWith('new'); stopSecond();
});

test('offline reads wait for a user page to become active', async () => {
  online.mockReturnValue(false); const read = jest.fn().mockResolvedValue('ready');
  const stop = visibleOperationalRead(read); await flush(); expect(read).not.toHaveBeenCalled();
  online.mockReturnValue(true); window.dispatchEvent(new Event('online')); await flush();
  expect(read).toHaveBeenCalledTimes(1); stop();
});

test.each(['operational_refresh_in_progress', 'operational_capacity_requires_archive', 'operational_source_setup_incomplete'])('recoverable %s keeps a warning for the saved snapshot without retry', async code => {
  const api = {refreshBalances: jest.fn().mockRejectedValue({response: {status: 409, data: {detail: {code, message: 'سبب المصدر'}}}})};
  expect((await refreshVisibleSnapshot(api, {})).refresh_warning).toBeTruthy();
  expect(api.refreshBalances).toHaveBeenCalledTimes(1);
});

test.each([401, 403])('permission failure %s never falls back to financial data', async status => {
  const failure = {response: {status}}, api = {refreshBalances: jest.fn().mockRejectedValue(failure)};
  await expect(refreshVisibleSnapshot(api, {})).rejects.toBe(failure);
});

test('abort during refresh blocks any subsequent report fetch', async () => {
  const pending = deferred(), controller = new AbortController(), api = {refreshBalances: jest.fn().mockReturnValue(pending.promise)};
  const result = refreshVisibleSnapshot(api, {signal: controller.signal});
  controller.abort(); pending.resolve({status: 'refreshed'});
  await expect(result).rejects.toHaveProperty('name', 'AbortError');
});

test('refresh timeout evidence logs only allowed finite stage fields, once for that request', async () => {
  const info = jest.spyOn(console, 'info').mockImplementation(() => {});
  const timings = [{stage: 'source_orders', duration_ms: 12.345, outcome: 'complete', owner_id: 'PRIVATE-OWNER'},
    {stage: 'aggregate', duration_ms: 85000, outcome: 'cancelled', message: 'PRIVATE-MESSAGE'},
    ...[true, null, '12', -1, NaN, Infinity, 300001].map(duration_ms => ({stage: 'snapshot_load', duration_ms, outcome: 'complete'})),
    {stage: 'PRIVATE-STAGE', duration_ms: 12, outcome: 'complete'}, {stage: 'aggregate', duration_ms: 12, outcome: 'PRIVATE-OUTCOME'}, null];
  const api = {refreshBalances: jest.fn().mockRejectedValue({response: {status: 408, data: {detail: {
    code: 'operational_refresh_timeout', stage_timings: timings, secret: 'PRIVATE-DETAIL'}}}, config: {headers: {Authorization: 'PRIVATE-TOKEN'}}})};
  expect((await refreshVisibleSnapshot(api, {})).refresh_warning).toBeTruthy();
  expect(info).toHaveBeenCalledTimes(1);
  expect(info).toHaveBeenCalledWith('operational_refresh_timeout_stage_timings ' + JSON.stringify([
    {stage: 'source_orders', duration_ms: 12.345, outcome: 'complete'},
    {stage: 'aggregate', duration_ms: 85000, outcome: 'cancelled'},
  ]));
  expect(JSON.stringify(info.mock.calls)).not.toContain('PRIVATE');
  window.dispatchEvent(new Event('focus')); window.dispatchEvent(new Event('online')); await flush();
  expect(info).toHaveBeenCalledTimes(1);
  expect(api.refreshBalances).toHaveBeenCalledTimes(1);
});

test.each([[408, 'operational_refresh_timeout', 'timeout'], [409, 'operational_source_setup_incomplete', 'source']])(
  'profit stage evidence survives the canonical %s failure without exposing private fields or retrying', async (status, code, label) => {
    const info = jest.spyOn(console, 'info').mockImplementation(() => {});
    const profitStages = [
      'profit_context', 'profit_sales', 'profit_products', 'profit_order_costs',
      'profit_ads', 'profit_payroll', 'profit_recurring',
      'profit_context_settings', 'profit_context_orders', 'profit_context_raw', 'profit_context_prepare',
      'profit_product_catalog', 'profit_product_inputs', 'profit_product_authority',
      'profit_product_supplier', 'profit_product_reduce',
    ];
    const expected = profitStages.map((stage, index) => ({
      stage, duration_ms: 1000 + index,
      outcome: ['profit_products', 'profit_product_reduce'].includes(stage) ? 'cancelled' : 'complete',
    }));
    const detail = {code, message: 'احتُفظ بآخر لقطة ناجحة', owner_id: 'PRIVATE-OWNER',
      stage_timings: [
        ...expected.map(row => ({...row, owner_id: 'PRIVATE-OWNER', token: 'PRIVATE-TOKEN',
          query: {user_id: 'PRIVATE-OWNER'}, rows: [{amount: 'PRIVATE-AMOUNT'}]})),
        {stage: 'profit_products_PRIVATE-OWNER', duration_ms: 1, outcome: 'failed'},
        {stage: 'profit_products', duration_ms: Infinity, outcome: 'cancelled'},
        {stage: 'profit_context', duration_ms: 1, outcome: 'PRIVATE-OUTCOME'},
      ]};
    const originalDetail = JSON.stringify(detail);
    const api = {refreshBalances: jest.fn().mockRejectedValue({response: {status, data: {detail}},
      config: {headers: {Authorization: 'PRIVATE-TOKEN'}}})};
    const config = {signal: new AbortController().signal};

    expect(await refreshVisibleSnapshot(api, config)).toEqual({
      refresh_warning: 'تعذر تحديث المصادر؛ تُعرض آخر أرصدة محفوظة بتاريخها. احتُفظ بآخر لقطة ناجحة',
    });
    expect(api.refreshBalances).toHaveBeenCalledWith(config);
    expect(config.signal.aborted).toBe(false);
    expect(JSON.stringify(detail)).toBe(originalDetail);
    expect(info).toHaveBeenCalledTimes(1);
    expect(info).toHaveBeenCalledWith(`operational_refresh_${label}_stage_timings ` + JSON.stringify(expected));
    expect(JSON.stringify(info.mock.calls)).not.toContain('PRIVATE');
    window.dispatchEvent(new Event('focus')); window.dispatchEvent(new Event('online')); await flush();
    expect(api.refreshBalances).toHaveBeenCalledTimes(1);
    expect(info).toHaveBeenCalledTimes(1);
  });

test('source failure evidence uses its own label and preserves the saved-report warning without retry', async () => {
  const info = jest.spyOn(console, 'info').mockImplementation(() => {});
  const detail = {code: 'operational_source_setup_incomplete', cause: 'operational_source_read_timeout',
    source_collection: 'unified_orders', message: 'انتهت مهلة قراءة الطلبات', secret: 'PRIVATE-DETAIL',
    stage_timings: [
      {stage: 'source_primary_reads', duration_ms: 15001, outcome: 'failed', owner_id: 'PRIVATE-OWNER'},
      {stage: 'aggregate', duration_ms: 35000, outcome: 'failed', message: 'PRIVATE-MESSAGE'},
      {stage: 'PRIVATE-STAGE', duration_ms: 1, outcome: 'failed'},
      {stage: 'aggregate', duration_ms: Infinity, outcome: 'failed'},
    ]};
  const api = {refreshBalances: jest.fn().mockRejectedValue({response: {status: 409, data: {detail}},
    config: {headers: {Authorization: 'PRIVATE-TOKEN'}}})};
  expect(await refreshVisibleSnapshot(api, {})).toEqual({
    refresh_warning: 'تعذر تحديث المصادر؛ تُعرض آخر أرصدة محفوظة بتاريخها. انتهت مهلة قراءة الطلبات',
  });
  expect(info).toHaveBeenCalledTimes(1);
  expect(info).toHaveBeenCalledWith('operational_refresh_source_stage_timings ' + JSON.stringify([
    {stage: 'source_primary_reads', duration_ms: 15001, outcome: 'failed'},
    {stage: 'aggregate', duration_ms: 35000, outcome: 'failed'},
  ]));
  expect(JSON.stringify(info.mock.calls)).not.toContain('PRIVATE');
  window.dispatchEvent(new Event('focus')); window.dispatchEvent(new Event('online')); await flush();
  expect(api.refreshBalances).toHaveBeenCalledTimes(1);
  expect(info).toHaveBeenCalledTimes(1);
});

test('timing evidence keeps at most the final 64 valid stages, including terminal cancellation', () => {
  const info = jest.spyOn(console, 'info').mockImplementation(() => {});
  const stage_timings = Array.from({length: 70}, (_, index) => ({stage: 'source_orders', duration_ms: index, outcome: 'complete'}));
  stage_timings.push({stage: 'aggregate', duration_ms: 300000, outcome: 'cancelled'});
  logOperationalRefreshTimeoutTimings({stage_timings});
  expect(info.mock.calls[0]).toHaveLength(1);
  const retained = JSON.parse(info.mock.calls[0][0].slice('operational_refresh_timeout_stage_timings '.length));
  expect(retained).toHaveLength(64);
  expect(retained[0].duration_ms).toBe(7);
  expect(retained.at(-1)).toEqual({stage: 'aggregate', duration_ms: 300000, outcome: 'cancelled'});
  info.mockClear();
  [undefined, {}, {stage_timings: {}}, {stage_timings: [null, {stage: 'private'}]}].forEach(logOperationalRefreshTimeoutTimings);
  expect(info).not.toHaveBeenCalled();
});

test.each([[500, 'operational_refresh_timeout'], [408, 'operational_source_read_timeout'],
  [500, 'operational_source_setup_incomplete'], [408, 'operational_source_setup_incomplete'],
  [409, 'operational_refresh_in_progress'], [409, 'operational_refresh_lease_lost']])('status %s and code %s do not log refresh timing evidence', async (status, code) => {
  const info = jest.spyOn(console, 'info').mockImplementation(() => {});
  const api = {refreshBalances: jest.fn().mockRejectedValue({response: {status, data: {detail: {code,
    stage_timings: [{stage: 'aggregate', duration_ms: 1, outcome: 'cancelled'}]}}}})};
  await refreshVisibleSnapshot(api, {});
  expect(info).not.toHaveBeenCalled();
});

test.each(['hidden', 'aborted', 'offline'].flatMap(cause => [[cause, 408, 'operational_refresh_timeout'],
  [cause, 409, 'operational_source_setup_incomplete']]))('late failure after %s with status %s is not logged or converted to saved-read permission', async (cause, status, code) => {
  const info = jest.spyOn(console, 'info').mockImplementation(() => {}), controller = new AbortController(), pending = deferred();
  const api = {refreshBalances: jest.fn().mockReturnValue(pending.promise)};
  const result = refreshVisibleSnapshot(api, {signal: controller.signal});
  if (cause === 'hidden') visibility.mockReturnValue('hidden');
  else if (cause === 'offline') online.mockReturnValue(false);
  else controller.abort();
  const failure = {response: {status, data: {detail: {code,
    stage_timings: [{stage: 'aggregate', duration_ms: 1, outcome: 'cancelled'}]}}}};
  pending.reject(failure);
  await expect(result).rejects.toBe(failure);
  expect(info).not.toHaveBeenCalled();
});

describe('a bounded financial read owns only one visible attempt', () => {
  const policy = {singleAttemptTimeoutMs: 150000};
  beforeEach(() => jest.useFakeTimers());
  afterEach(() => jest.useRealTimers());

  test('an initially hidden page defers without spending its active budget', async () => {
    visibility.mockReturnValue('hidden');
    const read = jest.fn().mockResolvedValue('ready'), onData = jest.fn(), onError = jest.fn();
    const stop = visibleOperationalRead(read, {onData, onError}, {}, policy);
    jest.advanceTimersByTime(300000); await flush();
    expect(read).not.toHaveBeenCalled(); expect(onError).not.toHaveBeenCalled();
    visibility.mockReturnValue('visible'); document.dispatchEvent(new Event('visibilitychange'));
    await flush();
    expect(read).toHaveBeenCalledTimes(1); expect(onData).toHaveBeenCalledWith('ready');
    stop();
  });

  test.each(['visibility', 'connection'])('%s interruption consumes the attempt rather than restarting it repeatedly', async cause => {
    const read = jest.fn(({signal}) => new Promise((resolve, reject) => {
      signal.addEventListener('abort', () => reject(new DOMException('cancelled', 'AbortError')), {once: true});
    }));
    const onPaused = jest.fn(), onData = jest.fn(), onError = jest.fn(), onEnd = jest.fn();
    const stop = visibleOperationalRead(read, {onPaused, onData, onError, onEnd}, {}, policy);
    await flush();
    if (cause === 'visibility') {
      visibility.mockReturnValue('hidden'); document.dispatchEvent(new Event('visibilitychange'));
    } else {
      online.mockReturnValue(false); window.dispatchEvent(new Event('offline'));
    }
    await flush();
    for (let index = 0; index < 30; index += 1) {
      visibility.mockReturnValue('visible'); online.mockReturnValue(true);
      document.dispatchEvent(new Event('visibilitychange')); window.dispatchEvent(new Event('online'));
      window.dispatchEvent(new Event('focus')); await flush();
    }
    jest.advanceTimersByTime(300000); await flush();
    expect(read).toHaveBeenCalledTimes(1);
    expect(read.mock.calls[0][0].signal.aborted).toBe(true);
    expect(onPaused).toHaveBeenCalledTimes(1); expect(onEnd).toHaveBeenCalledTimes(1);
    expect(onData).not.toHaveBeenCalled(); expect(onError).not.toHaveBeenCalled();
    stop();
  });

  test('a promise that ignores abort cannot keep presentation loading past the deadline', async () => {
    const pending = deferred(), lane = {}, read = jest.fn().mockReturnValue(pending.promise);
    const onData = jest.fn(), onError = jest.fn(), onEnd = jest.fn();
    const stop = visibleOperationalRead(read, {onData, onError, onEnd}, lane, policy);
    await flush(); const physicalRequest = lane.pending;
    jest.advanceTimersByTime(149999); await flush(); expect(onError).not.toHaveBeenCalled();
    jest.advanceTimersByTime(1); await flush();
    expect(onError).toHaveBeenCalledTimes(1);
    expect(onError.mock.calls[0][0].code).toBe('OPERATIONAL_VISIBLE_READ_TIMEOUT');
    expect(onEnd).toHaveBeenCalledTimes(1);
    expect(read.mock.calls[0][0].signal.aborted).toBe(true);
    expect(lane.pending).toBe(physicalRequest);
    pending.resolve('late'); await flush();
    expect(onData).not.toHaveBeenCalled(); expect(lane.pending).toBeNull();
    stop();
  });

  test('waiting for cancelled physical work has the same deadline and never releases its reservation early', async () => {
    const old = deferred(), lane = {}, first = jest.fn().mockReturnValue(old.promise);
    const stopFirst = visibleOperationalRead(first, {}, lane, policy); await flush(); stopFirst();
    const physicalRequest = lane.pending;
    const second = jest.fn().mockResolvedValue('second'), onError = jest.fn(), onData = jest.fn();
    const stopSecond = visibleOperationalRead(second, {onError, onData}, lane, policy); await flush();
    jest.advanceTimersByTime(150000); await flush();
    expect(second).not.toHaveBeenCalled(); expect(onError).toHaveBeenCalledTimes(1);
    expect(lane.pending).toBe(physicalRequest);
    old.resolve('old'); await flush();
    expect(onData).not.toHaveBeenCalled(); expect(second).not.toHaveBeenCalled(); expect(lane.pending).toBeNull();
    stopSecond();
    const third = jest.fn().mockResolvedValue('manual retry');
    const stopThird = visibleOperationalRead(third, {onData}, lane, policy); await flush();
    expect(third).toHaveBeenCalledTimes(1); expect(onData).toHaveBeenCalledWith('manual retry'); stopThird();
  });

  test('lane waiting and the subsequent request share one auth-chain deadline', async () => {
    const old = deferred(), lane = {};
    const stopOld = visibleOperationalRead(() => old.promise, {}, lane, policy); await flush(); stopOld();
    const startedAt = Date.now(), request = deferred(), read = jest.fn().mockReturnValue(request.promise), onError = jest.fn();
    const stop = visibleOperationalRead(read, {onError}, lane, policy);
    jest.advanceTimersByTime(50000); old.resolve('old'); await flush();
    expect(read).toHaveBeenCalledTimes(1);
    expect(read.mock.calls[0][0]._mezanAuthDeadlineAt).toBe(startedAt + 150000);
    jest.advanceTimersByTime(99999); await flush(); expect(onError).not.toHaveBeenCalled();
    jest.advanceTimersByTime(1); await flush(); expect(onError).toHaveBeenCalledTimes(1);
    stop(); request.resolve('late'); await flush();
  });

  test('a hidden confirmation follow-up is consumed immediately instead of deferred', async () => {
    visibility.mockReturnValue('hidden');
    const read = jest.fn().mockResolvedValue('ready'), onPaused = jest.fn();
    const stop = visibleOperationalRead(read, {onPaused}, {}, {...policy, deferUntilVisible: false});
    await flush();
    visibility.mockReturnValue('visible'); document.dispatchEvent(new Event('visibilitychange')); await flush();
    expect(onPaused).toHaveBeenCalledTimes(1); expect(read).not.toHaveBeenCalled(); stop();
  });

  test('success and cleanup leave no timer or activity-triggered requests', async () => {
    const read = jest.fn().mockResolvedValue('ready'), onData = jest.fn(), onError = jest.fn(), onPaused = jest.fn();
    const stop = visibleOperationalRead(read, {onData, onError, onPaused}, {}, policy); await flush();
    visibility.mockReturnValue('hidden'); document.dispatchEvent(new Event('visibilitychange'));
    visibility.mockReturnValue('visible'); document.dispatchEvent(new Event('visibilitychange'));
    window.dispatchEvent(new Event('online')); window.dispatchEvent(new Event('focus'));
    jest.advanceTimersByTime(300000); await flush();
    expect(read).toHaveBeenCalledTimes(1); expect(onData).toHaveBeenCalledTimes(1);
    expect(onError).not.toHaveBeenCalled(); expect(onPaused).not.toHaveBeenCalled(); stop();
    const pending = deferred();
    const stoppedRead = jest.fn().mockReturnValue(pending.promise);
    const clean = visibleOperationalRead(stoppedRead, {onData, onError, onPaused}, {}, policy); await flush(); clean();
    expect(stoppedRead.mock.calls[0][0].signal.aborted).toBe(true);
    jest.advanceTimersByTime(300000); pending.resolve('late after unmount'); await flush();
    expect(onData).toHaveBeenCalledTimes(1); expect(onError).not.toHaveBeenCalled(); expect(onPaused).not.toHaveBeenCalled();
    expect(jest.getTimerCount()).toBe(0);
  });
});

test.each([[408, 'operational_refresh_timeout', 'timeout'], [409, 'operational_source_setup_incomplete', 'source']])(
  'primary read evidence survives the canonical %s failure without changing recovery behavior', async (status, code, label) => {
    const logged = jest.spyOn(console, 'info').mockImplementation(() => {});
    const stage_timings = ['snapshot_raw_read', 'snapshot_unpack', 'snapshot_copy_prepare',
      'orders_cursor_build', 'orders_cursor_read', 'orders_rows_validate'].map(stage => ({
      stage, duration_ms: 1, outcome: 'complete', owner_id: 'PRIVATE-OWNER',
    }));
    const detail = {code, cause: 'operational_source_read_timeout', source_collection: 'unified_orders',
      message: 'احتُفظ بآخر لقطة ناجحة', stage_timings,
      primary_orders_reads: [{...primaryReadSample(), owner_id: 'PRIVATE-OWNER', token: 'PRIVATE-TOKEN',
        query: {user_id: 'PRIVATE-OWNER'}, rows: [{amount: 'PRIVATE-AMOUNT'}]}]};
    const api = {refreshBalances: jest.fn().mockRejectedValue({response: {status, data: {detail}}})};
    const result = await refreshVisibleSnapshot(api, {});
    expect(result.refresh_warning).toContain(detail.message);
    expect(api.refreshBalances).toHaveBeenCalledTimes(1);
    expect(detail.code).toBe(code);
    const lines = logged.mock.calls.map(([line]) => line);
    expect(lines).toHaveLength(2);
    expect(JSON.parse(lines[0].split(' ').slice(1).join(' '))).toEqual(
      stage_timings.map(({stage, duration_ms, outcome}) => ({stage, duration_ms, outcome})));
    expect(lines[1].startsWith(`operational_refresh_${label}_primary_orders_reads `)).toBe(true);
    expect(JSON.parse(lines[1].split(' ').slice(1).join(' '))).toEqual([primaryReadSample()]);
    expect(lines.join(' ')).not.toContain('PRIVATE');
    expect(result.primary_orders_reads).toBeUndefined();
  });

test('primary read evidence is limited to twelve records even without stage timings', () => {
  const logged = jest.spyOn(console, 'info').mockImplementation(() => {});
  logOperationalRefreshTimeoutTimings({primary_orders_reads: Array.from({length: 20},
    (_, index) => ({...primaryReadSample(), queue_ms: index}))});
  expect(logged).toHaveBeenCalledTimes(1);
  const records = JSON.parse(logged.mock.calls[0][0].split(' ').slice(1).join(' '));
  expect(records).toHaveLength(12);
  expect(records[0].queue_ms).toBe(8);
  expect(records[11].queue_ms).toBe(19);
});

test('paged order counts survive timeout logging without exposing extra fields', () => {
  const logged = jest.spyOn(console, 'info').mockImplementation(() => {});
  logOperationalRefreshTimeoutTimings({primary_orders_reads: [{...primaryReadSample(),
    rows_retained: 20331, last_checkpoint_rows: 20224, unexpected: 'PRIVATE'}]});
  expect(logged).toHaveBeenCalledTimes(1);
  expect(logged.mock.calls[0][0]).toContain('"rows_retained":20331');
  expect(logged.mock.calls[0][0]).not.toContain('PRIVATE');
});

test.each([
  ['collection', 'PRIVATE-COLLECTION'], ['cursor_kind', 'PRIVATE'], ['outcome', 'PRIVATE'],
  ['queue_ms', true], ['budget_ms', NaN], ['read_elapsed_ms', Infinity], ['close_ms', -1],
  ['rows_retained', 1000001], ['rows_retained', '1'], ['last_checkpoint_rows', 256],
])('invalid primary read field %s is omitted from diagnostic evidence', (key, value) => {
  const logged = jest.spyOn(console, 'info').mockImplementation(() => {});
  logOperationalRefreshTimeoutTimings({primary_orders_reads: [{...primaryReadSample(), [key]: value}]});
  expect(logged).not.toHaveBeenCalled();
});

test('a failed diagnostic logger cannot replace the saved-balance failure warning', async () => {
  jest.spyOn(console, 'info').mockImplementation(() => { throw new Error('PRIVATE-LOGGER'); });
  const api = {refreshBalances: jest.fn().mockRejectedValue({response: {status: 409, data: {detail: {
    code: 'operational_source_setup_incomplete', message: 'تظل اللقطة السابقة محفوظة',
    stage_timings: [{stage: 'orders_cursor_read', duration_ms: 10, outcome: 'cancelled'}],
    primary_orders_reads: [primaryReadSample()],
  }}}})};
  const result = await refreshVisibleSnapshot(api, {});
  expect(result.refresh_warning).toContain('تظل اللقطة السابقة محفوظة');
  expect(api.refreshBalances).toHaveBeenCalledTimes(1);
});

test('unrelated failures do not gain read diagnostics or a recovery retry', async () => {
  const logged = jest.spyOn(console, 'info').mockImplementation(() => {});
  const failure = {response: {status: 403, data: {detail: {
    code: 'unrelated_access_denied', primary_orders_reads: [primaryReadSample()],
  }}}};
  const api = {refreshBalances: jest.fn().mockRejectedValue(failure)};
  await expect(refreshVisibleSnapshot(api, {})).rejects.toBe(failure);
  expect(logged).not.toHaveBeenCalled();
  expect(api.refreshBalances).toHaveBeenCalledTimes(1);
});
