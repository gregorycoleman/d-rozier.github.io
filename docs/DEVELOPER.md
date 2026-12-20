# Developer guide

How the code is laid out, how a CSV becomes the numbers on screen, and what's stored where. For what the app does and how to run or deploy it, see the [README](README.md).

Line numbers below are as of commit `1b7a85f` and will drift. Search for the section banners (`/* ===== … ===== */`) and function names, which are stable.

## The shape of it

- **One file.** The whole app is `index.html`, with no build step, no package manager and no framework. Plain JavaScript renders HTML strings into a few container elements.
- **No server.** All data lives in the browser (IndexedDB, plus a few `localStorage` preferences).
- **Bundled libraries.** Chart.js 4.6.1 and html2canvas 1.4.1 are pasted in, minified, as their own `<script>` blocks.
- **External requests:** Google Fonts (Inter) and GoatCounter analytics, both in `<head>`.


### Import (`Imp.analyze`, line 2566)

1. `parseCSV` (Core) picks the delimiter (`,`, `;` or tab, whichever is most common outside quotes) and handles quoted fields.
2. **Special readers** for thinkorswim and VEST are tried first unless the user is mapping columns by hand.
3. **Header row**: a remembered layout (`settings.colMaps`, keyed by `Imp.sig(headers)`), otherwise the highest-scoring of the first 60 rows (`headerScore`).
4. **Column map** (`detect`): `byName` matches headers with `RULES`, checks the values with `VALID`, and prefers fill-specific columns with `PREFER`. Trades mode (`tradeOK`) is tried before fills mode (`fillOK`). `sniffFills` fills gaps from the values.
5. If required fields are missing, `needsMap` is set and the UI shows `mappingUI`.
6. **Rows** become fills. Fills mode skips non-filled statuses, and `sideOf` handles savings plans and non-trade rows. Trades mode makes two fills per row and splits commission in half.

Each fill's key `k` is `Core.hash` of account, symbol, side, quantity, price, time and order ID. In trades mode the row index stands in for the order ID, so overlapping exports with different ranges can duplicate trades. See [Other platforms → Duplicates](brokers/Other-platforms.md#duplicates).

Per-platform details are in [`docs/brokers/`](brokers/).

### Building trades (`Core.buildTrades`, line 647)

- Fills are grouped by account + symbol and sorted by time.
- **Flat to flat**: a trade opens when the position leaves zero and closes when it returns to zero. Adds are entries; partial exits are exits.
- **FIFO lots** give gross P&L: `(exit − lot price) × direction × quantity × point value`.
- A fill that **reverses** the position closes the trade and opens a new one with the remainder.
- Anything still open at the end gets `open: true`.
- `t.id = hash(account | symbol | first fill's key)`. It's stable across re-imports, so annotations stay attached.
- `t.date` is the **entry** date.

### Enriching (`Core.enrich`, line 732)

- **Commission**: the fills' imported commission, prorated by quantity, if any fill had one. Otherwise the instrument's round-turn `rt` (or `defaultRT`) × closed quantity.
- `net = gross − commission`.
- **Risk** (points): the trade's own `ann.risk`, else the instrument's `risk`, else `defaultRisk`. `r = points / risk` for closed trades.
- **Point value** (`Core.pointValue`): `settings.instruments[root].pv` if set, else `POINT_VALUES[root]`, else 1. `rootOf` strips a trailing month code and year (`ESZ6` → `ES`).

### Stats (`Core.stats`, line 745)

These count only closed trades. Win rate excludes breakeven. Max drawdown is measured on cumulative net per trade. Day stats group net by `t.date`. `edgeScore` averages six 0–100 parts: win % (60% = 100), profit factor (2.6), average win/loss (2), recovery factor (3), day win % (60%), and discipline.

## Storage

### IndexedDB

Database `trade-journal`, version 1, one object store `kv`. Keys carry a prefix:

| Key | Value |
|---|---|
| `settings` | The settings object (below) |
| `day:YYYY-MM-DD` | A day document |
| `note:<id>` | `{ title, body, updated }`, for the Notebook |
| `gal:<id>` | A gallery image: `{ folder, caption, date, created, blob }` (older or restored items may hold `img` as a data URL instead of `blob`). `folder` is `trades`, `entries`, `losstrades`, `losers` or `premarket` |
| `shot:<tradeId>` | A trade's chart screenshot, a JPEG data URL compressed by `compressImage` to about 240 KB |

`Store.init` loads everything into `Store.state` at startup. Writes update the in-memory state first, then go to IndexedDB in the background (`put`). If IndexedDB can't be opened, `Store.mode` is `memory` and nothing persists. On startup the app asks for persistent storage (`navigator.storage.persist()`).

**Day document**

```js
{
  fills: [ { k, a, s, side, q, p, t, o, c } ],   // fills whose time falls on this date
  journal: { plan, review, mood },                // Daily Journal text
  ann: { "<tradeId>": { … } }                     // annotations for trades entered on this date
}
```

**Fill**: `k` unique key, `a` account, `s` symbol, `side` `"B"`/`"S"`, `q` quantity, `p` price, `t` local time `YYYY-MM-DDTHH:MM:SS.mmm`, `o` order or fill ID, `c` commission for this fill or `null`.

**Annotation** (`ann[tradeId]`): `setup` (setup id), `rules` (ids of rules met), `followed` (`true`/`false`/`null`), `grade` (`A+`…`B-`; older data may have `rating` 1–5 stars, mapped by `LEGACY_STARS`), `mistakes` (strings), `emotion`, `risk` (points), `notes`.

**Settings** (merged over `DEFAULT_SETTINGS` by `settings()`):

```js
{
  defaultRT, defaultRisk, theme: "light" | "dark", currency, currencySym,
  instruments: { ES: { rt, risk, pv }, … },
  setups: [ { id, name, desc, rules: [ { id, text } ] } ],   // older data may have plain-string rules; rulesOf() converts them
  mistakes: [ … ], emotions: [ … ],
  colMaps: { "<header signature>": { mode: "fills" | "trades", map: { field: columnIndex } } }
}
```

### Sync (only when served by `server/server.py`)

The server adds `<meta name="journal-sync">` to the page, which turns on the `Sync` module. Every `Store` write also marks its key as waiting (`Store.setHook`), and `Sync` sends it in the background. Writes that come from the server use `Store.setItem`, which doesn't mark anything. Sync's own records share the `kv` store:

| Key | Value |
|---|---|
| `sync:meta` | `{ db, last }`: which database, and the last change number fetched |
| `sync:b:<key>` | `{ v, val }`: version and value at the last sync, used for three-way merges. Screenshots keep only a fingerprint |
| `sync:p:<key>` | Time of a change not yet sent |

Gallery entries synced from another computer have `sha` instead of `blob`, and `gallerySrc` loads them from `/api/images/<sha>`. See [the sync plan](journal-sync-plan.md) and [the server README](../server/README.md).

### localStorage

Display preferences only, all prefixed `tj.`: `tj.filters`, `tj.reportTab`, `tj.galSort`, `tj.kpiUnit`, `tj.calUnit`, `tj.timeBucket`, `tj.u.<chart>` (money or R per chart), and `tj.inst.seen` / `tj.inst.after` / `tj.inst.done` (Add to Home Screen prompts).

### Backup file

`Store.exportAll()` writes:

```js
{ app: "trading-journal", version: 2, exported, days, settings, notes, gallery, shots }
```

Gallery blobs are turned into data URLs. Restoring (the live `restoreBackup`) **merges**: fills are added by key, journal and annotation fields already in the browser win over the backup's, notes, images and screenshots are only added, and settings are merged by `mergeSettings`:

- **Setups** are matched by id. Missing ones are added with their original ids, so trade tags still point to them. If both sides have a setup, the browser's wins unless it's an unedited example from `DEFAULT_SETTINGS`. Unedited examples that aren't in the backup and aren't tagged on any trade are removed.
- **Instruments**: blank or default `rt`, `risk` and `pv` values take the backup's, and missing instruments are added. `defaultRT` and `defaultRisk` take the backup's if they're 0.
- **`mistakes` and `emotions`**: an unedited list takes the backup's; an edited one keeps its tags and gains any missing ones.
- **Theme, currency and `colMaps`** are restored only if the browser has no saved settings.

`settings` holds the saved values plus defaults. Backups made by older versions may have `settings: null`, if nothing had been changed.

## Other moving parts

- **App state** lives in the global `App` object: route, filters, sort, calendar month, the open trade, and caches.
- **Writes are debounced**: journal text and notes save 600 ms after typing stops; annotations wait 600 ms unless the change is immediate (setup, plan, grade, risk).
- **Re-render protection**: while a text area or rule input has focus, storage-change re-renders are put off until focus leaves (`App.fillsDirty`), so typing isn't interrupted.
- **Screenshots of the page** (`snapPage`) use html2canvas on `.main`, without the side menu.
- **Image pickers** use `showOpenFilePicker` with a shared id where available, so Chrome and Edge remember your screenshot folder.
- **Sample data** (`loadSample`) generates 30 weekdays of ES fills under the account `Sample account` with a fixed random seed. `removeSample` deletes exactly those.


## Cleanup opportunities

- Delete the dead copies in the override table, and `Core.importFills` with its `ALIASES`/`mapHeaders`, then merge the public-edition sections into the main code.
- Remove the `cloud` and `#cfg-ac` leftovers.
- The autocorrect dictionary has a few repeated keys (`taht`, `thier`). Harmless, but untidy.
- Add a `.gitattributes` (`* text=auto eol=lf`) so Windows checkouts stop showing every line as changed.
- Consider moving the CSS, bundled libraries and JavaScript into separate files, and adding Node tests for `Core` and `Imp`.
