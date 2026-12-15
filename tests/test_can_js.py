"""
What can I have? (site/can.js): which dishes the page lists for a craving. It must list only dishes to order that have no
gluten ingredients (or that need a change, tagged as such): never the Avoid list, never a part of a dish, an add-on or an
ingredient, and never a dish the app can't classify. Runs can.js in Node. Needs Node.js (it's on GitHub's runners).
"""
import json
import os
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NODE = shutil.which("node")


def source(name):
    """One definition from site/app.js, so the test uses the app's own kindOf: a one-line const."""
    m = re.search(rf"^  const {name} = .*?;$", (ROOT / "site" / "app.js").read_text(encoding="utf-8"), re.M)
    assert m, f"{name} not found in site/app.js"
    return m.group(0)


APP = source("ORDERS") + "\n" + source("kindOf") + "\n"
RUN = APP + """
const can = require(process.env.GF_CAN);
let s = "";
process.stdin.on("data", (d) => (s += d)).on("end", () => {
  const { restaurants, craving, op } = JSON.parse(s);
  const out = op === "unmapped" ? can.unmapped(restaurants).map((r) => r.id)
    : op === "kinds" ? can.CRAVINGS.map((c) => c[0]).concat(can.OTHER[0])
    : can.groups(restaurants, craving, kindOf).map((g) => [g.r.id, g.items.map((i) => i.name)]);
  process.stdout.write(JSON.stringify(out));
});
"""

A = {"id": "a", "name": "A", "items": [
    {"name": "Latte", "section": "Hot", "order": "any", "cravings": ["hot"]},
    {"name": "Iced Latte", "section": "Cold", "order": "swap", "cravings": ["cold"]},
    {"name": "Hash Browns", "section": "Hot Food", "order": "asis", "cravings": ["breakfast", "snack"]},
    {"name": "Syrup", "section": "Syrups", "order": "asis", "addon": True, "cravings": ["hot"]},
    {"name": "Patty", "section": "Meat", "order": "asis", "role": "part", "cravings": ["hot"]},
    {"name": "Oat Milk", "section": "Milks", "order": "asis", "role": "ingredient", "cravings": ["hot"]},
    {"name": "Retail Tube", "section": "Take home", "order": "asis", "cravings": []},
    {"name": "Odd Thing", "section": "Hot", "order": "newkind", "cravings": ["hot"]},  # a newer menu's way of ordering, unknown to this app
    {"name": "Shiraz", "section": "Wine", "order": "asis", "cravings": ["other"]}],
    "avoid": [{"name": "Mocha", "section": "Hot", "cravings": ["hot"]}]}
B = {"id": "b", "name": "B", "items": [{"name": "Tea", "section": "Hot", "order": "asis", "cravings": ["hot"]},
                                       {"name": "Cake", "section": "Bakes", "order": "asis", "cravings": ["sweet"]}], "avoid": []}
OLD = {"id": "old", "name": "Old", "items": [{"name": "Latte", "section": "Hot", "order": "asis"}], "avoid": []}  # saved before this page existed
NOTHING = {"id": "nothing", "name": "Nothing", "items": [], "avoid": []}


def call(op, restaurants, craving=""):
    res = subprocess.run([NODE, "-e", RUN], input=json.dumps({"op": op, "restaurants": restaurants, "craving": craving}), capture_output=True,
                         text=True, env={**os.environ, "GF_CAN": str(ROOT / "site" / "can.js")}, check=True)
    return json.loads(res.stdout)


@unittest.skipUnless(NODE, "needs Node.js")
class Can(unittest.TestCase):
    def test_only_dishes_to_order_are_listed_and_a_change_is_still_listed(self):
        self.assertEqual(call("groups", [A, B], "hot"), [["a", ["Latte"]], ["b", ["Tea"]]])  # not the Avoid list, an add-on, a part, an ingredient, or an order this app doesn't know
        self.assertEqual(call("groups", [A], "cold"), [["a", [ "Iced Latte"]]])  # needs a change, so it's tagged amber by the app

    def test_a_dish_can_satisfy_two_cravings_and_nothing_hidden_is_listed(self):
        self.assertEqual(call("groups", [A], "breakfast"), [["a", ["Hash Browns"]]])
        self.assertEqual(call("groups", [A], "snack"), [["a", ["Hash Browns"]]])
        self.assertEqual(call("groups", [A], "meal"), [])  # the retail tube has no craving at all

    def test_something_else_is_where_the_rest_goes(self):
        self.assertEqual(call("groups", [A], "other"), [["a", ["Shiraz"]]])

    def test_chains_come_in_the_order_given_and_a_chain_with_nothing_is_left_out(self):
        self.assertEqual([g[0] for g in call("groups", [B, A, NOTHING], "hot")], ["b", "a"])

    def test_a_menu_saved_before_cravings_existed_is_named_not_silently_empty(self):
        self.assertEqual(call("unmapped", [A, OLD, NOTHING]), ["old"])
        self.assertEqual(call("groups", [OLD], "hot"), [])

    def test_the_cravings_match_the_ones_the_build_knows(self):
        sys.path.insert(0, str(ROOT / "tools"))
        import cravings
        self.assertEqual(sorted(call("kinds", [])), sorted(cravings.CRAVINGS))

    def test_the_menus_as_built_list_what_a_person_would_expect(self):
        f = ROOT / "site" / "data" / "r" / "five-guys-uk.json"
        if not f.exists():
            self.skipTest("run tools/build.py first")
        d = json.loads(f.read_text(encoding="utf-8"))
        hot = [n for _, ns in call("groups", [d], "hot") for n in ns]
        self.assertIn("Latte", hot)  # Five Guys lists its coffees under Breakfast
        self.assertEqual(call("groups", [d], "breakfast"), [])
        self.assertNotIn("Cheese", [n for _, ns in call("groups", [d], "snack") for n in ns])  # a topping


if __name__ == "__main__":
    unittest.main()
