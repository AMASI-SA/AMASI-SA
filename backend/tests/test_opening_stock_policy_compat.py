from operational_balance_store import digest
from operational_salla_release import _opening_policy_matches


def test_legacy_stock_choice_requires_unchanged_direct_physical_route():
    old = [{"id": "color", "name": "لون"}]
    options = [dict(old[0], stock_count_variant=True)]
    rule = dict(id="color", route="direct_assembly", physical=True)
    saved = dict(options=[rule], token=digest(["p", "123", old]))
    choice = dict(option_id="color", value_id="silver")
    config = dict(selections=[choice], deferred_option_ids=[])

    def accepts(policy=saved, catalog=options, selection=config):
        return _opening_policy_matches(policy, "p", "123", catalog, selection)

    assert accepts()
    assert not accepts(catalog=[dict(options[0], name="مقاس")])
    assert not accepts(dict(saved, token="stale"))
    assert not accepts(dict(saved, options=[dict(rule, physical=False)]))
    assert not accepts(dict(saved, options=[dict(rule, route="supplier")]))
    assert not accepts(dict(saved, options=[rule, rule]))
    assert not accepts(selection={})
    assert not accepts(selection=dict(config, selections=[choice, choice]))
    assert not accepts(selection=dict(config, deferred_option_ids=["color"]))
    assert accepts(dict(saved, token=digest(["p", "123", options])))
