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
