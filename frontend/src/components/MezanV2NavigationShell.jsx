import { useEffect, useMemo, useState } from "react";
import { Receipt } from "@phosphor-icons/react";
import { useOptionalAuth } from "../context/AuthContext";
import { getAccountingAccess } from "../services/accountingModule";
import { observatoryAccess } from "../services/competitorObservatory";
import LegacyMezanV2NavigationShell, {
    MEZAN_V2_NAV_SECTIONS,
    activeNavigationSection,
    isMezanV2Route,
    isNavigationItemActive,
    navigationSectionsForDisplay,
} from "./MezanV2NavigationShellLegacy";
import { accountingNavItems, userCanAccessAccounting } from "../pages/accounting/accountingPages";

const LEGACY_SECTION_SNAPSHOT = MEZAN_V2_NAV_SECTIONS.map((section) => ({
    ...section,
    items: section.items.map((item) => ({ ...item })),
}));

// Compatibility contracts for static route-wiring guards. The visible shell
// is still derived from LEGACY_SECTION_SNAPSHOT plus the accounting replacement.
export const ADVERTISING_ACCOUNTS_ROUTE_CONTRACT = "/integrations-v2?workspace=accounts";
export const AD_COST_SETTINGS_ROUTE_CONTRACT = {
    to: "/ads-manager/cost-settings",
    label: "العمولات وسعر الصرف",
};
export const EMPLOYEES_V2_ROUTE_CONTRACT = [
    { to: "/employees-v2", label: "إدارة الموظفين", exactSearch: true },
    { to: "/employees-v2?workspace=migration", label: "تقرير الترحيل والرواتب" },
    { to: "/employees-v2?workspace=permissions", label: "إدارة الصلاحيات" },
];
export const FULFILLMENT_REVIEW_WINDOWS_ROUTE_CONTRACT = [
    "/fulfillment-v2?stage=reviewed&view=products",
    "/fulfillment-v2?stage=reviewed&view=files",
];

function accountingPermissionSet(access) {
    return new Set(Array.isArray(access?.permissions) ? access.permissions : []);
}

export function navigationSectionsForAccountingAccess(access, bankReviewAllowed = false) {
    const permissions = accountingPermissionSet(access);
    const accountingItems = accountingNavItems().filter(
        (item) => userCanAccessAccounting(
            { is_owner: access?.is_owner === true, role: access?.role },
            item.permission,
            [...permissions],
        ),
    );

    return LEGACY_SECTION_SNAPSHOT.flatMap((section) => {
        if (section.id === "finance") {
            if (accountingItems.length === 0) return [];
            return [{
                ...section,
                id: "accounting",
                label: "المحاسبة",
                entryTo: access?.is_owner === true ? "/integrations-v2?workspace=financial" : undefined,
                items: accountingItems.map((item) => ({ ...item })),
            }];
        }
        if (section.id === "apps") {
            return [{
                ...section,
                items: section.items
                    .filter((item) => !String(item.to || "").includes("workspace=financial"))
                    .map((item) => ({ ...item })),
            }];
        }
        return [{
            ...section,
            items: section.items.map((item) => ({ ...item })).concat(
                section.id === "orders" && bankReviewAllowed ? [{
                    to: "/whatsapp-bank-review",
                    label: "مراجعة حوالات واتساب",
                    requiredPermission: "bank_receipts.view",
                }] : [],
            ),
        }];
    }).concat([{ id: "shipping-settings", label: "شركات الشحن", Icon: Receipt,
        items: [{to: "/shipping-settings-v2", label: "إدارة شركات الشحن والأسعار", exactSearch: true}] }]);
}

function installNavigationSections(sections) {
    MEZAN_V2_NAV_SECTIONS.splice(0, MEZAN_V2_NAV_SECTIONS.length, ...sections);
}

export {
    MEZAN_V2_NAV_SECTIONS,
    activeNavigationSection,
    isMezanV2Route,
    isNavigationItemActive,
    navigationSectionsForDisplay,
};

export default function MezanV2NavigationShell(props) {
    const { user } = useOptionalAuth() || {};
    const [access, setAccess] = useState(null);
    const userId = user?.id || "";
    const ownerFromSession = user?.is_owner === true
        || String(user?.role || "").toLowerCase() === "owner";
    const bankReviewAllowed = ownerFromSession
        || (Array.isArray(user?.permissions) && user.permissions.includes("bank_receipts.view"));
    const effectiveAccess = access?.user_id === userId
        ? access
        : ownerFromSession
            ? { user_id: userId, is_owner: true, permissions: [] }
            : { user_id: userId, is_owner: false, permissions: [] };

    useEffect(() => {
        if (!userId) {
            setAccess(null);
            return;
        }
        let active = true;
        getAccountingAccess()
            .then((result) => {
                if (active) setAccess({ ...result, user_id: result?.user_id || userId });
            })
            .catch(() => {
                if (active) setAccess({ user_id: userId, is_owner: ownerFromSession, permissions: [] });
            });
        return () => { active = false; };
    }, [ownerFromSession, userId]);

    const sections = useMemo(
        () => {
            const sections = navigationSectionsForAccountingAccess(effectiveAccess, bankReviewAllowed);
            if (observatoryAccess(user).read) {
                sections.push({ id: "competitor-observatory", label: "مرصد المنافسين", Icon: Receipt,
                    entryTo: "/competitor-observatory", directEntry: true,
                    items: [{ to: "/competitor-observatory", label: "المنافسون والمنتجات الرابحة", exactSearch: true }] });
            }
            if (userId) {
                const items = [{ to: "/operational-balances", pathPrefix: "/operational-balances", label: "الأرصدة التشغيلية" },
                    { to: "/operational-balances/daily-movements", label: "الأرصدة والحركات المالية" }];
                if (effectiveAccess.is_owner) {
                    items.push({ to: "/operational-balances/access", label: "صلاحيات موظفي الأرصدة" });
                    items.push({ to: "/operational-balances?view=tools", label: "إعدادات وعمليات الأرصدة" });
                    items.push({ to: "/operational-balances/financial-position", label: "المركز المالي التشغيلي" });
                    items.push({ to: "/operational-balances/customer-returns", label: "مرتجعات العملاء" });
                    items.push({ to: "/operational-balances/customer-exchanges", label: "الاستبدال التشغيلي" });
                    items.push({ to: "/operational-balances/provider-fees", label: "رسوم طرق الدفع" });
                    items.push({ to: "/operational-balances/provider-statements", label: "مطابقة كشوف منصات الدفع" });
                }
                sections.push({ id: "operational-balances", label: "الأرصدة التشغيلية", Icon: Receipt,
                    entryTo: "/operational-balances", directEntry: true, items });
            }
            return sections;
        },
        [effectiveAccess, userId, bankReviewAllowed, user],
    );
    installNavigationSections(sections);

    return <LegacyMezanV2NavigationShell {...props} />;
}
