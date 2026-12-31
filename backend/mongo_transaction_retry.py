"""Shared admission policy for labelled aborted transaction calls.

This bounds admission of another call, not the duration of a running driver.
The invocation must create a fresh awaitable and retain its caller's guards.
Unknown commit outcomes never authorize replay of the transaction callback.
"""
from pymongo.errors import OperationFailure


TRANSACTION_ATTEMPTS = 3
TRANSACTION_RETRY_ADMISSION_SECONDS = 120


async def retry_transaction_call(
    invoke, *, clock, attempts=TRANSACTION_ATTEMPTS,
    admission_seconds=TRANSACTION_RETRY_ADMISSION_SECONDS,
):
    retry_deadline = clock() + admission_seconds
    for attempt in range(attempts):
        try:
            return await invoke()
        except OperationFailure as exc:
            # Motor's implicit context-exit commit can escape its callback
            # retry handler. Only an explicitly aborted transaction may replay;
            # an unknown acknowledgement, including dual labels, must escape.
            if (
                not exc.has_error_label("TransientTransactionError")
                or exc.has_error_label("UnknownTransactionCommitResult")
                or attempt + 1 >= attempts
                or clock() >= retry_deadline
            ):
                raise
