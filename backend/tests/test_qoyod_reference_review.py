"""Synthetic cases only. No provider or production database calls."""
import unittest
import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from integrations.qoyod_manual import reference_review as review


def prelookup_case():
    now = datetime.now(timezone.utc)
    lock = dict(user_id="main", order_number="123", lock_id="old-lock", status="in_progress",
                actor="auto-plan-b:qoyod-auto-example", started_at=now - timedelta(seconds=10),
                reference_phase=dict(lock_id="old-lock", stage="lookup", at=now - timedelta(seconds=5)))
    hold = dict(_id="main:123", user_id="main", order_number="123", status="open",
                code="automatic_run_interrupted", run_id="qoyod-auto-example", attempt_count=1,
                last_seen_at=now, detail={"provider_outcome_unconfirmed": True})
    audit = dict(actor="auto-plan-b", status="interrupted", run_id=hold["run_id"],
                 started_at=now - timedelta(seconds=20), finished_at=now,
                 order_numbers=["123"], results=[dict(order_number="123", outcome="manual_review",
                     code="automatic_run_interrupted", detail={"provider_outcome_unconfirmed": True})])
    return hold, lock, audit


class TestReferenceReview(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        now = datetime.now(timezone.utc)
        error = dict(code="qoyod_http_error", detail=dict(endpoint="GET /invoices", status_code=404))
        self.hold = dict(**error, _id="main:123", user_id="main", order_number="123",
                         run_id="qoyod-auto-test", last_seen_at=now, status="open")
        self.lock = dict(lock_id="l", actor="auto-plan-b:qoyod-auto-test", status="failed",
                         last_error=error, finished_at=now, user_id="main", order_number="123")
        self.payment = dict(ok=True, read_only=True, order_number="123", outcome="ready",
                            total_amount="11.25", payment_method="mada", paid_amount="11.25",
                            remaining_amount=0, currency="SAR")

    def test_paired_evidence(self):
        proof = review.evidence(self.hold, self.lock, "123")
        self.assertEqual(proof["lock_id"], "l")
        self.assertEqual(review.same_hold(proof)["last_seen_at"], self.hold["last_seen_at"])

    def test_ambiguous_and_previously_attempted_are_blocked(self):
        for patch in [dict(status="resolved"), dict(code="automatic_run_interrupted"),
                      dict(code="manual_job_outcome_unknown"), dict(manual_retry_attempt_count=1),
                      dict(last_manual_retry_error={"code": "unknown"}), dict(user_id="other"),
                      dict(run_id="qoyod-auto-other"), dict(order_number="124")]:
            with self.subTest(patch=patch), self.assertRaises(review.ReviewRequired):
                review.evidence({**self.hold, **patch}, self.lock, "123")

    def test_partial_and_active_locks_block(self):
        for patch in [dict(status="in_progress"), dict(status="partial_payment_failed"),
                      dict(status="succeeded"), dict(manual_qoyod_invoice_id=42),
                      dict(manual_qoyod_payment_id=7), dict(lock_id=None), dict(last_error={})]:
            with self.subTest(patch=patch), self.assertRaises(review.ReviewRequired):
                review.evidence(self.hold, {**self.lock, **patch}, "123")

    def test_get_only(self):
        for endpoint, status in [("GET /products", 404), ("POST /invoices", 404),
                                 ("GET /invoices", "404"), ("GET /invoices", 500)]:
            with self.subTest(endpoint=endpoint, status=status), self.assertRaises(review.ReviewRequired):
                review.evidence(dict(self.hold, detail=dict(endpoint=endpoint, status_code=status)),
                                self.lock, "123")

    def test_amount_and_identity(self):
        self.assertEqual(review.validate_payment(self.payment, "123"), "11.25")
        for patch in [dict(total_amount=x) for x in (0, -1, "NaN", None, "Infinity")] + [
                dict(outcome="review"), dict(order_number="321"), dict(read_only=False),
                dict(code="qoyod_preflight_deferred_to_sender_projection")]:
            with self.subTest(patch=patch), self.assertRaises(review.ReviewRequired):
                review.validate_payment(dict(self.payment, **patch), "123")

    async def test_no_cycle_evidence(self):
        db = SimpleNamespace(qoyod_auto_cycles=SimpleNamespace(find_one=AsyncMock(return_value=None)))
        with self.assertRaises(review.ReviewRequired):
            await review.inspect_failure(db, "123")

    async def test_changed_hold_prevents_write(self):
        db = SimpleNamespace(qoyod_auto_cycles=SimpleNamespace(find_one=AsyncMock(return_value={"_id": "main"})),
                             qoyod_manual_auto_quarantines=SimpleNamespace(find_one=AsyncMock(return_value=None)))
        with self.assertRaises(review.ReviewRequired):
            await review.check_hold(db, review.evidence(self.hold, self.lock, "123"))

    async def run_recovery(self, *, payment_id=19, saved_payment="19", previous=None,
                           method="mada", refresh=True, matched=1, current=None, snapshot=None,
                           proof=None):
        proof = proof or review.evidence(self.hold, self.lock, "123")
        self.sender = AsyncMock(return_value=dict(ok=True, order_number="123",
                                                 invoice_id=18, payment_id=payment_id))
        self.update = AsyncMock(return_value=SimpleNamespace(matched_count=matched))
        lock = dict(manual_qoyod_invoice_id="18", manual_qoyod_payment_id=saved_payment)
        db = SimpleNamespace(
            qoyod_manual_send_locks=SimpleNamespace(find_one=AsyncMock(return_value=lock)),
            qoyod_manual_auto_quarantines=SimpleNamespace(update_one=self.update))
        row = dict(order_number="123", orders_user_id="owner", reference_failure=proof)
        class Refused(Exception):
            pass

        def scope(enabled, projected, resolved):
            if not enabled or projected != "mada" or resolved != "mada":
                raise Refused()

        prefix = review.__package__ + "."
        preview = dict(ok=True, diagnosis_status="pass", order_number="123", salla_total="11.25")
        second = dict(self.payment, payment_method=method, qoyod_preflight=preview)
        second.update(current or {})
        self.read = AsyncMock(side_effect=[dict(self.payment, payment_method=method), second])
        self.snapshot = dict(items=[{"sku": "A"}], total_amount="11.25",
                             payment_method="mada", currency="SAR")
        self.snapshot.update(snapshot or {})
        self.refresh = AsyncMock(return_value=(refresh, {"after": {
            "user_id": "owner", "order_number": "123"}}))
        modules = {
            prefix + "diagnose": SimpleNamespace(diagnose_totals=AsyncMock()),
            prefix + "send": SimpleNamespace(
                manual_send_one=self.sender, ManualSendRefused=Refused, _check_prepaid_scope=scope,
                _find_unified_salla_accounting_canon=AsyncMock(return_value=self.snapshot)),
            prefix + "auto_send": SimpleNamespace(
                _refresh_and_verify_salla_status=self.refresh),
            prefix + "payment_recheck": SimpleNamespace(
                recheck_payment_read_only=self.read),
        }
        with patch.dict("sys.modules", modules), patch.object(
                review, "inspect_failure", AsyncMock(side_effect=[proof, previous or proof])):
            try:
                return await review.recover(db, row, "reviewer")
            except Refused as exc:
                raise review.ReviewRequired() from exc

    async def test_success_only_after_matched_receipt(self):
        result = await self.run_recovery()
        self.assertEqual(result["payment_id"], 19)
        self.sender.assert_awaited_once()
        args = self.sender.await_args.kwargs
        self.assertIs(args["prepaid_only"], True)
        self.assertEqual(args["expected_failed_lock"], "l")
        self.assertEqual(args["recovery_expected_total"], "11.25")
        self.update.assert_awaited_once()
        self.assertEqual(self.update.await_args.args[0]["status"], "open")
        self.assertEqual(self.update.await_args.args[1]["$set"]["status"], "resolved")

    async def test_prelookup_recovery_uses_only_exact_transfer_option(self):
        hold, lock, _ = prelookup_case()
        proof = review.interruption_evidence(hold, lock, "123")
        await self.run_recovery(proof=proof)
        kwargs = self.sender.await_args.kwargs
        self.assertEqual(kwargs["expected_prelookup_lock"], proof["prelookup_lock"])
        self.assertNotIn("expected_failed_lock", kwargs)
        self.assertNotIn("require_new_lock", kwargs)
        self.assertTrue(kwargs["prepaid_only"])
        self.assertEqual(kwargs["reviewed_salla_snapshot"], {**self.snapshot, "metadata": {}})

    async def test_changed_or_unpaid_never_sent(self):
        for options in (dict(previous={"lock_id": "new"}), dict(refresh=False),
                        dict(method="cod"), dict(method="unknown")):
            with self.subTest(options=options), self.assertRaises(review.ReviewRequired):
                await self.run_recovery(**options)
            self.sender.assert_not_awaited()
            self.update.assert_not_awaited()

    async def test_missing_or_different_receipt_keeps_hold(self):
        for options in (dict(payment_id=None), dict(saved_payment="21")):
            with self.subTest(options=options), self.assertRaises(review.ReviewRequired):
                await self.run_recovery(**options)
            self.update.assert_not_awaited()

    async def test_exact_snapshot_reaches_sender_after_refresh(self):
        await self.run_recovery()
        self.assertEqual(self.read.await_count, 2)
        self.assertNotIn("qoyod_user_id", self.read.await_args_list[0].kwargs)
        flags = self.read.await_args.kwargs["preflight_fn"].keywords
        self.assertTrue(flags["allow_verified_salla_recovery"])
        self.assertTrue(flags["reviewed_prepaid"])
        self.assertEqual(self.sender.await_args.kwargs["reviewed_salla_snapshot"], review.stable_snapshot(self.snapshot))

    async def test_changed_or_unconfirmed_live_data_never_posted(self):
        for key, cases in (
            ("current", [dict(paid_amount="11.26"), dict(remaining_amount=1),
                         dict(payment_method="cod"), dict(outcome="review"),
                         dict(qoyod_preflight={}), dict(currency="KWD"),
                         dict(qoyod_preflight=dict(ok=True, diagnosis_status="blocked",
                                                  order_number="123", salla_total="11.25"))]),
            ("snapshot", [dict(items=[]), dict(currency="KWD"), dict(total_amount="11"),
                          dict(payment_method="cod")]),
        ):
            for case in cases:
                with self.subTest(case=case), self.assertRaises(review.ReviewRequired):
                    await self.run_recovery(**{key: case})
                self.sender.assert_not_awaited()
                self.update.assert_not_awaited()

    async def test_unsettled_excluded_before_refresh(self):
        for paid in (None, "NaN", "Infinity", "10", "12"):
            with patch.dict(self.payment, paid_amount=paid), self.assertRaises(review.ReviewRequired):
                await self.run_recovery()
            self.refresh.assert_not_awaited()
            self.sender.assert_not_awaited()

    def test_only_normalizer_timestamp_is_volatile(self):
        first = dict(items=[{"sku": "A"}], metadata=dict(received_at="old", salla_id=1))
        second = dict(first, metadata=dict(received_at="now", salla_id=1))
        self.assertEqual(review.stable_snapshot(first), review.stable_snapshot(second))
        for changed in (dict(items=[]), dict(metadata=dict(salla_id=2)), dict(total_amount=11)):
            self.assertNotEqual(review.stable_snapshot(first), review.stable_snapshot({**second, **changed}))
        self.assertTrue(review.same_method("bank", "bank_transfer"))
        self.assertFalse(review.same_method("bank", "cod"))

    async def test_new_phase_requires_same_active_lock(self):
        update = AsyncMock(return_value=SimpleNamespace(matched_count=1))
        db = SimpleNamespace(qoyod_manual_send_locks=SimpleNamespace(update_one=update))
        await review.mark_reference_phase(db, "main", "123", "actor", "lock", before_lookup=True)
        self.assertEqual(update.await_args.args[1]["$set"]["reference_phase"]["stage"], "lookup")
        update.return_value.matched_count = 0
        with self.assertRaises(review.ReviewRequired):
            await review.mark_reference_phase(db, "main", "123", "actor", "lock", before_lookup=False)
        selector, change = update.await_args.args
        self.assertEqual(selector["reference_phase.lock_id"], "lock")
        self.assertEqual(selector["reference_phase.stage"], "lookup")
        self.assertEqual(selector["status"], "in_progress")
        self.assertEqual(change["$set"]["reference_phase"]["stage"], "write_possible")

    async def test_resolution_race_is_not_success(self):
        with self.assertRaises(review.ReviewRequired):
            await self.run_recovery(matched=0)
        self.sender.assert_awaited_once()

    async def test_snapshot_is_owner_bound_complete_recent_and_exact(self):
        saved = dict(generation="g", invoice_presence=dict(
            complete=True, orders_user_id="owner", expires_at="2099-01-01T00:00:00Z"),
            unsent_meta=dict(from_date="2026-07-01", duplicate_qoyod_reference_count=0,
                             scan_truncated=False, truncated=False,
                             invoice_presence={"order_numbers": ["123"]}))
        selection = AsyncMock(return_value={"_id": "chunk"})
        db = SimpleNamespace(qoyod_full_scans=SimpleNamespace(
            find_one=AsyncMock(return_value={"last_success": saved})),
            qoyod_scan_views=SimpleNamespace(find_one=selection))
        self.assertEqual(await review.reviewed_generation(db, "owner", "123"), "g")
        query = selection.await_args.args[0]["rows"]["$elemMatch"]
        self.assertNotIn("cod", query["payment_method"]["$in"])
        self.assertEqual(query["provider_failure.endpoint"], "GET /invoices")
        for owner, number in (("other", "123"), ("owner", "999")):
            with self.assertRaises(review.ReviewRequired):
                await review.reviewed_generation(db, owner, number)
        for change in ({"complete": False}, {"expires_at": "2001-01-01T00:00:00Z"},
                       {"expires_at": None}, {"expires_at": "2099-01-01"}):
            with patch.dict(saved["invoice_presence"], change), self.assertRaises(review.ReviewRequired):
                await review.reviewed_generation(db, "owner", "123")
        selection.return_value = None
        with self.assertRaises(review.ReviewRequired):
            await review.reviewed_generation(db, "owner", "123")

    async def test_recent_completed_selection_survives_absence_expiry_and_failed_refresh(self):
        import mongomock

        saved = dict(generation="reviewed-generation", orders_user_id="owner", invoice_presence=dict(
            complete=True, orders_user_id="owner",
            expires_at=(datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()),
            unsent_meta=dict(from_date="2026-07-01", duplicate_qoyod_reference_count=0,
                             scan_truncated=False, truncated=False,
                             invoice_presence={"order_numbers": ["123"]}))
        collection = mongomock.MongoClient().db.qoyod_full_scans
        collection.insert_one(dict(_id="main", status="succeeded", last_success=saved))
        db = SimpleNamespace(
            qoyod_full_scans=SimpleNamespace(find_one=AsyncMock(side_effect=collection.find_one)),
            qoyod_scan_views=SimpleNamespace(find_one=AsyncMock(return_value={"_id": "chunk"})))

        # This selects a review job; live Salla/payment/reference checks still
        # decide whether its sender may create any accounting document.
        for status in ("succeeded", "failed", "running"):
            collection.update_one({"_id": "main"}, {"$set": {"status": status}})
            self.assertEqual(await review.reviewed_generation(db, "owner", "123"), "reviewed-generation")
        collection.update_one({"_id": "main"}, {"$set": {
            "last_success.invoice_presence.expires_at":
                (datetime.now(timezone.utc) - timedelta(hours=25)).isoformat()}})
        with self.assertRaises(review.ReviewRequired):
            await review.reviewed_generation(db, "owner", "123")


class QueueGateTest(unittest.IsolatedAsyncioTestCase):
    async def test_retained_review_generation_runs_after_display_refresh_failure(self):
        import mongomock
        from integrations.qoyod_manual import send_jobs as jobs

        collection = mongomock.MongoClient().db.qoyod_full_scans
        collection.insert_one(dict(_id="main", status="failed", last_success=dict(
            orders_user_id="owner", generation="reviewed-generation")))
        db = SimpleNamespace(qoyod_full_scans=SimpleNamespace(
            find_one=AsyncMock(side_effect=collection.find_one)))
        row = dict(actor_id="owner", orders_user_id="owner", order_number="123",
                   generation="job-generation", operation="review_reference",
                   review_generation="reviewed-generation")
        expected = dict(ok=True, order_number="123")
        with patch.object(jobs, "require_qoyod_security_owner", AsyncMock()), patch.object(
                review, "recover", AsyncMock(return_value=expected)) as recover:
            self.assertIs(await jobs.execute_send(db, row), expected)
            recover.assert_awaited_once_with(db, row, "manual-job:owner:job-generation")
            for changed in (dict(orders_user_id="other"), dict(review_generation="unreviewed")):
                with self.assertRaises(jobs.ManualSendRefused):
                    await jobs.execute_send(db, {**row, **changed})
            recover.assert_awaited_once()

    async def test_busy_auto_cycle_does_not_consume_reference(self):
        from integrations.qoyod_manual.send_jobs import _run_with_runner
        claim = AsyncMock(return_value=None)
        db = SimpleNamespace(
            qoyod_manual_send_jobs=SimpleNamespace(find_one_and_update=claim),
            qoyod_auto_cycles=SimpleNamespace(find_one=AsyncMock(return_value=None)))
        self.assertFalse(await _run_with_runner(db, "test"))
        claim.assert_awaited_once()
        self.assertEqual(claim.await_args.args[0], {"status": "queued"})


class InterruptedTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        now = datetime.now(timezone.utc)
        self.hold = dict(_id="main:123", status="open", code="automatic_run_interrupted",
                         user_id="main", order_number="123", attempt_count=1,
                         last_seen_at=now, run_id="qoyod-auto-example",
                         detail={"provider_outcome_unconfirmed": True})
        self.lock = dict(user_id="main", order_number="123", lock_id="x", status="failed",
                         actor="auto-plan-b:qoyod-auto-example", finished_at=now,
                         last_error=dict(code="qoyod_http_error",
                             message="تعذر التأكد من مرجع الفاتورة في قيود (0)",
                             detail=dict(endpoint="GET /invoices", status_code=0)))

    def test_closed_audit_can_review_fenced_prelookup(self):
        now = datetime.now(timezone.utc)
        started = now - timedelta(seconds=10)
        phase = dict(lock_id="x", stage="lookup", at=now - timedelta(seconds=5))
        lock = dict(user_id="main", order_number="123", lock_id="x", status="in_progress",
                    actor="auto-plan-b:qoyod-auto-example", started_at=started,
                    reference_phase=phase)
        audit = dict(actor="auto-plan-b", status="interrupted", run_id=self.hold["run_id"],
                     started_at=started - timedelta(seconds=1), finished_at=now,
                     order_numbers=["123"], results=[dict(
                         order_number="123", outcome="manual_review",
                         code="automatic_run_interrupted",
                         detail={"provider_outcome_unconfirmed": True})])

        # A closed run and a durable pre-write fence permit selection only.
        # Fresh payment/accounting/provider checks and an atomic new lock are
        # still required before any new financial write.
        self.assertIsNone(review.interruption_blocker(self.hold, lock, "123", audit, False))
        proof = review.interruption_evidence(self.hold, lock, "123")
        self.assertEqual(proof["prelookup_lock"], dict(
            lock_id="x", actor=lock["actor"], started_at=started, reference_phase=phase))

    def test_preview_reasons_cannot_release_a_hold(self):
        audit = dict(actor="auto-plan-b", status="interrupted", run_id=self.hold["run_id"],
                     finished_at=datetime.now(timezone.utc), order_numbers=["123"],
                     results=[dict(order_number="123", outcome="manual_review",
                                   code="automatic_run_interrupted",
                                   detail={"provider_outcome_unconfirmed": True})])
        def reason(lock, run=audit, job=False):
            return review.interruption_blocker(self.hold, lock, "123", run, job)
        self.assertIsNone(reason(self.lock))
        self.assertEqual(reason(self.lock, job=True), "prior_job")
        self.assertEqual(reason(None), "missing_start_evidence")
        self.assertEqual(reason(dict(self.lock, status="in_progress")), "open_lock")
        self.assertEqual(reason(dict(self.lock, actor="other")), "lock_evidence")
        self.assertEqual(reason(self.lock, None), "run_evidence")
        self.assertEqual(reason(self.lock, dict(audit, active_order_number="123")), "run_evidence")
        with patch.dict(self.hold, attempt_count=2):
            self.assertEqual(reason(self.lock), "lock_evidence")

    def test_only_read_failure_is_admissible(self):
        proof = review.interruption_evidence(self.hold, self.lock, "123")
        self.assertEqual(proof["lock_id"], "x")
        self.assertEqual(review.same_hold(proof)["code"], "automatic_run_interrupted")
        for change in [dict(status="in_progress"), dict(status="succeeded"),
                       dict(manual_qoyod_payment_id="1"), dict(qoyod_invoice_id="7"),
                       dict(actor="other"), dict(last_error={})]:
            with self.assertRaises(review.ReviewRequired):
                review.interruption_evidence(self.hold, {**self.lock, **change}, "123")
        for field in ("last_manual_retry_at", "manual_retry_attempt_count", "resolved_at"):
            with self.assertRaises(review.ReviewRequired):
                review.interruption_evidence({**self.hold, field: 1}, self.lock, "123")
        self.lock["last_error"]["detail"]["endpoint"] = "POST /invoices"
        with self.assertRaises(review.ReviewRequired):
            review.interruption_evidence(self.hold, self.lock, "123")

    def test_no_lock_is_not_proof(self):
        with self.assertRaises(review.ReviewRequired):
            review.interruption_evidence(self.hold, None, "123")
        self.hold["detail"]["provider_outcome_unconfirmed"] = False
        proof = review.interruption_evidence(self.hold, None, "123")
        self.assertIsNone(proof["lock_id"])
        with self.assertRaises(review.ReviewRequired):
            review.interruption_evidence(self.hold, self.lock, "123")
        result = dict(order_number="123", outcome="manual_review",
                      code=self.hold["code"], detail=self.hold["detail"])
        audit = dict(status="interrupted", finished_at=self.hold["last_seen_at"],
                     actor="auto-plan-b", run_id=self.hold["run_id"],
                     order_numbers=["123"], results=[result])
        self.assertTrue(review.confirmed_run(audit, proof, "123"))
        for change in [dict(status="in_progress"), dict(results=[]), dict(results=[result, result]),
                       dict(results=[dict(result, invoice_id="1")]), dict(active_order_number="123")]:
            self.assertFalse(review.confirmed_run({**audit, **change}, proof, "123"))

    async def test_new_lock_race_never_resets_other_attempt(self):
        from integrations.qoyod_manual.send import _acquire_lock, ManualSendRefused
        coll = AsyncMock()
        coll.find_one.return_value = self.lock
        with self.assertRaises(ManualSendRefused):
            await _acquire_lock(SimpleNamespace(qoyod_manual_send_locks=coll),
                                user_id="main", order_number="123", actor="x", require_new_lock=True)
        coll.update_one.assert_not_awaited()
        coll.insert_one.assert_not_awaited()


class PrelookupRecoveryTest(unittest.IsolatedAsyncioTestCase):
    async def test_paused_old_sender_cannot_write_after_transfer(self):
        import mongomock_motor
        await paused_sender_transfer(mongomock_motor.AsyncMongoMockClient(tz_aware=True).prelookup)

    def test_missing_or_changed_fence_never_authorizes_takeover(self):
        hold, lock, audit = prelookup_case()
        changes = [dict(status="failed"), dict(actor="manual-ui"), dict(lock_id="other"),
                   dict(user_id="other"), dict(order_number="124"), dict(last_error={"code": "unknown"}),
                   dict(reference_phase=None), dict(started_at=None),
                   dict(started_at=hold["last_seen_at"] + timedelta(seconds=1))]
        for key in review.PRELOOKUP_ID_FIELDS:
            changes.append({key: "42"})
        for phase in [dict(lock_id="other", stage="lookup", at=lock["reference_phase"]["at"]),
                      dict(lock_id="old-lock", stage="write_possible", at=lock["reference_phase"]["at"]),
                      dict(lock_id="old-lock", stage="lookup", at="2026-12-30"),
                      dict(lock_id="old-lock", stage="lookup", at=hold["last_seen_at"] + timedelta(seconds=1))]:
            changes.append(dict(reference_phase=phase))
        for change in changes:
            with self.subTest(change=change), self.assertRaises(review.ReviewRequired):
                review.interruption_evidence(hold, {**lock, **change}, "123")
        self.assertEqual(review.interruption_blocker(hold, lock, "123", audit, True), "prior_job")

    def test_matching_closed_run_and_time_order_are_required(self):
        hold, lock, audit = prelookup_case()
        proof = review.interruption_evidence(hold, lock, "123")
        self.assertTrue(review.confirmed_run(audit, proof, "123"))
        result = audit["results"][0]
        for change in [dict(status="running"), dict(active_order_number="123"), dict(started_at=None),
                       dict(started_at=hold["last_seen_at"]),
                       dict(finished_at=lock["started_at"]), dict(results=[result, result]),
                       dict(results=[dict(result, payment_id="1")]), dict(run_id="other")]:
            with self.subTest(change=change):
                self.assertFalse(review.confirmed_run({**audit, **change}, proof, "123"))
        # Mongo's naive UTC representation is comparable without rewriting CAS values.
        lock["started_at"] = lock["started_at"].replace(tzinfo=None)
        lock["reference_phase"]["at"] = lock["reference_phase"]["at"].replace(tzinfo=None)
        proof = review.interruption_evidence(hold, lock, "123")
        self.assertTrue(review.confirmed_run(audit, proof, "123"))
        self.assertIsNone(proof["prelookup_lock"]["started_at"].tzinfo)

    async def test_recent_lookup_transfer_fences_old_worker_and_finalizer(self):
        import mongomock_motor
        from integrations.qoyod_manual.send import _acquire_lock, _finalize_lock, ManualSendRefused
        db = mongomock_motor.AsyncMongoMockClient(tz_aware=True).prelookup
        hold, lock, _ = prelookup_case()
        await db.qoyod_manual_send_locks.insert_one(deepcopy(lock))
        saved = await db.qoyod_manual_send_locks.find_one({"order_number": "123"})
        previous = review.prelookup_lock_snapshot(saved, "main", "123")
        new_id = await _acquire_lock(db, user_id="main", order_number="123", actor="reviewer",
                                     expected_prelookup_lock=previous)
        self.assertNotEqual(new_id, lock["lock_id"])
        await _finalize_lock(db, user_id="main", order_number="123", lock_id=lock["lock_id"],
                             status="failed", error={"code": "late_old_worker"})
        with self.assertRaises(review.ReviewRequired):
            await review.mark_reference_phase(db, "main", "123", lock["actor"], lock["lock_id"],
                                               before_lookup=False)
        with self.assertRaises(ManualSendRefused):
            await _acquire_lock(db, user_id="main", order_number="123", actor="second-reviewer",
                                expected_prelookup_lock=previous)
        current = await db.qoyod_manual_send_locks.find_one({"order_number": "123"})
        self.assertEqual((current["lock_id"], current["actor"], current["status"]),
                         (new_id, "reviewer", "in_progress"))
        self.assertNotIn("reference_phase", current)
        self.assertIsNone(current["last_error"])

    async def test_stale_review_refuses_without_generic_lock_fallback(self):
        from integrations.qoyod_manual.send import _acquire_lock, ManualSendRefused
        _, lock, _ = prelookup_case()
        previous = review.prelookup_lock_snapshot(lock, "main", "123")
        for changed in [dict(actor="other"), dict(started_at=lock["started_at"] - timedelta(hours=1)),
                        dict(reference_phase={**lock["reference_phase"], "stage": "write_possible"}),
                        dict(manual_qoyod_invoice_id="12")]:
            coll = AsyncMock()
            coll.find_one.return_value = {**lock, **changed}
            with self.subTest(changed=changed), self.assertRaises(ManualSendRefused):
                await _acquire_lock(SimpleNamespace(qoyod_manual_send_locks=coll), user_id="main",
                                    order_number="123", actor="reviewer", expected_prelookup_lock=previous)
            coll.update_one.assert_not_awaited()
            coll.insert_one.assert_not_awaited()
        coll = AsyncMock()
        coll.find_one.return_value = lock
        coll.update_one.return_value = SimpleNamespace(matched_count=0)
        with self.assertRaises(ManualSendRefused):
            await _acquire_lock(SimpleNamespace(qoyod_manual_send_locks=coll), user_id="main",
                                order_number="123", actor="reviewer", expected_prelookup_lock=previous)
        self.assertEqual(coll.update_one.await_count, 1)
        coll.insert_one.assert_not_awaited()

    async def test_leaf_rejects_missing_review_authority_before_reading_db(self):
        from integrations.qoyod_manual.send import manual_send_one, ManualSendRefused
        options = dict(prepaid_only=True, recovery_expected_total="100", reviewed_salla_snapshot={},
                       expected_prelookup_lock={"lock_id": "old"})
        for change in [dict(prepaid_only=False), dict(recovery_expected_total=None),
                       dict(reviewed_salla_snapshot=None), dict(expected_failed_lock="old"),
                       dict(require_new_lock=True)]:
            with self.subTest(change=change), self.assertRaises(ManualSendRefused):
                await manual_send_one(SimpleNamespace(), user_id="main", order_number="123",
                                      **{**options, **change})

    async def test_leaf_never_enters_existing_invoice_payment_branch(self):
        import mongomock_motor
        from integrations.qoyod_manual import send
        db = mongomock_motor.AsyncMongoMockClient().prelookup
        for field in review.PRELOOKUP_ID_FIELDS:
            await db.integration_inbox.delete_many({})
            await db.integration_inbox.insert_one(dict(id="row", user_id="main", salla_order_number="123",
                received_at=datetime.now(timezone.utc), **{field: "42"},
                canonical_payload=dict(order_number="123", payment_method="credit_card",
                    order_date="2026-07-05", created_at="2026-07-05", order_status="completed")))
            acquire, payment = AsyncMock(), AsyncMock()
            with self.subTest(field=field), patch.object(send, "_acquire_lock", acquire), patch.object(
                    send, "_retry_payment_only", payment), self.assertRaises(send.ManualSendRefused) as refused:
                await send.manual_send_one(db, user_id="main", order_number="123", prepaid_only=True,
                    recovery_expected_total="100", reviewed_salla_snapshot={}, expected_prelookup_lock={"lock_id": "old"})
            self.assertEqual(refused.exception.code, "recovery_live_facts_changed")
            acquire.assert_not_awaited()
            payment.assert_not_awaited()


async def paused_sender_transfer(db):
    """Exercise the real sender while only the provider transport is synthetic."""
    from unittest.mock import Mock
    from integrations.qoyod_manual import send
    from tests.test_qoyod_manual_send_plan_b import _inbox_row, _seed_settings
    await _seed_settings(db)
    await db.integration_inbox.insert_one(_inbox_row(order_number="123", total=115.0, sku="SKU-A"))
    entered, release = asyncio.Event(), asyncio.Event()

    async def lookup(*args, **kwargs):
        entered.set()
        await release.wait()
        return None

    client = SimpleNamespace(invalidate_invoice_absence=Mock(), find_invoice_by_reference=AsyncMock(side_effect=lookup),
        create_customer=AsyncMock(), create_product=AsyncMock(), create_invoice=AsyncMock(),
        create_invoice_payment=AsyncMock())
    with patch.object(send, "get_api_key", AsyncMock(return_value="synthetic-only")), patch.object(
            send, "ManualQoyodClient", return_value=client):
        task = asyncio.create_task(send.manual_send_one(db, user_id="main", order_number="123",
            actor="auto-plan-b:qoyod-auto-example"))
        try:
            await asyncio.wait_for(entered.wait(), timeout=5)
            old = await db.qoyod_manual_send_locks.find_one({"order_number": "123"})
            previous = review.prelookup_lock_snapshot(old, "main", "123")
            claimed = await send._acquire_lock(db, user_id="main", order_number="123", actor="reviewer",
                                                expected_prelookup_lock=previous)
            release.set()
            try:
                await task
            except review.ReviewRequired:
                pass
            else:
                raise AssertionError("old sender crossed its lost reference fence")
        finally:
            release.set()
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    client.find_invoice_by_reference.assert_awaited_once()
    for operation in (client.create_customer, client.create_product, client.create_invoice, client.create_invoice_payment):
        operation.assert_not_awaited()
    current = await db.qoyod_manual_send_locks.find_one({"order_number": "123"})
    assert current["lock_id"] == claimed and current["status"] == "in_progress"
    assert "reference_phase" not in current
    assert not current.get("manual_qoyod_invoice_id") and not current.get("manual_qoyod_payment_id")
    # A crash here has no reference marker for the NEW generation, so it is
    # still held and cannot become another reviewed prelookup recovery.
    hold, _, audit = prelookup_case()
    assert review.interruption_blocker(hold, current, "123", audit, False) == "open_lock"


class AdmissionTest(unittest.IsolatedAsyncioTestCase):
    async def test_stop_at_first_ambiguous_ack(self):
        from integrations.qoyod_manual import send_jobs as jobs
        ok = {"job": dict(id="a", operation="review_reference", order_number="11", status="queued")}
        with patch.object(jobs, "enqueue", AsyncMock(side_effect=[ok, TimeoutError()])) as enqueue:
            with self.assertRaises(TimeoutError):
                await jobs.enqueue_reference_group(None, user={}, numbers=["11", "12", "13"],
                                                   scope="interrupted", request_id="unique")
            self.assertEqual(enqueue.await_count, 2)
            self.assertTrue(enqueue.await_args.kwargs["interrupted"])
            self.assertEqual(enqueue.await_args.kwargs["operation"], "review_reference")

    async def test_reject_bad_scope_and_duplicates_before_enqueue(self):
        from integrations.qoyod_manual import send_jobs as jobs
        with patch.object(jobs, "enqueue", AsyncMock()) as enqueue:
            for numbers, scope in [(["1"], "retry"), (["1", "1"], "lookup"),
                                    (list(map(str, range(11))), "lookup"), (["x"], "interrupted")]:
                with self.assertRaises(jobs.HTTPException):
                    await jobs.enqueue_reference_group(None, user={}, numbers=numbers,
                                                       scope=scope, request_id="unique")
            enqueue.assert_not_awaited()


class PrepaidPrecisionTest(unittest.TestCase):
    def test_preserves_product_net_without_accepting_real_difference(self):
        from integrations.qoyod_manual.send import (
            ManualSendRefused, _preflight_qoyod_invoice_payload)

        def simulate(total, count):
            lines = [dict(unit_price=10.004, quantity=10, discount=1,
                          discount_type="amount", tax_percent=15)]
            result = _preflight_qoyod_invoice_payload(
                {"invoice": {"line_items": lines}},
                salla_total=total, prepaid_products=count)
            return result, lines

        result, lines = simulate(113.90, 1)
        self.assertEqual(result["difference"], 0)
        self.assertEqual(lines[0]["discount"], 0.96)
        self.assertEqual(lines[0]["unit_price"], 10)
        with self.assertRaises(ManualSendRefused):
            simulate(113.90, 0)
        with self.assertRaises(ManualSendRefused):
            simulate(120, 1)
