"""What happens while a config entry is still being set up.

Two windows that a running coordinator never sees:

* a reload's first refresh can find a new release and announce it before the
  entry is loaded, and the digest's `search_wines` call only accepts loaded
  entries — so the digest failed and the release was never offered again;
* a 429 on the first refresh fails setup, and Home Assistant's retry builds a
  fresh coordinator that knew nothing of the site's Retry-After.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
import respx
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import Event, HomeAssistant

from custom_components.munskankarna.const import (
    CONF_KINDS,
    DEFAULT_BASE_URL,
    DOMAIN,
    EVENT_RELEASE_PUBLISHED,
    KIND_TILLFALLIGT,
    SERVICE_SEARCH_WINES,
)
from custom_components.munskankarna.coordinator import MunskankarnaCoordinator
from tests.helpers import build_release, build_wine, create_entry

OLD = "tillfalligt-sortiment-4-september-2026"
NEW = "tillfalligt-sortiment-11-september-2026"
RELEASES = {
    OLD: build_release(OLD, KIND_TILLFALLIGT, "2026-09-04", wine_count=1),
    NEW: build_release(NEW, KIND_TILLFALLIGT, "2026-09-11", wine_count=1),
}


async def _fetch(self, release_id: str, title: str) -> dict:  # noqa: ANN001
    return {
        "release": dict(RELEASES[release_id]),
        "wines": [build_wine(release_id, f"Vin {release_id[-14:]}")],
        "warnings": [],
        "page_valid": True,
    }


async def test_a_release_found_during_a_reload_reaches_the_digest_search(
    hass: HomeAssistant,
) -> None:
    """Exercised through the real action, as the digest blueprint calls it."""
    entry = create_entry(hass, options={CONF_KINDS: [KIND_TILLFALLIGT]})
    with (
        patch.object(MunskankarnaCoordinator, "_async_fetch_index",
                     new=AsyncMock(return_value=[RELEASES[OLD]])),
        patch.object(MunskankarnaCoordinator, "_async_fetch_release", new=_fetch),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    answers: list[Any] = []

    async def digest(event: Event) -> None:
        # What the blueprint does: search the announced release straight away.
        try:
            response = await hass.services.async_call(
                DOMAIN,
                SERVICE_SEARCH_WINES,
                {
                    "config_entry_id": event.data["config_entry_id"],
                    "release_ids": [event.data["release_id"]],
                },
                blocking=True,
                return_response=True,
            )
        except Exception as err:  # noqa: BLE001 - recorded for the assertion
            answers.append(err)
        else:
            answers.append(response["total"])

    hass.bus.async_listen(EVENT_RELEASE_PUBLISHED, digest)

    # Give the digest every chance to run inside the setup window.
    async def slow_forward(*args: Any, **kwargs: Any) -> None:
        for _ in range(5):
            await asyncio.sleep(0)
        await real_forward(*args, **kwargs)

    real_forward = hass.config_entries.async_forward_entry_setups
    with (
        patch.object(MunskankarnaCoordinator, "_async_fetch_index",
                     new=AsyncMock(return_value=[RELEASES[NEW], RELEASES[OLD]])),
        patch.object(MunskankarnaCoordinator, "_async_fetch_release", new=_fetch),
        patch.object(hass.config_entries, "async_forward_entry_setups", slow_forward),
    ):
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert answers == [1]


async def test_announcements_held_for_setup_are_dropped_if_setup_fails(
    hass: HomeAssistant,
) -> None:
    """A setup that fails after the first refresh must not leak its events."""
    entry = create_entry(hass, options={CONF_KINDS: [KIND_TILLFALLIGT]})
    with (
        patch.object(MunskankarnaCoordinator, "_async_fetch_index",
                     new=AsyncMock(return_value=[RELEASES[OLD]])),
        patch.object(MunskankarnaCoordinator, "_async_fetch_release", new=_fetch),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    fired: list[Event] = []
    hass.bus.async_listen(EVENT_RELEASE_PUBLISHED, fired.append)
    with (
        patch.object(MunskankarnaCoordinator, "_async_fetch_index",
                     new=AsyncMock(return_value=[RELEASES[NEW], RELEASES[OLD]])),
        patch.object(MunskankarnaCoordinator, "_async_fetch_release", new=_fetch),
        patch.object(hass.config_entries, "async_forward_entry_setups",
                     side_effect=RuntimeError("platform setup failed")),
    ):
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is not ConfigEntryState.LOADED
    assert fired == []

    # Not recorded as announced either, so the next good setup offers it.
    with (
        patch.object(MunskankarnaCoordinator, "_async_fetch_index",
                     new=AsyncMock(return_value=[RELEASES[NEW], RELEASES[OLD]])),
        patch.object(MunskankarnaCoordinator, "_async_fetch_release", new=_fetch),
    ):
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert [e.data["release_id"] for e in fired] == [NEW]


# -- Retry-After across setup attempts ---------------------------------------


@respx.mock
async def test_a_setup_retry_inside_the_retry_after_window_makes_no_request(
    hass: HomeAssistant,
) -> None:
    entry = create_entry(hass, options={CONF_KINDS: [KIND_TILLFALLIGT]})
    index = respx.get(f"{DEFAULT_BASE_URL}/sv/vinlocus/provningstyp").mock(
        return_value=httpx.Response(429, headers={"Retry-After": "3600"})
    )

    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert index.call_count == 1

    # Home Assistant's retry: a new setup attempt, a new coordinator.
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert respx.calls.call_count == 1, "the retry contacted the site inside Retry-After"


@respx.mock
async def test_removing_the_entry_forgets_its_deadline(hass: HomeAssistant) -> None:
    entry = create_entry(hass, options={CONF_KINDS: [KIND_TILLFALLIGT]})
    respx.get(f"{DEFAULT_BASE_URL}/sv/vinlocus/provningstyp").mock(
        return_value=httpx.Response(429, headers={"Retry-After": "3600"})
    )
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert MunskankarnaCoordinator(hass, entry).cooldown_remaining > 0

    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert MunskankarnaCoordinator(hass, entry).cooldown_remaining == 0
