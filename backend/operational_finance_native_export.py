"""Optional compact export of an already computed canonical native report.

Only the existing demand child captures and publishes here. No job is queued,
source is reloaded, provider is contacted or financial state is changed. MCP
only consumes the existing disposable finance read-model through its fences.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime,timezone
import time

from pymongo.errors import DuplicateKeyError
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

_CAPTURE=ContextVar('operational_finance_native_report_capture',default=None)
FAMILIES=frozenset({'operational_report','operational_position'})


@dataclass
class NativeReportCapture:
    owner: str
    source: dict
    release: dict
    principal: object
    started_at: datetime
    generation: str
    snapshot: dict | None = None
    invalid: bool = False
    job_id: str | None = None
    order_charges: object | None = None


async def begin_capture(db,spec, *, generation,started_at):
    from operational_finance_read_model import enabled,configured_identity
    from mezan_mcp import finance_read as reads
    if (not enabled() or not reads.enabled() or spec.get('family') not in FAMILIES
            or spec.get('actor_id')!=spec.get('owner_id')):
        return None
    source=spec.get('source_revision')
    if (not isinstance(source,dict) or set(source)!={'revision','status','started_at','as_of'}
            or type(source['revision']) is not int or source['revision']<0
            or source['status']!='active' or not source['started_at'] or not source['as_of']
            or not isinstance(started_at,datetime) or not isinstance(generation,str)
            or len(generation)!=32 or any(char not in '0123456789abcdef' for char in generation)):
        return None
    # Optional export denial cannot fail the ordinary native report. The
    # underlying job retains its own independent source/access checks.
    try:
        principal=configured_identity()
        owner=await reads.authorize(db,principal,deadline=time.monotonic()+5)
        if owner!=spec['owner_id']:
            return None
        release=reads.release_identity()
    except Exception:
        return None
    from demand_read_store import projection_key
    try:
        job_id=projection_key(spec)
    except (TypeError,ValueError,KeyError):
        job_id=None
    return NativeReportCapture(owner,dict(source),release,principal,
        started_at.replace(tzinfo=timezone.utc) if started_at.tzinfo is None else started_at,generation,
        job_id=job_id)


@contextmanager
def capture_scope(capture):
    token=_CAPTURE.set(capture)
    try:
        yield
    finally:
        _CAPTURE.reset(token)


def capture_report(state,report):
    capture=_CAPTURE.get()
    if capture is None or capture.invalid:
        return
    expected=capture.source
    if (state.get('_id')!=capture.owner or state.get('owner_id')!=capture.owner
            or state.get('revision')!=expected['revision'] or state.get('status')!='active'
            or state.get('started_at')!=expected['started_at']
            or state.get('engine',{}).get('as_of')!=expected['as_of']
            or report.get('as_of')!=expected['as_of'] or report.get('started_at')!=expected['started_at']):
        capture.invalid=True
        capture.snapshot=None
        capture.order_charges=None
        return
    try:
        from operational_finance_read_model import build_snapshot_from_report
        value=build_snapshot_from_report(report,capture.owner)
        if capture.snapshot is not None and capture.snapshot!=value:
            capture.invalid=True
            capture.snapshot=None
            capture.order_charges=None
        else:
            capture.snapshot=value
    except Exception:
        capture.invalid=True
        capture.snapshot=None
        capture.order_charges=None
    if not capture.invalid and capture.job_id is not None:
        # Retain only this already loaded state reference. Projection, native
        # reducers and derived writes run after the ordinary job is ready.
        try:
            from operational_order_charge_export import capture_source
            capture.order_charges=capture_source(state,report,owner=capture.owner,source=capture.source,
                release=capture.release,generation=capture.generation,started_at=capture.started_at,job_id=capture.job_id)
        except Exception:
            capture.order_charges=None


async def publish_capture(db,capture):
    """Publish only the exact source/release, never replace an active producer.

    This transaction writes only the existing disposable finance model. A
    later financial revision is harmless: read_ready immediately marks this
    tagged copy stale. A newer ready revision or post-capture producer wins.
    The same revision may repair stale producer bindings/native generation.
    """
    from mezan_mcp import finance_read as reads
    import operational_finance_read_model as model
    if capture is None or capture.invalid or capture.snapshot is None:
        return 'not_captured'
    if not model.enabled() or not reads.enabled():
        return 'disabled'
    if reads.release_identity()!=capture.release:
        return 'release_changed'
    owner=await reads.authorize(db,capture.principal,deadline=time.monotonic()+5)
    if owner!=capture.owner:
        return 'owner_changed'
    source=capture.source
    revision=source['revision']
    async def publish(session):
        if not model.enabled() or not reads.enabled() or reads.release_identity()!=capture.release:
            return 'release_changed'
        stored=await db[reads.STATES].find_one({'_id':owner,'owner_id':owner},
            {'owner_id':1,'revision':1,'status':1,'started_at':1,'engine.as_of':1},session=session,max_time_ms=2000)
        actual=({'revision':stored.get('revision'),'status':stored.get('status'),
            'started_at':stored.get('started_at'),'as_of':stored.get('engine',{}).get('as_of')}
            if isinstance(stored,dict) else None)
        if actual!=source:
            return 'source_changed'
        # Do not acquire or clear a finance build lease. A report begun before
        # a later producer/publication cannot replace it, even after its lease
        # expires. Native generation repair must not require a financial write.
        ready_revision={'$ifNull':['$ready_revision',-1]}
        same_revision_repair={'$and':[
            {'$eq':[ready_revision,revision]},
            {'$or':[
                {'$ne':[{'$ifNull':['$schema',None]},model.SCHEMA]},
                {'$ne':[{'$ifNull':['$producer_release_id',None]},capture.release['release_id']]},
                {'$ne':[{'$ifNull':['$producer_source_sha',None]},capture.release['source_git_sha']]},
                {'$ne':[{'$ifNull':['$native_report_generation',None]},capture.generation]},
            ]},
        ]}
        query={'_id':owner,'owner_id':owner,'$expr':{'$and':[
            {'$lte':[{'$ifNull':['$lease_until','$$NOW']},'$$NOW']},
            {'$lte':[{'$ifNull':['$updated_at',capture.started_at]},capture.started_at]},
            {'$lte':[{'$ifNull':['$attempted_at',capture.started_at]},capture.started_at]},
            {'$or':[{'$lt':[ready_revision,revision]},same_revision_repair]},
        ]}}
        existing=await db[model.COLLECTION].find_one({'_id':owner,'owner_id':owner},{'_id':1},session=session,max_time_ms=2000)
        if existing is None:
            # A bare document is never visible outside this transaction. Avoid
            # Mongo's unsupported $expr/upsert combination; a concurrent owner
            # producer wins the unique _id rather than losing its publication.
            await db[model.COLLECTION].insert_one({'_id':owner,'owner_id':owner},session=session)
        changed=await db[model.COLLECTION].update_one(query,[{'$set':{
            'schema':model.SCHEMA,'snapshot':{'$literal':capture.snapshot},
            'ready_revision':revision,'producer_release_id':capture.release['release_id'],
            'producer_source_sha':capture.release['source_git_sha'],'updated_at':'$$NOW',
            'update_state':'ready','last_error_code':None,'last_capacity':None,
            'last_capacity_report_roots':None,'last_report_groups':None,'capacity_diagnosis_release_id':None,
            'lease_until':'$$NOW','native_report_generation':{'$literal':capture.generation},
            'native_export_basis':'completed_canonical_native_report','build_metrics':{},
        }},{'$unset':'build_token'}],session=session)
        return 'updated' if changed.matched_count==1 else 'newer_or_leased'
    try:
        async with await db.client.start_session() as session:
            return await session.with_transaction(publish,read_concern=ReadConcern('snapshot'),
                write_concern=WriteConcern('majority',j=True))
    except DuplicateKeyError:
        return 'newer_or_leased'
