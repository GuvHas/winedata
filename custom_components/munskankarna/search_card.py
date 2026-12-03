"""Serve the bundled "Sök viner" Lovelace card.

The card ships inside the integration, so a HACS update delivers it together
with the action it calls. It is served from a fixed path and registered as an
extra frontend module, which every Home Assistant page — the companion apps
included — loads at start. Nobody has to add a dashboard resource by hand.

The version is part of the registered URL, so a browser that cached an older
card fetches the new one after an update instead of running stale code
against a newer action.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)

CARD_FILENAME = "munskankarna-search-card.js"
CARD_DIRECTORY = Path(__file__).parent / "frontend"
#: Served path. Stable across versions; the query string carries the version.
CARD_URL = f"/munskankarna/{CARD_FILENAME}"

_REGISTERED = "munskankarna_search_card_registered"


def card_version() -> str:
    """The integration version from the manifest, for cache busting."""
    manifest = Path(__file__).parent / "manifest.json"
    return json.loads(manifest.read_text(encoding="utf-8"))["version"]


def card_module_url(version: str) -> str:
    return f"{CARD_URL}?v={version}"


async def async_register_card(hass: HomeAssistant) -> bool:
    """Serve the card and ask the frontend to load it. Once per instance.

    Returns False, and changes nothing, when Home Assistant runs without its
    web frontend: there is no dashboard to put the card on.
    """
    if hass.data.get(_REGISTERED):
        return True
    if "frontend" not in hass.config.components or getattr(hass, "http", None) is None:
        _LOGGER.debug("Frontend not loaded; the Sök viner card is not registered")
        return False

    # Imported here: both are after_dependencies, absent in a headless setup.
    from homeassistant.components.frontend import add_extra_js_url
    from homeassistant.components.http import StaticPathConfig

    version = await hass.async_add_executor_job(card_version)
    await hass.http.async_register_static_paths(
        [StaticPathConfig(CARD_URL, str(CARD_DIRECTORY / CARD_FILENAME), False)]
    )
    add_extra_js_url(hass, card_module_url(version))
    hass.data[_REGISTERED] = True
    return True
