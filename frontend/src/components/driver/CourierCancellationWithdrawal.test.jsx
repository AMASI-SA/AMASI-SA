import React, { act } from "react";
import { createRoot } from "react-dom/client";
import api from "../../lib/api";
import StaffCancellationWithdrawal, { CancellationWithdrawalAction, DriverCancellationWithdrawal } from "./CourierCancellationWithdrawal";

jest.mock("../../lib/api", () => ({ get: jest.fn(), post: jest.fn() }));
jest.mock("sonner", () => ({ toast: { success: jest.fn() } }));
const pending = { pending: true, assignment_id: "assignment", driver_id: "driver", can_withdraw: true,
  expected_exception_at: "2026-12-01T10:00:00+00:00", note: "طلب الإلغاء" };
const success = { data: { ok: true, status: "cancellation_withdrawn" } };
const deferred = () => { let resolve; const promise = new Promise(r => { resolve = r; }); return { promise, resolve }; };
let container, root;
beforeEach(() => {
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  api.get.mockReset(); api.post.mockReset();
  container = document.createElement("div"); document.body.appendChild(container);
  root = createRoot(container);
});
afterEach(async () => { await act(async () => root.unmount()); container.remove(); delete globalThis.IS_REACT_ACT_ENVIRONMENT; });
async function render(element) { await act(async () => root.render(element)); }

test("courier uses existing delivered button without a separate withdrawal action", async () => {
  await render(<DriverCancellationWithdrawal assignment={{ delivery_exception_code: "customer_requested_cancel", active: true }} />);
  expect(container.textContent).toContain("تم التوصيل» مباشرة");
  expect(container.querySelector("button")).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
  await render(<DriverCancellationWithdrawal assignment={{ delivery_exception_code: "customer_requested_cancel", cancel_approval_state: "reserved" }} />);
  expect(container.textContent).toContain("بدأ الموظف اعتماد الإلغاء");
});

test("staff command is explicit, source-bound and never confirms delivery or pays", async () => {
  api.post.mockResolvedValue(success);
  const resolved = jest.fn();
  await render(<CancellationWithdrawalAction request={pending} onResolved={resolved} />);
  expect(api.post).not.toHaveBeenCalled();
  await act(async () => container.querySelector("button").click());
  expect(api.post).toHaveBeenCalledTimes(1);
  const [path, body] = api.post.mock.calls[0];
  expect(path).toBe("/store-delivery/assignments/assignment/reject-cancellation");
  expect(body).toMatchObject({ expected_driver_id: "driver", expected_exception_at: pending.expected_exception_at, customer_reconfirmed: true });
  expect(body.request_id).toBeTruthy();
  expect(resolved).toHaveBeenCalledTimes(1);
});

test("unknown-result retry keeps one request id and duplicate clicks do not dispatch twice", async () => {
  api.post.mockRejectedValueOnce({ response: { data: { detail: { message: "نتيجة غير مؤكدة" } } } });
  await render(<CancellationWithdrawalAction request={pending} />);
  await act(async () => container.querySelector("button").click());
  expect(container.textContent).toContain("نتيجة غير مؤكدة");
  const requestId = api.post.mock.calls[0][1].request_id;
  const next = deferred(); api.post.mockReturnValueOnce(next.promise);
  await act(async () => { container.querySelector("button").click(); container.querySelector("button").click(); });
  expect(api.post).toHaveBeenCalledTimes(2);
  expect(api.post.mock.calls[1][1].request_id).toBe(requestId);
  await act(async () => next.resolve(success));
});

test("reserved cancellation offers no withdrawal mutation", async () => {
  await render(<CancellationWithdrawalAction request={{ ...pending, can_withdraw: false, blocked_message: "قيد الاعتماد" }} />);
  expect(container.textContent).toContain("قيد الاعتماد");
  expect(container.querySelector("button")).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

test("late selected-order response cannot attach a previous order action", async () => {
  const old = deferred();
  api.get.mockReturnValueOnce(old.promise).mockResolvedValueOnce({ data: { pending: false } });
  await render(<StaffCancellationWithdrawal orderNumber="old-order" />);
  await render(<StaffCancellationWithdrawal orderNumber="new-order" />);
  await act(async () => old.resolve({ data: pending }));
  expect(container.textContent).toBe("");
  expect(api.get.mock.calls.map(call => call[1].params.order_number)).toEqual(["old-order", "new-order"]);
  expect(api.post).not.toHaveBeenCalled();
});

test("unavailable or unauthorized staff read hides the action", async () => {
  api.get.mockRejectedValue({ response: { status: 403 } });
  await render(<StaffCancellationWithdrawal orderNumber="order" />);
  expect(container.querySelector("button")).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});
