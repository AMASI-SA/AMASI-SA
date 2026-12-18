import React, { useEffect } from 'react';
import { Link } from 'react-router-dom';
import http from '../../lib/api';
import { ResourceIcon } from './ApprovedFinanceUI';
import { useBalanceRead } from './simpleBalancesHooks';

const kinds = new Set(['provider', 'bank', 'courier', 'store_driver', 'unassigned', 'unassigned_bank']);
const integer = value => Number.isSafeInteger(value) && value >= 0;
const hex = value => typeof value === 'string' && /^[a-f0-9]{64}$/.test(value);
const valid = (data, scope, version, reviewKind, category, actorId) => data && hex(data.session_scope)
  && (actorId ? data.actor_id === actorId : data.session_scope === scope) && data.category === category
  && (version == null || data.permission_version === version) && integer(data.available) && Array.isArray(data.parties)
  && data.parties.every(p => p && kinds.has(p.kind) && (!reviewKind || p.kind === reviewKind)
    && typeof p.id === 'string' && typeof p.name === 'string' && p.name.trim()
    && integer(p.identified_count) && integer(p.unidentified_count))
  && new Set(data.parties.map(p => JSON.stringify([p.kind, p.id]))).size === data.parties.length;

function destination(party) {
  const params = new URLSearchParams({ view: 'monitor', review: 'orders' });
  if (['unassigned', 'unassigned_bank'].includes(party.kind)) params.set('issue_q', party.name);
  else { params.set('kind', party.kind); params.set('id', party.id); }
  return '/operational-balances?' + params.toString();
}

/** The native order-review index supplies both counts and the existing drill-down. */
export default function MonitoringOrderParties({ sessionScope, permissionVersion, actorId, reviewKind, category = 'orders', onSummary }) {
  const scoped = hex(sessionScope) || typeof actorId === 'string' && Boolean(actorId);
  const key = JSON.stringify([sessionScope, permissionVersion, actorId, reviewKind, category]);
  const read = useBalanceRead(async config => {
    const { data } = await http.get('/operational-balances/workspace/monitoring/' + encodeURIComponent(category) + '/parties', {
      ...config, timeout: 30000,
    });
    if (!valid(data, sessionScope, permissionVersion, reviewKind, category, actorId)) throw new Error('review_scope');
    return data;
  }, key, scoped);
  useEffect(() => { if (read.data) onSummary?.(read.data); }, [read.data, onSummary]);
  const parties = read.data?.parties.filter(p => p.identified_count > 0 || p.unidentified_count > 0) || [];
  return <section className="panel sheet monitor-party-review" data-testid="monitor-order-parties">
    <div className="section-head"><h2>الطلبات التي عليها ملاحظات حسب الجهة</h2>
      <button type="button" className="textbtn" onClick={read.reload}>إعادة قراءة ملاحظات الجهات</button></div>
    <p className="monitor-source-disclaimer">نفس نتيجة التحقق في مراجعة الجهة. يُحسب الطلب مرة واحدة لكل جهة، وتظهر ملاحظاته عند فتحها.</p>
    {!scoped ? <p role="status">تعذر التحقق من جلسة المراقبة. أعد فتح الصفحة.</p>
      : read.error ? <p className="note" role="alert">{read.error}</p>
      : !read.data ? <p role="status">جارٍ قراءة ملاحظات الجهات…</p>
      : <>
        <p className="monitor-coverage-line">{read.data.available.toLocaleString('ar-SA')} طلبًا معروف الهوية عليه ملاحظات في اللقطة
          {read.data.as_of && <> · آخر تحقق محفوظ: <bdi>{new Date(read.data.as_of).toLocaleString('ar-SA')}</bdi></>}</p>
        <div className="monitor-party-grid">{parties.map(party =>
          <Link key={JSON.stringify([party.kind, party.id])} to={destination(party)}
            className="monitor-party-card" data-testid={'monitor-party-' + party.kind + '-' + party.id}>
            <span><ResourceIcon resource={party} size="sm"/><strong>{party.name}</strong></span>
            <b>{party.identified_count.toLocaleString('ar-SA')} طلبًا عليه ملاحظات</b>
            {party.unidentified_count > 0 && <small>{party.unidentified_count.toLocaleString('ar-SA')} مراجع لم تُربط بطلب معروف الهوية</small>}
            <span className="textbtn">عرض الطلبات وأسباب الملاحظات</span>
          </Link>)}</div>
        {!parties.length && <p className="empty">لم تظهر طلبات معروفة الهوية عليها ملاحظات ضمن لقطة التحقق الحالية.</p>}
        <p className="monitor-footer">ملاحظات نقص المصدر مستقلة، وعدد الطلبات هنا لا يعني أن أصل مبالغها غير مسجل.</p>
      </>}
  </section>;
}
