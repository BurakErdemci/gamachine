"""Periodic compaction of finished helpers' private chat data."""
import asyncio
import logging
import os
import sys
import time

import chat_files
from agentic import subagents, turn_runner

logger = logging.getLogger(__name__)
RETENTION_SETTING = "subagent_retention_days"
# The day this rule reached the computer. Helpers from before it get the whole period from then on:
# an update must not delete steps the user never heard could go.
SINCE_SETTING = "subagent_retention_since"
RETENTION_OPTIONS = (7, 30, 90, 0)
START_DELAY_SECONDS = 180
SWEEP_INTERVAL_SECONDS = 6 * 60 * 60
MAX_COMPACTIONS = 50


def retention_days(value):
    return next((days for days in RETENTION_OPTIONS if str(days) == value), 30)


def _busy(parent, child):
    from routes.subagent_routes import _turn_in_flight

    return (turn_runner.busy(parent) or _turn_in_flight(parent)
            or subagents.cleanup_child_blocked(child))


def sweep_once(db, *, now=None):
    """Select candidates, then independently revalidate and compact each one."""
    now = time.time() if now is None else now
    days = retention_days(db.get_setting(RETENTION_SETTING))
    if not days:
        return 0

    removed = 0
    for agent, parent, child in db.subagent_cleanup_candidates(now, days, subagents.has_open_lane):
        if _busy(parent, child):
            continue
        compacted_child = db.compact_subagent(
            agent, now, subagents.has_open_lane, _busy, retention_days)
        if compacted_child is None:
            continue
        chat_files.remove_folders(db.db_path, [compacted_child])
        subagents.forget_progress(compacted_child)
        subagents.forget_released(compacted_child)
        removed += 1
        if removed == MAX_COMPACTIONS:
            break
    return removed


def mark_start(db, now=None):
    if db.get_setting(SINCE_SETTING) is None:
        db.set_setting(SINCE_SETTING, str(time.time() if now is None else now))


async def cleanup_loop(db):
    delay = START_DELAY_SECONDS
    while True:
        await asyncio.sleep(delay)
        try:
            mark_start(db)
            await asyncio.to_thread(sweep_once, db)
        except Exception:
            logger.exception("[subagents] retention sweep failed")
        delay = SWEEP_INTERVAL_SECONDS


def start_cleanup(db):
    if "pytest" in sys.modules or "PYTEST_CURRENT_TEST" in os.environ:
        return None
    return asyncio.create_task(cleanup_loop(db))
