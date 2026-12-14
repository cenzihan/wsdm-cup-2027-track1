import argparse
import os
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import List

import dotenv

from cnapi.get_api_eligible_posts import get_posts_eligible_for_notes
from cnapi.submit_note import submit_note
from data_models import NoteResult, PostWithContext
from live_writer import run_live
from note_writer.cursor_acp import cursor_command
from note_writer.write_note import research_post_and_write_note
from scoring import ScoringRun


def _xurl_error_details(exc: Exception) -> str:
    """xurl prints the X API's error response to stdout; surface it instead of a bare exit code."""
    if isinstance(exc, subprocess.CalledProcessError):
        return ((exc.stdout or "") + (exc.stderr or "")).strip() or str(exc)
    return str(exc)


def _check_setup() -> None:
    """Fail early, with a clear message, on the most common setup problems."""
    backend = os.getenv("NOTE_WRITER_BACKEND", "xai")
    if backend == "cursor":
        try:
            cursor_command()
        except RuntimeError as exc:
            sys.exit(str(exc))
    elif backend == "openai-verified":
        if not os.getenv("OPENAI_API_KEY"):
            sys.exit("OPENAI_API_KEY is not set for the Astra writer.")
    elif not os.getenv("XAI_API_KEY"):
        sys.exit("XAI_API_KEY is not set. Copy .env.example to .env and fill in your xAI API key.")
    if shutil.which("xurl") is None:
        sys.exit("xurl is not installed, or its folder is not on your PATH. See step A.1 of the README.")


def _worker(
    post_with_context: PostWithContext,
    dry_run: bool = False,
    test_mode: bool = True,
):
    """
    Fetch and try to write and submit a note for one post.
    If `dry_run` is True, do not submit notes to the API, just print them to the console.
    """
    note_result: NoteResult = research_post_and_write_note(post_with_context)

    log_strings: List[str] = ["-" * 20, f"Post: {post_with_context.post.post_id}", "-" * 20]
    if note_result.context_description is not None:
        log_strings.append(
            f"\n*POST TEXT AND ANY QUOTED OR REPLIED-TO POST:*\n{note_result.context_description}\n"
        )
    if note_result.error is not None:
        log_strings.append(f"\n*ERROR:* {note_result.error}")
    if note_result.refusal:
        log_strings.append(f"\n*REFUSAL:* {note_result.refusal}")
    if note_result.note:
        log_strings.append(f"\n*NOTE:*\n  {note_result.note.note_text}\n")
        log_strings.append(
            f"\n*MISLEADING TAGS:*\n  {[tag.value for tag in note_result.note.misleading_tags]}\n"
        )

    if note_result.note is not None and not dry_run:
        try:
            response = submit_note(
                note=note_result.note,
                test_mode=test_mode,
                verbose_if_failed=False,
            )
            note_id = response["data"]["id"]
            log_strings.append(f"\n*SUCCESSFULLY SUBMITTED NOTE*\nNote ID: {note_id}\n")
        except Exception as e:
            log_strings.append(
                "\n*ERROR SUBMITTING NOTE* (if it says a note already exists, we already wrote a note "
                f"on this post; moving on):\n{_xurl_error_details(e)}\n"
            )
    print("".join(log_strings) + "\n")


def main(
    num_posts: int = 10,
    dry_run: bool = False,
    concurrency: int = 1,
    test_mode: bool = True,
):
    """
    Get up to `num_posts` recent posts eligible for notes and write notes for them.
    If `dry_run` is True, do not submit notes to the API, just print them to the console.
    """

    print(f"Getting up to {num_posts} recent posts eligible for notes (test_mode={test_mode})")
    try:
        eligible_posts: List[PostWithContext] = get_posts_eligible_for_notes(
            max_results=num_posts, test_mode=test_mode
        )
    except subprocess.CalledProcessError as e:
        sys.exit(
            "Could not fetch posts eligible for notes. The X API said:\n"
            f"{_xurl_error_details(e)}\n\n"
            "Check that xurl is logged in (`xurl auth status`, README step A.1), that your account is "
            "enrolled as an AI Note Writer (README step 2.2), and that your app has Read and write "
            "permissions (README step 2.1)."
        )
    print(f"Found {len(eligible_posts)} recent posts eligible for notes")
    print(
        f"  Eligible Post IDs: {', '.join([str(post_with_context.post.post_id) for post_with_context in eligible_posts])}\n"
    )
    if len(eligible_posts) == 0:
        print("No posts to process.")
        return

    if concurrency > 1:
        with ThreadPoolExecutor(max_workers=concurrency) as executor:
            futures = [
                executor.submit(_worker, post, dry_run, test_mode) for post in eligible_posts
            ]
            for future in futures:
                future.result()
    else:
        for post in eligible_posts:
            _worker(post, dry_run, test_mode)
    print("Done.")


if __name__ == "__main__":
    dotenv.load_dotenv()
    parser = argparse.ArgumentParser(description="Run the Track 1 note writer.")
    parser.add_argument(
        "--num-posts", type=int, default=10, help="Number of posts to process"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Do not submit notes to the API, just print them to the console",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=1,
        help="Number of concurrent tasks to run",
    )
    parser.add_argument("--continuous", action="store_true", help="Continuously run the production writer and check ratings")
    parser.add_argument("--poll-seconds", type=int, default=180)
    parser.add_argument("--max-live-research", type=int, default=18, help="Research attempts per past 24 hours with --rolling-live, otherwise lifetime")
    parser.add_argument("--max-live-notes", type=int, help="Total production submissions in the local ledger (pilot default: 3)")
    parser.add_argument("--rolling-live", action="store_true", help="Restore research capacity as attempts age out of the past 24 hours")
    parser.add_argument("--live-notes-per-day", type=int, help="Additional production submission cap for the past 24 hours")
    parser.add_argument("--live-resume-after-unconfirmed", action="store_true",
                        help="Resume on other posts after reconciliation finds no note for an unconfirmed write for 15 minutes")
    parser.add_argument("--live-pilot-start", type=datetime.fromisoformat, help="Start of a bounded live research pilot, ISO 8601 with offset")
    parser.add_argument("--live-pilot-hours", type=int, default=48)
    parser.add_argument("--max-live-pilot-research", type=int, default=12)
    parser.add_argument("--scoring-start", type=datetime.fromisoformat,
                        help="Start of the eight-week scoring window as ISO 8601 with UTC offset")
    parser.add_argument("--scoring-grants", type=Path, help="Path to a current verification of the scoring credit grants")
    parser.add_argument("--allow-recent-startup", action="store_true", help="Allow one initial-feed note when no fresh arrivals are available")
    args = parser.parse_args()
    _check_setup()
    test_mode = os.getenv("TEST_MODE", "true").strip().lower() != "false"
    if (args.scoring_start or args.scoring_grants) and not args.continuous:
        parser.error("Scoring mode requires --continuous.")
    if args.continuous:
        backend = os.getenv("NOTE_WRITER_BACKEND")
        if test_mode or args.dry_run or backend not in ("cursor", "xai-verified", "openai-verified"):
            parser.error("Continuous production requires TEST_MODE=false and a verified writer backend.")
        if backend in ("xai-verified", "openai-verified") and args.scoring_grants is None:
            parser.error("A direct API production backend requires --scoring-grants.")
        if (not 1 <= args.num_posts <= 100 or args.max_live_research < 1
                or (args.max_live_notes is not None and args.max_live_notes < 1) or args.poll_seconds < 60):
            parser.error("Use 1–100 feed posts, positive limits and at least 60 seconds between polls.")
        if args.live_notes_per_day is not None and not 1 <= args.live_notes_per_day <= 65:
            parser.error("Use 1–65 notes per day, subject to the writer's X quota.")
        pilot_start = None
        scoring = None
        if args.scoring_start is not None or args.scoring_grants is not None:
            if (args.scoring_start is None or args.scoring_start.tzinfo is None
                    or args.scoring_grants is None or args.live_pilot_start is not None
                    or args.allow_recent_startup):
                parser.error("Use a timezone-aware scoring start and a grants file with scoring mode.")
            scoring = ScoringRun(args.scoring_start.timestamp(), args.scoring_grants, args.live_notes_per_day or 10,
                                 model_backend=backend)
        if args.live_pilot_start is not None:
            if args.live_pilot_start.tzinfo is None or min(args.live_pilot_hours, args.max_live_pilot_research) < 1:
                parser.error("Use a timezone-aware pilot start and positive pilot limits.")
            pilot_start = args.live_pilot_start.timestamp()
        run_live(size=args.num_posts, interval=args.poll_seconds, research_limit=args.max_live_research,
                 submission_limit=args.max_live_notes if scoring else (args.max_live_notes or 3),
                 allow_recent_startup=args.allow_recent_startup,
                 rolling=args.rolling_live or bool(scoring), submissions_per_day=args.live_notes_per_day,
                 resume_after_unconfirmed=args.live_resume_after_unconfirmed,
                 research_since=pilot_start,
                 research_total=args.max_live_pilot_research if pilot_start is not None else None,
                 cutoff=scoring.ends_at if scoring else (
                     pilot_start + args.live_pilot_hours * 3600 if pilot_start is not None else None),
                 scoring=scoring)
        sys.exit(0)
    if not test_mode and not args.dry_run:
        parser.error("Use --continuous for production writes so submission and research limits apply.")
    main(
        num_posts=args.num_posts,
        dry_run=args.dry_run,
        concurrency=args.concurrency,
        test_mode=test_mode,
    )
