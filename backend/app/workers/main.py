import asyncio
import sys

import procrastinate

from app.core.config import Settings, get_settings
from app.core.context import configure_logging
from app.workers.jobs import jobs


async def main(queues: list[str]) -> None:
    configure_logging()
    settings = get_settings()
    connector = procrastinate.PsycopgConnector(conninfo=settings.database_url.get_secret_value())
    with jobs.replace_connector(connector) as app:
        await _run(app, settings, queues)


async def _run(app: procrastinate.App, settings: Settings, queues: list[str]) -> None:
    async with app.open_async():
        await app.run_worker_async(
            queues=queues,
            # Most jobs wait for something outside. Terraform needs a lot of memory each time.
            concurrency=12 if "default" in queues else 1,
            fetch_job_polling_interval=2,
            update_heartbeat_interval=settings.worker_heartbeat_seconds,
            stalled_worker_timeout=settings.worker_stalled_seconds,
            shutdown_graceful_timeout=20,
            # Finished jobs are already described in the audit log. Keep failed ones.
            delete_jobs="successful",
        )


if __name__ == "__main__":
    # "terraform" is for the runner alone. It has the access that this work needs.
    asyncio.run(main(sys.argv[1:] or ["default"]))
