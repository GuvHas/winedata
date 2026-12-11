"""Data update coordinator for the Munskänkarna integration.

Fetches the release index once per cycle, keeps only the newest release of each
configured tasting type, and sorts each release's wines best-first. Sensors are
then thin projections over that prepared shape.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from datetime import datetime, timedelta
from typing import Any, Final, TypedDict

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryError
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util.ssl import get_default_context

from .api import (
    InsecureTransport,
    InvalidAuth,
    MunskankarnaClient,
    MunskankarnaError,
    RateLimited,
)
from .const import (
    CONF_BASE_URL,
    CONF_HISTORY_COUNT,
    CONF_KINDS,
    CONF_PASSWORD,
    CONF_SCAN_INTERVAL_HOURS,
    CONF_TOP_COUNT,
    CONF_USERNAME,
    DEFAULT_BASE_URL,
    DEFAULT_HISTORY_COUNT,
    DEFAULT_KINDS,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_TOP_COUNT,
    DOMAIN,
    KIND_LABELS,
    MAX_HISTORY_COUNT,
    MAX_TOP_COUNT,
    VALUE_FYND,
    VALUE_ORDER,
)
from .events import Announcer
from .parser import ParseResult, ReleaseDict, WineDict, build_product_url

_LOGGER = logging.getLogger(__name__)

#: Unrated wines sort last, whichever direction is being applied.
_UNRATED_RANK = len(VALUE_ORDER) + 1

#: Cooldown applied when a 429 arrives with no usable Retry-After. Being told
#: to slow down without being told for how long still has to mean something.
_DEFAULT_COOLDOWN: Final = 900.0

#: Ceiling on an honoured Retry-After. A misconfigured or hostile header could
#: otherwise park the integration for days with no way back but a reload.
_MAX_COOLDOWN: Final = 6 * 3600.0

#: Schema version of the on-disk history cache.
STORAGE_VERSION: Final = 1

#: Where the per-entry rate-limit deadlines live in `hass.data`.
_COOLDOWNS: Final = f"{DOMAIN}_cooldowns"


def _fingerprint(payload: dict[str, Any]) -> str:
    """A stable digest of exactly what would be written.

    Serialising 257 kB costs a millisecond or two once every six hours, which
    buys skipping the write itself in the ~99% of cycles that change nothing.
    Keys are sorted so a reordering is not mistaken for a change.
    """
    encoded = json.dumps(payload, sort_keys=True, default=str).encode()
    return hashlib.blake2b(encoded, digest_size=16).hexdigest()


#: Wine fields a consumer compares, sorts or does arithmetic on. Anything
#: else here must be a number or absent.
_WINE_NUMBERS: Final = (
    "score", "price_sek", "price_per_litre", "volume_ml", "alcohol_percent", "vintage",
)
#: Wine fields a consumer folds, sanitises or prints as text.
_WINE_TEXT: Final = (
    "name", "full_name", "producer", "importer", "color", "color_label", "country",
    "region", "appellation", "score_label", "band", "value_rating", "value_label",
    "tasting_note", "review_url", "article_number", "product_url", "release_id",
)
_RELEASE_TEXT: Final = ("kind", "kind_label", "summary")


def _is_number(value: Any) -> bool:
    return value is None or (isinstance(value, int | float) and not isinstance(value, bool))


def _is_text(value: Any) -> bool:
    return value is None or isinstance(value, str)


def _is_valid_wine(wine: Any) -> bool:
    if not isinstance(wine, dict) or not isinstance(wine.get("id"), str):
        return False
    if not all(_is_number(wine.get(key)) for key in _WINE_NUMBERS):
        return False
    if not all(_is_text(wine.get(key)) for key in _WINE_TEXT):
        return False
    grapes = wine.get("grapes")
    return grapes is None or (
        isinstance(grapes, list) and all(isinstance(g, str) for g in grapes)
    )


def _normalized_result(result: Any) -> ParseResult | None:
    """A cached release in the shape every consumer reads, or None to refetch it.

    Checked against what the sensors, the search and the MQTT bridge actually
    do with each field, not only what is read by key: a score stored as text
    passes a key lookup and then fails the first comparison, which used to take
    every search of an otherwise sound archive down with it.

    What can be derived is filled in rather than refetched — an absent summary
    is None, an absent wine count is the length of the wine list. Anything of
    the wrong type drops the whole release, alone; the next cycle fetches it
    again like any release it has not seen.
    """
    if not isinstance(result, dict):
        return None
    release, wines = result.get("release"), result.get("wines")
    if not isinstance(release, dict) or not isinstance(wines, list):
        return None
    if not isinstance(release.get("id"), str) or not release["id"]:
        return None
    if not isinstance(release.get("title"), str) or not isinstance(release.get("url"), str):
        return None
    if not _is_text(release.get("date")):
        return None
    if not all(_is_text(release.get(key)) for key in _RELEASE_TEXT):
        return None
    wine_count = release.get("wine_count", len(wines))
    if not isinstance(wine_count, int) or isinstance(wine_count, bool) or wine_count < 0:
        return None
    if not all(_is_valid_wine(w) for w in wines):
        return None
    return {
        **result,
        "release": {
            **release,
            "date": release.get("date"),
            "summary": release.get("summary"),
            "wine_count": wine_count,
        },
        # Rebuilt rather than trusted: a link cached before Systembolaget's
        # URL handling changed would otherwise stay broken until the release
        # left the archive.
        "wines": [
            {**w, "product_url": build_product_url(w.get("article_number"))}
            if w.get("article_number")
            else w
            for w in wines
        ],
    }  # type: ignore[return-value]


def freshness_storage_key(entry_id: str) -> str:
    """Where one config entry's per-category check times live under `.storage`.

    Kept apart from the history cache on purpose. The history file is about
    250 kB and is only rewritten when a release changes; the check times change
    on every successful poll. Folding them into the history would rewrite the
    whole archive every six hours to record a few timestamps.
    """
    return f"{DOMAIN}.freshness_{entry_id}"


def _valid_checked(stored: Any) -> dict[str, str]:
    """The stored check times, keeping only well-formed ISO timestamps."""
    if not isinstance(stored, dict):
        return {}
    checked: dict[str, str] = {}
    for kind, value in stored.items():
        if not isinstance(value, str):
            continue
        try:
            datetime.fromisoformat(value)
        except ValueError:
            continue
        checked[str(kind)] = value
    return checked


def history_storage_key(entry_id: str) -> str:
    """Where one config entry's retained releases live under `.storage`.

    Per entry, so two entries pointing at different sites cannot share or
    overwrite a cache — the same reasoning that scopes the MQTT topics.
    """
    return f"{DOMAIN}.history_{entry_id}"




class CoordinatorData(TypedDict):
    """Everything the sensors need, keyed by tasting kind."""

    releases: dict[str, ParseResult]
    #: The retained releases per kind, newest first. `releases` is the head of
    #: each of these lists; it is kept as its own key so every existing sensor,
    #: template and MQTT consumer keeps working unchanged.
    history: dict[str, list[ParseResult]]
    warnings: list[str]
    last_success: str


def _value_rank(wine: WineDict) -> int:
    rating = wine.get("value_rating")
    return VALUE_ORDER.index(rating) if rating in VALUE_ORDER else _UNRATED_RANK


def sort_wines(wines: list[WineDict]) -> list[WineDict]:
    """Best first: highest score, then Munskänkarna's own value verdict, then price.

    The panel judged value in context, so their verdict outranks any ratio we
    could compute after the fact.
    """
    return sorted(wines, key=wine_sort_key)


def wine_sort_key(wine: WineDict) -> tuple[float, int, float, str]:
    """The ranking `sort_wines` applies, usable on its own."""
    return (
        -(wine.get("score") or -1),
        _value_rank(wine),
        wine.get("price_sek") if wine.get("price_sek") is not None else float("inf"),
        wine.get("name") or "",
    )


def newest_per_kind(releases: list[ReleaseDict], kinds: list[str]) -> dict[str, ReleaseDict]:
    """Pick the most recent release for each requested tasting type.

    Undated releases are only used when a kind has nothing dated, so a stray
    missing date cannot mask the current week's release.
    """
    chosen: dict[str, ReleaseDict] = {}
    for release in releases:
        kind = release.get("kind")
        if kind not in kinds:
            continue
        current = chosen.get(kind)
        if current is None or _release_sort_key(release) > _release_sort_key(current):
            chosen[kind] = release
    return chosen


def merge_history(
    existing: list[ParseResult],
    incoming: list[ParseResult],
    limit: int,
    current_id: str | None = None,
) -> list[ParseResult]:
    """Fold this cycle's results into the retained ones, newest first.

    Keyed by release id, so re-polling the current release updates it in place
    rather than stacking a second copy. Incoming wins: it is the fresher read.

    Retention is count-based (see `DEFAULT_HISTORY_COUNT` for why), and the
    limit is floored at one — however the option is set, losing the current
    release is never an acceptable outcome.

    `current_id` is the release this cycle fetched as the category's current
    one. It goes first and survives the limit whatever its date says: the
    site can republish a week under a new id on the same date, and a date tie
    used to keep the superseded record at the head of the archive — which is
    what the current sensor and a `current_only` search both read.

    Returns a new list; the caller's snapshot is shared and must not be mutated.
    """
    by_id: dict[str, ParseResult] = {r["release"]["id"]: r for r in existing}
    by_id.update({r["release"]["id"]: r for r in incoming})
    current = by_id.pop(current_id, None) if current_id else None

    ordered = sorted(
        by_id.values(), key=lambda r: _release_sort_key(r["release"]), reverse=True
    )
    if current is not None:
        ordered.insert(0, current)
    return ordered[: max(1, limit)]


def newest_releases_per_kind(
    releases: list[ReleaseDict], kinds: list[str], limit: int
) -> dict[str, list[ReleaseDict]]:
    """The most recent `limit` releases for each requested tasting type.

    Same ordering rule as `newest_per_kind`: dated releases outrank undated
    ones, so a stray missing date cannot mask the current week.
    """
    grouped: dict[str, list[ReleaseDict]] = {}
    for release in releases:
        kind = release.get("kind")
        if kind not in kinds:
            continue
        grouped.setdefault(kind, []).append(release)

    return {
        kind: sorted(items, key=_release_sort_key, reverse=True)[: max(1, limit)]
        for kind, items in grouped.items()
    }


def _release_sort_key(release: ReleaseDict) -> tuple[int, str]:
    """Dated releases outrank undated ones; otherwise compare ISO dates."""
    date = release.get("date")
    return (1, date) if date else (0, "")


class MunskankarnaCoordinator(DataUpdateCoordinator[CoordinatorData]):
    """Polls Munskänkarna and prepares data for the sensors."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Initialise with the interval configured in the options flow."""
        self.entry = entry
        #: The client for the in-flight update cycle, if any.
        self._api: MunskankarnaClient | None = None
        #: Monotonic deadlines before which no request may be made, set from a
        #: 429's Retry-After, keyed by entry id. Held on `hass` rather than on
        #: this object: a 429 on the first refresh fails setup, and Home
        #: Assistant's retry builds a new coordinator, which must still know.
        self._cooldowns: dict[str, float] = hass.data.setdefault(_COOLDOWNS, {})
        #: The retained releases, persisted outside the recorder. `.storage` is
        #: a document cache: no recorder rows, no websocket traffic, and a
        #: restart does not re-read a dozen unchanged release pages.
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, history_storage_key(entry.entry_id)
        )
        #: History read back from disk, used until the first cycle replaces it.
        self._restored_history: dict[str, list[ParseResult]] = {}
        #: Remembers what has already gone out on the bus, so polling every
        #: six hours does not re-announce the same week all week.
        self._announcer = Announcer(hass, entry.entry_id)
        #: Digest of the payload last handed to the store, so an unchanged
        #: cycle costs no write at all.
        self._persisted: str | None = None
        #: When each category's *current* release was last read successfully,
        #: as an ISO timestamp. A category served from cache keeps its old
        #: time, which is what lets a dashboard say "last checked Tuesday"
        #: while another category refreshed this morning.
        self._checked: dict[str, str] = {}
        self._freshness_store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, freshness_storage_key(entry.entry_id)
        )
        #: The archive as of the last completed cycle. Set *before* that
        #: cycle's events are fired, so an automation that reacts to a new
        #: release and immediately searches finds it — `self.data` is only
        #: assigned after the update method has returned.
        self._archive: dict[str, list[ParseResult]] | None = None
        #: The releases on display as of the last completed cycle, set with
        #: `_archive` for the same reason.
        self._current: dict[str, ParseResult] | None = None
        #: Whether the latest poll failed outright. Everything still on show
        #: is then an earlier poll's, whatever its own per-release flag says.
        self._last_poll_failed = False
        #: Whether announcements wait until the entry is loaded. See
        #: `hold_announcements`.
        self._holding = False
        hours = entry.options.get(CONF_SCAN_INTERVAL_HOURS)
        interval = timedelta(hours=hours) if hours else DEFAULT_SCAN_INTERVAL

        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=interval,
            config_entry=entry,
        )

    # -- configuration -----------------------------------------------------

    @property
    def base_url(self) -> str:
        return self.entry.data.get(CONF_BASE_URL) or DEFAULT_BASE_URL

    @property
    def kinds(self) -> list[str]:
        return list(self.entry.options.get(CONF_KINDS) or DEFAULT_KINDS)

    @property
    def top_count(self) -> int:
        """How many wines each sensor exposes in its attributes.

        Clamped rather than trusted: the options schema only constrains a form
        being submitted, so an entry saved under an older, higher ceiling would
        otherwise keep recording that many wines forever.
        """
        try:
            value = int(self.entry.options.get(CONF_TOP_COUNT) or DEFAULT_TOP_COUNT)
        except (TypeError, ValueError):
            return DEFAULT_TOP_COUNT
        if value < 1:
            return DEFAULT_TOP_COUNT
        return min(value, MAX_TOP_COUNT)

    @property
    def history_count(self) -> int:
        """How many releases to retain per tasting type.

        Clamped like `top_count`: the options schema only constrains a form
        being submitted, and each retained release costs a full attribute
        payload on every update.
        """
        try:
            value = int(self.entry.options.get(CONF_HISTORY_COUNT) or DEFAULT_HISTORY_COUNT)
        except (TypeError, ValueError):
            return DEFAULT_HISTORY_COUNT
        if value < 1:
            return DEFAULT_HISTORY_COUNT
        return min(value, MAX_HISTORY_COUNT)

    def _client(self) -> MunskankarnaClient:
        """Build an API client for one update cycle.

        Home Assistant's cached SSL context is passed in rather than letting
        httpx create one: building a context reads the CA bundle from disk,
        which is a blocking call the event loop would flag.
        """
        return MunskankarnaClient(
            self.base_url,
            self.entry.data.get(CONF_USERNAME),
            self.entry.data.get(CONF_PASSWORD),
            verify=get_default_context(),
        )

    # -- persisted history -------------------------------------------------

    async def async_load_history(self) -> None:
        """Restore the retained releases from disk before the first poll.

        A cache is an optimisation, never a dependency: anything unreadable or
        the wrong shape is discarded and the cycle simply refetches.
        """
        await self._async_load_freshness()
        try:
            stored = await self._store.async_load()
        except Exception:  # noqa: BLE001 - a bad cache must never block setup
            _LOGGER.warning("Could not read the stored history; starting empty",
                            exc_info=True)
            return

        if stored is None:
            return
        if not isinstance(stored, dict):
            _LOGGER.warning("Stored history had an unexpected shape; ignoring it")
            return

        # Restored before the history is validated: a cache whose shape went
        # bad must not also wipe the record of what was already announced,
        # which would make the next cycle announce the refetch.
        self._announcer.restore(stored.get("seen"))

        history = stored.get("history")
        if not isinstance(history, dict):
            if history is not None:
                _LOGGER.warning("Stored history had an unexpected shape; ignoring it")
            return

        restored: dict[str, list[ParseResult]] = {}
        discarded = 0
        for kind, releases in history.items():
            if not isinstance(releases, list):
                discarded += 1
                continue
            valid = [n for r in releases if (n := _normalized_result(r)) is not None]
            discarded += len(releases) - len(valid)
            if valid:
                restored[str(kind)] = valid
        if discarded:
            # Dropped rather than repaired: a release page is cheap to read
            # again, and a record the code cannot index into would otherwise
            # fail every retry the same way, since it stays on disk.
            _LOGGER.warning(
                "Discarded %d malformed record(s) from the stored history; "
                "they will be fetched again",
                discarded,
            )
        self._restored_history = restored
        # What a cycle that changes nothing would write. Seeding it here means
        # a restart that finds the site unchanged writes nothing at all.
        self._persisted = _fingerprint(
            {"history": restored, "seen": self._announcer.as_stored()}
        )
        if restored:
            _LOGGER.debug(
                "Restored %d retained release(s) from storage",
                sum(len(v) for v in restored.values()),
            )

    async def _async_load_freshness(self) -> None:
        """Restore when each category was last checked. Best effort."""
        try:
            stored = await self._freshness_store.async_load()
        except Exception:  # noqa: BLE001 - a bad cache must never block setup
            _LOGGER.warning("Could not read the stored check times", exc_info=True)
            return
        if isinstance(stored, dict):
            self._checked = _valid_checked(stored.get("checked"))

    async def _async_save_freshness(self) -> None:
        """Persist the check times. A few hundred bytes, so written each cycle."""
        try:
            await self._freshness_store.async_save({"checked": dict(self._checked)})
        except Exception:  # noqa: BLE001 - failing to cache is not failing to update
            _LOGGER.warning("Could not persist the check times", exc_info=True)

    async def _async_save_history(self, history: dict[str, list[ParseResult]]) -> bool:
        """Persist the retained releases if they changed; say whether they are on disk.

        Published release pages are immutable and only the newest per kind is
        re-read, so most cycles produce a byte-identical file. Writing it
        anyway cost about 1 MB a day at the defaults, usually onto an SD card.

        The digest covers the announcement record as well as the history, not
        just the history: the cycle that seeds the record leaves the releases
        untouched, and skipping that write would make every restart seed again
        and re-announce the current week.
        """
        payload = {"history": history, "seen": self._announcer.as_stored()}
        if (digest := _fingerprint(payload)) == self._persisted:
            _LOGGER.debug("History unchanged since the last write; not rewriting")
            # Unchanged means what is on disk already says this, so the caller
            # can announce: there is nothing here a restart would lose.
            return True

        try:
            # Written rather than deferred: async_save already serialises and
            # writes in an executor, so it costs the event loop nothing, and a
            # delay would leave a window where a hard stop loses the cycle for
            # no real gain once the unchanged cycles are skipped outright.
            await self._store.async_save(payload)
        except Exception:  # noqa: BLE001 - failing to cache is not failing to update
            _LOGGER.warning("Could not persist the history cache", exc_info=True)
            return False
        self._persisted = digest
        return True

    async def async_remove_storage(self) -> None:
        """Delete the caches when the config entry is removed."""
        self._cooldowns.pop(self.entry.entry_id, None)
        await self._store.async_remove()
        await self._freshness_store.async_remove()

    # -- rate-limit cooldown -----------------------------------------------

    @property
    def _rate_limited_until(self) -> float:
        """Monotonic deadline before which no request may be made.

        Monotonic rather than wall clock so a system clock change cannot
        extend or cancel it.
        """
        return self._cooldowns.get(self.entry.entry_id, 0.0)

    @_rate_limited_until.setter
    def _rate_limited_until(self, deadline: float) -> None:
        self._cooldowns[self.entry.entry_id] = deadline

    @property
    def cooldown_remaining(self) -> float:
        """Seconds left before a request is permitted again; 0 when clear."""
        return max(0.0, self._rate_limited_until - time.monotonic())

    def _begin_cooldown(self, retry_after: float | None) -> float:
        """Record when we may talk to the site again, and return that span."""
        seconds = retry_after if retry_after and retry_after > 0 else _DEFAULT_COOLDOWN
        seconds = min(seconds, _MAX_COOLDOWN)
        self._rate_limited_until = time.monotonic() + seconds
        _LOGGER.warning(
            "Munskänkarna asked us to slow down; no further requests for %.0f minutes",
            seconds / 60,
        )
        return seconds

    def _active_client(self) -> MunskankarnaClient:
        """The client for the update cycle currently in flight."""
        if self._api is None:
            raise RuntimeError("No active client; call inside _async_update_data")
        return self._api

    # -- fetch seams (patched in tests) ------------------------------------
    #
    # These reuse the cycle's single client rather than opening their own, so
    # one poll means one client, one SSL setup and one login regardless of how
    # many releases are fetched.

    async def _async_fetch_index(self) -> list[ReleaseDict]:
        """Fetch the release index."""
        return await self._active_client().async_fetch_releases()

    async def _async_fetch_release(self, release_id: str, title: str) -> ParseResult:
        """Fetch one release page."""
        return await self._active_client().async_fetch_release(release_id, title)

    def _async_more_links(self) -> dict[str, str]:
        """Each tasting type's own page, as the last index fetch advertised."""
        return getattr(self._api, "more_links", {}) or {}

    async def _async_fetch_more(self, kind: str, url: str) -> list[ReleaseDict]:
        """Fetch one tasting type's own page."""
        return await self._active_client().async_fetch_kind_index(url)

    # -- update ------------------------------------------------------------

    async def _async_update_data(self) -> CoordinatorData:
        """Fetch the current release for each configured tasting type.

        One client and one login serve the whole cycle.
        """
        try:
            return await self._async_poll()
        except Exception:
            # Recorded here rather than read from `last_update_success`, which
            # only changes after this returns — too late for a search that a
            # release event triggers mid-cycle.
            self._last_poll_failed = True
            raise

    async def _async_poll(self) -> CoordinatorData:
        # Checked before a client is built, so a cooldown costs no connection,
        # no SSL setup and above all no login POST. This is enforced for a
        # manual refresh exactly as for a scheduled one: pressing the button
        # is not a reason to ignore the site asking for quiet.
        if (remaining := self.cooldown_remaining) > 0:
            raise UpdateFailed(
                "Rate limited by Munskänkarna; not requesting again for another "
                f"{remaining / 60:.0f} min"
            )

        async with self._client() as client:
            self._api = client
            try:
                # A rejected login is fatal for the cycle; anonymous access
                # returns False here and simply carries on.
                await client.async_login()
                return await self._async_collect()
            except RateLimited as err:
                # Reachable from the login request itself, which is a request
                # like any other and must start the cooldown too.
                self._begin_cooldown(err.retry_after)
                raise UpdateFailed(
                    f"Rate limited by Munskänkarna: {err}. Consider a longer update interval."
                ) from err
            except InsecureTransport as err:
                # Not retried and not a reauth: new credentials would go the
                # same way. Only a different address fixes it.
                raise ConfigEntryError(
                    "Member credentials need an https:// address; remove this entry "
                    "and add Munskänkarna again with an https:// base URL"
                ) from err
            except InvalidAuth as err:
                raise ConfigEntryAuthFailed(
                    "Munskänkarna rejected the configured credentials"
                ) from err
            finally:
                self._api = None

    async def _async_deepen_index(
        self, index: list[ReleaseDict], warnings: list[str]
    ) -> list[ReleaseDict]:
        """Top up any tracked kind the index lists fewer of than configured.

        The index carries five releases per tasting type and then a link to
        that type's own page, while the retention depth goes to six — so the
        sixth release exists and was simply never seen. Following costs a
        request, so it happens only for a kind that is actually short, which
        at the default depth of three is none of them.

        A kind still short afterwards is reported rather than quietly
        truncated. That also covers the per-type page not parsing: the depth
        the user asked for is not met either way, and they should know.
        """
        more_links = self._async_more_links()
        # Copied, not appended to: the caller's list is not ours to grow, and
        # a reused index would otherwise accumulate across cycles.
        deepened = list(index)

        for kind in self.kinds:
            found = {r["id"] for r in deepened if r["kind"] == kind}
            if len(found) >= self.history_count:
                continue

            if url := more_links.get(kind):
                try:
                    extra = await self._async_fetch_more(kind, url)
                except RateLimited:
                    # Deepening history is never worth walking into a limit.
                    raise
                except MunskankarnaError as err:
                    _LOGGER.warning("Could not read the page for %s: %s", kind, err)
                    warnings.append(f"{kind}: could not read the tasting type's page: {err}")
                    extra = []
                for release in extra:
                    if release["kind"] == kind and release["id"] not in found:
                        deepened.append(release)
                        found.add(release["id"])

            if len(found) < self.history_count:
                warnings.append(
                    f"{kind}: Munskänkarna lists {len(found)} release(s), fewer than "
                    f"the {self.history_count} configured"
                )

        return deepened

    async def _async_collect(self) -> CoordinatorData:
        """Fetch the index and every configured release using the active client."""
        try:
            index = await self._async_fetch_index()
        except RateLimited as err:
            self._begin_cooldown(err.retry_after)
            raise UpdateFailed(
                f"Rate limited by Munskänkarna: {err}. Consider a longer update interval."
            ) from err
        except MunskankarnaError as err:
            raise UpdateFailed(f"Could not fetch the Munskänkarna release index: {err}") from err

        index_warnings: list[str] = []
        index = await self._async_deepen_index(index, index_warnings)

        wanted = newest_releases_per_kind(index, self.kinds, self.history_count)
        if not wanted:
            raise UpdateFailed(
                "No releases matched the configured tasting types; "
                "the site layout may have changed"
            )

        releases: dict[str, ParseResult] = {}
        history: dict[str, list[ParseResult]] = {}
        warnings: list[str] = list(index_warnings)
        #: What the previous cycle published, so a kind that cannot be
        #: refreshed keeps what it had rather than vanishing from the snapshot.
        previous: dict[str, ParseResult] = (self.data or {}).get("releases", {})
        previous_history: dict[str, list[ParseResult]] = (
            (self.data or {}).get("history") or self._restored_history
        )

        rate_limited = False
        #: The kinds whose current release was read this cycle, and when.
        checked_now = datetime.now().astimezone().isoformat(timespec="seconds")
        refreshed_kinds: list[str] = []

        for kind, candidates in wanted.items():
            if rate_limited:
                break

            cached = {r["release"]["id"]: r for r in previous_history.get(kind, [])}
            collected: list[ParseResult] = []
            #: Whether a page was actually read for this kind this cycle, as
            #: opposed to being served from the cache.
            fetched_any = False
            #: Whether the *current* release — candidate 0 — was among them.
            #: Tracked separately because backfilling an older candidate is not
            #: evidence that this week's release loaded.
            current_refreshed = False

            for position, release in enumerate(candidates):
                release_id = release["id"]

                # A published release page does not change; only the newest one
                # can still gain corrections. Re-reading the rest every cycle
                # would triple the request count against a small volunteer-run
                # site for no new information.
                if position > 0 and release_id in cached:
                    collected.append(cached[release_id])
                    continue

                try:
                    result = await self._async_fetch_release(release_id, release["title"])
                except RateLimited as err:
                    # Stop the cycle rather than keep requesting from a server
                    # that has just asked us to back off. Whatever loaded before
                    # the limit is still published — but the cooldown still
                    # applies, so the next poll does not walk straight back in.
                    self._begin_cooldown(err.retry_after)
                    warnings.append(f"{release_id}: {err}")
                    _LOGGER.warning(
                        "Rate limited fetching %s; abandoning the rest of this update",
                        release_id,
                    )
                    rate_limited = True
                    break
                except MunskankarnaError as err:
                    # One bad release must not blank the other sensors.
                    warnings.append(f"{release_id}: {err}")
                    _LOGGER.warning("Could not fetch release %s: %s", release_id, err)
                    continue

                if not result.get("page_valid", True):
                    # An unrecognised page parses to zero wines just like a quiet
                    # week does. Accepting it would replace good cached data with
                    # a 0-wine state; skipping it leaves the previous data in
                    # place and, if nothing else loaded, fails the update below.
                    warnings.append(
                        f"{release_id}: the page was not recognised as a release page"
                    )
                    _LOGGER.warning(
                        "Release %s did not look like a release page; keeping the "
                        "previous data for this tasting type",
                        release_id,
                    )
                    continue

                result["wines"] = sort_wines(result["wines"])
                warnings.extend(result.get("warnings") or [])
                collected.append(result)
                fetched_any = True
                if position == 0:
                    current_refreshed = True

            merged = merge_history(
                previous_history.get(kind, []),
                collected,
                self.history_count,
                current_id=candidates[0]["id"] if current_refreshed else None,
            )
            if merged:
                history[kind] = merged
                if current_refreshed:
                    # The current release is the newest retained one.
                    releases[kind] = merged[0]
                    refreshed_kinds.append(kind)
                elif fetched_any:
                    # Older candidates loaded but this week's page did not. The
                    # newest release we hold is still the best answer, but it is
                    # not freshly confirmed — publishing it unflagged would show
                    # last week's wines as this week's.
                    releases[kind] = {**merged[0], "stale": True}

        # Nothing refreshed this cycle: fail, so Home Assistant keeps the whole
        # previous snapshot rather than republishing it as if it were current.
        if not releases:
            raise UpdateFailed(
                "Every configured release failed to load: " + "; ".join(warnings[:3])
            )

        # At least one kind refreshed. Any kind that did not — a fetch error, an
        # unrecognised page, one the rate-limit `break` never reached, or one
        # the index stopped listing altogether — keeps its previous result.
        # Without this the returned snapshot replaces the coordinator's entire
        # data, so a partial failure silently discarded the failed kind's wines
        # and took its sensor offline. Every *configured* kind, not only the
        # ones this index listed: a category missing from one index would
        # otherwise vanish from the saved archive, and older releases may no
        # longer be recoverable from the site.
        for kind in self.kinds:
            if kind in releases:
                continue
            if kind not in history and (carried_history := previous_history.get(kind)):
                history[kind] = carried_history
            # Straight after a restart there is no previous snapshot, only what
            # was restored from disk. Its newest release is the best answer
            # for a kind that could not refresh, flagged so it is not taken
            # for this week's.
            carried = previous.get(kind)
            if carried is None and history.get(kind):
                carried = history[kind][0]
            if carried is not None:
                releases[kind] = {**carried, "stale": True}

        # Recorded, persisted, then announced — in that order. Firing first
        # would leave the events sent and the record behind them missing if
        # the write failed or the process stopped, and a restart would then
        # announce the same week again. A write that fails rolls the record
        # back so the next cycle offers the same wines rather than swallowing
        # them.
        for kind in refreshed_kinds:
            self._checked[kind] = checked_now
        await self._async_save_freshness()
        self._archive = history
        self._current = releases
        # Before the events go out, so a search triggered by one does not
        # report this cycle's wines as saved because the last one failed.
        self._last_poll_failed = False

        if self._holding:
            # Saved without recording anything as announced: if setup fails
            # from here, the next attempt still finds these releases new.
            await self._async_save_history(history)
        else:
            await self._async_record_and_announce(history)

        return CoordinatorData(
            releases=releases,
            history=history,
            warnings=warnings,
            last_success=datetime.now().astimezone().isoformat(timespec="seconds"),
        )

    async def _async_record_and_announce(
        self, history: dict[str, list[ParseResult]]
    ) -> None:
        """Record what is new, persist the record, then fire the events."""
        pending = self._announcer.async_collect(history)
        if await self._async_save_history(history):
            self._announcer.async_dispatch(pending)
        else:
            self._announcer.async_rollback(pending)

    def hold_announcements(self) -> None:
        """Keep new releases unannounced until `async_start_announcing`.

        Used for the first refresh of a config entry's setup. A release found
        then would be announced before the entry is loaded, and a digest that
        searches on the event — through `search_wines`, which only reads loaded
        entries — failed in that window. Nothing is marked announced while
        held, so the release is not lost to a failed search: it is announced
        once the entry can answer, or, if setup fails, by the next attempt.
        """
        self._holding = True

    async def async_start_announcing(self) -> None:
        """Announce what the held cycle found, now that it is searchable."""
        if not self._holding:
            return
        self._holding = False
        if self._archive is not None:
            await self._async_record_and_announce(self._archive)

    # -- projections used by sensors and the MQTT bridge -------------------

    def release_for(self, kind: str) -> ParseResult | None:
        """Return the prepared result for a tasting kind, if it loaded."""
        if not self.data:
            return None
        return self.data["releases"].get(kind)

    def top_wines(self, kind: str, limit: int | None = None) -> list[WineDict]:
        """The best wines of a release, capped for attribute size."""
        result = self.release_for(kind)
        if result is None:
            return []
        return result["wines"][: limit if limit is not None else self.top_count]

    def all_wines(self) -> list[WineDict]:
        """Every wine across every loaded release, best first."""
        if not self.data:
            return []
        wines: list[WineDict] = []
        for result in self.data["releases"].values():
            wines.extend(result["wines"])
        return sort_wines(wines)

    def retained(self, kind: str) -> list[ParseResult]:
        """Every retained release for a tasting kind, newest first."""
        if not self.data:
            return []
        return self.data.get("history", {}).get(kind, [])

    def retained_releases(self) -> list[tuple[str, ParseResult]]:
        """(kind, release) for every retained release, newest first across kinds.

        Flattened here rather than in the sensor: a dashboard reads one list in
        publication order, which is not the same as "grouped by kind".
        """
        if not self.data:
            return []
        pairs = [
            (kind, result)
            for kind, results in self.data.get("history", {}).items()
            for result in results
        ]
        pairs.sort(key=lambda pair: _release_sort_key(pair[1]["release"]), reverse=True)
        return pairs

    def archive(self) -> dict[str, list[ParseResult]]:
        """Every retained release per kind, newest first, for searching.

        Prefers the last completed cycle over `self.data`: the cycle fires its
        events before `self.data` is assigned, and a digest automation that
        searches as soon as a release is announced must see that release.
        Before the first cycle completes, what was restored from disk.
        """
        if self._archive is not None:
            return self._archive
        if self.data:
            return self.data.get("history", {})
        return self._restored_history

    def last_checked(self, kind: str) -> str | None:
        """When this category's current release was last read successfully."""
        return self._checked.get(kind)

    def is_stale(self, kind: str) -> bool:
        """Whether what this category shows is an earlier poll's.

        True when the latest poll failed outright, as well as when it ran but
        could not refresh this category. Nothing loaded at all is stale too.
        """
        current = self._displayed().get(kind)
        return current is None or self._last_poll_failed or bool(current.get("stale"))

    def _displayed(self) -> dict[str, ParseResult]:
        """The releases on display, as of the last completed cycle."""
        if self._current is not None:
            return self._current
        return self.data["releases"] if self.data else {}

    def category_freshness(self) -> dict[str, dict[str, Any]]:
        """Per configured category: when it was checked and what it is showing.

        `stale` is true when the release on display was carried over from an
        earlier poll — because this one could not refresh it, or because the
        latest poll failed altogether. `last_checked` stays the time of the
        last successful check either way.
        """
        freshness: dict[str, dict[str, Any]] = {}
        for kind in self.kinds:
            current = self._displayed().get(kind)
            release = current["release"] if current else None
            freshness[kind] = {
                "kind_label": KIND_LABELS.get(kind, kind),
                "last_checked": self._checked.get(kind),
                "stale": self.is_stale(kind),
                "release_id": release["id"] if release else None,
                "release_date": release.get("date") if release else None,
                "retained_releases": len(self.archive().get(kind, [])),
            }
        return freshness

    def fynd_in_history(self) -> dict[str, int]:
        """How many Fynd each kind published across its retained releases."""
        counts: dict[str, int] = {}
        for kind, result in self.retained_releases():
            counts[kind] = counts.get(kind, 0) + sum(
                1 for wine in result["wines"] if wine.get("value_rating") == VALUE_FYND
            )
        return counts

    def as_payload(self, limit: int | None = None) -> dict[str, Any]:
        """A JSON-serialisable snapshot, used by the MQTT bridge and diagnostics."""
        if not self.data:
            return {"releases": [], "generated_at": None}
        cap = limit if limit is not None else self.top_count
        return {
            "generated_at": self.data["last_success"],
            "releases": [
                {
                    "kind": kind,
                    "id": result["release"]["id"],
                    "title": result["release"]["title"],
                    "date": result["release"]["date"],
                    "url": result["release"]["url"],
                    "wine_count": result["release"]["wine_count"],
                    # Carried over from an earlier poll rather than refreshed.
                    "stale": self.is_stale(kind),
                    "last_checked": self._checked.get(kind),
                    "wines": result["wines"][:cap],
                }
                for kind, result in self.data["releases"].items()
            ],
        }
