import { buildPaymentFeeRows } from "./paymentFeeRows";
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


describe("dated advertising commission detail", () => {
    test("a spanning mixed-rate account never inherits the portfolio rate", () => {
        const [mixed, fixed] = buildPaymentFeeRows([{
            key: "ad_bank_commissions", total_sales: 600, fee_amount: 19, commission_percent: 3.1667,
            sub_methods: [
                { key: "ad_bank:a", kind: "ad_bank_commission", total_sales: 300,
                    fee_amount: 5, commission_percent: null, apply_bank_commission: true },
                { key: "ad_bank:b", kind: "ad_bank_commission", total_sales: 400,
                    fee_amount: 14, commission_percent: 3.5, apply_bank_commission: true },
            ],
        }]);
        expect(mixed.commissionPercent).toBeNull();
        expect(mixed.feeAmount).toBe(5);
        expect(fixed.commissionPercent).toBe(3.5);
        expect(fixed.feeAmount).toBe(14);
    });

    test("explicit zero ad-account commission remains zero, not portfolio rate", () => {
        const [row] = buildPaymentFeeRows([{ key: "ad_bank_commissions", commission_percent: 3.5,
            sub_methods: [{ kind: "ad_bank_commission", commission_percent: 0, fee_amount: 0 }] }]);
        expect(row.commissionPercent).toBe(0);
        expect(row.feeAmount).toBe(0);
    });

    test("legacy customer payment methods retain their existing group-rate fallback", () => {
        const [row] = buildPaymentFeeRows([{ key: "card", commission_percent: 2.3,
            sub_methods: [{ key: "mada", commission_percent: null, fee_amount: 4.6 }] }]);
        expect(row.commissionPercent).toBe(2.3);
        expect(row.feeAmount).toBe(4.6);
    });
});
