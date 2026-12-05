import React, { act } from "react";
import { createRoot } from "react-dom/client";
import CompletedPaymentRecovery from "./CompletedPaymentRecovery";
import http from "../../lib/api";

jest.mock("../../lib/api", () => ({get: jest.fn(), post: jest.fn()}));
let host, root;
const scope = "owner-scope";
const context = {actor:{is_owner:true},session_scope:scope};
const rows = [{event_id:"e1",order_number:"1",status:"not_checked"},
    {event_id:"e2",order_number:"2",status:"worker_receipt"},
    {event_id:"e3",order_number:"3",status:"held"}];
const page = {session_scope:scope,cutoff:"cutoff",until:"until",next:null,rows};
const click = text => act(async () => Array.from(host.querySelectorAll("button")).find(x=>x.textContent===text).click());

beforeEach(async () => {
    global.IS_REACT_ACT_ENVIRONMENT = true;
    Object.defineProperty(global, "crypto", {value:{randomUUID:()=> "attempt"}, configurable:true});
    jest.clearAllMocks();
    host = document.body.appendChild(document.createElement("div"));
    root = createRoot(host);
    await act(async () => root.render(<CompletedPaymentRecovery context={context}/>));
});
afterEach(async () => { await act(async () => root.unmount()); host.remove(); });

test("an explicit page read does no financial work and each eligible row is verified once per click", async () => {
    http.get.mockResolvedValue({data:page});
    http.post.mockImplementation(async (_url, payload) => ({data:{session_scope:scope,event_id:payload.event_id,
        status:"already_posted", amount:"13.99"}}));
    expect(http.get).not.toHaveBeenCalled();
    await click("عرض دفعة المدفوعات");
    expect(http.post).not.toHaveBeenCalled();
    await click("تحقق وسجّل المدفوعات المثبتة لهذه الدفعة");
    expect(http.post.mock.calls.map(([,v])=>v.event_id)).toEqual(["e1","e3"]);
    expect(host.textContent).toContain("طابق قيدًا موجودًا");
    expect(http.get).toHaveBeenCalledTimes(1);
});

test("a lost response stops the batch; rereading only fetches saved outcomes", async () => {
    http.get.mockResolvedValue({data:page});
    http.post.mockRejectedValue(new Error("network"));
    await click("عرض دفعة المدفوعات");
    await click("تحقق وسجّل المدفوعات المثبتة لهذه الدفعة");
    expect(http.post).toHaveBeenCalledTimes(1);
    expect(host.querySelector('[role="alert"]')).toBeTruthy();
    await click("إعادة قراءة الدفعة");
    expect(http.post).toHaveBeenCalledTimes(1);
    expect(http.get).toHaveBeenCalledTimes(2);
});

test("a mixed page sends each expected state serially and leaves deferred work scheduled", async () => {
    http.get.mockResolvedValue({data:{...page, rows:[
        {event_id:"due", order_number:"1", state:"pending",status:"not_checked"},
        {event_id:"delay", order_number:"2", state:"pending",status:"retry_scheduled",reason:"prospective_native_read_forbidden",retry_at:"2026-12-04T06:10:00Z"},
        {event_id:"complete", order_number:"3", state:"done",status:"held"},
        {event_id:"worker", order_number:"4", state:"done",status:"posted", receipt_origin:"worker",amount:"10.00"},
    ]}});
    let release;
    http.post.mockImplementationOnce(() => new Promise(resolve => {release = () => resolve({data:{session_scope:scope,event_id:"due",status:"posted",
        receipt_origin:"owner_pending",amount:"15.00",receipt_key:"opaque"}});}));
    http.post.mockResolvedValueOnce({data:{session_scope:scope,event_id:"complete",status:"already_posted",receipt_origin:"owner_completed"}});
    await click("عرض دفعة المدفوعات");
    expect(host.textContent).toContain("صلاحية قراءة عمليات سلة غير متاحة");
    expect(host.textContent).toContain("العامل التلقائي");
    await click("تحقق وسجّل المدفوعات المثبتة لهذه الدفعة");
    expect(http.post.mock.calls.map(([,p])=>[p.event_id,p.expected_state])).toEqual([["due","pending"]]);
    await act(async () => release());
    expect(http.post.mock.calls.map(([,p])=>[p.event_id,p.expected_state])).toEqual([["due","pending"],["complete","done"]]);
    expect(host.textContent).toContain("تحقق يدوي لحدث معلّق");
});

test("only proven receipts expose the stable accounting ID, funding method and original capture clock", async () => {
    const receipt = "a".repeat(64);
    const proof = {receipt_key:receipt, captured_at:"2026-12-03T08:10:00Z", payment_method:"mada", revision:17};
    http.get.mockResolvedValue({data:{...page,rows:[
        {...rows[0],status:"already_posted",...proof},
        {...rows[2],status:"held",...proof,receipt_key:"b".repeat(64)}]}});
    await click("عرض دفعة المدفوعات");
    expect(host.querySelectorAll("details")).toHaveLength(1);
    expect(host.textContent).toContain(receipt);
    expect(host.textContent).toContain("مدى");
    expect(host.querySelector("details time").getAttribute("datetime")).toBe(proof.captured_at);
    expect(host.textContent).not.toContain("b".repeat(64));
    expect(http.post).not.toHaveBeenCalled();
});
