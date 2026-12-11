# Changelog

The Release workflow publishes the section matching the manifest version as
the top of that GitHub Release's notes.

## 1.3.3

Fixes Systembolaget links for Munskänkarna's December 2026 releases. Entity
ids and config entries are unchanged; nothing to do after updating but restart.

### Systembolaget links work again

- From December 2026 Munskänkarna lists the short varunummer (`95040`)
  instead of Systembolaget's full product number (`9504001`). Links built
  from it returned 404, or opened an unrelated product that owns the short
  number. Short numbers now link to the standard bottle (`…/9504001/`); full
  numbers from older releases are unchanged.
- Links already saved in the archive are rebuilt on restart, so recent
  releases are fixed without waiting for them to be fetched again.
- `article_number` still shows the number as Munskänkarna prints it.

## 1.3.2

Fixes from an external review of 1.3.1. Entity ids, config entries and stored
history are unchanged; nothing to do after updating but restart.

### The archive stays complete, and "current" means current

- A tasting type missing from one poll of Munskänkarna's index no longer
  disappears from the saved archive and from **Sök viner**. Its releases are
  kept and marked as saved results until it is listed again.
- When the site republishes a week under a new release id on the same date,
  the release just fetched is the current one, for the sensor and for
  *Endast aktuella*. Before, the old record could win the date tie and stay.
- When a whole poll fails, search results and MQTT state now say the results
  are saved (`stale: true`, *visar sparade resultat*) until the next good
  poll. The last successful check time is kept.
- A malformed record in the stored archive (a missing wine count, a score
  stored as text) no longer breaks sensors or every search. Only that release
  is dropped and fetched again; fields that can be derived are filled in.

### Notifications and rate limits during setup

- A release found while the integration is starting or reloading is
  announced once the integration is loaded, so the digest's search finds it.
  Before, the digest's search could fail and the release was not offered
  again.
- A rate limit (`Retry-After`) hit during startup is remembered across Home
  Assistant's setup retries, so a retry does not contact the site early.

### Security

- Member credentials are only sent over HTTPS. Setup and reauthentication
  refuse a username and password with an `http://` address, the client
  refuses to log in over one (covering existing entries), and the login is
  never resent to a plain-HTTP redirect. An existing `http://` entry with
  credentials stops with an error asking you to add it again with `https://`.

### Smaller fixes

- MQTT discovery sends `default_entity_id` instead of `object_id`, which Home
  Assistant 2026.4 removed, so discovered sensors get the intended per-entry
  entity id. `unique_id` is unchanged, so existing MQTT entities keep theirs.
- **Sök viner**: entries with the same title are told apart in the picker,
  and the entry list is fetched again after a reconnect or when a search
  reports several entries, instead of asking you to choose from a hidden
  picker. A new entry for a site other than the default is titled with its
  host.

## 1.3.1

**Requires Home Assistant 2026.8.0 or newer.** 1.3.0 is the last release that
supports Home Assistant 2024.12 up to 2026.7; stay on it until you upgrade
Home Assistant (HACS → Munskänkarna → ⋮ → Redownload → `v1.3.0`).

### Sök viner — search the archive from the dashboard

- New **Sök viner** view in `dashboard/munskankarna-lovelace.yaml`: search
  every retained wine by name, producer or grape, country, colour, lowest
  score, highest price, Fynd, tasting type, region, release date and current
  releases only, from a phone, without Developer Tools or YAML.
- It is a small card, `custom:munskankarna-search-card`, that ships inside the
  integration and is loaded automatically. It calls
  `munskankarna.search_wines` and renders the response: an honest count
  (*Visar 10 av 37 träffar*), **Visa fler** up to 100 rows, score, price,
  Fynd, release and links to Systembolaget and Munskänkarna, and a marker on
  results from a tasting type that could not be refreshed.
- Searching reads only the local archive: no sync, no request to
  Munskänkarna. Filters and results stay in each browser — two people
  searching on two phones never overwrite each other.

### To see it

1. Update in HACS and **restart Home Assistant**, then reload the browser or
   app.
2. Paste the updated dashboard file into your Munskänkarna dashboard, or add
   `type: custom:munskankarna-search-card` to any dashboard. See the README,
   *Sök viner*.
