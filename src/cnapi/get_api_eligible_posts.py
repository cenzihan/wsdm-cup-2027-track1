import logging
import subprocess
from datetime import datetime
from typing import Dict, List
from urllib.parse import urlencode, urlsplit

from cnapi.xurl_util import interrupted_read_reason, run_xurl
from data_models import Media, Post, PostWithContext

_LOGGER = logging.getLogger(__name__)


def _fetch_posts_eligible_for_notes(
    max_results: int = 2, test_mode: bool = True, pagination_token: str | None = None
) -> dict:
    """
    Fetch posts eligible for notes by calling the Community Notes API.
    For more details, see: https://docs.x.com/x-api/community-notes/introduction
    Args:
        max_results: Maximum number of results to return (default is 2).
        test_mode: If True, use test mode for the API (default is True).
    Returns:
        A dictionary containing the API response.
    """
    path = (
        "/2/notes/search/posts_eligible_for_notes"
        f"?test_mode={'true' if test_mode else 'false'}"
        f"&max_results={max_results}"
        "&tweet.fields=author_id,created_at,referenced_tweets,media_metadata,note_tweet,entities,note_request_suggestions,suggested_source_links_with_counts,public_metrics,possibly_sensitive"
        "&expansions=author_id,attachments.media_keys,referenced_tweets.id,referenced_tweets.id.attachments.media_keys"
        "&user.fields=public_metrics"
        "&media.fields=alt_text,duration_ms,height,media_key,preview_image_url,public_metrics,type,url,width,variants"
    )
    if pagination_token:
        path += "&" + urlencode({"pagination_token": pagination_token})
    cmd = [
        "xurl",
        path,
    ]
    return run_xurl(cmd, retry_read=True)


def _external_links(item: dict) -> list[str]:
    links = []
    for part in (item, item.get("note_tweet") or {}):
        for entity in (part.get("entities") or {}).get("urls") or []:
            url = entity.get("unwound_url") or entity.get("expanded_url")
            if not isinstance(url, str) or len(url) > 1024 or "\\" in url or any(char.isspace() for char in url):
                continue
            try:
                parsed = urlsplit(url)
                port = parsed.port
            except ValueError:
                continue
            host = (parsed.hostname or "").rstrip(".")
            if (parsed.scheme in {"http", "https"} and "." in host and host.rsplit(".", 1)[-1][:1].isalpha()
                    and parsed.username is None and parsed.password is None
                    and port in (None, 443 if parsed.scheme == "https" else 80)
                    and host not in {"t.co", "x.com", "twitter.com"}
                    and not host.endswith((".x.com", ".twitter.com"))):
                links.append(parsed._replace(fragment="").geturl())
    return list(dict.fromkeys(links))[:4]


def _parse_individual_post(
    item: Dict, media_by_key: Dict[str, Dict], followers_by_id: Dict[str, int]
) -> Post:
    media_objs: List[Media] = []
    media_keys = item.get("attachments", {}).get("media_keys", [])

    for key in media_keys:
        if key in media_by_key:
            media_obj = Media(**media_by_key[key])
            media_objs.append(media_obj)

    text = item["text"]
    note_tweet_text = (item.get("note_tweet") or {}).get("text", "")
    if note_tweet_text:
        text = note_tweet_text

    metrics = item.get("public_metrics") or {}
    return Post(
        post_id=item["id"],
        author_id=item["author_id"],
        created_at=datetime.fromisoformat(
            item["created_at"].replace("Z", "+00:00")
        ),
        text=text,
        media=media_objs,
        external_links=_external_links(item),
        impressions=metrics.get("impression_count") or 0,
        likes=metrics.get("like_count") or 0,
        reposts=metrics.get("repost_count") or 0,
        author_followers=followers_by_id.get(item["author_id"], 0),
        possibly_sensitive=bool(item.get("possibly_sensitive")),
    )


def _parse_post_with_context(item: dict, media_by_key: dict, posts_by_id: dict,
                             followers_by_id: dict) -> PostWithContext | None:
    references = item.get("referenced_tweets") or []
    if any(ref["type"] not in ("quoted", "replied_to") for ref in references):
        return None
    post = _parse_individual_post(item, media_by_key, followers_by_id)
    related = {}
    for ref in references:
        reference_type = ref["type"]
        referenced_item = posts_by_id.get(ref["id"])
        if referenced_item is None:
            continue
        if reference_type in related:
            raise ValueError("Multiple references of the same type")
        related[reference_type] = _parse_individual_post(referenced_item, media_by_key, followers_by_id)
    return PostWithContext(
        post=post,
        quoted_post=related.get("quoted"),
        in_reply_to_post=related.get("replied_to"),
        note_request_suggestions=item.get("note_request_suggestions") or [],
        suggested_source_links_with_counts=item.get("suggested_source_links_with_counts") or [],
    )


def _parse_posts_eligible_response(resp: Dict) -> List[PostWithContext]:
    """
    Convert the raw JSON dict returned by `fetch_posts_eligible_for_notes`
    into a list of `Post` objects with their associated `Media`.

    For more details, see: https://docs.x.com/x-api/community-notes/introduction
    Args:
        resp: The raw response from the API, as a dictionary.
    Returns:
        A list of `Post` objects, each containing associated `Media` objects if available.
    """
    if "data" not in resp and (resp.get("errors") or resp.get("title")):
        raise RuntimeError(str(resp.get("title") or resp["errors"]))
    includes = resp.get("includes") or {}
    media_by_key = {
        m["media_key"]: {**m, "media_type": m.get("media_type") or m.get("type")}
        for m in includes.get("media") or [] if isinstance(m, dict) and m.get("media_key")
    }
    posts_by_id = {t["id"]: t for t in includes.get("tweets") or [] if isinstance(t, dict) and t.get("id")}
    followers_by_id = {
        u["id"]: (u.get("public_metrics") or {}).get("followers_count") or 0
        for u in includes.get("users") or [] if isinstance(u, dict) and u.get("id")
    }
    posts: List[PostWithContext] = []
    for item in resp.get("data") or []:
        try:
            parsed = _parse_post_with_context(item, media_by_key, posts_by_id, followers_by_id)
        except (AttributeError, KeyError, TypeError, ValueError) as error:
            _LOGGER.warning("Skipped an incomplete eligible post (%s)", type(error).__name__)
            continue
        if parsed is not None:
            posts.append(parsed)

    return posts


def get_posts_eligible_for_notes(
    max_results: int = 2, test_mode: bool = True, *, pages: int = 1, allow_partial: bool = False
) -> List[PostWithContext]:
    """
    Get posts eligible for notes by calling the Community Notes API.
    For more details, see: https://docs.x.com/x-api/community-notes/introduction

    Returns:
        A list of `Post` objects.
    """
    unique = {}
    seen_tokens = set()
    token = None
    for _ in range(pages):
        try:
            response = _fetch_posts_eligible_for_notes(max_results, test_mode, token)
        except subprocess.CalledProcessError as error:
            if not (allow_partial and unique and interrupted_read_reason(error)):
                raise
            _LOGGER.warning("Continuing with %d eligible posts after an interrupted pagination read", len(unique))
            break
        for item in _parse_posts_eligible_response(response):
            unique.setdefault(item.post.post_id, item)
        token = (response.get("meta") or {}).get("next_token")
        if not token or token in seen_tokens:
            break
        seen_tokens.add(token)
    return list(unique.values())
