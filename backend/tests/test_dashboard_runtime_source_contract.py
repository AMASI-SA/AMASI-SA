"""Source parity guards and exact reviewed semantic variants (no DB/network)."""
import ast
import asyncio
import copy
import hashlib
from pathlib import Path
import subprocess
import time
import unittest

import dashboard_cpu_budget as cpu

# These behavior tests must also run in the existing CI jobs which explicitly
# select this source-contract file instead of discovering the entire test tree.
from tests.test_dashboard_tiktok_executive_contract_review import TikTokExecutiveContractReview

BASE = '0abf4517afd10e9e331fc10dbbca1c60b981c505'
ROOT = Path(__file__).resolve().parents[2]
PAIRS = [
    ('order_currency.py', 'summarize_orders_sar'),
    ('orders_db.py', 'orders_to_parsed'),
    ('dashboard_v2_ads_executive.py', 'build_salla_ads_executive_breakdown'),
    ('product_catalog_cost_resolution.py', 'index_current_catalog_products'),
    ('dashboard_v2_routes.py', 'build_mezan_v2_product_cost'),
]


def function(text, name):
    return next(n for n in ast.parse(text).body if getattr(n, 'name', None) == name)


def remove_reviewed_tiktok_coverage_guard(source):
    """Undo only the three reviewed TikTok edits, retaining the original pin.

    The producer preserves a compatibility subtotal in ``breakdown`` when an
    advertiser/day is missing. The owner-approved consumer change withholds
    the full portfolio spend and its ratios in that case. Exact replacement
    plus the existing historical hash leaves every other reducer byte pinned;
    the cooperative reducer is still compared against the unmodified current
    function below. No read, budget, oracle, or financial policy is normalized.
    """
    guarded_spend = '''        provider_metrics = (ads.get("providers") or {}).get(provider) or {}
        # TikTok breakdown is the verified *known subtotal*, not a full
        # portfolio amount when an advertiser/day lacks source evidence.
        # Do not turn missing coverage into zero, CPA or ROAS.
        tiktok_unknown = (
            provider == "tiktok" and provider_metrics.get("coverage_complete") is False
        )
        raw_spend = None if tiktok_unknown else (ads.get("breakdown") or {}).get(spend_key)'''
    assert source.count(guarded_spend) == 1
    source = source.replace(guarded_spend,
        '        raw_spend = (ads.get("breakdown") or {}).get(spend_key)')
    original_metrics_position = '''            total_cpa_complete = False
        snapchat_metrics_unknown ='''
    assert source.count(original_metrics_position) == 1
    source = source.replace(original_metrics_position,
        '''            total_cpa_complete = False
        provider_metrics = (ads.get("providers") or {}).get(provider) or {}
        snapchat_metrics_unknown =''')
    guarded_completeness = '"amount_complete": False if tiktok_unknown else provider_metrics.get("amount_complete"),'
    assert source.count(guarded_completeness) == 1
    return source.replace(guarded_completeness,
        '"amount_complete": provider_metrics.get("amount_complete"),')


class RemoveCheckpoints(ast.NodeTransformer):
    """Remove only the explicitly approved scheduling scaffolding."""
    def visit_ImportFrom(self, node):
        if node.module in {'dashboard_cpu_budget', 'order_currency'}:
            return None
        return node

    def visit_Assign(self, node):
        if len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) and node.targets[0].id == 'budget':
            assert isinstance(node.value, ast.Call) and node.value.func.id == 'CPUWorkBudget'
            return None
        return self.generic_visit(node)

    def visit_Expr(self, node):
        if isinstance(node.value, ast.Await):
            assert ast.unparse(node.value.value) in {'budget.checkpoint()', 'checkpoint()'}
            return None
        return self.generic_visit(node)

    def visit_Await(self, node):
        call = node.value
        if isinstance(call, ast.Call) and isinstance(call.func, ast.Name):
            if call.func.id == 'summarize_orders_sar_cooperative':
                assert len(call.keywords) == 1 and call.keywords[0].arg == 'checkpoint'
                call.func.id, call.keywords = 'summarize_orders_sar', []
                return call
            if call.func.id == 'index_current_catalog_products_cooperative':
                call.func.id = '_index_products'
                return call
        return self.generic_visit(node)


class SelectDefaultProductRows(ast.NodeTransformer):
    """Evaluate only the new explicit True default, retaining the frozen oracle."""
    conditional_count = 0
    skip_count = 0
    unpack_count = 0
    empty_count = 0

    def visit_Call(self, node):
        if isinstance(node.func, ast.Name) and node.func.id == '_empty_product_cost_result':
            assert not node.args
            assert len(node.keywords) == 1 and node.keywords[0].arg == 'include_product_rows'
            assert ast.unparse(node.keywords[0].value) == 'include_product_rows'
            self.empty_count += 1
            node.keywords = []
            return node
        return self.generic_visit(node)

    def visit_IfExp(self, node):
        if isinstance(node.test, ast.Name) and node.test.id == 'include_product_rows':
            assert ast.unparse(node.orelse) in {'{}', '([], {})'}
            self.conditional_count += 1
            return self.visit(node.body)
        return self.generic_visit(node)

    def visit_If(self, node):
        if ast.unparse(node.test) == 'not include_product_rows':
            assert len(node.body) == 1 and isinstance(node.body[0], ast.Continue)
            assert not node.orelse
            self.skip_count += 1
            return None
        return self.generic_visit(node)

    def visit_Dict(self, node):
        node = self.generic_visit(node)
        keys, values = [], []
        for key, value in zip(node.keys, node.values):
            if key is None and isinstance(value, ast.Dict):
                assert [key.value for key in value.keys] == ['product_rows', 'product_profit_summary']
                self.unpack_count += 1
                keys.extend(value.keys)
                values.extend(value.values)
            else:
                keys.append(key)
                values.append(value)
        node.keys, node.values = keys, values
        return node


class SelectDefaultCostCollector(ast.NodeTransformer):
    """Remove only the three reviewed, disabled-by-default observer hooks."""
    def __init__(self):
        self.calls = []

    def visit_If(self, node):
        if ast.unparse(node.test) == 'cost_collector is not None':
            assert not node.orelse and len(node.body) == 1
            assert isinstance(node.body[0], ast.Expr)
            call = ast.unparse(node.body[0].value)
            assert call in {
                'cost_collector.begin_order(order)',
                'cost_collector.observe_line(order, item, result)',
                'cost_collector.finish_order(order, adjusted_total)',
            }
            self.calls.append(call)
            return None
        return self.generic_visit(node)


class SelectDefaultAuthorityReads(ast.NodeTransformer):
    """Remove only the reviewed False-default scheduling argument."""
    def __init__(self):
        self.calls = 0

    def visit_Call(self, node):
        if isinstance(node.func, ast.Name) and node.func.id == 'load_order_cost_authority':
            keywords = [keyword for keyword in node.keywords if keyword.arg == 'parallel_reads']
            assert len(keywords) == 1
            assert ast.dump(keywords[0].value) == ast.dump(ast.Name(id='parallel_order_cost_reads', ctx=ast.Load()))
            node.keywords.remove(keywords[0])
            self.calls += 1
        return self.generic_visit(node)


class RemoveProductRefreshStages:
    """Unwrap only the five reviewed product observers; preserve every body."""
    stages = (
        'profit_product_catalog', 'profit_product_inputs',
        'profit_product_authority', 'profit_product_supplier',
        'profit_product_reduce',
    )

    def visit(self, node):
        assert isinstance(node, ast.AsyncFunctionDef)
        assert node.name == 'build_mezan_v2_product_cost_cooperative'
        assert [type(statement) for statement in node.body] == [
            ast.If, ast.ImportFrom, ast.With, ast.With,
            ast.With, ast.With, ast.Assign, ast.With,
        ]
        imported = node.body[1]
        expected_import = ast.parse(
            'from operational_demand_refresh import refresh_stage'
        ).body[0]
        assert ast.dump(imported) == ast.dump(expected_import)
        scopes = [node.body[index] for index in (2, 3, 4, 5, 7)]
        for scope, label in zip(scopes, self.stages):
            expected = ast.parse(f"with refresh_stage('{label}'):\n    pass").body[0]
            assert [ast.dump(item) for item in scope.items] == [
                ast.dump(item) for item in expected.items
            ]
            assert scope.type_comment is None
        # No extra scope, import, or use of the observer binding can be hidden
        # inside an approved body and disappear during normalization.
        assert [part for part in ast.walk(node)
                if isinstance(part, (ast.With, ast.AsyncWith))] == scopes
        assert [part for part in ast.walk(node)
                if isinstance(part, ast.ImportFrom)
                and part.module == 'operational_demand_refresh'] == [imported]
        assert {id(part) for part in ast.walk(node)
                if isinstance(part, ast.Name) and part.id == 'refresh_stage'} == {
            id(scope.items[0].context_expr.func) for scope in scopes
        }
        node.body = [node.body[0], *scopes[0].body, *scopes[1].body,
                     *scopes[2].body, *scopes[3].body, node.body[6],
                     *scopes[4].body]
        return node


class SourceContract(unittest.TestCase):
    def test_reducers_and_unchanged_shared_apis(self):
        for file, name in PAIRS:
            with self.subTest(function=name):
                baseline = subprocess.check_output(['git', 'show', BASE + ':backend/' + file], cwd=ROOT, text=True, encoding='utf8')
                current = (ROOT/'backend'/file).read_text(encoding='utf8')
                before = function(baseline, name)
                current_function = function(current, name)
                if name == 'build_salla_ads_executive_breakdown' and ast.dump(before) != ast.dump(current_function):
                    # PR1527 intentionally keeps unobserved Snapchat platform
                    # conversions unknown, including operational zero spend.
                    # Permit only this exact reviewed function; all other
                    # reducers/oracles/read limits/budgets remain frozen.
                    # Source-segment bytes avoid Python AST-version hash drift.
                    reviewed = ast.get_source_segment(current, current_function)
                    # PR2206: only independently tested incomplete-TikTok
                    # masking is permitted; keep PR1527's original hash.
                    reviewed = remove_reviewed_tiktok_coverage_guard(reviewed)
                    self.assertEqual(hashlib.sha256(reviewed.encode('utf8')).hexdigest(),
                        'f5cee5a805a89be37057afd1f573b62b7500c884e73f1fa11123dfbcfe1302e3')
                    before = current_function
                elif name == 'build_mezan_v2_product_cost' and ast.dump(before) != ast.dump(current_function):
                    # MZ2 bundle-cost correction intentionally reads immutable
                    # order authority in one batch before the existing reducer.
                    # PR1795 also adds audited unit attribution; financial amounts stay unchanged.
                    # The owner-requested received-unit change adds the shared
                    # invoice resolver after historical authority. Exact empty
                    # receipt reads are audited by the native runtime gate;
                    # synthetic integration proves all three report surfaces.
                    # Positive frozen service scope is re-priced only after
                    # exact line-fingerprint verification; no extra reads.
                    # Catalog memory recovery resolves global lightweight
                    # aliases before selected-document hydration, and skips
                    # every cost read for an empty cohort. The test below
                    # pins the entire remaining reducer/authority read tail
                    # to the previously reviewed production source.
                    # Keep cooperative scheduling parity and all fixed budgets.
                    reviewed = ast.get_source_segment(current, current_function)
                    self.assertEqual(hashlib.sha256(reviewed.encode('utf8')).hexdigest(),
                        'ed1258846025d40913ab8de3ce8b317c3a6342d0c71bfa5854ae5fe41542ed49')
                    before = current_function
                else:
                    self.assertEqual(ast.dump(before), ast.dump(current_function))
                adopted = copy.deepcopy(function(current, name+'_cooperative'))
                if name == 'build_mezan_v2_product_cost':
                    adopted = RemoveProductRefreshStages().visit(adopted)
                    self.assertEqual([arg.arg for arg in adopted.args.kwonlyargs],
                                     ['include_product_rows', 'cost_collector', 'parallel_order_cost_reads'])
                    self.assertEqual([ast.unparse(arg.annotation) for arg in adopted.args.kwonlyargs],
                                     ['bool', 'DashboardAdsCostCollector | None', 'bool'])
                    self.assertEqual([ast.dump(value) for value in adopted.args.kw_defaults],
                                     [ast.dump(ast.Constant(value=True)), ast.dump(ast.Constant(value=None)),
                                      ast.dump(ast.Constant(value=False))])
                    adopted.args.kwonlyargs, adopted.args.kw_defaults = [], []
                    authority_reads = SelectDefaultAuthorityReads()
                    adopted = authority_reads.visit(adopted)
                    self.assertEqual(authority_reads.calls, 1)
                    collector = SelectDefaultCostCollector()
                    adopted = collector.visit(adopted)
                    self.assertEqual(collector.calls, [
                        'cost_collector.begin_order(order)',
                        'cost_collector.observe_line(order, item, result)',
                        'cost_collector.finish_order(order, adjusted_total)',
                    ])
                    default_rows = SelectDefaultProductRows()
                    adopted = default_rows.visit(adopted)
                    self.assertEqual((default_rows.conditional_count, default_rows.skip_count,
                                      default_rows.unpack_count, default_rows.empty_count), (3, 1, 1, 1))
                adopted = RemoveCheckpoints().visit(adopted)
                adopted.name = name
                if name == 'summarize_orders_sar':
                    self.assertEqual([a.arg for a in adopted.args.kwonlyargs], ['checkpoint'])
                    adopted.args.kwonlyargs, adopted.args.kw_defaults = [], []
                if isinstance(before, ast.FunctionDef):
                    adopted = ast.FunctionDef(**vars(adopted))
                self.assertEqual(ast.dump(before), ast.dump(adopted))

    def test_tiktok_guard_normalizer_rejects_unreviewed_semantics(self):
        current = (ROOT/'backend/dashboard_v2_ads_executive.py').read_text(encoding='utf8')
        reviewed = ast.get_source_segment(current, function(current, 'build_salla_ads_executive_breakdown'))
        mutations = {
            'other_provider': ('provider == "tiktok"', 'provider == "meta"'),
            'wrong_coverage': ('provider_metrics.get("coverage_complete") is False',
                               'provider_metrics.get("coverage_complete") is True'),
            'missing_as_zero': ('raw_spend = None if tiktok_unknown',
                                'raw_spend = 0 if tiktok_unknown'),
            'false_completeness': ('"amount_complete": False if tiktok_unknown',
                                   '"amount_complete": True if tiktok_unknown'),
            'extra_guard_effect': ('        tiktok_unknown = (',
                                   '        unexpected_side_effect()\n        tiktok_unknown = ('),
        }
        for label, (before, after) in mutations.items():
            with self.subTest(mutation=label):
                self.assertEqual(reviewed.count(before), 1)
                with self.assertRaises(AssertionError):
                    remove_reviewed_tiktok_coverage_guard(reviewed.replace(before, after))

    def test_tiktok_guard_normalizer_preserves_other_policy_and_side_effect_changes(self):
        current = (ROOT/'backend/dashboard_v2_ads_executive.py').read_text(encoding='utf8')
        reviewed = ast.get_source_segment(current, function(current, 'build_salla_ads_executive_breakdown'))
        mutations = {
            'cpa_rounding': ('round(spend / platform_orders, 2)', 'round(spend / platform_orders, 1)'),
            'sales_policy': ('round(salla_sales / spend, 2)', 'round(salla_sales / spend, 1)'),
            'write': ('    salla = {', '    unexpected_financial_write()\n    salla = {'),
            'shadow_coverage': ('        parsed_spend = _optional_nonnegative(raw_spend)',
                               '        raw_spend = 0\n        parsed_spend = _optional_nonnegative(raw_spend)'),
        }
        for label, (before, after) in mutations.items():
            with self.subTest(mutation=label):
                self.assertEqual(reviewed.count(before), 1)
                changed = remove_reviewed_tiktok_coverage_guard(reviewed.replace(before, after))
                self.assertIn(after, changed)
                self.assertNotEqual(hashlib.sha256(changed.encode('utf8')).hexdigest(),
                    'f5cee5a805a89be37057afd1f573b62b7500c884e73f1fa11123dfbcfe1302e3')

    def test_catalog_cohort_loading_preserves_existing_cost_reducer_and_companion_reads(self):
        baseline = subprocess.check_output([
            'git', 'show', '10ee7b41204dd1d39c8b91daf9f0a9d899041ebb:backend/dashboard_v2_routes.py',
        ], cwd=ROOT, text=True, encoding='utf8')
        current = (ROOT/'backend/dashboard_v2_routes.py').read_text(encoding='utf8')

        def companion_reads_and_reducer(node):
            start = next(index for index, statement in enumerate(node.body)
                         if isinstance(statement, ast.Assign)
                         and ast.unparse(statement.targets[0]) == 'profiles')
            return ast.dump(ast.Module(body=node.body[start:], type_ignores=[]))

        for name in ('build_mezan_v2_product_cost', 'build_mezan_v2_product_cost_cooperative'):
            with self.subTest(function=name):
                adopted = function(current, name)
                if name == 'build_mezan_v2_product_cost_cooperative':
                    adopted = RemoveProductRefreshStages().visit(adopted)
                self.assertEqual(companion_reads_and_reducer(function(baseline, name)),
                                 companion_reads_and_reducer(adopted))

    def test_product_refresh_normalizer_rejects_unreviewed_scaffolding(self):
        current = (ROOT/'backend/dashboard_v2_routes.py').read_text(encoding='utf8')
        original = function(current, 'build_mezan_v2_product_cost_cooperative')
        mutations = {
            'other_function': lambda node: setattr(node, 'name', 'other_reducer'),
            'import_alias': lambda node: setattr(node.body[1].names[0], 'asname', 'stage'),
            'import_module': lambda node: setattr(node.body[1], 'module', 'other_observer'),
            'relative_import': lambda node: setattr(node.body[1], 'level', 1),
            'extra_import_name': lambda node: node.body[1].names.append(ast.alias(name='other')),
            'label': lambda node: setattr(node.body[2].items[0].context_expr.args[0],
                                          'value', 'profit_product_other'),
            'call_alias': lambda node: setattr(node.body[2].items[0].context_expr.func,
                                               'id', 'stage'),
            'as_binding': lambda node: setattr(node.body[2].items[0], 'optional_vars',
                                               ast.Name(id='stage', ctx=ast.Store())),
            'extra_argument': lambda node: node.body[2].items[0].context_expr.args.append(
                ast.Constant(value='extra')),
            'keyword': lambda node: node.body[2].items[0].context_expr.keywords.append(
                ast.keyword(arg='owner', value=ast.Constant(value='private'))),
            'multiple_contexts': lambda node: node.body[2].items.append(
                copy.deepcopy(node.body[3].items[0])),
            'missing_scope': lambda node: node.body.pop(2),
            'extra_scope': lambda node: node.body.insert(2, copy.deepcopy(node.body[2])),
            'scope_order': lambda node: node.body.__setitem__(slice(2, 4), node.body[2:4][::-1]),
            'nested_scope': lambda node: node.body[2].body.append(copy.deepcopy(node.body[3])),
            'nested_import': lambda node: node.body[2].body.append(copy.deepcopy(node.body[1])),
            'extra_observer_call': lambda node: node.body[2].body.append(
                ast.parse("refresh_stage('profit_product_catalog')").body[0]),
        }
        for label, mutate in mutations.items():
            with self.subTest(scaffolding=label):
                adopted = copy.deepcopy(original)
                mutate(adopted)
                with self.assertRaises(AssertionError):
                    RemoveProductRefreshStages().visit(adopted)

    def test_product_refresh_normalizer_preserves_body_query_and_calculation_changes(self):
        baseline = subprocess.check_output([
            'git', 'show', '10ee7b41204dd1d39c8b91daf9f0a9d899041ebb:backend/dashboard_v2_routes.py',
        ], cwd=ROOT, text=True, encoding='utf8')
        current = (ROOT/'backend/dashboard_v2_routes.py').read_text(encoding='utf8')
        name = 'build_mezan_v2_product_cost_cooperative'

        def companion_tail(node):
            start = next(index for index, statement in enumerate(node.body)
                         if isinstance(statement, ast.Assign)
                         and ast.unparse(statement.targets[0]) == 'profiles')
            return ast.dump(ast.Module(body=node.body[start:], type_ignores=[]))

        reference = companion_tail(function(baseline, name))
        for change in ('body', 'query', 'calculation'):
            with self.subTest(change=change):
                adopted = function(current, name)
                if change == 'body':
                    changed = ast.parse('unexpected_side_effect()').body[0]
                    adopted.body[3].body.append(changed)
                elif change == 'query':
                    changed = next(part for part in ast.walk(adopted.body[3].body[0])
                                   if isinstance(part, ast.Constant) and part.value == 'user_id')
                    changed.value = 'unreviewed_owner_key'
                else:
                    changed = next(part for part in ast.walk(adopted.body[7])
                                   if isinstance(part, ast.AugAssign) and isinstance(part.op, ast.Add))
                    changed.op = ast.Sub()
                changed_dump = ast.dump(changed)
                adopted = RemoveProductRefreshStages().visit(adopted)
                self.assertIn(changed_dump, [ast.dump(part) for part in ast.walk(adopted)])
                self.assertNotEqual(reference, companion_tail(adopted))

    def test_governor_and_data_access_allow_only_reviewed_telemetry(self):
        for file in ('resource_governor.py', 'mezan_profit_engine.py', 'sold_products_report_v2.py'):
            path = ROOT/'backend'/file
            if not path.exists():
                self.fail('Expected protected source is missing: '+file)
            before = subprocess.check_output(['git', 'show', BASE+':backend/'+file], cwd=ROOT)
            current = path.read_bytes().replace(b'\r\n', b'\n')
            if file == 'resource_governor.py':
                # PR1313 telemetry-only follow-up. Do not remove this guard or
                # silently accept policy changes: exact reviewed file, plus
                # live wait/cancellation/release contracts in test_phase1_*.
                self.assertIn(hashlib.sha256(current).hexdigest(), {
                    hashlib.sha256(before.replace(b'\r\n', b'\n')).hexdigest(),
                    'cc94fc8faeb0f811735f22423c7e6e501df1718faec5974904ec1eefe6e5a659',
                })
            elif file == 'sold_products_report_v2.py':
                # The deployed nested-bundle change (113f5e6f) supersedes this
                # file's old transplant baseline. Pin exact approved Production
                # bytes; Ready must not change report policy or data access.
                approved = subprocess.check_output(['git', 'show',
                    '2a7740359451a538be8df373266c4c92ca1a57c8:backend/' + file], cwd=ROOT)
                # The bundle-cost correction unifies this reader with the
                # dashboard and removes its per-order queries. Retain the
                # historical bytes plus only this reviewed reporting change.
                self.assertIn(hashlib.sha256(current).hexdigest(), {
                    hashlib.sha256(approved.replace(b'\r\n', b'\n')).hexdigest(),
                    '41e42703643456a7b8164dcf1b9207cb8bfd53cbb15bac24e8f40dea31949d05',
                    # PR1763: only catalog options projection added for stable identity.
                    '20617f7ddae35f363ad80fb9406377fe28393e38b3bf9f16b8754ebe56953359',
                    # PR1775: explicit report-only option recovery opt-in; no other reader changes.
                    'a05b89134c078eefeac5ca9bc4e0827d9f5c7ec0769bed7674eca64c71327fb5',
                    # PR1795: cost evidence plus reviewed owner-scoped traffic batches (gate audited).
                    '6f41bf4e48896bcea839d16369cbb85bb1be5e33467c702379b2e926bbfe9be0',
                    # PR1797: owner-requested parent summaries; per-item cost authority unchanged.
                    '031d9a792d3a6d6f9d29af4401ea2d3f6d888c7641f53a7cd50418df591a3bd3',
                    # Reviewed received-unit invoice resolver and mixed Salla
                    # provenance; same sales cohort and preserved bundle rules.
                    '9dbb52654bb908c16bddabf03b946d6bea7cafff2a4aa39bc72a43d8e6d08642',
                    # Exact original-service applicability recovery, using
                    # current prices and the same loaded historical authority.
                    'df7866a261074d8ad9f14f8992e010fe4766b14db51c5091f8eb08ac784b4859',
                    # Explicit purchase selections exclude unpurchased catalog extras.
                    'b572e675d60a8206388cab02dd08d236df4a1c337d88c9e97c2b509e417d957a',
                })
            else:
                self.assertEqual(before.replace(b'\r\n', b'\n'), current)

    def test_fixed_budgets(self):
        self.assertEqual((cpu.PARSER_BUDGET_MS, cpu.COST_PROFIT_BUDGET_MS,
                          cpu.ADVERTISING_BUDGET_MS, cpu.PRODUCT_INDEX_BUDGET_MS), (5, 5, 1, 5))

    def test_separate_product_cost_summary_allows_only_guarded_financial_cohort_extension(self):
        before = subprocess.check_output(['git', 'show', BASE+':backend/dashboard_v2_routes.py'], cwd=ROOT, text=True, encoding='utf8')
        after = (ROOT/'backend/dashboard_v2_routes.py').read_text(encoding='utf8')
        def endpoint(text):
            factory = function(text, 'make_dashboard_v2_router')
            return next(n for n in factory.body if getattr(n, 'name', None) == 'product_cost_summary')
        current = endpoint(after)
        expected = ast.parse('month_orders, financial_cohort = split_financial_cohort(month_orders)').body[0]
        additions = [node for node in current.body if ast.dump(node) == ast.dump(expected)]
        self.assertEqual(len(additions), 1)
        index = current.body.index(additions[0])
        # The checked financial split must be applied immediately after the
        # original source read and before either monthly or daily cost builder.
        self.assertEqual(current.body[index - 1].targets[0].id, 'month_orders')
        self.assertEqual(current.body[index + 1].targets[0].id, 'month')
        current.body.remove(additions[0])
        returns = [node for node in current.body if isinstance(node, ast.Return)]
        self.assertEqual(len(returns), 1)
        result = returns[0].value
        keys = [i for i, key in enumerate(result.keys)
                if isinstance(key, ast.Constant) and key.value == 'financial_cohort']
        self.assertEqual(len(keys), 1)
        self.assertEqual(ast.dump(result.values[keys[0]]), ast.dump(ast.Name(id='financial_cohort', ctx=ast.Load())))
        del result.keys[keys[0]], result.values[keys[0]]
        # Every pre-existing statement and returned field remains pinned to
        # the original baseline; no general exception for endpoint edits.
        self.assertEqual(ast.dump(endpoint(before)), ast.dump(current))


class SchedulingContract(unittest.IsolatedAsyncioTestCase):
    async def test_exhausted_budget_yields_and_resets(self):
        budget = cpu.CPUWorkBudget(5)
        budget.cpu = time.thread_time()-1
        seen = []
        asyncio.get_running_loop().call_soon(seen.append, 'interactive')
        await budget.checkpoint()
        self.assertEqual(seen, ['interactive'])
        self.assertLess(time.thread_time()-budget.cpu, .005)

    async def test_unexhausted_budget_does_not_yield(self):
        budget = cpu.CPUWorkBudget(5)
        budget.cpu = time.thread_time()+100
        seen = []
        asyncio.get_running_loop().call_soon(seen.append, 'interactive')
        await budget.checkpoint()
        self.assertEqual(seen, [])

    async def test_cancellation_does_not_complete_partial_work(self):
        budget = cpu.CPUWorkBudget(5)
        budget.cpu = time.thread_time()-1
        completed, errors = [], []
        loop = asyncio.get_running_loop()
        original = loop.get_exception_handler()
        loop.set_exception_handler(lambda loop, context: errors.append(context))
        async def work():
            await budget.checkpoint()
            completed.append(True)
        try:
            task = asyncio.create_task(work())
            await asyncio.sleep(0)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            await asyncio.sleep(0)
            self.assertEqual(completed, [])
            self.assertEqual(errors, [])
        finally:
            loop.set_exception_handler(original)

    async def test_budget_state_is_request_local(self):
        a, b = cpu.CPUWorkBudget(5), cpu.CPUWorkBudget(5)
        unchanged = b.cpu
        a.cpu = time.thread_time()-1
        await a.checkpoint()
        self.assertEqual(b.cpu, unchanged)


if __name__ == '__main__':
    unittest.main()
