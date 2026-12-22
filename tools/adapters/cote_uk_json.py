#!/usr/bin/env python3
"""
Reader for Côte's allergen guide, from the snapshot tools/fetch_cote.py saves in guides/ (cote-allergens-<date>.json):
each menu's dishes with Côte's gluten mark (contains, may contain, none), its "Gluten Free" mark and the ingredients.

For each dish:
  * gluten marked, or may contain gluten: Avoid
  * no gluten marked, but the ingredients name a gluten cereal (oats included), or rusk that isn't said to be gluten
    free: Avoid, because the two disagree
  * no gluten marked and not marked Gluten Free either: Avoid, as not marked suitable
  * otherwise: no gluten ingredients
Côte has a second copy of some menus, "- Gluten Free", with the dishes it changes. A dish that contains gluten on the
usual menu and passes every rule above on that copy is listed as Ask, with "From the GF menu" as the change.
"""
import json
import re
import unicodedata
from pathlib import Path

from . import notices
from .common import CEREAL, cereal_code, cereal_word, one_of_each, result

MIN_DISHES = 400
GF = " - Gluten Free"
CHANGE = "From the GF menu"  # as Côte's staff know it; the app doesn't call it gluten free itself
# a menu's sections are named for it, because "To Start" and "Sides" are on several; menus that share a prefix are one menu
PREFIX = {"Cote Brasserie Weekday Menu": "", "Cote Brasserie Weekend Menu": "", "Prix Fixe": "Prix Fixe", "Treat Yourself": "",
          "Breakfast": "Breakfast", "Weekend Brunch": "Weekend Brunch", "Kids Menu": "Kids", "Kids Breakfast": "Kids Breakfast",
          "Drinks Menu": "", "Digestif": ""}
# one dish under two names (menu, name -> the name to use), checked by hand against both lists of ingredients
SAME = {("", "French Onion Soup - Vegetarian"): "Veggie French Onion Soup",
        ("", "Fougasse Wild Garlic & Sun-Dried Tomato Butter"): "Wild Garlic & Sun-Dried Tomato Butter Fougasse",
        ("", "Twice Baked Souffle"): "Twice Baked Cheese Soufflé",
        ("Breakfast", "Vegetarian Breakfast"): "Veggie Breakfast",
        ("Breakfast", "Avocado on Toast"): "Avocado Toast",
        ("Breakfast", "Baked Comté Omelette"): "Comté Omelette"}
# Eggs Hollandaise are listed by their topping there, and "Ham" is also a side
EGGS = {"Ham": "Benedict", "Salmon": "Royale", "Spinach": "Florentine"}
BEER = re.compile(r"\b(?:lager|pilsner|pilsener|ipa|ale|stout|bi[eè]re)\b", re.I)


def newest_pdf(folder):
    """The newest snapshot (named newest_pdf like the other readers, so the guide watch can ask it)."""
    found = sorted(Path(folder).glob("cote-allergens-*.json"))
    if not found:
        raise SystemExit(f"ERROR: no Côte allergen snapshot in {folder}. Run tools/fetch_cote.py.")
    for p in found:
        print(f"  found {p.name}")
    return found[-1]


def key(name):
    """A dish's name for matching two menus: no accents, "GF", "with wafer", "&", plural or punctuation."""
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"^gf\s+|\s+with wafer$", "", s)
    return " ".join(re.sub(r"s$", "", w) for w in re.findall(r"[a-z0-9]+", s))


def verdict(d):
    """None when Côte's marks and the ingredients all show no gluten, else what an Avoid row says."""
    words = re.sub(r"bulgaricus", "", d["ingredients"], flags=re.I)  # the yoghurt culture, not bulgur
    # "gluten free oats" are oats, and still count
    named = sorted({cereal_code(c) for c in CEREAL.findall(words)})
    marked = sorted({cereal_code(c) for x in d["cereals"] for c in CEREAL.findall(x)})
    said = lambda codes: re.sub(r", (?=[^,]*$)", " and ", ", ".join(cereal_word(c) for c in codes))
    if d["gluten"] == "yes":
        return {"gluten": marked or ["GLUTEN"], "reason": f"Contains {said(marked) or 'gluten'}."}
    if d["gluten"] == "may":
        return {"gluten": marked or ["GLUTEN"], "reason": f"May contain {said(marked) or 'gluten'}.", "tag": "May contain gluten"}
    if d["gluten"] != "no":
        raise SystemExit(f"ERROR: {d['name']}: unknown gluten mark {d['gluten']!r}. Menu not updated.")
    if named:
        cereals = [c for c in named if c != "GLUTEN"] or named
        return {"gluten": named, "reason": f"The ingredients name {said(cereals)}.",
                "decided": f"Côte marks no gluten for this but its ingredients name {said(cereals)}, so the app treats it as containing gluten."}
    if re.search(r"(?<!free )(?<!gf )\brusks?\b(?! gf\b)", words.replace("-", " "), re.I):
        return {"gluten": ["WHEAT"], "reason": "The ingredients name rusk, usually made from wheat.",
                "decided": "Côte marks no gluten for this but its ingredients name rusk without saying it's gluten free, so the app "
                           "treats it as containing gluten."}
    if named := sorted({cereal_code(c) for c in CEREAL.findall(d["name"])}):
        return {"gluten": named, "reason": f"Named for {said(named)}, which this app counts as gluten.",
                "decided": f"Côte marks no gluten for this, but it's named for {said(named)}, so it's on the Avoid list."}
    if not d["glutenFree"]:
        return {"gluten": [], "reason": "Côte shows no gluten for this but doesn't mark it as suitable.", "tag": "Not marked suitable"}
    if BEER.search(d["name"]) and not d["ingredients"]:
        return {"gluten": [], "tag": "Check in store",
                "reason": "Note from this app: a beer, usually made from barley, and Côte lists no ingredients for it. Check in store."}
    return None


def section_name(prefix, section):
    section = re.sub(r"^\+ |^GF (?=Dessert)", "", section).replace("GF Chocolate Mousse", "Grand Chocolate Mousse")
    section = section.title() if section.isupper() else section
    return f"{prefix}: {section}" if prefix else section


def build(folder, config):
    path = newest_pdf(Path(folder) / "guides")
    print(f"  building from {path.name}")
    snap = json.loads(path.read_text(encoding="utf-8"))
    count = sum(len(m["dishes"]) for m in snap["menus"])
    if count < MIN_DISHES:
        raise SystemExit(f"ERROR: {path.name} has only {count} dishes. Menu not updated.")
    warnings, ok, avoid = [], [], []
    usual, changed = {}, {}  # prefix -> the dishes of its menus, usual and gluten free copy
    for m in snap["menus"]:
        name = m["name"].removesuffix(GF)
        if name not in PREFIX:
            raise SystemExit(f"ERROR: {path.name}: a menu this reader doesn't know: {m['name']}. Menu not updated.")
        into = usual if name == m["name"] else changed
        into.setdefault(PREFIX[name], []).extend(m["dishes"])
    for prefix, dishes in usual.items():
        # one row per dish and section: the weekday and weekend menus share most of theirs, and the bar menu and the
        # digestifs repeat dishes and drinks that have a place already
        rows, places = {}, {}
        for d in dishes:
            name = SAME.get((prefix, d["name"]), d["name"])
            section, k = section_name(prefix, d["section"]), key(name)
            first = places.get(k)
            at = (section, k)
            if not prefix and first and first[0] != section:
                at = first
            places.setdefault(k, at)
            why = verdict(d)
            if at not in rows:
                rows[at] = {"name": name, "section": section, "why": why, "optional": d["optional"]}
            elif bool(why) != bool(rows[at]["why"]):
                warnings.append(f"{d['name']}: one menu shows gluten and another doesn't; treated as containing gluten")
                rows[at]["why"] = {**(why or rows[at]["why"]), "decided": "Côte's menus disagree about gluten for this, so the app treats it "
                                                                         "as containing gluten."}
        extra = {}
        for d in changed.get(prefix, []):
            section, name = d["section"], d["name"]
            name = EGGS[name] if "Eggs" in section and name in EGGS else SAME.get((prefix, name), name)
            at = [a for a in rows if a[1] == key(name) and ("Eggs" not in section or "Eggs" in a[0])]
            why = verdict(d)
            if why:  # the changed dish still doesn't pass: whatever the usual menu says stands, if it's there
                if not at:
                    extra[key(name)] = {"name": name, "section": section_name(prefix, section), "why": why}
                elif any(not rows[a]["why"] for a in at):
                    raise SystemExit(f"ERROR: {name}: fine on the usual menu but not on the gluten free one. Menu not updated.")
            elif not at:
                extra.setdefault(key(name), {"name": re.sub(r"^GF ", "", name), "section": section_name(prefix, section), "why": None, "ask": True})
            else:
                for a in at:
                    if rows[a]["why"]:
                        rows[a].update(why=None, ask=True)
        for r in [*rows.values(), *extra.values()]:
            item = {"name": r["name"], "section": r["section"], "sub": None, "pages": []}
            if r["why"]:
                may_ask = {"info": 'Côte marks this "Gluten Free Optional" but doesn\'t show what it changes, so ask there.'} if r.get("optional") else {}
                avoid.append({**item, **r["why"], **may_ask})
            elif r.get("ask"):
                ok.append({**item, "order": "modify", "note": CHANGE, "info": "The usual one contains gluten."})
            else:
                ok.append({**item, "order": "asis"})
    # a dish to avoid on one menu that can be changed on another (brunch has no gluten free copy) says which it is
    listed = {i["name"].lower() for i in ok}
    for a in avoid:
        if a["name"].lower() in listed:
            a["name"] += f" ({a['section'].split(':')[0].lower()} menu)"
    ok, avoid = one_of_each(ok, avoid, warnings)
    about = notices._sentences(snap["about"])
    pick = lambda pat: " ".join(s for s in about if re.search(pat, s))
    quotes = [("accreditation", "Its accreditation", snap["claim"]),
              ("accreditation", "What it calls gluten free", pick(r"^Gluten-Free describes")),
              ("cross-contact", notices.LABELS["cross-contact"], pick(r"^We use flour|^Gluten-Free describes|^We do handle")),
              ("cross-contact", notices.LABELS["cross-contact"], pick(r"^These are allergens")),
              ("recipes", notices.LABELS["recipes"], pick(r"^Please check the allergen information|^We do not declare"))]
    if not all(t for _, _, t in quotes):
        raise SystemExit(f"ERROR: {path.name}: Côte's introduction has changed. Check it, then update the reader. Menu not updated.")
    guide = {"title": "Allergen guide", "runs": None, "version": snap["updated"]}
    return result(path.name, guide,
                  "Côte: excludes dishes marked as containing or maybe containing gluten, not marked as suitable, or whose ingredients "
                  "name a gluten cereal.", ok, avoid, warnings,
                  [{"kind": k, "label": label, "text": t, "pages": [], "pagesTotal": 0} for k, label, t in quotes], rows=count)
