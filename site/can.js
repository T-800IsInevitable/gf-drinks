// What can I have?: which dishes the page lists for a craving. Pure (no page, no storage), so tests/test_can_js.py can run
// it in Node. Each dish's cravings are worked out by the build (tools/cravings.py) from a hand-checked map, and the build's
// list of cravings is the one below: tests/test_can_js.py holds the two together.
(function (root) {
  "use strict";

  const CRAVINGS = [["hot", "Hot drink"], ["cold", "Cold drink"], ["breakfast", "Breakfast"], ["sweet", "Something sweet"], ["meal", "A proper meal"], ["snack", "A snack or side"]];
  const OTHER = ["other", "Something else"]; // alcohol and anything the map hasn't placed

  // Only a dish to order as it is, or with a change: never a part, an add-on or an ingredient, and never one whose way of
  // ordering the app doesn't know (kindOf, from app.js, sends that to the Avoid list). The Avoid list isn't looked at at all.
  const dishes = (r, craving, kindOf) => r.items.filter((i) => !i.role && !i.addon && Array.isArray(i.cravings) && i.cravings.includes(craving) &&
    (kindOf(i) === "straight" || kindOf(i) === "change"));

  // the restaurants, in the order given (nearest first, or the order they're used in), each with its dishes; one with none is left out
  const groups = (rs, craving, kindOf) => rs.map((r) => ({ r, items: dishes(r, craving, kindOf) })).filter((g) => g.items.length);

  // a menu saved on the phone before this page existed has no cravings on its dishes: it's named, never silently empty
  const unmapped = (rs) => rs.filter((r) => r.items.some((i) => !i.role && !i.addon) && !r.items.some((i) => Array.isArray(i.cravings)));

  const api = { CRAVINGS, OTHER, dishes, groups, unmapped };
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.gfCan = api;
})(typeof self !== "undefined" ? self : this);
