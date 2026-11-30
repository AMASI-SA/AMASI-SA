from dashboard_v2_ad_costs import apply_cost_settings_to_fact_rows


def card_bank_fees(spend, policy=None):
    bank = apply_cost_settings_to_fact_rows(
        {"snapchat": [{"ad_account_id": "snap-test", "date": "2026-11-11",
                       "currency_native": "SAR", "spend_native": spend}]},
        [],
        [{"provider": "snapchat_ads", "external_account_id": "snap-test",
          "native_currency": "SAR", "exchange_rate_to_sar": 1,
          **({"apply_bank_commission": False} if policy is None else policy)}],
    )
    return {key: value for key, value in bank.items() if key != "platform_rows"}
