import React, { useState } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import { grantedWebLink, managedWebPages } from '../../lib/webPageAccess';
import { Amount, Heading, Icon, IconBox, issueLabel } from './ApprovedFinanceUI';
import { minorUnits } from './simpleBalancesModel';
import { simpleBalancesApi as api } from './simpleBalancesApi';
import { assertWorkspace, retryWorkspaceRead, useWorkspaceRead } from './workspaceReadHooks';
import { CustomerAdjustmentBadges } from './CustomerAdjustments';
import ApprovedOrderIssues from './ApprovedOrderIssues';
import WorkspaceResourcePicker from './WorkspaceResourcePicker';

export function ReviewOverview({ context, user, to }) {
  const pages = managedWebPages(user);
  const allowed = view => grantedWebLink(pages, to(view));
  const operations = new Set(context.operations.map(item => typeof item === 'string' ? item : item.key));
  const refund = allowed('refund') && ['customer.refund_read', 'customer.refund_request', 'customer.refund_execute'].some(key => operations.has(key));
  const collection = allowed('customer-collections') && operations.has('customer.collection');
  const receipts = allowed('collections') && operations.has('courier.review') && context.capabilities?.review_collections === true;
  const orders = allowed('issues') && (context.actor.is_owner || context.capabilities?.review_orders === true);
  const orderLink = context.actor.is_owner ? to('monitor', null, { review: 'orders' }) : to('issues');
  return <>
    <Heading title={context.actor.is_owner ? 'مراجعة الطلبات والتحصيلات' : 'تحتاج مراجعة'} subtitle="طلبات الأرصدة وفروق العملاء، مستقلة عن عرض الأرصدة."/>
    {orders && <Link to={orderLink} className="issue-notice"><IconBox name="clipboard-list" tone="c-wait"/>
      <span><strong>طلبات تحتاج مراجعة</strong><small>أرقام الطلبات وأسباب المراجعة وتفاصيل كل منصة.</small></span>
      <b>عرض الطلبات <Icon name="chevron-left"/></b></Link>}
    {(refund || collection) && <section className="panel sheet"><div className="section-head"><h2>مبالغ العملاء بانتظار التأكيد</h2></div>
      {refund && <Link className="review-item customer-adjustment-link" to={to('refund')}><IconBox name="corner-down-left" tone="provider"/><span>رد مبالغ العملاء</span><Icon name="chevron-left" className="end"/></Link>}
      {collection && <Link className="review-item customer-adjustment-link" to={to('customer-collections')}><IconBox name="arrow-down-left" tone="c-in"/><span>تحصيل المبالغ المتبقية على العملاء</span><Icon name="chevron-left" className="end"/></Link>}
    </section>}
    {receipts && <section className="panel sheet"><div className="section-head"><h2>حركات مالية تنتظر المراجعة</h2></div>
      <Link className="review-item" to={to('collections')}><IconBox name="receipt-text" tone="provider"/><span><b>مراجعة تحصيلات الموصلين</b><small className="under">تحويلات العملاء وإيصالات الشبكة</small></span><Icon name="chevron-left" className="end"/></Link>
    </section>}
    {context.actor.is_owner && <section className="panel sheet"><div className="section-head"><h2>مراجعات الأرصدة والمصادر</h2></div>
      <Link className="review-item" to="/operational-balances/shipping-review"><IconBox name="truck" tone="party"/><span>مراجعة أجور الشحن</span><Icon name="chevron-left" className="end"/></Link>
      <Link className="review-item" to="/operational-balances/provider-history"><IconBox name="history" tone="party"/><span>مراجعة الطلبات السابقة</span><Icon name="chevron-left" className="end"/></Link>
    </section>}
    {!orders && !refund && !collection && !receipts && <p className="under">تظهر لك المراجعات المتاحة لحسابك.</p>}
  </>;
}

// These are review amounts from the existing authorized snapshot, not extra
// ledger balances. No calculation, refresh, scan or mutation is performed here.
export function ProviderReviewEvidence({ resource }) {
  if (resource?.kind !== 'provider' || resource.access?.movements !== 'all' || !resource.access?.report) return null;
  const position = resource.provider_position;
  const amounts = resource.access.balance && resource.balance?.visible !== false;
  const uncomputed = amounts && (minorUnits(position?.uncomputed_principal) > 0n || position?.uncomputed_principal_complete === false);
  return <section className="panel sheet" aria-label={'تفاصيل مطابقة ' + resource.name}>
    <div className="section-head"><h2>تفاصيل المطابقة — {resource.name}</h2>
      {(resource.order_issues_count > 0 || resource.order_issues_count === null) && <span className="issue-badge"><Icon name="circle-alert"/>{issueLabel(resource.order_issues_count)}</span>}
    </div>
    {uncomputed && <p>قيمة الطلبات غير المحتسبة قبل العمولة: <Amount value={position.uncomputed_principal} currency={position.currency}/>
      {position.uncomputed_principal_complete === false && ' · القيمة المعروفة فقط'}
      {Number.isInteger(position.uncomputed_orders) && ` · ${position.uncomputed_orders} طلب`}
      <small className="under">غير مشمولة في الصافي المحتسب · تحتاج مطابقة</small></p>}
    {amounts && position?.foreign_unconverted === true && <p className="note">توجد مبالغ بعملات أخرى لم يُثبت تحويلها إلى الريال. لا تمثل القيمة المعروفة مجموعها الكامل.</p>}
    {amounts && <CustomerAdjustmentBadges summary={resource.customer_adjustments || position?.customer_adjustments}/>}
    <p className="under">تعرض هذه الصفحة تفاصيل المراجعة من اللقطة المحفوظة. يتغير الرصيد عند إثبات الأثر المالي في مساره المعتمد.</p>
  </section>;
}

function OrderReviews({ context, identity, to }) {
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const [picker, setPicker] = useState(false);
  const kind = params.get('kind'), id = params.get('id');
  const scoped = params.has('kind') || params.has('id');
  const validScope = ['provider', 'bank', 'courier', 'store_driver', 'unassigned'].includes(kind) && Boolean(id);
  const selected = useWorkspaceRead(async config => {
    const result = await api.selection(kind, id, config);
    assertWorkspace(result, context);
    if (result?.kind !== kind || result.id !== id || !result.access || typeof result.name !== 'string') throw new Error('invalid review resource');
    return result;
  }, JSON.stringify([identity, context.session_scope, context.permission_version, kind, id, 'monitor-review-resource']), scoped && validScope);
  const filter = resource => navigate(to('monitor', resource, { review: 'orders' }));
  const operations = new Set(context.operations.map(item => typeof item === 'string' ? item : item.key));
  const reviewReceipts = operations.has('courier.review') && context.capabilities?.review_collections === true;
  return <>
    <p><Link className="textbtn" to={to('monitor', null, { review: 'all' })}><Icon name="chevron-left"/>مراجعة الطلبات والتحصيلات</Link></p>
    <div className="filters"><button type="button" className="button" aria-expanded={picker} onClick={() => setPicker(value => !value)}>اختيار منصة دفع</button>
      {scoped && <button type="button" className="textbtn" onClick={() => filter(null)}>كل الجهات</button>}</div>
    {picker && <WorkspaceResourcePicker context={context} operation="filter" role="filter" kind="provider" label="منصة الدفع" optional
      value={selected.data} onSelect={resource => { setPicker(false); filter(resource); }} />}
    {scoped && !validScope ? <p role="alert">الجهة المحددة غير متاحة للمراجعة.</p>
      : scoped && !selected.data ? selected.error
        ? <p className="note" role="alert">{selected.error} <button type="button" onClick={() => retryWorkspaceRead(selected, context)}>إعادة المحاولة</button></p>
        : <p role="status">جارٍ قراءة جهة المراجعة…</p>
      : <>
        <ProviderReviewEvidence resource={selected.data}/>
        <ApprovedOrderIssues context={{ ...context, resources: selected.data ? [selected.data] : [] }} identity={identity} resource={selected.data}
          backLabel="إدارة المراقبة" onBack={() => navigate(to('monitor'))}
          onReviewCollections={reviewReceipts ? resource => navigate(to('collections', resource, { review_status: 'pending', review_driver: resource.id })) : undefined}/>
      </>}
  </>;
}

export default function ApprovedMonitoringReviews(props) {
  const [params] = useSearchParams();
  return params.get('review') === 'orders' ? <OrderReviews {...props}/> : <>
    <p><Link className="textbtn" to={props.to('monitor')}><Icon name="chevron-left"/>أقسام المراقبة</Link></p>
    <ReviewOverview {...props}/>
  </>;
}
