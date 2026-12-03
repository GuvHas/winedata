"""The shipped blueprints, run end to end against a loaded integration.

`test_blueprints.py` validates their schema. These run the real automations:
the digest calls `munskankarna.search_wines` and has to turn its response into
one notification, and the bargain alert's new country, region and producer
filters have to read the fields the integration actually announces.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.components.automation.config import PLATFORM_SCHEMA
from homeassistant.components.blueprint.models import Blueprint, BlueprintInputs
from homeassistant.components.blueprint.schemas import BLUEPRINT_SCHEMA
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.setup import async_setup_component
from homeassistant.util.yaml import parse_yaml

from custom_components.munskankarna.const import CONF_KINDS, KIND_HITLISTAN, KIND_TILLFALLIGT
from custom_components.munskankarna.coordinator import MunskankarnaCoordinator
from custom_components.munskankarna.sensor import wine_summary
from tests.helpers import build_release, build_wine, create_entry

BLUEPRINT_DIR = Path(__file__).resolve().parents[1] / "blueprints" / "automation" / "munskankarna"
DIGEST = BLUEPRINT_DIR / "release_digest.yaml"
ALERT = BLUEPRINT_DIR / "fynd_alert.yaml"

OLD = "tillfalligt-sortiment-4-september-2026"
NEW = "tillfalligt-sortiment-11-september-2026"
HITLISTA = "hitlista-3-september-2026"


def _wine(release_id: str, name: str, score: float | None, **fields: Any) -> dict:
    wine = build_wine(release_id, name, score, price=fields.pop("price", 199.0),
                      value=fields.pop("value", "prisvart"))
    wine.update(fields)
    return wine


PAGES = {
    OLD: [_wine(OLD, "Förra Veckan", 16.0)],
    HITLISTA: [_wine(HITLISTA, "Hitlistan", 16.0)],
    NEW: [
        _wine(NEW, "Barolo", 17.0, country="Italien", price=289.0),
        _wine(NEW, "Rioja", 16.0, country="Spanien", price=199.0, value="fynd"),
        _wine(NEW, "Chianti", 15.5, country="Italien", price=149.0),
        _wine(NEW, "För Dyr", 18.0, country="Italien", price=900.0),
        _wine(NEW, "Fransk", 17.5, country="Frankrike", price=250.0),
        _wine(NEW, "Svag", 12.0, country="Italien", price=99.0),
    ],
}
RELEASES = {
    OLD: build_release(OLD, KIND_TILLFALLIGT, "2026-09-04"),
    NEW: build_release(NEW, KIND_TILLFALLIGT, "2026-09-11"),
    HITLISTA: build_release(HITLISTA, KIND_HITLISTAN, "2026-09-03"),
}


async def _fake_fetch(self, release_id: str, title: str) -> dict:  # noqa: ANN001
    wines = PAGES[release_id]
    return {
        "release": {**RELEASES[release_id], "wine_count": len(wines)},
        "wines": [dict(w) for w in wines],
        "warnings": [],
        "page_valid": True,
    }


def _automation(path: Path, inputs: dict[str, Any], automation_id: str) -> dict:
    blueprint = Blueprint(
        parse_yaml(path.read_text(encoding="utf-8")),
        path=str(path),
        expected_domain="automation",
        schema=BLUEPRINT_SCHEMA,
    )
    config = BlueprintInputs(
        blueprint, {"use_blueprint": {"path": path.name, "input": inputs}}
    ).async_substitute()
    config["id"] = automation_id
    config["alias"] = automation_id
    return config


def _capture(hass: HomeAssistant) -> list[dict]:
    sent: list[dict] = []

    async def notify(call: ServiceCall) -> None:
        sent.append(dict(call.data))

    hass.services.async_register("notify", "capture", notify)
    return sent


async def _publish_a_new_release(hass: HomeAssistant) -> None:
    """Load an install that has seen last week, then let this week land."""
    entry = create_entry(hass, options={CONF_KINDS: [KIND_TILLFALLIGT, KIND_HITLISTAN]})
    with (
        patch.object(MunskankarnaCoordinator, "_async_fetch_index",
                     new=AsyncMock(return_value=[RELEASES[OLD], RELEASES[HITLISTA]])),
        patch.object(MunskankarnaCoordinator, "_async_fetch_release", new=_fake_fetch),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    with (
        patch.object(MunskankarnaCoordinator, "_async_fetch_index",
                     new=AsyncMock(return_value=list(RELEASES.values()))),
        patch.object(MunskankarnaCoordinator, "_async_fetch_release", new=_fake_fetch),
    ):
        await entry.runtime_data.async_refresh()
        await hass.async_block_till_done()


@pytest.mark.parametrize("path", [DIGEST, ALERT], ids=lambda p: p.stem)
async def test_the_defaults_produce_a_valid_automation(
    hass: HomeAssistant, path: Path
) -> None:
    PLATFORM_SCHEMA(_automation(path, {}, "defaults"))


async def test_one_digest_per_release_with_the_matching_wines(hass: HomeAssistant) -> None:
    """The example from the request: Italian or Spanish, 16+, under 300 kr."""
    sent = _capture(hass)
    config = _automation(
        DIGEST,
        {"notify_action": "notify.capture", "min_score": 16, "max_price": 300,
         "countries": ["italien", "Spanien"], "shown": 3},
        "digest",
    )
    assert await async_setup_component(hass, "automation", {"automation": [config]})
    await hass.async_block_till_done()

    await _publish_a_new_release(hass)

    assert len(sent) == 1, f"expected one digest, got {len(sent)}"
    (digest,) = sent
    assert digest["title"] == "Tillfälligt sortiment: 2 viner matchade"
    message = digest["message"]
    assert message.index("Barolo") < message.index("Rioja"), "not best first"
    for absent in ("Chianti", "För Dyr", "Fransk", "Svag", "Förra Veckan"):
        assert absent not in message
    assert message.splitlines() == [
        "Barolo 2020 — 17.0/20, 289 kr",
        "Rioja 2020 — 16.0/20, 199 kr ⭐",
    ]
    assert digest["data"]["url"] == RELEASES[NEW]["url"]


async def test_the_digest_says_how_many_it_left_out(hass: HomeAssistant) -> None:
    sent = _capture(hass)
    config = _automation(
        DIGEST, {"notify_action": "notify.capture", "min_score": 0, "shown": 2}, "digest"
    )
    assert await async_setup_component(hass, "automation", {"automation": [config]})
    await hass.async_block_till_done()

    await _publish_a_new_release(hass)

    (digest,) = sent
    assert "6 viner matchade" in digest["title"]
    assert "… och 4 till" in digest["message"]


async def test_a_release_with_no_match_sends_nothing(hass: HomeAssistant) -> None:
    sent = _capture(hass)
    config = _automation(
        DIGEST, {"notify_action": "notify.capture", "producers": ["Ingen Sådan"]}, "digest"
    )
    assert await async_setup_component(hass, "automation", {"automation": [config]})
    await hass.async_block_till_done()

    await _publish_a_new_release(hass)

    assert sent == []


@pytest.mark.parametrize(
    ("inputs", "notified"),
    [
        ({"countries": ["frankrike"]}, True),
        ({"countries": ["Italien"]}, False),
        ({"regions": ["bord"]}, True),
        ({"regions": ["Rioja"]}, False),
        ({"producers": ["test"]}, True),
        ({"producers": ["Antinori"]}, False),
    ],
)
async def test_the_bargain_alert_filters_by_origin_and_producer(
    hass: HomeAssistant, inputs: dict[str, Any], notified: bool
) -> None:
    """build_wine is a Bordeaux from Frankrike by Test Producer."""
    sent = _capture(hass)
    config = _automation(ALERT, {"notify_action": "notify.capture", **inputs}, "alert")
    assert await async_setup_component(hass, "automation", {"automation": [config]})
    await hass.async_block_till_done()

    wine = build_wine("r1", "Ett Vin", score=16.0)
    hass.bus.async_fire(
        "munskankarna_wine_released",
        {"kind": KIND_TILLFALLIGT, "kind_label": "Tillfälligt sortiment",
         "release_id": "r1", "release_date": "2026-09-11", **wine_summary(wine)},
    )
    await hass.async_block_till_done()

    assert bool(sent) is notified


async def test_bargains_only_narrows_the_digest(hass: HomeAssistant) -> None:
    sent = _capture(hass)
    config = _automation(
        DIGEST,
        {"notify_action": "notify.capture", "bargains_only": True, "min_score": 0},
        "digest",
    )
    assert await async_setup_component(hass, "automation", {"automation": [config]})
    await hass.async_block_till_done()

    await _publish_a_new_release(hass)

    (digest,) = sent
    assert digest["message"] == "Rioja 2020 — 16.0/20, 199 kr ⭐"


async def test_the_digest_works_with_two_entries_loaded(hass: HomeAssistant) -> None:
    """The event names its entry, so the search is not ambiguous."""
    other = create_entry(hass, data={"base_url": "https://example.invalid"},
                         options={CONF_KINDS: [KIND_HITLISTAN]})
    with (
        patch.object(MunskankarnaCoordinator, "_async_fetch_index",
                     new=AsyncMock(return_value=[RELEASES[HITLISTA]])),
        patch.object(MunskankarnaCoordinator, "_async_fetch_release", new=_fake_fetch),
    ):
        assert await hass.config_entries.async_setup(other.entry_id)
        await hass.async_block_till_done()

    sent = _capture(hass)
    config = _automation(
        DIGEST, {"notify_action": "notify.capture", "min_score": 0}, "digest"
    )
    assert await async_setup_component(hass, "automation", {"automation": [config]})
    await hass.async_block_till_done()

    await _publish_a_new_release(hass)

    (digest,) = sent
    assert digest["title"] == "Tillfälligt sortiment: 6 viner matchade"
