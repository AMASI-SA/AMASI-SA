import { paymentFeeCompleteness } from "./paymentFeeCompleteness";

describe("combined payment fee display contract", () => {
    test("merchant fee evidence alone does not authorize a combined fee total", () => {
        const totals = {
            payment_fees_complete: true,
            total_payment_fees_complete: false,
            total_payment_fees: null,
            other_payment_fees: 12.5,
            ad_bank_commission_fees: null,
        };
        expect(paymentFeeCompleteness(totals).complete).toBe(false);
        expect(paymentFeeCompleteness(totals).hint).not.toBeNull();
        expect(totals.other_payment_fees).toBe(12.5);
        expect(totals.payment_fees_complete).toBe(true);
    });

    test("explicit null also fails closed for servers without the new flag", () => {
        expect(paymentFeeCompleteness({ payment_fees_complete: true, total_payment_fees: null }).complete).toBe(false);
    });

    test("only a legacy summary with finite component fees can rebuild a null total", () => {
        const fees = { total_payment_fees: null, other_payment_fees: 20 };
        const legacy = { legacySummary: true };
        expect(paymentFeeCompleteness(fees, legacy).complete).toBe(true);
        expect(paymentFeeCompleteness(fees).complete).toBe(false);
        expect(paymentFeeCompleteness({ ...fees, ad_bank_commission_fees: null }, legacy).complete).toBe(false);
        expect(paymentFeeCompleteness({ ...fees, total_payment_fees_complete: false }, legacy).complete).toBe(false);
    });

    test("confirmed zero is valid; an omitted legacy total preserves fallback compatibility", () => {
        expect(paymentFeeCompleteness({ payment_fees_complete: true, total_payment_fees_complete: true, total_payment_fees: 0 }).complete).toBe(true);
        expect(paymentFeeCompleteness({ payment_fees_complete: true, other_payment_fees: 12.5 }).complete).toBe(true);
    });

    test("incomplete merchant or combined authority cannot be overridden by a numeric total", () => {
        expect(paymentFeeCompleteness({ payment_fees_complete: false, total_payment_fees_complete: true, total_payment_fees: 12.5 }).complete).toBe(false);
        expect(paymentFeeCompleteness({ payment_fees_complete: true, total_payment_fees_complete: false, total_payment_fees: 12.5 }).complete).toBe(false);
    });

    test("existing estimate evidence is retained without authorizing an unavailable total", () => {
        const state = paymentFeeCompleteness({ payment_fees_complete: true, total_payment_fees: null, payment_fees_estimated: true, payment_fee_estimate_sources: [] });
        expect(state.complete).toBe(false);
        expect(state.estimated).toBe(true);
    });
});
