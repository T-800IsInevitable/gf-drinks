// Trip packs: a city kept for a trip is saved whole on the phone (its places with their hours, its tips, and the coeliac
// card in its language) with the date it was kept. The phone already keeps the latest list; a pack is what stays when the
// live list no longer has the city, and what the Saved page shows as ready. The live list always wins when it has the city.
// Pure, so tests/test_trips_js.py can run it in Node. A pack read back from storage is checked, and a damaged one ignored.
(function (root) {
  "use strict";

  const copy = (x) => JSON.parse(JSON.stringify(x));
  const range = (r) => Array.isArray(r) && r.length === 2 && r.every(Number.isFinite);
  // enough of a city for the app to draw it: the same fields app.js reads when it opens one
  const isCity = (c) => !!c && typeof c === "object" && typeof c.name === "string" && typeof c.language === "string" && Array.isArray(c.places) &&
    Array.isArray(c.sections) && Array.isArray(c.tips) && !!c.list && typeof c.list.by === "string" && !!c.bounds && range(c.bounds.lat) && range(c.bounds.lon);

  function clean(o) {
    const out = {};
    if (!o || typeof o !== "object" || Array.isArray(o)) return out;
    for (const [id, t] of Object.entries(o)) {
      if (!/^[a-z0-9-]{1,40}$/.test(id) || !t || typeof t.saved !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(t.saved) || !isCity(t.city)) continue;
      out[id] = { saved: t.saved, city: t.city, card: t.card && typeof t.card === "object" && !Array.isArray(t.card) ? t.card : null };
    }
    return out;
  }
  const pack = (city, card, today) => ({ saved: today, city: copy(city), card: card ? copy(card) : null });

  // a kept city the live list doesn't have opens from its pack (and so does its card): the ids that did
  function fill(trips, cities, phrases) {
    const from = [];
    for (const [id, t] of Object.entries(trips)) {
      if (!cities[id]) { cities[id] = t.city; from.push(id); }
      if (t.card && !phrases[t.city.language]) phrases[t.city.language] = t.card;
    }
    return from;
  }
  // the pack follows the live list: whatever it has now replaces what was kept, and the date kept stays
  function refresh(trips, cities, phrases) {
    for (const [id, t] of Object.entries(trips)) {
      if (!cities[id] || !isCity(cities[id])) continue;
      t.city = copy(cities[id]);
      t.card = phrases[cities[id].language] ? copy(phrases[cities[id].language]) : t.card;
    }
    return trips;
  }

  const api = { clean, pack, fill, refresh, isCity };
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.gfTrips = api;
})(typeof self !== "undefined" ? self : this);
