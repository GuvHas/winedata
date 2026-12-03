"""The archive `search_wines` reads stays complete, and "current" stays true.

Each test here started as a reproduction of a reported failure:

* an index that stops listing a category must not erase that category's
  saved wines, which may no longer be recoverable from the site;
* a current release that was fetched successfully is the current release,
  even when an older record shares its publication date;
* a poll that fails outright leaves what is on display marked as saved,
  not fresh;
* a cached record that would break a consumer is dropped on load, alone,
  rather than breaking every search.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant

from custom_components.munskankarna.api import CannotConnect
from custom_components.munskankarna.const import (
    CONF_HISTORY_COUNT,
    CONF_KINDS,
    DOMAIN,
    KIND_HITLISTAN,
    KIND_TILLFALLIGT,
    SERVICE_SEARCH_WINES,
)
from custom_components.munskankarna.coordinator import (
    MunskankarnaCoordinator,
    history_storage_key,
    merge_history,
)
from custom_components.munskankarna.mqtt_bridge import build_state_payload
from tests.helpers import build_release, build_wine, create_entry

ORIGINAL = "tillfalligt-sortiment-11-september-2026"
#: The same week, republished under a new id.
REPLACEMENT = "tillfalligt-sortiment-11-september-2026-uppdaterad"
HITLISTA = "hitlista-3-september-2026"

RELEASES = {
    ORIGINAL: build_release(ORIGINAL, KIND_TILLFALLIGT, "2026-09-11", wine_count=1),
    REPLACEMENT: build_release(REPLACEMENT, KIND_TILLFALLIGT, "2026-09-11", wine_count=1),
    HITLISTA: build_release(HITLISTA, KIND_HITLISTAN, "2026-09-03", wine_count=1),
}
PAGES = {
    ORIGINAL: [build_wine(ORIGINAL, "Gammal Etikett", 15.0)],
    REPLACEMENT: [build_wine(REPLACEMENT, "Ny Etikett", 16.0)],
    HITLISTA: [build_wine(HITLISTA, "Hitlistans Vin", 17.0)],
}
FIRST_INDEX = [RELEASES[ORIGINAL], RELEASES[HITLISTA]]
#: Hitlistan is missing, and Tillfälligt's release was replaced on the same date.
SECOND_INDEX = [RELEASES[REPLACEMENT]]


async def _fetch(self, release_id: str, title: str) -> dict:  # noqa: ANN001
    return {
        "release": dict(RELEASES[release_id]),
        "wines": [dict(w) for w in PAGES[release_id]],
        "warnings": [],
        "page_valid": True,
    }


def _site(index: list[dict]):  # noqa: ANN202
    """Patch the site to serve `index` and the release pages above."""
    return (
        patch.object(MunskankarnaCoordinator, "_async_fetch_index",
                     new=AsyncMock(return_value=list(index))),
        patch.object(MunskankarnaCoordinator, "_async_fetch_release", new=_fetch),
    )


async def _search(hass: HomeAssistant, **data: Any) -> dict[str, Any]:
    return await hass.services.async_call(
        DOMAIN, SERVICE_SEARCH_WINES, data, blocking=True, return_response=True
    )


async def _names(hass: HomeAssistant, **data: Any) -> list[str]:
    return [w["name"] for w in (await _search(hass, limit=100, **data))["wines"]]


# -- the acceptance test ------------------------------------------------------


async def test_two_polls_keep_the_archive_whole_and_current_true(
    hass: HomeAssistant,
) -> None:
    """Two categories load; then the index omits one and replaces the other.

    Asserted through the action the dashboard calls, then again after a
    reload, which restores from disk instead of from memory.
    """
    entry = create_entry(
        hass,
        options={CONF_KINDS: [KIND_TILLFALLIGT, KIND_HITLISTAN], CONF_HISTORY_COUNT: 1},
    )
    index, fetch = _site(FIRST_INDEX)
    with index, fetch:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert await _names(hass) == ["Hitlistans Vin", "Gammal Etikett"]

    index, fetch = _site(SECOND_INDEX)
    with index, fetch:
        await entry.runtime_data.async_refresh()
        await hass.async_block_till_done()

        async def assert_dashboard_view() -> None:
            response = await _search(hass, limit=100)
            rows = {w["name"]: w for w in response["wines"]}
            # The omitted category is still searchable, and says it is saved.
            assert "Hitlistans Vin" in rows
            assert rows["Hitlistans Vin"]["category_stale"] is True
            assert response["categories"][KIND_HITLISTAN]["stale"] is True
            assert response["categories"][KIND_HITLISTAN]["release_id"] == HITLISTA
            # The replacement is what "current" means now.
            assert await _names(hass, current_only=True, kinds=[KIND_TILLFALLIGT]) == [
                "Ny Etikett"
            ]
            assert response["categories"][KIND_TILLFALLIGT]["release_id"] == REPLACEMENT
            assert response["categories"][KIND_TILLFALLIGT]["stale"] is False
            current = hass.states.get("sensor.munskankarna_tillfalligt_sortiment")
            assert current.attributes["release_id"] == REPLACEMENT

        await assert_dashboard_view()

        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.LOADED
        await assert_dashboard_view()


# -- carrying a category the index stopped listing ---------------------------


async def test_a_category_missing_from_the_index_keeps_its_history_on_disk(
    hass: HomeAssistant, hass_storage: dict
) -> None:
    entry = create_entry(hass, options={CONF_KINDS: [KIND_TILLFALLIGT, KIND_HITLISTAN]})
    index, fetch = _site(FIRST_INDEX)
    with index, fetch:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    index, fetch = _site([RELEASES[ORIGINAL]])
    with index, fetch:
        await entry.runtime_data.async_refresh()
        await hass.async_block_till_done()

    coordinator: MunskankarnaCoordinator = entry.runtime_data
    assert [r["release"]["id"] for r in coordinator.archive()[KIND_HITLISTAN]] == [HITLISTA]
    assert coordinator.release_for(KIND_HITLISTAN)["stale"] is True
    saved = hass_storage[history_storage_key(entry.entry_id)]["data"]["history"]
    assert [r["release"]["id"] for r in saved[KIND_HITLISTAN]] == [HITLISTA]


# -- the fetched current release is authoritative -----------------------------


def _result(release_id: str, date: str | None) -> dict:
    return {"release": {"id": release_id, "date": date}, "wines": []}


def test_merge_puts_the_fetched_current_release_first_on_a_date_tie() -> None:
    existing = [_result("old", "2026-09-11"), _result("older", "2026-09-04")]
    incoming = [_result("new", "2026-09-11")]

    merged = merge_history(existing, incoming, 1, current_id="new")
    assert [r["release"]["id"] for r in merged] == ["new"]

    merged = merge_history(existing, incoming, 3, current_id="new")
    assert merged[0]["release"]["id"] == "new"


def test_merge_keeps_the_current_release_even_if_an_older_record_looks_newer() -> None:
    """The index decides what is current; a stale record cannot outrank it."""
    existing = [_result("withdrawn", "2026-09-18")]
    incoming = [_result("current", "2026-09-11")]
    merged = merge_history(existing, incoming, 1, current_id="current")
    assert [r["release"]["id"] for r in merged] == ["current"]


# -- a failed poll is not fresh ----------------------------------------------


async def test_a_failed_poll_marks_every_category_stale(hass: HomeAssistant) -> None:
    entry = create_entry(hass, options={CONF_KINDS: [KIND_TILLFALLIGT, KIND_HITLISTAN]})
    index, fetch = _site(FIRST_INDEX)
    with index, fetch:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    coordinator: MunskankarnaCoordinator = entry.runtime_data
    checked = {kind: coordinator.last_checked(kind) for kind in coordinator.kinds}
    assert not any(row["stale"] for row in coordinator.category_freshness().values())

    with patch.object(MunskankarnaCoordinator, "_async_fetch_index",
                      new=AsyncMock(side_effect=CannotConnect("down"))):
        await coordinator.async_refresh()
        await hass.async_block_till_done()
    assert coordinator.last_update_success is False

    freshness = coordinator.category_freshness()
    assert all(row["stale"] for row in freshness.values())
    # The last successful check is still reported, not erased.
    assert {kind: row["last_checked"] for kind, row in freshness.items()} == checked

    response = await _search(hass, limit=100)
    assert response["wines"] and all(w["category_stale"] for w in response["wines"])
    assert build_state_payload(coordinator, KIND_TILLFALLIGT)["stale"] is True
    assert all(r["stale"] for r in coordinator.as_payload()["releases"])

    # And the next good poll clears it.
    index, fetch = _site(FIRST_INDEX)
    with index, fetch:
        await coordinator.async_refresh()
        await hass.async_block_till_done()
    assert not any(row["stale"] for row in coordinator.category_freshness().values())
    assert build_state_payload(coordinator, KIND_TILLFALLIGT)["stale"] is False


# -- malformed cache records --------------------------------------------------


def _stored(entry_id: str, history: dict) -> dict:
    return {
        "version": 1,
        "key": history_storage_key(entry_id),
        "data": {"history": history, "seen": None},
    }


def _cached(release_id: str, date: str, wines: list[dict], **release: Any) -> dict:
    record = {
        "release": {**build_release(release_id, KIND_TILLFALLIGT, date,
                                    wine_count=len(wines)), **release},
        "wines": wines,
    }
    return {
        **record,
        "release": {k: v for k, v in record["release"].items() if v is not _MISSING},
    }


_MISSING = object()
CURRENT = "tillfalligt-sortiment-18-september-2026"
OLDER = "tillfalligt-sortiment-4-september-2026"


@pytest.mark.parametrize(
    ("label", "bad_record"),
    [
        ("missing wine_count", lambda: _cached(OLDER, "2026-09-04",
                                               [build_wine(OLDER, "Ok")],
                                               wine_count=_MISSING)),
        ("string score", lambda: _cached(OLDER, "2026-09-04",
                                         [{**build_wine(OLDER, "Ok"), "score": "15,5"}])),
        ("list country", lambda: _cached(OLDER, "2026-09-04",
                                         [{**build_wine(OLDER, "Ok"), "country": ["x"]}])),
        ("string price", lambda: _cached(OLDER, "2026-09-04",
                                         [{**build_wine(OLDER, "Ok"), "price_sek": "199"}])),
        ("grapes not a list", lambda: _cached(OLDER, "2026-09-04",
                                              [{**build_wine(OLDER, "Ok"), "grapes": 5}])),
        ("missing summary", lambda: _cached(OLDER, "2026-09-04",
                                            [build_wine(OLDER, "Ok")], summary=_MISSING)),
    ],
)
async def test_a_record_that_would_break_a_consumer_is_dropped_alone(
    hass: HomeAssistant, hass_storage: dict, label: str, bad_record: Any
) -> None:
    """Sensors and search both survive; only the bad release is refetched."""
    entry = create_entry(hass, options={CONF_KINDS: [KIND_TILLFALLIGT],
                                        CONF_HISTORY_COUNT: 3})
    good = _cached(CURRENT, "2026-09-18", [build_wine(CURRENT, "Bra Vin")])
    hass_storage[history_storage_key(entry.entry_id)] = _stored(
        entry.entry_id, {KIND_TILLFALLIGT: [good, bad_record()]}
    )
    coordinator = MunskankarnaCoordinator(hass, entry)
    await coordinator.async_load_history()

    restored = coordinator.archive()[KIND_TILLFALLIGT]
    if label == "missing summary":
        # Normalised, not dropped: an absent optional field reads as None.
        assert [r["release"]["id"] for r in restored] == [CURRENT, OLDER]
        assert restored[1]["release"]["summary"] is None
    elif label == "missing wine_count":
        # Derivable, so normalised rather than refetched.
        assert [r["release"]["id"] for r in restored] == [CURRENT, OLDER]
        assert restored[1]["release"]["wine_count"] == 1
    else:
        assert [r["release"]["id"] for r in restored] == [CURRENT]

    # Whatever was kept is safe to project and search.
    from custom_components.munskankarna.search import SearchCriteria, search_archive
    from custom_components.munskankarna.sensor import release_summary

    for result in restored:
        release_summary(KIND_TILLFALLIGT, result)
    search_archive(coordinator.archive(), SearchCriteria(min_score=10, query="vin",
                                                         countries=("frankrike",),
                                                         max_price_sek=500))
