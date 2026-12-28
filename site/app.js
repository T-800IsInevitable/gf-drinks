(() => {
  "use strict";
  // The release. tools/check.py holds it equal to the service worker's cache number (site/sw.js), and the pull request
  // check makes sure it goes up whenever the app's code changes, so phones notice the new code.
  const APP_VERSION = 63;
  document.documentElement.dataset.version = APP_VERSION;
  // Inside another site's page (there's no server, so no header can refuse that), the app shows nothing but a line
  // saying to open it directly: nothing here should be tapped through someone else's page.
  let framed = false;
  try { framed = window.top !== window.self; } catch (e) { framed = true; }
  if (framed) {
    document.body.textContent = "Open Twoo's Treat Temple directly, not inside another page.";
    return;
  }
  const DATA_KEY = "gf-data-v2";
  const SEL_KEY = "gf-selected";
  const FAV_KEY = "gf-favourites";
  const TIP_KEY = "gf-install-tip-dismissed";
  const SEEN_KEY = "gf-changes-seen"; // "<id>@<source>" for each "what's new" banner dismissed
  const REGION_KEY = "gf-region"; // written for releases before 51, which open at it: nothing here reads it
  const ALL = "all";
  const UK = "uk"; // the restaurant menus; any other region is a city in cities.json
  // the sections of Places: Chains (the chains' menus, region UK), UK cities and Abroad (cities.json, by "group")
  const UKC = "ukcity", INTL = "intl";
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  // An address from the data before it becomes a link: http(s), or a path of the app's own; anything with another
  // scheme (javascript:, data:) is dropped. tools/check.py refuses such an address at build time; this is the belt.
  // (control characters and spaces go first, since a browser drops them before it reads the scheme; a protocol-relative
  // address, //host, counts as another site's too)
  // (a browser reads a backslash as a slash in an address, so /\host is another site's too)
  const safeUrl = (u) => { u = String(u || "").replace(/[\u0000- ]/g, ""); const s = u.replace(/\\/g, "/"); return /^https?:\/\//i.test(s) || !/^([a-z][a-z0-9+.-]*:|\/\/)/i.test(s) ? u : ""; };
  const store = {
    get(k) { try { return localStorage.getItem(k); } catch (e) { return null; } },
    set(k, v) { try { localStorage.setItem(k, v); return true; } catch (e) { return false; /* storage unavailable or full */ } },
    remove(k) { try { localStorage.removeItem(k); } catch (e) { /* storage unavailable */ } },
  };

  // what a change that couldn't be kept says, in place of "Saved"
  const noRoom = () => (toast("Couldn't save that: this phone has no room left for the app"), false);
  // a saved list of ids or keys; a damaged one is an empty one, never an app that won't start
  const savedKeys = (k) => { try { const a = JSON.parse(store.get(k) || "[]"); return Array.isArray(a) ? a.filter((x) => typeof x === "string") : []; } catch (e) { return []; } };

  // A simple error log: the last few things that went wrong are kept on this phone (nowhere else, no outside service),
  // and Settings can copy them with the app version and menu date to send to the owner.
  const ERR_KEY = "gf-errors";
  const ERR_MAX = 20;
  const errors = (() => { try { const a = JSON.parse(store.get(ERR_KEY) || "[]"); return Array.isArray(a) ? a.filter((x) => x && x.msg).slice(-ERR_MAX) : []; } catch (e) { return []; } })();
  function logError(msg, where) {
    errors.push({ at: new Date().toISOString(), v: APP_VERSION, msg: String(msg || "Unknown error").slice(0, 300), where: String(where || "").slice(0, 120) });
    while (errors.length > ERR_MAX) errors.shift();
    store.set(ERR_KEY, JSON.stringify(errors));
    if (typeof renderErrors === "function") renderErrors();
  }
  window.addEventListener("error", (e) => {
    if (e.message) logError(e.message, (e.filename || "").split("/").pop() + (e.lineno ? ":" + e.lineno : ""));
  });
  window.addEventListener("unhandledrejection", (e) => {
    const r = e.reason;
    logError("Unhandled: " + (r && r.message ? r.message : r), r && r.stack ? String(r.stack).split("\n")[1] || "" : "");
  });

  // The menus are the big things kept on the phone: if one can't be saved (storage full), the log says so, once a visit
  let saveWarned = false;
  function saveMenus(k, v) {
    if (store.set(k, v) || saveWarned) return;
    saveWarned = true;
    logError("Couldn't save the menus on this phone", "storage");
  }

  // state
  let data = null;               // { built, restaurants: [ full restaurant objects ] }, after safeMenu
  let raw = null;                // the same menus as published: what's saved and compared by fingerprint
  let page = "home";             // "home" | "places" | "map" | "saved" | "settings" | "menu" (selected) | "city" (region)
  let placesSec = UK;            // the section showing on Places: UK (the chains), UKC or INTL
  let selected = ALL;            // restaurant id or ALL; ALL on every page but a restaurant's
  // what the Filter sheet leaves of a menu: everything, favourites, one section of a restaurant, or (on All) one area
  let filter = { kind: "all" };  // { kind: "all" | "fav" | "section" | "restaurant" | "area", value }
  const sameFilter = (a, b) => a.kind === b.kind && (a.value || "") === (b.value || "");
  let favs = new Set(savedKeys(FAV_KEY));
  // The service worker keeps a copy of the favourites (IndexedDB, which it can read; localStorage it can't), so a
  // notification about a new guide can say when a favourite now contains gluten.
  function mirrorFavs() {
    try {
      const open = indexedDB.open("gf", 1);
      open.onupgradeneeded = () => open.result.createObjectStore("kv");
      open.onsuccess = () => { try { open.result.transaction("kv", "readwrite").objectStore("kv").put([...favs], "favs"); } catch (e) { /* not kept */ } };
    } catch (e) { /* no IndexedDB here */ }
  }
  function saveFavs() { const ok = store.set(FAV_KEY, JSON.stringify([...favs])); if (ok) mirrorFavs(); return ok; }
  // a change to the favourites that can't be kept is undone, so no star says it was
  function changeFavs(edit) {
    const was = [...favs];
    edit();
    if (saveFavs()) return true;
    favs = new Set(was);
    return noRoom();
  }
  mirrorFavs();
  const firstVisit = !store.get(DATA_KEY); // a new user has nothing to compare, so no "what changed" banners
  let region = UK;               // the city on a city's page, UK on every other
  // The cities and the card's phrases as last fetched are kept on the phone, as the menus are, so a cold start shows
  // them at once. Neither has a prototype: a link's word (#constructor) is looked up in them as a city's id.
  const CITIES_KEY = "gf-cities", PHRASES_KEY = "gf-phrases";
  const bare = (o) => Object.assign(Object.create(null), o);
  const savedList = (k) => { try { const o = JSON.parse(store.get(k) || "{}"); return bare(o && typeof o === "object" && !Array.isArray(o) ? o : {}); } catch (e) { return bare({}); } };
  const rowOpen = () => !!document.querySelector("#cityList details[open]"); // a place being read: the list isn't redrawn under it
  let cities = savedList(CITIES_KEY); // { <id>: { name, language, checked, list, tips, sections, places } }
  for (const id of Object.keys(cities)) if (!self.gfTrips.isCity(cities[id])) delete cities[id]; // damaged
  let cityFilter = "all";        // "all" | "open" | "fav" | section name
  let nearSort = false;          // city places sorted by distance from here
  let here = null;               // { lat, lon } from the phone, once asked
  let crave = "";                // What can I have?: the craving on its page (#can/hot), "" before one is chosen
  const kept = bare({}); // kept cities the live list no longer has (trip packs): they open from their pack and are in no list, map or Near me
  const city = () => cities[region] || kept[region];
  let offlineNow = false;        // showing the copy saved on the phone because there's no signal
  // When the app last reached the menus, shown in Settings beside "Check for new menus" and, offline, on the header line
  const CHECKED_KEY = "gf-last-checked";
  const offlineTag = () => {
    if (!offlineNow) return "";
    const iso = store.get(CHECKED_KEY), d = iso ? new Date(iso) : null;
    if (!d || isNaN(d)) return " · Offline: saved copy";
    return " · Offline, checked " + (d.toDateString() === new Date().toDateString() ? "today" : d.toLocaleDateString("en-GB", { day: "numeric", month: "short" }));
  };
  const PICK_KEY = "gf-pick";
  const THEME_KEY = "gf-theme";
  // Status buttons start unselected (show everything); selecting some narrows the list to those
  const chosen = savedList(PICK_KEY);
  let pick = { straight: chosen.straight === true, change: chosen.change === true, gluten: chosen.gluten === true };
  if (!("straight" in chosen)) { // carry over a choice saved by the older hide-by-tapping buttons ("gf-show")
    const old = Object.assign({ straight: true, change: true, gluten: true }, savedList("gf-show"));
    const all = old.straight && old.change && old.gluten;
    pick = { straight: !all && !!old.straight, change: !all && !!old.change, gluten: !all && !!old.gluten };
  }
  const picking = () => pick.straight || pick.change || pick.gluten;
  // The filters belong to a menu page, and a search looks through everything: a match to avoid is never filtered away
  const searching = () => !!$("q").value.trim();
  const narrowing = () => page === "menu" && !searching();
  const visible = (k) => !narrowing() || !picking() || pick[k];
  // "straight" = no gluten listed as served: asis/any/except (fine as served, or with any milk but the ones named); change = swap/modify;
  // "info" = an ingredient listed on its own (not something to order), which none of the status buttons count
  // the ways of ordering this app knows; an item with any other (a newer menu on an older app) counts with the Avoid list
  const ORDERS = ["asis", "any", "except", "swap", "modify"];
  const kindOf = (i) => (!i.order || !ORDERS.includes(i.order) ? "gluten" : i.role === "ingredient" ? "info" : (i.order === "swap" || i.order === "modify") ? "change" : "straight");
  // a listed item whose order this app doesn't know goes to the Avoid list as "Check in store", once, as a menu comes in,
  // so the list, the order builder, staff cards, usual orders and the counts all agree. Shaped like a hand-kept doubt row.
  function safeMenu(r) {
    const odd = (r.items || []).filter((i) => !ORDERS.includes(i.order));
    if (!odd.length) return r;
    const ingredients = odd.filter((i) => i.role === "ingredient").length;
    const stats = { ...(r.stats || {}), items: ((r.stats || {}).items || 0) - (odd.length - ingredients), avoid: ((r.stats || {}).avoid || 0) + odd.length };
    if (ingredients) stats.ingredients = ((r.stats || {}).ingredients || 0) - ingredients;
    const asAvoid = ({ order, ok, not, standard, standardFrom, note, decided, info, role, ...i }) =>
      ({ ...i, gluten: [], tag: "Check in store", reason: "Note from this app: it doesn't know how this menu says to order it, so check in store." });
    // the build's What changed was worked out from the menu as published: nothing may still call a moved item fine or new
    const moved = new Set(odd.map((i) => i.section + "|" + i.name));
    const keep = (list) => (list || []).filter((c) => !moved.has(c.section + "|" + c.name));
    // a moved new item is a new Avoid item, and a moved one that was listed before is now on the Avoid list (splitCheck
    // then lists it as now to check in store, not as now containing gluten)
    const added = keep(r.changes && r.changes.added);
    const changes = r.changes && { ...r.changes, nowOk: keep(r.changes.nowOk), changed: keep(r.changes.changed), added,
      nowAvoid: (r.changes.nowAvoid || []).concat((r.changes.changed || []).filter((c) => moved.has(c.section + "|" + c.name))
        .map((c) => ({ name: c.name, section: c.section, gluten: [] }))),
      newAvoid: (r.changes.newAvoid || 0) + (r.changes.added || []).length - added.length };
    return { ...r, stats, ...(changes ? { changes } : {}), items: r.items.filter((i) => ORDERS.includes(i.order)), avoid: (r.avoid || []).concat(odd.map(asAvoid)) };
  }
  // the menus as the app shows them; the published copy (raw) is what's saved, so a later release that knows the order
  // starts again from the real menu rather than from this app's move
  const shown = (menus) => menus && { ...menus, restaurants: menus.restaurants.map(safeMenu).map((r) => r.changes ? { ...r, changes: splitCheck(r, r.changes) } : r) };
  // an item now on the Avoid list as the app's own doubt ("Check in store", no gluten named) is "now to check in store"
  // in What changed, as the Avoid list says, not "now contains gluten". Both lists go through this, so they agree.
  function splitCheck(r, c) {
    if (!c) return c;
    const doubt = new Set((r.avoid || []).filter((a) => a.tag === "Check in store" && !(a.gluten && a.gluten.length)).map((a) => a.section + "|" + a.name));
    const isDoubt = (x) => doubt.has(x.section + "|" + x.name);
    return { ...c, nowAvoid: (c.nowAvoid || []).filter((x) => !isDoubt(x)), nowCheck: (c.nowCheck || []).concat((c.nowAvoid || []).filter(isDoubt)) };
  }

  // ---------- helpers ----------
  const byId = (id) => data && data.restaurants.find((r) => r.id === id);
  const { norm, itemKey: favKey, canOrder, optName, choices, keepItem, checkItems } = self.gfOrder; // site/order.js
  const { CRAVINGS, OTHER, groups: canGroups, unmapped: canUnmapped } = self.gfCan; // site/can.js
  const { CARE, BACK } = self.gfDiary; // site/diary.js: the visit diary's pure part
  // the phone's own date, not UTC's: in summer the UK is an hour ahead
  const today = (d = new Date()) => d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-" + String(d.getDate()).padStart(2, "0");
  const isStale = (r) => !!(r.guide && r.guide.validUntil && r.guide.validUntil < today());
  // Only a guide that names its season says when it ends. Any other date (validUntil) is when the app was due to look at
  // the guide again, so it's never given as the guide's own
  const endText = (r) => ((r.guides || [r.guide]).every((g) => g.runs) ? "covered up to " : "was due a check by ") + fmtDate(r.guide.validUntil);
  function shortSection(s) {
    const map = {
      "Iced Teas & Starbucks Refresha® Drink": "Iced Teas & Refreshas",
      "Frappuccino® Blended Beverage": "Frappuccino",
      "Syrups, Drizzles & Cream Cold Foams": "Syrups & toppings",
      "Protein Beverages": "Protein",
      "Pret's Hot": "Hot food",
    };
    return map[s] || s.replace(/®/g, "");
  }
  function fmtDate(iso) {
    if (!iso) return "";
    const d = new Date(iso.length === 10 ? iso + "T12:00:00Z" : iso);
    return isNaN(d) ? iso : d.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
  }
  // month and year only ("Mar 2024"), so a date under Places never breaks across two lines
  function fmtMonth(iso) {
    if (!iso) return "";
    const d = new Date(iso.length === 10 ? iso + "T12:00:00Z" : iso);
    return isNaN(d) ? iso : d.toLocaleDateString("en-GB", { month: "short", year: "numeric" });
  }
  const shortRuns = (s) => (s || "").replace(/\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*/g, "$1");
  const possessive = (name) => name + (/s$/.test(name) ? "'" : "'s");
  // a plain name for a guide, for the footer, Warnings and pop-ups. The raw file name (r.source) is kept
  // in Settings, "Menus in this app", for the record.
  function plainGuideName(r) {
    const g = r.guide || {};
    const gs = r.guides && r.guides.length > 1 ? r.guides : [g]; // Starbucks: a drinks guide and a food guide
    const titles = gs.map((x) => x.title).filter((t) => t && t !== "Allergen guide").map((t) => t.toLowerCase());
    if (titles.length === gs.length) {
      return possessive(r.name) + " " + (titles.length > 1 ? titles.slice(0, -1).join(", ") + " and " + titles[titles.length - 1] + " guides" : titles[0] + " guide");
    }
    return possessive(r.name) + " allergen guide" + (g.version ? " (" + fmtDate(g.version) + ")" : "");
  }
  function listOr(arr, word = "or") {
    return arr.length < 2 ? arr.join("") : arr.slice(0, -1).join(", ") + " " + word + " " + arr[arr.length - 1];
  }
  const cap = (s) => s.charAt(0).toUpperCase() + s.slice(1).toLowerCase();
  function guideLine(r) {
    const g = r.guide || {};
    const season = (g.title || "").replace(/\s*Beverages$/, "");
    const named = season && season !== "Allergen guide";
    return [named ? season + " menu" : "", shortRuns(g.runs) || (g.version && !named ? "Guide " + fmtMonth(g.version) : "")]
      .filter(Boolean).join(" · ");
  }
  function tagFor(r, i) {
    const label = r.optionLabel || "option";
    if (i.role === "ingredient") return ["t-info", "Ingredient"];
    switch (i.order) {
      case "asis": return ["t-asis", "No gluten listed"];
      case "any": return ["t-any", i.ok && i.ok.length <= 2 ? "Only " + listOr(i.ok) + " " + label : "Any " + label]; // as orderLine: the guide lists no others
      case "swap": return ["t-swap", "Swap " + label];
      case "modify": return ["t-swap t-ask", "Ask"];
      case "except": return ["t-any", "Any " + label + " except " + (i.not || []).join(", ")];
      default: return ["t-bad", "Check in store"];
    }
  }
  // What goes beside the tag of every dish listed: the guide speaks for the ingredients, and nobody has checked the kitchen
  // for this app. A chain that says Coeliac UK accredits it may well have had its kitchens checked, so there it says who hasn't.
  const kitchenNote = (r, who = "this app") => "Kitchen not checked" + (accreditation(r).length ? " by " + who : ""); // "us" where it has to fit beside a tag
  const tagLine = (r, i) => { const [cls, label] = tagFor(r, i); return '<span class="tag-line"><span class="tag ' + cls + '">' + esc(label) + "</span>" +
    (i.role === "ingredient" ? "" : '<span class="kitchen">' + kitchenNote(r, "us") + "</span>") + "</span>"; };
  // an Avoid row's tag and sentence; a row with a reason but no gluten list (check.py allows one) still reads
  const avoidTag = (a) => a.tag || (a.gluten || []).map(cap).join(" & ") || "Avoid";
  const avoidWhy = (a) => a.reason || ((a.gluten || []).length ? "Every version contains " + a.gluten.join(" and ").toLowerCase() + "." : "The guide lists gluten.");
  const pageText = (p) => (!p || !p.length ? "" : (p.length > 1 ? "Guide pages " : "Guide page ") + p.join(", "));
  // a restaurant's own mark (restaurants/<id>/logo.png, the icon its site publishes) or, without one, a lettered badge
  const logoHtml = (name, src, cls) => '<span class="logo-wrap' + (safeUrl(src) ? "" : " none") + (cls ? " " + cls : "") + '" aria-hidden="true">' +
    (safeUrl(src) ? '<img class="logo" src="' + esc(safeUrl(src)) + '" alt="">' : "") +
    '<span class="mono">' + esc(String(name || "?").replace(/^(the|a)\s+/i, "").charAt(0).toUpperCase()) + "</span></span>";
  // a mark that doesn't load (offline before it was ever seen) leaves the lettered badge showing
  document.addEventListener("error", (e) => { const w = e.target && e.target.closest && e.target.closest(".logo-wrap"); if (w) w.classList.add("broken"); }, true);

  // ---------- what changed: the guide's own list (r.changes, built by tools/changes.py) and since you last looked ----------
  // The phone keeps each restaurant's menu as it was when you last dismissed its "new guide" note (or first had it), and
  // compares the newest menu with that (site/compare.js, the same comparison as tools/changes.py). So if a chain brings
  // out two guides between your visits, what changed in the first isn't lost under the second.
  const LOOKED_KEY = "gf-looked";
  const looked = savedList(LOOKED_KEY);
  // a damaged copy is as good as none: the menu as it is now takes its place
  for (const id of Object.keys(looked)) {
    const { items, avoid } = looked[id] || {};
    if (![items, avoid].every((l) => Array.isArray(l) && l.every((x) => x && typeof x.name === "string"))) delete looked[id];
  }
  const keepOnly = (o, keys) => { const out = {}; keys.forEach((k) => { if (o[k] !== undefined) out[k] = o[k]; }); return out; };
  const snapshot = (r) => ({ source: r.source, guide: keepOnly(r.guide || {}, ["title", "version"]),
    items: r.items.map((i) => keepOnly(i, ["name", "section", "order", "ok", "not", "note"])),
    avoid: r.avoid.map((a) => keepOnly(a, ["name", "section", "gluten"])) });
  // remember these restaurants as you see them now; onlyNew: only those the phone has no copy of yet
  function setLooked(rs, onlyNew) {
    let any = false;
    for (const r of rs) if (!onlyNew || !looked[r.id]) { looked[r.id] = snapshot(r); any = true; }
    if (any) saveMenus(LOOKED_KEY, JSON.stringify(looked));
  }
  const sinceCache = new WeakMap();
  function sinceLooked(r) {
    const base = looked[r.id];
    if (!base || typeof self.gfCompare !== "function") return null; // the same guide read again: only what's now to avoid
    const hit = sinceCache.get(r);
    if (hit && hit.base === base) return hit.c;
    const c = splitCheck(r, self.gfCompare(base, r));
    sinceCache.set(r, { base, c });
    return c;
  }
  const KINDS = ["nowAvoid", "nowCheck", "nowOk", "changed", "added", "removed"];
  const namesIn = (c, k) => (c[k] || []).map((x) => x.section + "|" + x.name).sort().join("\n");
  // the two lists start from the same guide and say the same: show one. Otherwise both show, so nothing is hidden.
  const agree = (a, b) => !!(a && b && a.sinceSource === b.sinceSource && KINDS.every((k) => namesIn(a, k) === namesIn(b, k)));
  const chgCache = new WeakMap();
  function changeOf(r, i) {
    const mine = sinceLooked(r);
    if (!r.changes && !mine) return null;
    let m = chgCache.get(r);
    if (!m || m.mine !== mine) {
      const map = new Map();
      // since you last looked first; the guide's own list fills in the rest (an item can only be marked once)
      for (const [c, own] of [[mine, true], [r.changes, false]]) {
        if (!c) continue;
        for (const kind of ["added", "changed", "nowOk", "nowAvoid", "nowCheck"]) {
          (c[kind] || []).forEach((x) => { const k = x.section + "|" + x.name; if (!map.has(k)) map.set(k, { kind, ...x, since: c.since, reread: c.reread, own }); });
        }
      }
      m = { mine, map };
      chgCache.set(r, m);
    }
    return m.map.get(i.section + "|" + i.name) || null;
  }
  const howText = (r, h) => tagFor(r, h)[1] + (h.order === "modify" ? ": " + h.note : "");
  const CHG_LABEL = { added: "New", changed: "Order changed", nowOk: "No longer to avoid", nowAvoid: "Now contains gluten", nowCheck: "Now to check in store" };
  function changeNote(r, c) {
    const since = "the " + esc(c.since) + " guide" + (c.own ? " you last looked at" : "");
    if (c.reread) return "<div class=\"chg-note bad\"><b>" + CHG_LABEL[c.kind] + ".</b> It was on the list until this app's reading of the guide was corrected.</div>";
    if (c.kind === "added") return "<div class=\"chg-note\"><b>New</b> since " + since + ".</div>";
    if (c.kind === "nowOk") return "<div class=\"chg-note\"><b>No longer to avoid.</b> It was on the Avoid list in " + since + ".</div>";
    if (c.kind === "nowAvoid") return "<div class=\"chg-note bad\"><b>Now contains gluten.</b> It had no gluten listed in " + since + ".</div>";
    if (c.kind === "nowCheck") return "<div class=\"chg-note bad\"><b>Now to check in store.</b> It had no gluten listed in " + since + ".</div>";
    return "<div class=\"chg-note\"><b>Ordered differently since " + since + ":</b> it was " + esc(howText(r, c.was)) + ".</div>";
  }
  const chev = '<svg class="chev" viewBox="0 0 24 24" aria-hidden="true"><path d="m9 5 7 7-7 7" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/></svg>';
  // rows that aren't things to order as they are (restaurant.json "roles"): no staff card, and they say why
  const ROLE_NOTE = {
    part: "Part of other dishes, listed on its own in the guide. It isn't something to order as it is, so there's no staff card for it on its own: add it to an order for one card with everything on it.",
    ingredient: "An ingredient, listed on its own in the guide. It isn't something to order as it is, so there's no staff card for it.",
  };

  // ---------- personal notes on items and places: kept on this phone, and carried in the favourites link ----------
  const NOTES_KEY = "gf-notes"; // { <favourite key>: text }
  const NOTE_MAX = 300;
  const notes = (() => { try { const o = JSON.parse(store.get(NOTES_KEY) || "{}"); return o && typeof o === "object" && !Array.isArray(o) ? o : {}; } catch (e) { return {}; } })();
  const noteOf = (k) => (typeof notes[k] === "string" ? notes[k] : "");
  function setNote(k, text) { // false: it couldn't be kept, so the note is as it was
    const was = notes[k];
    text = String(text || "").slice(0, NOTE_MAX);
    if (text.trim()) notes[k] = text; else delete notes[k];
    if (store.set(NOTES_KEY, JSON.stringify(notes))) return true;
    if (was === undefined) delete notes[k]; else notes[k] = was;
    return false;
  }
  const noteMark = (k) => (noteOf(k) ? '<span class="note-mark">✎<span class="vh"> has a note</span></span>' : "");
  const noteBox = (k) => '<label class="note-box">Your note<textarea data-note="' + esc(k) + '" rows="1" maxlength="' + NOTE_MAX +
    '" placeholder="e.g. ask for a clean jug">' + esc(noteOf(k)) + "</textarea></label>";
  // typing saves after a short pause (one timer per note, so a second box doesn't lose the first), and the row's mark follows
  const noteTimers = {};
  document.addEventListener("input", (e) => {
    const t = e.target.closest && e.target.closest("textarea[data-note]");
    if (!t) return;
    clearTimeout(noteTimers[t.dataset.note]);
    noteTimers[t.dataset.note] = setTimeout(() => {
      if (!setNote(t.dataset.note, t.value)) { noRoom(); return; } // the words stay in the box
      const nm = t.closest(".row") && t.closest(".row").querySelector(".nm");
      if (!nm) return;
      const m = nm.querySelector(".note-mark");
      if (noteOf(t.dataset.note) && !m) nm.insertAdjacentHTML("afterbegin", noteMark(t.dataset.note));
      if (!noteOf(t.dataset.note) && m) m.remove();
    }, 300);
  });

  // "Guide page 7" opens the guide itself at that page (the guides are published with the app; whether the phone's
  // PDF viewer jumps to the page is up to it). Starbucks has two guides, so a row says which one its pages are in.
  const guideFile = (r, i) => { const files = r.guideFiles || {}; const src = r.guides && i.src != null ? (r.guides[i.src] || {}).source : r.source; return safeUrl(files[src]); };
  function guideLinkHtml(r, i) {
    const text = pageText(i.pages), file = guideFile(r, i);
    if (!text) return "<span></span>";
    if (!file) return "<span>" + esc(text) + "</span>";
    return '<a class="guide-link" href="' + esc(file + "#page=" + i.pages[0]) + '" target="_blank" rel="noopener">' + esc(text) + '<span class="vh">, opens the guide</span> &rsaquo;</a>';
  }

  // How the app decided an item where the guide wasn't plain (the readers' notes, in plain English)
  const decidedNote = (i) => '<div class="decided"><b>How the app decided:</b> ' + esc(i.decided) + "</div>";
  // the guide page, "Share this item" (a link that opens straight to it) and "Something wrong?" (a ready message to send),
  // on one line under the buttons, so Show staff and its neighbours have the full width
  const moreLinks = (r, i) => '<div class="detail-more">' + guideLinkHtml(r, i) + '<button type="button" class="link-btn" data-share-item="' + esc(itemRef(r, i)) +
    '">Share this item</button><button type="button" class="link-btn" data-wrong="' + esc(itemRef(r, i)) + '">Something wrong?</button></div>';
  function detailFor(r, i) {
    const out = [];
    const c = changeOf(r, i);
    if (c) out.push(changeNote(r, c));
    if (i.role) out.push("<div>" + ROLE_NOTE[i.role] + "</div>");
    if (i.original) {
      out.push('<div>On the menu as <b lang="' + esc(r.language || "") + '">' + esc(i.original) + "</b>" +
        (i.sectionOriginal ? ' under <span lang="' + esc(r.language || "") + '">' + esc(i.sectionOriginal) + "</span>" : "") + "</div>");
    }
    if (i.info) out.push("<div>" + esc(i.info) + "</div>");
    if (i.decided) out.push(decidedNote(i));
    if (i.order === "asis") out.push("<div>The guide lists no gluten for this" + (i.role ? "." : " as it comes, so there's no change to ask for.") + "</div>");
    if (i.order === "modify") out.push("<div><b>Ask for:</b> " + esc(i.note) + "</div>");
    if (i.order === "swap") {
      const std = i.standard || "";
      out.push(i.standardFrom === "guide"
        ? "<div><b>Comes with " + esc(std) + " as standard.</b> Ask for " + esc(listOr(i.ok)) + ".</div>"
        : "<div><b>Usually made with " + esc(std) + "</b> (going by its name). Ask for " + esc(listOr(i.ok)) + ".</div>");
    }
    const about = (i.asks || []).filter((a) => ASKS[a]).map((a) => ASKS[a].about);
    if (about.length) out.push("<div>Ask about " + esc(about.join(" and ")) + ". The question is on the staff card.</div>");
    if (i.ok) {
      out.push('<div class="milks">' + i.ok.map((m) => '<span class="milk">' + esc(m) + "</span>").join("") +
        (i.not || []).map((m) => '<span class="milk no"><span class="vh">not </span>' + esc(m) + "</span>").join("") + "</div>");
    }
    const k = favKey(r, i);
    const on = favs.has(k);
    const inOrder = canOrder(i) && (orders[r.id] || []).includes(k);
    out.push(noteBox(k));
    // Show staff is the one that matters at a counter, so it's the filled button and the row has the full width
    out.push('<div class="detail-foot"><span class="foot-btns">' +
      (canOrder(i) ? '<button type="button" class="order-btn" data-order="' + esc(k) + '" aria-pressed="' + inOrder + '">' + (inOrder ? "✓ In order" : "Add to order") + "</button>" : "") +
      (i.role ? "" : '<button type="button" class="staff-btn" data-staff="' + esc(k) + '">Show staff</button>') + '<button type="button" class="fav-btn" data-fav="' + esc(k) +
      '" aria-pressed="' + on + '">' + (on ? "★ Saved" : "☆ Save") + "</button></span></div>");
    out.push(moreLinks(r, i));
    return out.join("");
  }

  function rowHtml(r, i, showRestaurant) {
    const star = favs.has(favKey(r, i)) ? '<span class="star"><span aria-hidden="true">★</span><span class="vh">Favourite, </span></span>' : "";
    const subs = [];
    const c = changeOf(r, i);
    if (c) subs.push('<span class="chg">' + CHG_LABEL[c.kind] + "</span>");
    if (i.order === "modify") subs.push(esc(i.note));
    if (i.original) subs.push('<span lang="' + esc(r.language || "") + '">' + esc(i.original) + "</span>");
    if (showRestaurant) subs.push(esc(r.name));
    const sub = subs.length ? "<small>" + subs.join(" · ") + "</small>" : "";
    // the tag sits under the name, so even "Any milk except oat, almond, coconut" has the full width
    return '<details class="row" data-slug="' + esc(itemSlug(r, i)) + '"><summary><span class="nm">' + star + noteMark(favKey(r, i)) + esc(i.name) + (i.role === "part" ? ' <small class="part">Part of a dish</small>' : "") + sub + tagLine(r, i) + "</span>" + chev + '</summary><div class="detail">' + detailFor(r, i) + "</div></details>";
  }

  // Search: every word must match (in English or the original language). Words like "gluten free" / "gf" are
  // ignored because everything listed is already sorted by gluten, and so are articles ("a latte" means lattes);
  // plurals match singulars ("toasties" -> "toastie").
  const STOP = new Set(["gluten", "free", "gf", "glutenfree", "gluten-free", "no", "without", "and", "with", "a", "an", "the"]);
  const stem = (w) => w.replace(/ies$/, "ie").replace(/(ches|shes|xes)$/, (m) => m.slice(0, -2)).replace(/([^s])s$/, "$1");
  function terms(q) { return norm(q).split(/[^a-z0-9ßäöü]+/).filter((w) => w && !STOP.has(w)).map(stem); }
  // everyday words for the same thing as a menu word, so "chips" finds "fries" (one-way: not the reverse)
  const ALIAS = { chip: ["frie"] };
  // each row's searchable words, worked out once: the search runs over every row on every keystroke
  // notes ("info") aren't searched: "wheat" shouldn't find dishes whose note merely mentions wheat
  const wordsCache = new WeakMap();
  function wordsOf(i) {
    let words = wordsCache.get(i);
    if (!words) {
      words = norm([i.name, i.sub, i.note, i.original, i.section, ...(i.ok || [])].filter(Boolean).join(" ")).split(/[^a-z0-9ßäöü]+/).map(stem);
      wordsCache.set(i, words);
    }
    return words;
  }
  const matches = (i, q) => {
    const ts = typeof q === "string" ? terms(q) : q;
    if (!ts.length) return true;
    const words = wordsOf(i); // match at the start of words, so "latte" doesn't find "platter"
    return ts.every((t) => words.some((w) => w.startsWith(t) || (ALIAS[t] || []).some((a) => w.startsWith(a))));
  };
  // A stable link to one item: #<restaurant>/<slug>. A name used more than once also gets its section (and version).
  const slugOf = (s) => norm(s).replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
  const slugCache = new WeakMap();
  function itemSlug(r, i) {
    let m = slugCache.get(r);
    if (!m) {
      m = new Map();
      const byName = {};
      r.items.concat(r.avoid).forEach((x) => { (byName[slugOf(x.name)] = byName[slugOf(x.name)] || []).push(x); });
      for (const [base, group] of Object.entries(byName)) {
        group.forEach((x) => {
          let sl = base;
          if (group.length > 1) {
            sl += "--" + slugOf(x.section);
            if (group.filter((y) => y.section === x.section).length > 1) {
              if (x.sub) sl += "-" + slugOf(x.sub);
              const twins = group.filter((y) => y.section === x.section && (y.sub || "") === (x.sub || ""));
              if (twins.length > 1) sl += "-" + (twins.indexOf(x) + 1);
            }
          }
          m.set(x, sl);
        });
      }
      slugCache.set(r, m);
    }
    return m.get(i);
  }
  const itemRef = (r, i) => r.id + "/" + itemSlug(r, i);
  function itemByRef(ref) {
    const [rid, sl] = ref.split("/");
    const r = byId(rid);
    return { r, i: r && r.items.concat(r.avoid).find((x) => itemSlug(r, x) === sl) };
  }
  const appUrl = () => location.origin + location.pathname.replace(/index\.html$/, "");
  const itemUrl = (r, i) => appUrl() + "#" + itemRef(r, i);
  const areas = () => [...new Set(data.restaurants.map((r) => r.area).filter(Boolean))];
  const scope = () => (selected === ALL ? data.restaurants : [byId(selected)].filter(Boolean));
  // Food or drinks: the control under the search box. "all" until chosen, remembered on this phone; menus saved by an older release carry no course, and a restaurant with only one of the two
  // (Five Guys) shows everything
  const COURSE_KEY = "gf-course";
  let course = ["food", "drink"].includes(store.get(COURSE_KEY)) ? store.get(COURSE_KEY) : "all"; // anything else shows all
  // the choice only applies where it narrows something: some listed items purely food and some purely drinks (a menu
  // whose rows all show under both, such as a new restaurant not yet sorted, or an older saved copy, offers no choice)
  // things to order of that kind, counted as build.py counts them: an add-on or part of a dish doesn't count
  const hasOnly = (rs, k) => rs.some((r) => r.items.some((i) => i.course === k && !i.role && !i.addon));
  const effCourse = () => (course === "all" || !narrowing() || !data || !hasOnly(scope(), "food") || !hasOnly(scope(), "drink") ? "all" : course);
  // a row with no course (a menu saved by an older release) shows whichever half is chosen: it's never hidden
  const inCourse = (i) => effCourse() === "all" || !i.course || i.course === "both" || i.course === effCourse();
  const courseNote = () => (effCourse() === "all" ? "" : effCourse() === "food" ? " (food only)" : " (drinks only)");
  // the count on a restaurant's row under Places: food and drinks apart, from menus that say which is which
  const countText = (r) => (r.stats.food == null ? r.stats.items + " items"
    : [r.stats.food ? "Food " + r.stats.food : "", r.stats.drinks ? "Drinks " + r.stats.drinks : ""].filter(Boolean).join(" · ") || r.stats.items + " items");

  // ---------- rendering ----------
  const INFO = '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 11v6M12 7.4v.4"/></svg>';
  // The Avoid list opens by itself while searching (or when its status button is chosen). A tap on its heading wins
  // over that until the next search, status button or restaurant.
  let avoidUser = null;
  $("avoidWrap").querySelector("summary").addEventListener("click", (e) => {
    e.preventDefault();
    avoidUser = !$("avoidWrap").open;
    $("avoidWrap").open = avoidUser;
  });
  // Replace a row of buttons without losing the one being used (VoiceOver and the keyboard stay where they were)
  function redraw(el, html) {
    const n = [...el.children].indexOf(document.activeElement);
    el.innerHTML = html;
    if (n >= 0 && el.children[n]) el.children[n].focus({ preventScroll: true });
  }
  // Which parts of the page show, and the header: one heading, a line under it, and the controls this page has
  const TITLES = { home: "Treat Temple", places: "Places", map: "Map", saved: "Saved", settings: "Settings", can: "What can I have?", compare: "Compare chains" };
  const TABS = ["home", "places", "map", "saved"];
  const plural = (n, one, many) => n + " " + (n === 1 ? one : many || one + "s");
  function renderHeader() {
    const r = page === "menu" ? byId(selected) : null, c = city();
    const title = r ? r.name : c ? c.name : page === "menu" ? "All restaurants" : TITLES[page] || TITLES.home;
    $("pickName").textContent = title;
    document.title = page === "home" ? "Twoo's Treat Temple" : title + " · Twoo's Treat Temple";
    $("pageLogo").hidden = !r;
    $("pageLogo").innerHTML = r ? logoHtml(r.name, r.logo) : "";
    const notYet = loadFailed ? "Couldn't load menus" : "Loading…";
    $("guideLine").textContent = page === "home" ? new Date().toLocaleDateString("en-GB", { weekday: "long", day: "numeric", month: "long" }) + offlineTag()
      : page === "places" ? (data ? [plural(data.restaurants.length, "chain"), Object.keys(cities).length ? plural(Object.keys(cities).length, "city", "cities") : ""].filter(Boolean).join(" · ") + offlineTag() : notYet)
      : page === "can" ? (data ? "Dishes with no gluten listed, across the chains" + offlineTag() : notYet)
      : page === "compare" ? (data ? "What each chain's own guide says" + offlineTag() : notYet)
      : page === "saved" ? (usuals.length ? plural(usuals.length, "usual order") + " · " : "") + plural(favs.size, "favourite") + " · " + plural(Object.keys(notes).length, "note") + offlineTag()
      : r ? (guideLine(r) || r.covers) + offlineTag()
      : page === "menu" ? (data ? plural(data.restaurants.length, "restaurant") + offlineTag() : notYet)
      : c ? cityLine(c) : page === "city" ? notYet : "";
    $("guideLine").hidden = !$("guideLine").textContent;
    $("backBtn").hidden = TABS.includes(page);
    $("infoBtn").hidden = page !== "home";
    $("searchBox").hidden = ["map", "saved", "settings", "can", "compare"].includes(page);
    $("q").placeholder = r || c ? "Search " + title : page === "places" ? "Search places" : page === "menu" ? "Search all restaurants" : "Search menus and places";
    $("region").hidden = page !== "places" || !Object.keys(cities).length;
    $("filterBtn").hidden = page !== "menu";
    if (page !== "menu") $("course").hidden = true; // shown by renderFilters
    $("tools").hidden = $("region").hidden && $("filterBtn").hidden;
    if (page !== "city") $("chips").hidden = true; // a city's own filters (renderCity)
    const tab = TABS.includes(page) ? page : page === "settings" || page === "can" ? "home" : "places";
    document.querySelectorAll("#tabs a").forEach((a) => { if (a.dataset.tab === tab) a.setAttribute("aria-current", page === tab ? "page" : "true"); else a.removeAttribute("aria-current"); });
  }
  function renderViews() {
    const menus = ["home", "menu", "saved"].includes(page);
    document.body.dataset.page = page;
    document.body.classList.toggle("no-alerts", !menus || !data);
    $("homeView").hidden = page !== "home";
    $("placesView").hidden = page !== "places";
    // the menus' rows: a menu page, Saved (the favourites) and Home's search results
    $("ukView").hidden = !data || !(page === "menu" || page === "saved" || (page === "home" && searching()));
    $("savedView").hidden = page !== "saved";
    $("canView").hidden = page !== "can" || !data;
    $("compareView").hidden = page !== "compare" || !data;
    $("cityView").hidden = page !== "city" || (loadFailed && !city());
    $("mapPage").hidden = page !== "map";
    $("info").hidden = page !== "settings";
    $("menuFoot").hidden = !menus || !data;
    $("sources").hidden = $("sharePage").hidden = page !== "menu";
    $("loadError").hidden = !loadFailed || !!data || page === "settings" || !!city();
  }

  // a chip: its kind and value as data attributes, which the click handler reads back
  const chipHtml = (kind, value, label, pressed) => '<button type="button" data-kind="' + esc(kind) + '"' + (value ? ' data-value="' + esc(value) + '"' : "") +
    ' aria-pressed="' + pressed + '">' + esc(label) + "</button>";
  // A menu's controls: All, Food or Drinks under the search box, and the Filter sheet's chips. No numbers on them: the
  // sheet's status buttons give the counts for what's shown
  function renderFilters() {
    const chips = [{ kind: "all", label: "All" }, { kind: "fav", label: "★ Favourites" }];
    if (selected === ALL) {
      const as = areas();
      if (as.length > 1) as.forEach((a) => chips.push({ kind: "area", value: a, label: a }));
      if (data.restaurants.length > 1) data.restaurants.forEach((r) => chips.push({ kind: "restaurant", value: r.id, label: r.name }));
    } else {
      const r = byId(selected);
      r.sections.filter((s) => r.items.some((i) => i.section === s && inCourse(i)) || r.avoid.some((a) => a.section === s && inCourse(a)))
        .forEach((s) => chips.push({ kind: "section", value: s, label: shortSection(s) }));
    }
    if (page === "menu" && !chips.some((c) => sameFilter(c, filter))) filter = { kind: "all" };
    redraw($("filterChips"), chips.map((c) => chipHtml(c.kind, c.value, c.label, sameFilter(c, filter))).join(""));
    const both = page === "menu" && hasOnly(scope(), "food") && hasOnly(scope(), "drink");
    $("course").hidden = !both;
    redraw($("course"), both ? [["all", "All"], ["food", "Food"], ["drink", "Drinks"]].map(([k, label]) => chipHtml("course", k, label, course === k)).join("") : "");
    // what's narrowing the menu, said above it with a way out, so a filter left on never reads as "that's all there is"
    const on = Object.keys(PICKS).filter((k) => pick[k]).map((k) => PICKS[k]);
    const chosen = filter.kind === "all" ? null : chips.find((c) => sameFilter(c, filter));
    if (chosen) on.push(chosen.label);
    $("filterOn").hidden = !on.length;
    $("filterNote").hidden = page !== "menu" || !on.length;
    $("filterNote").innerHTML = "<span>Showing only <b>" + on.map(esc).join("</b>, <b>") + '</b></span><button type="button" class="link-btn" data-showall>Show everything</button>';
  }
  const PICKS = { straight: "No gluten listed", change: "Needs a change", gluten: "Avoid" };
  function showEverything() {
    pick = { straight: false, change: false, gluten: false };
    store.set(PICK_KEY, JSON.stringify(pick));
    course = "all";
    store.set(COURSE_KEY, course);
    filter = { kind: "all" };
    avoidUser = null;
    renderMenu();
  }

  function renderBanners() {
    const full = page === "menu" && introFull(MENUS); // asked only where it would show, because asking marks it as read
    // Home has a line for each out-of-date guide, Saved one where there's a favourite; a restaurant's own page has the
    // full banner. On All it's a few words in the folded line (or these lines while the card is in full) and the Out of
    // date tag under Places
    const stale = scope().filter(isStale), lines = page === "saved" ? stale.filter(hasFavs) : stale;
    $("stale").hidden = !lines.length || (page === "menu" && selected === ALL && !full);
    // a search leaves a restaurant's own banner up: elsewhere each menu's heading in the results says it's out of date
    $("stale").classList.toggle("hide-searching", selected === ALL);
    if (selected === ALL) {
      // more than one is one line: they'd push everything else off the screen
      $("stale").innerHTML = lines.length > 1 ? '<button type="button" class="stale-line" data-gotorest="places"><b>' + lines.length + " guides may be out of date:</b> " +
        esc(listOr(lines.map((r) => r.name), "and")) + ' <span class="go">&rsaquo;</span></button>' : lines.map((r) => '<button type="button" class="stale-line" data-gotorest="' + esc(r.id) + '"><b>' + esc(r.name) +
        ' guide may be out of date</b> <span class="go">&rsaquo;</span></button>').join("");
    } else $("stale").innerHTML = stale.map((r) =>
      "<p><b>" + esc(r.name) + " guide may be out of date.</b> It " + esc(endText(r)) +
      ". Check in store before ordering" + (safeUrl(r.officialUrl) ? ', or see <a href="' + esc(safeUrl(r.officialUrl)) + '" target="_blank" rel="noopener">their allergen info</a>' : "") + "." +
      (r.latestGuide ? " " + esc(r.latestGuide.note) + " (checked " + esc(fmtDate(r.latestGuide.checked)) + ")" : "") + "</p>").join("");
    renderAge();
    renderFavAlerts();
    renderNews();
    renderCertNote();
    renderCardLaunch();
    const r = byId(selected);
    const tips = (r && r.tips) || [];
    // the restaurant's headline tip leads, in full or folded ("Never oat milk."); every tip is in the Tips and warnings sheet
    $("tips").hidden = !full || !(r && r.headline);
    $("tips").innerHTML = r && r.headline ? "<div><b>" + esc(r.headline) + "</b></div>" : "";
    $("certNote").hidden = !full;
    $("openStrip").hidden = full || page === "home";
    // the headline tip, then "Not certified gluten free." A restaurant that says it's accredited has that claim in the
    // sheet, in its own words; with a headline to fit, the line keeps to what to watch for
    const claims = r && accreditation(r).length;
    $("stripText").innerHTML = (r && r.headline ? "<b>" + esc(r.headline) + "</b> " : "") + (claims && r.headline ? "" : esc(certShort(scope()))) +
      (selected === ALL && stale.length ? " " + stale.length + (stale.length === 1 ? " guide" : " guides") + " may be out of date." : "");
    $("stripLabel").textContent = tips.length ? "Tips and warnings" : "Warnings";
  }
  const tipsHtml = (tips) => tips.map((t) => {
    const m = t.match(/^([^:.]+[:.])\s+(.+)$/);
    return "<div>" + (m ? "<b>" + esc(m[1]) + "</b> " + esc(m[2]) : esc(t)) + "</div>";
  }).join("");

  // The first visit to the menus (whichever page: a restaurant, or All) shows the certified-or-not card in full until
  // Got it or the app is next opened; every other time it's one line (#strip) above the menu, with every word of it
  // and the tips in the Tips and warnings sheet. A city's introduction folds the same way, per city.
  const INTRO_KEY = "gf-intro-seen";
  const MENUS = "menus"; // the menus' card is read once, not once per restaurant: the food comes first
  const introNow = new Set(); // shown in full during this visit, so the card doesn't fold away while it's being read
  function introFull(key) { // MENUS, or a city (its introduction folds the same way)
    if (introNow.has(key)) return true;
    const seen = new Set(savedKeys(INTRO_KEY));
    // a phone from before release 33 marked each restaurant (and All) it had seen: any of those means the card was read
    // (checked against the menus, which are loaded whenever this is asked, not cities.json, which may not be yet)
    if (seen.has(key) || (key === MENUS && [...seen].some((k) => k === ALL || byId(k)))) return false;
    seen.add(key);
    store.set(INTRO_KEY, JSON.stringify([...seen]));
    introNow.add(key);
    return true;
  }
  $("introDone").addEventListener("click", () => { introNow.delete(MENUS); renderBanners(); });
  $("cityStrip").addEventListener("click", () => { introNow.add(region); renderCity(); }); // the folded city introduction, in full for this visit
  // Where a guide says the restaurant is accredited. A guide can call its own food gluten free without saying that (Greggs),
  // and both kinds of notice are "accreditation" in the data
  const accreditation = (r) => (r.notices || []).filter((n) => n.kind === "accreditation" && /accredit/i.test(n.text));
  const ownClaim = (r) => (r.notices || []).some((n) => n.kind === "accreditation");
  // The certified-or-not card in a few words, for the folded line
  function certShort(rs) {
    const claim = rs.filter((r) => accreditation(r).length);
    if (!claim.length) return "Not certified gluten free.";
    const names = listOr(claim.map((r) => r.name)).replace(/ or /, " and ");
    return (rs.length === 1 ? "" : "Only ") + names + (claim.length === 1 ? " says it's" : " say they're") + " accredited by Coeliac UK.";
  }

  // A saved dish whose section has been renamed since. Its name alone finds it only when this menu, and the one it was
  // saved from (as last looked at), have one dish of that name: of two called Chicken, the one left may be the other one.
  // named: every row with the name now, for a link, which has no older menu to go by
  function followed(r, section, name) {
    const is = (x) => norm(x.name) === norm(name), named = r.items.concat(r.avoid).filter(is);
    const here = named.filter((x) => x.section === section), old = looked[r.id];
    const was = old ? old.items.concat(old.avoid).filter(is) : [];
    const one = here.length === 1 ? here[0] : named.length === 1 && was.length === 1 && was[0].section === section ? named[0] : null;
    return { i: one && r.items.includes(one) ? one : null, named, was };
  }
  // Saved favourites that are now on the Avoid list, or missing from the latest guide. These stay until removed.
  function favProblems() {
    const out = [];
    let moved = false;
    for (const k of [...favs]) {
      const [rid, section, ...rest] = k.split("|");
      const name = rest.join("|");
      const r = byId(rid);
      if (!r || r.items.some((i) => i.section === section && i.name === name)) continue;
      const { i: same } = followed(r, section, name);
      if (same) { // only its section was renamed: follow it quietly, with its note
        favs.delete(k);
        favs.add(favKey(r, same));
        if (noteOf(k) && !noteOf(favKey(r, same)) && setNote(favKey(r, same), noteOf(k))) setNote(k, "");
        moved = true;
        continue;
      }
      const a = r.avoid.find((x) => x.section === section && x.name === name) || r.avoid.find((x) => norm(x.name) === norm(name));
      out.push({ k, r, name, section, avoid: a });
    }
    if (moved) saveFavs();
    return out;
  }
  function renderFavAlerts() {
    const ids = new Set(scope().map((r) => r.id));
    const all = favProblems();
    const here = all.filter((p) => ids.has(p.r.id));
    const elsewhere = all.filter((p) => !ids.has(p.r.id));
    const held = usualAlerts();
    $("favAlert").hidden = !all.length && !held.length;
    let html = held.join("") + here.map((p) => "<div class=\"fa-row\"><p>★ <b>" + esc(p.name) + "</b> (" + esc(shortSection(p.section)) + ") at " + esc(p.r.name) + (p.avoid
      ? " is now on the Avoid list: " + esc((p.avoid.reason || ((p.avoid.gluten || []).length ? "contains " + p.avoid.gluten.join(" and ").toLowerCase() : "the guide lists gluten")).replace(/\.$/, "")) + "."
      : " isn't in the latest guide. Check in store before ordering it.") +
      '</p><button type="button" class="link-btn" data-unfav="' + esc(p.k) + '">Remove from favourites</button></div>').join("");
    // On other pages, just a line pointing to where the full warning is (All, or that restaurant's page)
    if (elsewhere.length) {
      const names = [...new Set(elsewhere.map((p) => p.r.name))];
      const rid = elsewhere[0].r.id;
      html += '<div class="fa-row"><p><button type="button" class="link-btn" data-gotorest="' + esc(rid) + '">' +
        elsewhere.length + (elsewhere.length === 1 ? " saved item" : " saved items") + " at " + esc(listOr(names)) +
        (elsewhere.length === 1 && names.length === 1 ? " has" : " have") + " changed &rsaquo;</button></p></div>";
    }
    $("favAlert").innerHTML = html;
  }
  $("favAlert").addEventListener("click", (e) => {
    const go = e.target.closest("[data-gotorest]");
    if (go) goTo(go.dataset.gotorest);
  });

  $("stale").addEventListener("click", (e) => { const go = e.target.closest("[data-gotorest]"); if (go) goTo(go.dataset.gotorest, go.dataset.gotorest === "places" ? { view: { sec: UK } } : {}); });

  const seen = () => new Set(savedKeys(SEEN_KEY));
  const counts = (c) => [["nowAvoid", "now contain gluten"], ["nowCheck", "now to check in store"], ["nowOk", "no longer to avoid"], ["changed", "ordered differently"],
    ["added", "new"], ["removed", "gone"]].filter(([k]) => (c[k] || []).length).map(([k, l]) => c[k].length + " " + l);
  // what the note says: what changed since you last looked if anything did, else the guide's own list until dismissed
  function newsFor(r, s) {
    const mine = sinceLooked(r);
    if (mine && counts(mine).length) return mine;
    if (r.changes && counts(r.changes).length && !s.has(r.id + "@" + r.source)) return r.changes;
    return null;
  }
  // more than one guide since you last looked: the guide's own list starts later than your copy
  const skipped = (r, c) => c === sinceLooked(r) && !!r.changes && r.changes.sinceSource !== c.sinceSource;
  // The question at the counter: did my favourites here survive the new guide? Said from the same comparison the note
  // comes from, so "unchanged" means not in its changed, now-avoid or gone lists.
  function favLine(r, c) {
    const mine = [...favs].filter((k) => k.startsWith(r.id + "|")).map((k) => k.split("|").slice(1).join("|"));
    if (!mine.length) return "";
    const inList = (kind) => mine.filter((m) => (c[kind] || []).some((x) => x.section + "|" + x.name === m)).length;
    // not on the list any more, whenever it went (favourites are kept until removed): now to avoid, gone, or long gone
    const changed = inList("changed"), bad = mine.filter((m) => !r.items.some((i) => i.section + "|" + i.name === m)).length;
    if (!changed && !bad) return " Your " + (mine.length === 1 ? "favourite here is" : mine.length + " favourites here are") + " unchanged.";
    const parts = [];
    if (changed) parts.push(changed + " of your favourites " + (changed === 1 ? "is" : "are") + " ordered differently: see them above the menu");
    if (bad) parts.push(bad + " of your favourites " + (bad === 1 ? "is" : "are") + " now on the Avoid list or gone: see the warning above");
    return " " + parts.join("; ") + ".";
  }
  // A restaurant this phone hasn't seen before gets a note until it's opened or dismissed, and a New tag under Places;
  // the first time the app ever loads, nothing is new.
  const KNOWN_KEY = "gf-known-restaurants"; // { <id>: { seen: ISO date, new: true until opened or dismissed } }
  const known = (() => { try { const o = JSON.parse(store.get(KNOWN_KEY) || "{}"); return o && typeof o === "object" && !Array.isArray(o) ? o : {}; } catch (e) { return {}; } })();
  function noteNewRestaurants(rs) {
    const first = !Object.keys(known).length;
    let any = false;
    for (const r of rs) if (!known[r.id]) { known[r.id] = { seen: new Date().toISOString(), new: !first }; any = true; }
    if (any) store.set(KNOWN_KEY, JSON.stringify(known));
  }
  const isNew = (r) => !!(known[r.id] && known[r.id].new);
  function sawRestaurant(id) { if (known[id] && known[id].new) { known[id].new = false; store.set(KNOWN_KEY, JSON.stringify(known)); } }
  const askedFor = (r) => requests.some((q) => sameName(q.name, r.name) || (Array.isArray(r.osm) && r.osm.some((o) => sameName(o, q.name))));
  function renderNews() {
    const s = seen();
    const news = scope().map((r) => [r, newsFor(r, s)]).filter(([, c]) => c);
    const fresh = scope().filter(isNew);
    $("news").hidden = page === "saved" || (!news.length && !fresh.length);
    $("news").innerHTML = fresh.map((r) => '<div class="news-row"><p><b>' + esc(r.name) + " is new here" + (askedFor(r) ? ", and you asked for it" : "") + ".</b> " +
      esc(r.stats.items) + ' items with no gluten listed.</p><p class="news-btns">' +
      (selected === ALL ? '<button type="button" class="pill-btn" data-gotorest="' + esc(r.id) + '">Open</button>' : "") +
      '<button type="button" class="link-btn" data-seen-new="' + esc(r.id) + '">Dismiss</button></p></div>').join("") +
      news.map(([r, c]) => '<div class="news-row' + (c.nowAvoid.length || (c.nowCheck || []).length ? " bad" : "") + '"><p><b>' + esc(r.name) +
      (c.reread ? " has a correction.</b> The app read its guide again: " : skipped(r, c) ? " has new guides.</b> Since the " + esc(c.since) + " guide you last looked at: " : " has a new guide.</b> Since " + esc(c.since) + ": ") +
      esc(counts(c).join(", ")) + "." + esc(favLine(r, c)) + '</p><p class="news-btns">' +
      '<button type="button" class="pill-btn" data-news="' + esc(r.id) + '">See what changed</button>' +
      '<button type="button" class="link-btn" data-seen="' + esc(r.id) + '">Dismiss</button></p></div>').join("");
  }
  $("news").addEventListener("click", (e) => {
    const open = e.target.closest("[data-news]");
    if (open) { openChanges(byId(open.dataset.news)); return; }
    const go = e.target.closest("[data-gotorest]");
    if (go) { goTo(go.dataset.gotorest); return; }
    const done = e.target.closest("[data-seen-new]");
    if (done) { sawRestaurant(done.dataset.seenNew); renderNews(); return; }
    const b = e.target.closest("[data-seen]");
    if (!b) return;
    const r = byId(b.dataset.seen);
    const s = seen();
    s.add(r.id + "@" + r.source);
    store.set(SEEN_KEY, JSON.stringify([...s]));
    setLooked([r]); // seen: the next comparison starts from this menu
    renderNews();
    renderList();
  });
  const REREAD = "The guide is the same one. The app's reading of it was corrected.";
  function openChanges(r) {
    if (!r) return;
    const mine = sinceLooked(r), theirs = r.changes;
    const showMine = !!mine && (counts(mine).length > 0 || mine.newAvoid > 0);
    const showTheirs = !!theirs && !(showMine && agree(mine, theirs));
    if (!showMine && !showTheirs) return;
    const list = (title, arr, fn, cls) => arr && arr.length ? "<h3" + (cls ? ' class="' + cls + '"' : "") + ">" + title + " (" + arr.length + ")</h3><ul class=\"chg-list\">" +
      arr.map((x) => "<li><b>" + esc(x.name) + "</b> <span class=\"muted\">" + esc(shortSection(x.section)) + "</span>" + (fn ? fn(x) : "") + "</li>").join("") + "</ul>" : "";
    const part = (c, intro) => '<p class="muted">' + intro + "</p>" +
      list("Now contain gluten", c.nowAvoid, (x) => x.gluten && x.gluten.length ? ": " + esc(x.gluten.map(cap).join(" & ")) : "", "bad") +
      list("Now to check in store", c.nowCheck, null, "bad") +
      list("Ordered differently", c.changed, (x) => ": was " + esc(howText(r, x.was)) + ", now " + esc(howText(r, x.now))) +
      list("No longer to avoid", c.nowOk) + list("New", c.added) +
      list("Gone from the guide", c.removed) +
      (c.newAvoid ? "<p class=\"muted\">Plus " + c.newAvoid + " new " + (c.newAvoid === 1 ? "item" : "items") + " on the Avoid list.</p>" : "");
    const both = showMine && showTheirs;
    $("changesTitle").textContent = r.name + ": what changed";
    $("changesBody").innerHTML =
      (showMine ? (both ? '<h3 class="kicker chg-part">Since you last looked</h3>' : "") +
        part(mine, mine.reread ? REREAD : "Compared with the " + esc(mine.since) + " guide, the last one you looked at.") : "") +
      (showTheirs ? (both ? '<h3 class="kicker chg-part">This guide\'s own list</h3>' : "") +
        part(theirs, (theirs.reread ? REREAD : "Compared with the " + esc(theirs.since) + " guide.") + " Noticed " + esc(fmtDate(theirs.date)) + ".") : "");
    openDialog($("changes"));
  }

  // The note under the search box, adjusted when a restaurant's own guide makes a gluten free claim.
  function renderCertNote() {
    const rs = scope();
    const claim = rs.filter((r) => accreditation(r).length);
    const names = (arr) => listOr(arr.map((r) => r.name)).replace(/ or /, " and ");
    $("certText").innerHTML = "<b>\"No gluten listed\" isn't the same as certified gluten free.</b> This app hasn't checked any kitchen. " + (claim.length
      ? esc(names(claim)) + (claim.length === 1 ? " says it's" : " say they're") + " accredited by Coeliac UK: see " +
        (claim.length === 1 ? "its" : "their") + " own words in the warnings." + (claim.length < rs.length ? " The others' guides don't say that." : "") +
        (rs.length === 1 ? " It doesn't guarantee against cross-contact." : " No restaurant here guarantees against cross-contact.")
      : rs.length === 1 && ownClaim(rs[0]) ? esc(rs[0].name) + " calls some items gluten free: see its own words in the warnings. Its guide doesn't say it's accredited, and it doesn't guarantee against cross-contact."
      : rs.length === 1 ? esc(rs[0].name) + " doesn't call the items listed here gluten free, and doesn't guarantee against cross-contact."
      : "These restaurants don't call the items listed here gluten free, and don't guarantee against cross-contact.");
  }

  // A search word that names an option ruled out everywhere it appears (e.g. "oat" milk) would find nothing,
  // so it's taken out of the search and explained instead: "oat milk latte" lists the lattes, with a note.
  function searchTerms(rs, q) {
    let ts = terms(q);
    const words = (arr) => (arr || []).flatMap((o) => terms(o));
    const ruledOut = (i, t) => words(i.not).includes(t);
    let out = ts.map((t) => ({ t, rs: rs.filter((r) => r.items.some((i) => ruledOut(i, t))) }))
      .filter((o) => o.rs.length && !o.rs.some((r) => r.items.some((i) => words(i.ok).includes(o.t))));
    // the word means the milk when the search says so ("oat milk"), stands alone, or goes with a drink that has a choice
    // ("oat latte"). In "oat cookie" or "almond croissant" it's part of the name, and stays in the search
    const others = ts.filter((t) => !out.some((o) => o.t === t));
    out = out.filter((o) => !others.length || o.rs.some((r) => others.some((t) => terms(r.optionLabel || "").includes(t)) ||
      r.items.some((i) => ruledOut(i, o.t) && matches(i, others))));
    if (!out.length) {
      // "soya milk latte": soya is searched among the milks that are fine, and "milk" itself is dropped
      const labels = new Set(rs.flatMap((r) => terms(r.optionLabel || "")));
      const rest = ts.filter((t) => !labels.has(t));
      return { ts: rest.length ? rest : ts, note: "" };
    }
    const label = out[0].rs[0].optionLabel || "option";
    const asked = ts;
    ts = others.filter((t) => !terms(label).includes(t));
    const swaps = ts.length && rs.some((r) => r.items.some((i) => (i.ok || []).length && matches(i, ts)));
    if (!ts.length) ts = asked.filter((t) => !terms(label).includes(t)); // the milk alone: whatever is named after it
    const note = out.map((o) => "<b>" + esc(cap(o.t) + " " + label) + " isn't an option at " + esc(listOr(o.rs.map((r) => r.name))) + ".</b> " +
      (o.t === "oat" ? "Oats count as gluten here, because " + (o.rs.length === 1 ? "its guide lists" : "their guides list") + " them as a gluten cereal." : (o.rs.length === 1 ? "Its guide doesn't" : "Their guides don't") + " show it free from gluten.")).join(" ") +
      (swaps ? " These have no gluten listed with another " + esc(label) + ":" : "");
    return { ts, note };
  }

  // In All restaurants, a restaurant's own name at the start of the search narrows to it, so
  // "pret latte" means lattes at Pret. Tries the longest run of words first ("five guys" before "five").
  // A word counts as the name when it's a whole word of it, or its first four letters or more ("star" for
  // Starbucks). Shorter starts and short name words don't: "a latte" isn't Pret A Manger, and "str" on the
  // way to "strawberry" isn't Blank Street.
  const nameWord = (t, w) => w.length > 2 && (t === w || (t.length >= 4 && w.startsWith(t)));
  function withNameFilter(rs, q) {
    if (selected !== ALL || rs.length < 2) return { rs, q };
    const words = terms(q);
    for (let n = Math.min(3, words.length); n > 0; n--) {
      const head = words.slice(0, n), whole = (r) => terms(r.name).join("") === head.join(""); // "pizza express" too
      const hit = rs.filter((r) => { const nm = terms(r.name); return whole(r) || head.every((t) => nm.some((w) => nameWord(t, w))); });
      // one word that's also a dish somewhere else ("pizza") is the dish, unless it's the restaurant's whole name
      const dish = n === 1 && hit.length === 1 && !whole(hit[0]) && rs.some((r) => r !== hit[0] && r.items.concat(r.avoid).some((i) => terms(i.name).includes(head[0])));
      if (hit.length === 1 && !dish) return { rs: hit, q: words.slice(n).join(" ") };
    }
    return { rs, q };
  }

  // Under a search that found nothing here: matches elsewhere (other restaurants, other cities, the UK menus), and a way to send a menu
  function elsewhere(typed) {
    const ts = terms(typed);
    if (!ts.length) return "";
    const btn = (to, n, text) => n ? '<button type="button" class="link-btn" data-elsewhere="' + esc(to) + '">' + n + " " + text + " &rsaquo;</button>" : "";
    let out = "";
    if (region === UK) {
      if (selected !== ALL) {
        const n = data.restaurants.filter((r) => r.id !== selected).reduce((t, r) => t + r.items.filter((i) => matches(i, ts)).length, 0);
        out += btn(ALL, n, n === 1 ? "match at another restaurant" : "matches at other restaurants");
      }
      for (const [cid, c] of Object.entries(cities)) {
        const n = c.places.filter((p) => matches(placeText(p), ts)).length;
        out += btn(cid, n, n === 1 ? "place in " + esc(c.name) : "places in " + esc(c.name));
      }
    } else if (data) {
      const n = data.restaurants.reduce((t, r) => t + r.items.filter((i) => matches(i, ts)).length, 0);
      out += btn(UK, n, (n === 1 ? "match" : "matches") + " on the UK menus (UK branches only)");
    }
    return out;
  }
  const addMenuLink = '<button type="button" class="link-btn" data-addmenu>A place not here? Ask for it &rsaquo;</button>';
  const emptyExtras = (typed) => typed.trim() ? '<div class="empty-links">' + elsewhere(typed) + addMenuLink + "</div>" : "";
  // Home and Places: what a search finds by name besides the menus' items: chains, cities, and places in the cities
  // (past a handful of places, how many each city has)
  function hitsHtml(typed) {
    const ts = terms(typed);
    if (!ts.length) return "";
    const ps = Object.entries(cities).flatMap(([cid, c]) => c.places.filter((p) => matches(placeText(p), ts)).map((p) => [cid, p]));
    return (data ? data.restaurants : []).filter((r) => matches({ name: r.name }, ts)).map((r) => chainRow(r)).join("") +
      Object.keys(cities).filter((cid) => matches({ name: cities[cid].name + " " + (cities[cid].country || "") }, ts)).map((cid) => cityRow(cid)).join("") +
      (ps.length <= 5 ? ps.map(([cid, p]) => placeRow(cid, p)).join("")
        : [...new Set(ps.map(([cid]) => cid))].map((cid) => { const n = ps.filter(([x]) => x === cid).length;
          return '<button type="button" class="link-btn" data-elsewhere="' + esc(cid) + '">' + plural(n, "place") + " in " + esc(cities[cid].name) + " &rsaquo;</button>"; }).join(""));
  }
  // how many letters differ between two words (added, dropped, changed)
  function lettersApart(a, b) {
    let row = [...b].map((_, k) => k + 1);
    [...a].forEach((x, n) => { let left = n + 1, corner = n; row = [...b].map((y, k) => { const here = Math.min(left + 1, row[k] + 1, corner + (x === y ? 0 : 1)); corner = row[k]; left = here; return here; }); });
    return row[row.length - 1];
  }
  // A search that found nothing on either list: the same words with a misspelt one put right from the dishes' own names,
  // offered as a button and never searched for unasked. "" when nothing close would find anything
  function didYouMean(rs, typed) {
    const rows = rs.flatMap((r) => r.items.concat(r.avoid)), split = (s) => norm(s).split(/[^a-z0-9ßäöü]+/).filter(Boolean);
    const known = new Set(rows.flatMap((i) => split(i.name)).filter((w) => w.length > 3));
    const fixed = split(typed).map((w) => {
      if (w.length < 4 || !terms(w).length || rows.some((i) => matches(i, w))) return w;
      const [best, d] = [...known].map((k) => [k, lettersApart(w, k)]).sort((a, b) => a[1] - b[1])[0] || ["", 9];
      return d <= (w.length < 6 ? 1 : 2) ? best : w;
    }).join(" ");
    return fixed !== split(typed).join(" ") && rows.some((i) => matches(i, fixed)) ? fixed : "";
  }
  // What the search box and the chip leave to show: the restaurants in scope, and each one's matching items and
  // Avoid rows (the status buttons are applied by the callers, so the counts on them can be worked out here too).
  function visibleRows() {
    let q = $("q").value.trim().toLowerCase();
    const multi = selected === ALL;
    let rs = scope();
    const f = q ? { kind: "all" } : filter; // a search looks through everything
    if (f.kind === "area") rs = rs.filter((r) => r.area === f.value);
    ({ rs, q } = withNameFilter(rs, q));
    const { ts, note } = searchTerms(rs, q);
    const inFilter = (r, i) => (f.kind === "fav" ? favs.has(favKey(r, i)) : f.kind !== "section" || multi || i.section === f.value);
    const items = new Map(rs.map((r) => [r, r.items.filter((i) => matches(i, ts) && inFilter(r, i) && inCourse(i))]));
    const avoid = new Map(rs.map((r) => [r, r.avoid.filter((a) => matches(a, ts) && inFilter(r, a) && inCourse(a))]));
    return { q, rs, ts, note, multi, items, avoid };
  }
  // A long menu's first heading has a "Jump to" button for the others: in the heading's own line, so the first dish stays
  // put. (Not a select: WebKit's own style for one breaks the content security policy)
  const JUMP_FROM = 6;
  const jumpHeads = () => [...$("list").querySelectorAll(".group-h")];
  function addJump(on) {
    const heads = jumpHeads();
    if (!on || heads.length < JUMP_FROM) return;
    heads.forEach((h) => { h.tabIndex = -1; });
    heads[0].insertAdjacentHTML("beforeend", '<button type="button" class="link-btn jump" data-jump aria-haspopup="dialog">Jump to &rsaquo;</button>');
  }
  $("list").addEventListener("click", (e) => {
    if (!e.target.closest("[data-jump]")) return;
    $("jumpBody").innerHTML = jumpHeads().map((h, k) => '<button type="button" class="pick-opt" data-to="' + k + '"><span class="po-main"><b>' + esc(h.firstChild.textContent) + "</b></span></button>").join("");
    openDialog($("jumpTo"));
  });
  $("jumpBody").addEventListener("click", (e) => {
    const b = e.target.closest("[data-to]");
    if (!b) return;
    $("jumpTo").close();
    const to = jumpHeads()[Number(b.dataset.to)];
    to.scrollIntoView({ block: "start" });
    to.focus({ preventScroll: true });
  });
  $("list").addEventListener("click", (e) => {
    const b = e.target.closest("[data-mean]");
    if (!b) return;
    $("q").value = b.dataset.mean;
    $("q").dispatchEvent(new Event("input", { bubbles: true }));
    $("q").focus();
  });
  function renderList() {
    if (page === "home") { // only a search shows rows on Home: what it finds by name, then the matching items
      $("hits").innerHTML = hitsHtml($("q").value);
      $("hits").hidden = !$("hits").innerHTML;
      if (!searching()) { ["list", "avoid", "listExtras"].forEach((id) => { $(id).innerHTML = ""; }); sayCount("list"); return; }
    }
    const { q, rs, multi, note, items: found, avoid: avoidFound } = visibleRows();
    $("searchNote").hidden = !note;
    $("searchNote").innerHTML = note;
    const mineOnly = page === "saved" && !searching(); // Saved's own part of the page has a heading, with each restaurant's under it
    const restH = mineOnly ? "h3" : "h2";
    let html = "";
    let shown = 0;
    // "Your favourites": the saved ones first, grouped by restaurant on All. Not while searching or on another chip,
    // and they stay in their own sections too, so nothing moves.
    let mine = "", mineN = 0;
    if (narrowing() && filter.kind === "all") {
      for (const r of rs) {
        const fav = r.items.filter((i) => favs.has(favKey(r, i)) && visible(kindOf(i)) && inCourse(i));
        if (!fav.length) continue;
        mineN += fav.length;
        mine += (multi ? '<div class="sub-h">' + esc(r.name) + "</div>" : "") + '<div class="card">' + fav.map((i) => rowHtml(r, i, false)).join("") + "</div>";
      }
      if (mine) mine = '<h2 class="group-h">Your favourites<small>' + mineN + "</small></h2>" + mine;
    }
    for (const r of rs) {
      const items = found.get(r).filter((i) => visible(kindOf(i)));
      if (!items.length) continue;
      shown += items.length;
      if (multi) html += "<" + restH + ' class="rest-h"><span>' + esc(r.name) + (isStale(r) ? ' <span class="tag t-swap">Out of date</span>' : "") + "</span><small>" + items.length + "</small></" + restH + ">";
      for (const s of r.sections) {
        const inSec = items.filter((i) => i.section === s);
        if (!inSec.length) continue;
        html += multi ? '<div class="sub-h">' + esc(shortSection(s)) + "</div>"
          : '<h2 class="group-h">' + esc(shortSection(s)) + "<small>" + inSec.length + "</small></h2>";
        let k = 0;
        while (k < inSec.length) {
          const sub = inSec[k].sub || "";
          let card = "";
          while (k < inSec.length && (inSec[k].sub || "") === sub) card += rowHtml(r, inSec[k++], false);
          if (sub && !multi) html += '<div class="sub-h">' + esc(cap(sub)) + "</div>";
          html += '<div class="card">' + card + "</div>";
        }
      }
    }
    const glutenHits = rs.reduce((n, r) => n + avoidFound.get(r).length, 0);
    // what to say when no row shows. Above the Avoid list on its own (the Filter sheet's Avoid) there's nothing to say
    const mean = searching() && !shown && !glutenHits ? didYouMean(rs, q) : "";
    const empty = searching() ? (glutenHits ? 'Nothing outside the Avoid list matches "' + esc($("q").value.trim()) + '". ' + plural(glutenHits, "match is", "matches are") + " on it, below."
        : 'Nothing matches "' + esc($("q").value.trim()) + '", on the list or the Avoid list.' +
          (mean ? '</p><p class="empty-links"><button type="button" class="link-btn" data-mean="' + esc(mean) + '">Did you mean ' + esc(mean) + "?</button>" : ""))
      : filter.kind === "fav" ? (page === "menu" && favs.size ? "No saved favourites here yet" : [...favs].some((k) => !k.startsWith("city:")) ? "None of your favourites is on a menu now." : "No dishes or drinks saved yet. Open an item and tap ☆ Save.")
      : pick.gluten && !pick.straight && !pick.change ? "" : "Nothing here outside the Avoid list" + (courseNote() ? courseNote() + ": tap All for everything." : ".");
    $("list").innerHTML = (mineOnly ? groupH("Your favourites") : "") + (filter.kind === "fav" && !searching() ? favShareBar() : "") + (html ? mine + html : empty ? '<p class="empty">' + (page === "saved" && !searching() && !favs.size ? treat("saved") : "") + empty + "</p>" : "");
    addJump(!multi && !searching() && page === "menu");
    $("listExtras").innerHTML = html || !searching() ? "" : (page === "home" ? "" : elsewhere($("q").value)) + addMenuLink;
    $("listExtras").hidden = !$("listExtras").innerHTML;
    // matches on both lists: the ones to avoid are further down, so the top says they're there
    $("avoidNote").hidden = !(searching() && html && glutenHits);
    $("avoidNote").innerHTML = INFO + "<span><b>" + plural(glutenHits, "match", "matches") + "</b> on the Avoid list too <em>See " + (glutenHits === 1 ? "it" : "them") + "&nbsp;&rsaquo;</em></span>";
    sayCount("list");

    let avoidHtml = "";
    if ((filter.kind !== "fav" || searching()) && visible("gluten")) {
      for (const r of rs) {
        const av = avoidFound.get(r);
        if (!av.length) continue;
        if (multi) avoidHtml += '<div class="sub-h">' + esc(r.name) + "</div>";
        // a name used more than once (Blank Street's croissants, one per store list) says which one it is
        const times = {};
        av.forEach((a) => { const k = norm(a.name); times[k] = (times[k] || 0) + 1; });
        const place = {};
        av.forEach((a) => { const k = norm(a.name) + "|" + a.section + "|" + (a.sub || ""); place[k] = (place[k] || 0) + 1; });
        avoidHtml += '<div class="card">' + av.map((a) => {
          const c = changeOf(r, a);
          const subs = [];
          if (c) subs.push('<span class="chg bad">' + CHG_LABEL[c.kind] + "</span>");
          if (times[norm(a.name)] > 1) {
            subs.push(esc([shortSection(a.section), a.sub && cap(a.sub)].filter(Boolean).join(" · ")) +
              (place[norm(a.name) + "|" + a.section + "|" + (a.sub || "")] > 1 ? " · " + esc(pageText(a.pages).toLowerCase()) : ""));
          }
          if (a.original) subs.push('<span lang="' + esc(r.language || "") + '">' + esc(a.original) + "</span>");
          return '<details class="row" data-slug="' + esc(itemSlug(r, a)) + '"><summary><span class="nm">' + esc(a.name) +
            (subs.length ? "<small>" + subs.join(" · ") + "</small>" : "") + '<span class="tag t-bad">' +
            esc(avoidTag(a)) + "</span></span>" + chev + '</summary><div class="detail">' + (c ? changeNote(r, c) : "") + "<div>" +
            esc(avoidWhy(a)) + "</div>" +
            (a.info ? "<div>" + esc(a.info) + "</div>" : "") + (a.decided && a.decided !== a.reason ? decidedNote(a) : "") +
            moreLinks(r, a) + "</div></details>";
        }).join("") + "</div>";
      }
    }
    $("avoidWrap").hidden = $("avoidHead").hidden = !avoidHtml;
    $("avoid").innerHTML = avoidHtml;
    // folded until wanted: it opens by itself while searching or when Avoid is chosen, and a tap on it overrides that
    $("avoidTitle").textContent = "Avoid: contains or may contain gluten, or not suitable for coeliacs" + (glutenHits ? " (" + glutenHits + ")" : "") + courseNote();
    $("avoidWrap").open = avoidUser !== null ? avoidUser : !!(searching() || pick.gluten);
    return shown;
  }

  function renderStatus() {
    const { rs, items, avoid } = visibleRows();
    const n = { straight: 0, change: 0, gluten: 0 };
    for (const r of rs) {
      for (const i of items.get(r).concat(avoid.get(r))) n[kindOf(i)]++;
    }
    // dot and count together on one line, the label under them, so the buttons are one even row. "Needs a change"
    // with nothing in it (Pret) isn't shown, unless it's the one chosen
    const shown = (k) => n[k] > 0 || pick[k] || k !== "change";
    const b = (k, cls, label) => (shown(k) ? '<button type="button" data-k="' + k + '" aria-pressed="' + pick[k] + '"><span class="num"><span class="dot ' + cls + '"></span>' +
      '<span class="cnt">' + n[k] + '</span></span> <span class="lbl">' + label + "</span></button>" : "");
    $("status").classList.toggle("picking", picking());
    redraw($("status"), b("straight", "d-ok", PICKS.straight) + b("change", "d-swap", PICKS.change) + b("gluten", "d-bad", PICKS.gluten));
  }

  // three themes, two of them light, dark or as the phone is, kept as one value (theme.js lists them). Each swatch is a
  // class in styles.css (.sw-clay and so on), so no inline styles are needed anywhere
  const THEMES = [["clay", "Clay"], ["pink", "Pink"], ["noir", "Noir"]];
  const MODES = [["auto", "Match phone"], ["light", "Light"], ["dark", "Dark"]];
  function themeParts(t) {
    const skin = ["pink", "noir"].find((s) => t.startsWith(s + "-")), mode = skin ? t.slice(5) : t; // both names are four letters
    return { skin: skin || "clay", mode: MODES.some(([id]) => id === mode) ? mode : "auto" };
  }
  function applyTheme(t) {
    window.gfTheme(t);
    const bg = getComputedStyle(document.documentElement).getPropertyValue("--bg").trim();
    document.querySelectorAll('meta[name="theme-color"]').forEach((m) => {
      if (t === "auto") m.setAttribute("content", m.media.includes("dark") ? "#141413" : "#f0eee6"); else m.setAttribute("content", bg);
    });
  }
  function renderThemes() {
    const cur = themeParts(store.get(THEME_KEY) || "auto");
    $("themes").innerHTML = THEMES.map(([id, label]) => '<button type="button" data-skin="' + id + '" aria-pressed="' + (cur.skin === id) +
      '"><span class="swatch sw-' + id + '"></span>' + label + "</button>").join("");
    $("themeModes").innerHTML = MODES.map(([id, label]) => '<button type="button" data-mode="' + id + '" aria-pressed="' + (cur.mode === id) + '">' + label + "</button>").join("");
    $("themeModes").hidden = cur.skin === "noir";
    $("noirNote").hidden = cur.skin !== "noir";
  }
  function chooseTheme(e) {
    const b = e.target.closest("[data-skin], [data-mode]");
    if (!b) return;
    const cur = themeParts(store.get(THEME_KEY) || "auto"), skin = b.dataset.skin || cur.skin, mode = b.dataset.mode || cur.mode;
    const t = (skin === "clay" ? "" : skin + "-") + mode; // Noir has one look, and keeps the mode for whoever goes back
    store.set(THEME_KEY, t);
    applyTheme(t);
    renderThemes();
    const again = $("info").querySelector(b.dataset.skin ? '[data-skin="' + skin + '"]' : '[data-mode="' + mode + '"]'); // redrawn, so give the focus back
    if (again) again.focus({ preventScroll: true });
  }
  $("themes").addEventListener("click", chooseTheme);
  $("themeModes").addEventListener("click", chooseTheme);
  // Pink on Match phone follows the phone while the app is open, as Clay does by itself
  matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => applyTheme(store.get(THEME_KEY) || "auto"));
  applyTheme(store.get(THEME_KEY) || "auto");
  renderThemes();

  $("status").addEventListener("click", (e) => {
    const b = e.target.closest("[data-k]");
    if (!b || !data) return;
    pick[b.dataset.k] = !pick[b.dataset.k];
    avoidUser = null;
    store.set(PICK_KEY, JSON.stringify(pick));
    renderMenu();
  });

  function renderSources() {
    const whatChanged = (r) => { const c = sinceLooked(r) || r.changes; return c ? ' <button type="button" class="link-btn" data-whatchanged="' + esc(r.id) + '">What changed, noticed ' +
      esc(fmtDate(c.date)) + " &rsaquo;</button>" : ""; };
    // the guides themselves, as published with the app: one link, or one per guide when there are several
    const guideLinks = (r) => Object.entries(r.guideFiles || {}).filter(([, file]) => safeUrl(file)).map(([src, file], n, all) => ' <a href="' + esc(file) + '" target="_blank" rel="noopener">Open the ' +
      (all.length > 1 ? esc(((r.guides || []).find((g) => g.source === src) || {}).title || "guide " + (n + 1)) + " guide" : "guide") + "</a>").join("");
    const official = (r) => (safeUrl(r.officialUrl) ? ' <a href="' + esc(safeUrl(r.officialUrl)) + '" target="_blank" rel="noopener">Official site</a>' : "");
    const lineShort = (r) => "<p><b>" + esc(r.name) + ":</b> " + esc(r.covers ? r.covers + ". " : "") + "From " + esc(plainGuideName(r)) + ". " +
      esc(r.stats.items) + " with no gluten listed, " + esc(r.stats.avoid) + " to avoid." + official(r) + guideLinks(r) + "</p>";
    // "Menus in this app" (Settings) keeps the raw file name, for the record
    const lineFull = (r) => {
      const g = r.guide || {};
      return "<p><b>" + esc(r.name) + ":</b> " + esc(r.covers ? r.covers + ". " : "") + "From " + esc(r.source) +
        (g.version ? " (version " + esc(fmtDate(g.version)) + ")" : "") + ". " + esc(r.stats.items) + " with no gluten listed, " + esc(r.stats.avoid) +
        " to avoid." + official(r) + guideLinks(r) + whatChanged(r) + "</p>";
    };
    $("sources").innerHTML = scope().map(lineShort).join("");
    $("infoSources").innerHTML = data.restaurants.map(lineFull).join("") + "<p>Rules: " + esc([...new Set(data.restaurants.map((r) => r.rule))].join(" ")) +
      " If a guide's allergen column and ingredients disagree, the item is treated as containing gluten and goes on the Avoid list.</p><p>Last built " + esc(fmtDate(data.built)) + ".</p>";
  }

  // Places lists the restaurant used last first, then those with saved favourites, then the rest A to Z.
  const LAST_KEY = "gf-last-restaurant";
  const WELCOME_KEY = "gf-welcome-seen";
  let welcomeNow = false; // Home shows the welcome for the whole of the first visit
  const hasFavs = (r) => [...favs].some((k) => k.startsWith(r.id + "|"));
  function chooserOrder(rs) {
    const last = store.get(LAST_KEY);
    const rank = (r) => (r.id === last ? 0 : hasFavs(r) ? 1 : 2);
    return rs.slice().sort((a, b) => rank(a) - rank(b) || a.name.localeCompare(b.name));
  }
  // Rows that open a page are links, so they say where they go; the ones for a place in a city open its row there
  const optHtml = (attrs, icon, name, line, meta) => "<" + attrs + ">" + icon + '<span class="po-main"><b>' + esc(name) + "</b>" + (line ? "<span>" + esc(line) + "</span>" : "") + "</span>" + meta;
  const poMeta = (t) => '<span class="po-meta">' + esc(t).split(" · ").join("<br>") + "</span>"; // food over drinks: side by side they squeezed the name
  // a restaurant this phone hasn't opened since it arrived is tagged New (an out-of-date guide outranks it)
  function chainRow(r, line) {
    const about = line || [r.id === store.get(LAST_KEY) ? "Last used" : "", r.type, guideLine(r)].filter(Boolean).join(" · ");
    return optHtml('a class="pick-opt" href="#' + esc(r.id) + '"', logoHtml(r.name, r.logo), r.name, about,
      isStale(r) ? '<span class="tag t-swap">Out of date</span>' : isNew(r) ? '<span class="tag t-any">New</span>' : poMeta(countText(r))) + "</a>";
  }
  const flagHtml = (c) => '<span class="logo-wrap flag" aria-hidden="true">' + esc(c.flag || "") + "</span>";
  function cityRow(cid) {
    const c = cities[cid];
    // a city with no place to show says so here, before it's opened
    return optHtml('a class="pick-opt" href="#' + esc(cid) + '"', flagHtml(c), c.name, c.places.length ? [isUKCity(c) ? "" : c.country, "checked " + fmtDate(c.checked)].filter(Boolean).join(" · ")
      : "No place found that says everything it serves is gluten free", poMeta(placeCount(c))) + "</a>";
  }
  const placeRow = (cid, p) => optHtml('button type="button" class="pick-opt" data-map-place="' + esc(p.name) + '" data-city="' + esc(cid) + '"', flagHtml(cities[cid]), p.name,
    cities[cid].name + " · " + (p.claimLabel || CLAIM_TAGS[p.claim]) + (p.caution ? " · ask" : ""), "") + "</button>";
  // the chains within a kilometre, while the look-around's answer is fresh: nearest first, with distance and hours
  function nearRowsHtml() {
    const near = osmChains().length && nearAnswer();
    return near ? near.rows.slice(0, 3).map((x) => { const r = byId(x.rid); return r ? chainRow(r, [metres(x.km), openText(x.hours), x.where].filter(Boolean).join(" · ")) : ""; }).join("") : "";
  }
  const groupH = (t) => '<h2 class="group-h">' + esc(t) + "</h2>";
  function renderPlaces() {
    redraw($("region"), SECTIONS.filter(([s]) => s === UK || citiesIn(s).length)
      .map(([s, label]) => '<button type="button" data-region="' + s + '" aria-pressed="' + (s === placesSec) + '">' + label + "</button>").join(""));
    const list = $("pickList");
    if (searching()) { // everything the app knows by name, whichever section is showing; a menu's items are one tap further
      const typed = $("q").value, ts = terms(typed), hits = hitsHtml(typed);
      const n = data && ts.length ? data.restaurants.reduce((t, r) => t + r.items.concat(r.avoid).filter((i) => matches(i, ts)).length, 0) : 0;
      list.innerHTML = (hits || '<p class="empty">No place called "' + esc(typed.trim()) + '" here.</p>') + '<p class="empty-links">' +
        (n ? '<button type="button" class="link-btn" data-elsewhere="' + ALL + '">' + plural(n, "match", "matches") + " on the menus &rsaquo;</button>" : "") + addMenuLink + "</p>";
      const found = list.querySelectorAll(".pick-opt").length, none = list.querySelector(".empty");
      $("resultCount").textContent = found ? plural(found, "match", "matches") : none ? none.textContent : "";
      return;
    }
    $("resultCount").textContent = "";
    if (placesSec !== UK && citiesIn(placesSec).length) {
      const cs = citiesIn(placesSec), uk = placesSec === UKC, has = (claim) => cs.some((id) => cities[id].places.some((p) => p.claim === claim));
      list.innerHTML = '<p class="pick-note">Places that say everything they serve is gluten free, or that ' + (uk ? "a coeliac listing calls" : "the coeliac society's list calls") + " all gluten free" +
        (has("place-part") ? ", or that say part of what they serve is" : "") + (has("separate") ? ", or that say they have a separate gluten free kitchen" : "") + ".</p>" +
        cs.map(cityRow).join("") + '<p class="pick-share"><button type="button" class="link-btn" data-askcity>A city not here? Ask for it &rsaquo;</button></p>';
      return;
    }
    if (!data) { list.innerHTML = loadFailed ? "" : '<p class="empty" role="status">Loading…</p>'; return; }
    const rs = data.restaurants, sum = (k) => rs.some((r) => r.stats[k] == null) ? null : rs.reduce((n, r) => n + r.stats[k], 0);
    const total = countText({ stats: { items: sum("items"), food: sum("food"), drinks: sum("drinks") } }); // split, as for one restaurant
    const as = areas(), rows = (some) => chooserOrder(some).map((r) => chainRow(r)).join(""), near = nearRowsHtml();
    list.innerHTML = (near ? groupH("Near you") + near + groupH("Chains") : "") +
      (rs.length > 1 ? '<p class="pick-share"><a class="pill" href="#compare">Compare chains</a></p>' : "") +
      optHtml('a class="pick-opt" href="#' + ALL + '"', logoHtml("All restaurants", "icons/icon-192.png"), "All restaurants", "Search and browse everything", poMeta(total)) + "</a>" +
      (as.length > 1 ? as.map((a) => groupH(a) + rows(rs.filter((r) => r.area === a))).join("") + rows(rs.filter((r) => !r.area)) : rows(rs)) +
      '<p class="pick-share">' + addMenuLink + "</p>";
  }
  // Recent places, newest first. A phone from before release 51 has none kept yet, so it starts from the restaurant and
  // the cities it was last on.
  const RECENT_KEY = "gf-recent", RECENT_MAX = 4;
  function recents() {
    let ids = null;
    try { ids = JSON.parse(store.get(RECENT_KEY) || "null"); } catch (e) { /* damaged: start again */ }
    return Array.isArray(ids) ? ids : [...new Set([LAST_KEY, SEL_KEY, LAST_UK_CITY_KEY, LAST_CITY_KEY].map((k) => store.get(k)).filter(Boolean))];
  }
  const addRecent = (id) => store.set(RECENT_KEY, JSON.stringify([id, ...recents().filter((x) => x !== id)].slice(0, RECENT_MAX)));
  function renderHomeNear() {
    $("homeNear").innerHTML = data ? nearRowsHtml() : "";
    $("nearBtn").textContent = nearBusy ? "Near me…" : $("homeNear").innerHTML ? "All near me" : "Near me";
  }
  function renderHome() {
    // first visit: say what the app is, and that the cities are elsewhere
    if (!welcomeNow && !store.get(SEL_KEY) && !store.get(WELCOME_KEY)) { welcomeNow = true; store.set(WELCOME_KEY, "1"); }
    renderHomeNear();
    $("canHome").innerHTML = data ? CRAVINGS.map(([c, label]) => '<a href="#can/' + c + '">' + treat(c) + "<span>" + esc(label) + "</span></a>").join("") : "";
    $("canPart").hidden = !data;
    $("recent").innerHTML = recents().map((id) => (data && byId(id) ? chainRow(byId(id)) : cities[id] ? cityRow(id) : "")).join("");
    $("recentPart").hidden = !$("recent").innerHTML;
  }
  // What can I have?: the dishes for a craving across every chain, nearest first when the phone knows where it is, each chain
  // folded to a row of its own with the first (nearest) open. A dish opens in its own menu, where the cross-contact warning
  // and Show staff are, so this page is only a way in: it lists dishes with no gluten listed (or that need a change,
  // tagged so), and says that the Avoid list isn't part of it.
  // The treats, each drawn in an arch like a niche in a temple. None is a thing made with gluten: an egg, not toast
  const TREATS = {
    hot: "M11 21h21v11a7 7 0 0 1-7 7h-7a7 7 0 0 1-7-7zM32 24h2.5a4.5 4.5 0 0 1 0 9H32M17 15c-2-2.5 2-4 0-6.5M25 15c-2-2.5 2-4 0-6.5",
    cold: "M14 15h20l-2.5 25h-15zM15 24h18M25 24l4-16h5M20 29l4 1.5-1.5 4-4-1.5z",
    breakfast: "M12 25c-2.5-7 3-14 10-13 3 .5 4 2 7 2 6 0 10 5 9 11-.7 4-4 5-5 8-1.5 4-5 6-9 5-3-.8-4-3-6-5-2-2.5-5-4.5-6-8zM18.5 24.5a5.5 5.5 0 1 0 11 0 5.5 5.5 0 1 0-11 0",
    sweet: "M11 26h26c0 6-5 9-10 9h-6c-5 0-10-3-10-9zM24 35v5M18 40h12M14 26a6 6 0 0 1 5-8 6.5 6.5 0 0 1 11 0 6 6 0 0 1 4 8M24 14.5a2 2 0 1 0 0-4 2 2 0 1 0 0 4",
    meal: "M9 34h30M12 34a12 12 0 0 1 24 0M24 22v-2.5M22 17.5a2 2 0 1 0 4 0 2 2 0 1 0-4 0M12 39h24M17 31a7.5 7.5 0 0 1 4.5-5",
    snack: "M13 23c3 3 19 3 22 0l-3 17H16zM16 23.5V12h4v13M20 16V9h4v16M24 13h4v12M28 11h4v12.5",
    saved: "M24 10l4.2 8.7 9.5 1.3-6.9 6.6 1.6 9.5-8.4-4.5-8.4 4.5 1.6-9.5-6.9-6.6 9.5-1.3z",
  };
  const treat = (c) => TREATS[c] ? '<span class="arch" aria-hidden="true"><svg viewBox="0 0 48 48"><path d="' + TREATS[c] + '"/></svg></span>' : "";
  let canFor = null; // the craving the list on screen is for
  function renderCan() {
    $("canChips").className = crave ? "chips wrap" : "can-grid"; // the treats until one is chosen, then a row of chips over its dishes
    redraw($("canChips"), CRAVINGS.concat([OTHER]).map(([c, label]) => '<button type="button" data-can="' + c + '" aria-pressed="' + (c === crave) + '">' + (crave ? esc(label) : treat(c) + "<span>" + esc(label) + "</span>") + "</button>").join(""));
    // the last answer, whether from a tap or the look-around: each chain's nearest branch that's open, else one with no hours, else a closed one
    const near = osmChains().length && freshNear(), rank = (b) => openRank(b.hours);
    const at = new Map(near ? near.rows.map((x) => [x.rid, (x.all || [x]).slice().sort((a, b) => rank(a) - rank(b) || a.km - b.km)[0]]) : []);
    const rs = data.restaurants, closest = rs.filter((r) => at.has(r.id)).sort((a, b) => rank(at.get(a.id)) - rank(at.get(b.id)) || at.get(a.id).km - at.get(b.id).km);
    const gs = canGroups(closest.concat(chooserOrder(rs.filter((r) => !at.has(r.id)))), crave, kindOf);
    const where = (b) => (b ? [metres(b.km), openText(b.hours) || "hours not known", b.where] : []);
    const label = (CRAVINGS.concat([OTHER]).find((c) => c[0] === crave) || [])[1];
    const old = canUnmapped(rs);
    const dish = (r, i) => '<a class="row can-dish" href="#' + esc(itemRef(r, i)) + '"><span class="nm">' + esc(i.name) +
      "<small>" + esc(shortSection(i.section)) + (i.order === "modify" && i.note ? " · " + esc(i.note) : "") + '</small>' + tagLine(r, i) + "</span>" + chev + "</a>";
    const open = canFor === crave ? [...$("canList").querySelectorAll("details[open]")].map((d) => d.dataset.id) : null;
    canFor = crave;
    $("canList").innerHTML = !crave ? '<p class="empty">Choose what you fancy to see which chains have it.</p>'
      : gs.length ? gs.map((g, n) => '<details class="can-chain" data-id="' + esc(g.r.id) + '"' + ((open ? open.includes(g.r.id) : n === 0) ? " open" : "") + '><summary class="pick-opt">' + logoHtml(g.r.name, g.r.logo) + '<span class="po-main"><b>' + esc(g.r.name) +
          "</b><span>" + esc([...where(at.get(g.r.id)), plural(g.items.length, "dish", "dishes")].filter(Boolean).join(" · ")) + "</span></span>" +
          (isStale(g.r) ? '<span class="tag t-swap">Out of date</span>' : "") + chev + '</summary><div class="card">' + g.items.map((i) => dish(g.r, i)).join("") + "</div></details>").join("")
      : '<p class="empty">Nothing for "' + esc(label) + '" in the menus on this phone.</p>';
    $("canNote").textContent = !crave ? "" : "This page has only dishes with no gluten listed, or that need a change (tagged). Anything on a restaurant's Avoid list is left out. Open a dish for its restaurant's warnings, and tell staff when you order." +
      (near ? " Open places come first, then those with hours not known, then closed, from where you were " + fmtWhen(near.when) + ". Branches and hours are from OpenStreetMap, which may be out of date." : "") + (old.length ? " " + old.map((r) => r.name).join(", ") + (old.length === 1 ? " is" : " are") + " from before this page, so " + (old.length === 1 ? "it shows" : "they show") + " once the phone checks for new menus." : "");
    $("canNote").hidden = !crave;
    $("canNear").hidden = !crave || !osmChains().length;
  }
  // Near me on this page: one look, for this tap only. It doesn't switch the look-around on
  let canBusy = false;
  $("canNearBtn").addEventListener("click", async () => {
    if (canBusy) return;
    canBusy = true;
    const say = (t) => { $("canNearNote").textContent = t; };
    say("Finding your location…");
    try {
      const pos = await new Promise((ok, bad) => navigator.geolocation.getCurrentPosition(ok, bad, { timeout: 10000, maximumAge: 120000 }));
      const at = { lat: pos.coords.latitude, lon: pos.coords.longitude };
      store.set(NEAR_GRANTED, "1");
      const rows = inUK(at) ? await lookNear(at) : [];
      say(!inUK(at) ? "Near me covers the chains' UK branches, and you're outside the UK." : !rows ? NO_LIST
        : rows.length ? "" : "None of the app's chains is listed within 1 km of you.");
      if (rows && rows.length) toast("Places near you first");
      canFor = null; // the first (nearest) opens afresh
      if (page === "can") renderCan();
    } catch (e) { say("Couldn't get your location. Check Location Services for Safari in Settings."); }
    canBusy = false;
  });
  $("canChips").addEventListener("click", (e) => {
    const b = e.target.closest("[data-can]");
    if (!b) return;
    goTo("can/" + b.dataset.can, { replace: true });
    $("canChips").querySelector('[data-can="' + b.dataset.can + '"]').focus({ preventScroll: true }); // the same page, so the focus stays on the chip
  });
  // Compare chains: up to three, chosen in the address (#compare/a,b), each on a card with the same five rows. Their guides'
  // words are quoted, and what a guide leaves out is said. No score and no tick: the app hasn't been in anyone's kitchen
  const COMPARE_MAX = 3;
  const comparing = () => [...new Set((hashText().split("/")[1] || "").split(","))].filter((id) => byId(id)).slice(0, COMPARE_MAX);
  function renderCompare() {
    const on = comparing(), rs = data.restaurants.slice().sort((a, b) => a.name.localeCompare(b.name));
    redraw($("compareChips"), rs.map((r) => '<button type="button" data-compare="' + esc(r.id) + '" aria-pressed="' + on.includes(r.id) + '">' + logoHtml(r.name, r.logo) + esc(r.name) + "</button>").join(""));
    const quote = (n) => '<blockquote class="w-quote">' + esc(n.text) + (n.pages && n.pages.length ? "<cite>Guide page " + esc(n.pages[0]) + "</cite>" : "") + "</blockquote>";
    const none = "Its guide doesn't say.";
    const card = (r) => {
      const acc = accreditation(r), cc = crossContact(r), shared = r.avoid.filter((a) => a.tag === "Shared fryer").length;
      const rows = [["Accreditation", acc.length ? acc.map(quote).join("") : "Its guide doesn't say it has any."],
        ["Shared kitchen", cc ? quote(cc) : none],
        ["Fryer", shared ? "Its guide marks dishes that may be fried in oil also used for something containing gluten. " + plural(shared, "dish is", "dishes are") + " on the Avoid list for that." : none],
        ["Guide's age", esc((r.guide.version ? "Dated " + fmtDate(r.guide.version) + ". " : "") + (r.guide.validUntil ? (isStale(r) ? "It " + endText(r) + ", so it may be out of date." : "Next check due by " + fmtDate(r.guide.validUntil) + ".") : ""))],
        ["No gluten listed", esc(r.stats.food == null ? r.stats.items + " items" : "Food " + r.stats.food + " · Drinks " + (r.stats.drinks || 0))]];
      return '<section class="card cmp" data-id="' + esc(r.id) + '"><h2>' + esc(r.name) + "</h2><dl>" + rows.map(([t, d]) => "<div><dt>" + t + "</dt><dd>" + d + "</dd></div>").join("") +
        '</dl><a class="link-btn" href="#' + esc(r.id) + '">Open its menu &rsaquo;</a></section>';
    };
    $("compareList").innerHTML = on.length ? rs.filter((r) => on.includes(r.id)).map(card).join("") : '<p class="empty">Choose two or three chains above.</p>';
  }
  $("compareChips").addEventListener("click", (e) => {
    const b = e.target.closest("[data-compare]");
    if (!b) return;
    const id = b.dataset.compare, on = comparing(), next = on.includes(id) ? on.filter((x) => x !== id) : on.concat([id]);
    if (next.length > COMPARE_MAX) { toast("Three at most: tap one to take it out first"); return; }
    goTo("compare" + (next.length ? "/" + next.join(",") : ""), { replace: true });
    $("compareChips").querySelector('[data-compare="' + id + '"]').focus({ preventScroll: true });
  });
  // Saved: the favourites are the menus' own rows (renderList); under them, saved places in cities and every note
  function renderSaved() {
    const inCities = (k) => { const [head, ...name] = k.split("|"), c = head.startsWith("city:") && cities[head.slice(5)]; return c ? [head.slice(5), c.places.find((p) => p.name === name.join("|"))] : []; };
    // a place, or a whole restaurant, that has left the app is still counted, so it's named here with a way to let it go
    const gone = [...favs].filter((k) => (k.startsWith("city:") ? Object.keys(cities).length && !inCities(k)[1] : !byId(k.split("|")[0])));
    $("savedPlaces").innerHTML = [...favs].map(inCities).filter(([, p]) => p).map(([cid, p]) => placeRow(cid, p)).join("") +
      gone.map((k) => '<p class="pick-note"><b>' + esc(k.split("|").pop()) + '</b> (no longer in the app) <button type="button" class="link-btn" data-unfav="' + esc(k) + '">Remove from favourites</button></p>').join("");
    $("savedPlacesPart").hidden = !$("savedPlaces").innerHTML;
    $("savedNotes").innerHTML = Object.keys(notes).map((k) => {
      const [cid, p] = inCities(k), [rid, section, ...name] = k.split("|"), r = byId(rid);
      const i = r && r.items.concat(r.avoid).find((x) => x.section === section && x.name === name.join("|"));
      return p ? optHtml('button type="button" class="pick-opt" data-map-place="' + esc(p.name) + '" data-city="' + esc(cid) + '"', flagHtml(cities[cid]), p.name + ", " + cities[cid].name, notes[k], "") + "</button>"
        : i ? optHtml('a class="pick-opt" href="#' + esc(itemRef(r, i)) + '"', logoHtml(r.name, r.logo), i.name + " at " + r.name, notes[k], "") + "</a>"
        : '<p class="pick-note"><b>' + esc(k.split("|").pop()) + "</b> (no longer in the app): " + esc(notes[k]) + "</p>"; // kept, so it's never lost unseen
    }).join("");
    $("savedNotesPart").hidden = !$("savedNotes").innerHTML;
    renderDiary();
    renderTripPacks();
  }

  // The phone's time zone says where it is without asking for its location. Offered once per trip, and UK again on the way home.
  const TZ_KEY = "gf-tz-asked";
  const zoneOf = (c) => c.timeZone || "Europe/Berlin";
  function myZone() { try { return Intl.DateTimeFormat().resolvedOptions().timeZone || ""; } catch (e) { return ""; } }
  function renderTzOffer() {
    const el = $("tzOffer");
    el.hidden = true;
    el.innerHTML = "";
    const zone = myZone();
    if (!zone) return;
    const asked = store.get(TZ_KEY);
    const there = citiesIn(INTL).find((id) => zoneOf(cities[id]) === zone); // a UK city shares UK time, so it's never offered this way
    const btns = (yes) => '<p class="tz-btns"><button type="button" class="pill-btn" data-tz="yes">' + yes + '</button><button type="button" class="link-btn" data-tz="no">Not now</button></p>';
    if (sectionOf(region) !== INTL && there && asked !== zone) {
      el.innerHTML = "<p><b>You're on " + esc(cities[there].name) + " time.</b> Show " + esc(cities[there].name) + " places?</p>" + btns("Show " + esc(cities[there].name));
      el.dataset.to = there;
    } else if (city() && sectionOf(region) === INTL && !there && asked === zoneOf(city())) {
      el.innerHTML = "<p><b>You're back on UK time.</b> Show the UK menus?</p>" + btns("Show UK menus");
      el.dataset.to = "places";
    } else {
      // home again (Home opened on a time zone with no city here): that trip is over, so the next one is offered afresh
      if (page === "home" && !there && asked && asked !== zone && Object.keys(cities).length) store.set(TZ_KEY, zone);
      return;
    }
    el.hidden = !["home", "menu", "city"].includes(page);
  }
  $("tzOffer").addEventListener("click", (e) => {
    const b = e.target.closest("[data-tz]");
    if (!b) return;
    store.set(TZ_KEY, myZone());
    const to = $("tzOffer").dataset.to;
    $("tzOffer").hidden = true;
    if (b.dataset.tz === "yes") goTo(to, to === "places" ? { view: { sec: UK } } : {});
  });
  // what a search found, said once for VoiceOver (the lists themselves aren't read out as they're redrawn)
  function sayCount(listId) {
    const n = $(listId).querySelectorAll(".row").length, none = $(listId).querySelector(".empty");
    $("resultCount").textContent = !$("q").value.trim() ? "" : n ? n + (n === 1 ? " match" : " matches") : none ? none.textContent : "No matches";
  }
  function renderMenu() { renderFilters(); renderStatus(); renderList(); }
  let drawnDay = today(); // the day the page was drawn, which decides whether a guide is out of date
  function render() {
    drawnDay = today();
    // the restaurant or city on screen isn't in the app any more (newer data came in under it)
    if ((page === "menu" && selected !== ALL && data && !byId(selected)) || (page === "city" && !city() && !waiting)) { goTo("", { replace: true }); return; }
    syncSearching();
    renderHeader();
    renderTzOffer();
    renderOrderBar();
    renderUsuals();
    if (data) renderSources();
    if (page === "home") renderHome();
    else if (page === "places") renderPlaces();
    else if (page === "settings") renderLastChecked();
    else if (page === "city") renderCity();
    else if (page === "saved" && data) renderSaved();
    else if (page === "can" && data) renderCan();
    else if (page === "compare" && data) renderCompare();
    $("pickWelcome").hidden = page !== "home" || !welcomeNow;
    if (!data || !["home", "menu", "saved"].includes(page)) return;
    renderBanners();
    renderWarnCount();
    renderMenu();
  }

  // The app is looked at again on another day: a guide may have gone out of date since. A row being read stays open, so
  // there only the header and the banners are drawn again
  function newDay() {
    if (menuRows().some((d) => d.open)) {
      drawnDay = today();
      renderHeader();
      if (data && ["home", "menu", "saved"].includes(page)) renderBanners();
    } else render();
    recheckSheets(); // a staff card that's showing says it too
  }

  // ---------- pages, their addresses, and Back ----------
  // Every page is an entry in the phone's history with an address of its own: #places, #map, #saved, #settings, #all (All
  // restaurants), #<restaurant> and #<city>; Home has none. So the Back button, and the swipe back on an iPhone, go to the
  // page before, and find it as it was left: its scroll, search, filters and open rows are kept in its history entry
  // ("view"). "at" is this entry's place in the history, which tells Back from a new link.
  let at = 0;
  let waiting = false; // the address has a word nothing on this phone knows yet (settle() decides once the data is here)
  const menuRows = () => [...document.querySelectorAll("#list .row, #avoid .row, #cityList .row")];
  const rowId = (d) => d.dataset.slug || d.dataset.place;
  const viewNow = () => ({ y: window.scrollY, q: $("q").value, filter, cityFilter, nearSort, mapOn, sec: placesSec, avoid: avoidUser,
    open: menuRows().flatMap((d, n) => (d.open ? [[n, rowId(d)]] : [])) });
  const keepView = () => history.replaceState({ depth: at, view: viewNow() }, "");
  // Go to a page: "" is Home, otherwise the address without its #. The same page again starts afresh, without a second entry.
  function goTo(h, opts = {}) {
    if (h === "home") h = "";
    closeSheets();
    keepView();
    const url = h ? "#" + h : location.pathname;
    if (opts.replace || h === hashText()) history.replaceState({ depth: at }, "", url);
    else history.pushState({ depth: ++at }, "", url);
    show(h, opts.view);
    focusTitle();
  }
  // VoiceOver and the keyboard start at the new page's name (its heading isn't a control, so nothing shows)
  let tapped = null; // the control last tapped on this page, for openDialog: a sheet a link opens isn't its doing
  const focusTitle = () => { tapped = null; $("pickName").focus({ preventScroll: true }); };
  function show(h, view) {
    view = view || {};
    const [id, item] = h.split("/");
    const rid = id === ALL || (data && byId(id)) ? id : "";
    if (page === "map" && id !== "map") closeLiveMap();
    page = !id ? "home" : Object.keys(TITLES).includes(id) ? id : rid ? "menu" : "city"; // any other word is a city until settle() says not
    region = page === "city" ? id : UK;
    selected = rid || ALL;
    crave = page === "can" && CRAVINGS.concat([OTHER]).some((c) => c[0] === item) ? item : "";
    waiting = page === "city" && !city();
    if (page === "menu") {
      store.set(REGION_KEY, UK);
      store.set(SEL_KEY, rid);
      if (rid !== ALL) { store.set(LAST_KEY, rid); sawRestaurant(rid); addRecent(rid); }
    } else if (city()) {
      store.set(REGION_KEY, region);
      store.set(lastKeyOf(sectionOf(region)), region);
      addRecent(region);
    }
    placesSec = view.sec || (page === "menu" ? UK : city() ? sectionOf(region) : placesSec);
    filter = page === "saved" ? { kind: "fav" } : view.filter || { kind: "all" };
    cityFilter = view.cityFilter || "all";
    nearSort = !!view.nearSort && !!here; // after a reload the app no longer knows where you are
    dropMap();
    mapOn = !!view.mapOn;
    avoidUser = view.avoid === undefined ? null : view.avoid;
    $("q").value = view.q || "";
    topEl.classList.remove("collapsed");
    ["list", "avoid", "cityList"].forEach((id) => { $(id).innerHTML = ""; }); // the last page's rows, open ones included, go with it
    render();
    reserve(); // the header is this page's height now, so the scroll below lands right
    const rows = menuRows();
    (view.open || []).forEach(([n, key]) => { if (rows[n] && rowId(rows[n]) === key) rows[n].open = true; });
    lastY = view.y || 0;
    window.scrollTo(0, lastY);
    if (page === "map") openLiveMap();
    if (item && rid) openItem(byId(rid), item);
  }
  // The data an unknown address was waiting for is here: it's a restaurant or a city after all, or else it's Home
  function settle() {
    if (!waiting) return;
    const h = hashText(), id = h.split("/")[0];
    if ((data && byId(id)) || cities[id] || kept[id]) show(h, (history.state || {}).view);
    else if (data && importReady.data && importReady.cities) goTo("", { replace: true });
  }
  // Back, Forward, or a new address typed or sent by a notification
  function arrive(e) {
    const s = history.state, known = !!s && Number.isInteger(s.depth);
    // here already: only a sheet was closed. Or the second event of one Back ("popstate" has dealt with it, then comes
    // "hashchange"), which would otherwise act on a page the sheet's close is already on its way back from
    if (known && (s.depth === at || e.type === "hashchange")) return;
    const sheet = topSheet();
    if (known && sheet) { // Back closes the sheet in front (a card staff are reading, say) and leaves the page where it is
      sheet.close();
      history.go(at - s.depth);
      return;
    }
    closeSheets();
    let h = hashText();
    const asked = /^(favs|request)=/.test(h) ? h : "";
    if (asked) h = "";
    if (known) at = s.depth; else history.replaceState({ depth: ++at }, "", h ? "#" + h : location.pathname);
    show(h, known && s.view);
    settle(); // with everything loaded already, a word nothing knows is Home at once
    focusTitle();
    if (asked.startsWith("favs=")) { importCode = asked.slice(5); maybeImport(); } else if (asked) openRequestFrom(asked.slice(8));
  }
  window.addEventListener("popstate", arrive);
  window.addEventListener("hashchange", arrive);
  window.addEventListener("pagehide", keepView); // a reload comes back to the same place
  if ("scrollRestoration" in history) history.scrollRestoration = "manual"; // the page is drawn after the browser would have scrolled it
  $("backBtn").addEventListener("click", () => { if (at > 0) history.back(); else goTo(page === "settings" ? "" : "places", { replace: true }); });
  document.addEventListener("click", (e) => {
    const a = e.target.closest('a[href^="#"]');
    if (!a || e.defaultPrevented || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    e.preventDefault();
    goTo(a.getAttribute("href").slice(1));
  });

  // ---------- the sections: Chains, UK cities, Abroad. A city is a hand-checked list of places (cities.json), not menus ----------
  const LAST_CITY_KEY = "gf-last-city", LAST_UK_CITY_KEY = "gf-last-uk-city";
  const isUKCity = (c) => !!c && c.group === "uk";
  const sectionOf = (id) => (id === UK ? UK : isUKCity(cities[id] || kept[id]) ? UKC : INTL);
  const citiesIn = (s) => Object.keys(cities).filter((id) => sectionOf(id) === s);
  const lastKeyOf = (s) => (s === UKC ? LAST_UK_CITY_KEY : LAST_CITY_KEY);
  const SECTIONS = [[UK, "Chains"], [UKC, "UK cities"], [INTL, "Abroad"]]; // short, so each fits one line with Larger Text
  $("region").addEventListener("click", (e) => {
    const b = e.target.closest("[data-region]");
    if (!b) return;
    placesSec = b.dataset.region;
    $("q").value = "";
    syncSearching();
    renderPlaces();
    window.scrollTo({ top: 0 });
  });

  const mapLink = (p, l) => "https://maps.apple.com/?q=" + encodeURIComponent(p.name) + "&address=" + encodeURIComponent(l.address);
  const cityStale = (c) => new Date(c.checked + "T12:00:00Z").getTime() + (c.recheckDays || 90) * 864e5 < Date.now();
  // a city may have no place that meets the app's bar: it then carries "none", a sentence shown where the places would be
  const placeCount = (c) => (!c.places.length ? "No places" : c.places.length + (c.places.length === 1 ? " place" : " places"));
  // (this line's "checked" is the city list's own date, so offline it keeps the plain tag, without the menus' date)
  const cityLine = (c) => placeCount(c) + " · checked " + fmtDate(c.checked) + (offlineNow ? " · Offline: saved copy" : "");
  function renderCity() {
    const c = city();
    if (!c) { // an address still waiting for the cities or the menus
      ["chips", "cityStale", "cityStrip", "cityIntroBox"].forEach((id) => { $(id).hidden = true; });
      $("cityFoot").innerHTML = "";
      $("cityList").innerHTML = '<p class="empty" role="status">Loading…</p>';
      return;
    }
    syncSearching();
    // The row, in the order it's wanted: abroad, the language card first; then All, Open near me (still open today,
    // nearest first: one chip, where three overlapped), Favourites (the name the menus use), the sections when there's
    // more than one, and the city's own map last. A city with a few places needs no filters, so only its card shows.
    const few = c.places.length < 4;
    const secs = c.sections.filter((s) => c.places.some((p) => p.section === s));
    const chips = few ? [] : [["all", "All"], ["fav", "★ Favourites"]].concat(secs.length > 1 ? secs.map((s) => [s, s]) : []);
    if (cityFilter !== "open" && !chips.some(([v]) => v === cityFilter)) cityFilter = "all";
    const card = phrases[c.language];
    // with the look-around on and the phone inside the city, the chip names the nearest place still open today (no network needed)
    const now0 = cityNow(c);
    const nearest = nearAuto && here && inBounds(c, here) ? c.places.filter((p) => stillOpen(p, now0)).sort((a, b) => placeKm(a) - placeKm(b))[0] : null;
    const chip = ([v, l]) => chipHtml(["all", "fav"].includes(v) ? v : "section", ["all", "fav"].includes(v) ? "" : v, l, v === cityFilter && !(v === "all" && nearSort));
    $("chips").innerHTML = (card ? '<button type="button" data-card>' + esc(card.language) + " card</button>" : "") +
      (few ? "" : chip(chips[0]) + '<button type="button" data-nearopen aria-pressed="' + (cityFilter === "open") + '">' +
        (nearest ? "Open near: " + esc(nearest.name) + " " + placeKm(nearest).toFixed(1) + " km ›" : "Open near me") + "</button>" +
        chips.slice(1).map(chip).join("") + '<button type="button" data-map aria-pressed="' + mapOn + '">Map</button>');
    $("chips").hidden = !$("chips").innerHTML;
    const n = (claim) => c.places.filter((p) => p.claim === claim).length;
    // a UK city's places were found through guides and listings rather than a coeliac society's list
    const uk = isUKCity(c);
    // with no place to show there are no tags to explain: only Before you go is left of the introduction
    const noPlaces = !c.places.length;
    $("cityIntroLine").hidden = noPlaces;
    $("cityTagsMore").hidden = noPlaces;
    $("cityIntroLine").innerHTML = "<b>Tags say who calls a place gluten free</b>, not the app. Tell staff you're coeliac.";
    // the wording follows the count: one place "says so itself", several "say so themselves"
    const one = (claim) => n(claim) === 1, solo = c.places.length === 1;
    $("cityIntro").innerHTML = noPlaces ? "" : "<b>" + (solo ? "The place's tag says who calls it gluten free." : "Each place's tag says who calls it gluten free.") + "</b> " +
      [n("place-all") && n("place-all") + (one("place-all") ? " says so itself" : " say so themselves"),
        n("list-all") && n("list-all") + (uk
          ? (one("list-all") ? " is called all gluten free by a coeliac listing. It has no website of its own, only social media or a market page, so the app couldn't check what it says itself"
            : " are called all gluten free by a coeliac listing. They have no website of their own, only social media or a market page, so the app couldn't check what they say themselves")
          : (one("list-all") ? " is listed as all gluten free on the coeliac society's list but doesn't say so on its own website"
            : " are listed as all gluten free on the coeliac society's list but don't say so on their own websites")),
        n("place-part") && n("place-part") + (one("place-part") ? " says only part of its range is" : " say only part of their range is"),
        n("separate") && n("separate") + (one("separate") ? " says it makes gluten free food in a separate kitchen" : " say they make gluten free food in a separate kitchen")]
        .filter(Boolean).join("; ") + (solo ? ". That's its claim, not the app's. " + (uk ? "It was found through " : "It comes from the list kept by ")
          : ". That's their claim, not the app's. " + (uk ? "They were found through " : "They come from the list kept by ")) +
      // who keeps a list is a name ("My Gluten Free Guide"), not the app's words, so it's marked as quoted
      listOr([c.list, ...(c.also || [])].map((a) => "<span data-quote>" + esc(a.by) + "</span>"), "and") +
      ", checked against each place's own website" + (uk ? " where it has one" : "") + " on " + esc(fmtDate(c.checked)) + ". Nobody from this app has seen " + (solo ? "its kitchen" : "their kitchens") + ", so tell staff you have coeliac disease.";
    $("cityStale").hidden = !(cityStale(c) || kept[region]);
    $("cityStale").innerHTML = kept[region] ? "<p><b>This is your trip pack, kept " + esc(fmtDate((trips[region] || {}).saved)) + ".</b> The city is no longer on the app's list, so its places may have closed or changed. Check each place's own website before you go.</p>"
      : cityStale(c) ? "<p><b>This list may be out of date.</b> It was checked on " + esc(fmtDate(c.checked)) +
      ". Places open, close and change, so check before you go.</p>" : "";
    $("cityTipsLabel").textContent = "Before you go (" + c.tips.length + ")";
    $("cityTips").innerHTML = tipsHtml(c.tips);
    // after the first visit the introduction folds into one line, as a restaurant's tips do, with its full wording one tap away
    const full = noPlaces || introFull(region); // nothing to fold away when only the tips are there
    $("cityIntroBox").hidden = !full;
    $("cityStrip").hidden = full;
    $("cityStripCount").textContent = "(" + c.tips.length + ")";
    const source = (a) => (safeUrl(a.url) ? '<a href="' + esc(safeUrl(a.url)) + '" target="_blank" rel="noopener" data-quote>' + esc(a.name) + "</a>" : "<span data-quote>" + esc(a.name) + "</span>") + ", kept by <span data-quote>" + esc(a.by) + "</span>";
    $("cityFoot").innerHTML = "<p><b>Sources:</b> " + [c.list, ...(c.also || [])].map(source).join("; ") +
      (noPlaces ? ". Checked " : "; and each place's own website. Checked ") + esc(fmtDate(c.checked)) + ".</p>" +
      (c.footNotes || []).map((n) => "<p>" + esc(n) + "</p>").join("") + '<p><button type="button" class="link-btn" data-sharepage>Share this page</button> <button type="button" class="link-btn" data-trip="' + esc(region) + '">' + esc(tripLabel(region)) + "</button></p>";
    renderCityList();
  }
  const tripLabel = (id) => (trips[id] ? "Remove the " + (cities[id] || kept[id]).name + " trip pack" : "Keep " + cities[id].name + " for the trip");
  // Who says it's gluten free: the place itself, only the coeliac society's list, or the place for part of its range
  const CLAIM_TAGS = { "place-all": "Says all gluten free", "list-all": "Listed as all gluten free", separate: "Separate kitchen" };
  // Opening hours come from each place's website: hours[0..6] = Monday..Sunday, "" = closed, no hours = not known.
  // "Today" is the city's day (cities.json timeZone), wherever the phone is.
  const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
  function cityNow(c) {
    const parts = Object.fromEntries(new Intl.DateTimeFormat("en-GB", { timeZone: c.timeZone || "Europe/Berlin", weekday: "short", hour: "2-digit", minute: "2-digit", hourCycle: "h23" })
      .formatToParts(new Date()).map((x) => [x.type, x.value]));
    return { day: DAYS.indexOf(parts.weekday), min: +parts.hour * 60 + +parts.minute };
  }
  // "09:30–14:30" (perhaps with a note after it) -> [570, 870]; "" -> null
  const span = (h) => { const m = (h || "").match(/(\d{1,2}):(\d{2})\s*[–-]\s*(\d{1,2}):(\d{2})/); return m ? [m[1] * 60 + +m[2], m[3] * 60 + +m[4]] : null; };
  const hhmm = (n) => String(Math.floor(n / 60)).padStart(2, "0") + ":" + String(n % 60).padStart(2, "0");
  // still open today: open now, or opening later today
  // The branches that matter: the nearest one when sorting by distance, otherwise all of them. Worked out once per
  // render (placeBranches), since sorting by distance per place per line adds up.
  const branches = (p) => (nearSort && here ? [p.locations.slice().sort((a, b) => kmTo(a, here) - kmTo(b, here))[0]] : p.locations);
  // A branch's day is: a span [open, close] (close = when the kitchen stops, if earlier), "closed", or unknown (no hours, or null).
  // every range in a day: "12:00–14:30, 17:00–21:30" (a break for the afternoon) -> [[720, 870], [1020, 1290]]
  const spans = (h) => [...String(h || "").matchAll(/(\d{1,2}):(\d{2})\s*[–-]\s*(\d{1,2}):(\d{2})/g)].map((m) => [m[1] * 60 + +m[2], m[3] * 60 + +m[4]]);
  // On a day with a break, the range that matters at that minute: the one open now, else the next, else the last.
  function branchToday(l, day, min) {
    if (!l.hours || l.hours[day] == null) return { unknown: true };
    const ss = spans(l.hours[day]);
    if (!ss.length) return { closed: true };
    const s = ss.find(([o, c]) => o <= min && min < c) || ss.find(([o]) => o > min) || ss[ss.length - 1];
    const kitchen = span("00:00–" + (l.kitchenCloses || "24:00"));
    return { open: s[0], close: Math.min(s[1], kitchen[1]), kitchen: !!l.kitchenCloses && kitchen[1] < s[1], door: s[1] };
  }
  // now: { day, min } from cityNow(c), worked out once for a whole render; ls: the place's branches, likewise
  // (a place not confirmed open never counts as open)
  const stillOpen = (p, now, ls) => p.status === "confirmed" && (ls || branches(p)).some((l) => { const b = branchToday(l, now.day, now.min); return b.close > now.min; });
  function todayLine(p, now, ls) {
    const { day, min } = now;
    ls = ls || branches(p);
    const bs = ls.map((l) => ({ l, ...branchToday(l, day, min) }));
    if (bs.every((b) => b.unknown)) return "";
    const where = (list) => (ls.length > 1 && list.length < ls.length ? " at " + listOr([...new Set(list.map((b) => b.l.area))]) : "");
    const openNow = bs.filter((b) => b.open <= min && min < b.close);
    const until = Math.max(...openNow.map((b) => b.close));
    const sure = p.status === "confirmed"; // if not, its hours are only what its website lists
    if (openNow.length) return (sure ? "Open now" : "Listed as open now") + where(openNow) + ", " + (openNow.some((b) => b.kitchen) ? "kitchen until " : "until ") + (until >= 1440 ? "midnight" : hhmm(until));
    const later = bs.filter((b) => b.open > min);
    if (later.length) return (sure ? "Opens at " : "Listed to open at ") + hhmm(Math.min(...later.map((b) => b.open))) + where(later);
    if (bs.some((b) => b.open != null && b.kitchen && min < b.door)) return "Kitchen closed";
    if (bs.some((b) => b.open != null)) return "Closed now";
    return bs.some((b) => b.unknown) ? "" : "Closed today";
  }
  const notOpenNow = (line) => /^(Closed|Kitchen closed|Listed)/.test(line); // not in green
  function weekText(hours) {
    const out = [];
    for (let i = 0; i < 7;) {
      let j = i;
      while (j < 6 && hours[j + 1] === hours[i]) j++;
      // a day with a break reads "12:00–14:30 and 17:00–21:30", so the commas are only between days
      out.push((i === j ? DAYS[i] : DAYS[i] + "–" + DAYS[j]) + " " + (hours[i] == null ? "not known" : (hours[i] || "closed").replace(/(\d:\d\d),\s*(?=\d{1,2}:\d\d)/g, "$1 and ")));
      i = j + 1;
    }
    return out.join(", ");
  }
  // distance in km, near enough for "nearest first" within a city
  const kmTo = (l, at) => Math.hypot((l.lat - at.lat) * 111.2, (l.lon - at.lon) * 111.2 * Math.cos(at.lat * Math.PI / 180));
  const placeKm = (p) => Math.min(...p.locations.map((l) => kmTo(l, here)));
  const placeFav = (p) => "city:" + region + "|" + p.name;
  function placeHtml(c, p, now) {
    const ls = branches(p);
    const subs = [esc(p.type), esc([...new Set(p.locations.map((l) => l.area))].join(", "))];
    if (nearSort && here) subs.unshift(placeKm(p).toFixed(1) + " km" + (p.locations.length > 1 ? " (" + esc(ls[0].area) + ")" : ""));
    const today = todayLine(p, now, ls);
    if (today) subs.push('<span class="today' + (notOpenNow(today) ? " shut" : "") + '">' + esc(today) + "</span>");
    if (p.caution) subs.push('<span class="chg">' + esc(p.flag) + "</span>");
    if (p.status !== "confirmed") subs.push('<span class="chg bad">Opening not confirmed</span>');
    const out = [];
    // data-quote marks someone else's words, which ui_check.py doesn't hold to the app's own wording rules
    if (p.says) {
      out.push('<blockquote class="w-quote" lang="' + esc(p.says.lang) + '">' + esc(p.says.text) + '<cite lang="en-GB">Its website</cite></blockquote>');
      if (p.says.en) out.push("<div data-quote><b>In English:</b> " + esc(p.says.en) + ' <span class="muted">(the app\'s translation)</span></div>');
    }
    // abroad the list is in its own language, so the line here is the app's English for the list's entry, and says so
    if (p.listed) out.push("<div data-quote><b>" + (p.listedBy ? "From " + esc(p.listedBy) + ":" : "From the coeliac society's list:") + "</b> " + esc(p.listed) +
      (c.language && c.language !== "en" ? ' <span class="muted">(in English, by the app)</span>' : "") + "</div>");
    if (p.caution) out.push('<div class="chg-note"><b>Note from this app:</b> ' + esc(p.caution) + "</div>");
    if (p.status !== "confirmed") out.push('<div class="chg-note bad"><b>Not confirmed open.</b> ' + esc(p.statusNote || "") + "</div>");
    (p.notes || []).forEach((n) => out.push("<div>" + esc(n) + "</div>"));
    out.push('<ul class="locs">' + p.locations.map((l) => '<li><a href="' + esc(mapLink(p, l)) + '" target="_blank" rel="noopener">' + esc(l.address) + "</a>" +
      "<span>" + esc([l.area, l.note].filter(Boolean).join(" · ")) + "</span>" +
      "<span>" + (l.hours ? "<b>Hours:</b> " + esc(weekText(l.hours)) + (l.kitchenCloses ? ". Kitchen closes at " + esc(l.kitchenCloses) : "") +
        (l.hoursNote ? ". " + esc(l.hoursNote) : "") + " (from its website, " + esc(fmtDate(p.checked || c.checked)) + ")"
        : "<b>Hours not known.</b> Check its website before going.") + "</span></li>").join("") + "</ul>");
    out.push(noteBox(placeFav(p))); // after where and when, the things needed to go there
    out.push('<div class="detail-more"><button type="button" class="link-btn" data-wrong-place="' + esc(p.name) + '">Something wrong?</button></div>');
    const social = /instagram\.com/.test(p.url) ? "Instagram" : /facebook\.com/.test(p.url) ? "Facebook" : "Website";
    out.push('<div class="place-links">' + (safeUrl(p.url) ? '<a href="' + esc(safeUrl(p.url)) + '" target="_blank" rel="noopener">' + social + "</a>" : "") +
      (safeUrl(p.listPage) ? '<a href="' + esc(safeUrl(p.listPage)) + '" target="_blank" rel="noopener">' + (isUKCity(c) ? "Its listing" : "Coeliac society's entry") + "</a>" : "") +
      '<button type="button" class="fav-btn" data-fav="' + esc(placeFav(p)) + '" aria-pressed="' + favs.has(placeFav(p)) + '">' + (favs.has(placeFav(p)) ? "★ Saved" : "☆ Save") + "</button></div>");
    // green only when the place itself says everything is gluten free and the app has nothing to add
    // amber is for items that need a change; here it marks a place the app has a caution about, and the rest are plain
    const cls = p.claim === "place-all" && !p.caution ? "t-asis" : p.caution ? "t-swap" : "t-info";
    // an amber tag says why it's amber: the claim, then that there's something to ask (the row's bold flag says what)
    const label = (p.claimLabel || CLAIM_TAGS[p.claim]) + (p.caution ? " · ask" : "");
    const star = favs.has(placeFav(p)) ? '<span class="star"><span aria-hidden="true">★</span><span class="vh">Favourite, </span></span>' : "";
    return '<details class="row" data-place="' + esc(p.name) + '"><summary><span class="nm">' + star + noteMark(placeFav(p)) + esc(p.name) + "<small>" + subs.join(" · ") + '</small><span class="tag ' + cls + '">' +
      esc(label) + "</span></span>" + chev + '</summary><div class="detail">' + out.join("") + "</div></details>";
  }
  // search what a place is and where it is, not street names or notes ("Sonntag" shouldn't find Sonntagstraße)
  const placeText = (p) => ({ name: [p.name, p.type, p.listed, p.flag, p.caution, p.says && p.says.text, p.says && p.says.en,
    p.locations.map((l) => l.area).join(" ")].filter(Boolean).join(" ") });
  function renderCityList() {
    const c = city();
    if (!c) return;
    const ts = terms($("q").value.trim());
    const now = cityNow(c); // once for the whole list, not once per place
    const places = c.places.filter((p) => matches(placeText(p), ts) && (cityFilter === "all" || (cityFilter === "open" ? stillOpen(p, now)
      : cityFilter === "fav" ? favs.has(placeFav(p)) : p.section === cityFilter)));
    let html = "";
    if (nearSort && here && places.length) {
      const near = places.slice().sort((a, b) => placeKm(a) - placeKm(b));
      html = '<h2 class="group-h">Nearest first<small>' + near.length + "</small></h2>" + '<div class="card">' + near.map((p) => placeHtml(c, p, now)).join("") + "</div>";
    } else for (const s of c.sections) {
      const inSec = places.filter((p) => p.section === s);
      if (!inSec.length) continue;
      html += '<h2 class="group-h">' + esc(s) + "<small>" + inSec.length + "</small></h2>" + '<div class="card">' + inSec.map((p) => placeHtml(c, p, now)).join("") + "</div>";
    }
    html += chainsHere(c, ts);
    // a city with no place that meets the bar: its sentence where the places would be, and the list it was checked against
    const none = !c.places.length && !$("q").value.trim() ? '<p class="empty city-none">' + esc(c.none || "No places to show here.") + "</p>" +
      (safeUrl(c.list.url) ? '<p class="empty-links"><a href="' + esc(safeUrl(c.list.url)) + '" target="_blank" rel="noopener" class="link-btn" data-quote>' + esc(c.list.name) + "</a></p>" : "") : "";
    const unknown = c.places.filter((p) => p.status !== "confirmed" || !p.locations.some((l) => l.hours)).length;
    const empty = cityFilter === "fav" ? "No favourites here yet. Open a place and tap ☆ Save."
      : cityFilter === "open" ? "None of the places with known hours are open for the rest of today."
      : 'No places match "' + esc($("q").value.trim()) + '".';
    const mapHtml = mapOn ? '<div id="cityMap" class="city-map" role="region" aria-label="Map of the places"></div><p class="muted map-note">' +
      (offlineNow ? "The map needs signal for its background; the pins still show. " : "") + "Green: says all gluten free. Amber: something to ask about. Grey: the rest. Tap a pin, then Open.</p>" : "";
    $("cityList").innerHTML = mapHtml + (cityFilter === "fav" ? favShareBar() : "") + none + (html || (none ? "" : '<p class="empty">' + empty + "</p>" + (cityFilter === "all" ? emptyExtras($("q").value) : ""))) +
      (cityFilter === "open" && unknown ? '<p class="muted">' + unknown + (unknown === 1 ? " place isn't shown: its hours or opening aren't confirmed.</p>" : " places aren't shown: their hours or opening aren't confirmed.</p>") : "");
    sayCount("cityList");
    if (mapOn) drawMap(c, places); else dropMap();
  }
  // A UK city also holds the app's chains: one row each, with how many of its branches are in the city's area (the
  // branch list, so offline too), and its menu one tap away. The area is the city's bounds, a box, hence "in and around".
  let chainsTriedAt = 0;
  function chainsHere(c, ts) {
    if (!isUKCity(c) || cityFilter !== "all" || !data) return "";
    if (!branchList) { // tried at most every half minute, not on every keystroke while there's no list to have
      if (Date.now() - chainsTriedAt > 30000) { chainsTriedAt = Date.now(); loadBranches().then((l) => { if (l && city() === c) renderCityList(); }); }
      return "";
    }
    const count = new Map();
    for (const x of branchList.b) {
      if (!inBox(x, c.bounds.lat[0], c.bounds.lon[0], c.bounds.lat[1], c.bounds.lon[1])) continue;
      const b = branchOf(branchList, x);
      if (b) count.set(b.rid, (count.get(b.rid) || 0) + 1);
    }
    const rows = [...count].map(([rid, n]) => ({ r: byId(rid), n })).filter((x) => x.r && matches({ name: x.r.name + " " + (x.r.type || "") }, ts))
      .sort((a, b) => a.r.name.localeCompare(b.r.name));
    if (!rows.length) return "";
    return '<h2 class="group-h">The app\'s chains here<small>' + rows.length + '</small></h2><div class="pick-list chains-here">' +
      rows.map(({ r, n }) => '<button type="button" class="pick-opt" data-chain="' + esc(r.id) + '">' + logoHtml(r.name, r.logo) + '<span class="po-main"><b>' + esc(r.name) +
        "</b><span>" + n + (n === 1 ? " branch" : " branches") + " in and around " + esc(c.name) + '</span></span><span class="po-meta">Menu &rsaquo;</span></button>').join("") +
      '</div><p class="muted">Branches from OpenStreetMap, which doesn\'t list every one. Each chain\'s menu, from its allergen guide, is under Places.</p>';
  }
  // ---------- a map of the city's places: Leaflet with OpenStreetMap's tiles, loaded only while the map is open ----------
  // The tiles are fetched while looking and never saved (the tile provider's rules forbid keeping them), so the list
  // keeps working offline and the map shows its pins on a blank background.
  let mapOn = false, leafletMap = null, leafletLoading = null;
  function loadLeaflet() {
    if (window.L) return Promise.resolve();
    if (leafletLoading) return leafletLoading;
    leafletLoading = new Promise((ok, bad) => {
      const css = document.createElement("link");
      css.rel = "stylesheet";
      css.href = "vendor/leaflet/leaflet.css";
      document.head.appendChild(css);
      const s = document.createElement("script");
      s.src = "vendor/leaflet/leaflet.js";
      s.onload = ok;
      s.onerror = () => { leafletLoading = null; bad(new Error("the map code didn't load")); };
      document.head.appendChild(s);
    });
    return leafletLoading;
  }
  function dropMap() { if (leafletMap) { leafletMap.remove(); leafletMap = null; } }
  // pins take the row's colours: green for a place's own all-gluten-free claim with nothing to add, amber for a caution
  const pinColour = (p) => getComputedStyle(document.documentElement).getPropertyValue(p.claim === "place-all" && !p.caution ? "--ok" : p.caution ? "--warn" : "--mute").trim();
  async function drawMap(c, places) {
    dropMap();
    try { await loadLeaflet(); } catch (e) { toast("The map couldn't load. Check your signal and try again."); return; }
    const el = $("cityMap");
    if (!el || !mapOn || leafletMap) return;
    const map = L.map(el, { scrollWheelZoom: false });
    leafletMap = map;
    L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 19,
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap</a> contributors' }).on("tileerror", streetsMissing).addTo(map);
    const pts = [];
    for (const p of places) {
      for (const l of p.locations) {
        if (l.lat == null || l.lon == null) continue;
        pts.push([l.lat, l.lon]);
        // the same pin as the map page's: a dot inside a clear circle the size of a fingertip
        addPin(map, [l.lat, l.lon], pinColour(p), "pin-place", "<b>" + esc(p.name) + "</b><br>" + esc(l.area) + '<br><button type="button" class="link-btn" data-place-open="' + esc(p.name) + '">Open &rsaquo;</button>', CITY_POPUP);
      }
    }
    if (here && nearSort) addPin(map, [here.lat, here.lon], "#1e6fd9", "pin-you", "You are here", CITY_POPUP);
    if (pts.length) map.fitBounds(pts, { padding: [24, 24], maxZoom: 15 });
    else map.setView([(c.bounds.lat[0] + c.bounds.lat[1]) / 2, (c.bounds.lon[0] + c.bounds.lon[1]) / 2], 11);
  }
  function openPlaceRow(name) {
    const row = [...document.querySelectorAll("#cityList .row")].find((d) => d.dataset.place === name);
    if (!row) return;
    if (leafletMap) leafletMap.closePopup();
    row.open = true;
    window.scrollTo({ top: Math.max(0, row.getBoundingClientRect().top + window.scrollY - topEl.offsetHeight - 12) });
  }
  // "Open near me": still open today, nearest first, in one tap; a second tap turns both off, also when there was no
  // location and it's showing only what's open today
  function toggleNearOpen() {
    if (cityFilter === "open") { nearSort = false; cityFilter = "all"; renderCity(); return; }
    cityFilter = "open";
    if (nearSort) { renderCity(); window.scrollTo({ top: 0 }); return; }
    if (!navigator.geolocation) { renderCity(); toast("This browser can't share a location with the app."); return; }
    navigator.geolocation.getCurrentPosition((pos) => {
      here = { lat: pos.coords.latitude, lon: pos.coords.longitude };
      nearSort = true;
      renderCity();
      window.scrollTo({ top: 0 });
    }, () => { renderCity(); toast("Couldn't get your location, so this shows what's open today. Check Location Services for Safari in Settings."); }, { timeout: 10000, maximumAge: 300000 });
  }

  // ---------- "Near me" on the UK menus: the app's chains within a kilometre, from the branch list ----------
  // data/branches.json is every UK branch of the app's chains, fetched from OpenStreetMap by the publish job
  // (tools/fetch_branches.py, weekly), so Near me answers at once, works offline, and where you are never leaves the
  // phone. OpenStreetMap doesn't list every branch, which is a convenience problem, not a safety one: each chain's
  // allergen guide covers all its branches.
  const NEAR_KEY = "gf-near";
  const osmChains = () => data.restaurants.filter((r) => Array.isArray(r.osm) && r.osm.length);
  // { fetched: "YYYY-MM-DD", chains: [restaurant id], b: [[chain number, lat, lon, street, opening_hours]] }
  let branchList = null, branchLoading = null;
  const NO_LIST = "The list of the chains' branches isn't on this phone yet: it downloads when the app has signal.";
  function loadBranches() {
    if (branchList) return Promise.resolve(branchList);
    if (!branchLoading) {
      branchLoading = fetch("data/branches.json", { cache: "no-cache" }).then((res) => (res.ok ? res.json() : null))
        .then((j) => { branchList = j && Array.isArray(j.b) && Array.isArray(j.chains) ? j : null; return branchList; })
        .catch(() => null)
        .finally(() => { branchLoading = null; });
    }
    return branchLoading;
  }
  // one entry of the list as a branch, or null for a chain no longer in the app (or a malformed entry)
  function branchOf(list, x) {
    const r = Array.isArray(x) && byId(list.chains[x[0]]);
    if (!r || !Number.isFinite(x[1]) || !Number.isFinite(x[2])) return null;
    return { rid: r.id, name: r.name, lat: x[1], lon: x[2], where: String(x[3] || ""), hours: String(x[4] || "") };
  }
  // the list's branches inside a box (a cheap test before any distance is worked out)
  const inBox = (x, s, w, n, e) => x[1] > s && x[1] < n && x[2] > w && x[2] < e;
  // one row per chain: its nearest branch (with OpenStreetMap's opening hours, if tagged), and how many are within the kilometre
  function nearRows(list, at) {
    const best = new Map();
    for (const x of list.b) {
      if (!inBox(x, at.lat - 0.01, at.lon - 0.02, at.lat + 0.01, at.lon + 0.02)) continue;
      const b = branchOf(list, x);
      const km = b && kmTo(b, at);
      if (!b || km > 1) continue;
      const cur = best.get(b.rid);
      const one = { km, hours: b.hours, where: b.where }; // all: every branch in reach, so an open one can stand in for a nearer closed one
      if (!cur) best.set(b.rid, { ...b, km, n: 1, all: [one] });
      else { cur.n++; cur.all.push(one); if (km < cur.km) Object.assign(cur, b, { km }); }
    }
    return [...best.values()].sort((a, b) => a.km - b.km);
  }
  const metres = (km) => (km < 0.95 ? Math.max(10, Math.round(km * 100) * 10) + " m" : km.toFixed(1) + " km");
  // OpenStreetMap's opening_hours tag, read only in its plain shapes ("Mo-Fr 06:30-19:00; Sa-Su 08:00-18:00",
  // "Mo-Su 07:00-20:00", "24/7", a trailing "PH off"): the spans for the given day, [] when closed, or null when the tag
  // is any other shape, which is left unread rather than guessed. A later rule for the same day wins, as in the tag's own rules.
  const OSM_DAYS = ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"];
  function osmToday(tag, day) {
    tag = String(tag || "").trim();
    if (!tag) return null;
    if (tag === "24/7") return [[0, 1440]];
    let spans = null;
    for (const rule of tag.split(";")) {
      const part = rule.trim();
      if (!part || /^PH\s+(off|closed)$/.test(part)) continue; // the plain holiday rule; "PH,Su …" is another shape, left unread
      const m = part.match(/^([A-Za-z,-]+)\s+(off|closed|[\d:,-]+)$/);
      if (!m) return null;
      const days = new Set();
      for (const d of m[1].split(",")) {
        const dm = d.match(/^(Mo|Tu|We|Th|Fr|Sa|Su)(?:-(Mo|Tu|We|Th|Fr|Sa|Su))?$/);
        if (!dm) return null;
        const a = OSM_DAYS.indexOf(dm[1]), b = dm[2] ? OSM_DAYS.indexOf(dm[2]) : a;
        for (let n = a; ; n = (n + 1) % 7) { days.add(n); if (n === b) break; }
      }
      const got = [];
      if (!/^(off|closed)$/.test(m[2])) {
        for (const sp of m[2].split(",")) {
          const tm = sp.match(/^(\d{1,2}):(\d{2})-(\d{1,2}):(\d{2})$/);
          if (!tm) return null;
          const open = +tm[1] * 60 + +tm[2], close = +tm[3] * 60 + +tm[4];
          if (close <= open) return null; // runs past midnight: not a plain shape, so no guess
          got.push([open, close]);
        }
      }
      if (days.has(day)) spans = got;
    }
    return spans;
  }
  // "open now" (until midnight or all day), "open until 19:00", "opens 08:00", "closed now" (shut for the day), "closed today", or "" when the hours
  // aren't known in a plain form. UK time, wherever the phone is: the branches are in the UK.
  // A tag that gives the week's hours with bank holidays off says so, because the app doesn't know which day is one.
  function openText(tag) {
    const t = openToday(tag);
    return t && !t.startsWith("closed") && /\bPH\s+(off|closed)\b/.test(tag) ? t + " (not bank holidays)" : t;
  }
  const openRank = (tag) => { const t = openToday(tag); return !t ? 1 : t.startsWith("open ") ? 0 : 2; }; // open, not known, closed
  function openToday(tag) {
    const { day, min } = cityNow({ timeZone: "Europe/London" });
    const spans = osmToday(tag, day);
    if (spans === null) return "";
    const on = spans.find(([o, c]) => o <= min && min < c);
    if (on) return on[1] >= 1440 ? "open now" : "open until " + hhmm(on[1]);
    const later = spans.filter(([o]) => o > min);
    if (later.length) return "opens " + hhmm(later[0][0]);
    return spans.length ? "closed now" : "closed today";
  }
  const listDate = (iso) => (iso ? new Date(iso + "T12:00:00Z").toLocaleDateString("en-GB", { day: "numeric", month: "short" }) : "");
  function renderNear(rows, fetched, note) {
    const hoursNote = rows.some((x) => openText(x.hours)) ? " Hours from OpenStreetMap too, which may be out of date." : "";
    $("nearBody").innerHTML = (note ? '<p class="muted">' + esc(note) + "</p>" : "") + (rows.length
      ? '<ul class="near-list">' + rows.map((x) => '<li><span class="nm"><b>' + esc(x.name) + "</b><small>" + esc([metres(x.km), openText(x.hours), x.where].filter(Boolean).join(" · ")) +
        (x.n > 1 ? " · " + x.n + " within 1 km" : "") + '</small></span><span class="near-btns"><button type="button" class="fav-btn" data-gonear="' + esc(x.rid) + '">Menu</button>' +
        '<a class="fav-btn" href="https://maps.apple.com/?ll=' + esc(x.lat + "," + x.lon) + "&q=" + encodeURIComponent(x.name) + '" target="_blank" rel="noopener">Directions</a></span></li>').join("") + "</ul>"
      : '<p class="empty">None of the app\'s chains is listed within 1 km of you.</p>') +
      '<p class="muted">Branches from OpenStreetMap, which doesn\'t list every one' + (fetched ? " (its list from " + esc(listDate(fetched)) + ")" : "") + ". Each chain's allergen guide covers all its branches." + hoursNote + "</p>" +
      // the opt-in, once, in context: the look-around each time the app opens
      (store.get(NEAR_AUTO_KEY) === null ? '<div class="chg-note" data-near-ask><b>Look around each time the app opens?</b> Home then shows the nearest chains with no tap. Your position stays on this phone.' +
        '<p class="tz-btns"><button type="button" class="pill-btn" data-near-auto="on">Keep checking</button><button type="button" class="link-btn" data-near-auto="off">Only when I tap</button></p></div>' : "");
  }
  const fmtWhen = (iso) => { const d = new Date(iso); return d.toDateString() === new Date().toDateString() ? "today at " + d.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" }) : "on " + d.toLocaleDateString("en-GB", { day: "numeric", month: "short" }); };
  // the menus cover the chains' UK branches, so the list is only worth reading in the UK (roughly)
  const inUK = (at) => at.lat > 49 && at.lat < 61 && at.lon > -9 && at.lon < 2;
  const inBounds = (c, at) => !!c.bounds && c.bounds.lat[0] < at.lat && at.lat < c.bounds.lat[1] && c.bounds.lon[0] < at.lon && at.lon < c.bounds.lon[1];
  const rounded = (at) => ({ lat: +at.lat.toFixed(3), lon: +at.lon.toFixed(3) });
  const savedNear = () => { try { const s = JSON.parse(store.get(NEAR_KEY) || "null"); return s && Array.isArray(s.rows) ? s : null; } catch (e) { return null; } };
  // the chains near a position, from the branch list; the answer is kept for Home and Places' Near you rows
  async function lookNear(at) {
    const list = await loadBranches();
    if (!list) return null;
    const rows = nearRows(list, at);
    store.set(NEAR_KEY, JSON.stringify({ when: new Date().toISOString(), rows, at: rounded(at), fetched: list.fetched }));
    return rows;
  }
  async function nearMe() {
    if (!data) return;
    if (!navigator.geolocation) { toast("This browser can't share a location with the app."); return; }
    $("nearBody").innerHTML = '<p class="empty">Finding your location…</p>';
    openDialog($("near"));
    const saved = savedNear();
    const fallback = (why) => {
      if (saved) renderNear(saved.rows, saved.fetched, why + " This is the last answer, from " + fmtWhen(saved.when) + ".");
      else $("nearBody").innerHTML = '<p class="empty">' + esc(why) + "</p>";
    };
    let at;
    try {
      const pos = await new Promise((ok, bad) => navigator.geolocation.getCurrentPosition(ok, bad, { timeout: 10000, maximumAge: 120000 }));
      at = { lat: pos.coords.latitude, lon: pos.coords.longitude };
      store.set(NEAR_GRANTED, "1");
    } catch (e) { fallback("Couldn't get your location. Check Location Services for Safari in Settings."); return; }
    if (!inUK(at)) {
      const there = Object.keys(cities).find((id) => inBounds(cities[id], at));
      $("nearBody").innerHTML = '<p class="empty">Near me covers the chains\' UK branches, and you\'re outside the UK.' +
        (there ? " For " + esc(cities[there].name) + ", Abroad under Places has the list, with Open near me." : "") + "</p>";
      return;
    }
    const rows = await lookNear(at);
    if (!rows) { fallback(NO_LIST); return; }
    renderNear(rows, branchList && branchList.fetched, "");
    renderNearby();
  }

  // ---------- a look around when the app opens (opt-in): the nearest chains on Home, from the branch list ----------
  // Never a location prompt unasked: the automatic look only runs when the phone already reports the permission as
  // granted (or a tap on Near me has worked before), and reads the position at most every ten minutes. Nothing leaves
  // the phone. Outside the UK only the position is taken (for a city's own chip).
  const NEAR_AUTO_KEY = "gf-near-auto"; // "on" | "off"; unset = not asked yet
  const NEAR_GRANTED = "gf-near-granted"; // a tap on Near me has had a position: the permission exists
  const NEAR_EVERY_MS = 10 * 60000, NEAR_FRESH_MS = 60 * 60000;
  let nearAuto = store.get(NEAR_AUTO_KEY) === "on";
  let nearBusy = false, nearTriedAt = 0;
  // the saved answer while it's fresh and the look-around is on, else null
  const freshNear = () => { const s = savedNear(); return s && s.rows.length && Date.now() - new Date(s.when).getTime() < NEAR_FRESH_MS ? s : null; };
  const nearAnswer = () => (nearAuto ? freshNear() : null);
  // the pages that show what's near, brought up to date without touching the button that opened Near me (the focus goes back to it)
  function renderNearby() {
    if (page === "home") renderHomeNear();
    else if (page === "places" && !nearBusy && !searching() && placesSec === UK) renderPlaces();
    else if (page === "city" && !nearBusy && !rowOpen()) renderCity(); // its chip reads from the city's own list
  }
  function locationGranted() {
    const before = store.get(NEAR_GRANTED) === "1";
    if (!(navigator.permissions && navigator.permissions.query)) return Promise.resolve(before);
    return navigator.permissions.query({ name: "geolocation" }).then((p) => p.state === "granted").catch(() => before);
  }
  async function autoNear(userAsked) {
    if (!nearAuto || !data || nearBusy || !navigator.geolocation) return;
    if (!userAsked && (document.querySelector("dialog[open]") || Date.now() - nearTriedAt < NEAR_EVERY_MS || !(await locationGranted()))) return;
    nearTriedAt = Date.now();
    nearBusy = true;
    renderNearby();
    let at;
    try {
      const pos = await new Promise((ok, bad) => navigator.geolocation.getCurrentPosition(ok, bad, { timeout: 8000, maximumAge: 300000 }));
      at = { lat: pos.coords.latitude, lon: pos.coords.longitude };
      store.set(NEAR_GRANTED, "1");
      here = at;
      if (inUK(at)) await lookNear(at); // no list yet: Home keeps the last answer
    } catch (e) { /* no position this time */ }
    nearBusy = false;
    renderNearby();
  }
  function renderNearToggle() {
    const b = $("nearAutoBtn");
    if (!b) return;
    b.setAttribute("aria-pressed", String(nearAuto));
    $("nearAutoState").textContent = nearAuto ? "On: Home shows the nearest chains each time the app opens." : "Off: Near me looks only when you tap it.";
  }
  function setNearAuto(on, asked) {
    store.set(NEAR_AUTO_KEY, on ? "on" : "off");
    nearAuto = on;
    renderNearToggle();
    const ask = $("nearBody").querySelector("[data-near-ask]");
    if (ask) ask.remove();
    if (data) renderNearby();
    toast(on ? "The app will look around each time it opens" : "Near me looks only when you tap it");
    if (on) autoNear(asked); // switched on in Settings: this tap is the asking, so the phone may prompt once
  }
  $("nearAutoBtn").addEventListener("click", () => setNearAuto(!nearAuto, true));
  renderNearToggle();

  // ---------- the map page: where you are, as you move, and every place the app knows ----------
  // The UK chains' branches come from the branch list (data/branches.json, as Near me), drawn for the part of the map
  // on screen once it's zoomed in to a town; the city lists' places (UK and abroad) come from cities.json. Your position is followed
  // only while this page is open and the app is in front, and it never leaves the phone.
  const MAP_KM = 1.5, MAP_ZOOM = 13, MAP_PINS = 300; // zoom 13: about 3.5 km across a phone, legible even in London
  // pins: the chains' pins on the map now, by branch, so a redraw adds and removes only the difference; openPin: the
  // one whose popup is open, kept whatever the redraw (opening a popup pans the map)
  const live = { map: null, watch: null, me: null, ring: null, places: null, branches: null, at: null, follow: true, pins: new Map(), openPin: null, last: null };
  const setMapStatus = (t) => { $("mapStatus").textContent = t; };
  const awayText = (l) => (live.at ? metres(kmTo(l, live.at)) + " away" : "");
  // narrow enough for a small phone's map, and clear of the hint at the top
  const POPUP = { maxWidth: 230, autoPanPaddingTopLeft: [12, 64], autoPanPaddingBottomRight: [12, 12] };
  const CITY_POPUP = { maxWidth: 230 }; // a city page's own map has no hint to keep clear of
  function openLiveMap() {
    if (live.map) { $("mapFollow").click(); return; } // the Map tab again: back to where you are
    live.follow = !live.last || live.last.follow;
    renderMapButtons();
    setMapStatus(navigator.geolocation ? "Finding where you are…" : "This browser can't share a location with the app.");
    $("mapOffline").hidden = !offlineNow;
    drawLiveMap();
  }
  async function drawLiveMap() {
    try { await loadLeaflet(); } catch (e) { setMapStatus("The map couldn't load. Check your signal and try again."); return; }
    if (page !== "map" || live.map) return;
    // the zoom buttons go bottom left, out of the way of the popups and the hint at the top
    const map = L.map($("liveMap"), { zoomControl: false });
    L.control.zoom({ position: "bottomleft" }).addTo(map);
    live.map = map;
    L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 19,
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap</a> contributors' }).on("tileerror", streetsMissing).addTo(map);
    live.places = L.layerGroup().addTo(map);
    live.branches = L.layerGroup().addTo(map);
    drawPlacePins();
    // where the map was left, so Back finds it as it was; else, until the phone answers, where you were last seen, the
    // city looked at last, or the whole UK
    const c = cities[recents()[0]], last = here || (savedNear() || {}).at;
    if (live.last) map.setView(live.last.centre, live.last.zoom);
    else if (last) map.setView([last.lat, last.lon], 15);
    else if (c) map.fitBounds([[c.bounds.lat[0], c.bounds.lon[0]], [c.bounds.lat[1], c.bounds.lon[1]]]);
    else map.setView([54.4, -2.5], 5);
    map.on("dragstart", () => { live.follow = false; renderMapButtons(); });
    map.on("moveend", () => { drawBranchPins(); renderMapButtons(); });
    renderMapButtons();
    watchMe();
    mapBranches();
  }
  // the branch list, drawn once it's here (on a weak signal the map shouldn't wait for it); tried again at most
  // every half minute while the map is open, on the next position
  let branchTriedAt = 0;
  async function mapBranches() {
    if (!branchList && Date.now() - branchTriedAt < 30000) return;
    branchTriedAt = Date.now();
    await loadBranches();
    if (!live.map) return;
    drawBranchPins();
    renderMapStatus();
    renderMapButtons();
    if (!branchList) setMapStatus(NO_LIST + " Only the city lists' places show for now.");
  }
  function watchMe() {
    if (live.watch != null || !navigator.geolocation || !live.map || document.hidden) return;
    live.watch = navigator.geolocation.watchPosition(onPosition, (e) => {
      if (e.code !== 1) return; // slow to find, or lost for a moment: the watch carries on
      stopWatch();
      setMapStatus("Location is off for this app, so the map can't show where you are. Check Location Services for Safari in Settings.");
      renderMapButtons();
    }, { enableHighAccuracy: true, maximumAge: 10000, timeout: 30000 });
  }
  function stopWatch() { if (live.watch != null) { navigator.geolocation.clearWatch(live.watch); live.watch = null; } }
  function onPosition(pos) {
    if (!live.map) return;
    const at = { lat: pos.coords.latitude, lon: pos.coords.longitude };
    const ll = [at.lat, at.lon], acc = Math.min(pos.coords.accuracy || 0, 2000);
    const first = !live.at;
    here = live.at = at;
    store.set(NEAR_GRANTED, "1");
    if (!live.me) {
      live.ring = L.circle(ll, { radius: acc, color: "#1e6fd9", weight: 1, fillColor: "#1e6fd9", fillOpacity: 0.12, interactive: false, className: "you-ring" }).addTo(live.map);
      live.me = L.circleMarker(ll, { radius: 8, color: "#ffffff", weight: 3, fillColor: "#1e6fd9", fillOpacity: 1, className: "you-dot" }).bindPopup("You are here").addTo(live.map);
    } else { live.me.setLatLng(ll); live.ring.setLatLng(ll).setRadius(acc); }
    if (live.follow) { if (first) live.map.setView(ll, Math.max(live.map.getZoom(), 15)); else live.map.panTo(ll); }
    if (branchList) renderMapStatus(); else mapBranches();
    renderMapButtons();
  }
  // how many of the chains' branches are around you, worked out on the phone from the list
  function renderMapStatus() {
    const at = live.at;
    if (!at || !branchList) return;
    if (!inUK(at)) { setMapStatus("Outside the UK, the map shows the places from the lists abroad. The chains' branches are in the UK only."); return; }
    let n = 0;
    for (const x of branchList.b) {
      if (!inBox(x, at.lat - 0.015, at.lon - 0.03, at.lat + 0.015, at.lon + 0.03)) continue;
      const b = branchOf(branchList, x);
      if (b && kmTo(b, at) <= MAP_KM) n++;
    }
    setMapStatus((n ? n + (n === 1 ? " branch" : " branches") + " of the app's chains within " + MAP_KM + " km of you" : "None of the app's chains is listed within " + MAP_KM + " km of you") +
      ". From OpenStreetMap's list of " + listDate(branchList.fetched) + ", which misses some" + (n ? "; its hours may be out of date." : "."));
  }
  // a pin: the dot you see, inside a clear circle the size of a fingertip (44 px) that takes the tap
  function addPin(layer, ll, colour, cls, popup, opts) {
    const dot = L.circleMarker(ll, { radius: 8, color: "#ffffff", weight: 2, fillColor: colour, fillOpacity: 0.95, interactive: false }).addTo(layer);
    const hit = L.circleMarker(ll, { radius: 22, stroke: false, fillColor: "#000000", fillOpacity: 0, className: cls }).bindPopup(popup, opts || POPUP).addTo(layer);
    return [dot, hit];
  }
  // the chains' pins take the app's own colour; only the branches on screen are drawn, nearest the middle first, and
  // none while the map shows more than a town (thousands of pins would bury the map and slow the phone)
  function drawBranchPins() {
    if (!live.branches || !live.map) return;
    const want = new Map();
    if (branchList && live.map.getZoom() >= MAP_ZOOM) {
      const v = live.map.getBounds(), mid = v.getCenter(), centre = { lat: mid.lat, lon: mid.lng };
      const shown = [];
      for (const x of branchList.b) {
        if (!inBox(x, v.getSouth(), v.getWest(), v.getNorth(), v.getEast())) continue;
        const b = branchOf(branchList, x);
        if (b) shown.push(b);
      }
      shown.sort((a, b) => kmTo(a, centre) - kmTo(b, centre));
      shown.slice(0, MAP_PINS).forEach((b) => want.set(b.rid + "|" + b.lat + "|" + b.lon, b));
    }
    for (const [key, layers] of live.pins) {
      if (want.has(key) || key === live.openPin) continue;
      layers.forEach((l) => live.branches.removeLayer(l));
      live.pins.delete(key);
    }
    const colour = getComputedStyle(document.documentElement).getPropertyValue("--acct").trim();
    for (const [key, b] of want) {
      if (live.pins.has(key)) continue;
      const layers = addPin(live.branches, [b.lat, b.lon], colour, "pin-branch", () => "<b>" + esc(b.name) + "</b><br>" + esc([awayText(b), openText(b.hours), b.where].filter(Boolean).join(" · ")) +
        '<br><span class="pop-btns"><button type="button" class="link-btn" data-map-menu="' + esc(b.rid) + '">Menu &rsaquo;</button>' +
        '<a class="link-btn" href="https://maps.apple.com/?ll=' + esc(b.lat + "," + b.lon) + "&q=" + encodeURIComponent(b.name) + '" target="_blank" rel="noopener">Directions</a></span>');
      // after the close has finished (and not during the map's own removal), so a pin is never removed mid-close
      layers[1].on("popupopen", () => { live.openPin = key; }).on("popupclose", () => { live.openPin = null; setTimeout(() => { if (live.map) drawBranchPins(); }, 0); });
      live.pins.set(key, layers);
    }
  }
  function drawPlacePins() {
    if (!live.places) return;
    live.places.clearLayers();
    for (const [cid, c] of Object.entries(cities)) {
      for (const p of c.places) {
        for (const l of p.locations) {
          if (l.lat == null || l.lon == null) continue;
          addPin(live.places, [l.lat, l.lon], pinColour(p), "pin-place", () => "<b>" + esc(p.name) + "</b><br>" + esc([awayText(l), l.area, todayLine(p, cityNow(c), [l])].filter(Boolean).join(" · ")) +
            "<br>" + esc(p.claimLabel || CLAIM_TAGS[p.claim]) +
            '<br><span class="pop-btns"><button type="button" class="link-btn" data-map-place="' + esc(p.name) + '" data-city="' + esc(cid) + '">Open &rsaquo;</button>' +
            '<a class="link-btn" href="' + esc(mapLink(p, l)) + '" target="_blank" rel="noopener">Directions</a></span>');
        }
      }
    }
  }
  function renderMapButtons() {
    $("mapFollow").hidden = !live.map || !live.at || live.follow;
    if (!live.map) { $("mapHint").hidden = true; return; }
    const mid = live.map.getCenter();
    // zoomed out over the UK: say why the chains' pins have gone
    $("mapHint").hidden = !branchList || live.map.getZoom() >= MAP_ZOOM || !inUK({ lat: mid.lat, lon: mid.lng });
  }
  $("mapFollow").addEventListener("click", () => {
    live.follow = true;
    if (live.at && live.map) live.map.setView([live.at.lat, live.at.lon], Math.max(live.map.getZoom(), 15));
    renderMapButtons();
  });
  function closeLiveMap() {
    stopWatch();
    if (live.map) { live.last = { centre: live.map.getCenter(), zoom: live.map.getZoom(), follow: live.follow && !!live.at }; live.map.remove(); }
    Object.assign(live, { map: null, me: null, ring: null, places: null, branches: null, at: null, pins: new Map(), openPin: null });
  }
  // the phone's position is watched only while the map is in front of you
  document.addEventListener("visibilitychange", () => { if (document.hidden) stopWatch(); else if (page === "map") watchMe(); });

  // ---------- warnings page ----------
  // The guide's own warnings in the order that matters to a coeliac: cross-contact, then its gluten free claim, then updates
  // that name a gluten cereal, then other updates, then the rest. The quotes themselves are never touched.
  const GLUTEN_WORD = /\b(gluten|wheat|barley|rye|oats?|malt|cereals?)\b/i;
  const WARN_ORDER = ["cross-contact", "accreditation", "update-gluten", "update", "recipes", "diet", "delivery", "coverage", "nutrition"];
  function warnGroups(notices) {
    const groups = {};
    notices.forEach((n) => {
      const split = n.kind === "update" && GLUTEN_WORD.test(n.text);
      const label = split ? "Allergen updates that name gluten" : n.kind === "update" ? "Other allergen updates" : n.label;
      const g = groups[label] = groups[label] || { label, rank: WARN_ORDER.indexOf(split ? "update-gluten" : n.kind), list: [] };
      g.list.push(n);
    });
    return Object.values(groups).sort((a, b) => (a.rank < 0 ? 99 : a.rank) - (b.rank < 0 ? 99 : b.rank));
  }
  function warningsFor(r) {
    const groups = warnGroups(r.notices || []);
    let html = "";
    if (selected === ALL) html += '<h3 class="w-rest">' + esc(r.name) + "</h3>";
    // a restaurant's own tips lead its page of the sheet, so they're one tap away once folded off the first screen
    if (selected !== ALL && r.tips && r.tips.length) html += '<h3 class="kicker">How to order</h3><div class="rules w-tips">' + tipsHtml(r.tips) + "</div>";
    if (selected !== ALL) html += '<p><button type="button" class="pill-btn" data-order-open>Build an order</button></p>';
    html += '<p class="muted">From ' + esc(plainGuideName(r)) + (r.area ? ", which covers its " + esc(r.area) + " branches" : "") +
      ((sinceLooked(r) || r.changes) ? '. <button type="button" class="link-btn" data-whatchanged="' + esc(r.id) + '">What changed, noticed ' +
        esc(fmtDate((sinceLooked(r) || r.changes).date)) + " &rsaquo;</button>" : ".") + "</p>";
    if (groups.length) {
      html += "<h3 class=\"kicker\">What " + esc(possessive(r.name)) + " guide says</h3>";
      for (const g of groups) {
        html += '<div class="w-group"><div class="w-label">' + esc(g.label) + "</div>" + g.list.map((n) =>
          '<blockquote class="w-quote">' + esc(n.text) + "<cite>" + esc(n.pages && n.pages.length
            ? "Guide page " + n.pages[0] + (n.pagesTotal > 1 ? ", repeated on " + n.pagesTotal + " pages" : "") : "From the menu") +
          "</cite></blockquote>").join("") + "</div>";
      }
    } else {
      html += '<p class="muted">No warnings were found in this guide. That doesn\'t mean there aren\'t any risks.</p>';
    }
    const gaps = (r.gaps || []).concat(r.items.some((i) => (i.asks || []).some((a) => ASKS[a])) ? [ASKS_GAP] : []);
    if (gaps.length) {
      html += "<h3 class=\"kicker\">What the guide doesn't tell you</h3><ul class=\"w-gaps\">" + gaps.map((g) => "<li>" + esc(g) + "</li>").join("") + "</ul>";
    }
    const decided = r.items.concat(r.avoid).filter((i) => i.decided);
    if (decided.length) {
      html += "<h3 class=\"kicker\">How the app decided some items</h3><ul class=\"notes\">" +
        decided.map((i) => "<li><b>" + esc(i.name) + ":</b> " + esc(i.decided) + "</li>").join("") + "</ul>";
    }
    if (isStale(r)) html += '<p class="w-stale">This guide ' + esc(endText(r)) + ". A newer one may be out.</p>";
    return html;
  }
  function openWarnings() {
    if (!data) return;
    const r = byId(selected);
    $("warnTitle").textContent = r ? r.name + (r.tips && r.tips.length ? ": tips and warnings" : ": warnings") : "Warnings";
    const claim = scope().filter((x) => accreditation(x).length).map((x) => x.name);
    $("warnBody").innerHTML =
      '<div class="w-intro"><p><b>"No gluten listed" means the restaurant\'s guide lists no gluten cereal for that item.</b> ' +
      (claim.length
        ? "It isn't the app's gluten free claim. " + esc(listOr(claim)) + " says it's accredited by Coeliac UK, in its own words below; " +
          "the app still lists items by their ingredients. "
        : r && ownClaim(r) ? "It isn't the app's gluten free claim. " + esc(r.name) + " calls some items gluten free, in its own words below; its guide doesn't say it's accredited. "
        : "It isn't a gluten free claim: these guides don't call the items listed here \"gluten free\", and none claim to test for gluten or promise " +
          "there's been no contact with it. ") +
      "\"Kitchen not checked\" means this app hasn't checked how the food is prepared. If you have coeliac disease, ask staff about shared equipment such as toasters, fryers and tongs.</p></div>" +
      scope().map(warningsFor).join('<hr class="w-sep">');
    openDialog($("warnings"));
  }
  function renderWarnCount() {
    const n = scope().reduce((t, r) => t + (r.notices || []).length + (r.gaps || []).length, 0);
    $("warnCount").textContent = n ? "(" + n + ")" : "";
    const r = byId(selected);
    const all = n + (r && r.tips ? r.tips.length : 0);
    $("stripCount").textContent = all ? "(" + all + ")" : "";
  }
  $("openWarnings").addEventListener("click", openWarnings);
  $("openStrip").addEventListener("click", openWarnings);
  $("openWarnings2").addEventListener("click", openWarnings);
  // "What changed" link in Warnings and in Settings: stays reopenable until the next guide, unlike the dismissable news banner
  document.addEventListener("click", (e) => {
    const b = e.target.closest("[data-whatchanged]");
    if (b) openChanges(byId(b.dataset.whatchanged));
  });

  // ---------- coeliac card (phrases for staff) ----------
  let phrases = savedList(PHRASES_KEY);
  // Trip packs (site/trips.js): a city kept for a trip stays on the phone as it was kept, and follows the live list while that has it
  const TRIPS_KEY = "gf-trips";
  const trips = bare(self.gfTrips.clean(savedList(TRIPS_KEY)));
  const saveTrips = () => store.set(TRIPS_KEY, JSON.stringify(trips)) || noRoom();
  function followTrips(save) { // not saving at startup: a notice can't be shown before the app has finished loading
    const all = Object.assign(bare({}), cities);
    const left = self.gfTrips.fill(trips, all, phrases);
    Object.keys(kept).forEach((k) => delete kept[k]);
    left.forEach((id) => { kept[id] = all[id]; });
    const was = JSON.stringify(trips);
    self.gfTrips.refresh(trips, cities, phrases);
    if (save && JSON.stringify(trips) !== was) saveTrips();
  }
  followTrips(false);
  async function loadPhrases() {
    let fresh = false;
    try {
      const res = await fetch("phrases.json", { cache: "no-cache" });
      const text = res.ok ? await res.text() : null;
      if (text !== null && text !== store.get(PHRASES_KEY)) { phrases = bare(JSON.parse(text)); store.set(PHRASES_KEY, text); followTrips(true); fresh = true; }
    } catch (e) { /* offline: the phrases kept on the phone, or no card */ }
    $("cardLangs").textContent = Object.values(phrases).map((p) => p.language).join(", ") || "none yet";
    if (!fresh) return; // what's on screen was drawn from these same phrases
    if (data) renderCardLaunch();
    if (city() && !rowOpen()) renderCity();
  }
  async function loadCities() {
    let fresh = false;
    try {
      const res = await fetch("cities.json", { cache: "no-cache" });
      const text = res.ok ? await res.text() : null;
      if (text !== null && text !== store.get(CITIES_KEY)) { cities = bare(JSON.parse(text)); store.set(CITIES_KEY, text); followTrips(true); fresh = true; }
    } catch (e) { /* offline: the list kept on the phone, or the chains only */ }
    importReady.cities = true;
    settle();
    // drawn already from the list kept on the phone: again only if this one differs, and not under a place or an item being read
    if (fresh && !document.querySelector("details.row[open]")) render();
    drawPlacePins(); // the map page may have opened before them too
    maybeImport();
  }
  function renderCardLaunch() {
    const r = byId(selected);
    let langs = Object.keys(phrases);
    langs = r ? langs.filter((l) => l === r.language) : [];
    const el = $("cardLaunch");
    el.hidden = !langs.length;
    el.innerHTML = langs.map((l) => '<button type="button" class="pill-btn" data-lang="' + esc(l) + '">Show ' + esc(phrases[l].language) +
      " coeliac card</button>").join("");
  }
  // The screen stays lit while staff read a card. The phone lets go of it whenever the app is hidden, so ask again on coming back.
  let wake = null;
  async function keepAwake() {
    if (wake || !("wakeLock" in navigator)) return;
    try {
      wake = await navigator.wakeLock.request("screen");
      wake.addEventListener("release", () => { wake = null; });
    } catch (e) { wake = null; /* refused, for example on low battery */ }
  }
  function letGo() { if (wake) { const w = wake; wake = null; w.release().catch(() => {}); } }
  // Each phrase can be read aloud by the phone's own voice for that language (offline), for a noisy counter.
  const SPEECH_LANG = { de: "de-DE", nl: "nl-NL", fr: "fr-FR", es: "es-ES", it: "it-IT" };
  const canSpeak = () => !!window.speechSynthesis && typeof window.SpeechSynthesisUtterance === "function";
  function voiceFor(lang) {
    const want = (SPEECH_LANG[lang] || lang).toLowerCase();
    const vs = speechSynthesis.getVoices();
    return vs.find((v) => v.lang.toLowerCase().replace("_", "-") === want) || vs.find((v) => v.lang.toLowerCase().startsWith(lang)) || null;
  }
  function say(text, lang) {
    if (!canSpeak()) return;
    speechSynthesis.cancel();
    const u = new SpeechSynthesisUtterance(text);
    u.lang = SPEECH_LANG[lang] || lang;
    const v = voiceFor(lang);
    if (v) u.voice = v;
    u.rate = 0.9;
    speechSynthesis.speak(u);
  }
  // the phone may have no voice for the language yet (iPhone: Settings > Accessibility > Spoken Content > Voices)
  function voiceNote(lang, language) {
    if (!canSpeak() || !speechSynthesis.getVoices().length || voiceFor(lang)) return "";
    return '<p class="muted">No ' + esc(language) + " voice is installed on this phone, so Say it may use another language's voice. Add one under Settings, Accessibility, Spoken Content, Voices.</p>";
  }
  let cardLang = "";
  if (canSpeak()) {
    speechSynthesis.getVoices(); // asks the phone to load its list; the note is redrawn once it arrives
    speechSynthesis.addEventListener("voiceschanged", () => { const n = $("cardBody").querySelector(".voice-note"); if (n && cardLang) n.innerHTML = voiceNote(cardLang, phrases[cardLang].language); });
  }
  function openCard(lang) {
    const p = phrases[lang];
    if (!p) return;
    cardLang = lang;
    $("cardTitle").textContent = p.language + " coeliac card";
    $("cardBody").innerHTML = '<div class="phrase-list" lang="' + esc(lang) + '">' + p.card.map((c, n) =>
      '<div class="phrase"><p class="ph-text">' + esc(c.text) + '</p><p class="ph-en" lang="en-GB">' + esc(c.en) + "</p>" +
      (canSpeak() ? '<button type="button" class="say-btn" lang="en-GB" data-say="' + n + '">Say it</button>' : "") + "</div>").join("") + "</div>" +
      '<div class="voice-note">' + voiceNote(lang, p.language) + "</div>" +
      "<h3>Words to look for</h3><dl class=\"words\">" + p.words.map(([w, en]) =>
        '<div><dt lang="' + esc(lang) + '">' + esc(w) + "</dt><dd>" + esc(en) + "</dd></div>").join("") + "</dl>" +
      '<p class="muted">Turn the screen towards staff. Phrases written by Claude and not yet checked by a native speaker.</p>';
    openDialog($("gfcard"));
    keepAwake();
  }
  $("cardLaunch").addEventListener("click", (e) => { const b = e.target.closest("[data-lang]"); if (b) openCard(b.dataset.lang); });
  $("gfcard").addEventListener("close", () => { if (canSpeak()) speechSynthesis.cancel(); });

  // ---------- staff card: one item, how to order it, in large type to show at the counter ----------
  function orderLine(r, i, chosen) { // chosen: the milk picked for it in an order, "" when any listed will do
    const label = r.optionLabel || "option";
    const opt = (o) => optName(r, o);
    if (chosen) {
      const std = i.order === "swap" ? i.standard || i.not[0] : "", never = (i.not || []).filter((n) => n !== std);
      return "With " + opt(chosen) + (std ? " instead of " + opt(std) : "") + ", please." + (never.length ? " Never " + listOr(never.map(opt)) + "." : "");
    }
    switch (i.order) {
      case "asis": return "As it comes, please.";
      case "any": if (i.ok && i.ok.length <= 2) return "With " + listOr(i.ok.map(opt)) + ", please."; // the guide lists no others
        return "As it comes, please. Any " + label + " is fine.";
      case "except": return "Please don't use " + listOr(i.not.map(opt)) + ". Any other " + label + " is fine.";
      case "swap": {
        const std = i.standard || i.not[0];
        if (i.ok.length <= 2) return "With " + listOr(i.ok.map(opt)) + " instead of " + opt(std) + ", please.";
        const also = i.not.filter((n) => n !== std);
        return "Any other " + label + " instead of " + opt(std) + (also.length ? " (not " + listOr(also.map(opt)) + ")" : "") + ", please.";
      }
      case "modify": return (i.note || "").replace(/[.!]?$/, ".");
      default: return "Please check this with staff.";
    }
  }
  // The questions a dish's own staff card asks (tools/asks.py picks which): the app's own words, so never a claim
  const ASKS = {
    fryer: { about: "the fryer", ask: "If it's fried, is the oil also used for anything with gluten?" },
    toaster: { about: "the toaster", ask: "Could you use a clean toaster or grill, not one that's had bread on it?" },
    jug: { about: "the milk jug", ask: "Could you use a clean milk jug and steam wand?" },
  };
  const ASKS_GAP = "The staff card for some dishes asks about the fryer, toaster or milk jug. Those questions are this app's own, for dishes that are likely to need them. No question on a dish doesn't mean it's cooked separately.";
  // each question once, naming its dishes when the order has more than one
  const asksHtml = (lines) => Object.keys(ASKS).map((k) => {
    const names = [...new Set(lines.filter((l) => (l.i.asks || []).includes(k)).map((l) => l.i.name))];
    return names.length ? '<p class="staff-coeliac staff-q">' + (lines.length > 1 ? "<b>" + esc(names.join(", ")) + ":</b> " : "") + esc(ASKS[k].ask) + "</p>" : "";
  }).join("");
  // Every staff card, for one item, the order being built or a usual. It's only ever made from what checkItems allows on
  // the menu as it is now: with anything wrong there's no card, and what's wrong is named.
  let card = null; // the card on screen: { rid, saved: items as order.js keeps them, one: an item's own card, name: a usual's }
  const problems = (bad) => bad.map((l) => l.name + " is " + l.why).join("; ");
  function showStaff(c) {
    const r = byId(c.rid), lines = checkItems(r, c.saved), bad = lines.filter((l) => l.why);
    if (bad.length || !lines.length) {
      if ($("staff").open) $("staff").close();
      toast(bad.length ? "Card held back: " + problems(bad) : "Nothing in the order yet");
      return;
    }
    const local = phrases[r.language], warn = crossContact(r), one = c.one && lines[0].i;
    const pages = [...new Set(lines.flatMap((l) => l.i.pages || []))].sort((x, y) => x - y);
    const where = (i) => esc([shortSection(i.section), i.sub && cap(i.sub)].filter(Boolean).join(" · "));
    const orig = (i, tag) => (i.original ? "<" + tag + ' lang="' + esc(r.language || "") + '">' + esc(i.original) + "</" + tag.split(" ")[0] + ">" : "");
    $("staffBody").innerHTML = '<p class="staff-where">' + esc(r.name + (c.name ? " · " + c.name : "")) + '</p><p class="staff-name">' + esc(one ? one.name : "My order") + "</p>" +
      (one ? '<p class="staff-sec">' + where(one) + "</p>" + orig(one, 'p class="staff-orig"') + '<p class="staff-order">' + esc(orderLine(r, one, lines[0].opt)) + "</p>"
        : '<ul class="staff-list">' + lines.map(({ i, opt }) => "<li><b>" + esc(i.name) + "</b>" + orig(i, "small") + "<small>" + where(i) + "</small>" +
          (i.order !== "asis" ? '<span class="staff-ask">' + esc(orderLine(r, i, opt)) + "</span>" : "") + "</li>").join("") + "</ul>" +
          '<p class="staff-order">' + esc((r.order && r.order.cardLine) || "Only what's listed here, please.") + "</p>") +
      (local ? local.card.slice(0, 2).map((x) => '<p class="staff-coeliac" lang="' + esc(r.language) + '">' + esc(x.text) + "</p>").join("") : "") +
      '<p class="staff-coeliac">I have coeliac disease, so I can\'t have any gluten, even a trace.</p>' +
      '<p class="staff-coeliac">Could you please use clean equipment?</p>' + asksHtml(lines) +
      (isStale(r) ? '<p class="staff-coeliac">Please check this is still right: the allergen guide it comes from ' + esc(endText(r)) + " and may be out of date.</p>" : "") +
      (warn ? '<blockquote class="w-quote staff-warn">' + esc(warn.text) + "<cite>" + esc(possessive(r.name)) + " allergen guide" +
        (warn.pages && warn.pages.length ? ", page " + esc(warn.pages[0]) : "") + "</cite></blockquote>" : "") +
      '<p class="muted">Turn the screen towards staff. From ' + esc(possessive(r.name)) + " allergen guide" + (pages.length ? ", " + esc(pageText(pages).toLowerCase()) : "") + ".</p>";
    card = c;
    if (!$("staff").open) openDialog($("staff"));
    keepAwake();
  }
  $("staff").addEventListener("close", () => { card = null; });
  // the chain's own cross-contact warning for the foot of the card: the one that says so most plainly
  function crossContact(r) {
    const cc = (r.notices || []).filter((n) => n.kind === "cross-contact" || (n.kind === "other" && /cross[ -]?contam/i.test(n.text)));
    return cc.find((n) => /(cannot|can['\u2019]t) guarantee/i.test(n.text)) || cc[0] || null;
  }
  $("list").addEventListener("click", (e) => {
    const b = e.target.closest(".staff-btn");
    if (!b) return;
    e.preventDefault();
    const [rid, section, ...rest] = b.dataset.staff.split("|");
    const r = byId(rid);
    const i = r && r.items.find((x) => x.section === section && x.name === rest.join("|"));
    if (i) showStaff({ rid, saved: [keepItem(r, i)], one: true });
  });

  // ---------- build an order: several items, parts of dishes included, on one staff card ----------
  // What's in an order is only ever a key into the restaurant's own list of items with no gluten listed (r.items),
  // never into the Avoid list. One that no longer resolves (the item is now on the Avoid list, gone from the guide, or an
  // ingredient listed on its own), or has lost its chosen milk, stays in the order: the bar and the builder name it, and
  // there's no card until it's taken out, or another milk chosen. Nothing leaves an order by itself.
  const ORDER_KEY = "gf-order"; // { <restaurant id>: [keys, as favKey] }
  const ORDER_OPTS_KEY = "gf-order-opts"; // { <key>: the milk chosen }, kept apart so a release before 52 still reads the order
  const orders = savedList(ORDER_KEY), orderOpts = savedList(ORDER_OPTS_KEY);
  for (const id of Object.keys(orders)) if (!Array.isArray(orders[id])) delete orders[id]; // damaged
  const orderable = (r, k) => r.items.find((i) => canOrder(i) && favKey(r, i) === k) || null;
  const orderLines = (r) => checkItems(r, [...new Set(r && Array.isArray(orders[r.id]) ? orders[r.id] : [])].filter((k) => typeof k === "string")
    .map((k) => ({ key: k, name: k.split("|").slice(2).join("|"), opt: typeof orderOpts[k] === "string" ? orderOpts[k] : "" })));
  const saveOrders = () => (store.set(ORDER_KEY, JSON.stringify(orders)) && store.set(ORDER_OPTS_KEY, JSON.stringify(orderOpts))) || noRoom();
  function setOrder(r, keys) {
    orders[r.id] = keys;
    for (const k of Object.keys(orderOpts)) if (k.startsWith(r.id + "|") && !keys.includes(k)) delete orderOpts[k];
    return saveOrders();
  }
  // true: added; false: taken out; null: refused, because it isn't on the list of items with no gluten listed
  let orderKept = true; // whether the phone had room for the last change: if not, that has been said, and the order lasts this visit
  function toggleOrder(r, k) {
    if (!orderable(r, k)) { toast("That can't go in an order: it isn't on this app's list for " + r.name); return null; }
    const keys = Array.isArray(orders[r.id]) ? orders[r.id] : [], on = !keys.includes(k);
    orderKept = setOrder(r, on ? keys.concat(k) : keys.filter((x) => x !== k));
    syncOrderButtons(r);
    return on;
  }
  const withOpt = (r, l) => l.name + (l.opt ? " with " + optName(r, l.opt) : "");
  // An order being built has a bar over the tabs on its restaurant's page, there once something is ticked. With
  // something wrong it names that instead, and its button opens the builder, which says why, before any card
  function renderOrderBar() {
    const r = page === "menu" ? byId(selected) : null, lines = orderLines(r), bad = lines.filter((l) => l.why);
    $("orderBar").hidden = !lines.length;
    document.body.classList.toggle("ordering", !!lines.length);
    $("orderBarCount").textContent = "Your order · " + plural(lines.length, "item");
    $("orderBar").classList.toggle("held", !!bad.length);
    $("orderBarItems").textContent = bad.length ? problems(bad) : lines.map((l) => withOpt(r, l)).join(", ");
    $("orderBarCard").textContent = bad.length ? "Check it" : "Show staff";
  }
  $("orderBarCard").addEventListener("click", () => { const r = byId(selected); if (orderLines(r).some((l) => l.why)) openOrder(r); else openOrderCard(r); });
  // the buttons on the page follow the order: each item's "Add to order", and the bar
  function syncOrderButtons(r) {
    const keys = new Set(orders[r.id] || []);
    document.querySelectorAll("#list .order-btn[data-order]").forEach((b) => {
      if (!b.dataset.order.startsWith(r.id + "|")) return;
      const on = keys.has(b.dataset.order);
      b.setAttribute("aria-pressed", on);
      b.textContent = on ? "✓ In order" : "Add to order";
    });
    renderOrderBar();
  }
  const ORDER_INTRO = "Tick what you'd like, for one staff card with everything on it.";
  function renderOrder(r) {
    const keys = new Set(orderLines(r).map((l) => l.x.key));
    const cfg = r.order || {};
    const first = (cfg.first || []).filter((s) => r.sections.includes(s));
    const secs = first.concat(r.sections.filter((s) => !first.includes(s)));
    // one short paragraph: only items with no gluten listed have a box to tick, and each section's Avoid items
    // fold under it saying they can't be added
    let html = "<p>" + esc(cfg.intro || ORDER_INTRO) + (crossContact(r) ? " The card ends with " + esc(possessive(r.name)) + " own cross-contact warning." : "") + " " + kitchenNote(r) + ".</p>";
    for (const s of secs) {
      const ok = r.items.filter((i) => i.section === s && canOrder(i));
      const av = r.avoid.filter((a) => a.section === s);
      if (!ok.length && !av.length) continue;
      html += "<h3>" + esc(shortSection(s)) + "</h3>";
      let sub = null;
      for (const i of ok) {
        if ((i.sub || "") !== sub) { sub = i.sub || ""; if (sub) html += '<div class="sub-h">' + esc(cap(sub)) + "</div>"; }
        const k = favKey(r, i);
        // only a tag that adds something ("Any milk except oat", "Ask"): every tickable item has no gluten listed
        const [cls, label] = tagFor(r, i);
        html += '<label class="o-row"><input type="checkbox" data-key="' + esc(k) + '"' + (keys.has(k) ? " checked" : "") + '><span class="nm">' + esc(i.name) +
          (i.order === "modify" ? "<small>" + esc(i.note) + "</small>" : i.original ? '<small lang="' + esc(r.language || "") + '">' + esc(i.original) + "</small>" : "") +
          "</span>" + (cls === "t-asis" ? "" : '<span class="tag ' + cls + '">' + esc(label) + "</span>") + "</label>";
      }
      if (av.length) {
        html += '<details class="o-avoid"><summary>' + av.length + (av.length === 1 ? " item" : " items") + " on the Avoid list: can't be added</summary>" +
          av.map((a) => '<div class="o-row off"><span class="nm">' + esc(a.name) + '</span><span class="tag t-bad">' + esc(avoidTag(a)) + "</span></div>").join("") +
          "</details>";
      }
    }
    $("orderTitle").textContent = "Build an order"; // the restaurant is in the header and on the card
    $("orderBody").innerHTML = html;
    renderOrderFoot(r);
  }
  // One line of an order or a usual: what staff will be asked for, what's wrong if anything, the milk, and a way out of
  // it. A milk that's gone has to be chosen again: nothing stands in for it.
  const heldNote = (lines) => { const bad = lines.filter((l) => l.why); return bad.length ? '<div class="chg-note bad"><b>Staff card held back:</b> ' + esc(problems(bad)) + ".</div>" : ""; };
  function lineHtml(r, l, only) {
    const opts = l.i ? choices(l.i) : [], label = (r && r.optionLabel) || "option", k = esc(l.x.key);
    return '<div class="u-line"><span class="nm"><b>' + esc(l.name) + "</b>" + (l.why ? '<span class="u-bad">' + esc(l.why.charAt(0).toUpperCase() + l.why.slice(1)) + "</span>"
      : "<small>" + esc([shortSection(l.i.section), l.i.order === "asis" ? "" : orderLine(r, l.i, l.opt)].filter(Boolean).join(" · ")) + "</small>") + "</span>" +
      (only ? "" : '<button type="button" class="link-btn" data-line-out="' + k + '">Remove<span class="vh"> ' + esc(l.name) + "</span></button>") +
      (opts.length || (l.i && l.why) ? '<label class="field">' + esc(cap(label)) + '<span class="vh"> for ' + esc(l.name) + '</span><select data-opt="' + k + '">' +
        (l.why ? '<option value="?" selected disabled>Choose again</option>' : "") + '<option value="">' + (opts.length ? "Any of these" : "As it's listed now") + "</option>" +
        opts.map((o) => '<option value="' + esc(o) + '"' + (o === l.opt ? " selected" : "") + ">" + esc(cap(o)) + "</option>").join("") + "</select></label>" : "") + "</div>";
  }
  function renderOrderFoot(r) {
    const mine = orderLines(r), n = mine.length;
    $("orderMine").innerHTML = heldNote(mine) + (n ? "<h3>In your order</h3>" + mine.map((l) => lineHtml(r, l)).join("") : "");
    $("orderSave").hidden = !n;
    $("orderCount").textContent = n ? n + (n === 1 ? " item" : " items") + " in your order" : "Nothing ticked yet";
    $("orderCard").disabled = !n || mine.some((l) => l.why);
    $("orderClear").hidden = !n;
  }
  let orderFor = null; // the restaurant whose order the builder shows
  function openOrder(r) {
    if (!r) return;
    orderFor = r;
    $("usualName").value = "";
    renderOrder(r);
    openDialog($("order"));
  }
  const openOrderCard = (r) => showStaff({ rid: r.id, saved: orderLines(r).map((l) => l.x) });
  // newer menus, or a change in the sheet: drawn again where it was
  function redrawOrder() { const y = $("order").scrollTop; renderOrder(orderFor); $("order").scrollTop = y; syncOrderButtons(orderFor); }
  $("orderBody").addEventListener("change", (e) => {
    const cb = e.target.closest("input[data-key]");
    if (!cb || !orderFor) return;
    cb.checked = toggleOrder(orderFor, cb.dataset.key) === true;
    const y = cb.getBoundingClientRect().top; // "In your order" grows above the list: the row just ticked stays under the finger
    renderOrderFoot(orderFor);
    $("order").scrollTop += cb.getBoundingClientRect().top - y;
  });
  $("orderClear").addEventListener("click", () => { if (!orderFor) return; setOrder(orderFor, []); renderOrder(orderFor); syncOrderButtons(orderFor); });
  $("orderCard").addEventListener("click", () => { if (orderFor) openOrderCard(orderFor); });
  $("order").addEventListener("close", () => { orderFor = null; renderOrderBar(); });
  function toggleOrderButton(key) {
    const r = byId(key.split("|")[0]);
    if (!r) return;
    const on = toggleOrder(r, key);
    if (on !== null && orderKept) toast(on ? "Added to your " + r.name + " order (" + orderLines(r).length + ")" : "Taken out of your " + r.name + " order");
  }

  // ---------- usual orders: an order kept under a name, shown to staff from Home ----------
  // Checked against the menu as it is now every time it's drawn or shown. With anything moved to the Avoid list, gone, or
  // no longer listed with the milk chosen, its card is held back and what changed is named, until it's sorted out here.
  const USUALS_KEY = "gf-usuals"; // [{ name, rid, place: the restaurant's name, items: as order.js keeps them }]
  const USUAL_MAX = 40; // letters in a name
  const usuals = (() => {
    const text = (...v) => v.every((x) => typeof x === "string");
    try { return JSON.parse(store.get(USUALS_KEY) || "[]").filter((u) => u && text(u.name, u.rid, u.place) && Array.isArray(u.items) && u.items.length && u.items.every((x) => x && text(x.key, x.name, x.opt))); }
    catch (e) { return []; }
  })();
  const saveUsuals = () => store.set(USUALS_KEY, JSON.stringify(usuals)) || noRoom();
  const usualLines = (u) => checkItems(byId(u.rid), u.items);
  const usualPlace = (u) => (byId(u.rid) || { name: u.place }).name;
  function renderUsuals() { // on Home and at the top of Saved
    $("usualPart").hidden = !data || !usuals.length || !["home", "saved"].includes(page);
    $("usuals").innerHTML = $("usualPart").hidden ? "" : usuals.map((u, n) => {
      const r = byId(u.rid), lines = usualLines(u), held = lines.some((l) => l.why);
      return '<div class="usual"><button type="button" class="u-main" data-usual="' + n + '">' + logoHtml(usualPlace(u), r && r.logo) + '<span class="po-main"><b>' + esc(u.name) + "</b><span>" +
        esc(usualPlace(u) + " · " + lines.map((l) => (l.why ? l.name : withOpt(r, l))).join(", ")) + "</span>" + (held ? '<span class="u-bad">Staff card held back</span>' : "") + "</span></button>" +
        '<button type="button" class="' + (held ? "pill" : "pill-btn") + '" data-usual-card="' + n + '">' + (held ? "Check it" : "Show staff") + '<span class="vh">, ' + esc(u.name) + "</span></button></div>";
    }).join("");
  }
  const usualAlerts = () => usuals.map((u, n) => [u, n, usualLines(u).filter((l) => l.why)]).filter(([u, , bad]) => bad.length && (selected === ALL || u.rid === selected))
    .map(([u, n, bad]) => '<button type="button" class="fa-row fa-go" data-usual="' + n + '"><span>Your usual <b>' + esc(u.name) + "</b> at " + esc(usualPlace(u)) + " is held back: " + esc(problems(bad)) +
      ". <u>Check it</u> &rsaquo;</span></button>");
  function saveUsual() {
    const name = $("usualName").value.trim().slice(0, USUAL_MAX), r = orderFor, mine = orderLines(r);
    if (!name) { toast("Give it a name first, such as Monday coffee"); $("usualName").focus(); return; }
    if (mine.some((l) => l.why)) { toast("First sort out what's marked: " + problems(mine.filter((l) => l.why))); return; }
    const u = { name, rid: r.id, place: r.name, items: mine.map((l) => keepItem(r, l.i, l.opt)) };
    const n = usuals.findIndex((x) => x.rid === r.id && norm(x.name) === norm(name));
    const was = usuals.slice();
    if (n < 0) usuals.push(u); else usuals[n] = u; // the same name here again is the same usual, changed
    if (!saveUsuals()) { usuals.splice(0, usuals.length, ...was); return; }
    $("usualName").value = "";
    toast((n < 0 ? "Saved " : "Updated ") + name + ". It's on Home, ready to show staff.");
    renderFavAlerts();
  }
  $("usualName").addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); saveUsual(); } }); // not the sheet's Done
  let usualNow = null; // the usual whose sheet is open
  function openUsual(u) { usualNow = u; renderUsual(); openDialog($("usual")); }
  function renderUsual() {
    const u = usualNow, r = byId(u.rid), lines = usualLines(u), bad = lines.filter((l) => l.why);
    $("usualTitle").textContent = u.name;
    $("usualBody").innerHTML = heldNote(lines) + "<h3>" + esc(usualPlace(u)) + "</h3>" + lines.map((l) => lineHtml(r, l, lines.length === 1)).join("") +
      (r ? '<p class="muted">Checked against ' + esc(possessive(r.name)) + " menu in this app each time you open it. To add something, build the order again and save it with the same name.</p>" +
        '<p><a class="link-btn" href="#' + esc(r.id) + '">Open the menu &rsaquo;</a></p>' : "");
    $("usualCard").disabled = !!bad.length;
    $("usualDelete").textContent = "Delete";
  }
  function usualChanged() { saveUsuals(); renderUsual(); renderUsuals(); renderFavAlerts(); }
  $("usualCard").addEventListener("click", () => showUsual(usualNow));
  $("usualDelete").addEventListener("click", (e) => {
    if (e.target.textContent === "Delete") { e.target.textContent = "Delete it?"; return; } // it sits beside Show staff, so it takes a second tap
    const n = usuals.indexOf(usualNow), { name } = usuals.splice(n, 1)[0];
    if (!saveUsuals()) { usuals.splice(n, 0, usualNow); return; }
    $("usual").close();
    render();
    focusTitle();
    toast("Deleted " + name);
  });
  $("usual").addEventListener("close", () => { usualNow = null; });
  // a usual with anything wrong opens its own sheet, which names it, and never a card
  const showUsual = (u) => (usualLines(u).some((l) => l.why) ? openUsual(u) : showStaff({ rid: u.rid, saved: u.items, name: u.name }));
  // the lines of both sheets: a milk chosen, or an item taken out
  function chooseOpt(k, opt) {
    if (usualNow) { usualNow.items.find((x) => x.key === k).opt = opt; usualChanged(); return; }
    if (opt) orderOpts[k] = opt; else delete orderOpts[k];
    saveOrders();
    redrawOrder();
  }
  document.addEventListener("change", (e) => {
    const s = e.target.closest("select[data-opt]"), sheet = s && s.closest("dialog");
    if (!s) return;
    chooseOpt(s.dataset.opt, s.value);
    focusOpt(sheet, s.dataset.opt);
  });
  function focusOpt(sheet, k) { // the same milk box, drawn again
    const s = [...sheet.querySelectorAll("select[data-opt]")].find((x) => x.dataset.opt === k);
    if (s) s.focus({ preventScroll: true });
  }
  function dropLine(k, b) {
    const sheet = b.closest("dialog");
    if (usualNow) { usualNow.items = usualNow.items.filter((x) => x.key !== k); usualChanged(); }
    else { setOrder(orderFor, orders[orderFor.id].filter((x) => x !== k)); redrawOrder(); }
    sheet.querySelector(".sheet-head .link-btn").focus({ preventScroll: true });
  }
  // newer menus came in under an open sheet: each is checked again, the card last (it's on top, and closes if it's held back)
  function recheckSheets() {
    const at = document.activeElement, opt = at && at.dataset.opt; // a milk box being used is drawn again: the keyboard and VoiceOver stay on it
    const sheet = orderFor ? $("order") : usualNow ? $("usual") : null;
    if (orderFor) { orderFor = byId(orderFor.id); if (orderFor) redrawOrder(); else $("order").close(); }
    if (usualNow) renderUsual();
    if (opt) focusOpt(sheet, opt);
    const bad = (orderFor ? orderLines(orderFor) : usualNow ? usualLines(usualNow) : []).filter((l) => l.why);
    if (bad.length) { sheet.scrollTop = 0; toast(problems(bad)); } // said where it can be read, however far down the sheet was
    if (card) showStaff(card);
  }

  // ---------- add a menu (owner only): uploads go to inbox/ on the "uploads" branch, never to main ----------
  const KEY_KEY = "gf-github-key";
  const UPLOAD_BRANCH = "uploads";
  const repo = (() => {
    const m = location.hostname.match(/^([^.]+)\.github\.io$/);
    const seg = location.pathname.split("/").filter(Boolean)[0];
    return m && seg ? { owner: m[1], name: seg } : { owner: "T-800IsInevitable", name: "gf-drinks" };
  })();
  const api = (path, opts = {}) => fetch("https://api.github.com/repos/" + repo.owner + "/" + repo.name + path, {
    ...opts,
    headers: { Accept: "application/vnd.github+json", Authorization: "Bearer " + store.get(KEY_KEY), "X-GitHub-Api-Version": "2022-11-28", ...(opts.headers || {}) },
  });
  function showUploadState() {
    const has = !!store.get(KEY_KEY);
    $("keySetup").hidden = has;
    $("uploadFields").hidden = !has;
    $("ownerKey").hidden = has; // folded away at the very bottom: anyone else never needs it
    $("repoName").textContent = repo.name;
    // what the button does from this phone: files it (with the key), or sends it to the owner in a message. Without
    // the key the words are plain steps: nothing about GitHub, links or filing
    $("reqHow").textContent = has ? "Know somewhere that should be here? Its own allergen information is looked up and added for you to approve."
      : "Know somewhere that should be here? Fill this in and tap Send. It goes to whoever shared this app with you, in Messages or any app you choose, and they add it.";
    $("cityHow").textContent = has
      ? "Name a city, and the places there that say everything they serve is gluten free are found through coeliac guides and checked against their own websites, for you to approve."
      : "Want a whole city? Fill this in and tap Send, the same way. The places there that say everything they serve is gluten free are then found and checked, and added.";
    ["reqSend", "citySend"].forEach((id) => { $(id).textContent = has ? "Ask for it" : "Send…"; });
  }
  function openAddMenu() {
    showUploadState();
    renderRequests();
    $("upStatus").textContent = "";
    $("reqStatus").textContent = "";
    $("cityStatus").textContent = "";
    openDialog($("upload"));
  }
  $("openUpload").addEventListener("click", openAddMenu);
  $("uploadClose").addEventListener("click", () => $("upload").close());
  $("upload").addEventListener("click", (e) => { if (e.target === $("upload")) $("upload").close(); });
  $("keySave").addEventListener("click", async () => {
    const k = $("keyInput").value.trim();
    if (!k) { toast("Paste your GitHub key first"); return; }
    store.set(KEY_KEY, k);
    try {
      const res = await api("");
      const info = res.ok ? await res.json() : null;
      if (!info || !(info.permissions && info.permissions.push)) throw new Error(res.status);
      // that says what the account may do, not the key: a key with Contents read-only passes it. So write a tiny
      // file GitHub keeps loose, in no folder or commit, which only a key that can upload is allowed to
      if (!(await send("/git/blobs", { content: "key check", encoding: "utf-8" })).ok) throw new Error("read-only");
      $("keyInput").value = "";
      toast("Key saved");
      showUploadState();
    } catch (e) {
      store.remove(KEY_KEY);
      if (e instanceof TypeError) { toast("Couldn't reach GitHub to check that key. Check your signal, then save it again."); return; } // what was pasted stays in the box
      toast("That key can't upload to " + repo.name + ". Check " + repo.name + " is picked and Contents is Read and write.");
    }
  });
  // A big "Take photos or choose a PDF" button stands in for the browser's own file box, with a small preview of each pick
  function filePreview(input, box) {
    const show = () => {
      box.querySelectorAll("img").forEach((i) => URL.revokeObjectURL(i.src));
      box.textContent = "";
      const files = [...input.files];
      files.forEach((f) => {
        const t = document.createElement("span");
        t.className = "thumb";
        if (/^image\//.test(f.type)) {
          const img = document.createElement("img");
          img.alt = f.name;
          img.src = URL.createObjectURL(f);
          t.appendChild(img);
        } else {
          t.append("PDF");
          const small = document.createElement("small");
          small.textContent = f.name;
          t.appendChild(small);
        }
        box.appendChild(t);
      });
      if (files.length) {
        const c = document.createElement("span");
        c.className = "thumb-count";
        c.textContent = files.length === 1 ? "1 file chosen" : files.length + " files chosen";
        box.appendChild(c);
      }
    };
    input.addEventListener("change", show);
    return show;
  }
  const showShareFiles = filePreview($("shareFiles"), $("shareThumbs"));
  const showUpFiles = filePreview($("upFiles"), $("upThumbs"));
  // Anyone without the key sends the menu to the owner through the iPhone share sheet (Messages, WhatsApp, Mail…)
  $("shareSend").addEventListener("click", async () => {
    const files = [...$("shareFiles").files];
    const status = $("shareStatus");
    status.classList.remove("done");
    if (!files.length) { status.textContent = "Pick at least one photo or PDF of the allergen menu first."; return; }
    const name = $("shareName").value.trim();
    const msg = { files, title: "Allergen menu", text: "Allergen menu" + (name ? " for " + name : "") + ", for Twoo's Treat Temple" };
    if (!(navigator.canShare && navigator.canShare({ files }))) {
      status.textContent = "This phone can't send files from here. Send the photos by message instead.";
      return;
    }
    try {
      await navigator.share(msg);
      status.textContent = "Sent. Thank you!";
      status.classList.add("done");
      $("shareFiles").value = "";
      showShareFiles();
    } catch (e) {
      if (e.name !== "AbortError") status.textContent = "Couldn't send: " + e.message + ". Send the photos by message instead.";
    }
  });
  $("keyForget").addEventListener("click", () => { store.remove(KEY_KEY); showUploadState(); toast("Key removed from this phone"); });

  const slug = (s) => s.toLowerCase().normalize("NFKD").replace(/[̀-ͯ]/g, "").replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 40) || "menu";
  const toB64 = (blob) => new Promise((ok, bad) => {
    const fr = new FileReader();
    fr.onload = () => ok(String(fr.result).split(",")[1]);
    fr.onerror = () => bad(fr.error);
    fr.readAsDataURL(blob);
  });
  // Photos (including iPhone HEIC) are re-saved as JPEG, max 2400px, so they're readable and small.
  async function toJpeg(file) {
    const url = URL.createObjectURL(file);
    try {
      const img = await new Promise((ok, bad) => {
        const i = new Image();
        i.onload = () => ok(i);
        i.onerror = () => bad(new Error("couldn't read the photo " + file.name));
        i.src = url;
      });
      const scale = Math.min(1, 2400 / Math.max(img.naturalWidth, img.naturalHeight));
      const c = document.createElement("canvas");
      c.width = Math.round(img.naturalWidth * scale);
      c.height = Math.round(img.naturalHeight * scale);
      c.getContext("2d").drawImage(img, 0, 0, c.width, c.height);
      return await new Promise((ok, bad) => c.toBlob((b) => (b ? ok(b) : bad(new Error("couldn't save the photo " + file.name))), "image/jpeg", 0.88));
    } finally { URL.revokeObjectURL(url); }
  }
  // GitHub's answer, or an error saying what went wrong. 401 means the saved key has expired or been deleted; a 403
  // that isn't GitHub's rate limit means the key works but may not write here. Either way it's removed, and
  // keyTrouble() says which. A rate limit is GitHub's, not the key's: the key stays.
  async function gh(res, what) {
    if (res.ok) return res.json();
    const body = await res.json().catch(() => ({}));
    const limited = res.status === 429 || res.headers.get("x-ratelimit-remaining") === "0" || /rate limit/i.test(body.message || "");
    if (res.status === 401 || (res.status === 403 && !limited)) {
      store.remove(KEY_KEY);
      throw new Error(res.status === 401 ? "EXPIRED_KEY" : "KEY_CANT_WRITE");
    }
    const err = new Error(limited ? "GitHub is limiting uploads for now, so wait an hour" : (body.message || "HTTP " + res.status) + " while " + what);
    err.status = res.status;
    throw err;
  }
  const keyTrouble = (err) => err.message === "EXPIRED_KEY" ? "This GitHub key no longer works: it has expired or been deleted. Make a new one below."
    : err.message === "KEY_CANT_WRITE" ? "GitHub turned this key away: it can't write to " + repo.name + ". Make a new one below, with " + repo.name + " picked and Contents set to Read and write."
    : "";
  const send = (path, body, method = "POST") => api(path, { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  // Every file goes into one commit (the files, then the folder, then the commit, then moving the branch on to it),
  // so an upload arrives whole or not at all: a half-finished folder is never left for the daily scan.
  // Returns false if the same files were already there (an earlier try that worked but whose answer was lost).
  async function commitFiles(files, message) {
    const entries = [];
    for (const f of files) {
      const blob = await gh(await send("/git/blobs", { content: f.b64, encoding: "base64" }), "saving " + f.path.split("/").pop());
      entries.push({ path: f.path, mode: "100644", type: "blob", sha: blob.sha });
    }
    for (let tries = 1; ; tries++) {
      const ref = await api("/git/ref/heads/" + UPLOAD_BRANCH);
      const fresh = ref.status === 404; // the first upload starts the branch from main
      const parent = (await gh(fresh ? await api("/git/ref/heads/main") : ref, "reading the branch")).object.sha;
      const base = (await gh(await api("/git/commits/" + parent), "reading the branch")).tree.sha;
      const tree = (await gh(await send("/git/trees", { base_tree: base, tree: entries }), "saving the folder")).sha;
      if (tree === base && !fresh) return false;
      // the app's own name as the author, so an upload never reads as a commit the owner made by hand
      const commit = (await gh(await send("/git/commits", { message, tree, parents: [parent], author: { name: "Twoo's Treat Temple app", email: "app@gf-drinks.invalid" } }), "saving the upload")).sha;
      const moved = fresh ? await send("/git/refs", { ref: "refs/heads/" + UPLOAD_BRANCH, sha: commit })
        : await send("/git/refs/heads/" + UPLOAD_BRANCH, { sha: commit, force: false }, "PATCH");
      if (moved.ok) return true;
      // the branch moved (or was made) in the meantime: build on top of it and try again
      if (tries < 3 && (moved.status === 422 || moved.status === 409)) continue;
      await gh(moved, "finishing the upload");
    }
  }
  // What's being uploaded, kept until it arrives, so trying again sends the same folder and the same files:
  // a retry after a lost answer can't make a second copy.
  let pending = null;
  $("uploadForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const name = $("upName").value.trim();
    const area = $("upArea").value.trim();
    const notes = $("upNotes").value.trim();
    const files = [...$("upFiles").files];
    const status = $("upStatus");
    status.classList.remove("done");
    if (!name || !area || !files.length) { status.textContent = "Add the restaurant, the city or country, and at least one file."; return; }
    const btn = $("upSend");
    btn.disabled = true;
    const key = JSON.stringify([name, area, notes, files.map((f) => [f.name, f.size, f.lastModified])]);
    try {
      if (!pending || pending.key !== key) {
        const now = new Date();
        const folder = "inbox/" + now.toISOString().slice(0, 16).replace(/:/g, "") + "-" + slug(name) + "-" + slug(area);
        const out = [];
        let n = 0;
        for (const f of files) {
          n++;
          status.textContent = "Getting file " + n + " of " + files.length + " ready…";
          const isPdf = f.type === "application/pdf" || /\.pdf$/i.test(f.name);
          const fname = isPdf ? (files.length > 1 ? "menu-" + n + ".pdf" : "menu.pdf") : "page-" + n + ".jpg";
          out.push({ path: folder + "/" + fname, b64: await toB64(isPdf ? f : await toJpeg(f)) });
        }
        const meta = { restaurant: name, area, notes, files: files.length, uploadedAt: now.toISOString(), uploadedFrom: "Twoo's Treat Temple app" };
        out.push({ path: folder + "/upload.json", b64: btoa(unescape(encodeURIComponent(JSON.stringify(meta, null, 2)))) });
        pending = { key, folder, files: out };
      }
      status.textContent = "Uploading…";
      await commitFiles(pending.files, "Upload " + name + " menu (" + pending.folder.split("/").pop() + ")");
      pending = null;
      status.textContent = "Uploaded. It'll be scanned within a day and sent to GitHub for you to approve.";
      status.classList.add("done");
      $("uploadForm").reset();
      showUpFiles();
      toast("Menu uploaded");
    } catch (err) {
      if (keyTrouble(err)) {
        status.textContent = keyTrouble(err);
        showUploadState();
      } else {
        const why = err instanceof TypeError ? "no connection" : err.message; // fetch fails with a TypeError offline
        status.textContent = "The upload didn't finish (" + why + "). Try again when you have signal: it's safe, and it won't make a second copy.";
      }
    } finally {
      btn.disabled = false;
    }
  });

  // ---------- ask for a place by name ----------
  // The app can't look a place up itself (no server, and its security policy allows only GitHub), so the name goes
  // where the scan routine already looks: inbox/requests/ on the uploads branch, from the phone with the upload key,
  // or as a link to that phone from any other. The routine finds the place's own allergen information and opens a
  // pull request; nothing reaches the app without the owner's merge.
  // A whole city goes the same way, as a request with kind "city" (area is then its country): the routine finds the
  // places there that say everything is gluten free and opens a pull request adding the city to cities.json.
  const REQ_KEY = "gf-requests"; // asked for from this phone: [{ kind?: "city", name, area, url, at, how: "filed" | "shared" }]
  const requests = (() => { try { const a = JSON.parse(store.get(REQ_KEY) || "[]"); return Array.isArray(a) ? a.filter((q) => q && typeof q.name === "string").slice(-30) : []; } catch (e) { return []; } })();
  const saveRequests = () => store.set(REQ_KEY, JSON.stringify(requests.slice(-30)));
  const sameName = (a, b) => norm(a).replace(/[^a-z0-9]/g, "") === norm(b).replace(/[^a-z0-9]/g, "");
  const inApp = (name) => (data ? data.restaurants.find((r) => sameName(r.name, name) || (Array.isArray(r.osm) && r.osm.some((o) => sameName(o, name)))) : null);
  const cityInApp = (name) => Object.keys(cities).find((id) => sameName(cities[id].name, name)) || "";
  const isCityReq = (q) => q.kind === "city";
  function renderRequests() {
    const el = $("reqList");
    el.hidden = !requests.length;
    // honest about where each one stands: in the app, or asked on a date and not in yet (and after a week, worth asking about)
    el.innerHTML = requests.length ? "<p><b>Asked for from this phone</b></p><ul class=\"req-list\">" + requests.slice().reverse().map((q) => {
      const r = isCityReq(q) ? null : inApp(q.name), cid = isCityReq(q) ? cityInApp(q.name) : "";
      const old = Date.now() - new Date(q.at || 0).getTime() > (isCityReq(q) ? 14 : 7) * 864e5; // a city takes longer to check
      return "<li>" + (isCityReq(q) ? "The city of " : "") + esc(q.name) + (q.area ? " (" + esc(q.area) + ")" : "") + ": " + (r || cid
        ? 'in the app <button type="button" class="link-btn" ' + (cid ? 'data-gotocity-req="' + esc(cid) : 'data-gotorest-req="' + esc(r.id)) + '">Open &rsaquo;</button>'
        : (q.how === "filed" ? "asked " : "sent ") + esc(fmtDate(String(q.at || "").slice(0, 10))) + " · not in the app yet" + (old ? " · ask whoever looks after the app whether it was found" : "")) + "</li>";
    }).join("") + "</ul>" : "";
  }
  const requestLink = (q) => appUrl() + "#request=" + toB64url(JSON.stringify({ v: 1, name: q.name, area: q.area, url: q.url, ...(isCityReq(q) ? { kind: "city" } : {}) }));
  function readRequestCode(code) {
    try {
      const d = JSON.parse(fromB64url(code));
      const s = (v, n) => (typeof v === "string" ? v.trim().slice(0, n) : "");
      const q = { name: s(d.name, 80), area: s(d.area, 60), url: s(d.url, 200) };
      if (d.kind === "city") { q.kind = "city"; q.url = ""; }
      if (!/^https:\/\/[^\s/]+\.[^\s/]+/.test(q.url)) q.url = "";
      return q.name ? q : null;
    } catch (e) { return null; }
  }
  // The form's fields and wording for each kind of request
  const ASK = {
    place: { name: "reqName", area: "reqArea", url: "reqUrl", btn: "reqSend", status: "reqStatus",
      missing: "Add the place's name and its city or country.",
      filed: "Asked. Its allergen information will be looked up and sent to GitHub for you to approve.",
      share: (q) => ["Please add " + q.name + " to Treat Temple", "Could you add " + q.name + " (" + q.area + ") to Twoo's Treat Temple? Open this link on your phone to file it."] },
    city: { name: "cityName", area: "cityCountry", btn: "citySend", status: "cityStatus",
      missing: "Add the city and its country.",
      filed: "Asked. Its places will be looked up and checked, and sent to GitHub for you to approve. A city takes a little longer than a place.",
      share: (q) => ["Please add " + q.name + " to Treat Temple", "Could you add the places in " + q.name + " (" + q.area + ") to Twoo's Treat Temple? Open this link on your phone to file it."] },
  };
  async function askFor(kind) {
    const f = ASK[kind];
    const name = $(f.name).value.trim(), area = $(f.area).value.trim();
    let url = f.url ? $(f.url).value.trim() : "";
    const status = $(f.status);
    status.classList.remove("done");
    if (!name || !area) { status.textContent = f.missing; return; }
    if (url && !/^https?:\/\//i.test(url)) url = "https://" + url;
    if (url && !/^https:\/\/[^\s/]+\.[^\s/]+/.test(url)) { status.textContent = "That website address doesn't look right. Leave it out if you're not sure."; return; }
    const have = kind === "city" ? null : inApp(name), haveCity = kind === "city" ? cityInApp(name) : "";
    if (have) {
      status.innerHTML = "<b>" + esc(have.name) + "</b> is already in the app. " + '<button type="button" class="link-btn" data-gotorest-req="' + esc(have.id) + '">Open it &rsaquo;</button>';
      return;
    }
    if (haveCity) {
      status.innerHTML = "<b>" + esc(cities[haveCity].name) + "</b> is already in the app. " + '<button type="button" class="link-btn" data-gotocity-req="' + esc(haveCity) + '">Open it &rsaquo;</button>';
      return;
    }
    const q = { ...(kind === "city" ? { kind } : {}), name, area, url, at: new Date().toISOString() };
    const btn = $(f.btn);
    btn.disabled = true;
    try {
      if (store.get(KEY_KEY)) {
        status.textContent = "Sending…";
        const file = "inbox/requests/" + q.at.slice(0, 16).replace(/:/g, "") + "-" + (kind === "city" ? "city-" : "") + slug(name) + "-" + slug(area) + ".json";
        const meta = { ...(kind === "city" ? { kind } : {}), name, area, url, requestedAt: q.at, requestedFrom: "Twoo's Treat Temple app" };
        await commitFiles([{ path: file, b64: btoa(unescape(encodeURIComponent(JSON.stringify(meta, null, 2)))) }], "Request " + (kind === "city" ? "the city of " : "") + name + " (" + area + ")");
        q.how = "filed";
        status.textContent = f.filed;
      } else {
        const [title, text] = f.share(q);
        const sent = await shareOrCopy(title, text, requestLink(q), "Link copied. Send it to whoever looks after the app.");
        if (!sent) { status.textContent = "Not sent."; return; }
        q.how = "shared";
        status.textContent = "Sent. Thank you! It's listed below until it's in the app.";
      }
      status.classList.add("done");
      requests.push(q);
      saveRequests();
      renderRequests();
      [f.name, f.area, f.url].filter(Boolean).forEach((id) => { $(id).value = ""; });
    } catch (err) {
      if (keyTrouble(err)) { status.textContent = keyTrouble(err); showUploadState(); }
      else status.textContent = "It didn't send (" + (err instanceof TypeError ? "no connection" : err.message) + "). Try again when you have signal.";
    } finally {
      btn.disabled = false;
    }
  }
  Object.keys(ASK).forEach((kind) => {
    const f = ASK[kind];
    $(f.btn).addEventListener("click", () => askFor(kind));
    [f.name, f.area, f.url].filter(Boolean).forEach((id) => $(id).addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); askFor(kind); } }));
  });
  // the city form, from a city list's "A city not here?": scrolled to, rather than focused, so no keyboard jumps up unasked
  function openAskCity() {
    openAddMenu();
    $("cityAsk").scrollIntoView({ block: "start" });
  }
  // a request link (#request=...) from another phone fills the fields in; a tap on Ask for it files it (a link alone files nothing)
  function openRequestFrom(code) {
    const q = readRequestCode(code);
    if (!q) { toast("That request link is damaged. Ask for it to be sent again."); return; }
    const f = ASK[isCityReq(q) ? "city" : "place"];
    openAddMenu();
    $(f.name).value = q.name;
    $(f.area).value = q.area;
    if (f.url) $(f.url).value = q.url;
    $(f.status).textContent = store.get(KEY_KEY) ? "From a link. Tap Ask for it to file it."
      : "From a link. To file it from this phone, add the GitHub key under I'm the app's owner at the bottom, then tap Ask for it.";
    $(f.name).focus();
  }

  // ---------- share an item, and "Something wrong?" ----------
  function openReport(subject, lines) {
    $("reportSubject").textContent = subject;
    $("reportText").value = ["Something looks wrong in Twoo's Treat Temple.", ...lines, "", "What happened: "].join("\n");
    $("reportIssue").hidden = !store.get(KEY_KEY); // only for whoever holds the upload key, which is the app's owner
    openDialog($("report"));
    $("reportText").focus();
    $("reportText").setSelectionRange($("reportText").value.length, $("reportText").value.length);
  }
  function reportItem(r, i) {
    const shown = i.order ? howText(r, i) : "Avoid: " + (i.reason || "contains " + (i.gluten || []).join(" and ").toLowerCase());
    openReport(i.name + " at " + r.name, ["Restaurant: " + r.name, "Item: " + i.name + " (" + shortSection(i.section) + ")", "The app shows: " + shown,
      "Guide: " + plainGuideName(r) + (i.pages && i.pages.length ? ", " + pageText(i.pages).toLowerCase() : ""), "Link: " + itemUrl(r, i)]);
  }
  function reportPlace(p) {
    const c = city();
    openReport(p.name + " in " + c.name, ["Place: " + p.name + " (" + c.name + ")", "The app shows: " + (p.claimLabel || CLAIM_TAGS[p.claim]),
      "List checked: " + fmtDate(c.checked), "Link: " + appUrl() + "#" + region]);
  }
  // share text (or a link) through the phone's share sheet, else copy it; true if it went somewhere
  async function shareOrCopy(title, text, url, copied) {
    if (navigator.share) {
      try { await navigator.share(url ? { title, text, url } : { title, text }); return true; } catch (e) { return false; /* share sheet closed */ }
    }
    try { await navigator.clipboard.writeText(url || text); toast(copied); return true; } catch (e) { toast(url || "Couldn't copy it. Select the text and copy it by hand."); return false; }
  }
  const shareLink = (title, text, url) => shareOrCopy(title, text, url, "Link copied");
  $("reportSend").addEventListener("click", async () => {
    if (await shareOrCopy("Something wrong in Treat Temple", $("reportText").value, "", "Message copied. Paste it into a message.")) $("report").close();
  });
  $("reportIssue").addEventListener("click", () => {
    const [first, ...rest] = $("reportText").value.split("\n").filter((l) => l.trim());
    const subject = $("reportSubject").textContent;
    window.open("https://github.com/" + repo.owner + "/" + repo.name + "/issues/new?title=" + encodeURIComponent("Something wrong: " + subject) +
      "&body=" + encodeURIComponent([first, ...rest].join("\n")), "_blank", "noopener");
  });
  $("reportClose").addEventListener("click", () => $("report").close());

  // ---------- a link to one item (#restaurant/item) ----------
  // its restaurant's page is showing already (show()); the address is left as that page's
  function openItem(r, sl) {
    history.replaceState(history.state, "", "#" + r.id);
    const found = r.items.concat(r.avoid).find((x) => itemSlug(r, x) === sl);
    if (!found) { // renamed or gone since the link was made: open the restaurant with the closest matches searched for
      $("q").value = sl.split("--")[0].replace(/-/g, " ");
      render();
      toast("That item has changed, so here are the closest matches");
      return;
    }
    if (!visible(kindOf(found))) { pick = { straight: false, change: false, gluten: false }; store.set(PICK_KEY, JSON.stringify(pick)); }
    if (!inCourse(found)) { course = "all"; store.set(COURSE_KEY, course); } // a linked item in the other half still opens
    if (!r.items.includes(found)) avoidUser = true;
    render();
    const row = menuRows().find((d) => d.dataset.slug === sl);
    if (!row) return;
    row.open = true;
    window.scrollTo({ top: Math.max(0, row.getBoundingClientRect().top + window.scrollY - topEl.offsetHeight - 12) });
  }

  // ---------- favourites in a link: back them up, or move them to another phone ----------
  // The link holds the saved keys (restaurant|section|name, or city:<id>|place) as base64url JSON after #favs=
  const toB64url = (str) => btoa(unescape(encodeURIComponent(str))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  const fromB64url = (code) => decodeURIComponent(escape(atob(code.replace(/-/g, "+").replace(/_/g, "/"))));
  // The link carries the notes too (v2, "n"), so a backup or a move to another phone keeps them. A link from an
  // older release has none, and an older release ignores them.
  const favsLink = () => appUrl() + "#favs=" + toB64url(JSON.stringify({ v: 2, f: [...favs].sort(), n: Object.fromEntries(Object.entries(notes).slice(0, 200)) }));
  function readFavsCode(code) {
    try {
      const d = JSON.parse(fromB64url(code));
      const keyOk = (k) => typeof k === "string" && k.length > 2 && k.length <= 300 && k.includes("|");
      const keys = (Array.isArray(d && d.f) ? d.f : []).filter(keyOk).slice(0, 500);
      const got = {};
      Object.entries(d && d.n && typeof d.n === "object" ? d.n : {}).slice(0, 200).forEach(([k, t]) => { if (keyOk(k) && typeof t === "string" && t.trim()) got[k] = t.slice(0, NOTE_MAX); });
      return { keys, notes: got };
    } catch (e) { return null; }
  }
  // does a favourite key still name something in the app (for a note that isn't on a favourite): an item with no
  // gluten listed or a listed place, never an Avoid row, so a link can't plant a note under something to avoid
  function keyExists(k) {
    const [head, ...rest] = k.split("|");
    if (head.startsWith("city:")) { const c = cities[head.slice(5)]; return !!c && c.places.some((p) => p.name === rest.join("|")); }
    const r = byId(head);
    const [section, ...nm] = rest;
    const name = nm.join("|");
    return !!r && r.items.some((x) => x.section === section && x.name === name);
  }
  // Sort a link's favourites against this phone and the menus as they are now. A dish whose section was renamed
  // follows its name (as saved favourites do); one now on the Avoid list, or gone, isn't added.
  function sortFavs(keys) {
    const add = new Map(), have = [], skip = [];
    for (const k of keys) {
      const [head, ...restParts] = k.split("|");
      if (head.startsWith("city:")) {
        const name = restParts.join("|"), c = cities[head.slice(5)];
        const label = name + (c ? " (" + c.name + ")" : "");
        if (favs.has(k)) have.push(label);
        else if (!c) skip.push({ label, why: "isn't in this app" });
        else if (!c.places.some((pl) => pl.name === name)) skip.push({ label, why: "is no longer on the list" });
        else add.set(k, label);
        continue;
      }
      const [section, ...nameParts] = restParts;
      const name = nameParts.join("|"), r = byId(head);
      if (!r) { skip.push({ label: name, why: "is from a restaurant not in this app" }); continue; }
      let i = r.items.find((x) => x.section === section && x.name === name);
      let label = name + " at " + r.name;
      if (!i) {
        const f = followed(r, section, name);
        i = f.i || (f.was.length < 2 && f.named.length === 1 && r.items.includes(f.named[0]) ? f.named[0] : null);
        if (i && i.section !== section) label = i.name + " at " + r.name + ", now under " + shortSection(i.section); // seen before it's added
      }
      if (i) { if (favs.has(favKey(r, i))) have.push(label); else add.set(favKey(r, i), label); continue; }
      const a = r.avoid.find((x) => x.section === section && x.name === name) || r.avoid.find((x) => norm(x.name) === norm(name));
      skip.push({ label, why: a ? "is now on the Avoid list" : "is no longer in the guide" });
    }
    return { add, have, skip };
  }
  let importCode = "";
  let importReady = { data: false, cities: false };
  let importing = null;
  function maybeImport() {
    if (!importCode || !importReady.data || !importReady.cities || !data) return;
    const got = readFavsCode(importCode);
    importCode = "";
    if (!got) { toast("That favourites link is damaged. Ask for it to be sent again."); return; }
    importing = sortFavs(got.keys);
    // notes come along for anything still in the app, without replacing a note this phone already has
    importing.notes = Object.fromEntries(Object.entries(got.notes).filter(([k]) => !noteOf(k) && (importing.add.has(k) || favs.has(k) || keyExists(k))));
    // notes left out, and said so: ones this phone already has (kept as they are), and ones on something now on the
    // Avoid list or gone from the app
    const notesKept = Object.keys(got.notes).filter((k) => noteOf(k)).length;
    const notesLeft = Object.keys(got.notes).filter((k) => !noteOf(k) && !importing.notes[k]).length;
    const { add, have, skip } = importing;
    const nNotes = Object.keys(importing.notes).length;
    const li = (t) => "<li>" + esc(t) + "</li>";
    // the notes are shown in full before anything is added: a note from someone else's link shouldn't read as yours unseen
    const noteLabel = (k) => add.get(k) || (k.startsWith("city:") ? k.split("|").slice(1).join("|")
      : k.split("|").slice(2).join("|") + " at " + ((byId(k.split("|")[0]) || {}).name || k.split("|")[0]));
    $("favImportBody").innerHTML =
      (add.size ? "<h3>To add (" + add.size + ")</h3><ul class=\"chg-list\">" + [...add.values()].map(li).join("") + "</ul>" : '<p class="muted">Nothing new to add.</p>') +
      (have.length ? '<p class="muted">' + have.length + (have.length === 1 ? " is" : " are") + " already saved on this phone.</p>" : "") +
      (nNotes ? "<h3>Notes in the link (" + nNotes + ")</h3><ul class=\"chg-list\">" + Object.entries(importing.notes).map(([k, t]) =>
        "<li><b>" + esc(noteLabel(k)) + ":</b> " + esc(t) + "</li>").join("") + "</ul>" : "") +
      (notesKept ? '<p class="muted">' + notesKept + (notesKept === 1 ? " note stays as it is" : " notes stay as they are") + " on this phone, which already has one there.</p>" : "") +
      (notesLeft ? '<p class="muted">' + notesLeft + (notesLeft === 1 ? " note isn't" : " notes aren't") + " added: on something now on the Avoid list, or gone from the app.</p>" : "") +
      (skip.length ? "<h3>Not added (" + skip.length + ")</h3><ul class=\"chg-list\">" + skip.map((x) => li(x.label + " " + x.why + ".")).join("") + "</ul>" : "");
    $("favImportAdd").hidden = !add.size && !nNotes;
    $("favImportAdd").textContent = add.size === 1 ? "Add this to this phone" : add.size ? "Add these " + add.size + " to this phone" : "Add the notes to this phone";
    openDialog($("favImport"));
  }
  $("favImportAdd").addEventListener("click", () => {
    if (!importing) return;
    const n = importing.add.size;
    if (!changeFavs(() => importing.add.forEach((_, k) => favs.add(k)))) return; // the sheet stays, to try again
    const sent = Object.entries(importing.notes || {}), nNotes = sent.filter(([k, t]) => setNote(k, t)).length, lost = sent.length - nNotes;
    if (!n && !nNotes) { noRoom(); return; }
    importing = null;
    goTo("saved");
    toast("Added " + [n && plural(n, "favourite"), nNotes && plural(nNotes, "note")].filter(Boolean).join(" and ") +
      (lost ? ". Couldn't save " + plural(lost, "note") + ": this phone has no room left for the app" : ""));
  });
  $("favImport").addEventListener("close", () => { importing = null; });
  function shareFavs() {
    if (!favs.size) { toast("No favourites to share yet. Open an item and tap ☆ Save."); return; }
    // the link carries every note, so the message and the button say so
    shareLink("My favourites in Twoo's Treat Temple", "My " + favs.size + (favs.size === 1 ? " favourite" : " favourites") + " in Twoo's Treat Temple" +
      (Object.keys(notes).length ? ", with my notes" : "") + ". Open the link to add them.", favsLink());
  }
  const favShareBar = () => favs.size ? '<p class="fav-share"><button type="button" class="link-btn" data-sharefavs>Share my favourites' +
    (Object.keys(notes).length ? " and notes" : "") + " (" + favs.size + ") &rsaquo;</button></p>" : "";

  // ---------- new app code without a restart ----------
  // When the app comes back to the screen it asks for a new service worker. A new release takes over at once (sw.js skips
  // waiting), and then the page reloads by itself if nothing is open, or offers to.
  const idle = () => !topSheet() && !document.querySelector("details.row[open]") && !searching();
  function reloadNow() {
    keepView(); // the reload comes back to this page as it is
    location.reload();
  }
  function updateReady() {
    if (idle()) reloadNow(); else $("updateBar").hidden = false;
  }
  function checkForUpdate() {
    if (!("serviceWorker" in navigator)) return;
    navigator.serviceWorker.getRegistration().then((reg) => reg && reg.update()).catch(() => { /* offline */ });
  }
  $("updateBar").addEventListener("click", reloadNow);

  // ---------- visit diary and trip packs (site/diary.js, site/trips.js) ----------
  // The diary is health information: it stays on this phone and is left out of the favourites link, the error details, every
  // report and every upload. It never changes a tag. A backup file, made and kept by its owner, is the only way out.
  const DIARY_KEY = "gf-diary", DIARY_BACKUP_KEY = "gf-diary-backup";
  let diary = self.gfDiary.load(store.get(DIARY_KEY));
  const saveDiary = () => store.set(DIARY_KEY, JSON.stringify(diary)) || noRoom();
  const labelOf = (list, k) => (list.find(([x]) => x === k) || [])[1];
  function renderDiary() {
    const last = store.get(DIARY_BACKUP_KEY), rest = self.gfDiary.sorted(diary);
    $("diaryList").innerHTML = rest.length ? rest.map((e) => {
      const r = data && data.restaurants.find((x) => x.name === e.place);
      const facts = [fmtDate(e.date), labelOf(CARE, e.care), e.back && "Go back? " + labelOf(BACK, e.back)].filter(Boolean).join(" · ");
      return '<button type="button" class="pick-opt" data-diary="' + esc(e.id) + '">' + (r ? logoHtml(r.name, r.logo) : "") + '<span class="po-main"><b>' + esc(e.place) + "</b><span>" + esc(facts) + "</span>" +
        (e.note ? '<span class="d-note">' + esc(e.note) + "</span>" : "") + "</span></button>";
    }).join("") : '<p class="pick-note">No visits yet. After a meal, note how careful the staff were and whether you would go back.</p>';
    $("diaryBacked").textContent = !rest.length ? "" : last && /^\d{4}-\d{2}-\d{2}$/.test(last) ? "Last backed up " + fmtDate(last) + "." : "Not backed up yet. An iPhone can clear a web app's storage, so save a backup file now and then.";
  }
  let draft = null; // the visit the sheet is showing
  const chipsHtml = (list, now, attr) => list.map(([k, label]) => '<button type="button" aria-pressed="' + (now === k) + '" data-' + attr + '="' + k + '">' + esc(label) + "</button>").join("");
  function drawDiaryChips() {
    $("diaryCare").innerHTML = chipsHtml(CARE, draft.care, "care");
    $("diaryBack").innerHTML = chipsHtml(BACK, draft.back, "back");
  }
  function openDiary(e) {
    draft = e ? { ...e } : { id: "", date: today(), place: "", care: "", back: "", note: "" };
    $("diaryTitle").textContent = e ? "Edit this visit" : "Add a visit";
    $("diaryDate").max = today();
    $("diaryDate").value = draft.date;
    $("diaryPlace").value = draft.place;
    $("diaryNote").value = draft.note;
    $("diaryPlaces").innerHTML = [...(data ? data.restaurants.map((r) => r.name) : []), ...Object.values(cities).map((c) => c.name)].map((n) => '<option value="' + esc(n) + '">').join("");
    drawDiaryChips();
    $("diaryDelete").hidden = !e;
    $("diaryDelete").textContent = "Delete";
    openDialog($("diary"));
  }
  $("diary").addEventListener("click", (e) => {
    const b = e.target.closest("[data-care],[data-back]");
    if (!b) return;
    const [field, v] = b.dataset.care ? ["care", b.dataset.care] : ["back", b.dataset.back];
    draft[field] = draft[field] === v ? "" : v; // a second tap takes it back
    drawDiaryChips();
    $("diary").querySelector("[data-" + field + '="' + v + '"]').focus();
  });
  $("diarySave").addEventListener("click", () => {
    const v = { ...draft, id: draft.id || self.gfDiary.newId(), date: $("diaryDate").value, place: $("diaryPlace").value, note: $("diaryNote").value };
    const e = self.gfDiary.clean(v);
    if (!e) { toast("Pick the date and say where it was"); return; }
    if (e.date > today()) { toast("That date hasn't come yet"); return; }
    const n = diary.findIndex((x) => x.id === e.id);
    if (n < 0 && diary.length >= self.gfDiary.MAX) { toast("The diary is full. Delete an old visit first."); return; }
    const before = diary.slice();
    if (n < 0) diary.push(e); else diary[n] = e;
    if (!saveDiary()) { diary = before; return; }
    $("diary").close();
    renderSaved();
    (document.querySelector('[data-diary="' + e.id + '"]') || $("diaryAdd")).focus({ preventScroll: true }); // the list was redrawn under the focus
    toast("Saved to your diary");
  });
  $("diaryDelete").addEventListener("click", (e) => {
    if (e.target.textContent === "Delete") { e.target.textContent = "Delete it?"; return; } // it sits beside Save, so it takes a second tap
    const before = diary;
    diary = diary.filter((x) => x.id !== draft.id);
    if (!saveDiary()) { diary = before; return; }
    $("diary").close();
    renderSaved();
    $("diaryAdd").focus({ preventScroll: true }); // the row it came from has gone
    toast("Deleted that visit");
  });
  $("diaryAdd").addEventListener("click", () => openDiary(null));
  $("diaryCancel").addEventListener("click", () => $("diary").close());
  $("diary").querySelector("form").addEventListener("submit", (e) => e.preventDefault()); // return in a box would close the sheet and lose the visit
  // The backup is a file the owner keeps: the share sheet where the phone offers it, else a download
  async function backupDiary() {
    if (!diary.length) { toast("Nothing to back up yet"); return; }
    const now = new Date().toISOString(), name = self.gfDiary.fileName(today());
    const file = new File([self.gfDiary.backupText(self.gfDiary.sorted(diary), now)], name, { type: "application/json" });
    try {
      if (navigator.canShare && navigator.canShare({ files: [file] })) await navigator.share({ files: [file], title: "Treat Temple diary" });
      else {
        const a = document.createElement("a"), url = URL.createObjectURL(file);
        a.href = url; a.download = name; document.body.appendChild(a); a.click(); a.remove();
        setTimeout(() => URL.revokeObjectURL(url), 5000);
      }
    } catch (e) { if (!e || e.name !== "AbortError") toast("Couldn't make the backup file"); return; }
    store.set(DIARY_BACKUP_KEY, today());
    renderDiary();
    toast("Backup made. Keep the file somewhere safe: it holds your diary.");
  }
  $("diaryBackup").addEventListener("click", backupDiary);
  $("diaryRestore").addEventListener("click", () => $("diaryFile").click());
  $("diaryFile").addEventListener("change", async () => {
    const f = $("diaryFile").files[0];
    $("diaryFile").value = "";
    if (!f) return;
    if (f.size > 1e6) { toast("That file is too big to be a diary backup"); return; }
    let text = "";
    try { text = await f.text(); } catch (e) { toast("Couldn't read that file"); return; }
    const r = self.gfDiary.readBackup(text, diary); // the file is data: only entries that pass the diary's own checks are added
    if (r.error) { toast(r.error); return; }
    const before = diary;
    diary = r.entries;
    if (!saveDiary()) { diary = before; return; }
    renderDiary();
    toast("Added " + r.added + (r.added === 1 ? " visit" : " visits") + (r.same ? ", " + r.same + " already here" : "") + (r.invalid ? ", " + r.invalid + " skipped" : "") + ".");
  });

  function renderTripPacks() {
    const ids = Object.keys(trips);
    $("savedTrips").innerHTML = ids.map((id) => {
      const t = trips[id], c = cities[id] || kept[id] || t.city, lang = (phrases[c.language] || (t.card || {})).language;
      const line = [placeCount(c), c.checked && "checked " + fmtDate(c.checked), lang && lang + " card", c.tips.length + (c.tips.length === 1 ? " tip" : " tips"), "kept " + fmtDate(t.saved), kept[id] && "no longer on the live list"].filter(Boolean).join(" · ");
      return optHtml('a class="pick-opt" href="#' + esc(id) + '"', flagHtml(c), c.name, line, "") + "</a>" +
        '<button type="button" class="link-btn" data-trip="' + esc(id) + '">Remove the ' + esc(c.name) + " trip pack</button>";
    }).join("");
    $("savedTripsPart").hidden = !ids.length;
  }
  function toggleTrip(id, b) {
    const c = cities[id] || kept[id];
    if (!c) return;
    if (trips[id]) {
      const was = trips[id], gone = !!kept[id];
      delete trips[id];
      if (!saveTrips()) { trips[id] = was; return; }
      delete kept[id];
      toast("Removed the " + c.name + " trip pack");
      if (page === "saved") { renderSaved(); focusTitle(); return; }
      if (gone) { goTo("", { replace: true }); return; } // it only opened from its pack
    } else {
      trips[id] = self.gfTrips.pack(c, phrases[c.language], today());
      if (!saveTrips()) { delete trips[id]; return; }
      toast(c.name + " is kept for the trip. Saved on this phone: its places, hours and tips" + (trips[id].card ? " and the coeliac card" : "") + ".");
    }
    if (b && b.isConnected) b.textContent = tripLabel(id);
  }
  // Offline, the map's pins still show but OpenStreetMap's pictures of the streets don't (its rules don't allow saving them in bulk)
  let streetsTold = false;
  function streetsMissing() {
    if (streetsTold) return;
    streetsTold = true;
    toast("Some of the map's streets couldn't load, so it may show pins without them.");
  }


  // ---------- toast ----------
  let toastTimer;
  function toast(msg) {
    const t = $("toast");
    // an open sheet is drawn over the rest of the page and silences it, so the notice goes inside the sheet on top
    const host = topSheet() || document.body;
    const moved = t.parentElement !== host;
    if (moved) host.appendChild(t);
    // the notice stays in the page and only its words change, which is what VoiceOver listens for (a notice that
    // appears already holding its words often goes unread); one that has just moved is given longer to be noticed
    t.textContent = "";
    clearTimeout(toastTimer);
    const ms = Math.min(10000, Math.max(3400, msg.length * 75)); // long enough to read: a two-sentence notice stays longer
    toastTimer = setTimeout(() => {
      t.textContent = msg;
      t.classList.add("show");
      toastTimer = setTimeout(() => { t.classList.remove("show"); t.textContent = ""; }, ms);
    }, moved ? 150 : 30);
  }
  // when a sheet closes, the notice goes back to the page (or to the sheet still open under it)
  document.addEventListener("close", (e) => {
    const t = $("toast");
    if (e.target === t.parentElement) (topSheet() || document.body).appendChild(t);
  }, true);

  // ---------- loading ----------
  async function getJSON(url) {
    const res = await fetch(url, { cache: "no-cache" });
    if (!res.ok) throw new Error(url + " " + res.status);
    return { json: await res.json(), offline: res.headers.get("X-GF-Offline") === "1" };
  }

  // what the menus say, as one short string: each restaurant's fingerprint from the build (menus saved by an older
  // release carry none, so they're compared in full once)
  const menusOf = (d) => (d.restaurants.every((r) => r.hash) ? d.restaurants.map((r) => r.id + ":" + r.hash).join(",")
    : JSON.stringify(d.restaurants.map(({ built, ...r }) => r)));
  // One check at a time: a second caller gets the one already running, and a tap on a button meanwhile still gets its answer
  let loading = null, manual = false, loadFailed = false; // loadFailed: no menus at all, fetched or saved
  function load(asked) {
    if (asked) { checkForUpdate(); manual = true; }
    if (!loading) loading = loadNow().finally(() => { loading = null; manual = false; });
    return loading;
  }
  // Newer menus under a page that's being read: the rows that were open stay open, and a note being typed keeps its words and place
  function renderKeeping() {
    const key = (d) => (d.querySelector("[data-fav]") || { dataset: {} }).dataset.fav || rowId(d);
    const open = new Set(menuRows().filter((d) => d.open).map(key)), t = document.activeElement;
    const typing = t && t.matches("textarea[data-note]") ? [t.dataset.note, t.value, t.selectionStart, t.selectionEnd] : null;
    const y = window.scrollY;
    render();
    menuRows().forEach((d) => { if (open.has(key(d))) d.open = true; });
    const box = typing && [...document.querySelectorAll("textarea[data-note]")].find((x) => x.dataset.note === typing[0]);
    if (box) { box.value = typing[1]; box.focus({ preventScroll: true }); box.setSelectionRange(typing[2], typing[3]); }
    if (open.size) window.scrollTo(0, y);
  }
  // only the signal changed: the header line, Settings and the how-old line say so, and an open row stays open
  function renderOffline() {
    renderHeader();
    renderLastChecked();
    renderAge();
  }
  async function loadNow() {
    const btn = $("refreshBtn");
    btn.disabled = true;
    btn.textContent = "Checking…";
    const slow = setTimeout(() => { slowCheck = true; renderAge(); }, SLOW_MS);
    try {
      const idx = await getJSON("data/restaurants.json");
      const prev = raw;
      // a menu whose fingerprint in the index is the one on this phone is the same menu (the fingerprint covers all of
      // it), so only the others are fetched. Menus saved by an older release carry none: those are fetched.
      const same = (r) => (r.hash && prev && prev.restaurants.find((o) => o.id === r.id && o.hash === r.hash)) || null;
      const full = await Promise.all(idx.json.restaurants.map((r) => (same(r) ? { json: same(r), offline: false } : getJSON(r.file))));
      // a file that isn't the one the index names (an older saved copy, or a publish halfway out) isn't a full check:
      // it's shown as the saved copy, and the next open tries again
      const mixed = full.some((f, n) => idx.json.restaurants[n].hash && f.json.hash !== idx.json.restaurants[n].hash);
      const offline = idx.offline || mixed || full.some((f) => f.offline);
      if (!offline) { store.set(CHECKED_KEY, new Date().toISOString()); renderLastChecked(); }
      const fresh = { built: idx.json.built, restaurants: full.map((f) => f.json) };
      const show = shown(fresh);
      // every release rebuilds the menus, so compare what they say, not when they were built
      const changed = !prev || menusOf(prev) !== menusOf(fresh);
      const wasOffline = offlineNow;
      offlineNow = offline;
      if (changed) {
        if (!prev && firstVisit && !store.get(SEEN_KEY)) store.set(SEEN_KEY, JSON.stringify(fresh.restaurants.map((r) => r.id + "@" + r.source)));
        setLooked(show.restaurants, true); // a restaurant new to this phone starts from what it shows now
        noteNewRestaurants(show.restaurants); // and is marked New until it's opened
      }
      // whenever what the menus say differs, not only when the build time does: a load that mixed a new index with an
      // older file has stored the new build time already
      if (!prev || changed || prev.built !== fresh.built) {
        raw = fresh;
        data = show;
        saveMenus(DATA_KEY, JSON.stringify(fresh));
      }
      loadFailed = false;
      if (waiting) settle(); // the address may be one of these menus
      else if (changed) renderKeeping();
      else if (offlineNow || wasOffline) renderOffline(); // still offline: the menus may have passed a week old since
      if (offline) {
        if (manual) toast("No connection. Showing the menus saved on this phone.");
      } else if (prev) {
        const news = fresh.restaurants.filter((r) => {
          const old = prev.restaurants.find((o) => o.id === r.id);
          return !old || old.source !== r.source;
        });
        if (news.length) toast("New guides: " + news.map((r) => r.name).join(", "));
        else if (changed) toast("Menus updated"); // the saved menus showed first; these newer ones replace them
        else if (manual) toast("You have the latest menus");
      }
      if (changed) recheckSheets(); // last, so a card it closes is the notice left showing
    } catch (e) {
      if (data) {
        offlineNow = true;
        renderOffline();
        if (manual) toast("No connection. Showing the menus saved on this phone.");
      } else {
        loadFailed = true;
        render();
      }
    } finally {
      clearTimeout(slow);
      if (slowCheck) { slowCheck = false; renderAge(); }
      btn.disabled = false;
      btn.textContent = "Check for new menus";
    }
  }
  // A check that takes this long counts as no answer yet, so old menus say how old they are while it runs
  const SLOW_MS = 3000;
  let slowCheck = false;
  // Once a check has failed (or is slow) and the last good one is over a week old (or there never was one), the page says how old
  // the menus are; a good check takes the line away
  const AGE_MS = 7 * 864e5;
  function renderAge() {
    const iso = store.get(CHECKED_KEY);
    const d = iso ? new Date(iso) : null, known = !!d && !isNaN(d);
    const old = (offlineNow || slowCheck) && !!data && (!known || Date.now() - d > AGE_MS);
    $("age").hidden = !old;
    $("age").innerHTML = !old ? "" : "<p><b>" + (known ? "Menus last checked on " + esc(fmtDate(iso)) : "This phone hasn't checked for new menus yet") +
      ".</b> Check in store before ordering.</p>" + '<p class="tz-btns"><button type="button" class="pill-btn" data-checknow>Check now</button></p>';
  }
  function renderLastChecked() {
    const iso = store.get(CHECKED_KEY);
    const d = iso ? new Date(iso) : null;
    const sameDay = d && d.toDateString() === new Date().toDateString();
    $("lastChecked").textContent = !d || isNaN(d) ? "Not checked yet."
      : "Last checked " + (sameDay ? "today at " + d.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" })
        : d.toLocaleDateString("en-GB", { day: "numeric", month: "short" }) + ".") + (offlineNow ? " You're offline, so these are the menus saved on this phone." : "");
  }

  // ---------- events ----------
  // While searching, tips and notes step aside so results sit just under the search box, above the keyboard
  const syncSearching = () => {
    document.body.classList.toggle("searching", searching() || (page === "city" && (cityFilter !== "all" || nearSort)));
    renderViews(); // Home shows its results only while searching
  };
  $("q").addEventListener("input", () => {
    avoidUser = null;
    syncSearching();
    window.scrollTo({ top: 0 });
    if (page === "city") renderCityList();
    else if (page === "places") renderPlaces();
    else if (data) renderMenu();
  });
  $("avoidNote").addEventListener("click", () => {
    window.scrollTo({ top: Math.max(0, $("avoidWrap").getBoundingClientRect().top + window.scrollY - topEl.offsetHeight - 12) });
    $("avoidWrap").querySelector("summary").focus({ preventScroll: true });
  });
  $("chips").addEventListener("click", (e) => {
    const b = e.target.closest("button[data-kind]");
    if (!b) return; // Open near me, Map and the card have listeners of their own
    const { kind, value } = b.dataset;
    cityFilter = kind === "section" ? value : kind;
    if (kind === "all") nearSort = false; // All clears Open near me's distance order too: nothing else shows it's on
    renderCity();
    window.scrollTo({ top: 0 });
  });
  // a menu's own controls: All, Food or Drinks under the search box, and the Filter sheet's chips
  function onMenuChip(e) {
    const b = e.target.closest("button[data-kind]");
    if (!b || !data) return;
    const { kind, value } = b.dataset;
    if (kind === "restaurant") { goTo(value); return; }
    if (kind === "course") { course = value; store.set(COURSE_KEY, course); }
    filter = kind === "course" ? { kind: "all" } : value ? { kind, value } : { kind }; // food or drinks shows that half from its start
    renderMenu();
    window.scrollTo({ top: 0 });
  }
  $("course").addEventListener("click", onMenuChip);
  $("filterChips").addEventListener("click", onMenuChip);
  $("filterBtn").addEventListener("click", () => openDialog($("filters")));
  // the same search, on the menus (all of them) or in a city
  const goElsewhere = (to) => goTo(to === UK ? ALL : to, { view: { q: $("q").value } });
  // The buttons that can sit anywhere on the page (in lists, sheets and notes), one listener for all of them: each
  // data attribute names what its button does, and the attribute's value is what it does it to.
  const ACTIONS = {
    nearopen: () => toggleNearOpen(),
    card: () => openCard(city().language),
    orderOpen: () => openOrder(byId(selected)),
    order: (key, b, e) => { e.preventDefault(); toggleOrderButton(key); },
    usual: (n) => openUsual(usuals[n]),
    usualCard: (n) => showUsual(usuals[n]),
    usualSave: () => saveUsual(),
    lineOut: (k, b) => dropLine(k, b),
    whatchanged: (rid) => openChanges(byId(rid)),
    addmenu: () => openAddMenu(),
    map: () => { mapOn = !mapOn; renderCity(); },
    placeOpen: (name) => openPlaceRow(name),
    nearUk: () => nearMe(),
    nearAuto: (v) => setNearAuto(v === "on", false),
    gonear: (rid) => goTo(rid),
    chain: (rid) => goTo(rid), // a UK city's chain row: its menu
    mapMenu: (rid) => goTo(rid),
    mapPlace: (name, b) => { goTo(b.dataset.city); openPlaceRow(name); }, // a pin, or a place's row on Home, Places and Saved
    say: (n) => { const p = phrases[cardLang]; if (p && p.card[n]) say(p.card[n].text, cardLang); },
    gotorestReq: (rid) => goTo(rid),
    gotocityReq: (cid) => goTo(cid),
    showall: () => { showEverything(); $("filterBtn").focus({ preventScroll: true }); }, // the line it was on has gone
    unfav: (k) => { if (changeFavs(() => favs.delete(k))) { render(); focusTitle(); } },
    sharepage: () => sharePage(),
    trip: (id, b) => toggleTrip(id, b),
    diary: (id) => openDiary(diary.find((e) => e.id === id)),
    askcity: () => openAskCity(),
    elsewhere: (to) => goElsewhere(to),
    sharefavs: () => shareFavs(),
    checknow: () => load(true),
    // the first load failed: try again from the page itself
    retry: (v, b) => { b.disabled = true; load(true).finally(() => { b.disabled = false; }); },
    shareItem: (ref) => { const { r, i } = itemByRef(ref); if (i) shareLink("Twoo's Treat Temple", i.name + " at " + r.name, itemUrl(r, i)); },
    wrong: (ref) => { const { r, i } = itemByRef(ref); if (i) reportItem(r, i); },
    wrongPlace: (name) => { const p = city() && city().places.find((x) => x.name === name); if (p) reportPlace(p); },
  };
  const attrOf = (name) => "data-" + name.replace(/[A-Z]/g, (c) => "-" + c.toLowerCase());
  document.addEventListener("click", (e) => {
    for (const [name, act] of Object.entries(ACTIONS)) {
      const b = e.target.closest("[" + attrOf(name) + "]");
      if (b) { act(b.dataset[name], b, e); return; }
    }
  });
  $("list").addEventListener("click", onFav);
  $("cityList").addEventListener("click", onFav);
  function onFav(e) {
    const b = e.target.closest(".fav-btn");
    if (!b) return;
    e.preventDefault();
    const k = b.dataset.fav;
    const on = !favs.has(k);
    if (!changeFavs(() => (on ? favs.add(k) : favs.delete(k)))) return;
    document.querySelectorAll("#list .fav-btn, #cityList .fav-btn").forEach((btn) => {
      if (btn.dataset.fav !== k) return;
      btn.setAttribute("aria-pressed", on);
      btn.textContent = on ? "★ Saved" : "☆ Save";
      const nm = btn.closest(".row").querySelector(".nm");
      const star = nm.querySelector(".star");
      if (on && !star) nm.insertAdjacentHTML("afterbegin", '<span class="star"><span aria-hidden="true">★</span><span class="vh">Favourite, </span></span>');
      if (!on && star) star.remove();
    });
    if (page === "saved") renderHeader(); // its count
    toast(on ? "Saved to favourites" : "Removed from favourites");
  }
  // The sheets, in the order they were opened: a staff card can be over the order it came from
  let sheets = [];
  // A closing sheet gives the focus back to what had it when the sheet opened. Safari doesn't focus a button on a tap, so
  // the button tapped is focused first; otherwise VoiceOver and the keyboard would be sent back to the top of the page
  document.addEventListener("click", (e) => { tapped = e.target.closest("a, button, summary"); }, true);
  // Safari draws the keyboard's focus ring on anything a script focuses, after a tap too: the ring is for the keyboard
  document.addEventListener("pointerdown", () => document.documentElement.classList.add("by-tap"), true);
  document.addEventListener("keydown", () => document.documentElement.classList.remove("by-tap"), true);
  const openers = new Map(); // each sheet's, to find again if it was redrawn under the sheet
  function openDialog(d) {
    if (tapped) tapped.focus({ preventScroll: true });
    openers.set(d, document.activeElement);
    sheets = sheets.filter((x) => x !== d && x.open).concat(d);
    if (typeof d.showModal === "function") d.showModal(); else d.setAttribute("open", "");
  }
  const topSheet = () => sheets.filter((d) => d.open).pop();
  const lostFocus = () => { const a = document.activeElement; return !a || a === document.body || !!a.closest("dialog:not([open])"); };
  document.addEventListener("close", (e) => {
    if (!openers.has(e.target) || !lostFocus()) return;
    // redrawn: the one with the same data attribute. Gone: the sheet still open under this one, or the page's name
    const was = [...openers.get(e.target).attributes].find((x) => x.name.startsWith("data-")), under = topSheet();
    const again = was ? [...document.querySelectorAll("[" + was.name + "]")].filter((x) => x.getAttribute(was.name) === was.value) : [];
    for (const x of again.concat(under ? under.querySelector(".sheet-head .link-btn") : $("pickName"))) { x.focus({ preventScroll: true }); if (!lostFocus()) return; }
  }, true);
  function closeSheets() { for (let d = topSheet(); d; d = topSheet()) d.close(); }
  $("appVersion").textContent = "App version " + APP_VERSION + ".";
  // ---------- What's new: each announced release's own notes (whatsnew.json), from Settings or the notification ----------
  async function openWhatsNew() {
    $("whatsNewBody").innerHTML = '<p class="empty">Loading…</p>';
    if (!$("whatsNew").open) openDialog($("whatsNew"));
    let notes = null;
    try { const res = await fetch("whatsnew.json", { cache: "no-cache" }); if (res.ok) notes = await res.json(); } catch (e) { /* no signal, never saved */ }
    notes = Array.isArray(notes) ? notes.filter((n) => n && Number.isFinite(n.version) && n.title && Array.isArray(n.items)) : [];
    $("whatsNewBody").innerHTML = notes.length
      ? notes.slice(0, 6).map((n) => "<h3>" + esc(n.title) + '</h3><p class="muted">Update ' + n.version + (n.date ? ", " + esc(fmtDate(n.date)) : "") +
          (n.version === APP_VERSION ? " (this one)" : n.version > APP_VERSION ? " (on its way: close the app and open it again)" : "") + "</p>" +
          '<ul class="news-items">' + n.items.map((i) => "<li>" + esc(i) + "</li>").join("") + "</ul>").join("")
      : '<p class="empty">Couldn\'t load the notes. Try again with signal.</p>';
  }
  $("whatsNewBtn").addEventListener("click", openWhatsNew);
  // what to send the owner if something breaks: no tracking, nothing leaves the phone unless you send it
  function errorDetails() {
    const lines = ["Twoo's Treat Temple, app version " + APP_VERSION, "Menus built: " + (data ? data.built : "not loaded"),
      "Phone: " + navigator.userAgent, "Time: " + new Date().toISOString(), "",
      errors.length ? "Last " + errors.length + (errors.length === 1 ? " error:" : " errors:") : "No errors recorded."];
    errors.forEach((x) => lines.push(x.at + " (v" + x.v + ") " + x.msg + (x.where ? " [" + x.where + "]" : "")));
    return lines.join("\n");
  }
  function renderErrors() {
    $("errorCount").textContent = errors.length ? errors.length + (errors.length === 1 ? " error" : " errors") + " recorded on this phone." : "No errors recorded on this phone.";
  }
  renderErrors();
  $("copyDetails").addEventListener("click", async () => {
    const text = errorDetails();
    try { await navigator.clipboard.writeText(text); toast("Details copied. Paste them into a message to whoever looks after the app."); }
    catch (e) {
      if (navigator.share) { try { await navigator.share({ title: "Treat Temple details", text }); } catch (err) { /* share sheet closed */ } }
      else toast("Couldn't copy them.");
    }
  });
  ["filters", "gfcard", "warnings", "staff", "changes", "report", "favImport", "order", "usual", "near", "whatsNew", "jumpTo"].forEach((id) => $(id).addEventListener("click", (e) => { if (e.target === $(id)) $(id).close(); }));
  ["staff", "gfcard"].forEach((id) => $(id).addEventListener("close", () => { if (!$("staff").open && !$("gfcard").open) letGo(); }));
  $("refreshBtn").addEventListener("click", () => load(true));
  const APP_LINE = "Food and drinks with no gluten listed at restaurants and coffee shops. Kitchens not checked by this app.";
  $("shareBtn").addEventListener("click", () => shareLink("Twoo's Treat Temple", APP_LINE, appUrl()));
  function sharePage() {
    const r = byId(selected), c = city();
    const text = c ? (!c.places.length ? "Eating out in " + c.name + " for coeliacs" : "Places in " + c.name + " for coeliacs, " + (isUKCity(c) ? "found through coeliac guides and listings" : "from the coeliac society's list"))
      : r ? "Food and drinks with no gluten listed at " + r.name + ". " + kitchenNote(r) + "." : APP_LINE;
    shareLink("Twoo's Treat Temple", text, appUrl() + "#" + (c ? region : selected));
  }
  const hashText = () => { try { return decodeURIComponent(location.hash.slice(1)); } catch (e) { return ""; } };

  // Reserve space for the floating header at its full (expanded) height.
  const topEl = document.querySelector(".top");
  // A header taller than half the screen (very large text), or one that with the tabs and the order bar takes more than
  // two thirds of it, would leave no room for the list, so it stops floating and scrolls away with the page. While it floats, the page keeps what the keyboard reaches clear of it.
  const reserve = () => {
    const wide = window.matchMedia("(min-width: 1000px)").matches; // the tabs are down the side, so nothing to clear below
    const bar = $("orderBar").offsetHeight, tabs = wide ? 0 : $("tabs").offsetHeight;
    document.documentElement.style.setProperty("--order-h", (bar ? bar + 8 : 0) + "px"); // and the gap under it
    if (topEl.classList.contains("collapsed")) return;
    const h = topEl.offsetHeight, tall = h > window.innerHeight / 2 || h + tabs + bar > window.innerHeight * 2 / 3;
    topEl.classList.toggle("unpinned", tall);
    document.documentElement.style.setProperty("--top-h", h + "px");
    document.documentElement.style.setProperty("--tabs-h", tabs + "px");
    document.documentElement.style.setProperty("--scroll-pad", tall ? "0px" : h + "px");
  };
  window.addEventListener("resize", reserve);
  if (window.ResizeObserver) { const ro = new ResizeObserver(reserve); ro.observe(topEl); ro.observe($("orderBar")); }
  reserve();
  // Hide the row of controls while scrolling down the list; bring it back on scrolling up.
  let lastY = window.scrollY;
  let ticking = false;
  window.addEventListener("scroll", () => {
    if (ticking) return;
    ticking = true;
    requestAnimationFrame(() => {
      const y = window.scrollY;
      if (topEl.classList.contains("unpinned")) topEl.classList.remove("collapsed");
      else if (y > 160 && y > lastY + 6) topEl.classList.add("collapsed");
      else if ((y < lastY - 6 || y < 160) && topEl.classList.contains("collapsed")) {
        topEl.classList.remove("collapsed");
        reserve(); // folded and unfolded in one go, its size never changes, so nothing else would measure it
      }
      lastY = y;
      ticking = false;
    });
  }, { passive: true });

  // install tip: iPhone/iPad in Safari, not yet on the Home Screen
  const isIOS = /iPhone|iPad|iPod/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  const standalone = window.navigator.standalone === true || window.matchMedia("(display-mode: standalone)").matches;
  if (isIOS && !standalone && store.get(TIP_KEY) !== "1") $("installTip").hidden = false;
  $("installHelp").hidden = standalone;
  $("installClose").addEventListener("click", () => { $("installTip").hidden = true; store.set(TIP_KEY, "1"); });

  // ---------- notifications about new menus (Home Screen app only) ----------
  // The phone subscribes with the public half of the app's push key; the private half is a GitHub secret, and
  // tools/push.py sends one notification after a publish that brought a new guide. There's no server, so the phone's
  // subscription (its notification address) is sent to the owner, who saves it by hand as the PUSH_SUBSCRIPTIONS secret.
  const PUSH_KEY = "BJf7aCEWune4ftKgKFCvLvEai7FP4-sACvOwWX-K1tX1Bo9VpqYew4Zm87sk04aXO0FKb2IotKoXYO2U4_JxFLM";
  const PUSH_SAVED = "gf-push"; // the subscription this phone last showed, so a replacement by the phone is noticed
  const PUSH_KEY_SAVED = "gf-push-key"; // the key that subscription was made with, so a new key pair is noticed
  const canPush = () => standalone && "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
  const b64ToBytes = (s) => { const b = atob(s.replace(/-/g, "+").replace(/_/g, "/")); return Uint8Array.from(b, (c) => c.charCodeAt(0)); };
  // the start of a hash of the address, as tools/push.py lists each phone it sent to: matches a line of the secret
  // to this phone without the address itself going in the public log
  async function pushCode(endpoint) {
    try {
      const hash = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(endpoint || ""));
      return "This phone's check code: " + Array.from(new Uint8Array(hash).slice(0, 4), (b) => b.toString(16).padStart(2, "0")).join("") + ". Whoever looks after the app can use it to confirm this phone is on their list.";
    } catch (e) { return ""; }
  }
  async function pushState() {
    if (!canPush()) { $("pushHelp").hidden = true; return; }
    $("pushHelp").hidden = false;
    const el = $("pushState");
    if (Notification.permission === "denied") {
      el.textContent = "Switched off for this app under Settings, Notifications.";
      $("pushOn").hidden = true;
      $("pushBox").hidden = true;
      return;
    }
    let sub = null;
    try { sub = await (await navigator.serviceWorker.ready).pushManager.getSubscription(); } catch (e) { /* none */ }
    // made with the app's old key pair, so nothing sent with the new one reaches it: let it go, and ask for a tap to
    // switch on again (an iPhone subscribes only from a tap)
    const rekeyed = !!sub && store.get(PUSH_KEY_SAVED) !== PUSH_KEY;
    if (rekeyed) {
      try { await sub.unsubscribe(); } catch (e) { /* gone anyway */ }
      sub = null;
    }
    const was = store.get(PUSH_SAVED);
    $("pushOn").hidden = !!sub;
    $("pushBox").hidden = !sub;
    if (sub) {
      const now = JSON.stringify(sub.toJSON());
      $("pushSub").value = now;
      el.textContent = was && was !== now ? "This phone's address has changed, so send it again." : "On, once whoever looks after the app has this phone's address.";
      $("pushCode").textContent = await pushCode(sub.endpoint);
    } else el.textContent = rekeyed ? "The app's notifications have a new key. Tap to switch them on again, then send the new address."
      : was ? "Switched off, or the phone let it go. Tap to switch it on again, then send the new address." : "";
  }
  $("pushOn").addEventListener("click", async () => {
    try {
      const perm = await Notification.requestPermission();
      if (perm !== "granted") { toast("Notifications weren't allowed"); pushState(); return; }
      const reg = await navigator.serviceWorker.ready;
      const sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64ToBytes(PUSH_KEY) });
      store.set(PUSH_SAVED, JSON.stringify(sub.toJSON()));
      store.set(PUSH_KEY_SAVED, PUSH_KEY);
      await pushState();
      toast("Now send the address to whoever looks after the app");
    } catch (e) { logError(e.message, "push"); toast("Couldn't switch notifications on: " + e.message); }
  });
  $("pushSend").addEventListener("click", () => shareOrCopy("Treat Temple notifications",
    "My phone's notification address for Twoo's Treat Temple (add it as a line of the PUSH_SUBSCRIPTIONS secret):\n" + $("pushSub").value, "", "Copied. Paste it into a message to whoever looks after the app."));
  $("pushOff").addEventListener("click", async () => {
    try { const sub = await (await navigator.serviceWorker.ready).pushManager.getSubscription(); if (sub) await sub.unsubscribe(); } catch (e) { /* nothing to undo */ }
    store.remove(PUSH_SAVED);
    store.remove(PUSH_KEY_SAVED);
    pushState();
    toast("Notifications off. Ask whoever looks after the app to remove this phone's address.");
  });
  pushState();
  // the icon's badge counts guides not yet looked at; opening the app clears it
  if (navigator.clearAppBadge) {
    const clearBadge = () => navigator.clearAppBadge().catch(() => { /* no badge */ });
    clearBadge();
    document.addEventListener("visibilitychange", () => { if (!document.hidden) clearBadge(); });
  }

  // Ask the phone not to clear this site's storage under space pressure, and say in Settings whether that worked.
  async function setUpStorage() {
    const el = $("storageState");
    if (!(navigator.storage && navigator.storage.persist && navigator.storage.persisted)) { el.hidden = true; return; }
    try {
      if (standalone) await navigator.storage.persist();
      const persisted = await navigator.storage.persisted();
      el.hidden = false;
      el.textContent = persisted ? "Your favourites, usual orders, notes and saved menus are kept on this phone."
        : "The phone may clear your favourites, usual orders, notes and saved menus if it runs short of space. Share my favourites (above) makes a backup link of the favourites and notes" +
          (standalone ? "." : ", and adding the app to the Home Screen helps keep them.");
    } catch (e) { el.hidden = true; }
  }
  setUpStorage();

  // ---------- start ----------
  const rawHash = hashText();
  importCode = rawHash.startsWith("favs=") ? rawHash.slice(5) : "";
  const requestCode = rawHash.startsWith("request=") ? rawHash.slice(8) : "";
  if (importCode || requestCode) history.replaceState(null, "", location.pathname); // added or not, a reload shouldn't ask again
  const hashId = importCode || requestCode ? "" : rawHash;
  // "?whatsnew": the "Update N is live!" notification (a query, not a #, which the last release would read as a page)
  const wantNews = /(^|[?&])whatsnew(=|&|$)/.test(location.search.slice(1));
  if (wantNews) history.replaceState(null, "", location.pathname + location.hash); // a reload shouldn't open it again
  const saved = store.get(DATA_KEY);
  if (saved) {
    try {
      raw = JSON.parse(saved); data = shown(raw);
      if (!raw.restaurants.every((r) => Array.isArray(r.items) && Array.isArray(r.avoid))) throw new Error("damaged");
    } catch (e) { raw = data = null; }
  }
  if (data) { setLooked(data.restaurants, true); noteNewRestaurants(data.restaurants); } // the menus saved on this phone are the ones you last saw
  // back where you were after a reload (its entry keeps the page as it was); otherwise the page the address names, or Home
  const entry = history.state || {};
  at = Number.isInteger(entry.depth) ? entry.depth : 0;
  history.replaceState({ depth: at, view: entry.view }, "");
  show(hashId, entry.view);
  if (requestCode) openRequestFrom(requestCode); // a place asked for on another phone, passed on by link
  if (wantNews) openWhatsNew();
  loadPhrases();
  loadCities();
  load(false).then(() => {
    importReady.data = true;
    settle();
    maybeImport();
    autoNear(false); // the look around, if it's been switched on
    if (data && osmChains().length) loadBranches(); // quietly, so the map and Near me have it without signal later
  });
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState !== "visible") return;
    if ($("staff").open || $("gfcard").open) keepAwake();
    checkForUpdate();
    if (today() !== drawnDay) newDay();
    // a look that fully succeeded within the last minute isn't repeated (the button in Settings always looks)
    if (!offlineNow && Math.abs(Date.now() - new Date(store.get(CHECKED_KEY) || 0)) < 60000) autoNear(false);
    else load(false).then(() => autoNear(false));
    renderTzOffer();
    refreshTodayLines(); // open or closed may have changed while the app was in the background
  });
  // Bring each place's "Open now / Closed now" up to date without closing the one you're reading
  function refreshTodayLines() {
    const c = city();
    if (!c || document.visibilityState !== "visible") return;
    if (cityFilter === "open" && !rowOpen()) { renderCityList(); return; }
    const now = cityNow(c);
    document.querySelectorAll("#cityList details[data-place]").forEach((d) => {
      const p = c.places.find((x) => x.name === d.dataset.place);
      const el = d.querySelector(".today");
      const t = p && todayLine(p, now);
      if (el && t) { el.textContent = t; el.classList.toggle("shut", notOpenNow(t)); }
    });
  }
  setInterval(refreshTodayLines, 60000); // and every minute while the app is open
  if ("serviceWorker" in navigator) {
    // The first service worker taking charge isn't an update; any later change of worker is a new release
    let hadWorker = !!navigator.serviceWorker.controller;
    navigator.serviceWorker.addEventListener("controllerchange", () => {
      if (!hadWorker) { hadWorker = true; return; }
      updateReady();
    });
    window.addEventListener("load", () => navigator.serviceWorker.register("sw.js").catch(() => {}));
  }
})();
