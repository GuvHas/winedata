"""Searching the retained archive with `munskankarna.search_wines`.

The sensors carry a capped, best-first slice of each release. The archive holds
every wine, and the point of the action is to answer questions the sensors
cannot: a wine ranked 26th is invisible in a sensor showing ten, and must not
be invisible to a search.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
import voluptuous as vol
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError

from custom_components.munskankarna.api import CannotConnect
from custom_components.munskankarna.const import (
    CONF_KINDS,
    CONF_TOP_COUNT,
    DOMAIN,
    KIND_HITLISTAN,
    KIND_TILLFALLIGT,
    SERVICE_SEARCH_WINES,
)
from custom_components.munskankarna.coordinator import MunskankarnaCoordinator
from custom_components.munskankarna.events import Announcer
from custom_components.munskankarna.search import SearchCriteria, search_archive
from tests.helpers import build_release, build_wine, create_entry

CURRENT = "tillfalligt-sortiment-11-september-2026"
PREVIOUS = "tillfalligt-sortiment-4-september-2026"
HITLISTA = "hitlista-3-september-2026"

INDEX = [
    build_release(CURRENT, KIND_TILLFALLIGT, "2026-09-11"),
    build_release(PREVIOUS, KIND_TILLFALLIGT, "2026-09-04"),
    build_release(HITLISTA, KIND_HITLISTAN, "2026-09-03"),
]
DATES = {r["id"]: r["date"] for r in INDEX}
KINDS = {r["id"]: r["kind"] for r in INDEX}


def _wine(release_id: str, name: str, score: float | None, **fields: Any) -> dict:
    price = fields.pop("price", 199.0)
    value = fields.pop("value", "prisvart")
    wine = build_wine(release_id, name, score, price=price, value=value)
    wine.update(fields)
    return wine


def _current_release() -> list[dict]:
    """30 wines: 25 French wines that outscore the one Spanish red at 26th."""
    wines = [
        _wine(CURRENT, f"Fransk {n:02d}", 18.0 - n * 0.1) for n in range(25)
    ]
    wines.append(
        _wine(CURRENT, "Bästa Spanska", 15.5, country="Spanien", region="Rioja Alta",
              producer="Bodegas Muga", price=249.0, vintage=2019)
    )
    wines.extend(
        _wine(CURRENT, f"Svag {n}", 11.0, color="white") for n in range(4)
    )
    return wines


PAGES = {
    CURRENT: _current_release(),
    PREVIOUS: [
        _wine(PREVIOUS, "Toscana Fynd", 16.5, country="Italien", region="Toscana",
              producer="Marchesi Antinori", price=189.0, value="fynd"),
        _wine(PREVIOUS, "Dyr Barolo", 17.5, country="Italien", region="Piemonte",
              producer="Giacomo Conterno", price=899.0),
        _wine(PREVIOUS, "Utan Pris", 16.0, country="Italien", price=None),
        _wine(PREVIOUS, "Utan Betyg", None, country="Italien", price=150.0),
    ],
    HITLISTA: [
        _wine(HITLISTA, "Hitlistans Spanjor", 16.0, country="SPANIEN", region="Priorat",
              price=279.0, value="fynd"),
    ],
}


async def _fake_fetch(self, release_id: str, title: str) -> dict:  # noqa: ANN001
    wines = PAGES[release_id]
    return {
        "release": build_release(release_id, KINDS[release_id], DATES[release_id],
                                 wine_count=len(wines)),
        "wines": [dict(w) for w in wines],
        "warnings": [],
        "page_valid": True,
    }


@pytest.fixture
async def loaded(hass: HomeAssistant):
    """The integration set up with three releases and a 10-wine sensor cap."""
    entry = create_entry(
        hass, options={CONF_KINDS: [KIND_TILLFALLIGT, KIND_HITLISTAN], CONF_TOP_COUNT: 10}
    )
    with (
        patch.object(MunskankarnaCoordinator, "_async_fetch_index",
                     new=AsyncMock(return_value=list(INDEX))),
        patch.object(MunskankarnaCoordinator, "_async_fetch_release", new=_fake_fetch),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


async def _search(hass: HomeAssistant, **data: Any) -> dict[str, Any]:
    return await hass.services.async_call(
        DOMAIN, SERVICE_SEARCH_WINES, data, blocking=True, return_response=True
    )


# -- the acceptance test ------------------------------------------------------


async def test_a_wine_ranked_beyond_the_sensor_cap_is_still_found(
    hass: HomeAssistant, loaded
) -> None:
    """The reason the action exists.

    The best Spanish red is 26th in its release. The sensor shows ten wines,
    so filtering its attributes can never find it; the search must.
    """
    shown = hass.states.get("sensor.munskankarna_tillfalligt_sortiment").attributes["wines"]
    assert len(shown) == 10
    assert all(w["country"] != "Spanien" for w in shown), "precondition: not on the sensor"

    response = await _search(
        hass, countries=["Spanien"], colors=["red"], kinds=[KIND_TILLFALLIGT], limit=10
    )

    assert response["total"] == 1
    (wine,) = response["wines"]
    assert wine["name"] == "Bästa Spanska"
    assert wine["release_rank"] == 26
    assert wine["vintage"] == 2019
    assert wine["release_date"] == "2026-09-11"
    assert wine["release_id"] == CURRENT
    assert wine["category_last_checked"], "the category's last check is missing"


async def test_the_example_from_the_request(hass: HomeAssistant, loaded) -> None:
    """Italian or Spanish reds, at least 16/20, under 300 kr — across every release."""
    response = await _search(
        hass, countries=["Italien", "Spanien"], colors=["red"], min_score=16,
        max_price_sek=300, limit=10,
    )

    names = [w["name"] for w in response["wines"]]
    # Across both categories and both retained Tillfälligt releases, best first.
    assert names == ["Toscana Fynd", "Hitlistans Spanjor"]
    # "Utan Pris" has no price and fails a price filter that was set; "Dyr
    # Barolo" is too expensive; "Bästa Spanska" scores 15.5.
    assert response["total"] == 2
    assert response["returned"] == 2
    assert response["truncated"] is False
    assert [w["kind"] for w in response["wines"]] == [KIND_TILLFALLIGT, KIND_HITLISTAN]


async def test_the_total_is_reported_apart_from_the_rows_returned(
    hass: HomeAssistant, loaded
) -> None:
    response = await _search(hass, kinds=[KIND_TILLFALLIGT], limit=3)

    assert response["returned"] == 3
    assert response["total"] == 34  # 30 current + 4 previous
    assert response["truncated"] is True
    assert [w["rank"] for w in response["wines"]] == [1, 2, 3]
    assert response["searched"] == {"releases": 2, "wines": 34}


async def test_no_request_is_made_to_munskankarna(hass: HomeAssistant, loaded) -> None:
    """Searching reads the archive the coordinator already holds."""
    with (
        patch.object(MunskankarnaCoordinator, "_async_fetch_index",
                     new=AsyncMock(side_effect=AssertionError("index fetched"))),
        patch.object(MunskankarnaCoordinator, "_async_fetch_release",
                     new=AsyncMock(side_effect=AssertionError("release fetched"))),
        patch.object(MunskankarnaCoordinator, "_client",
                     side_effect=AssertionError("client built")),
    ):
        for _ in range(5):
            await _search(hass, min_score=10, limit=100)


async def test_every_row_says_when_it_was_published_and_checked(
    hass: HomeAssistant, loaded
) -> None:
    response = await _search(hass, limit=100)

    assert response["total"] == 35
    for wine in response["wines"]:
        assert wine["release_date"]
        assert "vintage" in wine
        assert wine["category_last_checked"]
        assert wine["category_stale"] is False
    assert set(response["categories"]) == {KIND_TILLFALLIGT, KIND_HITLISTAN}


# -- filters ----------------------------------------------------------------


async def test_country_matching_ignores_case_but_not_spelling(
    hass: HomeAssistant, loaded
) -> None:
    response = await _search(hass, countries=["spanien"], limit=100)
    assert {w["name"] for w in response["wines"]} == {"Bästa Spanska", "Hitlistans Spanjor"}

    assert (await _search(hass, countries=["Span"]))["total"] == 0


async def test_regions_and_producers_match_a_substring(hass: HomeAssistant, loaded) -> None:
    assert [w["name"] for w in (await _search(hass, regions=["rioja"]))["wines"]] == [
        "Bästa Spanska"
    ]
    assert [w["name"] for w in (await _search(hass, producers=["antinori"]))["wines"]] == [
        "Toscana Fynd"
    ]


async def test_a_set_filter_excludes_wines_missing_that_field(
    hass: HomeAssistant, loaded
) -> None:
    italian = await _search(hass, countries=["Italien"], limit=100)
    assert italian["total"] == 4

    scored = await _search(hass, countries=["Italien"], min_score=0, limit=100)
    assert "Utan Betyg" not in {w["name"] for w in scored["wines"]}

    priced = await _search(hass, countries=["Italien"], max_price_sek=100000, limit=100)
    assert "Utan Pris" not in {w["name"] for w in priced["wines"]}


async def test_values_and_free_text(hass: HomeAssistant, loaded) -> None:
    fynd = await _search(hass, values=["fynd"], limit=100)
    assert {w["name"] for w in fynd["wines"]} == {"Toscana Fynd", "Hitlistans Spanjor"}

    assert (await _search(hass, query="BAROLO"))["wines"][0]["name"] == "Dyr Barolo"


async def test_release_scoping(hass: HomeAssistant, loaded) -> None:
    """By id (what a digest uses), by date, and current-only."""
    by_id = await _search(hass, release_ids=[PREVIOUS], limit=100)
    assert by_id["total"] == 4
    assert {w["release_id"] for w in by_id["wines"]} == {PREVIOUS}

    since = await _search(hass, released_since="2026-09-04", limit=100)
    assert {w["release_id"] for w in since["wines"]} == {CURRENT, PREVIOUS}

    current = await _search(hass, current_only=True, limit=100)
    assert {w["release_id"] for w in current["wines"]} == {CURRENT, HITLISTA}


async def test_sort_orders(hass: HomeAssistant, loaded) -> None:
    cheapest = await _search(hass, countries=["Italien"], sort="price", limit=100)
    # The wine with no price sorts last rather than first.
    assert [w["name"] for w in cheapest["wines"]] == [
        "Utan Betyg", "Toscana Fynd", "Dyr Barolo", "Utan Pris"
    ]

    newest = await _search(hass, min_score=16, sort="newest", limit=100)
    dates = [w["release_date"] for w in newest["wines"]]
    assert dates == sorted(dates, reverse=True)


async def test_invalid_input_is_rejected(hass: HomeAssistant, loaded) -> None:
    for bad in ({"colors": ["blue"]}, {"min_score": 25}, {"limit": 0},
                {"limit": 101}, {"sort": "random"}, {"kinds": ["nope"]}):
        with pytest.raises(vol.Invalid):
            await _search(hass, **bad)


async def test_text_fields_are_markdown_safe(hass: HomeAssistant, loaded) -> None:
    """Rows are templated into notifications and markdown cards."""
    coordinator: MunskankarnaCoordinator = loaded.runtime_data
    archive = coordinator.archive()
    archive[KIND_HITLISTAN][0]["wines"][0]["name"] = "Vin](javascript:alert(1))[x"

    (wine,) = (await _search(hass, kinds=[KIND_HITLISTAN]))["wines"]
    assert "[" not in wine["name"] and "]" not in wine["name"]


def test_an_empty_archive_returns_an_empty_answer() -> None:
    response = search_archive({}, SearchCriteria())
    assert response["total"] == 0
    assert response["wines"] == []
    assert response["truncated"] is False


# -- targeting --------------------------------------------------------------


async def test_not_loaded_is_a_clear_error(hass: HomeAssistant, loaded) -> None:
    with pytest.raises(ServiceValidationError):
        await _search(hass, config_entry_id="not-an-entry")


async def test_the_service_is_removed_with_the_last_entry(
    hass: HomeAssistant, loaded
) -> None:
    assert hass.services.has_service(DOMAIN, SERVICE_SEARCH_WINES)
    assert await hass.config_entries.async_unload(loaded.entry_id)
    assert not hass.services.has_service(DOMAIN, SERVICE_SEARCH_WINES)


# -- freshness --------------------------------------------------------------


async def test_freshness_is_tracked_per_category(hass: HomeAssistant, loaded) -> None:
    """One category failing to refresh keeps its old check time and is flagged."""
    coordinator: MunskankarnaCoordinator = loaded.runtime_data
    before = coordinator.last_checked(KIND_HITLISTAN)
    assert before is not None

    # Make the earlier check visibly older, then refresh with Hitlistan down.
    old = (datetime.fromisoformat(before) - timedelta(days=2)).isoformat()
    coordinator._checked[KIND_HITLISTAN] = old

    async def hitlistan_down(self, release_id: str, title: str) -> dict:  # noqa: ANN001
        if release_id == HITLISTA:
            raise CannotConnect("down")
        return await _fake_fetch(self, release_id, title)

    with (
        patch.object(MunskankarnaCoordinator, "_async_fetch_index",
                     new=AsyncMock(return_value=list(INDEX))),
        patch.object(MunskankarnaCoordinator, "_async_fetch_release", new=hitlistan_down),
    ):
        await coordinator.async_refresh()
        await hass.async_block_till_done()

    freshness = coordinator.category_freshness()
    assert freshness[KIND_HITLISTAN]["last_checked"] == old
    assert freshness[KIND_HITLISTAN]["stale"] is True
    assert freshness[KIND_TILLFALLIGT]["stale"] is False
    assert freshness[KIND_TILLFALLIGT]["last_checked"] > old

    # The dashboard reads it from the sensors.
    hitlista = hass.states.get("sensor.munskankarna_hitlista").attributes
    assert hitlista["last_checked"] == old and hitlista["stale"] is True
    rows = {
        r["kind"]: r
        for r in hass.states.get("sensor.munskankarna_latest_release").attributes["releases"]
    }
    assert rows[KIND_HITLISTAN]["last_checked"] == old
    assert rows[KIND_HITLISTAN]["stale"] is True
    assert rows[KIND_TILLFALLIGT]["stale"] is False

    # And a search says so on the rows it returns.
    (wine,) = (await _search(hass, kinds=[KIND_HITLISTAN]))["wines"]
    assert wine["category_stale"] is True
    assert wine["category_last_checked"] == old


async def test_check_times_survive_a_restart(
    hass: HomeAssistant, hass_storage: dict, loaded
) -> None:
    coordinator: MunskankarnaCoordinator = loaded.runtime_data
    checked = coordinator.last_checked(KIND_TILLFALLIGT)
    key = f"{DOMAIN}.freshness_{loaded.entry_id}"
    assert hass_storage[key]["data"]["checked"][KIND_TILLFALLIGT] == checked

    restarted = MunskankarnaCoordinator(hass, loaded)
    await restarted.async_load_history()
    assert restarted.last_checked(KIND_TILLFALLIGT) == checked
    # Searchable from the restored archive before any poll.
    assert search_archive(restarted.archive(), SearchCriteria())["total"] == 35


async def test_a_corrupt_check_time_is_ignored(hass: HomeAssistant, hass_storage: dict) -> None:
    entry = create_entry(hass)
    hass_storage[f"{DOMAIN}.freshness_{entry.entry_id}"] = {
        "version": 1, "key": f"{DOMAIN}.freshness_{entry.entry_id}",
        "data": {"checked": {KIND_TILLFALLIGT: "not a time", KIND_HITLISTAN: 5}},
    }
    coordinator = MunskankarnaCoordinator(hass, entry)
    await coordinator.async_load_history()
    assert coordinator.last_checked(KIND_TILLFALLIGT) is None
    assert coordinator.last_checked(KIND_HITLISTAN) is None


async def test_removing_the_entry_removes_its_check_times(
    hass: HomeAssistant, hass_storage: dict, loaded
) -> None:
    key = f"{DOMAIN}.freshness_{loaded.entry_id}"
    assert key in hass_storage
    assert await hass.config_entries.async_remove(loaded.entry_id)
    await hass.async_block_till_done()
    assert hass_storage.get(key, {}).get("data") in (None, {})


# -- searching as a release is announced -------------------------------------


async def test_a_release_is_searchable_when_it_is_announced(hass: HomeAssistant) -> None:
    """A digest searches the moment the release event fires.

    The event is fired inside the update, before `coordinator.data` is
    assigned, so a search that only read `data` would miss the very release
    it was triggered for.
    """
    entry = create_entry(hass, options={CONF_KINDS: [KIND_TILLFALLIGT, KIND_HITLISTAN]})
    first_index = [r for r in INDEX if r["id"] != CURRENT]
    with (
        patch.object(MunskankarnaCoordinator, "_async_fetch_index",
                     new=AsyncMock(return_value=first_index)),
        patch.object(MunskankarnaCoordinator, "_async_fetch_release", new=_fake_fetch),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    coordinator: MunskankarnaCoordinator = entry.runtime_data
    found: list[int] = []
    real_dispatch = Announcer.async_dispatch

    def dispatch(self, pending):  # noqa: ANN001, ANN202
        # The moment the events go out: what would a search see right now?
        for event_type, payload in pending.events:
            if event_type == "munskankarna_release_published":
                criteria = SearchCriteria(release_ids=(payload["release_id"],))
                found.append(search_archive(coordinator.archive(), criteria)["total"])
        return real_dispatch(self, pending)

    with (
        patch.object(MunskankarnaCoordinator, "_async_fetch_index",
                     new=AsyncMock(return_value=list(INDEX))),
        patch.object(MunskankarnaCoordinator, "_async_fetch_release", new=_fake_fetch),
        patch.object(Announcer, "async_dispatch", dispatch),
    ):
        await coordinator.async_refresh()
        await hass.async_block_till_done()

    assert found == [30]


async def test_the_dashboard_shows_freshness_per_category(
    hass: HomeAssistant, loaded
) -> None:
    """The shipped card renders 'last checked' per category, and flags cached ones."""
    import pathlib

    import yaml
    from homeassistant.helpers.template import Template

    dashboard = pathlib.PurePath(__file__).parents[1] / "dashboard" / (
        "munskankarna-lovelace.yaml"
    )
    text = await hass.async_add_executor_job(
        lambda: pathlib.Path(dashboard).read_text(encoding="utf-8")
    )
    cards: list[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            content = node.get("content")
            if isinstance(content, str) and "senast kontrollerad" in content:
                cards.append(content)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(yaml.safe_load(text))
    assert cards, "no freshness card in the dashboard"

    coordinator: MunskankarnaCoordinator = loaded.runtime_data
    coordinator._checked[KIND_HITLISTAN] = "2020-01-07T09:00:00+00:00"
    coordinator.data["releases"][KIND_HITLISTAN] = {
        **coordinator.data["releases"][KIND_HITLISTAN], "stale": True
    }
    coordinator.async_update_listeners()
    await hass.async_block_till_done()

    rendered = Template(cards[0], hass).async_render(parse_result=False)
    lines = [line for line in rendered.splitlines() if line.strip()]
    tillfalligt = next(line for line in lines if "Tillfälligt" in line)
    hitlista = next(line for line in lines if "Hitlista" in line)
    assert "senast kontrollerad i dag" in tillfalligt
    assert "visar sparade resultat" not in tillfalligt
    assert "senast kontrollerad 2020-01-07" in hitlista
    assert "visar sparade resultat" in hitlista
