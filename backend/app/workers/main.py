import asyncio

import procrastinate

from app.core.config import Settings, get_settings
from app.core.context import configure_logging
from app.workers.jobs import jobs


async def main() -> None:
    configure_logging()
    settings = get_settings()
    connector = procrastinate.PsycopgConnector(conninfo=settings.database_url.get_secret_value())
    with jobs.replace_connector(connector) as app:
        await _run(app, settings)


async def _run(app: procrastinate.App, settings: Settings) -> None:
    async with app.open_async():
        await app.run_worker_async(
            concurrency=12,  # most jobs wait for something outside
            fetch_job_polling_interval=2,
            update_heartbeat_interval=settings.worker_heartbeat_seconds,
            stalled_worker_timeout=settings.worker_stalled_seconds,
            shutdown_graceful_timeout=20,
            # Finished jobs are already described in the audit log. Keep failed ones.
            delete_jobs="successful",
        )


if __name__ == "__main__":
    asyncio.run(main())
