// An order's items as the phone keeps them (the order being built, and each usual), and the check against the menu as it
// is now. Nothing is ever left out quietly: an item that can't be ordered as it was saved comes back with why, and
// app.js holds the staff card back and names it. tests/test_order_js.py saves from one menu and checks against another.
(function (root) {
  "use strict";

  const norm = (t) => t.toLowerCase().normalize("NFKD").replace(/[̀-ͯ]/g, "");
  const itemKey = (r, i) => r.id + "|" + i.section + "|" + i.name;
  const canOrder = (i) => i.role !== "ingredient"; // dishes and parts of dishes; an ingredient listed on its own isn't something to order
  const optName = (r, o) => { const label = r.optionLabel || "option"; return o.toLowerCase() === "black" ? "no " + label : o.toLowerCase().endsWith(label.toLowerCase()) ? o : o + " " + label; }; // "soya milk"; an Americano's "black" is "no milk"
  const loose = (o) => norm(o).replace(/[^a-z0-9]/g, ""); // "semi skimmed" in one guide is "semi-skimmed" in the next

  // the milks (or other options) that can be chosen for an item; one also listed as ruled out never is
  const choices = (i) => (["any", "except", "swap"].includes(i.order) && i.ok || []).filter((o) => !(i.not || []).some((n) => loose(n) === loose(o)));

  // "only": no other dish had this name, so if a new guide renames its section it can be found again by name. Two dishes
  // called Chicken can't: the one left may be the other one.
  function keepItem(r, i, opt) {
    const only = r.items.concat(r.avoid).filter((x) => norm(x.name) === norm(i.name)).length === 1;
    return { key: itemKey(r, i), name: i.name, opt: opt || "", ...(only ? { only } : {}) };
  }

  // One line for each saved item, in order: { x: as saved, name, i: the item now, opt: the milk chosen, why }. why is ""
  // when it can be ordered, and otherwise follows "is". With only its milk lost, i is there so another can be chosen.
  function checkItems(r, saved) {
    return saved.map((x) => {
      const line = (why, i, opt) => ({ x, name: i ? i.name : x.name, i: i || null, opt: opt || "", why });
      if (!r) return line("no longer in this app");
      const named = (y) => norm(y.name) === norm(x.name);
      let i = r.items.find((y) => itemKey(r, y) === x.key);
      if (!i && r.avoid.some((y) => itemKey(r, y) === x.key || named(y))) return line("now on the Avoid list");
      if (!i && x.only && r.items.filter(named).length === 1) i = r.items.find(named);
      if (!i) return line("no longer in the guide");
      if (!canOrder(i)) return line("no longer something to order");
      if (!x.opt) return line("", i);
      const opt = choices(i).find((o) => loose(o) === loose(x.opt));
      return opt ? line("", i, opt) : line("no longer listed with " + optName(r, x.opt), i);
    });
  }

  root.gfOrder = { norm, itemKey, canOrder, optName, choices, keepItem, checkItems };
  if (typeof module !== "undefined" && module.exports) module.exports = root.gfOrder;
})(typeof self !== "undefined" ? self : globalThis);
