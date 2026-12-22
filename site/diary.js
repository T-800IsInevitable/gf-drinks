// The visit diary: the user's own record (date, place, how careful staff were, would they go back, a few words). It is
// health information, so it only ever lives on the phone and is never part of a favourites link, a report or an upload,
// and it never changes a tag on any menu. Pure (no page, no storage), so tests/test_diary_js.py can run it in Node.
// What comes back from the phone's storage or from a backup file is data, checked field by field.
(function (root) {
  "use strict";

  const CARE = [["very", "Very careful"], ["fairly", "Fairly careful"], ["not", "Not careful"]];
  const BACK = [["yes", "Yes"], ["maybe", "Maybe"], ["no", "No"]];
  const MAX = 1000, PLACE_MAX = 80, NOTE_MAX = 400, MARK = "treat-temple-diary";

  const words = (s, n) => String(s == null ? "" : s).replace(/[\u0000-\u001f\u007f]/g, " ").replace(/\s+/g, " ").trim().slice(0, n);
  const realDate = (s) => typeof s === "string" && /^\d{4}-\d{2}-\d{2}$/.test(s) && !isNaN(Date.parse(s + "T00:00:00Z")) && new Date(s + "T00:00:00Z").toISOString().slice(0, 10) === s;
  const pick = (v, list) => (list.some(([k]) => k === v) ? v : "");

  // one entry as the diary keeps it, or null when it can't be one (no id, no real date or no place)
  function clean(e) {
    if (!e || typeof e !== "object" || Array.isArray(e)) return null;
    const place = words(e.place, PLACE_MAX);
    if (typeof e.id !== "string" || !/^[A-Za-z0-9_-]{1,40}$/.test(e.id) || !realDate(e.date) || !place) return null;
    return { id: e.id, date: e.date, place, care: pick(e.care, CARE), back: pick(e.back, BACK), note: words(e.note, NOTE_MAX) };
  }
  // a list of entries: each cleaned, the first of any repeated id kept, no more than MAX
  function cleanAll(list, have) {
    const seen = new Set((have || []).map((e) => e.id)), out = [];
    let invalid = 0, same = 0;
    for (const x of Array.isArray(list) ? list : []) {
      const e = clean(x);
      if (!e) invalid++;
      else if (seen.has(e.id)) same++;
      else if (seen.size < MAX) { seen.add(e.id); out.push(e); }
    }
    return { out, invalid, same };
  }
  function load(raw) {
    let j = null;
    try { j = JSON.parse(raw || "null"); } catch (e) { /* damaged: an empty diary */ }
    return cleanAll(j).out;
  }
  const sorted = (list) => list.slice().sort((a, b) => (a.date < b.date ? 1 : a.date > b.date ? -1 : a.id < b.id ? 1 : a.id > b.id ? -1 : 0));
  const newId = () => Date.now().toString(36) + Math.random().toString(36).slice(2, 8);

  const backupText = (list, now) => JSON.stringify({ app: MARK, v: 1, saved: now, entries: list }, null, 1);
  const fileName = (now) => MARK + "-" + now.slice(0, 10) + ".json";
  // A backup file added to the diary on the phone. What the phone already has is never changed (an entry with the same id
  // stays as it is here); a file that isn't this app's backup is refused whole.
  function readBackup(text, mine) {
    let j = null;
    try { j = JSON.parse(text); } catch (e) { /* not a backup */ }
    if (!j || j.app !== MARK || !Array.isArray(j.entries)) return { error: "That isn't a diary backup from this app." };
    const { out, invalid, same } = cleanAll(j.entries, mine);
    return { entries: mine.concat(out), added: out.length, same, invalid };
  }

  const api = { CARE, BACK, PLACE_MAX, NOTE_MAX, MAX, clean, load, sorted, newId, backupText, fileName, readBackup };
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.gfDiary = api;
})(typeof self !== "undefined" ? self : this);
