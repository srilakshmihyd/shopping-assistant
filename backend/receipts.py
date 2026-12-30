"""Checks the receipts that customers upload. This is its own program: python receipts.py

It was a part of the worker. But one receipt takes much longer than an order, so it has its own pods now:
many receipts can't slow down the orders, and Kubernetes adds pods when uploads wait (k8s/receipts.yaml).
"""

import asyncio
import signal

import agent_metrics
import uploads
from db import create_tables

AT_ONCE = 4  # one upload is mostly waiting for the locked room and for Qwen

stopping = asyncio.Event()


async def check_receipts():
    """One pair of hands: takes the next upload, checks it, and takes the next one."""
    while not stopping.is_set():
        try:
            upload = await asyncio.to_thread(uploads.take)
            if upload:
                with agent_metrics.UPLOADS_IN_HAND.track_inprogress():
                    await uploads.check(upload)
                continue
        except Exception as error:
            print(f"check_receipts failed: {type(error).__name__}", flush=True)
        try:
            await asyncio.wait_for(stopping.wait(), 2)
        except TimeoutError:
            pass


async def main():
    if not uploads.switched_on():
        raise SystemExit("EVIDENCE_BUCKET is missing.")
    create_tables()
    # KEDA looks at this number.
    agent_metrics.UPLOADS_WAITING.set_function(uploads.how_many)
    agent_metrics.start()
    # When Kubernetes stops this pod: finish the uploads in our hands, and take no new ones.
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, stopping.set)
    print("Receipts is running", flush=True)
    await asyncio.gather(*(check_receipts() for _ in range(AT_ONCE)))


if __name__ == "__main__":
    asyncio.run(main())
