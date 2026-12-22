"""
Bill's: tools/fetch_bills.py reads its menu pages, tools/adapters/bills_uk_json.py decides what goes on which list.

Run: python -m unittest discover -s tests
"""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import fetch_bills  # noqa: E402
from adapters import bills_uk_json as bills  # noqa: E402

ABOUT = ("Not all ingredients are listed on the menu. Processes are in place to ensure that meals are fine. Items labelled 'Suitable' may contain "
         "ingredients derived from cereals. These cereals are still declared. 'May Contain' refers to shared equipment.")
MAIN, COPY = "Brunch, Lunch & Dinner", "Gluten-Free Brunch, Lunch & Dinner"


def dish(name, section="MAINS", contains=(), may=(), coeliac=True, about=""):
    return {"menuSection": section, "section": section, "name": name, "about": about, "contains": bool(contains), "mayContain": bool(may),
            "cereals": list(contains), "mayCereals": list(may), "coeliac": coeliac}


def wheat(name, **more):
    return dish(name, contains=["Wheat"], coeliac=False, **more)


class Reader(unittest.TestCase):
    def build(self, usual, copy=(), drop=None, about=ABOUT, **others):
        given = {MAIN: usual, COPY: copy, **{k.replace("_", " "): v for k, v in others.items()}}
        menus = [{"name": n, "dishes": list(given.get(n, ()))} for n in bills.MENUS if n != drop]
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(bills, "MIN_DISHES", 1), contextlib.redirect_stdout(io.StringIO()):
            (Path(tmp) / "guides").mkdir()
            (Path(tmp) / "guides" / "bills-allergens-2026-12-22.json").write_text(
                json.dumps({"fetched": "2026-12-22", "about": about, "menus": menus}), encoding="utf-8")
            out = bills.build(tmp, {})
        return {i["name"]: i for i in out["items"]}, {a["name"]: a for a in out["avoid"]}

    def test_each_way_a_dish_can_name_gluten_is_avoided(self):
        ok, avoid = self.build([dish("STEAK"), wheat("PIE"), dish("TOSTADA", contains=["Barley"], may=["Wheat"], coeliac=False),
                                dish("MACCHIATO", may=["Oats"]), dish("GRANOLA", about="With gluten free oats"), dish("CIDER", coeliac=False)])
        self.assertEqual(list(ok), ["Steak"])
        self.assertEqual(avoid["Tostada"]["reason"], "Contains barley. May contain wheat.")
        self.assertEqual((avoid["Macchiato"]["tag"], avoid["Macchiato"]["gluten"]), ("May contain gluten", ["OAT"]))
        self.assertEqual(avoid["Granola"]["gluten"], ["OAT"])
        self.assertEqual(avoid["Cider"]["tag"], "Not marked suitable")

    def test_a_dish_marked_for_coeliacs_that_declares_a_cereal_is_avoided_and_says_so(self):
        _, avoid = self.build([], [dish("CLASSIC BURGER", contains=["Barley"])])
        self.assertIn('marks this "Suitable for Coeliacs" and still declares barley', avoid["Classic Burger"]["info"])

    def test_a_dish_fine_only_on_the_copy_is_asked_for(self):
        ok, avoid = self.build([wheat("CAESAR SALAD"), wheat("BURGER"), dish("SALMON"), dish("SOUP")],
                               [dish("CAESAR SALAD"), dish("BURGER", contains=["Barley"]), dish("SOUP"), dish("GF FLATBREAD")])
        self.assertEqual({n: (i["order"], i.get("note")) for n, i in ok.items()},
                         {"Caesar Salad": ("modify", bills.CHANGE), "Salmon": ("asis", None), "Soup": ("asis", None), "Flatbread": ("modify", bills.CHANGE)})
        self.assertIn("leaves it off", ok["Salmon"]["info"])
        self.assertNotIn("info", ok["Soup"])
        self.assertEqual(list(avoid), ["Burger"])

    def test_menus_or_sizes_that_disagree_count_as_gluten(self):
        ok, avoid = self.build([dish("WINGS", about="Small"), wheat("WINGS", about="Large"), dish("STEW")], [wheat("STEW")])
        self.assertEqual((ok, sorted(avoid)), ({}, ["Stew", "Wings"]))

    def test_a_flavour_or_filling_is_named_for_what_it_is(self):
        ok, avoid = self.build([dish("HALLOUMI", section="TO START"), wheat("HALLOUMI", section="SHAWARMAS"), wheat("SMOKED STREAKY BACON", section="PANCAKES"),
                                dish("SMOKED STREAKY BACON", section="EXTRAS")], Drinks_Menu=[dish("OAT", contains=["Oats"], coeliac=False)])
        self.assertEqual((sorted(ok), sorted(avoid)),
                         (["Halloumi", "Smoked Streaky Bacon"], ["Halloumi Shawarma", "Oat Milk", "Smoked Streaky Bacon Pancakes"]))

    def test_the_apps_own_headings_never_say_gluten_free_or_a_price(self):
        self.assertEqual([bills.section_name("", dish("X", section=s)) for s in ("GLUTEN FREE DESSERTS", "Mini Dessert & a Hot Drink £7.50", "EXTRA'S FOR +£1")],
                         ["GF Desserts", "Mini Dessert & a Hot Drink", "Extra's"])

    def test_it_stops_on_what_it_doesnt_know(self):
        for bad in ({"drop": COPY}, {"about": "Ask us about allergens."}):
            with self.assertRaises(SystemExit):
                self.build([dish("STEAK")], **bad)


LABELS = '<a data-label-id="12" data-label-name="Cereals containing Gluten"></a><a data-label-id="49" data-label-name="Suitable for Coeliacs"></a>'


def page(every="12", sure="12", says=("contain", "Contains: </b>Milk, Cereals containing Gluten (Wheat, Barley)"), name="CHIPS"):
    return (LABELS + '<div class="k10-course__name k10-w-course__name k10-course__name_level_1 "><span>SIDES</span></div>'
            '<span class="k10-course__name k10-w-course__name_level_2 k10-course__name_level_2">DIPS</span>'
            f'<div class="k10-recipe" data-labels="{every}" data-all-labels="{every}" data-no-may-labels="{sure}" data-recipe-order="1">\n'
            f'<div class="k10-popover" data-x="1"><div class="k10-popover__labels k10-popover__labels_{says[0]} x"><b>{says[1]}</div></div>'
            f'<span class="k10-recipe__name k10-w-recipe__name">{name}</span><div class="k10-recipe__desc k10-w-recipe__desc">Hot</div></div>')


class Fetch(unittest.TestCase):
    def test_a_dish_is_read_with_its_section_and_marks(self):
        self.assertEqual(fetch_bills.dishes(page()), [{**dish("CHIPS", contains=["Barley", "Wheat"], coeliac=False, about="Hot"),
                                                       "menuSection": "SIDES", "section": "DIPS"}])

    def test_words_that_disagree_with_the_label_codes_stop_it(self):
        for bad in (page(every="11", sure="11"), page(sure=""), page(every="12,49", sure="12,49"), page(says=("may", "May contain: </b>Milk")),
                    page(name=""), LABELS, page().replace("data-label-id", "data-id")):
            with self.assertRaises(ValueError):
                fetch_bills.dishes(bad)

    def test_a_menu_it_doesnt_know_stops_it(self):
        option = '<a href="#" data-menu-code="x" data-menu-identifier="' + "a" * 36 + '"><span>{}</span></a>'
        self.assertEqual([n for _, n in fetch_bills.menus(option.format("Breakfast") + option.format("Christmas Set Menu"))], ["Breakfast"])
        with self.assertRaises(ValueError):
            fetch_bills.menus(option.format("Sunday Roast"))


if __name__ == "__main__":
    unittest.main()
