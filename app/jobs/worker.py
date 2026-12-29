"""RQ worker entrypoint for background image processing.

Run separately from the API server:
    rq worker --url redis://localhost:6379/0

Or via docker-compose worker service.
"""

import logging
import signal
import sys
import threading

from redis import Redis
from rq import Worker, Queue
from rq.scheduler import RQScheduler as Scheduler

from app.config import settings
from app.jobs.rq_queue import (
    recover_pending_jobs,
    recover_stuck_jobs,
    start_periodic_recovery,
    recover_jobs_ready_for_retry,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("worker")

QUEUE_NAME = "image_processing"

# Global stop event for periodic recovery thread
_stop_event = threading.Event()


def main():
    logger.info("Starting RQ worker for queue: %s", QUEUE_NAME)

    # Recovery 1: re-enqueue any jobs that were inserted into DB but never
    # enqueued to Redis (e.g., API crashed after DB insert before enqueue)
    recovered = recover_pending_jobs()
    if recovered:
        logger.info("Recovered %d previously unenqueued jobs: %s", len(recovered), recovered)

    # Recovery 2: mark stuck 'processing' jobs (crashed worker) back to pending
    stuck = recover_stuck_jobs()
    if stuck:
        logger.info("Recovered %d stuck jobs: %s", len(stuck), stuck)

    # Start periodic recovery thread for pending jobs that may be missed
    # by startup recovery (e.g., enqueue failure while worker is running)
    recovery_thread = threading.Thread(
        target=start_periodic_recovery,
        args=(_stop_event,),
        daemon=True,
        name="periodic-recovery",
    )
    recovery_thread.start()

    # Start RQ scheduler for delayed retries (exponential backoff).
    # RQ's built-in Retry mechanism (passed to queue.enqueue) already handles
    # delayed retries natively. The scheduler is a bonus; if it cannot run
    # in a thread (signal restrictions), retries still work via RQ Retry.
    try:
        redis_conn = Redis.from_url(settings.REDIS_URL)
        from rq import Queue as RQQueue
        scheduler = Scheduler(queues=[RQQueue(QUEUE_NAME, connection=redis_conn)], connection=redis_conn)
        scheduler_thread = threading.Thread(
            target=scheduler.work,
            daemon=True,
            name="rq-scheduler",
        )
        scheduler_thread.start()
        logger.info("RQ scheduler started for delayed retries")
    except Exception as exc:
        logger.warning("RQ scheduler could not start (retries still handled by RQ Retry): %s", exc)

    # Connect to Redis and start the worker
    queue = Queue(QUEUE_NAME, connection=redis_conn)
    worker = Worker([queue], connection=redis_conn)

    def shutdown(signum, frame):
        logger.info("Received signal %s, shutting down worker...", signum)
        _stop_event.set()
        sys.exit(0)

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)

    logger.info("Worker started. Waiting for jobs...")
    worker.work()


if __name__ == "__main__":
    main()
