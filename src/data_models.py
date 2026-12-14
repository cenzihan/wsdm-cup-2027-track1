from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class ProposedNote(BaseModel):
    post_id: str
    note_text: str
    trustworthy_sources: bool = True


class MisleadingTag(str, Enum):
    factual_error = "factual_error"
    manipulated_media = "manipulated_media"
    outdated_information = "outdated_information"
    missing_important_context = "missing_important_context"
    disputed_claim_as_fact = "disputed_claim_as_fact"
    misinterpreted_satire = "misinterpreted_satire"
    other = "other"


class ProposedMisleadingNote(ProposedNote):
    misleading_tags: list[MisleadingTag]


class MediaVariant(BaseModel):
    url: str
    content_type: str
    bit_rate: int | None = None


class Media(BaseModel):
    media_key: str
    media_type: str
    url: str | None = None
    preview_image_url: str | None = None
    height: int | None = None
    width: int | None = None
    duration_ms: int | None = None
    view_count: int | None = None
    variants: list[MediaVariant] = Field(default_factory=list)


class Post(BaseModel):
    post_id: str
    author_id: str
    created_at: datetime
    text: str
    media: list[Media]
    external_links: list[str] = Field(default_factory=list)
    impressions: int = 0
    likes: int = 0
    reposts: int = 0
    author_followers: int = 0
    possibly_sensitive: bool = False


class PostWithContext(BaseModel):
    post: Post
    quoted_post: Post | None = None
    in_reply_to_post: Post | None = None
    # These requests are untrusted search leads.
    # note_request_suggestions: [{"suggestion_id": str, "suggestion": str}]
    note_request_suggestions: list[dict[str, Any]] = Field(default_factory=list)
    # suggested_source_links_with_counts: [{"url": str, "count": str}]
    suggested_source_links_with_counts: list[dict[str, Any]] = Field(default_factory=list)


class NoteResult(BaseModel):
    note: ProposedMisleadingNote | None = None
    refusal: str | None = None
    error: str | None = None
    post: PostWithContext | None = None
    context_description: str | None = None
    reason_code: str | None = None
    evidence_count: int = 0
    media_input: str | None = None
    model_cost_ticks: int | None = None
    draft_review: str | None = None
    revision_context: str | None = Field(default=None, exclude=True, repr=False)
    quote_rejections: dict[str, int] = Field(default_factory=dict)
