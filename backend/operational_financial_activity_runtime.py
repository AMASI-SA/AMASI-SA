"""Request-owned daily reads and cooperative preparation; never a scheduler."""
import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Event, Lock
import time

from operational_balance_store import fail

_STOP = ContextVar('operational_daily_read_stop', default=None)
_CPU_USAGE = ContextVar('operational_preparation_cpu_usage', default=None)
_CPU_THREAD = ContextVar('operational_preparation_cpu_thread', default=None)


class PreparationCpuUsage:
    """CPU consumed by one preparation, excluding unrelated process work."""
    def __init__(self):
        self._seconds=0.0
        self._lock=Lock()

    def add(self,seconds):
        with self._lock:
            self._seconds+=max(0.0,seconds)

    @property
    def seconds(self):
        with self._lock:
            return self._seconds


@contextmanager
def preparation_cpu_scope():
    usage=PreparationCpuUsage()
    token=_CPU_USAGE.set(usage)
    try:
        yield usage
    finally:
        _CPU_USAGE.reset(token)


def _record_thread_cpu():
    active=_CPU_THREAD.get()
    if active is not None:
        current=time.thread_time()
        active[0].add(current-active[1])
        active[1]=current


def _cpu_owned_call(function,args,kwargs,usage):
    token=_CPU_THREAD.set([usage,time.thread_time()])
    try:
        return function(*args,**kwargs)
    finally:
        _record_thread_cpu()
        _CPU_THREAD.reset(token)


class _CpuAwaitable:
    """Measure only synchronous execution steps of the owned coroutine.

    Time while its Future is suspended belongs to the scheduler or another
    task. Worker threads are accounted separately in prepare_in_thread. All
    exceptions, including repeated cancellation, pass into the original
    iterator so its normal worker/socket cleanup remains owned and joined.
    """
    def __init__(self,awaitable,usage):
        self.awaitable,self.usage=awaitable,usage

    def __await__(self):
        iterator=self.awaitable.__await__()
        value,error=None,None
        try:
            while True:
                started=time.thread_time()
                try:
                    pending=iterator.throw(error) if error is not None else iterator.send(value)
                except StopIteration as completed:
                    return completed.value
                finally:
                    self.usage.add(time.thread_time()-started)
                try:
                    value=yield pending
                    error=None
                except BaseException as raised:
                    value,error=None,raised
        finally:
            iterator.close()


async def account_preparation_cpu(awaitable,usage):
    return await _CpuAwaitable(awaitable,usage)


@contextmanager
def preparation_scope(stop):
    token = _STOP.set(stop)
    try:
        yield
    finally:
        _STOP.reset(token)


def preparation_checkpoint():
    _record_thread_cpu()
    stop = _STOP.get()
    if stop is not None and stop.is_set():
        raise asyncio.CancelledError


def checked_rows(values):
    for row in values:
        preparation_checkpoint()
        yield row


async def join_task(task):
    """Observe cleanup even when the outer HTTP task is cancelled repeatedly."""
    while not task.done():
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            if task.done():
                break
    return task.result()


async def wait_for_cleanup(task):
    """Wait for an already-closing build without adopting its old result."""
    if task.done():
        return
    settled = asyncio.get_running_loop().create_future()

    def completed(_):
        if not settled.done():
            settled.set_result(None)

    task.add_done_callback(completed)
    try:
        await settled
    finally:
        task.remove_done_callback(completed)


async def prepare_in_thread(function, *args, **kwargs):
    if _STOP.get() is None:
        # Demand-refresh deadlines and ordinary caller cancellation must also
        # stop cooperative CPU work. A shared/read scope keeps its own event.
        with preparation_scope(Event()):
            return await prepare_in_thread(function, *args, **kwargs)
    preparation_checkpoint()
    usage=_CPU_USAGE.get()
    task = asyncio.create_task(asyncio.to_thread(_cpu_owned_call,function,args,kwargs,usage)
                               if usage is not None else asyncio.to_thread(function,*args,**kwargs))
    try:
        result = await asyncio.shield(task)
    except asyncio.CancelledError:
        stop = _STOP.get()
        if stop is not None:
            stop.set()
        try:
            await join_task(task)
        except (asyncio.CancelledError, Exception):
            pass  # The cancelled request still observes the worker's termination.
        raise
    preparation_checkpoint()
    return result


async def run_visible_daily_read(request, operation, *,
                                 code='financial_movements_read_cancelled',
                                 message='أُلغيت قراءة الحركات بعد مغادرة الصفحة'):
    """Cancel one reader on disconnect; shared preparation owns its waiter count."""
    if await request.is_disconnected():
        fail(code, message, 499)
    disconnected = False
    work = asyncio.create_task(operation())

    async def listen():
        nonlocal disconnected
        while True:
            event = await request.receive()
            if event['type'] == 'http.disconnect':
                disconnected = True
                work.cancel()
                return

    listener = asyncio.create_task(listen())
    try:
        result = await asyncio.shield(work)
        if disconnected:
            fail(code, message, 499)
        return result
    except asyncio.CancelledError:
        work.cancel()
        try:
            await join_task(work)
        except (asyncio.CancelledError, Exception):
            pass
        if disconnected:
            fail(code, message, 499)
        raise
    finally:
        listener.cancel()
        try:
            await join_task(listener)
        except asyncio.CancelledError:
            pass
