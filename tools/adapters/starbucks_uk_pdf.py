#!/usr/bin/env python3
"""
Reader for Starbucks UK beverage allergen guides (PDF).

Reads every product row, works out which drinks and milk versions contain a
cereal with gluten, and groups milk versions into one drink each.

  * A row contains gluten if its allergen column OR its ingredient list names,
    in BOLD CAPITALS: WHEAT, OAT(S), BARLEY, RYE, SPELT, KAMUT, GLUTEN or MALT.
    Oats count because the guides list them under "cereals containing gluten".
  * If the two columns disagree the row is treated as containing gluten and a
    warning is recorded, so a parsing slip can only hide a drink, never show
    an unsafe one as gluten free.
  * The build stops with an error if the PDF doesn't look like an allergen
    guide, so a bad upload can't wipe the live menu.
"""
import re
from pathlib import Path

import pdfplumber

from . import notices
from .common import CEREAL, CEREAL_CAPS as GLUTEN, cereal_code, cereal_word, mixed_milks, newest_by, result
from .common import clean as _clean

MILK_SUFFIX = re.compile(r"^(.*?)\s+[-–]\s+(.*\b(?:milk|drink))\s*(\(standard build\))?$", re.I)
STANDARD = re.compile(r"\s*\(standard build\)", re.I)
# Spelling slips in the source guides, corrected for display only.
TYPOS = {"Carmaelised": "Caramelised", "Hazenlut": "Hazelnut"}
MIN_ROWS = 100  # a real guide has several hundred rows


def clean(s):
    s = _clean(s)
    for bad, good in TYPOS.items():
        s = s.replace(bad, good)
    return s


def milk_label(v):
    v = clean(v).lower().replace("semi- skimmed", "semi-skimmed").replace("semi skimmed", "semi-skimmed")
    return v


def short_milk(v):
    return re.sub(r"\s+(milk|drink)$", "", v)


def decided(column, a, i):
    """How the app decided a row when the guide didn't make it plain, in plain English for the item's detail
    (None when the allergen column is filled in and agrees with the ingredients)."""
    if not column:
        return ("The guide's allergen column is blank for this, so the app went by its ingredient list, which names "
                + (" and ".join(sorted(g.lower() for g in i)) if i else "no gluten cereal") + ".")
    if bool(a) != bool(i):
        return ("The guide's allergen column and its ingredient list disagree about gluten, "
                "so the app treats it as containing gluten.")
    return None


def read_gluten(r, warnings, where):
    """Set a row's "gluten" and "decided" from its allergen column and its ingredient list (the food reader uses this
    too). The guide writes allergens in capitals, so that is what both columns are read for; a cereal word in any
    other case ("Oats", "Wheat flour") is the backstop: the row is treated as containing gluten, never listed."""
    a = set(GLUTEN.findall(r["allergens"]))
    i = set(GLUTEN.findall(r["ingredients"]))
    r["gluten"] = sorted({cereal_code(g) for g in a | i})
    if bool(a) != bool(i):
        warnings.append(f"{where}: allergen column {sorted(a) or 'none'} vs "
                        f"ingredients {sorted(i) or 'none'}; treated as containing gluten")
    if not r["allergens"]:
        warnings.append(f"{where}: allergen column empty; classified from ingredients")
    r["decided"] = decided(r["allergens"], a, i)
    loose = sorted({cereal_code(g) for g in CEREAL.findall(r["allergens"] + " " + r["ingredients"])})
    if loose and not (a | i):
        r["gluten"] = loose
        named = " and ".join(cereal_word(g) for g in loose)
        warnings.append(f"{where}: names {named} without the guide's usual capitals; treated as containing gluten")
        r["decided"] = f"The guide names {named} without its usual capitals, so the app treats it as containing gluten."


def guide_info(pdf, kind="Beverages", pages=3):
    """Season title, date range and version date from the cover pages. The food reader asks for kind="Food"."""
    text = "\n".join((pdf.pages[i].extract_text() or "") for i in range(min(pages, len(pdf.pages))))
    version = re.search(r"Version:\s*(\d{1,2})/(\d{1,2})/(\d{2,4})", text)
    vdate = None
    if version:
        d, m, y = (int(x) for x in version.groups())
        y = y + 2000 if y < 100 else y
        vdate = f"{y:04d}-{m:02d}-{d:02d}"
    title = re.search(rf"\b(Spring|Summer|Autumn|Winter|Holiday|Festive)\b[^\n]*\b{kind}\b", text)
    months = r"(January|February|March|April|May|June|July|August|September|October|November|December)"
    span = re.search(months + r"(?:\s+\d{4})?\s*[-–]\s*" + months + r"\s+(\d{4})", text)
    return {
        "title": clean(title.group(0)) if title else None,
        "runs": clean(span.group(0)).replace(" - ", " to ").replace(" – ", " to ") if span else None,
        "version": vdate,
    }


def parse_rows(pdf, pdf_path):
    info = guide_info(pdf)
    rows, warnings = [], []
    table_pages = 0
    section, sub = "Other", None
    for pno, page in enumerate(pdf.pages, start=1):
        words = page.extract_words()
        hdr = {w["text"]: w for w in words if w["top"] < 130}
        if "Product" not in hdr or "Size" not in hdr:
            continue
        table_pages += 1
        size_x = hdr["Size"]["x0"]
        # Section name from the breadcrumb: "Nutrition & Allergen Guide | Beverages | <Section>"
        # Some pages have no breadcrumb text; they continue the previous section.
        crumb = clean(page.crop((0, 0, page.width, 40)).extract_text() or "")
        if "|" in crumb:
            new = re.sub(r"\s*Version:.*$", "", clean(crumb.split("|")[-1]))
            if new != section:
                section, sub = new, None
        allergen_x = min((o["x0"] for o in page.lines if abs(o["x1"] - page.width + 20) < 3 and o["x0"] > page.width * 0.85),
                         default=page.width * 0.93)
        # Row boundaries: separator lines drawn across the product column,
        # plus the edges of green sub-heading bars.
        bars = [r for r in page.rects if r["width"] > page.width * 0.7 and 8 < r["height"] < 30 and 95 < r["top"] < 525]
        bounds = {round(o["top"], 1) for o in page.lines + page.rects
                  if abs(o["x0"] - 20) < 3 and 80 < o["x1"] < 100 and 100 < o["top"] < 530}
        for b in bars:
            bounds |= {round(b["top"], 1), round(b["bottom"], 1)}
        bounds = sorted(bounds) + [525]
        for top, bot in zip(bounds, bounds[1:]):
            if bot - top < 5:
                continue

            def txt(x0, x1, tol=3):
                return clean(page.crop((x0, top, x1, bot)).extract_text(x_tolerance=tol) or "")

            name = txt(20, 90, tol=4)
            if not name:
                continue
            is_bar = any(abs(b["top"] - top) < 2 and abs(b["bottom"] - bot) < 2 for b in bars)
            sizes = txt(size_x - 3, size_x + 28)
            if not is_bar and not sizes and txt(allergen_x, page.width - 20, tol=4):
                raise SystemExit(f"ERROR: p.{pno}: {name!r} has allergens but no size, so it can't be told from a heading. Menu not updated.")
            if is_bar or not sizes:
                sub = txt(20, page.width - 20, tol=4) if is_bar else name
                continue
            rows.append({
                "page": pno, "section": section, "sub": sub, "name": name,
                "ingredients": txt(90, size_x - 3),
                "allergens": txt(allergen_x, page.width - 20, tol=4),
            })
    if table_pages == 0 or len(rows) < MIN_ROWS:
        raise SystemExit(f"ERROR: {pdf_path.name} doesn't look like an allergen guide "
                         f"({table_pages} table pages, {len(rows)} rows). Menu not updated.")
    for r in rows:
        read_gluten(r, warnings, f"p.{r['page']} {r['name']}")
    return info, rows, warnings


def group(rows):
    """Collapse milk versions into one drink each and decide how to order it."""
    drinks = {}
    for r in rows:
        m = MILK_SUFFIX.match(r["name"])
        if m:
            base, milk, std = clean(m.group(1)), milk_label(m.group(2)), bool(m.group(3))
        else:
            base, milk, std = clean(STANDARD.sub("", r["name"])), None, bool(STANDARD.search(r["name"]))
        # "Iced Brown Sugar Oat Shaken Espresso - oat drink" and "Iced Brown Sugar
        # Shaken Espresso - skimmed milk" are the same drink, so ignore "Oat" in the key.
        key = (r["section"], r["sub"] or "", re.sub(r"\s+Oat\b", "", base).lower())
        d = drinks.setdefault(key, {"names": [], "section": r["section"], "sub": r["sub"],
                                    "pages": [], "versions": [], "decided": []})
        d["names"].append(base)
        if r.get("decided") and r["decided"] not in d["decided"]:
            d["decided"].append(r["decided"])
        if r["page"] not in d["pages"]:
            d["pages"].append(r["page"])
        d["versions"].append({"milk": milk, "standard": std, "gluten": r["gluten"]})

    ok, avoid = [], []
    for d in drinks.values():
        name = max(d["names"], key=len)  # prefer the full name, e.g. the one with "Oat"
        vs = d["versions"]
        item = {"name": name, "section": d["section"], "sub": d["sub"], "pages": d["pages"]}
        if d["decided"]:
            item["decided"] = " ".join(d["decided"])
        good = [v for v in vs if not v["gluten"]]
        bad = [v for v in vs if v["gluten"]]
        # gluten in a row that names no milk can't be ordered away with another milk
        if not good or any(not v["milk"] for v in bad):
            # Report what every version shares (e.g. wheat), not the oat milk option.
            common = set.intersection(*(set(v["gluten"]) for v in bad))
            item["gluten"] = sorted(common or {g for v in bad for g in v["gluten"]})
            avoid.append(item)
            continue
        mixed = mixed_milks([v["gluten"] for v in bad])  # only an oat drink is a milk to order away
        if mixed:
            avoid.append({**item, **mixed})
            continue
        milks = [v for v in vs if v["milk"]]
        if not milks:
            item["order"] = "asis"
            ok.append(item)
            continue
        std = next((v for v in milks if v["standard"]), None)
        std_from = "guide" if std else None
        if std is None and re.search(r"\bOat\b", name):
            std = next((v for v in milks if short_milk(v["milk"]) == "oat"), None)
            std_from = "name" if std else None
        item["ok"] = [short_milk(v["milk"]) for v in milks if not v["gluten"]]
        item["not"] = [short_milk(v["milk"]) for v in milks if v["gluten"]]
        if std:
            item["standard"] = short_milk(std["milk"])
            item["standardFrom"] = std_from
        if not item["not"]:
            item["order"] = "any"
        elif std and std["gluten"]:
            item["order"] = "swap"
        else:
            item["order"] = "except"
        ok.append(item)
    return ok, avoid


def is_food_guide(pdf):
    """The food guide sits in the same folder; its cover says Food and never Beverages."""
    cover = pdf.pages[0].extract_text() or ""
    return bool(re.search(r"\bFood\b", cover)) and not re.search(r"Beverage", cover, re.I)


def newest_pdf(folder):
    return newest_by(folder, lambda pdf, p: guide_info(pdf)["version"], keep=lambda pdf: not is_food_guide(pdf))


def build(folder, config):
    """Build one restaurant's menu from the newest guide PDF in its guides/ folder."""
    pdf_path = newest_pdf(Path(folder) / "guides")
    print(f"  building from {pdf_path.name}")
    with pdfplumber.open(pdf_path) as pdf:
        info, rows, warnings = parse_rows(pdf, pdf_path)
        ok, avoid = group(rows)
        table = [i + 1 for i, pg in enumerate(pdf.pages) if "Product" in (pg.extract_text() or "")[:200]]
        intro = [n for n in range(2, (table[0] if table else 3)) if n not in table]
        regions = {}
        for n in table:
            w, h = pdf.pages[n - 1].width, pdf.pages[n - 1].height
            regions[n] = [(0, 40, w * 0.45, 98), (0, h - 60, w, h)]  # allergen-update banner, footer
        guide_notices = notices.collect(pdf, intro, regions=regions)
    return result(pdf_path.name, info, "Excludes anything listing wheat, oats, barley, rye, spelt, kamut, gluten or malt.",
                  ok, avoid, warnings, guide_notices, rows=len(rows))
