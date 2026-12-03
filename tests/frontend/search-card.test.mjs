// Browser tests for the "Sök viner" card.
//
// The card runs in Chromium against a stand-in `hass` whose websocket answers
// come only from tests/fixtures/search_card/scenarios.json. That file is
// generated from, and checked against, the real action by
// tests/test_search_card.py — so a request the card builds that the backend
// was never asked fails here, and every response rendered here is one the
// backend really returns.
//
//   npm install --no-save playwright@1.63.0 && npx playwright install chromium
//   node --test tests/frontend/search-card.test.mjs
//
// Set SCREENSHOT_DIR to keep phone and desktop screenshots.

import { test, before, after } from "node:test";
import assert from "node:assert/strict";
import { readFileSync, mkdirSync } from "node:fs";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import path from "node:path";

const require = createRequire(import.meta.url);
const { chromium } = require("playwright");

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const CARD = readFileSync(
  path.join(ROOT, "custom_components/munskankarna/frontend/munskankarna-search-card.js"),
  "utf8",
);
const SCENARIOS = JSON.parse(
  readFileSync(path.join(ROOT, "tests/fixtures/search_card/scenarios.json"), "utf8"),
);
const SHOTS = process.env.SCREENSHOT_DIR;
if (SHOTS) mkdirSync(SHOTS, { recursive: true });

const PHONE = { width: 390, height: 844 };
const DESKTOP = { width: 1280, height: 900 };

// Same keys, same values, order-insensitive for object keys.
function canonical(value) {
  if (Array.isArray(value)) return value.map(canonical);
  if (value && typeof value === "object") {
    return Object.fromEntries(Object.keys(value).sort().map((k) => [k, canonical(value[k])]));
  }
  return value;
}
const same = (a, b) => JSON.stringify(canonical(a)) === JSON.stringify(canonical(b));

function scenarioFor(serviceData) {
  for (const [name, s] of Object.entries(SCENARIOS)) {
    if (same(s.request, serviceData)) return { name, ...s };
  }
  return null;
}

let browser;
before(async () => {
  browser = await chromium.launch();
});
after(async () => {
  await browser?.close();
});

/**
 * A page with one card and a stand-in hass.
 *
 * opts.entries   what config_entries/get returns (default: one loaded entry)
 * opts.delays    {scenarioName: ms} to hold a response back
 * opts.override  (name, envelope) => envelope, for renderer-only tests
 */
async function open(viewport, opts = {}) {
  const context = await browser.newContext({ viewport, locale: "sv-SE", timezoneId: "Europe/Stockholm" });
  const page = await context.newPage();
  const calls = [];
  const errors = [];
  const entryLoads = [];
  page.on("pageerror", (e) => errors.push(e));
  const entries = opts.entries ?? [{ entry_id: "entry1", title: "Munskänkarna", state: "loaded" }];

  await page.exposeFunction("__ws", async (msg) => {
    if (msg.type === "config_entries/get") {
      entryLoads.push(msg);
      // opts.entryAnswers: one answer per load, in order; the last repeats.
      const answers = opts.entryAnswers;
      if (answers) return answers[Math.min(entryLoads.length, answers.length) - 1];
      return { ok: true, result: entries };
    }
    assert.equal(msg.type, "call_service");
    assert.equal(msg.domain, "munskankarna");
    assert.equal(msg.service, "search_wines");
    assert.equal(msg.return_response, true);
    calls.push(msg.service_data);
    const { config_entry_id, ...data } = msg.service_data;
    if (opts.expectEntry !== undefined) assert.equal(config_entry_id, opts.expectEntry);
    else assert.equal(config_entry_id, undefined, "one entry needs no config_entry_id");
    const scenario = scenarioFor(data);
    if (!scenario) {
      throw new Error(`no backend-verified scenario for ${JSON.stringify(data)}`);
    }
    const delay = opts.delays?.[scenario.name] ?? 0;
    if (delay) await new Promise((r) => setTimeout(r, delay));
    let envelope = { context: { id: "ctx" }, ...scenario.envelope };
    if (opts.override) envelope = opts.override(scenario.name, envelope);
    if (envelope.error) return { ok: false, error: envelope.error };
    return { ok: true, result: envelope };
  });

  await page.setContent(`<!doctype html><html><head><meta name="viewport" content="width=device-width, initial-scale=1">
    <style>
      html, body { margin: 0; font-family: system-ui, sans-serif; background: #fafafa; }
      ha-card { display: block; background: #fff; border-radius: 12px; }
      :root { --primary-color: #03a9f4; --secondary-text-color: #5f6368;
        --divider-color: #e0e0e0; --primary-text-color: #212121; }
    </style></head><body></body></html>`);
  await page.evaluate(() => {
    customElements.define("ha-card", class extends HTMLElement {});
  });
  await page.addScriptTag({ content: CARD, type: "module" });
  await page.evaluate(() => {
    const card = document.createElement("munskankarna-search-card");
    card.setConfig({});
    window.__listeners = [];
    card.hass = {
      callWS: async (msg) => {
        const r = await window.__ws(msg);
        if (r.ok) return r.result;
        throw r.error; // the shape home-assistant-js-websocket rejects with
      },
      // The parts of home-assistant-js-websocket's Connection the card uses.
      connection: {
        addEventListener: (type, cb) => window.__listeners.push([type, cb]),
      },
    };
    document.body.append(card);
  });
  const card = page.locator("munskankarna-search-card");
  return { context, page, card, calls, errors, entryLoads };
}

const rows = (card) => card.locator("li.wine");
const status = (card) => card.locator("#status");
const settled = (card) =>
  card.locator(":scope").page().waitForFunction(() => {
    const s = document.querySelector("munskankarna-search-card").getAttribute("data-state");
    return s === "done" || s === "error";
  });

async function chip(card, label) {
  await card.locator(".chip", { hasText: new RegExp(`^${label}$`) }).click();
}

async function noHorizontalScroll(page) {
  const { sw, cw } = await page.evaluate(() => ({
    sw: document.documentElement.scrollWidth,
    cw: document.documentElement.clientWidth,
  }));
  assert.ok(sw <= cw, `page scrolls horizontally: ${sw} > ${cw}`);
}

async function shot(page, name) {
  if (SHOTS) await page.screenshot({ path: path.join(SHOTS, `${name}.png`), fullPage: true });
}

// ---------------------------------------------------------------------------

test("before searching, the card says so and the form leads with text, Sök and Rensa", async () => {
  const { context, page, card } = await open(PHONE);
  await assert.doesNotReject(card.getByText("Inte sökt än").waitFor());
  assert.equal(await card.getAttribute("data-state"), "idle");
  const label = card.locator(".searchrow label.field");
  assert.match(await label.innerText(), /Namn, producent eller druva/);
  assert.deepEqual(await card.locator(".searchrow button").allInnerTexts(), ["Sök", "Rensa"]);
  // Less common filters are folded away on a phone.
  assert.equal(await card.locator("#more").evaluate((d) => d.open), false);
  await noHorizontalScroll(page);
  await shot(page, "phone-idle");
  await context.close();
});

test("red wines from Italy or Spain, ≥16/20, ≤300 kr — phone", async () => {
  const { context, page, card, calls, errors } = await open(PHONE);
  await chip(card, "Italien");
  await chip(card, "Spanien");
  await chip(card, "Rött");
  await card.locator("#min_score").fill("16");
  await card.locator("#max_price_sek").fill("300");
  await card.locator("#max_price_sek").press("Enter"); // Enter submits
  await settled(card);

  assert.deepEqual(calls, [SCENARIOS.red_italy_spain.request]);
  assert.match(await status(card).innerText(), /^5 träffar\./);
  assert.equal(await rows(card).count(), 5);

  const first = rows(card).first();
  assert.match(await first.locator(".name").innerText(), /Toscana Rosso\s*2020/);
  assert.equal(await first.locator(".score").innerText(), "16,5/20");
  assert.equal(await first.locator(".price").innerText(), "189 kr");
  assert.match(await first.locator(".badge.fynd").innerText(), /Fynd/);
  assert.match(await first.locator(".details").innerText(), /Marchesi Exempel · Toscana, Italien · Tillfälligt sortiment · släppt 2026-11-20/);
  assert.deepEqual(await first.locator(".links a").allInnerTexts(), ["Systembolaget", "Munskänkarna"]);

  // Hitlistan could not be refreshed: its row and the status say so.
  const ribera = rows(card).filter({ hasText: "Ribera del Duero" });
  assert.equal(await ribera.locator(".badge.stale").innerText(), "Sparat resultat");
  assert.match(await status(card).innerText(), /Hitlista: visar sparade resultat, senast kontrollerad 1 dec\.? 10:15/);
  assert.equal(await rows(card).locator(".badge.stale").count(), 1);

  await noHorizontalScroll(page);
  // Name, score, price and Fynd all visible without scrolling sideways.
  for (const sel of [".name", ".score", ".price", ".badge"]) {
    const box = await first.locator(sel).first().boundingBox();
    assert.ok(box && box.x >= 0 && box.x + box.width <= PHONE.width, `${sel} off screen`);
  }
  await shot(page, "phone-red-italy-spain");
  assert.deepEqual(errors, []);
  await context.close();
});

test("Nebbiolo across the archive, cheapest first — missing price and vintage", async () => {
  const { context, page, card, calls } = await open(PHONE);
  await card.locator("#query").fill("Nebbiolo");
  await card.locator("#sort").selectOption("price");
  await card.locator("#search").click();
  await settled(card);

  assert.deepEqual(calls, [SCENARIOS.nebbiolo_cheapest.request]);
  const names = await rows(card).locator(".name").allInnerTexts();
  assert.deepEqual(names.map((n) => n.split("\n")[0].replace(/\s+\S+$/, "")), [
    "Nebbiolo d'Alba", "Langhe Nebbiolo", "Gattinara", "Barolo Cannubi", "Nebbiolo utan pris",
  ]);
  const langhe = rows(card).nth(1);
  assert.match(await langhe.locator(".details").innerText(), /plats 26 i släppet/);

  const missing = rows(card).last();
  assert.equal(await missing.locator(".price").innerText(), "—");
  assert.equal(await missing.locator(".vintage").innerText(), "—");
  assert.match(await missing.locator(".details").innerText(), /^— · Italien · /);
  assert.deepEqual(await missing.locator(".links a").allInnerTexts(), ["Munskänkarna"]);
  const text = await card.locator("#results").innerText();
  assert.doesNotMatch(text, /None|undefined|null|NaN|\b0 kr/);
  await noHorizontalScroll(page);
  await shot(page, "phone-nebbiolo");
  await context.close();
});

test("only Fynd from the current Tillfälligt sortiment release finds the 26th wine", async () => {
  const { context, page, card, calls } = await open(PHONE);
  await card.locator("#fynd").check();
  await card.locator("#more summary").click();
  await chip(card, "Tillfälligt sortiment");
  await card.locator("#current_only").check();
  await card.locator("#search").click();
  await settled(card);

  assert.deepEqual(calls, [SCENARIOS.fynd_current_tillfalligt.request]);
  assert.equal(await rows(card).count(), 4);
  assert.equal(await rows(card).locator(".badge.fynd").count(), 4);
  const langhe = rows(card).filter({ hasText: "Langhe Nebbiolo" });
  assert.match(await langhe.locator(".details").innerText(), /plats 26 i släppet/);
  await shot(page, "phone-fynd-current");
  await context.close();
});

test("truncated results count honestly and Visa fler replaces the rows", async () => {
  const { context, page, card, calls } = await open(PHONE);
  await card.locator("#search").click();
  await settled(card);
  assert.match(await status(card).innerText(), /^Visar 10 av 37 träffar\./);
  assert.equal(await rows(card).count(), 10);

  await card.locator("#showmore").click();
  await page.waitForFunction(() =>
    document.querySelector("munskankarna-search-card").shadowRoot
      .querySelector("#status").innerText.startsWith("Visar 30"));
  assert.equal(await rows(card).count(), 30);
  // Replaced, not appended: rank 1..30, no duplicates.
  const ranks = await rows(card).locator(".rank").allTextContents();
  assert.deepEqual(ranks, Array.from({ length: 30 }, (_, i) => `${i + 1}.`));

  await card.locator("#showmore").click();
  await page.waitForFunction(() =>
    document.querySelector("munskankarna-search-card").shadowRoot
      .querySelector("#status").innerText.startsWith("37 träffar"));
  assert.equal(await rows(card).count(), 37);
  assert.equal(await card.locator("#showmore").count(), 0);
  assert.deepEqual(calls.map((c) => c.limit), [10, 30, 50]);
  await context.close();
});

test("a search with no matches, and one with nothing to search", async () => {
  const { context, card } = await open(PHONE);
  await card.locator("#query").fill("Zinfandel");
  await card.locator("#query").press("Enter");
  await settled(card);
  assert.match(await status(card).innerText(), /Inga viner matchade dina filter\./);
  assert.equal(await rows(card).count(), 0);

  await card.locator("#clear").click();
  await card.locator("#more summary").click();
  await card.locator("#released_since").fill("2027-01-01");
  await card.locator("#search").click();
  await settled(card);
  assert.match(await status(card).innerText(), /inga viner att söka bland i det valda urvalet/);
  await context.close();
});

test("a rejected search shows Sökningen misslyckades with the reason", async () => {
  const { context, page, card } = await open(PHONE);
  await card.locator("#min_score").fill("25");
  await card.locator("#search").click();
  await settled(card);
  const text = await status(card).innerText();
  assert.match(text, /Sökningen misslyckades/);
  assert.match(text, /Ogiltig sökning: value must be at most 20/);
  assert.equal(await card.getAttribute("data-state"), "error");
  await shot(page, "phone-error");
  await context.close();
});

test("blank numeric fields are no filter, not zero", async () => {
  const { context, card, calls } = await open(PHONE);
  await card.locator("#min_score").fill("");
  await card.locator("#max_price_sek").fill("");
  await card.locator("#search").click();
  await settled(card);
  assert.deepEqual(calls, [{ sort: "score", limit: 10 }]);
  await context.close();
});

test("a slower earlier search never overwrites a newer one", async () => {
  const { context, page, card } = await open(PHONE, { delays: { everything: 600 } });
  await card.locator("#search").click(); // slow: everything
  assert.equal(await card.getAttribute("data-state"), "loading");
  await card.locator("#query").fill("Nebbiolo");
  await card.locator("#sort").selectOption("price");
  await card.locator("#query").press("Enter");
  await settled(card);
  await page.waitForTimeout(900); // the slow answer has arrived by now
  assert.equal(await rows(card).count(), 5);
  assert.match(await status(card).innerText(), /^5 träffar/);
  await context.close();
});

test("Rensa resets the form and results, and a late answer stays gone", async () => {
  const { context, page, card } = await open(PHONE, { delays: { nebbiolo_cheapest: 600 } });
  await card.locator("#query").fill("Nebbiolo");
  await card.locator("#sort").selectOption("price");
  await chip(card, "Italien");
  await card.locator("#search").click();
  await card.locator("#clear").click();
  await page.waitForTimeout(900);
  assert.equal(await card.getAttribute("data-state"), "idle");
  assert.equal(await rows(card).count(), 0);
  assert.equal(await card.locator("#query").inputValue(), "");
  assert.equal(await card.locator("#sort").inputValue(), "score");
  assert.equal(await card.locator(".chip input:checked").count(), 0);
  assert.match(await status(card).innerText(), /Inte sökt än/);
  await context.close();
});

test("with several entries the card offers a picker and passes config_entry_id", async () => {
  const { context, card, calls } = await open(PHONE, {
    entries: [
      { entry_id: "entry1", title: "Munskänkarna", state: "loaded" },
      { entry_id: "entry2", title: "Munskänkarna (konto 2)", state: "loaded" },
      { entry_id: "entry3", title: "Avstängd", state: "not_loaded" },
    ],
    expectEntry: "entry2",
  });
  const picker = card.locator("#entry");
  await picker.waitFor();
  assert.deepEqual(await picker.locator("option").allInnerTexts(),
    ["Munskänkarna", "Munskänkarna (konto 2)"]);
  await picker.selectOption("entry2");
  await card.locator("#query").fill("Nebbiolo");
  await card.locator("#sort").selectOption("price");
  await card.locator("#search").click();
  await settled(card);
  assert.equal(calls[0].config_entry_id, "entry2");
  assert.equal(await rows(card).count(), 5);
  await context.close();
});

test("Visa fler keeps the entry the rows came from, even if the picker changed", async () => {
  const { context, card, calls } = await open(PHONE, {
    entries: [
      { entry_id: "entry1", title: "Munskänkarna", state: "loaded" },
      { entry_id: "entry2", title: "Munskänkarna (konto 2)", state: "loaded" },
    ],
    expectEntry: "entry1",
  });
  const picker = card.locator("#entry");
  await picker.waitFor();
  await picker.selectOption("entry1");
  await card.locator("#search").click();
  await settled(card);
  await picker.selectOption("entry2"); // changed, not searched
  await card.locator("#showmore").click();
  await card.locator("li.wine").nth(29).waitFor();
  assert.deepEqual(calls.map((c) => [c.config_entry_id, c.limit]), [["entry1", 10], ["entry1", 30]]);
  await context.close();
});

test("entries sharing a title are told apart in the picker", async () => {
  const { context, card } = await open(PHONE, {
    entries: [
      { entry_id: "01JAAAAAAAAAAAAAAAAAAAAAA1", title: "Munskänkarna", state: "loaded" },
      { entry_id: "01JBBBBBBBBBBBBBBBBBBBBBB2", title: "Munskänkarna", state: "loaded" },
      { entry_id: "01JCCCCCCCCCCCCCCCCCCCCCC3", title: "Hemma", state: "loaded" },
    ],
  });
  const picker = card.locator("#entry");
  await picker.waitFor();
  assert.deepEqual(await picker.locator("option").allInnerTexts(),
    ["Munskänkarna (AAAAA1)", "Munskänkarna (BBBBB2)", "Hemma"]);
  await context.close();
});

const TWO_ENTRIES = {
  ok: true,
  result: [
    { entry_id: "entry1", title: "Munskänkarna", state: "loaded" },
    { entry_id: "entry2", title: "Munskänkarna (konto 2)", state: "loaded" },
  ],
};
const LOAD_FAILED = { ok: false, error: { code: "unknown_error", message: "Lost connection" } };
const SEVERAL_ENTRIES = {
  code: "service_validation_error",
  message: "More than one Munskänkarna entry is loaded; pass config_entry_id",
};

test("a failed entry list is fetched again on reconnect", async () => {
  const { context, page, card, entryLoads } = await open(PHONE, {
    entryAnswers: [LOAD_FAILED, TWO_ENTRIES],
  });
  await page.waitForFunction(() => window.__listeners.length > 0);
  assert.equal(entryLoads.length, 1);
  assert.equal(await card.locator(".entry").isHidden(), true);
  await page.evaluate(() => {
    for (const [type, cb] of window.__listeners) if (type === "ready") cb();
  });
  await card.locator("#entry").waitFor();
  assert.equal(entryLoads.length, 2);
  assert.deepEqual(await card.locator("#entry option").allInnerTexts(),
    ["Munskänkarna", "Munskänkarna (konto 2)"]);
  await context.close();
});

test("a search that reports several entries brings the picker back", async () => {
  const { context, card, entryLoads, calls } = await open(PHONE, {
    entryAnswers: [LOAD_FAILED, TWO_ENTRIES],
    override: (_name, envelope) => (calls.length === 1 ? { error: SEVERAL_ENTRIES } : envelope),
    expectEntry: undefined,
  });
  await card.locator("#query").fill("Nebbiolo");
  await card.locator("#sort").selectOption("price");
  await card.locator("#search").click();
  await settled(card);
  assert.equal(entryLoads.length, 2, "the entry list was not fetched again");
  // The message asks the user to choose, and the picker is there to choose with.
  assert.match(await status(card).innerText(), /Välj vilken post som ska sökas/);
  assert.equal(await card.locator(".entry").isHidden(), false);
  await context.close();
});

test("if the entry list still cannot be read, the error does not point at a hidden picker",
  async () => {
    const { context, card, calls } = await open(PHONE, {
      entryAnswers: [LOAD_FAILED],
      override: () => ({ error: SEVERAL_ENTRIES }),
    });
    await card.locator("#query").fill("Nebbiolo");
    await card.locator("#sort").selectOption("price");
    await card.locator("#search").click();
    await settled(card);
    assert.equal(calls.length, 1);
    const text = await status(card).innerText();
    assert.doesNotMatch(text, /Välj vilken post/);
    assert.match(text, /config_entry_id/);
    assert.equal(await card.locator(".entry").isHidden(), true);
    await context.close();
  });

test("freshness covers every searched category, not only those with rows", async () => {
  const { context, card } = await open(PHONE);
  await card.locator("#query").fill("Zinfandel");
  await card.locator("#search").click();
  await settled(card);
  // No rows at all, yet the stale Hitlista is still reported.
  assert.match(await status(card).innerText(), /Hitlista: visar sparade resultat/);
  await card.locator("#clear").click();
  await card.locator("#fynd").check();
  await card.locator("#more summary").click();
  await chip(card, "Tillfälligt sortiment");
  await card.locator("#current_only").check();
  await card.locator("#search").click();
  await settled(card);
  // Scoped to Tillfälligt sortiment: Hitlista is outside this search.
  assert.doesNotMatch(await status(card).innerText(), /Hitlista/);
  await context.close();
});

test("scraped text is shown as text and unsafe links are dropped", async () => {
  const { context, page, card } = await open(PHONE, {
    override: (name, env) => {
      const copy = structuredClone(env);
      const w = copy.response.wines[0];
      w.name = '<img src=x onerror="window.__pwned=1">';
      w.producer = "<b>Fet</b>";
      w.url = "javascript:window.__pwned=1";
      w.review_url = null;
      return copy;
    },
  });
  await card.locator("#query").fill("Nebbiolo");
  await card.locator("#sort").selectOption("price");
  await card.locator("#search").click();
  await settled(card);
  const first = rows(card).first();
  assert.match(await first.locator(".name").innerText(), /<img src=x/);
  assert.equal(await first.locator("img").count(), 0);
  assert.equal(await first.locator(".links a").count(), 0);
  assert.equal(await page.evaluate(() => window.__pwned), undefined);
  await context.close();
});

test("a later field like a cellar block does not change rendering", async () => {
  const { context, card } = await open(PHONE, {
    override: (name, env) => {
      const copy = structuredClone(env);
      copy.response.cellar = { matched: 0 };
      for (const w of copy.response.wines) w.cellar = { status: "uncertain" };
      return copy;
    },
  });
  await card.locator("#query").fill("Nebbiolo");
  await card.locator("#sort").selectOption("price");
  await card.locator("#search").click();
  await settled(card);
  assert.equal(await rows(card).count(), 5);
  await context.close();
});

test("desktop uses the width: one row per wine in columns", async () => {
  const { context, page, card } = await open(DESKTOP);
  await chip(card, "Italien");
  await chip(card, "Spanien");
  await chip(card, "Rött");
  await card.locator("#min_score").fill("16");
  await card.locator("#max_price_sek").fill("300");
  await card.locator("#search").click();
  await settled(card);
  await shot(page, "desktop-red-italy-spain");
  const first = rows(card).first();
  const name = await first.locator(".name").boundingBox();
  const score = await first.locator(".score").boundingBox();
  const price = await first.locator(".price").boundingBox();
  // Same line, left to right.
  assert.ok(Math.abs(name.y - score.y) < 8 && Math.abs(score.y - price.y) < 8);
  assert.ok(name.x < score.x && score.x < price.x);
  assert.equal(await first.locator(".rank").isVisible(), true);
  await noHorizontalScroll(page);
  await context.close();
});

test("two browsers search independently", async () => {
  const a = await open(PHONE);
  const b = await open(PHONE);
  await a.card.locator("#query").fill("Nebbiolo");
  await a.card.locator("#sort").selectOption("price");
  await Promise.all([a.card.locator("#search").click(), b.card.locator("#search").click()]);
  await Promise.all([settled(a.card), settled(b.card)]);
  assert.match(await status(a.card).innerText(), /^5 träffar/);
  assert.match(await status(b.card).innerText(), /^Visar 10 av 37/);
  await a.context.close();
  await b.context.close();
});
