"""Product-defining customer choices, distinct from fees and free text."""


def is_product_choice(binding):
    label = " ".join(str(binding.get("option_name") or "").casefold().split()).strip(" :؟?")
    return (
        binding.get("mode") == "direct"
        and bool(binding.get("option_id"))
        and str(binding.get("value_id") or "").strip() not in {"", "__option__", "filled"}
        and binding.get("cost_treatment") != "included_in_base"
        and label in {"المنتج", "اختر المنتج", "نوع المنتج", "المقاس", "مقاس", "اختر المقاس",
                      "مقاس الأم", "مقاس الام", "مقاس البنت", "product", "size", "product type"}
    )
