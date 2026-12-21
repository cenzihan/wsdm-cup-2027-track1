"""Operate the Track 1 writer and reconcile its production notes with X."""

import json
import math
import os
import re
import sqlite3
import subprocess
import time
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlencode

import astra_trial
from cnapi.get_api_eligible_posts import get_posts_eligible_for_notes
from cnapi.submit_note import submit_note
from cnapi.xurl_util import interrupted_read_reason, run_xurl
from data_models import PostWithContext, ProposedMisleadingNote
from note_writer.openai_responses import ASTRA_MODEL
from note_writer.verified_writer import revise_verified_note
from note_writer.write_note import research_lead_keys, research_post_and_write_note
from scoring import DAY_SECONDS as _DAY_SECONDS
from scoring import WEEKLY_TARGET, ScoringRun, note_timestamp

_FRESHNESS_SECONDS = 8 * 60 * 60
_LATE_RESEARCH_SECONDS = 12 * 60 * 60
_REQUESTED_RESEARCH_SECONDS = 18 * 60 * 60
_ACTIVE_RESEARCH_SECONDS = 24 * 60 * 60
_HIGH_DEMAND_RESEARCH_SECONDS = 36 * 60 * 60
_RECENT_EXPOSURE_SECONDS = 5 * 60
_LATE_MIN_IMPRESSIONS_PER_MINUTE = 300
_ACTIVE_IMPRESSIONS_PER_MINUTE = 1_000
_STATUS_INTERVAL = 10 * 60
_UNCONFIRMED_GRACE_SECONDS = 15 * 60
_LINK_OR_HANDLE = re.compile(r"https?://\S+|(?<!\w)@[\w]+", re.IGNORECASE)
_EVIDENCE_RETRY_ELIGIBILITY = """
    phase='skipped' AND note_id IS NULL
    AND outcome IN ('research_inconclusive', 'no_verified_source', 'no_independent_corroboration', 'token_count_interrupted')
    AND research_started IS NOT NULL AND previous_research_started IS NULL
    AND submit_started IS NULL AND claim_opinion_score IS NULL
"""
_ASTRA_RETRY_ELIGIBILITY = f"""
    {_EVIDENCE_RETRY_ELIGIBILITY}
    AND (model_backend IS NULL OR model_backend != 'openai-verified')
"""
_VIDEO_RETRY_ELIGIBILITY = f"{_EVIDENCE_RETRY_ELIGIBILITY} AND media_input='video_unavailable'"


def _log(event: str, **fields) -> None:
    print(json.dumps({"time": datetime.now(UTC).isoformat(), "event": event, **fields}), flush=True)


def _age(item: PostWithContext) -> float:
    return (datetime.now(UTC) - item.post.created_at).total_seconds()


def _priority(item: PostWithContext, impressions_per_minute: float = 0) -> float:
    post = item.post
    # Follower count is a weaker proxy for reach than actual impressions or engagement.
    reach = (math.log1p(post.impressions) + 0.7 * math.log1p(post.likes)
             + 0.7 * math.log1p(post.reposts) + 0.25 * math.log1p(post.author_followers))
    has_research_leads = bool(item.suggested_source_links_with_counts)
    has_note_requests = bool(item.note_request_suggestions)
    factual_lead = any(char.isdecimal() for char in _LINK_OR_HANDLE.sub("", post.text))
    return (reach + 1.4 * math.log1p(impressions_per_minute)
            + 1.5 * has_research_leads + 0.6 * has_note_requests + 0.8 * factual_lead + 0.8 * bool(post.media)
            - 2 * max(0, _age(item)) / _FRESHNESS_SECONDS)


def _read_written_notes() -> list[dict]:
    params = {"test_mode": "false", "max_results": 100, "note.fields": "id,info,status,scoring_status"}
    notes = []
    seen_tokens = set()
    while True:
        response = run_xurl(["xurl", f"/2/notes/search/notes_written?{urlencode(params)}"], retry_read=True)
        data = response.get("data")
        meta = response.get("meta") or {}
        if response.get("errors") or (not isinstance(data, list) and meta.get("result_count") != 0):
            raise RuntimeError("X could not list production notes.")
        notes.extend(data or [])
        token = meta.get("next_token")
        if not token:
            return notes
        if token in seen_tokens:
            raise RuntimeError("X repeated a production notes page.")
        seen_tokens.add(token)
        params["pagination_token"] = token


def _remaining_write_quota() -> int:
    response = run_xurl(["xurl", "/2/notes/quota"], retry_read=True)
    data = response.get("data") or {}
    can_write = data.get("can_write_notes")
    remaining = data.get("remaining_quota")
    if type(can_write) is not bool or type(remaining) is not int or remaining < 0:
        raise RuntimeError("X did not return the writer's current quota.")
    return remaining if can_write else 0


def _claim_opinion_score(note: ProposedMisleadingNote) -> float | None:
    payload = json.dumps({"post_id": note.post_id, "note_text": note.note_text})
    try:
        response = run_xurl(["xurl", "-X", "POST", "/2/notes/evaluate", "-d", payload])
    except (subprocess.SubprocessError, OSError, ValueError) as error:
        _log("claim_opinion_unavailable", post_id=note.post_id, **_submission_problem(error))
        return None
    score = (response.get("data") or {}).get("claim_opinion_score")
    if type(score) not in (int, float) or not math.isfinite(score):
        _log("claim_opinion_unavailable", post_id=note.post_id)
        return None
    return score


def _sync_status(db: sqlite3.Connection, *, resume_after_unconfirmed: bool = False) -> None:
    for note in _read_written_notes():
        note_id = str(note["id"])
        info = note.get("info") or {}
        post_id = str(info.get("post_id") or "")
        if not post_id or not note_id.isdigit():
            continue
        status = info.get("rating_status") or note.get("status") or "NO_STATUS_RETURNED"
        scoring = note.get("scoring_status") or {}
        details = json.dumps(scoring.get("rating_counts_per_model") or [], sort_keys=True)
        row = db.execute("SELECT rating_status, rating_details FROM posts WHERE post_id=?", (post_id,)).fetchone()
        with db:
            if row is None or row[0] != status:
                db.execute("INSERT INTO rating_history VALUES (?, ?, ?)", (note_id, time.time(), status))
            db.execute("""
                INSERT INTO posts (post_id, phase, note_id, rating_status, rating_details, submit_started)
                VALUES (?, 'submitted', ?, ?, ?, ?)
                ON CONFLICT(post_id) DO UPDATE SET phase='submitted', note_id=excluded.note_id,
                    rating_status=excluded.rating_status, rating_details=excluded.rating_details,
                    outcome=CASE WHEN posts.phase IN ('submitting', 'submission_unresolved')
                                 THEN 'submitted' ELSE posts.outcome END,
                    submit_started=COALESCE(posts.submit_started, excluded.submit_started)
                """, (post_id, note_id, status, details, note_timestamp(note_id)))
        if row != (status, details):
            _log("rating", note_id=note_id, status=status, rating_counts=json.loads(details))

    if resume_after_unconfirmed:
        # A complete read showed no note for these posts. Keep their dedupe rows.
        with db:
            unresolved = db.execute("""
                UPDATE posts SET phase='submission_unresolved', outcome='submission_not_found'
                WHERE phase='submitting' AND submit_started < ?
                RETURNING post_id
                """, (time.time() - _UNCONFIRMED_GRACE_SECONDS,)).fetchall()
        for (post_id,) in unresolved:
            _log("submission_not_found", post_id=post_id)


def _submission_problem(error: Exception) -> dict:
    if not isinstance(error, subprocess.CalledProcessError):
        return {}
    try:
        response = json.loads(error.stdout or "{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        return {}
    if not isinstance(response, dict):
        return {}
    result = {}
    kind = str(response.get("type", "")).rsplit("/", 1)[-1]
    if re.fullmatch(r"[a-z0-9-]{1,80}", kind):
        result["api_problem"] = kind
    title = str(response.get("title", ""))
    if re.fullmatch(r"[A-Za-z0-9 .'-]{1,100}", title):
        result["api_title"] = title
    status = response.get("status")
    if type(status) is int and 400 <= status <= 599:
        result["http_status"] = status
    # X can use the same Forbidden title for several outcomes. Retain
    # coarse diagnostic signals only, never a detail string or note body.
    detail = response.get("detail")
    if isinstance(detail, str) and (status == 403 or title == "Forbidden"):
        for category, pattern in (
            ("quota", r"\b(quota|rate limit|daily limit)\b"),
            ("duplicate", r"\b(duplicate|already (?:submitted|written|proposed))\b"),
            ("post_eligibility", r"\b(post|tweet)\b.{0,60}\b(ineligible|not eligible|deleted|unavailable)\b"),
            ("permission", r"\b(permission|permissions|scope|not authorized)\b"),
        ):
            if re.search(pattern, detail, re.IGNORECASE):
                result["forbidden_hint"] = category
                break
    errors = response.get("errors")
    if isinstance(errors, list):
        fields = {field for entry in errors
                  if isinstance(entry, dict) and isinstance(entry.get("parameters"), dict)
                  for field in entry["parameters"] if re.fullmatch(r"[a-zA-Z0-9_.]{1,60}", field)}
        if fields:
            result["api_fields"] = sorted(fields)
    return result


def _usage(db: sqlite3.Connection, *, window_start: float | None,
           research_since: float | None, scoring: ScoringRun | None = None) -> tuple[int, int, int]:
    # Only the research allowance is provider-specific. Publication limits remain account-wide.
    backend = scoring.model_backend if scoring and scoring.model_backend == "openai-verified" else None
    return db.execute("""
        SELECT COUNT(CASE WHEN research_started >= :window AND (:backend IS NULL OR model_backend=:backend) THEN 1 END)
            + COUNT(CASE WHEN previous_research_started >= :window
                         AND (:backend IS NULL OR previous_model_backend=:backend) THEN 1 END),
            COUNT(CASE WHEN phase IN ('submitted', 'submitting', 'researching') THEN 1 END),
            COUNT(CASE WHEN research_started >= :since THEN 1 END)
            + COUNT(CASE WHEN previous_research_started >= :since THEN 1 END)
        FROM posts
        """, {"window": window_start or 0, "since": research_since or 0, "backend": backend}).fetchone()


def _daily_publications(db: sqlite3.Connection, now: float) -> int:
    return db.execute("""
        SELECT COUNT(*) FROM posts
        WHERE phase IN ('submitting', 'submitted') AND (submit_started IS NULL OR submit_started >= ?)
        """, (now - _DAY_SECONDS,)).fetchone()[0]


def _reserve(db: sqlite3.Connection, post_id: str, research_limit: int, submission_limit: int | None,
             *, from_initial_feed: bool = False, rolling: bool = False,
             research_since: float | None = None, research_total: int | None = None,
             cutoff: float | None = None, submissions_per_day: int | None = None,
             scoring: ScoringRun | None = None, retry_with_preview: bool = False,
             lead_snapshot: str | None = None, previous_leads: str | None = None,
             retry_with_astra: bool = False) -> bool:
    with db:
        db.execute("BEGIN IMMEDIATE")
        now = time.time()
        researched, used, session_researched = _usage(
            db, window_start=now - _DAY_SECONDS if rolling else None, research_since=research_since, scoring=scoring)
        if (researched >= research_limit or (submission_limit is not None and used >= submission_limit)
                or (research_total is not None and session_researched >= research_total)
                or (cutoff is not None and now >= cutoff)
                or (scoring is not None and scoring.grant_hold(db, now) is not None)):
            return False
        if submissions_per_day is not None and _daily_publications(db, now) >= submissions_per_day:
            return False
        backend = scoring.model_backend if scoring else os.getenv("NOTE_WRITER_BACKEND")
        if retry_with_preview or previous_leads is not None or retry_with_astra:
            params = (now, lead_snapshot, backend, post_id)
            if retry_with_astra:
                if not scoring or backend != "openai-verified":
                    return False
                retry_rule = _ASTRA_RETRY_ELIGIBILITY
            elif retry_with_preview:
                retry_rule = _VIDEO_RETRY_ELIGIBILITY
            else:
                retry_rule = f"{_EVIDENCE_RETRY_ELIGIBILITY} AND research_leads=?"
                params += (previous_leads,)
            result = db.execute(f"""
                UPDATE posts SET phase='researching', previous_research_started=research_started,
                    previous_model_cost_ticks=model_cost_ticks, research_started=?, model_cost_ticks=NULL,
                    research_leads=?, previous_model_backend=model_backend, model_backend=?
                WHERE post_id=? AND {retry_rule}
                """, params)
            return result.rowcount == 1
        if from_initial_feed:
            if used:
                return False
            result = db.execute("""
                UPDATE posts SET phase='researching', research_started=?, research_leads=?, model_backend=?
                WHERE post_id=? AND phase='initial_snapshot'
                """, (now, lead_snapshot, backend, post_id))
            return result.rowcount == 1
        result = db.execute("""
            INSERT OR IGNORE INTO posts (post_id, phase, research_started, research_leads, model_backend)
            VALUES (?, 'researching', ?, ?, ?)
            """, (post_id, now, lead_snapshot, backend))
        return result.rowcount == 1


def _process(db: sqlite3.Connection, item: PostWithContext, *, max_age_seconds: int = _FRESHNESS_SECONDS,
             cutoff: float | None = None, evaluate: bool = False) -> bool:
    """Return whether a publication request was attempted, including uncertain writes."""
    post_id = item.post.post_id
    start = time.monotonic()
    result = research_post_and_write_note(item, review_draft=evaluate)
    elapsed = round(time.monotonic() - start, 1)
    reason = result.reason_code or ("research_error" if result.error else None)
    if result.model_cost_ticks is not None:
        with db:
            db.execute("UPDATE posts SET model_cost_ticks=? WHERE post_id=?", (result.model_cost_ticks, post_id))
        _log("model_usage", post_id=post_id, cost_in_usd_ticks=result.model_cost_ticks)
    if result.quote_rejections:
        _log("quote_rejections", post_id=post_id, counts=result.quote_rejections)
    if result.draft_review:
        _log("draft_review", post_id=post_id, outcome=result.draft_review)

    def record(phase: str, outcome: str | None) -> None:
        with db:
            db.execute("UPDATE posts SET phase=?, outcome=?, research_seconds=?, evidence_count=?, media_input=? WHERE post_id=?",
                       (phase, outcome, elapsed, result.evidence_count, result.media_input, post_id))

    if result.note is None:
        record("skipped", reason or "no_note")
        category = result.error if result.error and re.fullmatch(r"[a-zA-Z0-9_]{1,64}", result.error) else None
        _log("skipped", post_id=post_id, reason=reason, detail=result.refusal, error_type=category,
             research_seconds=elapsed, media_input=result.media_input)
        return False
    trial_since = None
    if evaluate:
        # Review failures can leave the original draft available for diagnostics only.
        if result.draft_review not in ("kept", "revised") or result.evidence_count < 1:
            reason = "missing_verified_evidence" if result.evidence_count < 1 else "draft_review_incomplete"
            record("skipped", reason)
            _log("skipped", post_id=post_id, reason=reason)
            return False
        score = _claim_opinion_score(result.note)
        if score is None:
            record("skipped", "claim_opinion_unavailable")
            return False
        total = result.model_cost_ticks
        if score <= 0 and result.revision_context and result.model_cost_ticks is not None:
            # Reserve the full attempt until the additional usage has been reconciled.
            with db:
                db.execute("UPDATE posts SET model_cost_ticks=NULL WHERE post_id=?", (post_id,))
            reasons = []
            revised, total = revise_verified_note(result.revision_context, result.note.note_text,
                                                  result.model_cost_ticks, report=reasons.append)
            with db:
                db.execute("UPDATE posts SET model_cost_ticks=? WHERE post_id=?", (total, post_id))
            _log("revision", post_id=post_id, first_score=score, revised=bool(revised),
                 outcome=next(iter(reasons), None), total_cost_ticks=total)
            elapsed = round(time.monotonic() - start, 1)
            if revised:
                result.note = result.note.model_copy(update={"note_text": revised})
                score = _claim_opinion_score(result.note)
                if score is None:
                    record("skipped", "claim_opinion_unavailable")
                    return False
        with db:
            db.execute("UPDATE posts SET claim_opinion_score=? WHERE post_id=?", (score, post_id))
        _log("claim_opinion", post_id=post_id, score=score)
        if score <= 0:
            trial_since = astra_trial.enabled_since()
            if (trial_since is None or score < astra_trial.MIN_SCORE or total is None
                    or not result.revision_context):
                record("skipped", "claim_opinion_nonpositive")
                return False
            hold = astra_trial.candidate_hold(db, post_id, trial_since, time.time())
            if not hold:
                with db:
                    db.execute("UPDATE posts SET model_cost_ticks=NULL WHERE post_id=?", (post_id,))
                hold, cost = astra_trial.independently_review(result.revision_context, result.note.note_text, total)
                with db:
                    db.execute("UPDATE posts SET model_cost_ticks=? WHERE post_id=?", (cost, post_id))
                _log("trial_review", post_id=post_id, decision=hold or "approved", total_cost_ticks=cost)
            if not hold:
                # A stale local rating must never authorize a new trial submission.
                try:
                    _sync_status(db)
                    if _remaining_write_quota() < 1:
                        hold = "trial_no_quota"
                except (subprocess.SubprocessError, OSError, ValueError, RuntimeError):
                    hold = "trial_status_unavailable"
            if hold:
                _log("trial_skipped", post_id=post_id, reason=hold)
                with db:
                    db.execute("UPDATE posts SET phase='skipped',outcome=? WHERE post_id=? AND phase='researching'",
                               (hold, post_id))
                return False
            elapsed = round(time.monotonic() - start, 1)
    if not 0 <= _age(item) <= max_age_seconds:
        record("skipped", "aged_out")
        _log("aged_out", post_id=post_id)
        return False
    if cutoff is not None and time.time() >= cutoff:
        record("skipped", "submission_window_ended")
        return False

    with db:
        db.execute("BEGIN IMMEDIATE")
        now = time.time()
        if trial_since is not None:
            hold = astra_trial.candidate_hold(db, post_id, trial_since, now)
            if hold:
                db.execute("UPDATE posts SET phase='skipped', outcome=? WHERE post_id=? AND phase='researching'",
                           (hold, post_id))
                _log("trial_skipped", post_id=post_id, reason=hold)
                return False
        # Reserve before the network write. Even an ambiguous response consumes the trial slot.
        db.execute("""UPDATE posts SET phase='submitting', submit_started=?, research_seconds=?,
                      evidence_count=?, media_input=?, trial_started=? WHERE post_id=?""",
                   (now, elapsed, result.evidence_count, result.media_input, now if trial_since is not None else None,
                    post_id))
    try:
        response = submit_note(result.note, test_mode=False)
        note_id = str((response.get("data") or {}).get("id") or "")
        if not note_id.isdigit():
            raise RuntimeError(str(response.get("title") or "No Note ID"))
    except (subprocess.SubprocessError, RuntimeError, ValueError, OSError) as error:
        # Keep the reservation for ambiguous writes. Reconcile by post ID on the next read.
        record("submitting", "submission_unconfirmed")
        _log("submission_unconfirmed", post_id=post_id, error_type=type(error).__name__, **_submission_problem(error))
        return True
    with db:
        db.execute("UPDATE posts SET phase='submitted', note_id=?, outcome='submitted' WHERE post_id=?", (note_id, post_id))
    _log("submitted", post_id=post_id, note_id=note_id, trial=trial_since is not None, research_seconds=elapsed,
         evidence_count=result.evidence_count, media_input=result.media_input)
    return True


def _feed_growth(db: sqlite3.Connection, posts: list[PostWithContext]) -> dict[str, float]:
    now = time.time()
    previous = {post_id: (impressions, observed)
                for post_id, impressions, observed in db.execute("SELECT * FROM feed_exposure")}
    current = [(item.post.post_id, item.post.impressions, now) for item in posts]
    with db:
        db.execute("DELETE FROM feed_exposure WHERE observed < ?", (now - _FRESHNESS_SECONDS,))
        db.executemany("""
            INSERT INTO feed_exposure VALUES (?, ?, ?)
            ON CONFLICT(post_id) DO UPDATE SET impressions=excluded.impressions, observed=excluded.observed
            """, current)
    return {post_id: max(0, impressions - previous[post_id][0]) * 60 / (now - previous[post_id][1])
            for post_id, impressions, _ in current
            if post_id in previous and 60 <= now - previous[post_id][1] <= _RECENT_EXPOSURE_SECONDS}


def _poll(db: sqlite3.Connection, size: int, research_limit: int, submission_limit: int | None,
          *, allow_recent_startup: bool = False, rolling: bool = False,
          research_since: float | None = None, research_total: int | None = None,
          cutoff: float | None = None, report_status: bool = True, submissions_per_day: int | None = None,
          scoring: ScoringRun | None = None) -> None:
    now = time.time()
    below_weekly_target = False
    if scoring is not None:
        week = scoring.week_index(now)
        hold = scoring.grant_hold(db, now)
        submissions_per_day = scoring.publication_cap
        if week is not None or report_status:
            weeks = scoring.totals(db)
            if week is not None:
                week_count = weeks[week]["submitted"]
                below_weekly_target = week_count < WEEKLY_TARGET
            if report_status:
                since = astra_trial.enabled_since()
                trial = (astra_trial.trial_hold(db, since, now) or "ready") if since is not None else "off"
                _log("scoring_progress", hold=hold, trial=trial, **scoring.pace(db, now, weeks=weeks))
        if hold:
            return
    researched, used, session = _usage(db, window_start=now - _DAY_SECONDS if rolling else None,
                                      research_since=research_since, scoring=scoring)
    if (researched >= research_limit
            or (submissions_per_day is not None and _daily_publications(db, now) >= submissions_per_day)
            or (submission_limit is not None and used >= submission_limit)
            or (research_total is not None and session >= research_total)
            or (cutoff is not None and now >= cutoff)):
        if report_status:
            _log("ratings_only", publication_slots_used=used, research_used=researched,
                 session_research=session if research_total else None)
        return
    if scoring:
        posts = get_posts_eligible_for_notes(max_results=size, test_mode=False, pages=2, allow_partial=True)
    else:
        posts = get_posts_eligible_for_notes(max_results=size, test_mode=False, pages=1)
    growth = _feed_growth(db, posts)
    if not db.execute("SELECT 1 FROM run WHERE initial_snapshot=1").fetchone():
        with db:
            db.executemany("INSERT OR IGNORE INTO posts (post_id, phase) VALUES (?, 'initial_snapshot')",
                           ((item.post.post_id,) for item in posts))
            db.execute("INSERT OR IGNORE INTO run (initial_snapshot) VALUES (1)")
        _log("initial_feed", candidate_count=len(posts))
        return

    fresh, late, requested = [], [], []
    late_age_limits: dict[str, int] = {}
    filtered = {"sensitive": 0, "stale": 0, "no_claim_material": 0}
    for item in posts:
        related = (item.post, item.quoted_post, item.in_reply_to_post)
        if any(post and post.possibly_sensitive for post in related):
            filtered["sensitive"] += 1
            continue
        age = _age(item)
        age_limit = _FRESHNESS_SECONDS
        impressions_per_minute = growth.get(item.post.post_id, 0)
        if below_weekly_target and age > _FRESHNESS_SECONDS and impressions_per_minute >= _LATE_MIN_IMPRESSIONS_PER_MINUTE:
            if age <= _REQUESTED_RESEARCH_SECONDS and item.note_request_suggestions:
                age_limit = _REQUESTED_RESEARCH_SECONDS
            elif age <= _LATE_RESEARCH_SECONDS and (item.suggested_source_links_with_counts or item.post.external_links):
                age_limit = _LATE_RESEARCH_SECONDS
            elif (age <= _HIGH_DEMAND_RESEARCH_SECONDS and item.note_request_suggestions
                  and impressions_per_minute >= _ACTIVE_IMPRESSIONS_PER_MINUTE):
                age_limit = _HIGH_DEMAND_RESEARCH_SECONDS
            elif age <= _ACTIVE_RESEARCH_SECONDS and impressions_per_minute >= _ACTIVE_IMPRESSIONS_PER_MINUTE:
                age_limit = _ACTIVE_RESEARCH_SECONDS
        # Only use this queue after fresh and rapidly growing posts. Requests are leads, never evidence.
        requested_backlog = (below_weekly_target and _FRESHNESS_SECONDS < age <= _HIGH_DEMAND_RESEARCH_SECONDS
                             and age_limit == _FRESHNESS_SECONDS and item.note_request_suggestions
                             and (item.suggested_source_links_with_counts or item.post.external_links
                                  or age <= _ACTIVE_RESEARCH_SECONDS))
        if requested_backlog:
            age_limit = _HIGH_DEMAND_RESEARCH_SECONDS if age > _ACTIVE_RESEARCH_SECONDS else _ACTIVE_RESEARCH_SECONDS
        if not 0 <= age <= age_limit:
            filtered["stale"] += 1
            continue
        if not item.post.media and not any(c.isalnum() for c in _LINK_OR_HANDLE.sub("", item.post.text)):
            filtered["no_claim_material"] += 1
            continue
        if requested_backlog:
            requested.append(item)
            late_age_limits[item.post.post_id] = age_limit
        elif age_limit == _FRESHNESS_SECONDS:
            fresh.append(item)
        else:
            late.append(item)
            late_age_limits[item.post.post_id] = age_limit
    phases = dict(db.execute("SELECT post_id, phase FROM posts"))
    new = [item for item in fresh if item.post.post_id not in phases]
    backlog_trial = allow_recent_startup and not new and not any(
        phase in {"submitted", "submitting", "researching"} for phase in phases.values()
    )
    fallback = [item for item in late if item.post.post_id not in phases] if not new and not backlog_trial else []
    candidates = list(fresh if backlog_trial else new or fallback)
    new_lead_retries: dict[str, str] = {}
    if below_weekly_target and not candidates:
        previous_snapshots = dict(db.execute(f"""
            SELECT post_id, research_leads FROM posts WHERE {_EVIDENCE_RETRY_ELIGIBILITY}
            """))
        baselines = []
        for item in fresh + late:
            post_id = item.post.post_id
            if post_id not in previous_snapshots:
                continue
            leads = research_lead_keys(item)
            previous_leads = previous_snapshots[post_id]
            if previous_leads is None:
                baselines.append((json.dumps(sorted(leads)), post_id))
            elif leads.difference(json.loads(previous_leads)):
                candidates.append(item)
                new_lead_retries[post_id] = previous_leads
        if baselines:
            with db:
                db.executemany("UPDATE posts SET research_leads=? WHERE post_id=? AND research_leads IS NULL",
                               baselines)
    retry_with_preview = below_weekly_target and not candidates
    if retry_with_preview:
        eligible = {row[0] for row in db.execute(f"SELECT post_id FROM posts WHERE {_VIDEO_RETRY_ELIGIBILITY}")}
        candidates = [item for item in fresh if item.post.post_id in eligible and any(
            media.media_type in {"video", "animated_gif"} and media.preview_image_url for media in item.post.media
        )]
    preview_count = len(candidates) if retry_with_preview else 0
    astra_retry_count = 0
    if not candidates and below_weekly_target and scoring and scoring.model_backend == "openai-verified":
        # A different search engine can recover missing evidence. Never revisit a scored or submitted draft.
        eligible = {row[0] for row in db.execute(f"SELECT post_id FROM posts WHERE {_ASTRA_RETRY_ELIGIBILITY}")}
        candidates = [item for item in fresh + late if item.post.post_id in eligible
                      and late_age_limits.get(item.post.post_id, 0) <= _REQUESTED_RESEARCH_SECONDS
                      and (item.note_request_suggestions or item.suggested_source_links_with_counts
                           or item.post.external_links)]
        retry_with_preview = False
        astra_retry_count = len(candidates)
    requested_count = 0
    if not candidates and requested:
        candidates = [item for item in requested if item.post.post_id not in phases]
        retry_with_preview = False
        requested_count = len(candidates)
    delayed_count = 0
    if (not candidates and below_weekly_target and scoring and scoring.model_backend == "openai-verified"
            and research_limit - researched > 20):
        # A primary record can become available after a breaking story. Never replay a write
        # or a failed generation. Leave the last twenty research slots for other work.
        delayed = dict(db.execute(f"""
            SELECT post_id, research_leads FROM posts WHERE {_EVIDENCE_RETRY_ELIGIBILITY}
              AND model_backend='openai-verified' AND research_leads IS NOT NULL
              AND ((outcome='token_count_interrupted' AND research_started<=?)
                   OR (outcome IN ('no_verified_source','no_independent_corroboration')
                       AND research_started<=?))
            """, (now - 10 * 60, now - 2 * 3600)))
        candidates = [item for item in fresh + late + requested if item.post.post_id in delayed
                      and _age(item) <= _ACTIVE_RESEARCH_SECONDS
                      and (item.note_request_suggestions or item.suggested_source_links_with_counts
                           or item.post.external_links or growth.get(item.post.post_id, 0) >= _LATE_MIN_IMPRESSIONS_PER_MINUTE)]
        new_lead_retries = {item.post.post_id: delayed[item.post.post_id] for item in candidates}
        retry_with_preview = False
        delayed_count = len(candidates)
    x_slots = _remaining_write_quota() if scoring and candidates else None
    if x_slots == 0:
        if report_status:
            _log("x_quota_hold", remaining_quota=x_slots)
        return
    candidates.sort(key=lambda item: (late_age_limits.get(item.post.post_id, _FRESHNESS_SECONDS) <= _REQUESTED_RESEARCH_SECONDS,
                                      _priority(item, growth.get(item.post.post_id, 0))), reverse=True)
    if delayed_count:
        candidates = candidates[:1]
    attempts = 0
    for item in candidates:
        post_id = item.post.post_id
        lead_snapshot = json.dumps(sorted(research_lead_keys(item))) if scoring else None
        if _reserve(db, post_id, research_limit, submission_limit, from_initial_feed=backlog_trial,
                    rolling=rolling, research_since=research_since, research_total=research_total, cutoff=cutoff,
                    submissions_per_day=submissions_per_day, scoring=scoring,
                    retry_with_preview=retry_with_preview, lead_snapshot=lead_snapshot,
                    previous_leads=new_lead_retries.get(post_id), retry_with_astra=bool(astra_retry_count)):
            age_limit = late_age_limits.get(post_id, _FRESHNESS_SECONDS)
            write_attempted = _process(db, item, max_age_seconds=age_limit, cutoff=cutoff, evaluate=scoring is not None)
            attempts += 1
            if x_slots is not None and write_attempted:
                x_slots -= 1
                if x_slots == 0:
                    break
            if rolling and attempts >= 2:
                break

    counts = dict(db.execute("SELECT phase, COUNT(*) FROM posts GROUP BY phase"))
    now = time.time()
    researched, used, session = _usage(db, window_start=now - _DAY_SECONDS if rolling else None,
                                      research_since=research_since, scoring=scoring)
    _log("poll", candidate_count=len(posts), fresh_candidates=len(new), late_candidates=len(fallback),
         high_demand_late_candidates=sum(late_age_limits[item.post.post_id] > _REQUESTED_RESEARCH_SECONDS
                                         for item in fallback),
         preview_retry_candidates=preview_count, requested_backlog_candidates=requested_count,
         new_lead_retry_candidates=len(new_lead_retries) - delayed_count, astra_retry_candidates=astra_retry_count,
         delayed_evidence_candidates=delayed_count,
         checked=attempts, filtered=filtered,
         counts=counts, research_used=researched, research_limit=research_limit, publication_slots_used=used,
         session_research=session if research_total else None,
         research_window_closed=cutoff is not None and now >= cutoff)


def _initialize(db: sqlite3.Connection) -> None:
    db.executescript("""
            CREATE TABLE IF NOT EXISTS run (initial_snapshot INTEGER PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS posts (
                post_id TEXT PRIMARY KEY, phase TEXT NOT NULL, research_started REAL,
                note_id TEXT, rating_status TEXT, rating_details TEXT
            );
            CREATE TABLE IF NOT EXISTS feed_exposure (
                post_id TEXT PRIMARY KEY, impressions INTEGER NOT NULL, observed REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS rating_history (
                note_id TEXT NOT NULL, observed REAL NOT NULL, status TEXT NOT NULL
            );
        """)
    with db:
        db.execute("BEGIN IMMEDIATE")
        columns = {row[1] for row in db.execute("PRAGMA table_info(posts)")}
        for column, data_type in (
            ("submit_started", "REAL"), ("trial_started", "REAL"), ("outcome", "TEXT"), ("research_seconds", "REAL"),
            ("evidence_count", "INTEGER"), ("media_input", "TEXT"), ("claim_opinion_score", "REAL"),
            ("model_cost_ticks", "INTEGER"), ("previous_research_started", "REAL"), ("previous_model_cost_ticks", "INTEGER"),
            ("research_leads", "TEXT"),
            ("model_backend", "TEXT"), ("previous_model_backend", "TEXT"),
        ):
            if column not in columns:
                db.execute(f"ALTER TABLE posts ADD COLUMN {column} {data_type}")


@contextmanager
def _single_worker(path: Path):
    with path.open("a+b") as lock:
        lock.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise RuntimeError("The production writer is already running.") from error
        yield


def run_live(*, size: int, interval: int, research_limit: int, submission_limit: int | None,
             allow_recent_startup: bool = False, rolling: bool = False,
             research_since: float | None = None, research_total: int | None = None,
             cutoff: float | None = None, submissions_per_day: int | None = None,
             resume_after_unconfirmed: bool = False, scoring: ScoringRun | None = None) -> None:
    state_dir = Path(os.getenv("LOCALAPPDATA") or Path.home() / ".local/state") / "WSDM-Track1"
    state_dir.mkdir(parents=True, exist_ok=True)
    with _single_worker(state_dir / "production.lock"), closing(sqlite3.connect(state_dir / "production.sqlite3", timeout=20)) as db:
        _initialize(db)
        with db:
            # Research may be interrupted before a public submission reservation is made.
            db.execute("""UPDATE posts SET phase='skipped', outcome='interrupted_research'
                          WHERE phase='researching' AND research_started < ?""", (time.time() - 15 * 60,))
        backend = os.getenv("NOTE_WRITER_BACKEND")
        if backend == "xai-verified":
            research_model = draft_model = os.getenv("WSDM_GROK_MODEL", "grok-4.3")
        elif backend == "openai-verified":
            research_model = draft_model = ASTRA_MODEL
        else:
            research_model = os.getenv("CURSOR_AGENT_MODEL", "default[]")
            draft_model = os.getenv("CURSOR_DRAFT_MODEL")
        _log("started", mode="scoring" if scoring else "production",
             max_submissions=submission_limit, max_research=research_limit,
             rolling_research=rolling, max_submissions_per_day=submissions_per_day,
             research_total=research_total, research_cutoff_epoch=cutoff,
             interval_seconds=interval, model_backend=backend,
             research_model=research_model, draft_model=draft_model)
        last_sync = float("-inf")
        while True:
            operation = "sync_notes"
            try:
                report_status = time.monotonic() - last_sync >= _STATUS_INTERVAL
                if report_status:
                    _sync_status(db, resume_after_unconfirmed=resume_after_unconfirmed)
                    last_sync = time.monotonic()
                operation = "process_feed"
                _poll(db, size, research_limit, submission_limit, allow_recent_startup=allow_recent_startup,
                      rolling=rolling, research_since=research_since, research_total=research_total,
                      cutoff=cutoff, report_status=report_status, submissions_per_day=submissions_per_day,
                      scoring=scoring)
            except (subprocess.SubprocessError, RuntimeError, ValueError, OSError, sqlite3.OperationalError) as error:
                reason = interrupted_read_reason(error) if isinstance(error, subprocess.CalledProcessError) else None
                _log("poll_retry", operation=operation, error_type=type(error).__name__, reason=reason,
                     **_submission_problem(error))
            time.sleep(interval)
