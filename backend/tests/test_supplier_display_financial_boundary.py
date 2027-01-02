"""Pin the reviewed financial path, including Build44 recovery metadata.

Build44 adds attempt/fence checks and commit identity to close_session, and
excludes those transport fields from the historic native financial payload hash.
Close now checks earlier invoices for the same piece and charge component
before posting. The transactional duplicate tests cover this pinned change.
The remaining posting/integrity/display functions stay pinned independently.
Base e9316b0 extracted the prior 8c9ef8cd transaction retry loop.
Pin both files including the shared admission and unknown-commit checks.
"""
import ast, hashlib
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2]
FUNCTION_HASHES = {'_supplier_invoice_display_line_key': '64779fc542f11dd3c351df68c6efc5f57db88ea4c948f3e937dafe28a27aa9b1', 'group_supplier_invoice_lines_for_display': 'edeb2b45b1439694e7d840ad78cb8b21bd7b823a698088c375a8fa1825111885', 'build_supplier_receiving_invoice': '2311cdfef0a58d26d3247358ff98bda214b736be1eff6d2a1444eed1836c79ac', 'supplier_service_completion_update': '3326f9585d0e6dc18e171d74f78d8ef076421fcac4050680e06ff45f8d555b80', 'close_session': '5fc8017493eb15659c144bb2196a1accebce030fe894555f5e7a11d9df3f4137'}
# Selected customer prices change the invoice builder's delta target only.
# Pin the full receiving path as well as the original close and posting guards.
FUNCTION_HASHES.update({
    "_invoice_group_key": "9b99dd5e1adb8a060effbd8f5c10f4b5e26cfa4465e94166ab40ca8002f2c102",
    "_supplier_product_reference_price": "5d6eaf85b198ac9c3cb5ccf9a30a37eea92d13be236d94dfa0aebdfec64b66d0",
    "_choice_price_change": "5da4823cca1208c365fea5588e35663e2fc401e8f97fab5abd1e94014d7178ab",
    "apply_supplier_invoice_price_changes": "c16171bdb2e295ea5b0c0e9f89a35a764af96cd3c05327bf46f2628befc5e3ca",
})
FILE_HASHES = {'backend/supplier_native_invoice_v2.py': '7e1bb858ff05204343b73eea742097233006a80d43acc26976a507c51e37aff5', 'backend/supplier_invoice_integrity.py': 'b260f64f2d498c90f0f054303032aef931e9b70a49b22fb8b2f27b5fd306e91e', 'backend/supplier_receiving_read_scope.py': 'e9480d68245aea3fb5a5dff5d053e4c16771968a0a8ad8d6d5c412a2b4ace8a4', 'backend/accounting_atomic.py': '899459a6553e2bc26547b8de8c1009197f37f8bb50f15714b03f7c47d741c389', 'backend/mongo_transaction_retry.py': '9b43ffb300a72094a351e3ca8fca8b81243efce3a2a4586672d17bd72ba3a50a'}

def test_approved_close_posting_and_service_linkage_are_unchanged():
    source=(ROOT/"backend/supplier_receiving_routes.py").read_text(encoding="utf-8")
    tree=ast.parse(source)
    actual = {}
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) or node.name not in FUNCTION_HASHES:
            continue
        segment = ast.get_source_segment(source, node)
        if node.name == "close_session":
            # PR #1320 only moves repeated index DDL behind the router's
            # successful-once gate. Retain the ORIGINAL financial source hash:
            # no other authorization, transaction, posting or linkage change is
            # normalized. Dedicated index tests exercise failure/retry/concurrency.
            current = "        await ensure_indexes_once()"
            original = "        await ensure_supplier_receiving_indexes(db)"
            assert segment.count(current) == 1
            assert original not in segment
            segment = segment.replace(current, original, 1)
            # Pending-scan recovery corrects only the lock-expiry precondition.
            # Assert that exact block before normalizing it to the reviewed
            # source; retain the original hash for every financial operation.
            # Scan-lock and approval tests exercise active, expired, malformed,
            # and missing dates, plus recovery/close/replay with 19 pieces.
            current_lock_check = '''            lock_expires_at = fresh_session.get("scan_lock_expires_at")
            # Motor's default codec returns Mongo UTC dates without tzinfo.
            # Normalize the instant; an unproven lock must still block close.
            if isinstance(lock_expires_at, datetime) and lock_expires_at.tzinfo is None:
                lock_expires_at = lock_expires_at.replace(tzinfo=timezone.utc)
            if (
                fresh_session.get("scan_lock_token")
                and (not isinstance(lock_expires_at, datetime) or lock_expires_at > now)
            ):'''
            original_lock_check = '''            if (
                fresh_session.get("scan_lock_token")
                and fresh_session.get("scan_lock_expires_at")
                and fresh_session["scan_lock_expires_at"] > now
            ):'''
            assert segment.count(current_lock_check) == 1
            assert original_lock_check not in segment
            segment = segment.replace(current_lock_check, original_lock_check, 1)
            # Supplier bundles attach physical receipt proofs inside the SAME
            # transaction, strictly after the persisted native invoice is
            # verified. Pin that exact extension and preserve the original
            # financial core hash; no posting, amount, rollback or identity
            # check is normalized. Real route tests cover partial receipt,
            # concurrent close/replay, rollback and complete Ready at qty2.
            bridge_hook = '''                if any(piece.get("bundle_supplier_reference") is not None for piece in current_pieces):
                    from bundle_supplier_pieces import finalize_supplier_leaf_receipts
                    await finalize_supplier_leaf_receipts(db, merchant_id, current_pieces, session=mongo_session)
'''
            verified_invoice = '''            if not is_experiment:
                invoice = await verify_persisted_supplier_invoice(
                    db, user_id=merchant_id, invoice_id=invoice_id, session_id=session_id,
                    supplier_id=fresh_session["supplier_id"], expected_total=draft["total_halalas"],
                    actor_id=context["actor_id"], mongo_session=mongo_session,
                )
'''
            # #2232 explicitly authorizes a prospective operational-only
            # projection after invoice and physical bundle integrity checks,
            # inside the very same finalize transaction. Pin its exact call
            # and position; the pre-existing financial core hash stays intact.
            # The real close endpoint tests exercise success, repeat close,
            # missing evidence and a failure after the operational state CAS.
            direct_hook = '''                # New invoices only. Reopening an already closed session never
                # invokes this hook, and native accounting mode is not duplicated.
                if not native_mode:
                    from operational_new_supplier_posting import post_new_invoice, MARKER
                    operational_posting = await post_new_invoice(
                        db, owner=merchant_id, invoice=invoice, pieces=current_pieces,
                        session=mongo_session,
                    )
                    if operational_posting is not None:
                        invoice[MARKER] = operational_posting
'''
            assert segment.count(bridge_hook) == 1
            assert segment.count(direct_hook) == 1
            assert segment.count(verified_invoice + bridge_hook + direct_hook + "            return {") == 1
            segment = segment.replace(direct_hook, "", 1)
            segment = segment.replace(bridge_hook, "", 1)
            # P0 diagnostics add only two safe logging calls on the pre-existing
            # exception paths. Preserve the original rollback and response.
            diagnostic = '''        except HTTPException as exc:
            _log_supplier_close_failure(exc, session_id, session.get("supplier_id"))
            raise
        except Exception as exc:
            _log_supplier_close_failure(exc, session_id, session.get("supplier_id"))
            raise HTTPException(
                status_code=503,
                detail={
                    "code": "supplier_receiving_accounting_transaction_failed",'''
            prior = '''        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(
                status_code=503,
                detail={
                    "code": "supplier_receiving_accounting_transaction_failed",'''
            assert segment.count(diagnostic) == 1
            segment = segment.replace(diagnostic, prior, 1)
        actual[node.name] = hashlib.sha256(segment.encode()).hexdigest()
    assert actual==FUNCTION_HASHES
    for path,expected in FILE_HASHES.items():
        assert hashlib.sha256((ROOT/path).read_text(encoding="utf-8").encode()).hexdigest()==expected,path


def test_customer_price_boundary(monkeypatch):
    # The financial workflow selects this module explicitly.
    monkeypatch.syspath_prepend(str(ROOT / "backend" / "tests"))
    import test_customer_choice_price as checks
    checks.test_customer_choice_base_and_extras()
    checks.test_reference_matches_customer_value_without_base()
    checks.test_choice_invoice_keeps_base_and_requires_permission()
    checks.test_choice_receipt_only_updates_matched_binding()
