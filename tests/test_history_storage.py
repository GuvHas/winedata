"""History survives a restart without re-reading the site.

History lives in `.storage`, not the recorder. That is the point: the recorder
is for time-series state, and a 3-week wine archive is a document cache. Home
Assistant restarts often — updates, reboots, reloads — and re-fetching a dozen
release pages on each one would be rude to a small volunteer-run site for data
that cannot have changed.
"""

from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.core import HomeAssistant

from custom_components.munskankarna.const import (
    CONF_KINDS,
    DOMAIN,
    KIND_TILLFALLIGT,
)
from custom_components.munskankarna.coordinator import MunskankarnaCoordinator
from tests.helpers import build_release, build_wine, create_entry

INDEX = [
    build_release("t-2026-09-11", KIND_TILLFALLIGT, "2026-09-11"),
    build_release("t-2026-09-04", KIND_TILLFALLIGT, "2026-09-04"),
    build_release("t-2026-08-28", KIND_TILLFALLIGT, "2026-08-28"),
]


def _result(release_id: str) -> dict:
    return {
        "release": build_release(release_id, KIND_TILLFALLIGT,
                                 release_id.removeprefix("t-"), wine_count=1),
        "wines": [build_wine(release_id, "Ett Vin")],
        "warnings": [],
        "page_valid": True,
    }


async def test_history_is_written_to_storage_not_the_recorder(
    hass: HomeAssistant, hass_storage: dict
) -> None:
    """A poll persists the retained releases under the integration's own key."""
    entry = create_entry(hass, options={CONF_KINDS: [KIND_TILLFALLIGT]})

    async def fake_fetch(self, rid: str, title: str) -> dict:  # noqa: ANN001
        return _result(rid)

    with (
        patch.object(
            MunskankarnaCoordinator, "_async_fetch_index", new=AsyncMock(return_value=INDEX)
        ),
        patch.object(MunskankarnaCoordinator, "_async_fetch_release", new=fake_fetch),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    key = f"{DOMAIN}.history_{entry.entry_id}"
    assert key in hass_storage, f"nothing stored under {key}; saw {list(hass_storage)}"
    stored = hass_storage[key]["data"]
    assert [r["release"]["id"] for r in stored["history"][KIND_TILLFALLIGT]] == [
        "t-2026-09-11", "t-2026-09-04", "t-2026-08-28"
    ]


async def test_a_restart_restores_history_without_refetching(
    hass: HomeAssistant, hass_storage: dict
) -> None:
    """The whole reason for persisting: a restart costs one request, not three."""
    entry = create_entry(hass, options={CONF_KINDS: [KIND_TILLFALLIGT]})
    hass_storage[f"{DOMAIN}.history_{entry.entry_id}"] = {
        "version": 1,
        "minor_version": 1,
        "key": f"{DOMAIN}.history_{entry.entry_id}",
        "data": {"history": {KIND_TILLFALLIGT: [_result(r["id"]) for r in INDEX]}},
    }

    fetched: list[str] = []

    async def fake_fetch(self, rid: str, title: str) -> dict:  # noqa: ANN001
        fetched.append(rid)
        return _result(rid)

    with (
        patch.object(
            MunskankarnaCoordinator, "_async_fetch_index", new=AsyncMock(return_value=INDEX)
        ),
        patch.object(MunskankarnaCoordinator, "_async_fetch_release", new=fake_fetch),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert fetched == ["t-2026-09-11"], (
        f"a restart should re-read only the current release, read {fetched}"
    )
    coordinator = entry.runtime_data
    assert len(coordinator.data["history"][KIND_TILLFALLIGT]) == 3


async def test_a_corrupt_store_does_not_prevent_setup(
    hass: HomeAssistant, hass_storage: dict
) -> None:
    """A cache is an optimisation; a broken one must never block startup."""
    entry = create_entry(hass, options={CONF_KINDS: [KIND_TILLFALLIGT]})
    hass_storage[f"{DOMAIN}.history_{entry.entry_id}"] = {
        "version": 1,
        "minor_version": 1,
        "key": f"{DOMAIN}.history_{entry.entry_id}",
        "data": {"history": "this is not a dict of lists"},
    }

    async def fake_fetch(self, rid: str, title: str) -> dict:  # noqa: ANN001
        return _result(rid)

    with (
        patch.object(
            MunskankarnaCoordinator, "_async_fetch_index", new=AsyncMock(return_value=INDEX)
        ),
        patch.object(MunskankarnaCoordinator, "_async_fetch_release", new=fake_fetch),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    coordinator = entry.runtime_data
    assert coordinator.last_update_success is True
    assert len(coordinator.data["history"][KIND_TILLFALLIGT]) == 3


async def test_removing_the_entry_removes_its_stored_history(
    hass: HomeAssistant, hass_storage: dict
) -> None:
    """Uninstalling must not leave an orphaned cache behind."""
    entry = create_entry(hass, options={CONF_KINDS: [KIND_TILLFALLIGT]})

    async def fake_fetch(self, rid: str, title: str) -> dict:  # noqa: ANN001
        return _result(rid)

    with (
        patch.object(
            MunskankarnaCoordinator, "_async_fetch_index", new=AsyncMock(return_value=INDEX)
        ),
        patch.object(MunskankarnaCoordinator, "_async_fetch_release", new=fake_fetch),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    key = f"{DOMAIN}.history_{entry.entry_id}"
    assert key in hass_storage

    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert hass_storage.get(key, {}).get("data") in (None, {}), "the cache outlived the entry"


@contextmanager
def _writes(coordinator: MunskankarnaCoordinator):
    """Count the times the cache is actually handed to the store."""
    store = coordinator._store
    counter = SimpleNamespace(count=0)
    real_delay, real_save = store.async_delay_save, store.async_save

    def delayed(data_func, delay=0):  # noqa: ANN001
        counter.count += 1
        return real_delay(data_func, delay)

    async def immediate(data):  # noqa: ANN001
        counter.count += 1
        return await real_save(data)

    with (
        patch.object(store, "async_delay_save", delayed),
        patch.object(store, "async_save", immediate),
    ):
        yield counter


@contextmanager
def _site(pages: dict[str, dict]):
    """A site whose release pages can be swapped between polls."""

    async def fake_release(self, rid: str, title: str) -> dict:  # noqa: ANN001
        return pages[rid]

    with (
        patch.object(
            MunskankarnaCoordinator, "_async_fetch_index",
            new=AsyncMock(return_value=list(INDEX)),
        ),
        patch.object(MunskankarnaCoordinator, "_async_fetch_release", new=fake_release),
    ):
        yield


async def test_an_unchanged_cycle_is_not_written_again(hass: HomeAssistant) -> None:
    """Published pages are immutable, so most polls change nothing at all.

    Rewriting the whole file regardless costs 257 kB every six hours at the
    defaults — about 1 MB a day of byte-identical writes, usually onto an SD
    card. Roughly 99% of them are avoidable.
    """
    entry = create_entry(hass, options={CONF_KINDS: [KIND_TILLFALLIGT]})
    coordinator = MunskankarnaCoordinator(hass, entry)
    pages = {r["id"]: _result(r["id"]) for r in INDEX}

    with _site(pages), _writes(coordinator) as writes:
        await coordinator.async_load_history()
        await coordinator.async_refresh()
        after_first = writes.count
        await coordinator.async_refresh()
        await coordinator.async_refresh()

    assert after_first == 1, f"the first cycle wrote {after_first} time(s)"
    assert writes.count == 1, (
        f"two unchanged cycles wrote {writes.count - after_first} more time(s)"
    )


async def test_a_changed_release_is_written(hass: HomeAssistant) -> None:
    """Skipping a write must depend on the content, not on the clock."""
    entry = create_entry(hass, options={CONF_KINDS: [KIND_TILLFALLIGT]})
    coordinator = MunskankarnaCoordinator(hass, entry)
    pages = {r["id"]: _result(r["id"]) for r in INDEX}

    with _site(pages), _writes(coordinator) as writes:
        await coordinator.async_load_history()
        await coordinator.async_refresh()
        baseline = writes.count

        newest = "t-2026-09-11"
        pages[newest] = {
            **pages[newest],
            "wines": [
                build_wine(newest, "Ett Vin"),
                build_wine(newest, "Sent Tillagt", score=16.0),
            ],
        }
        await coordinator.async_refresh()

    assert writes.count == baseline + 1, "a changed release was not persisted"


async def test_an_upgrade_persists_the_announcement_record(
    hass: HomeAssistant,
) -> None:
    """The record must be written even when the history itself is unchanged.

    1.1.3 stored history and nothing else. On upgrade the first cycle seeds
    the record of what has been announced while the releases stay byte for
    byte the same — so a check that looked only at the history would skip the
    write, and every restart would seed again and re-announce.
    """
    entry = create_entry(hass, options={CONF_KINDS: [KIND_TILLFALLIGT]})
    seeding = MunskankarnaCoordinator(hass, entry)
    pages = {r["id"]: _result(r["id"]) for r in INDEX}
    with _site(pages):
        await seeding.async_load_history()
        await seeding.async_refresh()
    stored_history = (await seeding._store.async_load())["history"]

    # Exactly what 1.1.3 left behind: history, no record.
    await seeding._store.async_save({"history": stored_history})

    upgraded = MunskankarnaCoordinator(hass, entry)
    with _site(pages), _writes(upgraded) as writes:
        await upgraded.async_load_history()
        await upgraded.async_refresh()

    assert writes.count == 1, "the seeded announcement record was never persisted"
    assert (await upgraded._store.async_load()).get("seen"), "the record is missing"


# -- a malformed cache must be discarded, not trusted ----------------------
#
# Validating only that each kind maps to a list let a cached `[{}]` through,
# and the first cycle then raised `KeyError: 'release'`. Because the cache
# stays on disk, every retry hit the same failure: a broken cache blocked setup
# permanently, which is exactly what a cache must never do.


def _store_raw(hass_storage: dict, entry_id: str, data: object) -> None:
    hass_storage[f"{DOMAIN}.history_{entry_id}"] = {
        "version": 1,
        "minor_version": 1,
        "key": f"{DOMAIN}.history_{entry_id}",
        "data": data,
    }


async def _setup_with_site(hass: HomeAssistant, entry) -> list[str]:  # noqa: ANN001
    fetched: list[str] = []

    async def fake_fetch(self, rid: str, title: str) -> dict:  # noqa: ANN001
        fetched.append(rid)
        return _result(rid)

    with (
        patch.object(
            MunskankarnaCoordinator, "_async_fetch_index", new=AsyncMock(return_value=INDEX)
        ),
        patch.object(MunskankarnaCoordinator, "_async_fetch_release", new=fake_fetch),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return fetched


@pytest.mark.parametrize(
    "payload",
    [
        ["not", "a", "dict"],
        "a string",
        42,
    ],
    ids=["list", "string", "number"],
)
async def test_a_non_dict_store_does_not_prevent_setup(
    hass: HomeAssistant, hass_storage: dict, payload: object
) -> None:
    entry = create_entry(hass, options={CONF_KINDS: [KIND_TILLFALLIGT]})
    _store_raw(hass_storage, entry.entry_id, payload)

    await _setup_with_site(hass, entry)

    coordinator = entry.runtime_data
    assert coordinator.last_update_success is True
    assert len(coordinator.data["history"][KIND_TILLFALLIGT]) == 3


@pytest.mark.parametrize(
    "bad",
    [
        {},
        "not a release",
        None,
        {"release": "x", "wines": []},
        {"release": {"title": "no id"}, "wines": []},
        {"release": {"id": "t-2026-09-04", "date": 20260904}, "wines": []},
        {"release": build_release("t-2026-09-04", KIND_TILLFALLIGT, "2026-09-04"),
         "wines": "not a list"},
        {"release": build_release("t-2026-09-04", KIND_TILLFALLIGT, "2026-09-04"),
         "wines": [{"name": "no id"}]},
    ],
    ids=["empty", "string", "none", "release-not-dict", "no-id", "bad-date",
         "wines-not-list", "wine-without-id"],
)
async def test_a_malformed_cached_release_is_refetched(
    hass: HomeAssistant, hass_storage: dict, bad: object
) -> None:
    """The bad record is dropped and read again; the good ones are kept."""
    entry = create_entry(hass, options={CONF_KINDS: [KIND_TILLFALLIGT]})
    _store_raw(
        hass_storage,
        entry.entry_id,
        {"history": {KIND_TILLFALLIGT: [
            _result("t-2026-09-11"), bad, _result("t-2026-08-28"),
        ]}},
    )

    fetched = await _setup_with_site(hass, entry)

    coordinator = entry.runtime_data
    assert coordinator.last_update_success is True
    assert [r["release"]["id"] for r in coordinator.data["history"][KIND_TILLFALLIGT]] == [
        "t-2026-09-11", "t-2026-09-04", "t-2026-08-28"
    ]
    # The current release is always re-read; the malformed one had to be too.
    # The valid older release was not, so the rest of the cache still counts.
    assert sorted(fetched) == ["t-2026-09-04", "t-2026-09-11"], fetched


async def test_a_malformed_cache_does_not_survive_the_next_write(
    hass: HomeAssistant, hass_storage: dict
) -> None:
    """A retry must not meet the same broken record again."""
    entry = create_entry(hass, options={CONF_KINDS: [KIND_TILLFALLIGT]})
    _store_raw(hass_storage, entry.entry_id, {"history": {KIND_TILLFALLIGT: [{}]}})

    await _setup_with_site(hass, entry)

    stored = hass_storage[f"{DOMAIN}.history_{entry.entry_id}"]["data"]["history"]
    assert all("release" in r for r in stored[KIND_TILLFALLIGT])


# -- a restored release stands in for a failed refresh ---------------------
#
# After a restart `self.data` is empty, so the carry-over for a kind whose
# refresh failed found nothing and the kind's current-release sensor went
# without data, even though a valid release for it had just been restored.


async def test_a_restored_release_covers_a_failed_kind_after_restart(
    hass: HomeAssistant, hass_storage: dict
) -> None:
    from custom_components.munskankarna.api import MunskankarnaError
    from custom_components.munskankarna.const import KIND_HITLISTAN

    entry = create_entry(
        hass, options={CONF_KINDS: [KIND_TILLFALLIGT, KIND_HITLISTAN]}
    )
    monthly = {
        "release": build_release("h-2026-08-20", KIND_HITLISTAN, "2026-08-20",
                                 wine_count=1),
        "wines": [build_wine("h-2026-08-20", "Ett Hitvin")],
        "warnings": [],
        "page_valid": True,
    }
    _store_raw(
        hass_storage,
        entry.entry_id,
        {"history": {
            KIND_TILLFALLIGT: [_result("t-2026-09-04")],
            KIND_HITLISTAN: [monthly],
        }},
    )

    index = [
        build_release("t-2026-09-11", KIND_TILLFALLIGT, "2026-09-11"),
        build_release("t-2026-09-04", KIND_TILLFALLIGT, "2026-09-04"),
        build_release("h-2026-08-20", KIND_HITLISTAN, "2026-08-20"),
    ]

    async def fake_fetch(self, rid: str, title: str) -> dict:  # noqa: ANN001
        if rid.startswith("h-"):
            raise MunskankarnaError("Hitlistan is down")
        return _result(rid)

    with (
        patch.object(
            MunskankarnaCoordinator, "_async_fetch_index", new=AsyncMock(return_value=index)
        ),
        patch.object(MunskankarnaCoordinator, "_async_fetch_release", new=fake_fetch),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    coordinator = entry.runtime_data
    assert coordinator.last_update_success is True

    weekly = coordinator.release_for(KIND_TILLFALLIGT)
    assert weekly["release"]["id"] == "t-2026-09-11"
    assert not weekly.get("stale")

    hit = coordinator.release_for(KIND_HITLISTAN)
    assert hit is not None, "the restored Hitlistan release was not published"
    assert hit["release"]["id"] == "h-2026-08-20"
    assert hit.get("stale") is True, "a release that did not refresh must say so"
    assert coordinator.retained(KIND_HITLISTAN), "Hitlistan fell out of history"


def test_cached_bare_varunummer_links_are_repaired_on_load() -> None:
    """A link cached before the varunummer fix must not stay broken.

    Releases stay in the archive for weeks, so the fixed URL is rebuilt from
    the article number on load instead of trusting the stored one.
    """
    from custom_components.munskankarna.coordinator import _normalized_result

    cached = _result("t-2026-12-18")
    cached["wines"] = [
        {**cached["wines"][0], "article_number": "95040",
         "product_url": "https://www.systembolaget.se/produkt/vin/95040/"},
        {**cached["wines"][0], "id": "t-2026-12-18/webbvin",
         "article_number": None, "product_url": None},
    ]
    loaded = _normalized_result(cached)
    assert loaded is not None
    urls = [w["product_url"] for w in loaded["wines"]]
    assert urls == ["https://www.systembolaget.se/produkt/vin/9504001/", None]
