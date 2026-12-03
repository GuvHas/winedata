# Changelog

The Release workflow publishes the section matching the manifest version as
the top of that GitHub Release's notes.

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
