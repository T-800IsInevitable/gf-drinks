"""
A saved order (the one being built, or a usual) is checked against the menu as it is now, every time. Anything that has
moved to the Avoid list, left the guide or lost the chosen milk must be named and hold the staff card back: a slip here
could show staff an order for something that now contains gluten, or quietly one item short.

Runs site/order.js in Node, saving from one menu and checking against another. Needs Node.js (it's on GitHub's runners).
"""
import copy
import json
import os
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NODE = shutil.which("node")
RUN = """
const { keepItem, checkItems } = require(process.env.GF_ORDER);
let s = "";
process.stdin.on("data", (d) => (s += d)).on("end", () => {
  const { before, after, picks, saved } = JSON.parse(s);
  const kept = saved || picks.map(([section, name, opt]) => keepItem(before, before.items.find((i) => i.section === section && i.name === name), opt));
  process.stdout.write(JSON.stringify({ kept, lines: checkItems(after, kept).map((l) => ({ name: l.name, now: l.i ? [l.i.section, l.i.name] : null, opt: l.opt, why: l.why })) }));
});
"""
MENU = {"id": "x", "optionLabel": "milk",
        "items": [{"name": "Flat White", "section": "Hot", "order": "except", "ok": ["semi-skimmed", "soya"], "not": ["oat"]},
                  {"name": "Oat Shaken Espresso", "section": "Iced", "order": "swap", "standard": "oat", "ok": ["soya"], "not": ["oat"]},
                  {"name": "Americano", "section": "Hot", "order": "asis"},
                  {"name": "Chicken", "section": "Rice", "order": "asis"},
                  {"name": "Chicken", "section": "Noodles", "order": "modify", "note": "Without the spring roll, please"},
                  {"name": "Patty", "section": "Meat", "order": "asis", "role": "part"},
                  {"name": "Vanilla Syrup", "section": "Syrups", "order": "asis"}],
        "avoid": [{"name": "Croissant", "section": "Bakery", "gluten": ["WHEAT"]}]}


@unittest.skipUnless(NODE, "needs Node.js")
class SavedOrder(unittest.TestCase):
    def run_js(self, after, picks=None, saved=None, before=MENU):
        out = subprocess.run([NODE, "-e", RUN], input=json.dumps({"before": before, "after": after, "picks": picks, "saved": saved}),
                             capture_output=True, text=True, encoding="utf-8", check=True,
                             env={**os.environ, "GF_ORDER": str(ROOT / "site" / "order.js")})
        return json.loads(out.stdout)

    def line(self, after, *pick, **kw):
        lines = self.run_js(after, picks=[pick], **kw)["lines"]
        self.assertEqual(len(lines), 1)  # whatever happened to it, it's still there to be named
        return lines[0]

    def edit(self, name, at=None, **changes):
        """The menu with one item changed; None takes it out; avoid=True moves it to the Avoid list."""
        m = copy.deepcopy(MENU)
        i = next(x for x in m["items"] if x["name"] == name and at in (None, x["section"]))
        if changes.pop("gone", False) or changes.get("avoid"):
            m["items"].remove(i)
        if changes.pop("avoid", False):
            m["avoid"].append({"name": i["name"], "section": changes.get("section", i["section"]), "gluten": ["WHEAT"]})
        i.update(changes)
        return m

    def test_an_unchanged_menu_holds_nothing_back(self):
        got = self.run_js(MENU, picks=[["Hot", "Flat White", "soya"], ["Hot", "Americano", ""], ["Noodles", "Chicken", ""], ["Meat", "Patty", ""]])
        self.assertEqual([(x["name"], x["opt"], x["why"]) for x in got["lines"]],
                         [("Flat White", "soya", ""), ("Americano", "", ""), ("Chicken", "", ""), ("Patty", "", "")])
        self.assertEqual(got["kept"][0], {"key": "x|Hot|Flat White", "name": "Flat White", "opt": "soya", "only": True})
        self.assertNotIn("only", got["kept"][2])  # two dishes are called Chicken

    def test_moved_to_the_avoid_list(self):
        for section in ("Hot", "Hot Coffee"):  # and its section renamed at the same time
            got = self.line(self.edit("Flat White", avoid=True, section=section), "Hot", "Flat White", "soya")
            self.assertEqual((got["why"], got["now"]), ("now on the Avoid list", None))

    def test_gone_from_the_guide(self):
        got = self.line(self.edit("Americano", gone=True), "Hot", "Americano", "")
        self.assertEqual((got["why"], got["now"]), ("no longer in the guide", None))

    def test_the_chosen_milk_is_no_longer_listed(self):
        for change in ({"ok": ["semi-skimmed"], "not": ["oat", "soya"]}, {"order": "asis", "ok": None, "not": None}, {"ok": ["soya"], "not": ["Soya"]}):
            got = self.line(self.edit("Flat White", **change), "Hot", "Flat White", "soya")
            self.assertEqual((got["why"], got["now"]), ("no longer listed with soya milk", ["Hot", "Flat White"]), change)
        # nothing was chosen, so there's nothing to lose: the card gives the order as it is now
        self.assertEqual(self.line(self.edit("Flat White", ok=["semi-skimmed"]), "Hot", "Flat White", "")["why"], "")

    def test_a_milk_only_respelled_is_the_same_milk(self):
        got = self.line(self.edit("Flat White", ok=["Semi skimmed", "soya"]), "Hot", "Flat White", "semi-skimmed")
        self.assertEqual((got["why"], got["opt"]), ("", "Semi skimmed"))

    def test_a_renamed_section_is_followed_only_when_the_name_meant_one_dish(self):
        got = self.line(self.edit("Flat White", section="Hot Coffee"), "Hot", "Flat White", "soya")
        self.assertEqual((got["why"], got["now"], got["opt"]), ("", ["Hot Coffee", "Flat White"], "soya"))
        # Chicken with noodles has gone, and the one Chicken left is another dish
        got = self.line(self.edit("Chicken", "Noodles", gone=True), "Noodles", "Chicken", "")
        self.assertEqual((got["why"], got["now"]), ("no longer in the guide", None))
        # one dish then, two of that name now: which one isn't known
        two = self.edit("Americano", section="Coffee")
        two["items"].append({"name": "Americano", "section": "Iced", "order": "asis"})
        self.assertEqual(self.line(two, "Hot", "Americano", "")["why"], "no longer in the guide")

    def test_a_name_the_avoid_list_also_has_isnt_followed(self):
        before = copy.deepcopy(MENU)
        before["avoid"].append({"name": "Americano", "section": "Iced", "gluten": ["BARLEY"]})
        self.assertNotIn("only", self.run_js(before, picks=[["Hot", "Americano", ""]], before=before)["kept"][0])

    def test_black_is_asked_for_as_no_milk(self):
        out = subprocess.run([NODE, "-p", "const { optName } = require(process.env.GF_ORDER); ['soya', 'almond milk', 'black'].map((o) => optName({ optionLabel: 'milk' }, o)).join()"],
                             capture_output=True, text=True, check=True, env={**os.environ, "GF_ORDER": str(ROOT / "site" / "order.js")})
        self.assertEqual(out.stdout.strip(), "soya milk,almond milk,no milk")

    def test_the_app_offline_has_every_script_the_page_loads(self):
        scripts = re.findall(r'<script src="([^"]+)"', (ROOT / "site" / "index.html").read_text(encoding="utf-8"))
        shell = re.search(r"const SHELL = \[(.*?)\]", (ROOT / "site" / "sw.js").read_text(encoding="utf-8"), re.S).group(1)
        self.assertIn("order.js", scripts)
        self.assertEqual([s for s in scripts if f'"{s}"' not in shell], [])

    def test_now_only_an_ingredient(self):
        got = self.line(self.edit("Vanilla Syrup", role="ingredient"), "Syrups", "Vanilla Syrup", "")
        self.assertEqual((got["why"], got["now"]), ("no longer something to order", None))

    def test_the_restaurant_has_left_the_app(self):
        self.assertEqual(self.line(None, "Hot", "Americano", "")["why"], "no longer in this app")

    def test_a_saved_key_never_makes_an_avoid_item_orderable(self):
        # a tampered phone, or a key saved by an older release (no "only")
        got = self.run_js(MENU, saved=[{"key": "x|Bakery|Croissant", "name": "Croissant", "opt": ""}, {"key": "x|Nowhere|Nothing", "name": "Nothing", "opt": "", "only": True}])
        self.assertEqual([x["why"] for x in got["lines"]], ["now on the Avoid list", "no longer in the guide"])


if __name__ == "__main__":
    unittest.main()
