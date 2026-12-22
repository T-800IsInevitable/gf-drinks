"""
Côte: tools/fetch_cote.py reads its allergen pages, tools/adapters/cote_uk_json.py decides what goes on which list.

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
import fetch_cote  # noqa: E402
from adapters import cote_uk_json as cote  # noqa: E402

ABOUT = ("This guide provides information on allergens. These are allergens that our suppliers have identified as potentially present or where a "
         "shared fryer is used. Please check the allergen information every time you visit our restaurant. We use flour in our kitchens. "
         "Gluten-Free describes foods with no more than 20 parts per million. We do handle other allergens. We do not declare every "
         "ingredient. Please speak to the Manager on duty to place your order.")


def dish(name, section="To Start", gluten="no", ingredients="Potato", suitable=True, cereals=(), optional=False):
    return {"section": section, "name": name, "gluten": gluten, "cereals": list(cereals), "glutenFree": suitable, "optional": optional,
            "ingredients": ingredients}


def wheat(name, **more):
    return dish(name, gluten="yes", ingredients="Wheat Flour", suitable=False, cereals=["Wheat"], **more)


class Reader(unittest.TestCase):
    def build(self, usual, changed=(), menu="Breakfast", **others):
        menus = [{"name": menu, "dishes": list(usual)}, {"name": menu + cote.GF, "dishes": list(changed)}]
        menus += [{"name": n.replace("_", " "), "dishes": d} for n, d in others.items()]
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(cote, "MIN_DISHES", 1), contextlib.redirect_stdout(io.StringIO()):
            (Path(tmp) / "guides").mkdir()
            (Path(tmp) / "guides" / "cote-allergens-2026-12-22.json").write_text(
                json.dumps({"updated": "2026-12-17", "about": ABOUT, "claim": "We are accredited.", "menus": menus}), encoding="utf-8")
            out = cote.build(tmp, {})
        return {i["name"]: i for i in out["items"]}, {a["name"]: a for a in out["avoid"]}

    def test_each_way_a_dish_can_name_gluten_is_avoided(self):
        ok, avoid = self.build([dish("Fine"), wheat("Bread"), dish("Vodka", gluten="may", cereals=["Wheat"], suitable=False),
                                dish("Granola", ingredients="Gluten-free Oats"), dish("Juice", ingredients="Orange, Rye Flour"),
                                dish("Sausage", ingredients="Pork, Plain Rusks"), dish("Single Malt", ingredients=""),
                                dish("Cheese", suitable=False), dish("Pilsner 4%", ingredients="")])
        self.assertEqual(list(ok), ["Fine"])
        self.assertEqual(avoid["Vodka"]["tag"], "May contain gluten")
        self.assertEqual(avoid["Granola"]["gluten"], ["OAT"])
        self.assertIn("decided", avoid["Juice"])
        self.assertEqual(len(avoid), 8)

    def test_words_that_only_look_like_gluten_are_fine(self):
        ok, avoid = self.build([dish("A", ingredients="Maltodextrin, Buckwheat Flour, Lactobacillus Bulgaricus"),
                                dish("B", ingredients="Pork, GF Rusk"), dish("C", ingredients="Gluten-free Rusk, Rice"),
                                dish("D", ingredients="Rusk GF"), dish("Ginger Beer", ingredients="")])
        self.assertEqual((len(ok), avoid), (5, {}))

    def test_a_dish_changed_on_the_gluten_free_menu_is_asked_for(self):
        ok, avoid = self.build([wheat("Parfait"), wheat("Toast", optional=True), wheat("Rarebit")],
                               [dish("Parfait"), dish("Rarebit", ingredients="Wheat Starch"), dish("Soup")])
        self.assertEqual({n: (i["order"], i["note"]) for n, i in ok.items()},
                         {"Parfait": ("modify", cote.CHANGE), "Soup": ("modify", cote.CHANGE)})
        self.assertEqual(set(avoid), {"Toast", "Rarebit"})
        self.assertIn("Gluten Free Optional", avoid["Toast"]["info"])

    def test_a_ham_side_is_never_taken_for_the_eggs_with_ham(self):
        ok, _ = self.build([wheat("Benedict", section="Eggs Hollandaise"), dish("Ham", section="Sides")],
                           [dish("Ham", section="Eggs Hollandaise"), dish("Ham", section="Sides")])
        self.assertEqual((ok["Benedict"]["order"], ok["Ham"]["order"]), ("modify", "asis"))

    def test_menus_that_disagree_count_as_gluten(self):
        ok, avoid = self.build([dish("Gravy")], menu="Kids Breakfast", **{"Cote_Brasserie_Weekday_Menu": [dish("Pie")],
                                                                          "Cote_Brasserie_Weekend_Menu": [wheat("Pie")]})
        self.assertEqual((list(ok), list(avoid)), (["Gravy"], ["Pie"]))

    def test_a_dish_fine_on_one_menu_only_says_which_menu_isnt(self):
        ok, avoid = self.build([wheat("Toast")], [dish("Toast")], Weekend_Brunch=[wheat("Toast")])
        self.assertEqual((list(ok), list(avoid)), (["Toast"], ["Toast (weekend brunch menu)"]))

    def test_it_stops_on_what_it_doesnt_know(self):
        for menu, d in (("Supper", dish("A")), ("Breakfast", dish("A", gluten="perhaps"))):
            with self.assertRaises(SystemExit):
                self.build([d], menu=menu)
        with self.assertRaises(SystemExit):  # fine as usual, and not on the menu made to be free of it
            self.build([dish("Stew")], [wheat("Stew")])


def cell(label, value):
    return f'<div data-label-id="1" data-label-name="{label}"><span data-label-name="LabelValue{value}"></span></div>'


def page(gluten="No", words="Suitable for: Gluten Free"):
    return ('<div class="k10-course__name k10-w-course__name k10-w-table-cell">Sides</div>'
            '<div class="k10-recipe k10-w-recipe k10-recipe_not-byo k10-recipe_menu-item k10-recipe_desktop k10-w-recipe_desktop k10-w-recipe__info">'
            '<div class="k10-recipe__name-value">Chips</div>' + cell("Cereals with Gluten", gluten) + cell("Gluten Free Optional ", "No")
            + cell("Gluten Free", "Yes") + '<div class="k10-recipe-card__details"><div class="k10-recipe__ingredients-wrapper">Potato</div>'
            f'<div class="k10-recipe__label-names-wrapper"><div>{words}</div></div><div class="hidden"></div></div>')


class Fetch(unittest.TestCase):
    def test_a_dish_is_read_with_its_marks_words_and_ingredients(self):
        self.assertEqual(fetch_cote.dishes(page()), [dish("Chips", section="Sides")])

    def test_an_unknown_mark_or_words_that_disagree_stop_it(self):
        for bad in (page(gluten="Perhaps"), page(gluten="Yes"), page(words="Suitable for: Vegan"), "<p>nothing</p>"):
            with self.assertRaises(ValueError):
                fetch_cote.dishes(bad)

    def test_a_menu_it_doesnt_know_stops_it(self):
        option = ('<div class="k10-menu-selector__option"><span data-menu-identifier="' + "a" * 36 + '" class="k10-menu-selector__option-name ">'
                  "<span>{}</span></span></div>")
        self.assertEqual([n for _, n in fetch_cote.menus(option.format("Breakfast - Gluten Free") + option.format("Christmas Day"))],
                         ["Breakfast - Gluten Free"])
        with self.assertRaises(ValueError):
            fetch_cote.menus(option.format("Sunday Roast"))


if __name__ == "__main__":
    unittest.main()
