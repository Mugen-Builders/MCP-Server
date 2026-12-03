from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from src.schemas.common import FreshnessInfo, ResourceCard, ResourceLinkSet, SourceSummary, TagSummary


class ArticleContent(BaseModel):
    """Inline body content for an article resource — no external URL fetch required."""
    body: str
    year_published: int | None = None
    last_updated_at: datetime | None = None


class SkillContent(BaseModel):
    """Inline body content for a skill resource — no external URL fetch required."""
    body: str
    last_updated_at: datetime | None = None


class DocRouteOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    section: str
    url: str
    description: str | None = None
    created_at: datetime | None = None
    uri: str


class ResourceDetail(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    title: str
    description: str | None = None
    canonical_url: str
    kind: Literal["repository", "documentation", "article", "skill", "resource"]
    source: SourceSummary
    tags: list[TagSummary] = Field(default_factory=list)
    freshness: FreshnessInfo
    uris: ResourceLinkSet
    route_count: int = 0
    routes: list[DocRouteOut] = Field(default_factory=list)
    routes_truncated: bool = False
    article_content: ArticleContent | None = None
    skill_content: SkillContent | None = None


class SearchResourcesResult(BaseModel):
    cards: list[ResourceCard]
    has_more: bool = False


class ListDocRoutesResult(BaseModel):
    resource_id: UUID
    resource_title: str
    routes: list[DocRouteOut]
    has_more: bool = False


class RepositoryStatus(BaseModel):
    resource_id: UUID
    repository_row_id: UUID
    title: str
    canonical_url: str
    source: str
    tags: list[str] = Field(default_factory=list)
    last_synced_at: datetime | None = None
    stale: bool = True
    stale_after_days: int = 30
    uri: str
