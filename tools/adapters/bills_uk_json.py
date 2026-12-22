#!/usr/bin/env python3
"""
Reader for Bill's allergen guide, from the snapshot tools/fetch_bills.py saves in guides/ (bills-allergens-<date>.json):
each menu's dishes with what Bill's says about gluten (contains, may contain) and its "Suitable for Coeliacs" mark.

For each dish:
  * contains or may contain gluten: Avoid. Bill's marks some of these as suitable for coeliacs too (porridge and granola
    with gluten free oats, buns with barley), because its mark is about the amount of gluten, not the ingredients
  * its name or description names a gluten cereal: Avoid
  * not marked as suitable for coeliacs: Avoid
  * otherwise: no gluten ingredients
Bill's has gluten free copies of its breakfast, main and kids menus. A dish that has gluten on the usual menu and passes
every rule above on that copy is listed as Ask, with "From the GF menu" as the change.
"""
import json
import re
from pathlib import Path

from . import notices
from .common import CEREAL, cereal_code, cereal_word, one_of_each, result

MIN_DISHES = 400
CHANGE = "From the GF menu"  # as Bill's staff know it; the app doesn't call it gluten free itself
# menu -> what its sections are named for, and whether it's the gluten free copy
MENUS = {"Breakfast": ("Breakfast", False), "Gluten Free Breakfast Menu": ("Breakfast", True),
         "Brunch, Lunch & Dinner": ("", False), "Gluten-Free Brunch, Lunch & Dinner": ("", True),
         "Kids Menu": ("Kids", False), "Gluten-Free Kids Menu": ("Kids", True), "Desserts": ("", False), "Drinks Menu": ("", False)}
COPIED = {"Breakfast", "Brunch, Lunch & Dinner", "Kids Menu"}
# in these sections a dish is named only for its filling or flavour; the word says what it is
KIND = [(r"pancakes", "Pancakes"), (r"shawarma", "Shawarma"), (r"^milkshakes", "Milkshake"), (r"build your own burger", "Burger")]
SHORT = {"vg": "Vegan", "smk": "Smoked", "avo": "Avocado"}  # how the gluten free copy shortens a name
MILKS = {"semi-skimmed", "skimmed", "coconut", "oat", "soya"}


def newest_pdf(folder):
    """The newest snapshot (named newest_pdf like the other readers, so the guide watch can ask it)."""
    found = sorted(Path(folder).glob("bills-allergens-*.json"))
    if not found:
        raise SystemExit(f"ERROR: no Bill's allergen snapshot in {folder}. Run tools/fetch_bills.py.")
    for p in found:
        print(f"  found {p.name}")
    return found[-1]


def sentence(words):
    """Bill's capitals as ordinary words, and "GF" for its "gluten free", which the app doesn't say itself."""
    if sum(c.isupper() for c in words) > sum(c.islower() for c in words):
        words = re.sub(r"[^\W\d_]+(?:'[^\W\d_]+)*", lambda w: w[0].capitalize(), words)
    return re.sub(r"gluten[- ]free", "GF", words, flags=re.I)


def called(d):
    """A dish's name as the app shows it."""
    name = re.sub(r"^(?:add(?: an?)?|extra|gf)\s+", "", d["name"].replace("’", "'"), flags=re.I)
    name = " ".join(SHORT.get(w.lower(), w) for w in sentence(name).split())
    where = d["section"] or d["menuSection"]
    for pattern, kind in KIND:
        # (a burger's filling has no description; the turkey dinner filed with them has)
        if re.search(pattern, where, re.I) and kind.lower() not in name.lower() + "s" and not (kind == "Burger" and d["about"]):
            name += f" {kind}"
    if name.lower() in MILKS:
        name += " Milk"
    return name


def key(name):
    return " ".join(re.sub(r"s$", "", w) for w in re.findall(r"[^\W_]+", name.lower().replace("'", "")))


def verdict(d):
    """None when nothing Bill's says about a dish names gluten and it's marked for coeliacs, else what an Avoid row says."""
    sure, maybe = (sorted({cereal_code(c) for x in d[k] for c in CEREAL.findall(x)}) for k in ("cereals", "mayCereals"))
    said = lambda codes: re.sub(r", (?=[^,]*$)", " and ", ", ".join(cereal_word(c) for c in codes))
    if d["contains"] or d["mayContain"]:
        reasons = [f"{how} {said(which) or 'gluten'}." for how, which, there in
                   (("Contains", sure, d["contains"]), ("May contain", maybe, d["mayContain"])) if there]
        out = {"gluten": sorted({*sure, *maybe}) or ["GLUTEN"], "reason": " ".join(reasons)}
        if not d["contains"]:
            out["tag"] = "May contain gluten"
        if d["coeliac"]:
            out["info"] = f'Bill\'s marks this "Suitable for Coeliacs" and still declares {said(sure or maybe) or "gluten"}, which this app counts as gluten.'
        return out
    # "gluten free flatbread" names no cereal; "gluten free oats" are oats, and still count
    words = re.sub(r"\b(?:gluten[- ]free|gf)\b", "", f"{d['name']} {d['about']}", flags=re.I)
    if named := sorted({cereal_code(c) for c in CEREAL.findall(words)}):
        return {"gluten": named, "reason": f"Its name or description names {said(named)}.",
                "decided": f"Bill's marks no gluten for this but its name or description names {said(named)}, so the app treats it as containing gluten."}
    if not d["coeliac"]:
        return {"gluten": [], "reason": "Bill's shows no gluten for this but doesn't mark it as suitable for coeliacs.", "tag": "Not marked suitable"}
    return None


def section_name(prefix, d):
    where = sentence((d["section"] or d["menuSection"] or "To share").split("|")[0].replace("’", "'"))
    where = re.sub(r"\s*(?:\bfor )?\+?£[\d.]+", "", where, flags=re.I).strip()
    return f"{prefix}: {where}" if prefix and where != prefix else where


def build(folder, config):
    path = newest_pdf(Path(folder) / "guides")
    print(f"  building from {path.name}")
    snap = json.loads(path.read_text(encoding="utf-8"))
    count = sum(len(m["dishes"]) for m in snap["menus"])
    if count < MIN_DISHES:
        raise SystemExit(f"ERROR: {path.name} has only {count} dishes. Menu not updated.")
    if {m["name"] for m in snap["menus"]} != set(MENUS):
        raise SystemExit(f"ERROR: {path.name}: the menus aren't the ones this reader knows. Menu not updated.")
    warnings, ok, avoid = [], [], []
    # one row per dish of a menu: sizes, and extras offered under several headings, are the same dish
    rows = {}
    for m in snap["menus"]:
        prefix, copy = MENUS[m["name"]]
        for d in m["dishes"]:
            name = called(d)
            row = rows.setdefault((prefix, key(name)), {"name": name, "section": section_name(prefix, d), "copied": False, "usual": [], "copy": []})
            row["copied"] = row["copied"] or m["name"] in COPIED
            row["copy" if copy else "usual"].append(verdict(d))
    for r in rows.values():
        item = {"name": r["name"], "section": r["section"], "sub": None, "pages": []}
        usual, copy = (next((v for v in r[k] if v), None) for k in ("usual", "copy"))
        if len({bool(v) for v in r["usual"]}) > 1 or len({bool(v) for v in r["copy"]}) > 1:
            warnings.append(f"{r['name']}: listed more than once, and only some show gluten; treated as containing gluten")
        if r["usual"] and not usual and copy:
            warnings.append(f"{r['name']}: fine on the usual menu but not on the gluten free one; treated as containing gluten")
            avoid.append({**item, **copy, "decided": "Bill's menus disagree about this, so the app treats it as containing gluten."})
        elif r["usual"] and not usual:
            off = {"info": 'Bill\'s marks this "Suitable for Coeliacs" but leaves it off what it calls its gluten free menu, so ask there.'}
            ok.append({**item, "order": "asis", **(off if r["copied"] and not r["copy"] else {})})
        elif r["copy"] and not copy:
            ok.append({**item, "order": "modify", "note": CHANGE, **({"info": "The usual one contains gluten."} if usual and usual["gluten"] else {})})
        else:
            avoid.append({**item, **(usual or copy)})
    # a dish to avoid on one menu that's fine on another says which it is
    listed = {i["name"].lower() for i in ok}
    for a in avoid:
        if a["name"].lower() in listed:
            a["name"] += f" ({a['section'].split(':')[0].lower()} menu)"
    ok, avoid = one_of_each(ok, avoid, warnings)
    about = notices._sentences(snap["about"])
    pick = lambda pat: " ".join(s for s in about if re.search(pat, s))
    quotes = [("cross-contact", "What it calls gluten free", pick(r"^Processes are in place|^Items labelled")),
              ("cross-contact", notices.LABELS["cross-contact"], pick(r"May Contain")),
              ("recipes", notices.LABELS["recipes"], pick(r"^Not all ingredients"))]
    if not all(t for _, _, t in quotes):
        raise SystemExit(f"ERROR: {path.name}: Bill's introduction has changed. Check it, then update the reader. Menu not updated.")
    # the pages show no date of their own, so the guide's is the day they were read
    return result(path.name, {"title": "Allergen guide", "runs": None, "version": snap["fetched"]},
                  "Bill's: excludes dishes that contain or may contain gluten, that name a gluten cereal, or that aren't marked as "
                  "suitable for coeliacs.", ok, avoid, warnings,
                  [{"kind": k, "label": label, "text": t, "pages": [], "pagesTotal": 0} for k, label, t in quotes], rows=count)
