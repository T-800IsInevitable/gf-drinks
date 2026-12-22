"""
The visit diary (site/diary.js): the user's own record of how careful staff were. It is health information, so what it
reads back, from the phone's storage or from a backup file someone hands the app, is checked field by field and never
trusted; a damaged entry is dropped, not repaired into something else. Runs diary.js in Node. Needs Node.js.
"""
import json
import os
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NODE = shutil.which("node")
RUN = """
const d = require(process.env.GF_DIARY);
let s = "";
process.stdin.on("data", (x) => (s += x)).on("end", () => {
  const { op, arg, mine, now } = JSON.parse(s);
  const out = op === "load" ? d.load(arg) : op === "sorted" ? d.sorted(arg) : op === "backup" ? d.backupText(arg, now) : op === "restore" ? d.readBackup(arg, mine)
    : op === "id" ? [d.newId(), d.newId()] : op === "name" ? d.fileName(now) : null;
  process.stdout.write(JSON.stringify(out));
});
"""
GOOD = {"id": "a1", "date": "2026-12-01", "place": "Pret A Manger", "care": "very", "back": "yes", "note": "Changed gloves without being asked"}


def call(op, arg=None, mine=None, now=None):
    out = subprocess.run([NODE, "-e", RUN], input=json.dumps({"op": op, "arg": arg, "mine": mine, "now": now}), capture_output=True, text=True,
                         env={**os.environ, "GF_DIARY": str(ROOT / "site" / "diary.js")}, check=True)
    return json.loads(out.stdout)


@unittest.skipUnless(NODE, "needs Node.js")
class Diary(unittest.TestCase):
    def test_a_good_entry_is_kept_as_it_is(self):
        self.assertEqual(call("load", json.dumps([GOOD])), [GOOD])

    def test_a_damaged_store_gives_an_empty_diary_not_an_error(self):
        for raw in (None, "", "not json", "{}", "42", json.dumps({"a": 1}), json.dumps([None, 3, "x"])):
            self.assertEqual(call("load", raw), [], raw)

    def test_entries_are_checked_field_by_field(self):
        bad = [dict(GOOD, id=""), dict(GOOD, id="x y"), dict(GOOD, date="2026-02-30"), dict(GOOD, date="2026-13-01"), dict(GOOD, date="1 Dec"), dict(GOOD, place="  "), dict(GOOD, place=None)]
        for e in bad:
            self.assertEqual(call("load", json.dumps([e])), [], e)
        # a word that isn't one of the choices is dropped, the visit is kept
        got = call("load", json.dumps([dict(GOOD, care="spotless", back=3)]))
        self.assertEqual((got[0]["care"], got[0]["back"]), ("", ""))

    def test_text_is_trimmed_cleaned_and_limited(self):
        got = call("load", json.dumps([dict(GOOD, place="  A\u0000B\n C  " + "x" * 200, note="line one\nline two\t" + "y" * 900)]))[0]
        self.assertEqual(got["place"][:6], "A B C ")
        self.assertEqual((len(got["place"]), len(got["note"])), (80, 400))
        self.assertNotIn("\n", got["note"])

    def test_the_same_id_twice_keeps_the_first_and_the_diary_is_capped(self):
        self.assertEqual(len(call("load", json.dumps([GOOD, dict(GOOD, note="other")]))), 1)
        many = [dict(GOOD, id=f"i{n}") for n in range(1100)]
        self.assertEqual(len(call("load", json.dumps(many))), 1000)

    def test_newest_first_and_ids_are_not_repeated(self):
        a, b, c = dict(GOOD, id="a", date="2026-01-05"), dict(GOOD, id="b", date="2026-03-01"), dict(GOOD, id="c", date="2026-03-01")
        self.assertEqual([e["id"] for e in call("sorted", [a, b, c])], ["c", "b", "a"])
        x, y = call("id")
        self.assertNotEqual(x, y)

    def test_a_backup_comes_back_as_it_went(self):
        text = call("backup", [GOOD], now="2026-12-15T10:00:00.000Z")
        self.assertIn("treat-temple-diary", text)
        got = call("restore", text, mine=[])
        self.assertEqual((got["entries"], got["added"], got["same"], got["invalid"]), ([GOOD], 1, 0, 0))
        self.assertEqual(call("name", now="2026-12-15T10:00:00.000Z"), "treat-temple-diary-2026-12-15.json")

    def test_restoring_adds_what_the_phone_lacks_and_never_changes_what_it_has(self):
        mine = [dict(GOOD, note="my newer words")]
        text = call("backup", [GOOD, dict(GOOD, id="b2", place="Nando's"), dict(GOOD, id="bad", date="nope")], now="2026-12-15T10:00:00.000Z")
        got = call("restore", text, mine=mine)
        self.assertEqual([e["id"] for e in got["entries"]], ["a1", "b2"])
        self.assertEqual(got["entries"][0]["note"], "my newer words")
        self.assertEqual((got["added"], got["same"], got["invalid"]), (1, 1, 1))

    def test_a_file_that_isnt_a_backup_is_refused_with_nothing_changed(self):
        for raw in ("", "nope", json.dumps([GOOD]), json.dumps({"app": "something-else", "entries": [GOOD]}), json.dumps({"app": "treat-temple-diary"})):
            self.assertIn("error", call("restore", raw, mine=[GOOD]), raw)


if __name__ == "__main__":
    unittest.main()
