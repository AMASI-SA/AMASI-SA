"""The preparation CPU ceiling belongs to its work, not the whole server."""
import asyncio
from threading import Event
import time

from fastapi import HTTPException
import pytest

import operational_finance_read_model as model
from operational_financial_activity_runtime import prepare_in_thread,preparation_checkpoint


def burn(seconds, *, checkpoint=False):
    started=time.thread_time()
    while time.thread_time()-started < seconds:
        if checkpoint:
            preparation_checkpoint()


@pytest.fixture
def budget(monkeypatch):
    monkeypatch.setattr(model,'resource_sample',lambda:10000000)
    monkeypatch.setattr(model,'MAX_BUILD_CPU_SECONDS',.02)


@pytest.mark.asyncio
async def test_unrelated_server_cpu_is_not_charged_to_waiting_preparation(budget):
    async def operation():
        await asyncio.sleep(.12)
        return 'ready'
    other=asyncio.create_task(asyncio.to_thread(burn,.06))
    result,metrics=await model.limited_build(operation)
    await other
    assert result=='ready'
    assert metrics['build_cpu_ms']<20


@pytest.mark.asyncio
@pytest.mark.parametrize('worker',[False,True])
async def test_owned_cpu_still_exceeds_original_per_work_ceiling(budget,worker):
    async def operation():
        if worker:
            await prepare_in_thread(burn,.05,checkpoint=True)
        else:
            burn(.05)
        return 'should not publish'
    with pytest.raises(HTTPException) as error:
        await model.limited_build(operation)
    assert error.value.detail['code']=='finance_mcp_cpu_budget_exceeded'


@pytest.mark.asyncio
async def test_cpu_refusal_joins_the_cooperative_worker_before_returning(budget):
    stopped=Event()
    def worker():
        try:
            while True:
                preparation_checkpoint()
        finally:
            stopped.set()
    async def operation():
        await prepare_in_thread(worker)
    with pytest.raises(HTTPException) as error:
        await model.limited_build(operation)
    assert error.value.detail['code']=='finance_mcp_cpu_budget_exceeded'
    assert stopped.is_set()


@pytest.mark.asyncio
async def test_cancellation_keeps_worker_cleanup_and_scope_owned(budget):
    entered,stopped=Event(),Event()
    def worker():
        entered.set()
        try:
            while True:
                preparation_checkpoint()
                time.sleep(.001)
        finally:
            stopped.set()
    async def operation():
        await prepare_in_thread(worker)
    task=asyncio.create_task(model.limited_build(operation))
    while not entered.is_set():
        await asyncio.sleep(.001)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert stopped.is_set()
    # A completed cancellation cannot retain its CPU account in a later read.
    result,_=await model.limited_build(lambda:asyncio.sleep(0,result='ready'))
    assert result=='ready'
