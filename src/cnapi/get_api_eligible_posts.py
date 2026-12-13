from datetime import datetime
from typing import Dict, List
from urllib.parse import urlencode, urlsplit

from cnapi.xurl_util import run_xurl

from data_models import Media, Post, PostWithContext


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
    return run_xurl(cmd)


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
        m["media_key"]: {**m, "media_type": m.get("media_type") or m["type"]}
        for m in includes.get("media", [])
    }
    includes_posts = includes.get("tweets", [])
    posts_by_id = {t["id"]: t for t in includes_posts}
    followers_by_id = {
        u["id"]: (u.get("public_metrics") or {}).get("followers_count") or 0
        for u in includes.get("users", [])
    }
    posts: List[PostWithContext] = []
    for item in resp.get("data", []):
        if any(ref["type"] not in ("quoted", "replied_to") for ref in item.get("referenced_tweets", [])):
            continue
        post = _parse_individual_post(item, media_by_key, followers_by_id)

        # Suggestions from people requesting a note are untrusted research leads.
        note_request_suggestions = item.get("note_request_suggestions", [])  # [{"suggestion_id": str, "suggestion": str}]
        suggested_source_links_with_counts = item.get("suggested_source_links_with_counts", [])  # [{"url": str, "count": str}]

        # Handle quoted and in-reply-to posts ("referenced_tweets")
        quoted_post = None
        in_reply_to_post = None
        if 'referenced_tweets' in item:
            for ref in item["referenced_tweets"]:
                referenced_post_id = ref["id"]
                if referenced_post_id not in posts_by_id:
                    print(f"For post {post.post_id}, referenced post {referenced_post_id} not found in posts_by_id; skipping.")
                    continue
                referenced_post_item = posts_by_id[referenced_post_id]
                referenced_post = _parse_individual_post(referenced_post_item, media_by_key, followers_by_id)

                if ref["type"] == "quoted":
                    assert quoted_post is None, "Multiple quoted posts found in a single post"
                    quoted_post = referenced_post
                elif ref["type"] == "replied_to":
                    assert in_reply_to_post is None, "Multiple in-reply-to posts found in a single post"
                    in_reply_to_post = referenced_post
                else:
                    raise ValueError(f"Unknown referenced tweet type: {ref['type']} (expected 'quoted' or 'replied_to')")

        post_with_context = PostWithContext(
            post=post,
            quoted_post=quoted_post,
            in_reply_to_post=in_reply_to_post,
            note_request_suggestions=note_request_suggestions,
            suggested_source_links_with_counts=suggested_source_links_with_counts,
        )
        posts.append(post_with_context)

    return posts


def get_posts_eligible_for_notes(
    max_results: int = 2, test_mode: bool = True, *, pages: int = 1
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
        response = _fetch_posts_eligible_for_notes(max_results, test_mode, token)
        for item in _parse_posts_eligible_response(response):
            unique.setdefault(item.post.post_id, item)
        token = (response.get("meta") or {}).get("next_token")
        if not token or token in seen_tokens:
            break
        seen_tokens.add(token)
    return list(unique.values())
