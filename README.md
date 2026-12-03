# Munskänkarna for Home Assistant

[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz/)
[![Home Assistant](https://img.shields.io/badge/Home%20Assistant-2026.8.0%2B-41BDF5.svg)](https://www.home-assistant.io/)
[![Version](https://img.shields.io/badge/version-1.2.0-blue.svg)](https://github.com/GuvHas/winedata/releases)

Weekly wine reviews from **Munskänkarna**, Sweden's wine society, matched to
**Systembolaget's** catalog — on your dashboard, and available to automations.

Munskänkarna's tasting panel grades new Systembolaget releases on a 20-point
scale and flags price/quality as *Fynd* → *Mer än prisvärt* → *Prisvärt* →
*Ej prisvärt*. This integration tracks the current release of each tasting type
and exposes every wine with its **article number and a direct product link**, so
a bargain is one tap from the Systembolaget page.

> [!NOTE]
> An unofficial, community-built integration. Not affiliated with, endorsed by
> or supported by Munskänkarna or Systembolaget — please send questions here,
> not to them.

---

## Contents

- [What you get](#what-you-get)
- [Prerequisites](#prerequisites)
- [Installation](#installation)
- [Configuration](#configuration)
- [Entities](#entities)
- [Dashboard examples](#dashboard-examples)
- [Sök viner — search from the dashboard](#sök-viner--search-from-the-dashboard)
- [Events](#events)
- [Automations](#automations)
- [Services](#services)
- [Searching the archive](#searching-the-archive)
- [MQTT bridge](#mqtt-bridge-optional)
- [Release history](#release-history)
- [How it stays current](#how-it-stays-current)
- [Troubleshooting](#troubleshooting)
- [Development](#development)
- [Attribution](#attribution)

---

## What you get

- One sensor per tasting type, always tracking its **current** release
- Top pick, *Fynd* count, latest release date and total wines tested
- Every wine carries its **Systembolaget article number and product URL**
- Releases roll over automatically — next week's tasting appears with no
  reconfiguration and the same `entity_id`
- **Keeps the last few releases per tasting type**, so a dashboard can show
  several weeks at once
- **Searches every retained wine on demand** with `munskankarna.search_wines`,
  including the ones no sensor has room to show, without a request to
  Munskänkarna
- **Freshness per tasting type**, so a dashboard can tell a category refreshed
  this morning from one still showing last Tuesday's results
- Optional MQTT bridge for consumers outside Home Assistant
- Full UI setup, English and Swedish, diagnostics with credentials redacted

## Prerequisites

| | |
|---|---|
| Home Assistant | **2026.8.0** or newer |
| Python | 3.14.2 or newer (whatever your HA ships) |
| Dependencies | `httpx`, `beautifulsoup4` — pure Python, installed automatically |
| Account | **None.** The review pages are public; a member login is optional |

No API key, no scraping setup, no compiled dependencies.

### Running an older Home Assistant

Releases after 1.3.0 require Home Assistant 2026.8.0. **1.3.0 is the last
release that supports Home Assistant 2024.12 up to 2026.7** — stay on it
until you upgrade Home Assistant. HACS refuses to install a release whose
minimum is newer than your core; to go back to 1.3.0 use **HACS → Munskänkarna
→ ⋮ → Redownload** and pick `v1.3.0`.

| Integration | Home Assistant |
|---|---|
| after 1.3.0 | 2026.8.0 or newer |
| 1.3.0 and earlier | 2024.12.0 or newer |

## Installation

### HACS (recommended)

1. Open **HACS → Integrations**
2. Top-right **⋮ → Custom repositories**
3. Add repository `https://github.com/GuvHas/winedata`, category **Integration**
4. Find **Munskänkarna** in the list and click **Download**
5. **Restart Home Assistant**

### Manual

Copy `custom_components/munskankarna/` into your `config/custom_components/`
directory and restart Home Assistant.

## Configuration

**Settings → Devices & Services → + Add Integration → Munskänkarna**

The setup dialog asks for:

| Field | Required | Notes |
|---|---|---|
| Base URL | no | Defaults to `https://www.munskankarna.se` |
| Username | no | Member e-mail or number — only for login-gated content |
| Password | no | Only needed alongside a username. Credentials are only sent to an `https://` base URL |

Leave the credentials blank unless you need member-only content. Setup verifies
the site can be both *reached* and *parsed*, so a silent layout change fails
immediately rather than leaving you with empty sensors.

### Options

**Settings → Devices & Services → Munskänkarna → Configure**

| Option | Default | Notes |
|---|---:|---|
| Update interval (hours) | 6 | Reviews appear weekly at most |
| Wines per sensor | 10 | See the note below |
| Releases kept per tasting type | 3 | See *Release history* below |
| Tastings to track | 4 types | Webbviner excluded by default |

**Webbviner are excluded by default** — those wines are sold by independent web
merchants (Supervin, Vinupplevelser) and have **no Systembolaget article
number**, so they cannot be linked to a product page.

> **Why "wines per sensor" is capped.** A Home Assistant sensor's state is
> limited to 255 characters, so the wine list lives in attributes — and
> attributes are written to the recorder and pushed to every client on each
> update. The list is trimmed to display fields (tasting notes are omitted),
> and each entry costs roughly 500 bytes: the default of 10 is about 6 kB per
> update, and the ceiling of 25 about 13 kB. A full release would be ~49 kB.
> The release `summary` is truncated to 280 characters for the same reason —
> most tastings publish a sentence, but Webbviner publishes a ~1500-character
> editorial listing into that field.
> If you raise the cap, consider excluding the entity from the recorder.

## Entities

All entities are grouped under one **Munskänkarna** device.

| Entity | State | Key attributes |
|---|---|---|
| `sensor.munskankarna_tillfalligt_sortiment` | wines in the release | `wines`, `release_title`, `release_date`, `release_url`, `summary`, `stale`, `last_checked` |
| `sensor.munskankarna_fast_sortiment` | wines in the release | same |
| `sensor.munskankarna_hitlista` | wines in the release | same |
| `sensor.munskankarna_lokalt_och_smaskaligt` | wines in the release | same |
| `sensor.munskankarna_top_pick` | best wine's name | `score`, `price`, `url`, `article_number`, `producer` |
| `sensor.munskankarna_fynd` | number of *Fynd* | `wines` |
| `sensor.munskankarna_latest_release` | ISO date | `releases` — one row per tasting type, with `stale` and `last_checked` |
| `sensor.munskankarna_wines_tested` | total wines | `warnings` |
| `sensor.munskankarna_history` | releases retained | `releases` — the whole archive, wines included |
| `sensor.munskankarna_fynd_history` | *Fynd* across the archive | `per_kind` |
| `sensor.munskankarna_median_score` | median score, current releases | `sample_size` |
| `sensor.munskankarna_median_price_per_litre` | median kr/l | `sample_size` |
| `sensor.munskankarna_fynd_share` | % of wines that are *Fynd* | `sample_size` |

The last three are plain numbers, recorded as measurements, so Home Assistant
graphs them over time with the built-in history card — no HACS card needed.
They are what makes a price-to-score trend chartable: the wine lists live in
attributes, and attributes are not state history. A figure over no wines reads
*unknown* rather than zero, so a week with no data leaves a gap in the chart
instead of a false trough.

Entity ids are pinned to the integration's own name, so renaming the device in
the UI changes what you *see* without changing the ids your dashboards and
automations depend on.

> [!NOTE]
> Entities created **before** 1.1.1 kept whatever id Home Assistant derived at
> the time, so a renamed device could leave you with a mix —
> `sensor.munskankarna_hitlista` alongside `sensor.virtual_munskankarna_history`.
> Upgrading to **1.1.2 renames those for you** on the next restart, logging
> each rename at INFO.
>
> An id is moved unasked only when Home Assistant can be *shown* to have made
> it — when it is exactly what Home Assistant derives from the device's current
> name plus the entity name. Nothing else qualifies, however much it looks the
> part: `sensor.cellar_munskankarna_history` is what a device called *Cellar
> Munskänkarna* would have produced and equally what somebody would type, and
> renaming on that guess breaks whatever referenced it.
>
> Everything else is **offered, not taken**. Any id that does not match is
> raised under **Settings → Repairs**, which lists each one and the id it would
> become, and renames them when you confirm — so a device renamed twice, whose
> old name Home Assistant no longer records, still takes one click rather than
> a trip through the entity settings. If you chose those ids deliberately,
> close the issue instead and point the dashboard at the ids you have.
>
> An id whose target another entity already holds is listed as `(taken)` and
> skipped either way; free that id first, or keep the one you have. The notice
> withdraws itself as soon as nothing is mismatched, including when you rename
> the entities by hand.

Every sensor above is created when the integration loads, before any wines
have been fetched — an empty archive reads `0`, never *unknown*. A card saying
an entity is unknown is always an id that does not match, never data that has
not arrived yet.

A sensor exists for every tasting type you have enabled. If its release cannot
be refreshed on a given poll, it keeps the wines from the last successful one
and sets `stale: true` rather than blanking — it only reads `unavailable` if it
has never loaded. The other types are unaffected either way.

`last_checked` is when that tasting type's current release was last read
successfully, as an ISO timestamp. The types refresh independently, so it can
read this morning for Tillfälligt sortiment and Tuesday for Hitlistan; a type
with `stale: true` is showing results from that earlier check. If a whole
poll fails, every type reads `stale: true` in search results and MQTT until the
next good poll, and `last_checked` keeps the time of the last success. A type
that drops out of Munskänkarna's index keeps its saved releases, flagged
stale, rather than disappearing from search. It survives a
restart. The shipped dashboard renders it as *Hitlista · senast kontrollerad
tisdag · ⚠️ visar sparade resultat*.

### Shape of a `wines` entry

```yaml
- name: Brut Nature Gran Reserva
  full_name: Brut Nature Gran Reserva 2017
  vintage: 2017
  producer: Heretat Mas Tinell, S.L.
  score: 14.0              # Munskänkarna's 20-point scale
  band: bra                # exceptionellt | hogklassigt | bra | medelbra | enkelt
  value: mer-an-prisvart   # fynd | mer-an-prisvart | prisvart | ej-prisvart
  price: 199.0             # SEK
  price_per_litre: 265.33
  volume_ml: 750
  color: sparkling         # red | white | rose | sparkling | fortified | dessert
  country: Spanien
  region: Navarra
  grapes: [xarel-lo, macabeo, parellada]
  article_number: "9049001"
  url: https://www.systembolaget.se/produkt/vin/9049001/
  review_url: https://www.munskankarna.se/sv/vinlocus/...
```

Wines are sorted best-first: highest score, then Munskänkarna's own value
verdict, then price.

## Dashboard examples

A complete five-view dashboard is in
[`dashboard/munskankarna-lovelace.yaml`](dashboard/munskankarna-lovelace.yaml).

| View | For | Shows |
|---|---|---|
| **Veckans viner** | phone | This week's picks, one tap to Systembolaget |
| **Sök viner** | both | Search the whole retained archive — [see below](#sök-viner--search-from-the-dashboard) |
| **Alla provningar** | desktop | Full detail per tasting type, current release |
| **Arkiv** | both | Every retained release, grouped by publication date |
| **Höjdpunkter** | both | Best wines and every *Fynd* across the whole window |

### Installing it

1. **Settings → Dashboards → + Add Dashboard → New dashboard from scratch**
2. Open it, then the **pencil** (top right) **→ ⋮ → Raw configuration editor**
3. Select all, paste the file over it, **Save**

> [!WARNING]
> Pasting replaces a dashboard's *entire* configuration. Start a new dashboard
> unless you mean to overwrite an existing one.

The entity ids assume a single config entry and default naming — check yours
under **Developer Tools → States** (filter on `munskankarna`). A second config
entry gets `_2`-suffixed ids.

### Requirements

| | |
|---|---|
| Home Assistant | 2026.8.0+ (the integration's minimum) |
| Integration | 1.3.1+ for **Sök viner**; 1.1.0+ for the **Arkiv** and **Höjdpunkter** views — they read `sensor.munskankarna_history` |
| HACS frontend cards | **None.** The sensor views use only cards built into Home Assistant; **Sök viner** uses a card the integration serves itself |

Two optional HACS cards (`flex-table-card`, `auto-entities`) are sketched,
commented out, at the bottom of the file. They improve the archive views and
the dashboard is complete without them.

Responsiveness comes from the `sections` view type: `max_columns` is an upper
bound and sections reflow to one column on a phone. The mobile-leaning views
keep their tables to three or four columns so they stay readable at that width.

Every optional field is guarded with `is not none`. That is not decoration: a
markdown card that raises renders as a red error box, so one wine with no price
would take out the whole table rather than its own row. Anything sorted carries
an explicit rank for the same reason — Jinja's `sort()` raises comparing `None`
to a number, and sorting happens before any display guard can help.

Two highlights:

### Mobile — this week's picks

Tap the wine name to open it on Systembolaget.

```yaml
type: markdown
content: >-
  {% set s = 'sensor.munskankarna_tillfalligt_sortiment' %}

  {% set wines = state_attr(s,'wines') or [] %}

  ### {{ state_attr(s,'release_title') or 'Tillfälligt sortiment' }}

  {% if wines %}

  | | Vin | Pris |

  |---:|---|---:|

  {% for w in wines -%}

  | **{% if w.score is not none %}{{ w.score }}{% else %}—{% endif %}** |
  [{{ w.name }}{% if w.vintage %} {{ w.vintage }}{% endif %}]({{ w.url or
  w.review_url }}){% if w.value == 'fynd' %} ⭐{% endif %} | {% if w.price is
  not none %}{{ w.price | round(0) }} kr{% else %}—{% endif %} |

  {% endfor %}

  _{{ state_attr(s,'release_date') }} · {{ states(s) }} viner totalt_

  {% else %}_Inga viner i den här provningen._{% endif %}
```

### Desktop — full detail with comparison price

```yaml
type: markdown
content: >-
  {% set s = 'sensor.munskankarna_tillfalligt_sortiment' %}

  {% set wines = state_attr(s,'wines') or [] %}

  {% if wines %}

  | Betyg | Vin | Ursprung | Pris | kr/l | |

  |---:|---|---|---:|---:|---|

  {% for w in wines -%}

  | **{% if w.score is not none %}{{ w.score }}{% else %}—{% endif %}** |
  {{ w.name }}{% if w.vintage %} {{ w.vintage }}{% endif %}<br><sub>{{
  w.producer or '—' }}</sub> | {{ w.country or '—' }}{% if w.region %},
  {{ w.region }}{% endif %} | {% if w.price is not none %}{{ w.price | round(0)
  }} kr{% else %}—{% endif %} | {% if w.price_per_litre is not none %}{{
  w.price_per_litre | round(0) }}{% else %}—{% endif %} | {% if w.url
  %}[🔗]({{ w.url }}){% endif %} |

  {% endfor %}

  {% else %}_Ingen data._{% endif %}
```

### A refresh button

```yaml
type: button
name: Uppdatera nu
icon: mdi:refresh
tap_action:
  action: perform-action
  perform_action: munskankarna.trigger_sync
  data: {}
```

> The dashboard's templates are rendered against live entity state in the test
> suite, so they cannot drift from the attributes they read.

## Sök viner — search from the dashboard

The **Sök viner** view puts `munskankarna.search_wines` on a phone: no
Developer Tools, no YAML, no filter names to remember. It searches every wine
in every retained release — including the ones no sensor has room for — and
never contacts Munskänkarna or starts a sync.

<p align="center"><img src="docs/sok-viner-phone.png" alt="Sök viner on a phone" width="300"></p>

At the top are the text field (**Namn, producent eller druva**), **Sök** and
**Rensa**. Below them: country, colour, lowest score, highest price, sort order
and **Bara Fynd**. **Fler filter** holds tasting type, region, other
countries, a release date and **Bara aktuella släpp**. Enter searches; Rensa
clears the form and the results. An empty number field means no filter.

### Installing it

The card ships inside the integration, so there is nothing to download
separately and no dashboard resource to add:

1. Update Munskänkarna to **1.3.1** or newer in HACS and **restart Home
   Assistant**. On start the integration serves the card at
   `/munskankarna/munskankarna-search-card.js` and tells the frontend to load
   it on every page, the companion apps included.
2. Reload the browser or app once (pull down to refresh in the app).
3. Either paste the updated
   [`dashboard/munskankarna-lovelace.yaml`](dashboard/munskankarna-lovelace.yaml)
   (it has the **Sök viner** view), or add the card to any dashboard yourself:
   **Edit dashboard → + Add card → Manual**, then

   ```yaml
   type: custom:munskankarna-search-card
   ```

   For a full-width page, put it in a view of type **Panel**.

With one Munskänkarna entry nothing else is needed. With several, the card
shows a **Munskänkarna-post** picker and passes the chosen
`config_entry_id`; to pin a card to one entry, add
`config_entry_id: <entry id>` to its config.

If the view shows *Custom element doesn't exist: munskankarna-search-card*, the
running Home Assistant has not loaded 1.3.1 yet: restart it, then reload the
page. Only if your setup blocks extra frontend modules, add the file as a
resource by hand under **Settings → Dashboards → ⋮ → Resources → Add
resource**: URL `/munskankarna/munskankarna-search-card.js`, type
**JavaScript module**.

Filters and results live in the browser that searched. Two people searching
from two phones never see each other's results, and nothing is written to a
helper entity or the recorder.

### A worked example

*"Show me red wines from Italy or Spain, scoring at least 16/20, for at most
300 kr."*

1. Tap **Italien** and **Spanien** under *Land*, and **Rött** under *Färg*.
2. Type `16` in **Lägsta betyg** and `300` in **Högsta pris**.
3. Press Enter or **Sök**.

The card sends exactly this action call and renders the response:

```yaml
action: munskankarna.search_wines
data:
  countries: [Italien, Spanien]
  colors: [red]
  min_score: 16
  max_price_sek: 300
  sort: score
  limit: 10
```

The answer reads *5 träffar.* (or *Visar 10 av 37 träffar.* when there are more
than fit; **Visa fler** asks again for up to 100). Each wine shows name and
vintage, score out of 20, price in kronor and its value verdict, with Fynd
highlighted; below that producer, region and country, tasting type, release
date and its place in that release, then **Systembolaget** and
**Munskänkarna** links when they exist. Anything missing shows as —. A
tasting type that could not be refreshed is marked *Sparat resultat*, with
when it was last checked.

The other two searches the view is built for:

- *"Find Nebbiolo in the retained archive, cheapest first"* — type `Nebbiolo`,
  set **Sortering** to *Billigast först*, Sök.
- *"Show me only Fynd from the current Tillfälligt sortiment release"* — tick
  **Bara Fynd**, open **Fler filter**, tap **Tillfälligt sortiment** and tick
  **Bara aktuella släpp**, Sök.

## Events

The integration fires two events on the Home Assistant bus. It sends no
notifications of its own — Home Assistant already owns delivery, targeting and
quiet hours, so these are the primitive your automations route.

| Event | Fires | Data |
|---|---|---|
| `munskankarna_wine_released` | once per newly reviewed wine | `config_entry_id`, `kind`, `kind_label`, `release_id`, `release_date`, plus every field of a `wines` entry |
| `munskankarna_release_published` | once per new release | `config_entry_id`, `kind`, `kind_label`, `release_id`, `title`, `date`, `url`, `wine_count` |

Each wine is announced once, ever. Within a release they arrive best-first, so
an automation acting on the first event gets the best wine.

> [!NOTE]
> Nothing is announced for wines that were already there when you installed or
> upgraded. The first poll that loads a tasting type seeds it quietly — per
> type, so turning on another type later, or one that failed on the first poll
> and recovers, does not announce its back catalogue either. Nothing dated
> before the newest release on record is announced afterwards, so raising
> **Releases kept per type** backfills older weeks without notifying you about
> them.

Every new wine of a release is announced at once, so an automation that
notifies per wine needs `mode: queued` with room for a whole release. The
default `single` mode keeps the first wine and drops the rest, and those wines
are not announced again.

## Automations

### The bargain blueprint

A ready-made automation ships in the repo: **Munskänkarna: notify on a
bargain**. Filters for bargains-only, minimum score, maximum price, tasting
types, colours, countries, regions and producers; leave any of them at its
default to ignore it. It notifies once per wine — for one notification per
release, use the digest below instead.

[**Import it into Home Assistant**](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2FGuvHas%2Fwinedata%2Fblob%2Fmain%2Fblueprints%2Fautomation%2Fmunskankarna%2Ffynd_alert.yaml) — or Settings → Automations & scenes
→ Blueprints → Import blueprint, and paste:

```
https://github.com/GuvHas/winedata/blob/main/blueprints/automation/munskankarna/fynd_alert.yaml
```

> [!NOTE]
> Home Assistant cannot auto-install a custom integration's blueprints, so
> this is imported by URL rather than appearing on its own. The import keeps
> the source URL, so re-importing the same link updates your copy.

### The release digest blueprint

**Munskänkarna: one digest per release** sends a single notification when a
release lands — *Tillfälligt sortiment: 3 viner matchade*, followed by the best
matches with score, price and a ⭐ for each *Fynd*, linking to the release. A
release with no match sends nothing. Same filters as the bargain blueprint,
plus how many wines to list.

It searches the release with [`munskankarna.search_wines`](#searching-the-archive),
so it costs no extra request and sees every wine of the release, not just the
ones a sensor shows.

[**Import it into Home Assistant**](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https%3A%2F%2Fgithub.com%2FGuvHas%2Fwinedata%2Fblob%2Fmain%2Fblueprints%2Fautomation%2Fmunskankarna%2Frelease_digest.yaml), or paste:

```
https://github.com/GuvHas/winedata/blob/main/blueprints/automation/munskankarna/release_digest.yaml
```

Use one or the other for the same wines: running both notifies twice.

### By hand

Notify when a genuine bargain lands:

```yaml
automation:
  - alias: "Wine: notify on a high-scoring Fynd"
    # A release announces its wines together; queue them rather than drop them.
    mode: queued
    max: 200
    triggers:
      - trigger: event
        event_type: munskankarna_wine_released
    conditions:
      - condition: template
        value_template: >-
          {{ trigger.event.data.value == 'fynd'
             and (trigger.event.data.score or 0) >= 15
             and (trigger.event.data.price or 9999) <= 150 }}
    actions:
      - action: notify.mobile_app
        data:
          title: "Veckans vinfynd 🍷"
          message: >-
            {{ trigger.event.data.name }} — {{ trigger.event.data.score }}/20,
            {{ trigger.event.data.price }} kr
          data:
            url: "{{ trigger.event.data.url }}"
```

Because the event fires once per wine, this notifies once — not on every poll
for as long as the wine stays in the release.

Light something up when an exceptional wine is released:

```yaml
automation:
  - alias: "Wine: flash the rack on an exceptional score"
    triggers:
      - trigger: event
        event_type: munskankarna_wine_released
    conditions:
      - "{{ (trigger.event.data.score or 0) >= 18 }}"
    actions:
      - action: light.turn_on
        target:
          entity_id: light.wine_rack
        data:
          rgb_color: [130, 20, 40]
          effect: pulse
```

## Services

| Service | Purpose |
|---|---|
| `munskankarna.trigger_sync` | Fetch the latest reviews immediately |
| `munskankarna.publish_mqtt` | Publish the current snapshot to MQTT (`topic`, `retain`) |
| `munskankarna.search_wines` | Search every retained wine and return the matches — see below |

## Searching the archive

The sensors show a capped, best-first slice of each release, because their
attributes are recorded on every update. The integration keeps every wine of
every retained release in `.storage`, and `munskankarna.search_wines` searches
all of it and hands the result back to the calling script. It reads only what
is already stored: no request reaches Munskänkarna, however often you call it.

```yaml
- action: munskankarna.search_wines
  data:
    countries: [Italien, Spanien]
    colors: [red]
    min_score: 16
    max_price_sek: 300
    limit: 10
  response_variable: wine_matches
- action: notify.mobile_app_din_telefon
  data:
    title: "{{ wine_matches.total }} viner matchade"
    message: >-
      {% for w in wine_matches.wines %}{{ w.name }} {{ w.vintage or '' }} —
      {{ w.score }}/20, {{ w.price | round(0) }} kr ({{ w.kind_label }},
      {{ w.release_date }})
      {% endfor %}
```

A wine ranked 26th in its release is invisible to a sensor showing ten, and is
found by the search all the same.

| Field | Matches |
|---|---|
| `kinds` | tasting types, by slug (`tillfalligt-sortiment`, `hitlistan`, …) |
| `colors` | `red`, `white`, `rose`, `sparkling`, `fortified`, `dessert`, `other` |
| `countries` | as Munskänkarna writes them, in Swedish (`Italien`); case-insensitive, exact |
| `regions` | case-insensitive, anywhere in the region (`rioja` finds *Rioja Alta*) |
| `producers` | case-insensitive, anywhere in the producer's name |
| `query` | free text, anywhere in the name, producer or grapes |
| `values` | value verdicts: `fynd`, `mer-an-prisvart`, `prisvart`, `ej-prisvart` |
| `min_score`, `max_score` | the 20-point score |
| `min_price_sek`, `max_price_sek` | price in kronor |
| `release_ids` | only these releases |
| `released_since` | releases dated on or after this day |
| `current_only` | only each tasting type's newest release |
| `sort` | `score` (default: score, then value verdict, then price), `price`, `price_per_litre`, `newest` |
| `limit` | rows returned, 1–100, default 10 |
| `include_notes` | add each wine's tasting note |
| `config_entry_id` | which entry, when you have more than one |

Every filter left out matches everything. A filter you set excludes wines
missing that field: `max_price_sek: 300` does not return wines with no price.

The response:

| Key | |
|---|---|
| `total` | every match in the archive |
| `returned` | how many are in `wines` — at most `limit` |
| `truncated` | `true` when `total` is larger than `returned` |
| `searched` | how many releases and wines were searched |
| `criteria` | the filters as applied |
| `categories` | per tasting type: `kind_label`, `last_checked`, `stale`, `release_id`, `release_date`, `retained_releases` |
| `wines` | the matches, ranked |

Each row in `wines` carries every field of a [`wines` entry](#shape-of-a-wines-entry)
plus `rank` (its place in this result), `release_rank` (its place in its own
release), `id`, `value_label`, `appellation`, `kind`, `kind_label`,
`release_id`, `release_title`, `release_date`, `release_url`,
`category_last_checked` and `category_stale`. Every row has its vintage and
release date, so a script can tell this week's review from one a month old.

The row shape is meant to be built on: fields may be added, and existing ones
keep their meaning. A future CellarTracker comparison would add its verdict to
each row rather than change what is already there.

## MQTT bridge (optional)

`munskankarna.publish_mqtt` publishes **retained** discovery and state messages,
so subscribers — including Home Assistant's own MQTT discovery — get current
state on connect rather than waiting for the next poll. Retained messages are
also what lets discovered entities survive a restart.

Requires the MQTT integration. Without it, the service logs a warning and does
nothing; your sensors are unaffected.

**Topics are scoped to the config entry.** Discovery goes to
`homeassistant/sensor/munskankarna_<entry_id>/<kind>/config` and state, unless
you pass a `topic`, to `munskankarna/wines/<entry_id>/<kind>/state`. Retained
messages are keyed by topic, so without the entry id a second entry — or a
second Home Assistant sharing the broker — would overwrite the first's
discovery config and the two would collapse into one entity.

> [!NOTE]
> If you used the MQTT bridge before 1.0.4, the old retained messages are
> still on the broker under the unscoped topics and the discovered entity will
> be re-created under a new id. Clear the stale ones by publishing an empty
> retained payload to `homeassistant/sensor/munskankarna_<kind>/config`.

## Release history

The integration retains the **last few releases per tasting type**, not just the
current one, so a dashboard can show several weeks side by side. The depth is
set in Options and defaults to three.

Retention is **count-based, not age-based**, and that is deliberate. The
categories publish on very different cadences:

| Tasting type | Publishes roughly | 3 releases ≈ |
|---|---|---|
| Tillfälligt sortiment | every 7 days | 3 weeks |
| Hitlistan | every 14 days | 6 weeks |
| Lokalt och småskaligt | every 28–35 days | 3 months |
| Fast sortiment | every 30–60 days | 3–6 months |

A fixed 21-day window would hold three or four releases of *Tillfälligt
sortiment* and **nothing at all** for the others through most of each month —
two of the four tracked by default would simply read zero. Counting releases
instead means every category keeps its current release plus real history; the
trade-off is that "three releases" reaches back further for the slower ones.

> [!NOTE]
> The archive lives in `.storage`, **not the recorder**. It costs no database
> rows and no websocket traffic, and it survives a restart — so Home Assistant
> restarting does not re-read release pages that cannot have changed. Published
> release pages are treated as immutable: only the current release of each type
> is re-read on each poll, and the file is rewritten only when its contents
> actually changed — which, given that immutability, is about once a week per
> tasting type rather than once every poll.

The release index lists five releases per tasting type, which covers the
default depth of three with room to spare. Ask for more than five and the
integration follows that type's own page on the site to find the rest — one
extra request, and only for a type that is actually short. If a type still has
fewer releases published than you asked for, that is reported in the
`warnings` attribute of `sensor.munskankarna_wines_tested` rather than quietly
giving you a shorter archive than you configured.

### Why the archive sometimes shows fewer wines than you configured

Home Assistant's recorder refuses to store a state whose attributes exceed
**16 KiB**, dropping them with a warning — the entity keeps working while its
history is silently lost. The archive spans every retained release of every
tracked type, so it can outgrow that on its own.

`sensor.munskankarna_history` therefore measures its payload and trims the wine
lists **uniformly** until it fits, publishing what it did:

| Attribute | Meaning |
|---|---|
| `wines_per_release` | How many wines each retained release is showing |
| `truncated` | `true` when that is fewer than your *Wines per sensor* option |

Every release always keeps its date, wine count and link — only the wine lists
shrink, so the timeline never lies about what was published. **The dashboard
says when it is showing a trimmed list**, and the *Fynd* card reconciles what
it can list against the true total on `sensor.munskankarna_fynd_history`. With the four
default types, three releases each, expect around three wines per release; to
see more of each, track fewer tasting types or reduce the retention depth.

Wines in the archive also carry a leaner field set than the current-release
sensors — name, vintage, producer, score, value, price, price/litre and one
`url` — which is roughly 240 bytes each rather than 590.

The whole archive, wines included, is carried by the single
`sensor.munskankarna_history` entity. The per-type sensors get only a compact
`history` summary — dates and counts, no wine lists — so they stay exactly the
size they were. If you would rather the archive never reached the recorder:

```yaml
recorder:
  exclude:
    entities:
      - sensor.munskankarna_history
```

The **Arkiv** and **Höjdpunkter** views of
[the dashboard](dashboard/munskankarna-lovelace.yaml) are built on it: every
retained release grouped by publication date, and the best wines and all *Fynd*
across the whole window. Stock cards only.

## How it stays current

Every update cycle the integration re-reads Munskänkarna's release index and
selects the **newest dated release per tasting type**. When next week's
*Tillfälligt sortiment* is published, the existing sensor switches to it — same
`entity_id`, same attributes — so dashboards and automations keep working with
no reconfiguration.

Two things worth knowing:

- A release whose title has **no parseable date** will not displace a dated one.
  That is deliberate (it stops an oddly-titled special hiding the current week),
  but such a release is skipped.
- Sensors are created for **every tasting type you have enabled**, whether or
  not its page loaded on the first poll. One that was unreachable at startup
  reads `unavailable` and starts reporting as soon as a later poll succeeds —
  no reload. Enabling a new type in Options reloads the entry and adds it.
- A page that cannot be recognised as a release page at all — maintenance, a
  login wall, a redesign — **never reports zero wines**. That tasting type
  keeps its previous wines, flagged `stale: true`; if *nothing* could be
  refreshed the whole update fails, so every sensor keeps what it had. Either
  way an authoritative-looking `0` is never published.
- Recognition requires the wine list itself, not just the surrounding page. A
  redesign that keeps the chrome but renames the cards is treated as broken,
  not as a quiet week.

One client with one login serves an entire update cycle, and all I/O is
non-blocking `httpx` — nothing touches the event loop.

## Troubleshooting

**"Failed to connect, or the page layout was not recognised"**
Setup requires the site to be both reachable *and* parseable. A 200 response
that yields no releases counts as a failure, because every sensor would
otherwise be silently empty.

**A sensor is `unavailable`**
That tasting type's release failed to load; the others are unaffected. Check the
`warnings` attribute on `sensor.munskankarna_wines_tested`, or download
diagnostics from the integration page — credentials are redacted.

**Home Assistant asks me to sign in again**
Munskänkarna rejected the stored credentials. The reauth dialog only replaces
the username and password; your base URL and options are preserved.

**Updates have stopped and the log says "asked us to slow down"**
Munskänkarna returned HTTP 429 and named a cooldown, which the integration now
honours — no request is made until it expires, and pressing *Uppdatera nu* will
not override it. Download diagnostics to see
`coordinator.rate_limit_cooldown_seconds`. If it recurs, raise the update
interval in Options; the reviews are published weekly at most.

**"This dashboard references the following entities, which are unknown to
Home Assistant"**
The entities exist — read the ids Home Assistant suggests in that message. If
they carry a prefix (`sensor.virtual_munskankarna_fynd_history`), they were
registered before 1.1.1 under a renamed device. Update to 1.1.3 and restart:
the ids are renamed automatically, and the log records each one.

The entities are never missing for want of data — they are created empty at
startup — so this message always means an id mismatch. If it survives the
restart, the rename needed your say-so: **Settings → Repairs** lists each id
and the id it would become, and renames them when you confirm.

**"Detected blocking call to load_verify_locations"**
Fixed in 1.0.1 — update the integration.

## Development

```bash
pip install -r requirements-test.txt
python -m pytest          # 485 tests
ruff check custom_components tests

# The Sök viner card, in Chromium
npm install --no-save playwright@1.63.0 && npx playwright install chromium
node --test tests/frontend/search-card.test.mjs
```

The browser tests answer the card's calls only from
`tests/fixtures/search_card/scenarios.json`, and `tests/test_search_card.py`
checks that file against the real action over the websocket. After an
intentional change to the search response, regenerate it with
`UPDATE_SEARCH_CARD_FIXTURES=1 python -m pytest tests/test_search_card.py`.

CI runs the suite against the declared minimum, **exactly 2026.8.0** (the job
asserts the installed `homeassistant` version before testing), and whatever
Home Assistant ships today, plus a job exercising the
Home Assistant-independent modules on Python 3.14, on every pull request and
every merge to main. It also runs on demand from the Actions tab.

### Cutting a release

HACS shows a **commit hash** rather than a version number until the repository
has a *published GitHub Release*. It decides by calling GitHub's
`repos.releases.list` API, which returns Release objects only — **a bare git
tag is not enough**, and drafts and pre-releases are skipped.

Releasing is therefore automatic, and the manifest version is the trigger:

1. Bump `version` in `custom_components/munskankarna/manifest.json` (and the
   matching `version` in `pyproject.toml` — a test enforces they agree)
2. Merge that to `main`

That is the whole procedure. On every push to `main` the Release workflow reads
the manifest version and asks GitHub whether a Release for it already exists:

- **It does** → the run is a no-op, so ordinary merges cost nothing. The run
  logs a notice reminding you to bump the version if the change should reach
  users.
- **It does not** → the `vX.Y.Z` tag is created and a non-draft, non-prerelease
  Release marked *latest* is published. HACS then offers that version.

Because the version always comes from the manifest, the tag, the Release and
the manifest cannot disagree. A pushed `v*` tag that contradicts the manifest
fails the run rather than publishing a mismatched Release.

**Actions → Release → Run workflow** still works, as a recovery path if a run
fails for an unrelated reason; it is idempotent, as is the whole workflow.

> [!IMPORTANT]
> Forgetting the version bump is the one way to ship nothing: the code reaches
> `main` but HACS keeps offering the previous version, since there is no new
> Release to offer. The notice in the workflow log is there to catch it.

## Attribution

The reviews, scores and value verdicts this integration surfaces are the work of
**[Munskänkarna](https://www.munskankarna.se)**, Sweden's wine society, and
remain theirs. Article numbers and product pages belong to
**[Systembolaget](https://www.systembolaget.se)**.

This project is built and maintained by [@GuvHas](https://github.com/GuvHas) as
an independent, unofficial integration. It is **not affiliated with, endorsed by
or supported by Munskänkarna or Systembolaget**, and neither organisation is
responsible for it or for anything it displays. Bugs, questions and feature
requests belong in this repository's
[issue tracker](https://github.com/GuvHas/winedata/issues) — please do not take
them to Munskänkarna or Systembolaget.

It reads Munskänkarna's **public** review pages; credentials are optional and
only needed for member-only content. Requests identify themselves honestly
rather than impersonating a browser, are spaced out, are limited to one poll
every few hours by default, and stop entirely when the site asks them to. If you
value the reviews, [support Munskänkarna](https://www.munskankarna.se) by
becoming a member.
