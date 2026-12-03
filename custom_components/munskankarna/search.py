"""Search the retained archive on demand.

The sensors carry a capped, best-first slice of each release because their
attributes are recorded and broadcast on every update. The archive in
`.storage` holds every wine of every retained release. This module answers
questions against that archive without a single request to Munskänkarna and
without a sensor per wine: the caller gets structured response data, and
nothing reaches the recorder.

The shape of a result row is a public interface. Automations and scripts index
into it, and a later CellarTracker comparison is meant to attach a `cellar`
block to each row alongside what is here. Fields may be added; existing ones
should not change meaning.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from .const import (
    DEFAULT_SEARCH_LIMIT,
    KIND_LABELS,
    MAX_SEARCH_LIMIT,
    SORT_NEWEST,
    SORT_PRICE,
    SORT_PRICE_PER_LITRE,
    SORT_SCORE,
)
from .coordinator import sort_wines, wine_sort_key
from .parser import ParseResult, WineDict
from .sensor import markdown_safe, wine_summary


def _fold(value: str | None) -> str:
    """Case- and whitespace-insensitive form for matching free text."""
    return " ".join((value or "").casefold().split())


def _folded(values: Iterable[str] | None) -> tuple[str, ...]:
    return tuple(f for f in (_fold(v) for v in values or ()) if f)


@dataclass(frozen=True, slots=True)
class SearchCriteria:
    """What to look for. Every filter left empty matches everything.

    A filter that was set fails a wine whose field is missing: asking for
    wines under 300 kr does not return wines with no price listed.
    """

    kinds: tuple[str, ...] = ()
    colors: tuple[str, ...] = ()
    #: Exact, case-insensitive: "italien" matches "Italien", not "Italienska".
    countries: tuple[str, ...] = ()
    #: Substring, case-insensitive: "rioja" matches "Rioja Alta".
    regions: tuple[str, ...] = ()
    #: Substring, case-insensitive, so "Antinori" finds "Marchesi Antinori".
    producers: tuple[str, ...] = ()
    #: Substring over name, full name, producer and grapes.
    query: str | None = None
    values: tuple[str, ...] = ()
    min_score: float | None = None
    max_score: float | None = None
    min_price_sek: float | None = None
    max_price_sek: float | None = None
    release_ids: tuple[str, ...] = ()
    #: ISO date; releases dated before it are skipped, as are undated ones.
    released_since: str | None = None
    #: Only each category's newest retained release.
    current_only: bool = False
    sort: str = SORT_SCORE
    limit: int = DEFAULT_SEARCH_LIMIT
    include_notes: bool = False

    # Folded once, not per wine.
    _countries: tuple[str, ...] = field(init=False, repr=False, compare=False)
    _regions: tuple[str, ...] = field(init=False, repr=False, compare=False)
    _producers: tuple[str, ...] = field(init=False, repr=False, compare=False)
    _query: str = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "_countries", _folded(self.countries))
        object.__setattr__(self, "_regions", _folded(self.regions))
        object.__setattr__(self, "_producers", _folded(self.producers))
        object.__setattr__(self, "_query", _fold(self.query))

    @classmethod
    def from_service_data(cls, data: dict[str, Any]) -> SearchCriteria:
        """Build from an already-validated service call."""
        since = data.get("released_since")
        limit = int(data.get("limit", DEFAULT_SEARCH_LIMIT))
        return cls(
            kinds=tuple(data.get("kinds") or ()),
            colors=tuple(data.get("colors") or ()),
            countries=tuple(data.get("countries") or ()),
            regions=tuple(data.get("regions") or ()),
            producers=tuple(data.get("producers") or ()),
            query=data.get("query") or None,
            values=tuple(data.get("values") or ()),
            min_score=data.get("min_score"),
            max_score=data.get("max_score"),
            min_price_sek=data.get("min_price_sek"),
            max_price_sek=data.get("max_price_sek"),
            release_ids=tuple(data.get("release_ids") or ()),
            released_since=since.isoformat() if hasattr(since, "isoformat") else since,
            current_only=bool(data.get("current_only", False)),
            sort=data.get("sort") or SORT_SCORE,
            limit=max(1, min(limit, MAX_SEARCH_LIMIT)),
            include_notes=bool(data.get("include_notes", False)),
        )

    def as_dict(self) -> dict[str, Any]:
        """The criteria as applied, echoed back so a caller can show them."""
        return {
            "kinds": list(self.kinds),
            "colors": list(self.colors),
            "countries": list(self.countries),
            "regions": list(self.regions),
            "producers": list(self.producers),
            "query": self.query,
            "values": list(self.values),
            "min_score": self.min_score,
            "max_score": self.max_score,
            "min_price_sek": self.min_price_sek,
            "max_price_sek": self.max_price_sek,
            "release_ids": list(self.release_ids),
            "released_since": self.released_since,
            "current_only": self.current_only,
            "sort": self.sort,
            "limit": self.limit,
        }

    # -- matching ------------------------------------------------------------

    def release_matches(self, kind: str, result: ParseResult, position: int) -> bool:
        release = result["release"]
        if self.kinds and kind not in self.kinds:
            return False
        if self.current_only and position != 0:
            return False
        if self.release_ids and release["id"] not in self.release_ids:
            return False
        if self.released_since:
            date = release.get("date")
            if not date or date < self.released_since:
                return False
        return True

    def wine_matches(self, wine: WineDict) -> bool:
        if self.colors and wine.get("color") not in self.colors:
            return False
        if self.values and wine.get("value_rating") not in self.values:
            return False
        if self._countries and _fold(wine.get("country")) not in self._countries:
            return False
        if self._regions and not _contains_any(wine.get("region"), self._regions):
            return False
        if self._producers and not _contains_any(wine.get("producer"), self._producers):
            return False
        if self._query and not any(
            self._query in _fold(text)
            for text in (
                wine.get("name"),
                wine.get("full_name"),
                wine.get("producer"),
                *(wine.get("grapes") or ()),
            )
        ):
            return False
        score = wine.get("score")
        if self.min_score is not None and (score is None or score < self.min_score):
            return False
        if self.max_score is not None and (score is None or score > self.max_score):
            return False
        price = wine.get("price_sek")
        if self.min_price_sek is not None and (price is None or price < self.min_price_sek):
            return False
        return not (
            self.max_price_sek is not None and (price is None or price > self.max_price_sek)
        )


def _contains_any(value: str | None, needles: tuple[str, ...]) -> bool:
    haystack = _fold(value)
    return bool(haystack) and any(needle in haystack for needle in needles)


@dataclass(slots=True)
class _Match:
    kind: str
    result: ParseResult
    wine: WineDict
    #: 1-based position of the wine in its own release, best first.
    release_rank: int


def _ordered(matches: list[_Match], sort: str) -> list[_Match]:
    """Order matches. Every order falls back to the integration's own ranking."""
    if not matches:
        return matches
    # The integration's own ranking (score, verdict, price, name) as a stable
    # base, so ties in any other order still read best-first.
    ranked = sorted(matches, key=lambda m: wine_sort_key(m.wine))
    if sort == SORT_PRICE:
        return sorted(ranked, key=lambda m: _missing_last(m.wine.get("price_sek")))
    if sort == SORT_PRICE_PER_LITRE:
        return sorted(ranked, key=lambda m: _missing_last(m.wine.get("price_per_litre")))
    if sort == SORT_NEWEST:
        return sorted(
            ranked,
            key=lambda m: m.result["release"].get("date") or "",
            reverse=True,
        )
    return ranked


def _missing_last(value: float | None) -> tuple[int, float]:
    return (1, 0.0) if value is None else (0, float(value))


def _row(
    match: _Match,
    rank: int,
    freshness: dict[str, dict[str, Any]],
    include_notes: bool,
) -> dict[str, Any]:
    """One result: the wine, where it was published, and how fresh that is."""
    release = match.result["release"]
    category = freshness.get(match.kind, {})
    row: dict[str, Any] = {
        "rank": rank,
        "release_rank": match.release_rank,
        "id": match.wine["id"],
        **wine_summary(match.wine),
        "value_label": match.wine.get("value_label"),
        "appellation": markdown_safe(match.wine.get("appellation")),
        "kind": match.kind,
        "kind_label": KIND_LABELS.get(match.kind, match.kind),
        "release_id": release["id"],
        "release_title": markdown_safe(release.get("title")),
        "release_date": release.get("date"),
        "release_url": release.get("url"),
        "category_last_checked": category.get("last_checked"),
        # True when the release on display for this wine's category was
        # carried over from an earlier poll rather than confirmed by this one.
        "category_stale": bool(category.get("stale")),
    }
    if include_notes:
        row["tasting_note"] = match.wine.get("tasting_note")
    return row


def search_archive(
    archive: dict[str, list[ParseResult]],
    criteria: SearchCriteria,
    freshness: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Every wine in the archive that matches, ranked, with a total count.

    `total` counts every match; `wines` holds at most `limit` of them. The
    two are reported separately so "3 of 41 matches" can be told apart from
    "these are all of them".
    """
    freshness = freshness or {}
    matches: list[_Match] = []
    releases_searched = 0
    wines_searched = 0

    for kind, results in archive.items():
        for position, result in enumerate(results):
            if not criteria.release_matches(kind, result, position):
                continue
            releases_searched += 1
            # Wines are stored best-first by the coordinator; re-sorted here
            # anyway, so a release restored from an older cache ranks the same.
            for index, wine in enumerate(sort_wines(list(result["wines"])), start=1):
                wines_searched += 1
                if criteria.wine_matches(wine):
                    matches.append(_Match(kind, result, wine, index))

    ordered = _ordered(matches, criteria.sort)
    shown = ordered[: criteria.limit]

    return {
        "total": len(ordered),
        "returned": len(shown),
        "truncated": len(shown) < len(ordered),
        "searched": {"releases": releases_searched, "wines": wines_searched},
        "criteria": criteria.as_dict(),
        "categories": freshness,
        "wines": [
            _row(match, rank, freshness, criteria.include_notes)
            for rank, match in enumerate(shown, start=1)
        ],
    }

