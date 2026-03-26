"""
Daily summary report task for PPAS.

Queries the SQLite database for today's task run statistics and posts a
formatted Embed to Discord.  Intended to be scheduled once per day
(e.g. 23:55 JST).

This task does **not** require a browser – it reads from the DB only.

Usage (from scheduler)::

    report = DailyReportTask(db=db_manager, notifier=notifier)
    await report.run()
"""
from __future__ import annotations

from datetime import datetime

from src.core.logger import get_logger
from src.services.db_manager import DBManager, DailySummary
from src.services.notifier import (
    COLOR_INFO,
    COLOR_SUCCESS,
    COLOR_WARNING,
    EmbedField,
    Notifier,
)

logger = get_logger(__name__)


class DailyReportTask:
    """Aggregate today's results from the DB and post a summary to Discord.

    Args:
        db:       Shared :class:`~src.services.db_manager.DBManager` instance.
        notifier: Shared :class:`~src.services.notifier.Notifier` instance.
    """

    def __init__(self, db: DBManager, notifier: Notifier) -> None:
        self._db = db
        self._notifier = notifier

    async def run(self) -> None:
        """Fetch today's stats and post them to Discord.

        Retrieves today's :class:`~src.services.db_manager.DailySummary`
        and the last 10 individual runs, then builds a colour-coded Embed:

        * Green  – all runs succeeded.
        * Orange – at least one failure.
        * Blue   – no runs recorded today.
        """
        today = datetime.utcnow().date()
        logger.info("Running daily report for %s", today)

        summary: DailySummary = self._db.get_daily_summary(today)
        recent_runs = self._db.get_recent_runs(limit=10)

        # Filter to today only
        todays_runs = [
            r for r in recent_runs
            if r.started_at.date() == today
        ]

        await self._notifier.send_embed(
            title=f"📊 デイリーレポート ({today})",
            description=_build_description(summary, todays_runs),
            color=_choose_color(summary),
            fields=_build_fields(summary, todays_runs),
            footer="PPAS Daily Report – UTC",
        )
        logger.info(
            "Daily report sent: total=%d pts, success=%d, failure=%d",
            summary.total_points,
            summary.success_count,
            summary.failure_count,
        )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _build_description(summary: DailySummary, todays_runs: list) -> str:
    if summary.success_count == 0 and summary.failure_count == 0:
        return "本日のタスク実行記録がありません。"
    lines = [
        f"**合計獲得ポイント: {summary.total_points:,} pt**",
        "",
        f"✅ 成功: {summary.success_count}件",
        f"❌ 失敗: {summary.failure_count}件",
        f"⏭ スキップ: {summary.skipped_count}件",
    ]
    return "\n".join(lines)


def _build_fields(summary: DailySummary, todays_runs: list) -> list[EmbedField]:
    fields: list[EmbedField] = []

    if not todays_runs:
        return fields

    # Individual task breakdown
    run_lines: list[str] = []
    for run in todays_runs:
        icon = {"success": "✅", "failure": "❌", "skipped": "⏭"}.get(run.status, "•")
        pts = f"+{run.points_earned:,}pt" if run.points_earned else ""
        run_lines.append(f"{icon} `{run.task_name}` {pts}")

    if run_lines:
        fields.append(
            EmbedField(
                name="本日のタスク実行履歴",
                value="\n".join(run_lines[:10]),  # Discord field cap
                inline=False,
            )
        )

    return fields


def _choose_color(summary: DailySummary) -> int:
    if summary.success_count == 0 and summary.failure_count == 0:
        return COLOR_INFO
    if summary.failure_count > 0:
        return COLOR_WARNING
    return COLOR_SUCCESS
