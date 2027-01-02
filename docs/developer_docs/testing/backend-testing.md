---
title: Backend Testing
sidebar_position: 3
---

<!--
Licensed to the Apache Software Foundation (ASF) under one
or more contributor license agreements.  See the NOTICE file
distributed with this work for additional information
regarding copyright ownership.  The ASF licenses this file
to you under the Apache License, Version 2.0 (the
"License"); you may not use this file except in compliance
with the License.  You may obtain a copy of the License at

  http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing,
software distributed under the License is distributed on an
"AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
KIND, either express or implied.  See the License for the
specific language governing permissions and limitations
under the License.
-->

# Backend Testing

🚧 **Coming Soon** 🚧

Complete guide for testing Superset's Python backend, APIs, and database interactions.

## Topics to be covered:

- Pytest configuration and fixtures
- Unit testing best practices
- Integration testing with databases
- API endpoint testing
- Mocking strategies and patterns
- Testing async operations with Celery
- Security testing guidelines
- Performance and load testing
- Test database setup and teardown
- Coverage requirements

## Quick Commands

```bash
# Run all backend tests
pytest

# Run specific test file
pytest tests/unit_tests/specific_test.py

# Run with coverage
pytest --cov=superset

# Run unit tests in parallel
pytest -n auto tests/unit_tests/

# Run only unit tests
pytest tests/unit_tests/

# Run only integration tests
pytest tests/integration_tests/
```

### Running the integration tests in parallel

The integration tests share a metadata database, Redis and a Celery worker,
so they can't simply be run with `pytest -n`. `scripts/python_tests.sh` sets
up the metadata database (`superset db upgrade`, `superset init`,
`superset load-test-users`) and then runs them, and with
`PYTEST_XDIST_WORKERS` it gives each pytest-xdist worker its own copy of
that database, its own examples database, its own cache key prefix and its
own Celery worker and queue. This only works with SQLite metadata and
examples databases, and needs Redis running (`REDIS_HOST`/`REDIS_PORT`):

```bash
export SUPERSET__SQLALCHEMY_DATABASE_URI="sqlite:///$PWD/.temp/superset.db?check_same_thread=true"
export SUPERSET__SQLALCHEMY_EXAMPLES_URI="sqlite:///$PWD/.temp/examples.db?check_same_thread=true"
PYTEST_XDIST_WORKERS=4 ./scripts/python_tests.sh
```

The script also exports `SUPERSET_XDIST_INTEGRATION=1` for that run. The
test config only does its per-worker setup when it sees that variable, so
`pytest -n` on its own (on `tests/unit_tests`, for instance) is not affected
by it. Each worker waits for its Celery worker to answer a ping before the
tests start; if that fails, the error names the worker's log
(`celery_gw0.log`, ... in the system temp directory).

With MySQL or PostgreSQL, leave `PYTEST_XDIST_WORKERS` unset and the script
runs the suite serially, as CI does; start a Celery worker yourself for the
tests that need one.

`XDIST_CELERY=0` skips starting the per-worker Celery workers. Each xdist
worker still sends its tasks to its own queue (`celery_gw0`, `celery_gw1`,
...), which nothing consumes then, so use it only for runs that leave out
the tests that wait on Celery (async queries, reports, `celery_tests.py`).

## Testing Alerts & Reports with Celery and MailHog

The Alerts & Reports feature relies on Celery for task scheduling and execution. To test it locally, you need Redis (message broker), Celery Beat (scheduler), a Celery Worker (executor), and an SMTP server to receive email notifications.

### Prerequisites

- Redis running on `localhost:6379`
- [MailHog](https://github.com/mailhog/MailHog) installed (a local SMTP server with a web UI for viewing caught emails)
- Playwright and Chromium installed, for report screenshots

### superset_config.py

Your `CeleryConfig` **must** include `beat_schedule`. When you define a custom `CeleryConfig` class in `superset_config.py`, it replaces the default entirely. If you omit `beat_schedule`, Celery Beat will start but never schedule any report tasks.

```python
from celery.schedules import crontab
from superset.tasks.types import ExecutorType

REDIS_HOST = "localhost"
REDIS_PORT = "6379"


class CeleryConfig:
    broker_url = f"redis://{REDIS_HOST}:{REDIS_PORT}/0"
    result_backend = f"redis://{REDIS_HOST}:{REDIS_PORT}/0"
    broker_connection_retry_on_startup = True
    imports = (
        "superset.sql_lab",
        "superset.tasks.scheduler",
        "superset.tasks.thumbnails",
        "superset.tasks.cache",
    )
    worker_prefetch_multiplier = 10
    task_acks_late = True
    beat_schedule = {
        "reports.scheduler": {
            "task": "reports.scheduler",
            "schedule": crontab(minute="*", hour="*"),
        },
        "reports.prune_log": {
            "task": "reports.prune_log",
            "schedule": crontab(minute=0, hour=0),
        },
    }


CELERY_CONFIG = CeleryConfig

# SMTP settings pointing to MailHog
SMTP_HOST = "localhost"
SMTP_PORT = 1025
SMTP_STARTTLS = False
SMTP_SSL = False
SMTP_USER = ""
SMTP_PASSWORD = ""
SMTP_MAIL_FROM = "superset@localhost"

# Must match where your frontend is running
WEBDRIVER_BASEURL = "http://localhost:9000/"

ALERT_REPORTS_EXECUTORS = [ExecutorType.EDITOR]

FEATURE_FLAGS = {
    "ALERT_REPORTS": True,
}
```

:::note
Do not include `"superset.tasks.async_queries"` in `CeleryConfig.imports` unless you need Global Async Queries. That module accesses `current_app.config` at import time and will crash the worker with a "Working outside of application context" error.
:::

### Starting the Services

Start MailHog, then Celery Beat and Worker in separate terminals:

```bash
# Terminal 1 - MailHog (SMTP on :1025, Web UI on :8025)
MailHog

# Terminal 2 - Celery Beat (scheduler)
celery --app=superset.tasks.celery_app:app beat --loglevel=info

# Terminal 3 - Celery Worker (executor)
celery --app=superset.tasks.celery_app:app worker --concurrency=1 --loglevel=info
```

Use `--concurrency=1` to limit resource usage on your dev machine.

### Verifying the Setup

1. **Beat** should log `Scheduler: Sending due task reports.scheduler (reports.scheduler)` once per minute
2. **Worker** should log `Scheduling alert <name> eta: <timestamp>` for each active report
3. Create a test report in **Settings > Alerts & Reports** with a `* * * * *` cron schedule
4. Check **http://localhost:8025** (MailHog web UI) for the email within 1-2 minutes

### Troubleshooting

| Problem                                                    | Solution                                                                                                              |
| ---------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------- |
| Beat shows no output                                       | Ensure `beat_schedule` is defined in your `CeleryConfig` and `--loglevel=info` is set                                 |
| "Report Schedule is still working, refusing to re-compute" | Previous executions are stuck. Reset with: `UPDATE report_schedule SET last_state = 'Not triggered' WHERE id = <id>;` |
| Task backlog overwhelming the worker                       | Flush Redis: `redis-cli FLUSHDB`, then restart Beat and Worker                                                        |
| Screenshot timeout                                         | Ensure your frontend dev server is running and `WEBDRIVER_BASEURL` matches its URL                                    |

---

_This documentation is under active development. Check back soon for updates!_
