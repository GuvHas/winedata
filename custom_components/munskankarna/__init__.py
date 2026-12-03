"""The Munskänkarna integration.

Brings Munskänkarna's weekly wine reviews into Home Assistant, each matched to
its Systembolaget catalog entry.
"""

from __future__ import annotations

import logging

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .const import (
    ALL_KINDS,
    COLORS,
    DEFAULT_SEARCH_LIMIT,
    DOMAIN,
    MAX_SEARCH_LIMIT,
    SERVICE_PUBLISH_MQTT,
    SERVICE_SEARCH_WINES,
    SERVICE_TRIGGER_SYNC,
    SORT_ORDERS,
    SORT_SCORE,
    VALUE_ORDER,
)
from .coordinator import MunskankarnaCoordinator
from .migrate import async_migrate_entity_ids
from .search_card import async_register_card

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.SENSOR]

#: The coordinator lives on `entry.runtime_data`, so the entry type carries it.
#: Platforms annotate their entry with this and get a typed coordinator for free.
type MunskankarnaConfigEntry = ConfigEntry[MunskankarnaCoordinator]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

_SCORE = vol.All(vol.Coerce(float), vol.Range(min=0, max=20))
_PRICE = vol.All(vol.Coerce(float), vol.Range(min=0))

SEARCH_WINES_SCHEMA = vol.Schema(
    {
        vol.Optional("config_entry_id"): cv.string,
        vol.Optional("kinds"): vol.All(cv.ensure_list, [vol.In(ALL_KINDS)]),
        vol.Optional("colors"): vol.All(cv.ensure_list, [vol.In(COLORS)]),
        vol.Optional("countries"): vol.All(cv.ensure_list, [cv.string]),
        vol.Optional("regions"): vol.All(cv.ensure_list, [cv.string]),
        vol.Optional("producers"): vol.All(cv.ensure_list, [cv.string]),
        vol.Optional("query"): cv.string,
        vol.Optional("values"): vol.All(cv.ensure_list, [vol.In(VALUE_ORDER)]),
        vol.Optional("min_score"): _SCORE,
        vol.Optional("max_score"): _SCORE,
        vol.Optional("min_price_sek"): _PRICE,
        vol.Optional("max_price_sek"): _PRICE,
        vol.Optional("release_ids"): vol.All(cv.ensure_list, [cv.string]),
        vol.Optional("released_since"): cv.date,
        vol.Optional("current_only", default=False): cv.boolean,
        vol.Optional("sort", default=SORT_SCORE): vol.In(SORT_ORDERS),
        vol.Optional("limit", default=DEFAULT_SEARCH_LIMIT): vol.All(
            vol.Coerce(int), vol.Range(min=1, max=MAX_SEARCH_LIMIT)
        ),
        vol.Optional("include_notes", default=False): cv.boolean,
    }
)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the domain-level service handlers and the bundled search card."""
    _async_register_services(hass)
    await async_register_card(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: MunskankarnaConfigEntry) -> bool:
    """Set up Munskänkarna from a config entry."""
    # Before the platforms register anything: Home Assistant keeps the id an
    # entity already has, so a repair has to happen while none are loaded.
    async_migrate_entity_ids(hass, entry)

    coordinator = MunskankarnaCoordinator(hass, entry)
    # A release found by the first refresh is announced once the entry is
    # loaded, not during setup: a digest searches on the event, and the
    # search only reads loaded entries.
    coordinator.hold_announcements()

    # Before the first poll, so a restart reuses the retained releases instead
    # of re-reading release pages that cannot have changed.
    await coordinator.async_load_history()

    # Raises ConfigEntryNotReady on failure, so Home Assistant retries with
    # backoff instead of publishing entities full of misleading zeros.
    await coordinator.async_config_entry_first_refresh()

    # Stored on the entry itself rather than in hass.data: Home Assistant
    # clears it automatically on unload, and platforms get it typed.
    entry.runtime_data = coordinator

    _async_register_services(hass)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(async_reload_entry))
    _async_announce_when_loaded(hass, entry, coordinator)
    return True


@callback
def _async_announce_when_loaded(
    hass: HomeAssistant, entry: MunskankarnaConfigEntry, coordinator: MunskankarnaCoordinator
) -> None:
    """Release the first refresh's announcements once the entry is loaded.

    The entry only becomes loaded after this setup returns, so there is no
    point inside it that a search would already accept. Any other outcome —
    a setup that fails after this point — drops the held cycle, which was
    never recorded as announced and so is offered again next time.
    """

    @callback
    def on_state_change() -> None:
        if entry.state is ConfigEntryState.SETUP_IN_PROGRESS:
            return
        remove()
        if entry.state is ConfigEntryState.LOADED:
            entry.async_create_task(
                hass, coordinator.async_start_announcing(), "munskankarna announce"
            )

    remove = entry.async_on_state_change(on_state_change)


async def async_unload_entry(hass: HomeAssistant, entry: MunskankarnaConfigEntry) -> bool:
    """Unload a config entry."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)

    # `entry` is still reported as loaded while its own unload is in progress,
    # so it is excluded explicitly. Without that the "last entry" test never
    # fired and the domain services outlived the integration, leaving
    # munskankarna.trigger_sync registered but wired to nothing.
    if unloaded and not _loaded_entries(hass, exclude=entry.entry_id):
        for service in (SERVICE_TRIGGER_SYNC, SERVICE_PUBLISH_MQTT, SERVICE_SEARCH_WINES):
            if hass.services.has_service(DOMAIN, service):
                hass.services.async_remove(DOMAIN, service)
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: MunskankarnaConfigEntry) -> None:
    """Delete the entry's history cache when it is removed.

    Unload leaves it in place on purpose — a reload or a restart should reuse
    it. Only removing the integration should discard it.
    """
    await MunskankarnaCoordinator(hass, entry).async_remove_storage()


async def async_reload_entry(hass: HomeAssistant, entry: MunskankarnaConfigEntry) -> None:
    """Reload when the options change (interval, tracked kinds, list size)."""
    await hass.config_entries.async_reload(entry.entry_id)


def _loaded_entries(
    hass: HomeAssistant, exclude: str | None = None
) -> list[MunskankarnaConfigEntry]:
    """Entries with a live coordinator, optionally skipping one entry id."""
    return [
        entry
        for entry in hass.config_entries.async_loaded_entries(DOMAIN)
        if entry.entry_id != exclude
        and isinstance(getattr(entry, "runtime_data", None), MunskankarnaCoordinator)
    ]


def _coordinators(hass: HomeAssistant) -> list[MunskankarnaCoordinator]:
    return [entry.runtime_data for entry in _loaded_entries(hass)]


def _async_register_services(hass: HomeAssistant) -> None:
    """Register the integration's services, once per Home Assistant instance."""
    if hass.services.has_service(DOMAIN, SERVICE_TRIGGER_SYNC):
        return

    async def handle_trigger_sync(call: ServiceCall) -> None:
        """Force an immediate poll of every configured entry."""
        for coordinator in _coordinators(hass):
            await coordinator.async_request_refresh()

    async def handle_publish_mqtt(call: ServiceCall) -> None:
        """Publish the current snapshot to MQTT on demand."""
        # Imported lazily: the bridge is optional and pulls in the MQTT
        # integration, which many installations do not have.
        from .mqtt_bridge import async_publish_snapshot

        for coordinator in _coordinators(hass):
            await async_publish_snapshot(
                hass,
                coordinator,
                topic=call.data.get("topic"),
                retain=call.data.get("retain", True),
            )

    async def handle_search_wines(call: ServiceCall) -> ServiceResponse:
        """Search the retained archive and return the matches as response data.

        Reads only what the coordinator already holds: no request reaches
        Munskänkarna, however often a script calls this.
        """
        # Imported lazily for the same reason as the bridge: the search module
        # reuses the sensor platform's projections, which import this package.
        from .search import SearchCriteria, search_archive

        coordinator = _search_target(hass, call.data.get("config_entry_id"))
        return search_archive(
            coordinator.archive(),
            SearchCriteria.from_service_data(dict(call.data)),
            coordinator.category_freshness(),
        )

    hass.services.async_register(DOMAIN, SERVICE_TRIGGER_SYNC, handle_trigger_sync)
    hass.services.async_register(DOMAIN, SERVICE_PUBLISH_MQTT, handle_publish_mqtt)
    hass.services.async_register(
        DOMAIN,
        SERVICE_SEARCH_WINES,
        handle_search_wines,
        schema=SEARCH_WINES_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )


def _search_target(hass: HomeAssistant, entry_id: str | None) -> MunskankarnaCoordinator:
    """The one coordinator a search reads.

    Two entries are two different sites, or two accounts on one site; merging
    their archives would rank one site's wines against another's and blur
    what "the current release" means. With more than one loaded, the caller
    names the entry.
    """
    entries = _loaded_entries(hass)
    if entry_id is not None:
        for entry in entries:
            if entry.entry_id == entry_id:
                return entry.runtime_data
        raise ServiceValidationError(
            f"No loaded Munskänkarna entry has the id {entry_id}"
        )
    if not entries:
        raise ServiceValidationError("Munskänkarna is not loaded")
    if len(entries) > 1:
        raise ServiceValidationError(
            "More than one Munskänkarna entry is loaded; pass config_entry_id"
        )
    return entries[0].runtime_data
