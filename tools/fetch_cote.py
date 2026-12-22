#!/usr/bin/env python3
"""
Save a snapshot of Côte's allergen guide, for tools/adapters/cote_uk_json.py to build the menu from.

Côte publishes no allergen guide as a file: its website links a page (menus.tenkites.com/cote/cote) that shows one menu
at a time, with a tick (contains) or an M (may contain) per allergen, the same in words, and each dish's ingredients.
This reads the menus every branch has, one at a time with a pause between, and writes what they say to
restaurants/cote-uk/guides/cote-allergens-<date>.json. Run it by hand when the app says the menu is due a re-check or
Côte changes its menu; then open a pull request as for any new guide.

Nothing is written unless every page reads cleanly: an unknown menu, an unknown mark, or a tick that disagrees with the
words stops the run, so the app keeps the menu it has.

Usage:
  python tools/fetch_cote.py
"""
import html
import json
import re
import sys
import time
from datetime import date
from pathlib import Path

from fetch_nandos import get, text

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "restaurants" / "cote-uk" / "guides"
SITE = "https://menus.tenkites.com/cote/cote"
CLAIM_PAGE = "https://www.cote.co.uk/our-philosophy/gluten-free-menu"
PAUSE = 8  # at 1.5 seconds the site stopped answering
GF = " - Gluten Free"
MENUS = {"Cote Brasserie Weekday Menu", "Cote Brasserie Weekend Menu", "Prix Fixe", "Treat Yourself", "Breakfast", "Weekend Brunch",
         "Kids Menu", "Kids Breakfast", "Drinks Menu", "Digestif"}
# menus for a few days or one branch
LEFT_OUT = re.compile(r"festive|christmas|\bnye\b|\bonly\b|canapes", re.I)
GLUTEN = "Cereals with Gluten"
MARKS = {"LabelValueYes": "yes", "LabelValueMay": "may", "LabelValueNo": "no"}


def menus(page):
    """(id, name) of each menu in the page's chooser, in its order; stops on one this file doesn't know."""
    found = []
    for option in re.split(r'class="k10-menu-selector__option"', page)[1:]:
        gid = re.search(r'data-menu-identifier="([0-9a-f-]{36})"', option)
        shown = re.search(r'class="k10-menu-selector__option-name [^>]*>(.*?)</', option, re.S)
        if not gid or not shown:
            raise ValueError("a menu in the chooser with no id or name")
        gid, name = gid[1], text(shown[1])
        if name.removesuffix(GF) in MENUS:
            found.append((gid, name))
        elif not LEFT_OUT.search(name):
            raise ValueError(f"a menu this tool doesn't know: {name!r}. Add it to MENUS or LEFT_OUT")
    return found


def dishes(page):
    """Every dish of one menu: its section, name, gluten marks, the same in words, and its ingredients."""
    page = re.sub(r"<(style|script).*?</\1>", "", page, flags=re.S)
    heading = r'<div class="k10-course__name k10-w-course__name(?:_level_2)? k10-w-table-cell'
    row = r'<[^>]*class="k10-recipe k10-w-recipe k10-recipe_not-byo k10-recipe_menu-item k10-recipe_desktop k10-w-recipe_desktop k10-w-recipe__info"'
    section, out = None, []
    for part in re.split(f"(?={heading})|(?={row})", page):
        if re.match(heading, part):
            section = text(re.match(r"<div[^>]*>(.*?)</div>", part, re.S)[1])
        elif re.match(row, part):
            name = text(re.search(r'k10-recipe__name-value[^>]*>(.*?)</', part, re.S)[1])
            marks = {}
            for label, cell in re.findall(r'data-label-id="\d+" data-label-name="([^"]*)"(.*?)(?=data-label-id=|k10-recipe-card__details|$)', part, re.S):
                mark = re.search(r'data-label-name="(\w+)"', cell)
                if not mark or mark[1] not in MARKS:
                    raise ValueError(f"{name}: {label.strip()} has a mark this tool doesn't know")
                marks[html.unescape(label).strip()] = MARKS[mark[1]]
            card = re.search(r'k10-recipe__label-names-wrapper[^>]*>(.*?)<div class="hidden"', part, re.S)
            lines = [text(x) for x in re.findall(r"<div>(.*?)</div>", card[1] if card else "", re.S)]
            says = {k: " ".join(x.split(":", 1)[1].strip() for x in lines if x.startswith(k + ":")) for k in ("Suitable for", "Contains", "May contain")}
            if not section or {GLUTEN, "Gluten Free", "Gluten Free Optional"} - set(marks):
                raise ValueError(f"{name}: no section, or no gluten marks")
            suitable = [x.strip() for x in says["Suitable for"].split(",")]
            told = "yes" if GLUTEN in says["Contains"] else "may" if GLUTEN in says["May contain"] else "no"
            if (marks[GLUTEN], marks["Gluten Free"], marks["Gluten Free Optional"]) != (
                    told, *("yes" if x in suitable else "no" for x in ("Gluten Free", "Gluten Free Optional"))):
                raise ValueError(f"{name}: the marks and the words disagree about gluten")
            ingredients = re.search(r'k10-recipe__ingredients-wrapper">(.*?)</div>', part, re.S)
            out.append({"section": section, "name": name, "gluten": marks[GLUTEN],
                        "cereals": sorted(set(re.findall(rf"{GLUTEN} \(([^)]*)\)", says["Contains"] + says["May contain"]))),
                        "glutenFree": marks["Gluten Free"] == "yes", "optional": marks["Gluten Free Optional"] == "yes",
                        "ingredients": text(ingredients[1]) if ingredients else ""})
    if not out:
        raise ValueError("no dishes")
    return out


def about(page):
    """The page's own introduction, word for word."""
    found = re.search(r"This guide provides information on allergens.*?Please speak to the Manager on duty to place your order\.", text(page))
    if not found:
        raise ValueError("no introduction")
    return found[0]


def updated(page):
    """The date in the menu's own file name (June2026-Breakfast_2026-12-17.pdf)."""
    found = re.search(r'data-file-name="[^"]*_(\d{4}-\d{2}-\d{2})\.pdf"', page)
    if not found:
        raise ValueError("no date in the menu's file name")
    return date.fromisoformat(found[1]).isoformat()


def claim(page):
    """What Côte's website says about its accreditation, word for word (its text is cut into spans inside words)."""
    found = re.search(r"We are very proud to be[^.]*accredited since \d{4}", text(re.sub(r"</?span[^>]*>", "", page)))
    if not found:
        raise ValueError(f"no accreditation sentence on {CLAIM_PAGE}")
    return found[0] + "."


def main():
    first = get(SITE)
    snapshot = {"source": SITE, "fetched": date.today().isoformat(), "about": about(first),
                "claim": claim(get(CLAIM_PAGE)), "claimPage": CLAIM_PAGE, "updated": "", "menus": []}
    for gid, name in menus(first):
        time.sleep(PAUSE)
        try:
            page = get(f"{SITE}?mguid={gid}")
            found = dishes(page)
            snapshot["updated"] = max(snapshot["updated"], updated(page))
        except Exception as e:
            raise SystemExit(f"ERROR: {name}: {e}. Nothing written.")
        snapshot["menus"].append({"name": name, "dishes": found})
        print(f"{name}: {len(found)} dishes", flush=True)
    missing = MENUS - {m["name"] for m in snapshot["menus"]}
    if missing:
        raise SystemExit(f"ERROR: no {', '.join(sorted(missing))} in Côte's chooser. Nothing written.")
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"cote-allergens-{snapshot['fetched']}.json"
    path.write_text(json.dumps(snapshot, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"Wrote {sum(len(m['dishes']) for m in snapshot['menus'])} dishes to {path}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
