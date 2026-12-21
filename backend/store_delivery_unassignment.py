"""Shared native assignment revocation transaction; default behavior preserved."""
import store_delivery_reassignment_routes as routes


async def revoke_assignment(db, assignment_id, payload, *, user):
    """Revoke an undelivered assignment, but never orphan custody or money.

    Revoke assigned or out-for-delivery without claiming physical return.
    A transaction atomically releases the active projection, preserving
    immutable history and the external Salla status for later reassignment.
    """
    actor = routes._require_operator(user)
    user_id = routes._merchant_user_id(actor)
    expected_driver = routes.normalize_text(payload.expected_driver_id)
    identifier = routes.normalize_text(assignment_id)
    if not identifier:
        raise routes.HTTPException(status_code=404, detail={"code": "store_delivery_assignment_not_found"})
    now = routes._now()
    try:
        async with await db.client.start_session() as tx:
            async with tx.start_transaction():
                assignment = await db[routes.ASSIGNMENTS].find_one(
                    {"user_id": user_id, "id": identifier, "active": True},
                    {"_id": 0}, session=tx,
                )
                if not assignment:
                    raise routes.HTTPException(status_code=404, detail={"code": "store_delivery_assignment_not_found"})
                order = await db[routes.ORDERS].find_one(
                    {"user_id": user_id, "store_delivery_assignment_id": identifier,
                     "$or": [{"order_id": assignment.get("order_id")},
                             {"order_number": assignment.get("order_number")}]},
                    {"_id": 0}, session=tx,
                )
                workflow = await db[routes.WORKFLOWS].find_one(
                    {"user_id": user_id, "order_number": assignment.get("order_number"),
                     "store_delivery_assignment_id": identifier},
                    {"_id": 0}, session=tx,
                )
                if not order or not workflow:
                    raise routes.HTTPException(status_code=409, detail={"code": "assignment_projection_changed"})
                prior_status = routes._assert_unassignment_safe(
                    assignment, order, workflow, expected_driver_id=expected_driver,
                )
                for collection in routes._UNASSIGN_EVIDENCE_COLLECTIONS:
                    evidence = await db[collection].find_one(
                        {"user_id": user_id, "assignment_id": identifier},
                        {"_id": 1}, session=tx,
                    )
                    if evidence:
                        raise routes.HTTPException(status_code=409, detail={"code": "assignment_financial_evidence_exists"})
                session_receipt = await db["store_delivery_driver_receive_sessions"].find_one(
                    {"user_id": user_id, "accepted.assignment_id": identifier},
                    {"_id": 1}, session=tx,
                )
                # Scanning a parcel proves historical pickup, not a delivery
                # or a financial settlement. In-transit unassignment is
                # allowed without changing the preserved scanner session.
                if session_receipt and prior_status == "assigned":
                    raise routes.HTTPException(status_code=409, detail={"code": "assignment_in_custody_cannot_unassign"})
                acknowledged = await db[routes.STORE_DELIVERY_INSTRUCTIONS].find_one(
                    {"user_id": user_id, "order_id": assignment.get("order_id"),
                     "driver_id": expected_driver, "status": "active",
                     "$or": [{"acknowledged_at": {"$nin": [None, ""]}},
                             {"acknowledged_by_driver_id": {"$nin": [None, ""]}}]},
                    {"_id": 1}, session=tx,
                )
                if acknowledged:
                    raise routes.HTTPException(status_code=409, detail={"code": "assignment_in_custody_cannot_unassign"})

                updated = await db[routes.ASSIGNMENTS].update_one(
                    {"user_id": user_id, "id": identifier,
                     "driver_id": expected_driver, "active": True,
                     "status": prior_status,
                     "delivered_at": {"$in": [None, ""]}},
                    {"$set": {"active": False, "status": "unassigned",
                              "unassigned_at": now, "unassigned_by": routes.normalize_text(actor.get("id")),
                              "unassignment_reason": routes.normalize_text(payload.reason), "updated_at": now,
                              "prior_assignment_status": prior_status}},
                    session=tx,
                )
                if updated.modified_count != 1:
                    raise routes.HTTPException(status_code=409, detail={"code": "assignment_unassign_conflict"})

                updated_order = await db[routes.ORDERS].update_one(
                    {"user_id": user_id, "store_delivery_assignment_id": identifier,
                     "store_delivery_driver_id": expected_driver,
                     "store_delivery_status": prior_status,
                     "$or": [{"order_id": assignment.get("order_id")},
                             {"order_number": assignment.get("order_number")}]},
                    {"$unset": {field: "" for field in routes._UNASSIGN_ORDER_FIELDS},
                     "$set": {"store_delivery_status": "unassigned",
                              "store_delivery_updated_at": now}},
                    session=tx,
                )
                if updated_order.modified_count != 1:
                    raise routes.HTTPException(status_code=409, detail={"code": "assignment_unassign_conflict"})

                updated_workflow = await db[routes.WORKFLOWS].update_one(
                    {"user_id": user_id, "order_number": assignment.get("order_number"),
                     "store_delivery_assignment_id": identifier,
                     "store_courier_driver_profile_id": expected_driver,
                     "store_courier_assignment_state": (
                         routes.ASSIGNED_WAITING_PICKUP if prior_status == "assigned" else "delivering"
                     ),
                     "stage": workflow.get("stage")},
                    {"$unset": {field: "" for field in (
                        *routes._UNASSIGN_WORKFLOW_FIELDS,
                        "store_courier_picked_up_at",
                        "store_courier_picked_up_by_id",
                    )},
                     "$set": {
                         **({"stage": "completed"} if workflow.get("stage") == "delivering"
                            and not routes.assignment_carrier_changed(assignment, routes._order_shipping_company(order))
                            and workflow.get("assembly_status") == "completed" else {}),
                         "updated_at": now,
                     }},
                    session=tx,
                )
                if updated_workflow.modified_count != 1:
                    raise routes.HTTPException(status_code=409, detail={"code": "assignment_unassign_conflict"})

                await db[routes.STORE_DELIVERY_INSTRUCTIONS].update_many(
                    {"user_id": user_id, "order_id": assignment.get("order_id"),
                     "driver_id": expected_driver, "status": "active"},
                    {"$set": {"driver_id": None, "driver_name_snapshot": None,
                              "acknowledged_at": None, "acknowledged_by_driver_id": None,
                              "updated_at": now, "updated_by": routes.normalize_text(actor.get("id"))},
                     "$unset": {"last_reminder_code": "", "last_reminder_at": ""}},
                    session=tx,
                )
                await db[routes.EVENTS].insert_one({
                    "id": str(routes.uuid.uuid4()), "user_id": user_id,
                    "event_type": "store_delivery_unassigned", "assignment_id": identifier,
                    "order_id": assignment.get("order_id"),
                    "order_number": assignment.get("order_number"),
                    "driver_id": expected_driver,
                    "reason": routes.normalize_text(payload.reason),
                    "prior_status": prior_status,
                    "physical_return_confirmed": False,
                    "actor_id": routes.normalize_text(actor.get("id")), "occurred_at": now,
                }, session=tx)
    except routes.HTTPException:
        raise
    except Exception as exc:
        # Never attempt to continue by issuing unprotected partial writes.
        raise routes.HTTPException(
            status_code=503, detail={"code": "assignment_unassign_atomicity_unavailable"},
        ) from exc
    return {"ok": True, "assignment_id": identifier,
            "driver_id": expected_driver, "order_number": assignment.get("order_number"),
            "physical_return_confirmed": False,
            "reassignment_eligible": True}
