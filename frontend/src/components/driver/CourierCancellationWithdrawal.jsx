import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import api from "../../lib/api";

function message(error) {
  const detail = error?.response?.data?.detail;
  return detail?.message || "تعذر تأكيد نتيجة العدول؛ حدّث الشحنة قبل المحاولة مجددًا.";
}

function newRequestId() {
  return globalThis.crypto?.randomUUID?.() || `withdraw-${Date.now()}-${Math.random().toString(36).slice(2)}`;
}

export function CancellationWithdrawalAction({ request, actor = "staff", onResolved, onRefresh }) {
  const identity = `${request?.assignment_id || ""}:${request?.expected_exception_at || ""}`;
  const current = useRef(identity);
  current.current = identity;
  const intent = useRef(null);
  const inFlight = useRef(false);
  const mounted = useRef(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [resolved, setResolved] = useState("");
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  useEffect(() => { setError(""); setResolved(""); }, [identity]);

  async function withdraw() {
    if (inFlight.current || !request?.can_withdraw || !request.assignment_id || !request.expected_exception_at) return;
    if (intent.current?.identity !== identity) intent.current = { identity, id: newRequestId() };
    const captured = identity;
    inFlight.current = true;
    setBusy(true); setError("");
    try {
      const base = actor === "driver" ? "/store-delivery/app/deliveries" : "/store-delivery/assignments";
      const action = actor === "driver" ? "withdraw-cancellation" : "reject-cancellation";
      const { data } = await api.post(`${base}/${encodeURIComponent(request.assignment_id)}/${action}`, {
        request_id: intent.current.id,
        expected_exception_at: request.expected_exception_at,
        customer_reconfirmed: true,
        reason: "عدل العميل عن الإلغاء ووافق على الاستلام",
        ...(actor === "staff" ? { expected_driver_id: request.driver_id } : {}),
      });
      if (!mounted.current || current.current !== captured) return;
      if (data?.ok !== true || data?.status !== "cancellation_withdrawn") throw new Error("unconfirmed");
      setResolved(captured);
      toast.success("رُفع طلب الإلغاء؛ تابع تأكيد التسليم بعد استلام العميل.");
      await onResolved?.();
    } catch (failure) {
      if (mounted.current && current.current === captured) setError(message(failure));
    } finally {
      inFlight.current = false;
      if (mounted.current) setBusy(false);
    }
  }

  if (!request?.pending) return null;
  const allowed = request.can_withdraw && request.assignment_id && request.expected_exception_at;
  return <section aria-label="العدول عن طلب إلغاء التوصيل" className="mt-4 rounded-2xl border border-amber-200 bg-amber-50 p-4 text-right" dir="rtl">
    <h3 className="font-black text-amber-950">طلب إلغاء من العميل</h3>
    {request.note && <p className="mt-2 whitespace-pre-wrap text-sm">{request.note}</p>}
    {allowed ? <>
      <p className="mt-2 text-sm">إذا عدل العميل عن الإلغاء ووافق على الاستلام، ارفع طلب الإلغاء ثم تابع تأكيد التسليم.</p>
      {resolved === identity ? <p role="status" className="mt-3 font-bold text-emerald-800">رُفع طلب الإلغاء.</p> :
        <button type="button" disabled={busy} onClick={withdraw} className="mt-3 min-h-11 w-full rounded-xl bg-emerald-700 px-4 py-3 font-black text-white disabled:opacity-50">
          {busy ? "جارٍ تسجيل العدول…" : actor === "driver" ? "سحب طلبي للإلغاء بعد عدول العميل" : "اعتماد عدول العميل واستمرار التوصيل"}
        </button>}
    </> : <p role="status" className="mt-2 text-sm">{request.blocked_message || "طلب الإلغاء قيد الاعتماد أو يحتاج مراجعة؛ راجع الموظف قبل متابعة التوصيل."}</p>}
    {error && <div role="alert" className="mt-3 text-sm text-rose-800">{error}{onRefresh && <button type="button" onClick={onRefresh} className="mr-2 underline">تحديث الشحنة</button>}</div>}
  </section>;
}

export function DriverCancellationWithdrawal({ assignment, onResolved, onRefresh }) {
  return <CancellationWithdrawalAction actor="driver" request={{
    pending: assignment?.delivery_exception_code === "customer_requested_cancel",
    assignment_id: assignment?.id,
    expected_exception_at: assignment?.delivery_exception_at,
    note: assignment?.delivery_exception_note,
    can_withdraw: assignment?.active !== false && ["assigned", "out_for_delivery"].includes(assignment?.status)
      && !assignment?.cancel_approval_state,
  }} onResolved={onResolved} onRefresh={onRefresh} />;
}

export default function StaffCancellationWithdrawal({ orderNumber, onResolved }) {
  const [request, setRequest] = useState(null);
  const [error, setError] = useState("");
  const generation = useRef(0);
  async function load() {
    const captured = ++generation.current;
    setRequest(null); setError("");
    if (!orderNumber) return;
    try {
      const { data } = await api.get("/store-delivery/assignments/cancellation-request", { params: { order_number: orderNumber } });
      if (captured === generation.current) setRequest(data);
    } catch (failure) {
      if (captured === generation.current && ![403, 404].includes(failure?.response?.status)) setError(message(failure));
    }
  }
  useEffect(() => { load(); return () => { generation.current += 1; }; }, [orderNumber]); // selected-order read only
  return <>{error && <p role="alert" className="rounded-xl bg-amber-50 p-3 text-sm">{error}<button type="button" onClick={load} className="mr-2 underline">تحديث طلب الإلغاء</button></p>}
    <CancellationWithdrawalAction key={`${orderNumber}:${request?.assignment_id}:${request?.expected_exception_at}`} request={request} onRefresh={load} onResolved={async () => { await load(); await onResolved?.(); }} />
  </>;
}
