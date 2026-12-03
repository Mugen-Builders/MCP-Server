from __future__ import annotations

import operator
import re
from functools import reduce
from typing import Any
from uuid import UUID

from sqlalchemy import ColumnElement, Select, and_, case, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from src.db.models import Article, DocRoute, Resource, ResourceTag, Skill, Source, Tag

# Tags that mark a resource as an article when it predates the is_article flag.
LEGACY_ARTICLE_TAGS = ("article", "blog", "blog post", "blog-post")

# Words that carry no meaning for matching. "cartesi" is here because nearly every
# resource in this knowledge base mentions it, so it would rank everything equally.
STOP_WORDS = frozenset(
    """
    a about an and are as at be been but by can could do does for from had has have how i if in into is it its
    me my of on or our should so than that the their them then there these they this to use using was we were
    what when where which who why will with would you your cartesi
    """.split()
)
MAX_TERMS = 12
MAX_QUERY_CHARS = 2000
_TOKEN = re.compile(r"[a-z0-9][a-z0-9_.\-]*")


def search_terms(query: str | None) -> list[str]:
    """Split a natural-language query into distinct match terms.

    Lower-cases, drops stop words and one-letter tokens, and strips a plural "s" from
    longer words so "tokens" also matches "token". Returns at most MAX_TERMS terms.
    """
    terms: list[str] = []
    for raw in _TOKEN.findall((query or "")[:MAX_QUERY_CHARS].lower()):
        term = raw.strip("._-")
        if len(term) < 2 or term in STOP_WORDS:
            continue
        if len(term) > 4 and term.endswith("s") and not term.endswith("ss"):
            term = term[:-1]
        if term not in terms:
            terms.append(term)
    return terms[:MAX_TERMS]


def _like(term: str) -> str:
    """A LIKE pattern that matches `term` literally anywhere (escapes % _ and the escape char)."""
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _contains(column: Any, term: str) -> ColumnElement[bool]:
    return column.ilike(_like(term), escape="\\")


def _equals_ci(column: Any, value: str) -> ColumnElement[bool]:
    # NUL can never be stored in a Postgres text column, and asyncpg rejects it in parameters.
    return func.lower(column) == value.replace("\x00", "").strip().lower()


def _weight(condition: ColumnElement[bool], weight: int) -> ColumnElement[int]:
    return case((condition, weight), else_=0)


def _total(parts: list[ColumnElement[int]]) -> ColumnElement[int]:
    return reduce(operator.add, parts)


def _has_tag(title: str) -> ColumnElement[bool]:
    return exists().where(ResourceTag.resource_id == Resource.id, ResourceTag.tag_id == Tag.id, _equals_ci(Tag.title, title))


def _has_source(title: str) -> ColumnElement[bool]:
    return Resource.source_id.in_(select(Source.id).where(_equals_ci(Source.title, title)))


def _has_legacy_article_tag() -> ColumnElement[bool]:
    return exists().where(
        ResourceTag.resource_id == Resource.id,
        ResourceTag.tag_id == Tag.id,
        func.lower(Tag.title).in_(LEGACY_ARTICLE_TAGS),
    )


def kind_filter(kind: str) -> ColumnElement[bool]:
    """SQL filter that selects exactly the resources `infer_kind` labels `kind`.

    Same precedence as the formatter: skill, article flag, repository, documentation,
    legacy article tag, otherwise "resource".
    """
    skill = Resource.is_skill.is_(True)
    article = Resource.is_article.is_(True)
    repo = Resource.is_repository.is_(True)
    docs = Resource.is_documentation.is_(True)
    legacy = _has_legacy_article_tag()
    if kind == "skill":
        return skill
    if kind == "article":
        return and_(~skill, or_(article, and_(~repo, ~docs, legacy)))
    if kind == "repository":
        return and_(~skill, ~article, repo)
    if kind == "documentation":
        return and_(~skill, ~article, ~repo, docs)
    if kind == "resource":
        return and_(~skill, ~article, ~repo, ~docs, ~legacy)
    raise ValueError(f"unknown kind {kind!r}")


class ResourceRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    def _base_resource_query(self) -> Select[tuple[Resource]]:
        return (
            select(Resource)
            .options(
                selectinload(Resource.source),
                selectinload(Resource.tag_links).selectinload(ResourceTag.tag),
                selectinload(Resource.doc_routes),
                selectinload(Resource.repository_row),
                selectinload(Resource.article_row),
                selectinload(Resource.skill_row),
            )
            .order_by(Resource.created_at.desc(), Resource.id)
        )

    @staticmethod
    def _resource_filters(tag: str | None, source: str | None, kind: str | None) -> list[ColumnElement[bool]]:
        filters: list[ColumnElement[bool]] = []
        if tag:
            filters.append(_has_tag(tag))
        if source:
            filters.append(_has_source(source))
        if kind:
            filters.append(kind_filter(kind))
        return filters

    @staticmethod
    def _resource_score(terms: list[str]) -> ColumnElement[int]:
        parts: list[ColumnElement[int]] = []
        for term in terms:
            parts += [
                _weight(_contains(Resource.title, term), 4),
                _weight(_contains(Resource.description, term), 2),
                _weight(_contains(Resource.url, term), 1),
                _weight(
                    exists().where(
                        ResourceTag.resource_id == Resource.id, ResourceTag.tag_id == Tag.id, _contains(Tag.title, term)
                    ),
                    2,
                ),
                _weight(exists().where(Skill.resource_id == Resource.id, _contains(Skill.body, term)), 1),
                _weight(exists().where(Article.resource_id == Resource.id, _contains(Article.body, term)), 1),
            ]
        return _total(parts)

    async def get_by_id(self, resource_id: UUID) -> Resource | None:
        result = await self.session.execute(self._base_resource_query().where(Resource.id == resource_id))
        return result.scalar_one_or_none()

    async def search(
        self,
        query: str | None = None,
        tag: str | None = None,
        source: str | None = None,
        kind: str | None = None,
        limit: int = 10,
        offset: int = 0,
    ) -> list[Resource]:
        """Filter by tag/source/kind; with a query, rank by how many query terms match and where.

        Any term may match (a natural-language question finds resources that mention some of
        its words); title matches weigh most. A query with no usable terms matches nothing.
        """
        stmt = self._base_resource_query().where(*self._resource_filters(tag, source, kind))
        if query is not None and query.strip():
            terms = search_terms(query)
            if not terms:
                return []
            score = self._resource_score(terms)
            stmt = stmt.where(score > 0).order_by(None).order_by(score.desc(), Resource.created_at.desc(), Resource.id)
        result = await self.session.execute(stmt.offset(offset).limit(limit))
        return list(result.scalars().unique().all())

    async def list_by_tag(self, tag_title: str, limit: int = 10, offset: int = 0) -> list[Resource]:
        stmt = self._base_resource_query().where(_has_tag(tag_title)).offset(offset).limit(limit)
        result = await self.session.execute(stmt)
        return list(result.scalars().unique().all())

    async def list_by_source(self, source_title: str, limit: int = 10, offset: int = 0) -> list[Resource]:
        stmt = self._base_resource_query().where(_has_source(source_title)).offset(offset).limit(limit)
        result = await self.session.execute(stmt)
        return list(result.scalars().unique().all())

    async def list_doc_routes(
        self, resource_id: UUID, section: str | None = None, limit: int = 25, offset: int = 0
    ) -> tuple[Resource | None, list[DocRoute]]:
        resource_result = await self.session.execute(
            select(Resource)
            .options(
                selectinload(Resource.source),
                selectinload(Resource.tag_links).selectinload(ResourceTag.tag),
            )
            .where(Resource.id == resource_id)
        )
        resource = resource_result.scalar_one_or_none()
        if resource is None:
            return None, []

        route_stmt = (
            select(DocRoute)
            .where(DocRoute.resource_id == resource_id)
            .order_by(DocRoute.section.asc(), DocRoute.name.asc(), DocRoute.id)
            .offset(offset)
            .limit(limit)
        )
        if section:
            route_stmt = route_stmt.where(_equals_ci(DocRoute.section, section))

        routes_result = await self.session.execute(route_stmt)
        return resource, list(routes_result.scalars().all())

    async def search_doc_routes(
        self,
        query: str,
        section: str | None = None,
        source: str | None = None,
        tag: str | None = None,
        limit: int = 10,
        offset: int = 0,
    ) -> list[DocRoute]:
        """Rank routes by matched query terms. At least one term must match the route itself
        (name, section, description or URL); a match on the parent resource's title only
        breaks ties, so a word in the resource title does not return every route."""
        terms = search_terms(query)
        if not terms:
            return []
        route_parts: list[ColumnElement[int]] = []
        resource_parts: list[ColumnElement[int]] = []
        for term in terms:
            route_parts += [
                _weight(_contains(DocRoute.name, term), 4),
                _weight(_contains(DocRoute.section, term), 2),
                _weight(_contains(DocRoute.description, term), 2),
                _weight(_contains(DocRoute.url, term), 1),
            ]
            resource_parts.append(_weight(_contains(Resource.title, term), 1))
        route_score = _total(route_parts)
        score = route_score + _total(resource_parts)

        stmt = (
            select(DocRoute)
            .join(DocRoute.resource)
            .options(
                selectinload(DocRoute.resource).selectinload(Resource.source),
                selectinload(DocRoute.resource).selectinload(Resource.tag_links).selectinload(ResourceTag.tag),
                # format_card's summary falls back to the skill/article body when there is no description.
                selectinload(DocRoute.resource).selectinload(Resource.skill_row),
                selectinload(DocRoute.resource).selectinload(Resource.article_row),
            )
            .where(route_score > 0)
            .order_by(score.desc(), DocRoute.section.asc(), DocRoute.name.asc(), DocRoute.id)
        )
        if section:
            stmt = stmt.where(_equals_ci(DocRoute.section, section))
        if source:
            stmt = stmt.where(_has_source(source))
        if tag:
            stmt = stmt.where(_has_tag(tag))

        result = await self.session.execute(stmt.offset(offset).limit(limit))
        return list(result.scalars().unique().all())

    async def get_doc_route(self, route_id: UUID) -> DocRoute | None:
        parent = selectinload(DocRoute.resource)
        result = await self.session.execute(
            select(DocRoute)
            .options(
                parent.selectinload(Resource.source),
                parent.selectinload(Resource.tag_links).selectinload(ResourceTag.tag),
                parent.selectinload(Resource.repository_row),
                parent.selectinload(Resource.article_row),
                parent.selectinload(Resource.skill_row),
                # format_detail reports route_count even when the sibling routes are not returned.
                parent.selectinload(Resource.doc_routes),
            )
            .where(DocRoute.id == route_id)
        )
        return result.scalar_one_or_none()

    async def list_distinct_route_sections(self, resource_id: UUID) -> list[str]:
        """Return all distinct section names for a given documentation resource."""
        result = await self.session.execute(
            select(DocRoute.section)
            .where(DocRoute.resource_id == resource_id)
            .distinct()
            .order_by(DocRoute.section.asc())
        )
        return [row for row in result.scalars().all() if row]

    @staticmethod
    def _dedupe_ci(titles: list[str]) -> list[str]:
        """Filters match titles case-insensitively, so 'docs' and 'Docs' are one value."""
        seen: dict[str, str] = {}
        for title in titles:
            seen.setdefault(title.strip().lower(), title.strip())
        return sorted(seen.values(), key=str.lower)

    async def list_distinct_tag_titles(self) -> list[str]:
        """Tag titles that are attached to at least one resource."""
        stmt = select(Tag.title).where(exists().where(ResourceTag.tag_id == Tag.id)).distinct()
        return self._dedupe_ci(list((await self.session.execute(stmt)).scalars().all()))

    async def list_distinct_source_titles(self) -> list[str]:
        """Source titles that own at least one resource."""
        stmt = select(Source.title).where(exists().where(Resource.source_id == Source.id)).distinct()
        return self._dedupe_ci(list((await self.session.execute(stmt)).scalars().all()))

    async def count_doc_routes(self) -> int:
        result = await self.session.execute(select(func.count()).select_from(DocRoute))
        return int(result.scalar_one())

    async def count_resources_by_type(self) -> dict[str, int]:
        """Resource counts by displayed kind (same precedence as infer_kind), so they add up to the total."""
        kinds = ("repository", "documentation", "article", "skill", "resource")
        columns = [func.count().label("total")] + [
            func.count().filter(kind_filter(kind)).label(kind) for kind in kinds
        ]
        row = (await self.session.execute(select(*columns).select_from(Resource))).one()
        return {
            "total": int(row.total),
            "repositories": int(row.repository),
            "documentation": int(row.documentation),
            "articles": int(row.article),
            "skills": int(row.skill),
            "other": int(row.resource),
        }

    async def list_articles(
        self, tag: str | None = None, source: str | None = None, limit: int = 20, offset: int = 0
    ) -> list[Resource]:
        """Resources flagged is_article (the ones with an inline body), eager-loading the body."""
        stmt = self._base_resource_query().where(
            Resource.is_article.is_(True), Resource.article_row.has(), *self._resource_filters(tag, source, None)
        )
        result = await self.session.execute(stmt.offset(offset).limit(limit))
        return list(result.scalars().unique().all())

    async def list_skills(
        self, tag: str | None = None, source: str | None = None, limit: int = 50, offset: int = 0
    ) -> list[Resource]:
        """Resources flagged is_skill, eager-loading the skill body."""
        stmt = self._base_resource_query().where(
            Resource.is_skill.is_(True), Resource.skill_row.has(), *self._resource_filters(tag, source, None)
        )
        result = await self.session.execute(stmt.offset(offset).limit(limit))
        return list(result.scalars().unique().all())

    async def search_skills(
        self, query: str, tag: str | None = None, source: str | None = None, limit: int = 10
    ) -> list[Resource]:
        """Rank skills by matched query terms over title, description and body."""
        terms = search_terms(query)
        if not terms:
            return []
        parts: list[ColumnElement[int]] = []
        for term in terms:
            parts += [
                _weight(_contains(Resource.title, term), 4),
                _weight(_contains(Resource.description, term), 2),
                _weight(exists().where(Skill.resource_id == Resource.id, _contains(Skill.body, term)), 1),
            ]
        score = _total(parts)
        stmt = (
            self._base_resource_query()
            .where(Resource.is_skill.is_(True), score > 0, *self._resource_filters(tag, source, None))
            .order_by(None)
            .order_by(score.desc(), Resource.created_at.desc(), Resource.id)
        )
        result = await self.session.execute(stmt.limit(limit))
        return list(result.scalars().unique().all())
