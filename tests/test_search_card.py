"""The "Sök viner" dashboard card and the action responses it renders.

The card holds no search logic: it sends `munskankarna.search_wines` over the
websocket with `return_response` and renders what comes back. These tests pin
both halves to one set of scenarios:

* every scenario in `fixtures/search_card/scenarios.json` is a request the
  card sends and the envelope Home Assistant returned for it. Here each one is
  replayed through the real websocket `call_service` command against a real
  coordinator, and must come back identical.
* `tests/frontend/search-card.test.mjs` drives the card in a browser and
  answers its calls only from that same file. A request the card builds that
  is not in the file fails the browser test.

So the browser tests cannot pass against a response the backend would not
produce. Regenerate after an intentional change with:

    UPDATE_SEARCH_CARD_FIXTURES=1 python -m pytest tests/test_search_card.py
"""

from __future__ import annotations

import json
import os
import pathlib
import re
from datetime import datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
import yaml
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

from custom_components.munskankarna import search_card
from custom_components.munskankarna.api import CannotConnect
from custom_components.munskankarna.const import (
    CONF_KINDS,
    CONF_TOP_COUNT,
    KIND_HITLISTAN,
    KIND_TILLFALLIGT,
)
from custom_components.munskankarna.coordinator import MunskankarnaCoordinator
from tests.helpers import build_release, build_wine, create_entry

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCENARIOS = ROOT / "tests" / "fixtures" / "search_card" / "scenarios.json"
CARD_JS = ROOT / "custom_components" / "munskankarna" / "frontend" / "munskankarna-search-card.js"
DASHBOARD = ROOT / "dashboard" / "munskankarna-lovelace.yaml"
README = ROOT / "README.md"

NOW = "2026-12-03T09:15:00+00:00"

CURRENT = "tillfalligt-sortiment-27-november-2026"
PREVIOUS = "tillfalligt-sortiment-20-november-2026"
HITLISTA = "hitlista-26-november-2026"

INDEX = [
    build_release(CURRENT, KIND_TILLFALLIGT, "2026-11-27",
                  title="Tillfälligt sortiment 27 november"),
    build_release(PREVIOUS, KIND_TILLFALLIGT, "2026-11-20",
                  title="Tillfälligt sortiment 20 november"),
    build_release(HITLISTA, KIND_HITLISTAN, "2026-11-26", title="Hitlista 26 november"),
]
DATES = {r["id"]: r["date"] for r in INDEX}
KINDS = {r["id"]: r["kind"] for r in INDEX}
LABELS = {"fynd": "Fynd", "prisvart": "Prisvärt", "mer-an-prisvart": "Mer än prisvärt"}


def _wine(release_id: str, name: str, score: float | None, **fields: Any) -> dict:
    price = fields.pop("price", 199.0)
    value = fields.pop("value", "prisvart")
    article = fields.pop("article_number", "9049001")
    wine = build_wine(release_id, name, score, price=price, value=value,
                      article_number=article, color=fields.pop("color", "red"))
    wine["value_label"] = LABELS.get(value) if value else None
    wine["full_name"] = f"{name} {fields.get('vintage', 2020)}"
    wine.update(fields)
    return wine


def _current() -> list[dict]:
    """The current release: the one Nebbiolo Fynd ranks 26th, past a 10-wine sensor."""
    wines = [
        _wine(CURRENT, f"Château Exempel {n:02d}", round(18.0 - n * 0.1, 1),
              value="fynd" if n in (0, 5, 12) else "prisvart", vintage=2018 + n % 5)
        for n in range(24)
    ]
    wines.append(_wine(CURRENT, "Rioja Reserva", 16.5, country="Spanien", region="Rioja",
                       producer="Bodegas Exempel", price=279.0, vintage=2019,
                       grapes=["tempranillo"]))
    wines.append(_wine(CURRENT, "Langhe Nebbiolo", 15.5, country="Italien",
                       region="Piemonte", producer="Produttori del Barbaresco",
                       price=229.0, vintage=2021, value="fynd", grapes=["nebbiolo"]))
    # Unlisted price, no vintage, no Systembolaget page: every gap at once.
    wines.append(_wine(CURRENT, "Nebbiolo utan pris", 14.0, country="Italien",
                       region=None, producer=None, price=None, vintage=None,
                       value=None, article_number=None, grapes=["nebbiolo"]))
    wines.extend(_wine(CURRENT, f"Vitt {n}", 11.0, color="white", grapes=["riesling"],
                       country="Tyskland", region="Mosel") for n in range(3))
    return wines


PAGES = {
    CURRENT: _current(),
    PREVIOUS: [
        _wine(PREVIOUS, "Barolo Cannubi", 17.5, country="Italien", region="Piemonte",
              producer="Exempel Barolo", price=459.0, grapes=["nebbiolo"], vintage=2019),
        _wine(PREVIOUS, "Dyr Rioja", 17.0, country="Spanien", region="Rioja",
              price=349.0, grapes=["tempranillo"]),
        _wine(PREVIOUS, "Toscana Rosso", 16.5, country="Italien", region="Toscana",
              producer="Marchesi Exempel", price=189.0, value="fynd", grapes=["sangiovese"]),
        _wine(PREVIOUS, "Priorat Negre", 16.0, country="Spanien", region="Priorat",
              price=299.0, grapes=["garnacha"]),
        _wine(PREVIOUS, "Gattinara", 16.0, country="Italien", region="Piemonte",
              price=279.0, grapes=["nebbiolo"], vintage=2017),
    ],
    HITLISTA: [
        _wine(HITLISTA, "Ribera del Duero Crianza", 16.5, country="Spanien",
              region="Ribera del Duero", price=249.0, value="fynd", grapes=["tempranillo"]),
        _wine(HITLISTA, "Nebbiolo d'Alba", 15.0, country="Italien", region="Piemonte",
              price=189.0, grapes=["nebbiolo"]),
    ],
}

# What the card sends for each scenario: exactly its `service_data`.
REQUESTS: dict[str, dict[str, Any]] = {
    # "Red wines from Italy or Spain, at least 16/20, at most 300 kr."
    "red_italy_spain": {
        "countries": ["Italien", "Spanien"], "colors": ["red"],
        "min_score": 16, "max_price_sek": 300, "sort": "score", "limit": 10,
    },
    # "Nebbiolo in the retained archive, cheapest first."
    "nebbiolo_cheapest": {"query": "Nebbiolo", "sort": "price", "limit": 10},
    # "Only Fynd from the current Tillfälligt sortiment release."
    "fynd_current_tillfalligt": {
        "kinds": ["tillfalligt-sortiment"], "values": ["fynd"],
        "current_only": True, "sort": "score", "limit": 10,
    },
    "everything": {"sort": "score", "limit": 10},
    "everything_more": {"sort": "score", "limit": 30},
    "everything_all": {"sort": "score", "limit": 50},
    "no_matches": {"query": "Zinfandel", "sort": "score", "limit": 10},
    "empty_scope": {"released_since": "2027-01-01", "sort": "score", "limit": 10},
    "invalid_score": {"min_score": 25, "sort": "score", "limit": 10},
}


async def _fetch(self, release_id: str, title: str) -> dict:  # noqa: ANN001
    wines = PAGES[release_id]
    return {
        "release": build_release(release_id, KINDS[release_id], DATES[release_id],
                                 title=title, wine_count=len(wines)),
        "wines": [dict(w) for w in wines],
        "warnings": [],
        "page_valid": True,
    }


async def _hitlistan_down(self, release_id: str, title: str) -> dict:  # noqa: ANN001
    if release_id == HITLISTA:
        raise CannotConnect("down")
    return await _fetch(self, release_id, title)


@pytest.fixture
async def loaded(hass: HomeAssistant, freezer):
    """Three releases, a 10-wine sensor cap, and Hitlistan served from cache."""
    freezer.move_to(datetime.fromisoformat(NOW) - timedelta(days=2))
    entry = create_entry(
        hass, options={CONF_KINDS: [KIND_TILLFALLIGT, KIND_HITLISTAN], CONF_TOP_COUNT: 10}
    )
    index = AsyncMock(return_value=list(INDEX))
    with (
        patch.object(MunskankarnaCoordinator, "_async_fetch_index", new=index),
        patch.object(MunskankarnaCoordinator, "_async_fetch_release", new=_fetch),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    # Two days later Hitlistan cannot be refreshed, so its rows are cached.
    freezer.move_to(datetime.fromisoformat(NOW))
    with (
        patch.object(MunskankarnaCoordinator, "_async_fetch_index", new=index),
        patch.object(MunskankarnaCoordinator, "_async_fetch_release", new=_hitlistan_down),
    ):
        await entry.runtime_data.async_refresh()
        await hass.async_block_till_done()
    return entry


async def _ws_search(client, data: dict[str, Any], msg_id: int) -> dict[str, Any]:
    """The websocket call the card makes, and what it receives."""
    await client.send_json({
        "id": msg_id,
        "type": "call_service",
        "domain": "munskankarna",
        "service": "search_wines",
        "service_data": data,
        "return_response": True,
    })
    msg = await client.receive_json()
    if msg["success"]:
        result = dict(msg["result"])
        result.pop("context", None)  # random per call; the card ignores it
        return result
    return {"error": {"code": msg["error"]["code"], "message": msg["error"]["message"]}}


async def _replay(hass: HomeAssistant, hass_ws_client) -> dict[str, Any]:
    client = await hass_ws_client(hass)
    out: dict[str, Any] = {}
    for n, (name, request) in enumerate(REQUESTS.items(), start=1):
        out[name] = {"request": request, "envelope": await _ws_search(client, request, n)}
    return out


async def test_scenarios_match_the_real_action(
    hass: HomeAssistant, loaded, hass_ws_client
) -> None:
    """Every response the browser tests serve is what the backend returns."""
    actual = await _replay(hass, hass_ws_client)
    if os.environ.get("UPDATE_SEARCH_CARD_FIXTURES"):
        SCENARIOS.parent.mkdir(parents=True, exist_ok=True)
        SCENARIOS.write_text(
            json.dumps(actual, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    stored = json.loads(SCENARIOS.read_text(encoding="utf-8"))
    assert stored.keys() == actual.keys()
    for name, scenario in stored.items():
        got = actual[name]
        assert scenario["request"] == got["request"], name
        if "error" in scenario["envelope"]:
            # Validation messages are worded by Home Assistant core, and the
            # wording changes between releases ("... @ data['min_score']" in
            # 2026.8, "... at 'min_score'" in 2026.10). The code is the
            # contract; the message must still name the field and the limit.
            want, have = scenario["envelope"]["error"], got["envelope"]["error"]
            assert have["code"] == want["code"], name
            assert "value must be at most 20" in have["message"], have
            assert "min_score" in have["message"], have
            continue
        assert scenario["envelope"] == got["envelope"], (
            f"scenarios.json is out of date for {name}; "
            "regenerate with UPDATE_SEARCH_CARD_FIXTURES=1"
        )


def _payload(name: str) -> dict[str, Any]:
    return json.loads(SCENARIOS.read_text(encoding="utf-8"))[name]["envelope"]["response"]


def _names(payload: dict[str, Any]) -> list[str]:
    return [w["name"] for w in payload["wines"]]


def test_red_wines_from_italy_or_spain() -> None:
    res = _payload("red_italy_spain")
    # Best first: score, then value verdict, then price.
    assert _names(res) == [
        "Toscana Rosso", "Ribera del Duero Crianza", "Rioja Reserva",
        "Gattinara", "Priorat Negre",
    ]
    assert (res["total"], res["returned"], res["truncated"]) == (5, 5, False)
    for wine in res["wines"]:
        assert wine["country"] in ("Italien", "Spanien")
        assert wine["color"] == "red"
        assert wine["score"] >= 16 and wine["price"] <= 300
    # Hitlistan could not be refreshed: its row is flagged, the others not.
    ribera = next(w for w in res["wines"] if w["kind"] == KIND_HITLISTAN)
    assert ribera["category_stale"] is True
    assert res["categories"][KIND_HITLISTAN]["stale"] is True
    assert res["categories"][KIND_TILLFALLIGT]["stale"] is False


def test_nebbiolo_across_the_archive_cheapest_first() -> None:
    res = _payload("nebbiolo_cheapest")
    assert _names(res) == [
        "Nebbiolo d'Alba", "Langhe Nebbiolo", "Gattinara", "Barolo Cannubi",
        "Nebbiolo utan pris",
    ]
    # Spans releases, not just the current one.
    assert {w["release_id"] for w in res["wines"]} == {CURRENT, PREVIOUS, HITLISTA}
    # The unlisted price sorts last and stays unlisted — never 0.
    missing = res["wines"][-1]
    assert missing["price"] is None and missing["vintage"] is None
    assert missing["url"] is None and missing["review_url"]


def test_fynd_in_the_current_tillfalligt_release() -> None:
    res = _payload("fynd_current_tillfalligt")
    assert res["total"] == 4
    assert {w["release_id"] for w in res["wines"]} == {CURRENT}
    langhe = next(w for w in res["wines"] if w["name"] == "Langhe Nebbiolo")
    assert langhe["release_rank"] == 26
    assert langhe["rank"] == 4


async def test_the_26th_wine_is_not_on_the_sensor(hass: HomeAssistant, loaded) -> None:
    """Found by the search, absent from the sensor's top ten."""
    sensor = hass.states.get("sensor.munskankarna_tillfalligt_sortiment").attributes
    assert len(sensor["wines"]) == 10
    assert "Langhe Nebbiolo" not in [w["name"] for w in sensor["wines"]]
    assert "Langhe Nebbiolo" in _names(_payload("fynd_current_tillfalligt"))


def test_truncation_and_show_more() -> None:
    first = _payload("everything")
    assert (first["returned"], first["truncated"]) == (10, True)
    assert first["total"] == 37
    more = _payload("everything_more")
    assert (more["returned"], more["truncated"], more["total"]) == (30, True, 37)
    # "Visa fler" replaces the rows: the first ten are the same ten.
    assert more["wines"][:10] == first["wines"]
    every = _payload("everything_all")
    assert (every["returned"], every["truncated"], every["total"]) == (37, False, 37)


def test_zero_matches_is_a_success() -> None:
    res = _payload("no_matches")
    assert (res["total"], res["returned"], res["truncated"], res["wines"]) == (0, 0, False, [])
    assert res["searched"]["wines"] > 0
    empty = _payload("empty_scope")
    assert empty["total"] == 0 and empty["searched"]["wines"] == 0


def test_a_rejected_request_is_an_error_not_a_payload() -> None:
    envelope = json.loads(SCENARIOS.read_text(encoding="utf-8"))["invalid_score"]["envelope"]
    assert "response" not in envelope
    assert envelope["error"]["code"] == "invalid_format"


async def test_two_entries_need_an_id(hass: HomeAssistant, loaded, hass_ws_client) -> None:
    """With two loaded entries the action asks which; the card passes it."""
    second = create_entry(
        hass, data={"base_url": "https://example.invalid"},
        options={CONF_KINDS: [KIND_TILLFALLIGT], CONF_TOP_COUNT: 10},
    )
    second._unique_id = "second"  # noqa: SLF001
    with (
        patch.object(MunskankarnaCoordinator, "_async_fetch_index",
                     new=AsyncMock(return_value=list(INDEX))),
        patch.object(MunskankarnaCoordinator, "_async_fetch_release", new=_fetch),
    ):
        assert await hass.config_entries.async_setup(second.entry_id)
        await hass.async_block_till_done()
    client = await hass_ws_client(hass)
    failed = await _ws_search(client, {"query": "Nebbiolo"}, 1)
    assert "pass config_entry_id" in failed["error"]["message"]
    ok = await _ws_search(client, {"query": "Nebbiolo", "config_entry_id": loaded.entry_id}, 2)
    assert ok["response"]["total"] == 5


# -- serving the card ---------------------------------------------------------


async def test_the_card_is_served_and_registered(hass: HomeAssistant, hass_client) -> None:
    """The documented URL serves the bundled file and the frontend loads it."""
    assert await async_setup_component(hass, "http", {})
    hass.config.components.add("frontend")
    with patch("homeassistant.components.frontend.add_extra_js_url") as add:
        assert await search_card.async_register_card(hass)
        assert await search_card.async_register_card(hass)  # idempotent
    version = json.loads(
        (ROOT / "custom_components" / "munskankarna" / "manifest.json").read_text()
    )["version"]
    add.assert_called_once_with(hass, f"/munskankarna/munskankarna-search-card.js?v={version}")

    client = await hass_client()
    resp = await client.get(f"/munskankarna/munskankarna-search-card.js?v={version}")
    assert resp.status == 200
    assert await resp.text() == CARD_JS.read_text(encoding="utf-8")


async def test_no_frontend_no_card(hass: HomeAssistant) -> None:
    """A headless instance sets up fine without registering anything."""
    assert not await search_card.async_register_card(hass)


# -- the dashboard and the docs -----------------------------------------------


def _card_type() -> str:
    match = re.search(r'const CARD_TYPE = "([^"]+)"', CARD_JS.read_text(encoding="utf-8"))
    assert match
    return match.group(1)


def test_the_dashboard_has_a_search_view_using_the_card() -> None:
    dashboard = yaml.safe_load(DASHBOARD.read_text(encoding="utf-8"))
    view = next(v for v in dashboard["views"] if v.get("path") == "sok")
    assert view["title"] == "Sök viner"
    assert [c["type"] for c in view["cards"]] == [f"custom:{_card_type()}"]


def test_the_readme_documents_the_served_url() -> None:
    """The manual fallback in the README is the path the integration serves."""
    readme = README.read_text(encoding="utf-8")
    assert search_card.CARD_URL in readme
    assert f"custom:{_card_type()}" in readme
    assert (search_card.CARD_DIRECTORY / search_card.CARD_FILENAME).is_file()


def test_the_card_never_injects_markup() -> None:
    """Scraped text goes in through textContent only."""
    source = CARD_JS.read_text(encoding="utf-8")
    for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write"):
        assert sink not in source, sink
