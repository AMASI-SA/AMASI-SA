import fs from "fs";
import path from "path";

// Match the existing Sidebar permission suite's virtual module identity.
// Mixed identities in Jest 27 can load the real ESM router across suites.
jest.mock("react-router-dom", () => ({
    NavLink: () => null,
    useLocation: () => ({ pathname: "/whatsapp-bank-review", search: "" }),
    useNavigate: () => jest.fn(),
}), { virtual: true });
jest.mock("../components/SidebarVisibilityDialog", () => () => null);

import { safeBankConversationUrl, safeBankOrderPath } from "./WhatsAppBankReview";
import { sidebarSectionsForUser } from "../components/Sidebar";

// Source contract check: the bank review screen must never become a payment
// confirmation button or accidentally re-use legacy GL-writing routes.
// Actual authenticated backend endpoints have independent RBAC tests.
const page = fs.readFileSync(
    path.join(__dirname, "WhatsAppBankReview.jsx"), "utf8",
);
const sidebar = fs.readFileSync(
    path.join(__dirname, "../components/Sidebar.jsx"), "utf8",
);
const app = fs.readFileSync(
    path.join(__dirname, "../App.js"), "utf8",
);
const v2 = fs.readFileSync(
    path.join(__dirname, "../components/MezanV2NavigationShell.jsx"), "utf8",
);

describe("read-only WhatsApp bank evidence review", () => {
    test("only GETs owner-scoped review endpoints", () => {
        expect(page).toContain('api.get(BASE + "/worklist"');
        expect(page).toContain('api.get(BASE + "/" + encodeURIComponent(selected.intent_id))');
        expect(page).not.toMatch(/api\.(post|put|patch|delete)\s*\(/i);
        expect(page).not.toContain("/bank-transfer-review/");
        expect(page).not.toContain("/orders/status");
        expect(page).not.toContain("mark-paid");
    });

    test("requires bank_receipts.view and never displays untrusted receipt URLs", () => {
        expect(sidebar).toContain('requiredPermission: "bank_receipts.view"');
        const links = (user) => sidebarSectionsForUser(user).flatMap(section => section.items || []);
        expect(links({ role: "employee", permissions: [] }).some(item => item.to === "/whatsapp-bank-review")).toBe(false);
        expect(links({ role: "employee", permissions: ["bank_receipts.view"] }).some(item => item.to === "/whatsapp-bank-review")).toBe(true);
        expect(page).toContain('data?.read_only !== true');
        expect(page).toContain("selected.source_message_id");
        expect(page).not.toContain("receipt_image_path");
        expect(page).not.toContain("recipient_iban");
        expect(page).not.toContain("bank_reference");
    });

    test("uses separate protected route, not legacy confirmation page", () => {
        expect(app).toContain('const WhatsAppBankReview = lazy(() => import("./pages/WhatsAppBankReview"))');
        expect(app).toContain('path="/whatsapp-bank-review"');
        expect(app).toContain("<WhatsAppBankReview />");
        expect(page).toContain("لم يؤكد النظام وصول المبلغ");
        expect(page).toContain("لا توجد بها إجراءات لتأكيد الدفع");
        expect(v2).toContain("bankReviewAllowed");
        expect(v2).toContain('user.permissions.includes("bank_receipts.view")');
        expect(v2).toContain('requiredPermission: "bank_receipts.view"');
    });
});

describe("bank staff navigation stays bound to original source and synced order", () => {
    const row = {
        account_id: 1, conversation_id: "3", salla_order_id: 90001,
        staff_conversation_url: "https://support.example.test/app/accounts/1/conversations/3",
    };

    test("opens the staff-authenticated original conversation", () => {
        expect(safeBankConversationUrl(row)).toBe(row.staff_conversation_url);
        expect(page).toContain('rel="noopener noreferrer"');
    });

    test.each([
        "javascript:alert(1)",
        "http://support.example.test/app/accounts/1/conversations/3",
        "https://user:pass@support.example.test/app/accounts/1/conversations/3",
        "https://support.example.test/app/accounts/2/conversations/3",
        "https://support.example.test/app/accounts/1/conversations/4",
        "https://support.example.test/app/accounts/1/conversations/3?receipt=private",
    ])("denies unsafe or mismatched source URL %s", (value) => {
        expect(safeBankConversationUrl({ ...row, staff_conversation_url: value })).toBeNull();
    });

    test("legacy accountless records expose no guessed conversation URL", () => {
        expect(safeBankConversationUrl({ ...row, account_id: null })).toBeNull();
    });

    test("only opens the exact canonical Salla order read back through Mezan", () => {
        const detail = { salla_order_id: 90001, reference_id: 302076044, mezan_order_path: "/orders-v2/302076044" };
        expect(safeBankOrderPath(detail, row)).toBe("/orders-v2/302076044");
        expect(safeBankOrderPath({ ...detail, salla_order_id: 90002 }, row)).toBeNull();
        expect(safeBankOrderPath({ ...detail, mezan_order_path: "//untrusted.example.test/" }, row)).toBeNull();
        expect(safeBankOrderPath({ ...detail, mezan_order_path: "/orders-v2/99999" }, row)).toBeNull();
    });
});
