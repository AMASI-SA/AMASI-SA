"""Narrow transaction capabilities for operational review and receipt resubmission.

No native journal/control writer and no extension of operational_atomic profiles.
The owner revision fence serializes this decision against native phase changes;
the aggregate revision also conflicts with a concurrent operational refresh.
Receipt resubmission can only bind evidence and reset pending metadata; it has
no state replacement, bank-consumption, claim insertion or financial authority.
"""
from bson import BSON
from pymongo import ReadPreference
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

from operational_balance_store import AUDIT_PAGES, STATES, MAX_STATE_BYTES, fail
from operational_driver_bank_store import FILES as BANK_FILES, MOVEMENTS as BANK_MOVEMENTS

EVENTS = 'operational_driver_review_events_v1'
READS = frozenset({STATES, AUDIT_PAGES, EVENTS, 'users', 'settings', 'mz2_atomic_owners',
    'store_delivery_payment_reviews', 'store_delivery_collections', 'store_delivery_receipts',
    'store_delivery_assignments', 'store_delivery_events', 'unified_orders', 'store_drivers', 'mz2_financial_accounts',
    'mz2_opening_facts_v2', 'mz2_daily_movements', 'mz2_daily_movement_files', 'accounting_source_files',
    'mz2_shipping_native_events_v2', 'mz2_courier_delivery_evidence_v1',
    'accounts', 'mz2_operational_bank_accounts', BANK_FILES, BANK_MOVEMENTS})
META = {'financial_source', 'operational_event_id', 'operational_review_revision',
        'operational_approval_status', 'reviewed_at', 'reviewed_by'}
SETS = {
    'store_delivery_payment_reviews': META | {'status', 'review_note'},
    'store_delivery_collections': META | {'review_status', 'payment_confirmed', 'payment_status'},
    'store_delivery_receipts': META | {'review_status'},
    'store_delivery_assignments': META | {'payment_review_status', 'payment_confirmed', 'payment_status',
        'payment_reviewed_at', 'payment_reviewed_by'},
    'unified_orders': {'store_delivery_payment_review_status', 'store_delivery_payment_confirmed',
        'store_delivery_payment_status', 'store_delivery_operational_event_id'},
    'mz2_daily_movements': {'status', 'operational_event_id', 'operational_consumed_at'},
    BANK_MOVEMENTS: {'status', 'operational_event_id', 'operational_consumed_at'},
}
MANUAL_META = {'manual_approval_policy', 'manual_approval_event_id',
               'accounting_posting_status', 'accounting_posting_note'}
MANUAL_SETS = {name: fields | MANUAL_META for name, fields in SETS.items()
               if name in {'store_delivery_payment_reviews', 'store_delivery_collections',
                           'store_delivery_receipts', 'store_delivery_assignments', 'unified_orders'}}
POST_EVENT_FIELDS = {'posting_status', 'posting_note', 'posting_result', 'posted_at', 'fact'}
MANUAL_READ_EXTRAS = {'mezan_employees_v2', 'mezan_mobile_app_access_v1'}
RECEIPT_BANK_FIELDS = {'bank_account_id', 'bank_name_snapshot', 'bank_identity_source', 'bank_identity_version',
                       'bank_financial_source', 'bank_operational_started_at'}
RESUBMISSION_SETS = {
    'store_delivery_payment_reviews': RECEIPT_BANK_FIELDS | {'status', 'receipt_reference', 'receipt_url',
        'submitted_at', 'resubmitted_at', 'revision', 'reviewed_at', 'reviewed_by', 'review_note', 'resubmission_fingerprint'},
    'store_delivery_collections': RECEIPT_BANK_FIELDS | {'review_status', 'payment_status', 'payment_confirmed',
        'receipt_reference', 'receipt_url', 'review_note'},
    'store_delivery_assignments': {'payment_review_status', 'payment_status', 'updated_at'},
    'unified_orders': {'store_delivery_payment_status', 'store_delivery_payment_review_status', 'store_delivery_updated_at'},
    'store_delivery_receipts': {'status', 'bound_at', 'review_status', 'superseded_at', 'superseded_by'},
}
CORRECTION_SETS = {
    'store_delivery_payment_reviews': {'saved_correction', 'revision'},
}
FINALIZATION_SETS = {name: set(fields) for name, fields in SETS.items()}
FINALIZATION_SETS['store_delivery_payment_reviews'] |= {'payment_method', 'amount', 'bank_account_id', 'bank_name_snapshot'}
FINALIZATION_SETS['store_delivery_collections'] |= {'payment_method', 'amount', 'cod_custody_amount', 'bank_account_id', 'bank_name_snapshot'}
FINALIZATION_SETS['store_delivery_assignments'] |= {'collection_method', 'collection_amount'}


class ReviewDatabase:
    """Reads are owner-scoped; writes are checked before reaching Mongo."""
    def __init__(self, root, session, owner, *, operation='review'):
        if operation not in {'review', 'receipt_resubmission', 'manual_review', 'manual_post', 'payment_correction', 'payment_finalization'}:
            fail('operational_driver_review_capability_denied')
        self.__root, self.__session, self.__owner = root, session, owner
        self.__operation = operation
        self.failed = False

    def reject(self):
        self.failed = True
        fail('operational_driver_review_capability_denied')

    async def stage_storage_pages(self, pages):
        """Stage only immutable storage before the transactional owner CAS.

        Pages are majority durable outside the transaction, just as ordinary
        operational writers stage them. A rejected transaction leaves only
        unreferenced storage; it cannot publish money or a receipt twice.
        """
        from operational_balance_archive import ArchiveError, stage_pages, validated_events
        from operational_state_pages import LEGACY_CLAIM, is_page, validate_document, validate_legacy_claim
        if self.__operation not in {'review', 'manual_post', 'payment_finalization'} or not isinstance(pages, list):
            self.reject()
        for row in pages:
            if not isinstance(row, dict) or row.get('owner_id') != self.__owner:
                self.reject()
            try:
                if is_page(row):
                    validate_document(row, self.__owner, row.get('path'))
                elif row.get('kind') == LEGACY_CLAIM:
                    validate_legacy_claim(row)
                    # This global scope proof is allowed only for an already
                    # committed legacy movement in this transaction snapshot.
                    evidence = await self.__root[STATES].find_one({
                        '_id': self.__owner, 'owner_id': self.__owner,
                        'movements': {'$elemMatch': {'actor_id': row['actor_id'], 'request_id': row['request_id']}}},
                        {'_id': 1}, session=self.__session)
                    if evidence is None:
                        self.reject()
                else:
                    if (set(row) != {'_id', 'owner_id', 'start', 'events'}
                            or type(row.get('start')) is not int or row['start'] < 0
                            or not isinstance(row.get('events'), list)):
                        self.reject()
                    validated_events(row, self.__owner, row.get('start'),
                                     {'id': row.get('_id'), 'count': len(row.get('events', []))})
                if len(BSON.encode(row)) > MAX_STATE_BYTES:
                    self.reject()
            except (ArchiveError, TypeError, KeyError):
                self.reject()
        await stage_pages(self.__root, pages)

    def __getitem__(self, name):
        if name not in READS and not (self.__operation in {'manual_review', 'payment_correction', 'payment_finalization'} and name in MANUAL_READ_EXTRAS):
            self.reject()
        if self.__operation == 'manual_review' and name not in {'users', EVENTS, 'store_delivery_payment_reviews',
                'store_delivery_assignments', 'store_delivery_collections', 'store_delivery_receipts', 'unified_orders'} | MANUAL_READ_EXTRAS:
            self.reject()
        return _Collection(self, self.__root[name], self.__session, self.__owner, self.__operation)

    def __getattr__(self, name):
        if name.startswith('_') or name in {'client', 'command', 'get_collection', 'get_database'}:
            self.reject()
        return self[name]


class _Collection:
    def __init__(self, database, collection, session, owner, operation):
        self.__db, self.__collection, self.__session, self.__owner = database, collection, session, owner
        self.__operation = operation

    def _check(self, query):
        name = self.__collection.name
        if not isinstance(query, dict):
            self.__db.reject()
        if name == 'users':
            valid = isinstance(query.get('id'), str) and bool(query['id'])
        elif name == 'mezan_employees_v2':
            valid = (self.__operation == 'manual_review' and query.get('user_id') == self.__owner
                     and isinstance(query.get('account_user_id'), str) and bool(query['account_user_id']))
        elif name == 'mezan_mobile_app_access_v1':
            valid = (self.__operation == 'manual_review' and query.get('owner_user_id') == self.__owner
                     and isinstance(query.get('user_id'), str) and bool(query['user_id']))
        elif name == 'store_delivery_events':
            valid = (self.__operation == 'review' and set(query) == {
                'user_id', 'assignment_id', 'event_type', 'operational_noncash_job'}
                and query['user_id'] == self.__owner and isinstance(query['assignment_id'], str)
                and bool(query['assignment_id']) and query['event_type'] == 'store_delivery_delivered'
                and query['operational_noncash_job'] == {'$exists': True})
        elif name == AUDIT_PAGES:
            valid = (set(query) == {'_id', 'owner_id'} and query['owner_id'] == self.__owner
                     and isinstance(query['_id'], str) and bool(query['_id']))
        elif name in {STATES, 'mz2_atomic_owners'}:
            valid = query.get('_id') == self.__owner
        else:
            valid = query.get('user_id') == self.__owner
        if not valid:
            self.__db.reject()

    def find(self, query, *args, **kwargs):
        self._check(query)
        if 'session' in kwargs or self.__collection.name == AUDIT_PAGES or self.__operation == 'manual_review':
            self.__db.reject()
        return self.__collection.find(query, *args, session=self.__session, **kwargs)

    async def find_one(self, query, *args, **kwargs):
        self._check(query)
        if (self.__operation == 'manual_review' and self.__collection.name in {
                'store_delivery_assignments', 'store_delivery_collections', 'store_delivery_receipts', 'unified_orders'}
                and (args != ({'_id': 1},) or kwargs)):
            self.__db.reject()
        if 'session' in kwargs or (self.__collection.name == AUDIT_PAGES and (args or kwargs)):
            self.__db.reject()
        return await self.__collection.find_one(query, *args, session=self.__session, **kwargs)

    async def insert_one(self, row):
        if (self.__operation not in {'review', 'manual_review', 'payment_correction', 'payment_finalization'} or self.__collection.name != EVENTS or row.get('user_id') != self.__owner
                or not isinstance(row.get('_id'), str) or not row['_id']):
            self.__db.reject()
        return await self.__collection.insert_one(row, session=self.__session)

    async def replace_one(self, query, row):
        self._check(query)
        if (self.__operation not in {'review', 'manual_post', 'payment_finalization'} or self.__collection.name != STATES or row.get('_id') != self.__owner
                or row.get('owner_id') != self.__owner or type(query.get('revision')) is not int
                or row.get('revision') != query['revision'] + 1):
            self.__db.reject()
        if len(BSON.encode(row)) > MAX_STATE_BYTES:
            fail('operational_capacity_requires_archive')
        return await self.__collection.replace_one(query, row, session=self.__session)

    async def update_one(self, query, update):
        self._check(query)
        name = self.__collection.name
        values = update.get('$set', {})
        if self.__operation == 'payment_correction':
            previous = query.get('revision')
            valid_revision = (type(previous) is int and values.get('revision') == previous + 1
                or previous == {'$exists': False} and values.get('revision') == 2)
            if (name not in CORRECTION_SETS or set(update) != {'$set'} or set(values) != CORRECTION_SETS[name]
                    or query.get('_id') is None or query.get('status') != 'pending' or not valid_revision):
                self.__db.reject()
            return await self.__collection.update_one(query, update, session=self.__session)
        if self.__operation == 'payment_finalization':
            if (name not in FINALIZATION_SETS or set(update) != {'$set'} or not set(values) <= FINALIZATION_SETS[name]
                    or query.get('_id') is None or not values):
                self.__db.reject()
            if name in {'mz2_daily_movements', BANK_MOVEMENTS}:
                if query.get('status') != 'unclassified' or values.get('status') != 'operational_consumed':
                    self.__db.reject()
            elif name != 'unified_orders' and values.get('financial_source') != 'operational':
                self.__db.reject()
            return await self.__collection.update_one(query, update, session=self.__session)
        if self.__operation in {'manual_review', 'manual_post'}:
            if self.__operation == 'manual_post' and name == EVENTS:
                if (set(update) != {'$set'} or query.get('_id') is None or not values
                        or not set(values) <= POST_EVENT_FIELDS):
                    self.__db.reject()
            elif (name not in MANUAL_SETS or set(update) != {'$set'} or not set(values) <= MANUAL_SETS[name]
                    or query.get('_id') is None or not values
                    or name != 'unified_orders' and values.get('financial_source') not in {'manual', 'operational'}):
                self.__db.reject()
            return await self.__collection.update_one(query, update, session=self.__session)
        if self.__operation == 'receipt_resubmission':
            if (name not in RESUBMISSION_SETS or set(update) != {'$set'}
                    or not set(values) <= RESUBMISSION_SETS[name] or query.get('_id') is None or not values):
                self.__db.reject()
            if name == 'store_delivery_payment_reviews':
                previous = query.get('revision')
                valid_revision = (type(previous) is int and values.get('revision') == previous + 1
                                  or previous == {'$exists': False} and values.get('revision') == 2)
                if query.get('status') != 'rejected' or values.get('status') != 'pending' or not valid_revision:
                    self.__db.reject()
            if name in {'store_delivery_payment_reviews', 'store_delivery_collections'}:
                if values.get('bank_financial_source') != 'operational' or values.get('bank_identity_version') != 2:
                    self.__db.reject()
            if name == 'store_delivery_collections' and values.get('payment_confirmed') is not False:
                self.__db.reject()
            if name == 'store_delivery_receipts' and (query.get('status'), values.get('status')) not in {
                    ('uploaded', 'bound'), ('bound', 'superseded')}:
                self.__db.reject()
            return await self.__collection.update_one(query, update, session=self.__session)
        if (name not in SETS or set(update) != {'$set'} or not set(values) <= SETS[name]
                or query.get('_id') is None or not values):
            self.__db.reject()
        if name in {'mz2_daily_movements', BANK_MOVEMENTS}:
            if query.get('status') != 'unclassified' or values.get('status') != 'operational_consumed':
                self.__db.reject()
        elif name != 'unified_orders' and values.get('financial_source') != 'operational':
            self.__db.reject()
        return await self.__collection.update_one(query, update, session=self.__session)

    def __getattr__(self, name):
        self.__db.reject()


async def transact(db, owner, callback, authorize, *, operation='review'):
    """A real snapshot/majority transaction; no standalone or mock fallback."""
    from accounting_write_control import AccountingDatabase
    from accounting_atomic import SessionDatabase
    from operational_atomic import OperationalDatabase
    if isinstance(db, AccountingDatabase):
        db = db.current()
    if isinstance(db, (SessionDatabase, OperationalDatabase, ReviewDatabase)):
        fail('operational_driver_review_nested_transaction_denied')
    await authorize(db)
    hello = await db.command('hello')
    if not hello.get('setName') or hello.get('logicalSessionTimeoutMinutes') is None:
        fail('operational_review_requires_transactional_replica_set', status=503)
    async with await db.client.start_session() as session:
        async def commit(active_session):
            if operation != 'manual_review':
                # A saved acknowledgement has no financial/state capability.
                # It must not wait behind a long monetary owner transaction.
                from inventory_write_gate import fence
                await fence(db, owner, active_session)
                await db.mz2_atomic_owners.update_one({'_id': owner}, {'$inc': {'revision': 1}},
                                                     upsert=True, session=active_session)
            scoped = ReviewDatabase(db, active_session, owner, operation=operation)
            await authorize(db)  # fresh external role check, not just a transaction snapshot
            await authorize(scoped)
            result = await callback(scoped)
            await authorize(db)
            if scoped.failed:
                scoped.reject()
            return result
        return await session.with_transaction(commit, read_concern=ReadConcern('snapshot'),
            write_concern=WriteConcern('majority', j=True), read_preference=ReadPreference.PRIMARY)
