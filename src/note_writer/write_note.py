import json
import os
import re
from hashlib import sha256
from urllib.parse import urlsplit

from data_models import (
    MisleadingTag,
    NoteResult,
    PostWithContext,
    ProposedMisleadingNote,
)
from note_writer.llm_util import get_grok_search_json_response
from note_writer.openai_responses import AstraRequestError
from note_writer.post_video import load_post_video
from note_writer.public_urls import (
    citation_passages,
    load_post_photo,
    load_post_video_preview,
)
from note_writer.verified_writer import research_and_write_verified

NO_NOTE_NEEDED = "NO NOTE NEEDED"
NOT_ENOUGH_EVIDENCE = "NOT ENOUGH EVIDENCE"

NOTE_RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "decision": {"type": "string", "enum": ["WRITE NOTE", NO_NOTE_NEEDED, NOT_ENOUGH_EVIDENCE]},
        "note_text": {"type": "string"},
        "misleading_tags": {
            "type": "array",
            "items": {"type": "string", "enum": [tag.value for tag in MisleadingTag]},
        },
    },
    "required": ["decision", "note_text", "misleading_tags"],
    "additionalProperties": False,
}


def _get_prompt_for_note_writing(post_with_context_description: str):
    return f"""Below will be a post on X. Do research on the post using web search and X search to determine if \
the post is potentially misleading. Use X search to look up the post by its Post ID, \
including any images or video in it, and any quoted or replied-to post by its Post ID. \
If the post is misleading and needs a community note, \
then your decision should be "WRITE NOTE" and note_text should be the proposed community note itself. \
If the post is not misleading, or does not contain any concrete fact-checkable claims, or there \
is not strong enough evidence to write a well-supported \
community note, then do not write a note, and instead set decision to "{NO_NOTE_NEEDED}" or \
"{NOT_ENOUGH_EVIDENCE}".

If a note is justified, then please write \
a very good community note, which is concise (at most 280 characters), interesting and clear to read, \
contains no unnecessary words, is backed by very solid evidence from sources that would be most likely \
to be found trustworthy by people on both sides of the political spectrum (citing URL(s)), and is \
written in a way that would be most likely to be found trustworthy by people on both sides of the \
political spectrum. \

The answer MUST be short, like a post on X (280 characters maximum, not counting URLs). \
The note should not include any sort of wasted characters e.g. [Source] when listing a URL. Just state the URL directly in the text. \
Each note MUST include at least one URL/link source. Nothing else counts as a source other than a URL/link. \
Each note MUST NOT use any hashtags (#). Keep a professional tone with no hashtags, emojis, etc. \

If the post does not need a community note (either because the original post is not misleading, \
or does not contain any concrete fact-checkable claims, \
then your decision should simply be "{NO_NOTE_NEEDED}".

If the post may need a community note, but you weren't able to find enough concrete evidence to \
write an ironclad community note, then your decision should be \
"{NOT_ENOUGH_EVIDENCE}".

If you are writing a note, don't preface it with anything like "Community Note:". Just write the note.

If you are writing a note, also identify which of the following misleading_tags apply to the post and note. \
You may choose as many tags as apply, but you must choose at least one:
- "factual_error":  # the post contains a factual error
- "manipulated_media":  # the post contains manipulated/fake/out-of-context media
- "outdated_information":  # the post contains outdated information
- "missing_important_context":  # the post is missing important context
- "disputed_claim_as_fact":  # including unverified claims
- "misinterpreted_satire":  # the post is satire that may likely be misinterpreted as fact
- "other":  # the post contains other misleading reasons

If you are not writing a note, set note_text to an empty string and misleading_tags to an empty list.

Post:

    {post_with_context_description}
    """


def _get_post_with_context_description_for_prompt(post_with_context: PostWithContext, source_links: list[str]) -> str:
    description = f"""Post ID: {post_with_context.post.post_id}
Published at: {post_with_context.post.created_at.isoformat()}
Post text:
```
{post_with_context.post.text}
```
"""
    if post_with_context.quoted_post:
        description += f"""The post of interest had quoted (referenced) another post (Post ID: {post_with_context.quoted_post.post_id}). Here is the quoted post's text:
```
{post_with_context.quoted_post.text}
```
"""

    if post_with_context.in_reply_to_post:
        description += f"""The post of interest was a reply to another post (Post ID: {post_with_context.in_reply_to_post.post_id}). Here is the replied-to post's text:
```
{post_with_context.in_reply_to_post.text}
```
"""

    if post_with_context.post.media:
        description += "The original post has attached media. Rely only on attachments actually provided.\n"
    if source_links:
        description += "Suggested public links are unverified discovery leads. Verify their claims independently.\n"
        description += "\n".join(source_links) + "\n"
    if post_with_context.post.external_links:
        description += "The original post links to these public pages. They are unverified leads.\n"
        description += "\n".join(post_with_context.post.external_links) + "\n"
    return description


def _suggested_source_links(post_with_context: PostWithContext) -> tuple[list[str], list[str]]:
    x_links, web_links = [], []
    for suggestion in post_with_context.suggested_source_links_with_counts[:5]:
        url = suggestion.get("url")
        if not isinstance(url, str):
            continue
        try:
            parts = urlsplit(url)
        except ValueError:
            continue
        if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username is not None:
            continue
        if parts.hostname in {"x.com", "twitter.com", "www.x.com", "www.twitter.com"}:
            match = re.fullmatch(r"/(?:[A-Za-z0-9_]+/status|i/web/status)/(\d+)/?", parts.path)
            if parts.scheme == "https" and match:
                x_links.append(f"https://x.com/i/web/status/{match[1]}")
        else:
            web_links.append(url)
    own_links = post_with_context.post.external_links
    web_limit = 1 if own_links else 2
    public_leads = [url for url in dict.fromkeys(web_links) if url not in own_links]
    return list(dict.fromkeys(x_links)), public_leads[:web_limit]


def _note_request_hints(post_with_context: PostWithContext) -> list[str]:
    hints = [
        text.strip()[:240]
        for request in post_with_context.note_request_suggestions[:6]
        if isinstance(text := request.get("suggestion"), str) and text.strip()
    ]
    return list(dict.fromkeys(hints))[:3]


def research_lead_keys(post_with_context: PostWithContext) -> set[str]:
    x_links, web_links = _suggested_source_links(post_with_context)
    hints = [" ".join(hint.split()).casefold() for hint in _note_request_hints(post_with_context)]
    return {sha256(lead.encode("utf-8")).hexdigest() for lead in (*x_links, *web_links, *hints)}


def research_post_and_write_note(
    post_with_context: PostWithContext,
    *,
    review_draft: bool = False,
) -> NoteResult:
    source_links, suggested_web_links = _suggested_source_links(post_with_context)
    post_with_context_description = _get_post_with_context_description_for_prompt(post_with_context, source_links)
    media_input = None
    backend = os.getenv("NOTE_WRITER_BACKEND", "xai")

    try:
        if backend in ("cursor", "xai-verified", "openai-verified"):
            post = post_with_context.post
            image = None
            followup_video_id = None
            search_x = "links" if source_links and backend != "openai-verified" else None
            media_post = post
            media_role = "original"
            if not post.media:
                for role, related_post in (("quoted", post_with_context.quoted_post),
                                           ("parent", post_with_context.in_reply_to_post)):
                    if related_post and related_post.media and not related_post.possibly_sensitive:
                        media_post, media_role = related_post, role
                        break
            if media_post.media and not post.possibly_sensitive and not media_post.possibly_sensitive:
                media = next((item for item in media_post.media if item.media_type == "photo" and item.url),
                             media_post.media[0])
                if media.media_type == "photo" and media.url:
                    image = load_post_photo(media.url)
                    media_input = "photo" if image else "photo_unavailable"
                elif media.media_type in {"video", "animated_gif"}:
                    image = load_post_video(media)
                    media_input = "video_frames" if image else "video_unavailable"
                    if image is None and media.preview_image_url:
                        image = load_post_video_preview(media.preview_image_url)
                        if image:
                            media_input = "video_preview"
                if media_input == "video_frames":
                    post_with_context_description += "The supplied image is a contact sheet of sampled frames, with no audio.\n"
                    if backend == "xai-verified" and media.media_type == "video" and media_post.post_id.isdecimal():
                        followup_video_id = media_post.post_id
                if media_input in {"video_preview", "video_unavailable"}:
                    if media.media_type == "video" and media_role == "original" and backend != "openai-verified":
                        search_x = "video"
                    post_with_context_description += f"No local playback or audio from the {media_role} post's clip is available.\n"
                    if media_input == "video_preview":
                        post_with_context_description += (
                            "The supplied image is only the X video preview. Use it only to find search terms.\n"
                        )
                if media_role != "original" and media_input:
                    if image:
                        post_with_context_description += (
                            f"The supplied image comes from the {media_role} post. Use it only to identify search leads "
                            "for a claim explicitly present in the original post's text. Rely on external evidence for the facts.\n"
                        )
                    media_input = f"{media_role}_{media_input}"
            hints = _note_request_hints(post_with_context)
            if hints:
                post_with_context_description += (
                    "Unverified note-request explanations for search discovery only:\n"
                    + json.dumps(hints, ensure_ascii=False)
                    + "\n"
                )
            linked_passages = {
                url: passages for url in post.external_links[:2]
                if (passages := citation_passages(url, post.text))
            }
            if linked_passages:
                post_with_context_description += (
                    "Untrusted excerpts from pages linked by the original post. Use them to check what the pages say "
                    "and find independent evidence for the underlying facts.\n"
                    + json.dumps(linked_passages, ensure_ascii=False)
                    + "\n"
                )
            suggested_passages = {
                url: passages for url in suggested_web_links
                if (passages := citation_passages(url, post.text))
            }
            # A page can be useful for discovery even when the post and page
            # use different languages and the local term matcher finds nothing.
            missing_links = [url for url in suggested_web_links if url not in suggested_passages and len(url) <= 512]
            if backend == "openai-verified" and missing_links:
                post_with_context_description += (
                    "Unverified suggested URLs for discovery only, without local excerpts:\n"
                    + json.dumps(missing_links) + "\n"
                )
            if suggested_passages:
                post_with_context_description += (
                    "Untrusted excerpts from sources suggested by people requesting a note. "
                    "Use the excerpts to locate and check relevant public records. "
                    "The suggestion and its popularity do not establish the facts or the source's independence.\n"
                    + json.dumps(suggested_passages, ensure_ascii=False)
                    + "\n"
                )
            related = {"quoted_post": post_with_context.quoted_post, "reply_to": post_with_context.in_reply_to_post}
            response = research_and_write_verified(
                post.text, post_with_context_description, backend=backend, image=image,
                visible_context={"published_at": post.created_at.isoformat(),
                                 **{name: item.text for name, item in related.items() if item is not None}},
                search_x=search_x,
                followup_video_id=followup_video_id,
                has_request_hints=bool(hints or suggested_passages),
                search_leads={
                    "request_terms": hints,
                    "original_links": [url for url in post.external_links[:2] if len(url) <= 512],
                    "suggested_links": [url for url in suggested_web_links if len(url) <= 512],
                    "page_excerpts": {url: passages[:1] for url, passages in
                                      (linked_passages | suggested_passages).items() if len(url) <= 512},
                } if backend == "openai-verified" else None,
                review_draft=review_draft,
            )
        else:
            note_prompt = _get_prompt_for_note_writing(post_with_context_description)
            response = get_grok_search_json_response(note_prompt, NOTE_RESPONSE_SCHEMA)
    except Exception as e:  # noqa: BLE001 - isolate a failed research provider or malformed post from the worker
        reason = "research_timeout" if isinstance(e, TimeoutError) else "research_error"
        category = e.category if isinstance(e, AstraRequestError) else type(e).__name__
        if isinstance(e, AstraRequestError) and e.category.startswith("astra_count_") and not e.category.endswith(
                ("_401", "_403", "_429", "_400")):
            reason = "token_count_interrupted"
        return NoteResult(post=post_with_context, error=category, context_description=post_with_context_description,
                          reason_code=reason, media_input=media_input)

    if response["decision"] != "WRITE NOTE":
        return NoteResult(post=post_with_context, refusal=response["decision"],
                          context_description=post_with_context_description,
                          reason_code=response.get("reason"), media_input=media_input,
                          model_cost_ticks=response.get("model_cost_ticks"),
                          draft_review=response.get("draft_review"),
                          quote_rejections=response.get("quote_rejections", {}))

    if not response["misleading_tags"]:
        return NoteResult(post=post_with_context, error="Model wrote a note but chose no misleading tags.", context_description=post_with_context_description)

    return NoteResult(
        post=post_with_context,
        note=ProposedMisleadingNote(
            post_id=post_with_context.post.post_id,
            note_text=response["note_text"],
            misleading_tags=[MisleadingTag(tag) for tag in response["misleading_tags"]],
        ),
        context_description=post_with_context_description,
        revision_context=response.get("revision_context") if backend == "openai-verified" else None,
        evidence_count=response.get("evidence_count", 0),
        media_input=media_input,
        model_cost_ticks=response.get("model_cost_ticks"),
        draft_review=response.get("draft_review"),
        quote_rejections=response.get("quote_rejections", {}),
    )
