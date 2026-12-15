"""
What can I have? Every dish to order gets the cravings it satisfies (tools/cravings.py), from a hand-checked map in each
restaurant.json, because the guides' own section names don't say (Five Guys lists its drinks under Breakfast).
A section the map doesn't know goes under "Other" with a warning, and never stops the build.
"""
import io
import json
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import cravings  # noqa: E402


def menu(items, avoid=()):
    return {"items": [dict(i) for i in items], "avoid": [dict(a) for a in avoid]}


def run(data, config, rid="x"):
    out = io.StringIO()
    with redirect_stdout(out):
        cravings.set_cravings(data, {"cravings": config}, rid)
    return out.getvalue()


class ByName(unittest.TestCase):
    def test_a_drink_is_hot_unless_its_name_says_cold(self):
        for name in ["Latte", "Americano (Black)", "Earl Grey - Hot", "Hot Chocolate", "Mocha"]:
            self.assertEqual(cravings.by_name(name), ["hot"], name)
        for name in ["Iced Latte", "Caramel Frappe", "Toffee Nut Coffee Frappuccino®", "Frozen Hot Chocolate", "Iced Caramel Hot Chocolate",
                     "Mango Smoothie", "Orange Juice", "Sparkling Raspberry Lemonade", "Original Cold Brew", "Chocolate Milkshake",
                     "Pret Ginger Kombucha", "Natural Mineral Water", "Strawberry Lemonade Spritz"]:
            self.assertEqual(cravings.by_name(name), ["cold"], name)

    def test_a_name_that_says_nothing_either_way_is_left_to_the_map(self):
        for name in ["Semi Skimmed milk cup", "Whipped Cream", "Mimosa", "Soft Drinks"]:
            self.assertEqual(cravings.by_name(name), [], name)
        for name in ["Pepsi Max Cherry", "Dr Pepper", "Irn-Bru"]:
            self.assertEqual(cravings.by_name(name), ["cold"], name)
        self.assertEqual(cravings.by_name("Appletiser"), ["cold"])

    def test_hot_or_iced_is_both(self):
        self.assertEqual(cravings.by_name("Vietnamese coffee - black, hot or iced"), ["hot", "cold"])


class SetCravings(unittest.TestCase):
    CFG = {"sections": {"Coffee": "hot", "Fizz": "cold", "Bakes": "sweet", "Mixed": {"food": "snack", "drink": "drink"},
                        "Teas & Coffees": "drink", "Wine": "other", "Tubs": "none", "Brekkie": "breakfast"},
           "items": {"Bakes|Salt": "none", "Brekkie|Hash": ["breakfast", "snack"], "Teas & Coffees|Iced tea": "cold"}}

    def test_each_row_gets_its_sections_craving_and_a_named_item_overrides_it(self):
        d = menu([{"name": "Latte", "section": "Coffee"}, {"name": "Cola", "section": "Fizz"}, {"name": "Cake", "section": "Bakes"},
                  {"name": "Salt", "section": "Bakes"}, {"name": "Hash", "section": "Brekkie"}, {"name": "Shiraz", "section": "Wine"},
                  {"name": "Tube", "section": "Tubs"}])
        self.assertNotIn("Other", run(d, self.CFG))  # (it does say the map names sections this menu lacks)
        self.assertEqual({i["name"]: i["cravings"] for i in d["items"]}, {
            "Latte": ["hot"], "Cola": ["cold"], "Cake": ["sweet"], "Salt": [], "Hash": ["breakfast", "snack"], "Shiraz": ["other"], "Tube": []})

    def test_a_section_can_be_set_for_its_food_and_its_drinks_separately(self):
        d = menu([{"name": "Crisps", "section": "Mixed", "course": "food"}, {"name": "Iced Tea", "section": "Mixed", "course": "drink"},
                  {"name": "Latte", "section": "Mixed", "course": "drink"}, {"name": "Chocolate Shake", "section": "Mixed", "course": "both"}])
        run(d, self.CFG)
        self.assertEqual([i["cravings"] for i in d["items"]], [["snack"], ["cold"], ["hot"], ["cold"]])  # both: its drink half

    def test_a_drink_section_is_hot_or_cold_by_each_dishs_name(self):
        d = menu([{"name": "Flower teas", "section": "Teas & Coffees"}, {"name": "Iced tea", "section": "Teas & Coffees"},
                  {"name": "Vietnamese coffee - white, hot or iced", "section": "Teas & Coffees"}])
        run(d, self.CFG)
        self.assertEqual([i["cravings"] for i in d["items"]], [["hot"], ["cold"], ["hot", "cold"]])

    def test_parts_add_ons_and_the_avoid_list_get_none(self):
        d = menu([{"name": "Bun", "section": "Coffee", "role": "part"}, {"name": "Syrup", "section": "Coffee", "addon": True},
                  {"name": "Milk", "section": "Coffee", "role": "ingredient"}], [{"name": "Mocha", "section": "Coffee"}])
        run(d, self.CFG)
        self.assertEqual(["cravings" in i for i in d["items"] + d["avoid"]], [False, False, False, False])

    def test_a_section_the_map_doesnt_know_goes_under_other_and_warns_without_stopping_the_build(self):
        d = menu([{"name": "Seasonal Thing", "section": "Brand new section"}, {"name": "Latte", "section": "Coffee"}])
        said = run(d, self.CFG, "chain")
        self.assertEqual(d["items"][0]["cravings"], ["other"])
        self.assertIn("WARNING", said)
        self.assertIn("Brand new section", said)

    def test_a_drink_the_name_cant_place_and_a_food_row_in_a_drink_section_go_under_other_with_a_warning(self):
        d = menu([{"name": "Whipped Cream Thing", "section": "Teas & Coffees", "course": "drink"}, {"name": "Toast", "section": "Teas & Coffees", "course": "food"},
                  {"name": "Toast", "section": "Mixed", "course": "drink"}])
        said = run(d, self.CFG)
        self.assertEqual([i["cravings"] for i in d["items"]], [["other"], ["other"], ["other"]])
        self.assertIn("Whipped Cream Thing", said)
        self.assertIn("Toast", said)

    def test_a_section_with_nothing_to_order_in_it_doesnt_warn(self):
        d = menu([{"name": "Syrup", "section": "Syrups", "addon": True}], [{"name": "Mocha", "section": "Avoid only"}])
        self.assertNotIn("Other", run(d, self.CFG))

    def test_a_setting_the_guide_no_longer_has_only_warns(self):
        said = run(menu([{"name": "Latte", "section": "Coffee"}]), {"sections": {"Coffee": "hot", "Gone": "cold"}, "items": {"Gone|Thing": "cold"}})
        self.assertIn("Gone", said)

    def test_a_restaurant_with_no_map_puts_everything_under_other_and_warns_once(self):
        d = menu([{"name": "A", "section": "S"}, {"name": "B", "section": "T"}])
        out = io.StringIO()
        with redirect_stdout(out):
            cravings.set_cravings(d, {}, "new-chain")
        self.assertEqual([i["cravings"] for i in d["items"]], [["other"], ["other"]])
        self.assertIn("new-chain", out.getvalue())

    def test_a_misspelt_craving_in_the_map_stops_the_build(self):
        for cfg in ({"sections": {"Coffee": []}}, {"items": {"Coffee|Latte": []}}, {"sections": {"Coffee": "hott"}}, {"sections": {"Mixed": {"food": "meal", "drink": "tea"}}}, {"items": {"Coffee|Latte": ["hot", "warm"]}}):
            with self.assertRaises(SystemExit):
                run(menu([{"name": "Latte", "section": "Coffee"}]), cfg)


class EveryChain(unittest.TestCase):
    """The maps that ship: every restaurant has one, its values are real cravings, and no dish in the menus built
    from the saved guides is left to the fallback (a new guide's new section is, and warns)."""

    def test_every_chains_map_is_valid_and_names_only_real_values(self):
        for folder in sorted((ROOT / "restaurants").iterdir()):
            f = folder / "restaurant.json"
            if folder.name.startswith("_") or not f.exists():
                continue
            cfg = json.loads(f.read_text(encoding="utf-8"))
            self.assertIn("cravings", cfg, folder.name)
            run(menu([]), cfg["cravings"], folder.name)  # raises on a misspelt value

    def test_the_built_menus_leave_nothing_to_the_fallback(self):
        built = sorted((ROOT / "site" / "data" / "r").glob("*.json"))
        if not built:
            self.skipTest("run tools/build.py first")
        for f in built:
            d = json.loads(f.read_text(encoding="utf-8"))
            cfg = json.loads((ROOT / "restaurants" / f.stem / "restaurant.json").read_text(encoding="utf-8"))["cravings"]
            for i in d["items"]:
                if i.get("role") or i.get("addon"):
                    self.assertNotIn("cravings", i, f"{f.stem}: {i['name']}")
                    continue
                self.assertIsInstance(i.get("cravings"), list, f"{f.stem}: {i['name']}")
                # "other" is a real answer (alcohol), but only when the map says so: an unknown section also gets it
                if i["cravings"] == ["other"]:
                    named = i["section"] in cfg.get("sections", {}) or f"{i['section']}|{i['name']}" in cfg.get("items", {})
                    self.assertTrue(named, f"{f.stem}: {i['section']!r} isn't in the craving map")


if __name__ == "__main__":
    unittest.main()
