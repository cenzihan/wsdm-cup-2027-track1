"""Track scoring weeks and gate model calls against recently verified grants."""

import json
import math
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from note_writer.openai_responses import ASTRA_ATTEMPT_RESERVE_TICKS, astra_organization

DAY_SECONDS = 86_400
WEEKLY_TARGET = 35
_WEEK_SECONDS = 7 * DAY_SECONDS
_WEEKS = 8
_REQUIRED_WEEKS = 6
_X_EPOCH_MS = 1288834974657
_GRANT_CHECK_SECONDS = DAY_SECONDS
# Keep a reserve for delays in provider usage reporting and reserve one more attempt before it starts.
_GRANT_RESERVE_USD = 5
_USD_TICKS = 10_000_000_000
_ESTIMATED_ATTEMPT_TICKS = 5_500_000_000  # $0.55


def note_timestamp(note_id: str) -> float:
    return ((int(note_id) >> 22) + _X_EPOCH_MS) / 1000


@dataclass(frozen=True)
class ScoringRun:
    starts_at: float
    grants_file: Path
    publication_cap: int = 10
    model_backend: str = "cursor"

    @property
    def ends_at(self) -> float:
        return self.starts_at + _WEEKS * _WEEK_SECONDS

    def week_index(self, now: float) -> int | None:
        if self.starts_at <= now < self.ends_at:
            return int((now - self.starts_at) // _WEEK_SECONDS)
        return None

    def totals(self, db: sqlite3.Connection) -> list[dict[str, int]]:
        weeks = [{"submitted": 0, "crh": 0, "crnh": 0, "pending": 0} for _ in range(_WEEKS)]
        rows = db.execute("SELECT note_id, rating_status FROM posts WHERE phase='submitted' AND note_id IS NOT NULL")
        for note_id, status in rows:
            if not note_id.isdigit():
                continue
            index = self.week_index(note_timestamp(note_id))
            if index is None:
                continue
            week = weeks[index]
            bucket = {"currently_rated_helpful": "crh",
                      "currently_rated_not_helpful": "crnh"}.get((status or "").casefold(), "pending")
            week["submitted"] += 1
            week[bucket] += 1
        return weeks

    def needed_per_day(self, index: int, week_count: int, now: float) -> int:
        remaining_days = max(1, (self.starts_at + (index + 1) * _WEEK_SECONDS - now) / DAY_SECONDS)
        return math.ceil(max(0, WEEKLY_TARGET - week_count) / remaining_days)

    def _remaining_publications(self, db: sqlite3.Connection, now: float, deadline: float) -> int:
        # Match the account-wide rolling cap. Unknown times keep a slot occupied.
        # If the cap was lowered, only the latest releases can free a usable slot.
        occupied = db.execute("""
            SELECT COALESCE(submit_started + :day, :deadline) AS reopens
            FROM posts WHERE phase IN ('submitting', 'submitted')
                AND (submit_started IS NULL OR submit_started >= :since)
            ORDER BY reopens DESC LIMIT :cap
            """, {"day": DAY_SECONDS, "deadline": deadline, "since": now - DAY_SECONDS,
                  "cap": self.publication_cap}).fetchall()

        def openings(first: float) -> int:
            return max(0, math.ceil((deadline - first) / DAY_SECONDS))

        free = self.publication_cap - len(occupied)
        return free * openings(now) + sum(openings(first) for (first,) in occupied)

    def pace(self, db: sqlite3.Connection, now: float, *,
             weeks: list[dict[str, int]] | None = None) -> dict[str, object]:
        """Report local capacity and Astra estimates without consulting X or billing."""
        if weeks is None:
            weeks = self.totals(db)
        at_target = sum(w["submitted"] >= WEEKLY_TARGET for w in weeks)
        index = self.week_index(now)
        shortfall = needed = maximum = None
        if index is not None:
            count = weeks[index]["submitted"]
            shortfall = max(0, WEEKLY_TARGET - count)
            needed = self.needed_per_day(index, count, now)
            deadline = self.starts_at + (index + 1) * _WEEK_SECONDS
            maximum = count + self._remaining_publications(db, now, deadline)

        attempts, unreported, estimate = db.execute("""
            SELECT COUNT(*), COUNT(*) - COUNT(cost), COALESCE(SUM(COALESCE(cost, :reserve)), 0)
            FROM (
                SELECT model_cost_ticks AS cost FROM posts
                WHERE model_backend='openai-verified' AND research_started BETWEEN :since AND :now
                UNION ALL
                SELECT previous_model_cost_ticks FROM posts
                WHERE previous_model_backend='openai-verified' AND previous_research_started BETWEEN :since AND :now
            )
            """, {"since": now - DAY_SECONDS, "now": now, "reserve": ASTRA_ATTEMPT_RESERVE_TICKS}).fetchone()
        # Count the last outcome per post separately from billable attempts.
        skipped = dict(db.execute("""
            SELECT COALESCE(outcome, 'unknown'), COUNT(*) FROM posts
            WHERE model_backend='openai-verified' AND phase='skipped'
              AND research_started BETWEEN ? AND ?
            GROUP BY COALESCE(outcome, 'unknown')
            """, (max(self.starts_at, now - DAY_SECONDS), now)))
        return {
            "astra_skipped_posts_24h": skipped,
            "week": index + 1 if index is not None else None, "weeks": weeks,
            "weekly_target": WEEKLY_TARGET, "weeks_at_target": at_target,
            "weeks_needed": max(0, _REQUIRED_WEEKS - at_target),
            "weekly_shortfall": shortfall, "needed_per_day": needed,
            "publication_cap": self.publication_cap, "local_weekly_max": maximum,
            "weekly_target_reachable": maximum >= WEEKLY_TARGET if maximum is not None else None,
            "astra_attempts_24h": attempts, "astra_unreported_24h": unreported,
            "astra_estimated_usd_24h": estimate / _USD_TICKS,
        }

    def grant_hold(self, db: sqlite3.Connection, now: float) -> str | None:
        if self.week_index(now) is None:
            return "before_scoring" if now < self.starts_at else "scoring_ended"
        astra = self.model_backend == "openai-verified"
        provider = "openai" if astra else "grok"
        metered = self.model_backend in ("xai-verified", "openai-verified")
        attempt_reserve = ASTRA_ATTEMPT_RESERVE_TICKS if astra else _ESTIMATED_ATTEMPT_TICKS
        try:
            lease = json.loads(self.grants_file.read_text(encoding="utf-8"))
            if astra and lease["openai_organization"] != astra_organization():
                return "grant_organization_mismatch"
            verified_at = datetime.fromisoformat(lease["verified_at"])
            if verified_at.tzinfo is None:
                return "grant_verification_unavailable"
            verified = verified_at.timestamp()
            model_gift = float(lease[f"{provider}_gift_usd"])
            x = float(lease["x_gift_usd"])
            model_prepaid = float(lease[f"{provider}_prepaid_usd"])
            x_prepaid = float(lease["x_prepaid_usd"])
            valid_until = verified + _GRANT_CHECK_SECONDS
            if metered and "grants_expire_at" in lease:
                expiry = datetime.fromisoformat(lease["grants_expire_at"])
                if expiry.tzinfo is None:
                    return "grant_verification_unavailable"
                valid_until = min(expiry.timestamp(), self.ends_at)
        except (OSError, KeyError, TypeError, ValueError, OverflowError):
            return "grant_verification_unavailable"
        if not (self.starts_at - _GRANT_CHECK_SECONDS <= verified <= now < valid_until):
            return "grant_verification_expired"
        if (lease.get("scoring_grants_confirmed") is not True or lease.get("auto_top_up_off") is not True
                or lease.get("model_backend") != self.model_backend
                or not math.isfinite(model_gift) or not math.isfinite(x)
                or model_gift <= _GRANT_RESERVE_USD or x <= 0
                or model_prepaid != 0 or x_prepaid != 0):
            return "grant_verification_insufficient"
        if metered and lease.get(f"{provider}_postpaid_limit_usd") != 0:
            return "grant_verification_insufficient"
        spent = db.execute("""
            SELECT COALESCE(SUM(COALESCE(model_cost_ticks, :estimate)), 0) FROM (
                SELECT CASE WHEN :metered THEN model_cost_ticks END AS model_cost_ticks
                    FROM posts WHERE research_started >= :verified
                    AND (model_backend IS NULL OR model_backend = :backend)
                UNION ALL
                SELECT CASE WHEN :metered THEN previous_model_cost_ticks END
                    FROM posts WHERE previous_research_started >= :verified
                    AND (previous_model_backend IS NULL OR previous_model_backend = :backend)
            )
            """, {"metered": metered, "estimate": attempt_reserve, "verified": verified,
                  "backend": self.model_backend}).fetchone()[0]
        available = round((model_gift - _GRANT_RESERVE_USD) * _USD_TICKS)
        return "grant_batch_limit" if available - spent < attempt_reserve else None
