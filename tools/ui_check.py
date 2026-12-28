#!/usr/bin/env python3
"""
Open the built app in a real browser at iPhone size, in light and dark, and
fail if anything is wrong. Run after build.py (needs site/data/).

For every restaurant page and the "All restaurants" page it checks:
  * no JavaScript errors or console errors
  * nothing wider than the screen (no sideways scrolling)
  * the list shows items
the same for each city page in cities.json (every place shown and opened), then
every kind of address, the Back button and the four tabs (Home, Places, Map,
Saved) with Settings; how much of a menu the first screen shows; Places' three
sections (Chains, UK cities, Abroad) and their order; each UK city
listing the chains with branches there, a row opening the menu; the order builder (parts
tickable, Avoid items blocked, dropped items named, one card with the chain's
cross-contact warning); each chain's logo; Berlin on a
Sunday evening (open today, near me, saving); the staff card, German card and
offline header; the tags under item names, even status buttons, the Filter sheet, the
cross-contact-first warnings, the first-run welcome, the photo button, the folded Avoid
list and amber used only for items needing a change (contrast in all six looks); accessibility (Larger Text, 44pt taps, contrast, VoiceOver
labels); the first visit; a phone holding what older releases saved; search staying above the keyboard; and on one
restaurant it taps through: opening an item, the Show staff card, the Filter
sheet and saving a favourite.

Each check is one function registered in CHECKS, so one can be run on its own while working on it. What a check
expects comes from the built menus and cities.json where it can (which place is open when, which name repeats),
so routine upkeep of a menu or a city list doesn't break an unrelated check.

Usage:
  pip install -r tools/requirements-dev.txt && python -m playwright install chromium webkit
  python tools/ui_check.py [--shots DIR]   # everything; --shots saves a screenshot of each page
  python tools/ui_check.py --only f13      # one check (its name from --list), without the WebKit pass
"""
import argparse
import base64
import functools
import hashlib
import json
import math
import re
import shutil
import sys
import tempfile
import threading
import time
import unicodedata
from collections import Counter
from datetime import datetime, timedelta
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import changes as py_changes  # noqa: E402

SITE = Path(__file__).resolve().parent.parent / "site"
IPHONE = {"viewport": {"width": 393, "height": 852}, "device_scale_factor": 3, "is_mobile": True, "has_touch": True}
# Berlin row tags by who makes the claim (cities.json "claim"; "place-part" uses the place's own claimLabel)
CLAIM_TAGS = {"place-all": "Says all gluten free", "list-all": "Listed as all gluten free", "separate": "Separate kitchen"}
# visible buttons in the header, lists, tabs and order bar (and place links) smaller than Apple's 44pt minimum
TAPS_JS = """() => {
    const out = [];
    for (const el of document.querySelectorAll('.top button, .top a, main button, main a.pick-opt, main a.pill, main a.pill-btn, #tabs a, #orderBar button, .place-links a, .locs a')) {
        const r = el.getBoundingClientRect();
        if (!r.width || el.closest('[hidden]') || getComputedStyle(el).visibility === 'hidden') continue;
        if (r.height < 43.5 || r.width < 43.5) out.push((el.id || el.className || el.tagName) + ' ' + JSON.stringify(el.textContent.trim().slice(0, 20)) + ' ' + Math.round(r.width) + 'x' + Math.round(r.height));
    }
    return [...new Set(out)].slice(0, 8);
}"""
# lowest text contrast among the matching elements, against the first painted background behind each (opacity
# included), and which element it is
CONTRAST_JS = r"""(sel) => {
    const rgba = (s) => s.match(/[\d.]+/g).map(Number);
    const lum = ([r, g, b]) => [r, g, b].map((v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; })
        .reduce((a, v, i) => a + v * [0.2126, 0.7152, 0.0722][i], 0);
    const bgOf = (el) => { for (let e = el; e; e = e.parentElement) { const c = getComputedStyle(e).backgroundColor, v = rgba(c); if (v.length < 4 || v[3] > 0.99) return v; } return [255, 255, 255]; };
    let worst = 21, who = '';
    for (const el of document.querySelectorAll(sel)) {
        if (!el.offsetParent && el !== document.body) continue;
        const bg = bgOf(el), fg = rgba(getComputedStyle(el).color), a = fg[3] ?? 1;
        const mix = [0, 1, 2].map((i) => fg[i] * a + bg[i] * (1 - a));
        const [hi, lo] = [lum(mix), lum(bg)].sort((x, y) => y - x);
        const ratio = (hi + 0.05) / (lo + 0.05);
        if (ratio < worst) { worst = ratio; who = el.tagName.toLowerCase() + '.' + el.className + ' ' + JSON.stringify(el.textContent.trim().slice(0, 24)); }
    }
    return { worst, who };
}"""
# anything wider than the screen (sideways scrolling); the chip row scrolls sideways on purpose
WIDE_JS = """() => {
    const w = document.documentElement.clientWidth, out = [];
    if (document.documentElement.scrollWidth > w + 1) out.push('page ' + document.documentElement.scrollWidth + 'px wide');
    for (const el of document.querySelectorAll('main *, .top *, #tabs *, #orderBar *')) {
        const r = el.getBoundingClientRect();
        if (r.width && r.right > w + 1 && !el.closest('.chips') && getComputedStyle(el).visibility !== 'hidden')
            out.push(el.tagName.toLowerCase() + '.' + el.className + ' ends at ' + Math.round(r.right) + 'px');
    }
    return out.slice(0, 5);
}"""
# each list row: its name, the small line under it, its tag, whether that tag is green, and whether it has a staff card
ROWS_JS = """() => [...document.querySelectorAll('#list details.row')].map((d) => {
    const nm = d.querySelector('.nm'), tag = d.querySelector('summary .tag');
    return { name: [...nm.childNodes].filter((n) => n.nodeType === 3).map((n) => n.textContent).join('').trim(),
             small: [...nm.querySelectorAll('small')].map((n) => n.textContent).join(' · '), tag: tag.textContent,
             green: tag.classList.contains('t-asis') || tag.classList.contains('t-any'),
             staff: !!d.querySelector('.staff-btn'), detail: d.querySelector('.detail').textContent };
})"""
# where the menu starts on the first screen, how many items show there, and the height of any out-of-date banner
# (plus the gap after it), which is kept in full and so may push the menu down
FIRST_SCREEN_JS = """(sel) => {
    const list = document.querySelector(sel), first = list.firstElementChild;
    const stale = [...document.querySelectorAll('#stale, #cityStale')].find((e) => !e.hidden && e.offsetParent);
    return { top: Math.round(first.getBoundingClientRect().top),
             rows: [...list.querySelectorAll('.row')].filter((r) => r.getBoundingClientRect().top < innerHeight).length,
             stale: stale ? Math.round(stale.getBoundingClientRect().height) + 18 : 0 };
}"""
# sentences in the app's own words that call something gluten free without saying whose claim it is, or that say it has
# "no gluten ingredients". Skipped:
# quotes, translations, other languages, the coeliac card, and item and place names (the restaurants' own words)
WORDING_JS = r"""() => {
    const skip = 'blockquote, cite, [data-quote], .star, .staff-name, .chg-list b, #favAlert b, #cardBody, [lang]:not([lang^="en"]), script, style';
    const block = 'p, li, div, h1, h2, h3, h4, summary, dt, dd, button, label, small, span.po-main > span';
    const whose = /\b(says?|said|call(s|ed)?|names?|listed|lists|labell?ed|claims?|claimed|certified|accredited|own words?|marks?|marked)\b/i;
    const texts = new Map();
    const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    for (let n = walk.nextNode(); n; n = walk.nextNode()) {
        const el = n.parentElement;
        if (!el || el.closest(skip) || el.matches('.nm')) continue;  // a row's own text is the item's or place's name
        const b = el.closest(block) || el;
        texts.set(b, (texts.get(b) || '') + n.textContent);
    }
    const out = [];
    for (const t of texts.values()) {
        for (const s of t.replace(/\s+/g, ' ').trim().split(/(?<=[.!;])\s+/)) {
            const rest = s.replace(/gluten[ -]free (oats|wheat starch)/gi, '');  // kinds of ingredient, not claims
            if (/gluten[ -]free/i.test(rest) && !/\?$/.test(s) && !whose.test(rest)) out.push(s);
            // UK guidance says statements about "non-gluten ingredients" can mislead (CLAUDE.md), so they're never the app's
            if (/\b(no|non|without)[ -]gluten([ -]containing)? ingredients?\b/i.test(s)) out.push(s);
        }
    }
    return out;
}"""


# the rows listed (never an ingredient's or an Avoid row) that don't say the kitchen isn't checked, whole and inside the row.
# A chain that says it's accredited may have had its kitchens checked by others, so there the row says who hasn't
KITCHEN_JS = """([sel, accredited]) => [...document.querySelectorAll(sel)].filter((r) => r.offsetParent && !r.closest('#avoid')).map((r) => {
    const rid = (r.getAttribute('href') || r.querySelector('[data-share-item]').dataset.shareItem).replace('#', '').split('/')[0];
    const k = r.querySelector('.nm > .tag-line > .kitchen'), nm = r.querySelector('.nm').getBoundingClientRect();
    const want = r.querySelector('.t-info') ? null : 'Kitchen not checked' + (accredited.includes(rid) ? ' by us' : '');
    const box = k && k.getBoundingClientRect();
    return (k ? k.textContent : null) === want && (!k || (box.width && box.right <= nm.right + 1 && box.bottom <= nm.bottom + 1)) ? '' : rid + ': ' + r.querySelector('.nm').textContent;
}).filter(Boolean)"""


PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")  # 1x1 photo


# ---------- what the checks share ----------
SHARE_MOCK = "window.__shared = null; Object.defineProperty(navigator, 'share', { value: async (d) => { window.__shared = d; } });"
ALEX = {"latitude": 52.5219, "longitude": 13.4132}  # Alexanderplatz, Berlin
WIDE_FONT = '* { font-family: Verdana, "DejaVu Sans", sans-serif !important; }'  # the test machine's fonts differ from the phone's
norm_ws = lambda s: " ".join(s.split())  # noqa: E731
# a city page has drawn: its places, or, for a city with none that meets the bar, the sentence that says so
CITY_READY = "#cityList .row, #cityList .city-none"


@functools.lru_cache(maxsize=None)
def menu_of(rid):
    """A restaurant's built menu (site/data/r/<id>.json), read once."""
    return json.loads((SITE / "data" / "r" / f"{rid}.json").read_text(encoding="utf-8"))


def visit(browser, url, *, scheme="light", init="", wait="#list .row", shots=None):
    """A fresh phone-sized page at url, with its errors collected: returns (ctx, page, errors). Close the ctx after."""
    ctx = browser.new_context(color_scheme=scheme, **IPHONE)
    if init:
        ctx.add_init_script(init)
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(f"page error: {e}"))
    page.on("console", lambda m: errors.append(f"console {m.type}: {m.text}") if m.type in ("error", "warning") else None)
    page.goto(url)
    if wait:
        page.wait_for_selector(wait, timeout=15000)
    return ctx, page, errors


class Css:
    """A stylesheet added to the page through the CSSOM (the content security policy allows no inline styles)."""

    def __init__(self, page, css):
        self.page = page
        self.id = page.evaluate("(css) => { const s = new CSSStyleSheet(); s.replaceSync(css); document.adoptedStyleSheets = [...document.adoptedStyleSheets, s];"
                                " window.__css = window.__css || []; window.__css.push(s); return window.__css.length - 1; }", css)

    def remove(self):
        self.page.evaluate("(n) => { const s = window.__css[n]; document.adoptedStyleSheets = document.adoptedStyleSheets.filter((x) => x !== s); }", self.id)


add_css = Css


# ---------- the header, the tabs and the pages ----------
# Every check that moves about the app goes through these, so a layout that changes is changed here and not in the checks.
# Each does just the taps it names. A check of the layout itself (what order its parts come in, how tall they are) still
# names the parts itself.
SEARCH_BOX, SETTINGS_BUTTON, BACK_BUTTON = "#q", "#infoBtn", "#backBtn"
HOME_OPEN, PLACES_OPEN, MAP_OPEN, SETTINGS_OPEN = ("#%s:not([hidden])" % v for v in ("homeView", "placesView", "mapPage", "info"))
HEADER_SHOWN = ".top:not(.collapsed)"  # not folded away by scrolling
# a city's filters and shortcuts under its search box, Near me on Home, and a menu's Food and Drinks
CHIPS = {"card": "#chips [data-card]", "open now": "#chips [data-nearopen]", "map": "#chips [data-map]", "all": '#chips [data-kind="all"]',
         "favourites": '#chips [data-kind="fav"]', "section": '#chips [data-kind="section"]', "near me": "#nearBtn", "course": "#course button"}
# a menu's filters are in a sheet
FILTERS = {"all": '#filterChips [data-kind="all"]', "favourites": '#filterChips [data-kind="fav"]', "section": '#filterChips [data-kind="section"]',
           "restaurant": '#filterChips [data-kind="restaurant"]', "status": "#status button"}
CHIP_ON = '[aria-pressed="true"]'  # after a chip's selector: it's the one chosen


def search_box(page):
    return page.locator(SEARCH_BOX)


def search_for(page, text):
    """Type in the search box; "" clears it."""
    search_box(page).fill(text)


def tab(page, name):
    """One of the four tabs: "home", "places", "map" or "saved"."""
    return page.locator(f'#tabs [data-tab="{name}"]')


def open_settings(page):
    """Settings, from any page: the gear on Home."""
    tab(page, "home").click()
    page.locator(SETTINGS_BUTTON).click()
    page.wait_for_selector(SETTINGS_OPEN)


def chip(page, name):
    """A filter or shortcut by its name in CHIPS."""
    return page.locator(CHIPS[name])


def course_chip(page, k):
    """All ("all"), Food ("food") or Drinks ("drink")."""
    return page.locator(CHIPS["course"] + f'[data-value="{k}"]')


def filter_chip(page, name, value=None):
    """A chip in a menu's Filter sheet, by its name in FILTERS and, where there are several, its value."""
    return page.locator(FILTERS[name] + (f'[data-value="{value}"]' if value else "")).first


def status_button(page, k):
    """The Filter sheet's button for one kind of item: "straight", "change" or "gluten" (the Avoid list)."""
    return page.locator(f'#status [data-k="{k}"]')


def open_filters(page):
    page.evaluate("window.scrollTo(0, 0)")  # scrolling down a menu folds its controls away
    page.wait_for_selector(HEADER_SHOWN)
    page.locator("#filterBtn").click()
    page.wait_for_selector("#filters[open]")


def close_sheet(page, sid):
    """The sheet's Done button."""
    page.locator(f"#{sid} .sheet-head .link-btn").click()
    page.wait_for_selector(f"#{sid}", state="hidden")


def set_filter(page, name, value=None):
    """Open the Filter sheet, tap one chip (a status button: "straight", "change" or "gluten") and tap Done."""
    open_filters(page)
    (status_button(page, name) if name in ("straight", "change", "gluten") else filter_chip(page, name, value)).click()
    close_sheet(page, "filters")


def open_order(page):
    """Build an order, from Tips and warnings."""
    page.locator("#openStrip:visible, #openWarnings:visible").first.click()
    page.locator("#warnBody [data-order-open]").click()
    page.wait_for_selector("#order[open]")


def order_bar(page):
    """What the bar of an order being built says, "" when there's none."""
    bar = page.locator("#orderBarCount")
    return bar.inner_text() if bar.is_visible() else ""


def page_title(page):
    """The page's name in the header: a restaurant, a city, or one of the app's own pages."""
    return page.locator("#pickName")


def guide_line(page):
    """The line under the title: the guide's date, and whether the app is offline."""
    return page.locator("#guideLine")


def go_section(page, s):
    """On Places: Chains ("uk"), UK cities ("ukcity") or Abroad ("intl")."""
    page.locator(f'#region [data-region="{s}"]').click()


def section_names(page):
    return [b.strip() for b in page.locator("#region button").all_inner_texts()]


def section_pressed(page):
    return page.evaluate("[...document.querySelectorAll('#region [aria-pressed=\"true\"]')].map((b) => b.dataset.region)")


def open_places(page, section=None):
    """Places, from any page, and one of its sections."""
    tab(page, "places").click()
    page.wait_for_selector(PLACES_OPEN)
    if section:
        go_section(page, section)


def places_row(page, rid):
    """A row of Places: a restaurant, "all", or a city."""
    return page.locator(f'#pickList a[href="#{rid}"]')


def open_restaurant(page, rid):
    """From any page to a restaurant's, or to "all", through Places."""
    open_places(page, "uk")
    places_row(page, rid).click()


# ---------- the app's reading of cities.json, in Python, so what a place's row says can be checked against its data ----------
def km_to(l, at):
    """The app's own distance (site/app.js kmTo): near enough for nearest-first within a city."""
    return math.hypot((l["lat"] - at["lat"]) * 111.2, (l["lon"] - at["lon"]) * 111.2 * math.cos(math.radians(at["lat"])))


def here(geo):
    """Playwright's geolocation as the app's point."""
    return {"lat": geo["latitude"], "lon": geo["longitude"]}


def nearest_places(c, geo):
    """The city's places, nearest first to a Playwright geolocation, as Near me lists them."""
    return sorted(c["places"], key=lambda pl: min(km_to(l, here(geo)) for l in pl["locations"]))


def closes(h):
    """When an "HH:MM–HH:MM" span closes, in minutes; 0 for closed or unknown."""
    found = re.findall(r"(\d{1,2}):(\d{2})", h or "")
    return int(found[-1][0]) * 60 + int(found[-1][1]) if found else 0


def sunday(pl):
    return [(l.get("hours") or [""] * 7)[6] for l in pl["locations"]]


def span(h):
    m = re.match(r"(\d{1,2}):(\d{2})\s*[–-]\s*(\d{1,2}):(\d{2})", h or "")
    return (int(m[1]) * 60 + int(m[2]), int(m[3]) * 60 + int(m[4])) if m else None


def spans(h):
    """Every range in a day's hours ("12:00–14:30, 17:00–21:30" has a break), as site/app.js spans() reads them."""
    return [(int(m[1]) * 60 + int(m[2]), int(m[3]) * 60 + int(m[4])) for m in re.finditer(r"(\d{1,2}):(\d{2})\s*[–-]\s*(\d{1,2}):(\d{2})", h or "")]


def branch_today(l, day, minute):
    """The range that matters at that minute (site/app.js branchToday): open now, else the next today, else the last."""
    hours = l.get("hours")
    if not hours or hours[day] is None:
        return {"unknown": True}
    ss = spans(hours[day])
    if not ss:
        return {"closed": True}
    s = next((x for x in ss if x[0] <= minute < x[1]), None) or next((x for x in ss if x[0] > minute), None) or ss[-1]
    kitchen = span("00:00–" + (l.get("kitchenCloses") or "24:00"))
    return {"open": s[0], "close": min(s[1], kitchen[1]), "kitchen": bool(l.get("kitchenCloses")) and kitchen[1] < s[1], "door": s[1]}


def expected_today(pl, day, minute, geo=None):
    """How a place's row should start at that moment (site/app.js todayLine): "Open now", "Opens at", "Kitchen closed",
    "Closed now", "Closed today", or nothing when its hours aren't known. With geo, only its nearest branch counts.
    A place not confirmed open is never said to be open, only listed as it."""
    sure = pl["status"] == "confirmed"
    ls = [min(pl["locations"], key=lambda l: km_to(l, here(geo)))] if geo else pl["locations"]
    bs = [branch_today(l, day, minute) for l in ls]
    if all(b.get("unknown") for b in bs):
        return ""
    if any("open" in b and b["open"] <= minute < b["close"] for b in bs):
        return "Open now" if sure else "Listed as open now"
    if any("open" in b and b["open"] > minute for b in bs):
        return "Opens at" if sure else "Listed to open at"
    if any("open" in b and b["kitchen"] and minute < b["door"] for b in bs):
        return "Kitchen closed"
    if any("open" in b for b in bs):
        return "Closed now"
    return "" if any(b.get("unknown") for b in bs) else "Closed today"


def place_text(pl):
    """What the app searches for a place (site/app.js placeText): what and where it is, not its street names."""
    says = pl.get("says") or {}
    return " ".join(x for x in [pl["name"], pl.get("type"), pl.get("listed"), pl.get("flag"), pl.get("caution"), says.get("text"), says.get("en"),
                                " ".join(l["area"] for l in pl["locations"])] if x).lower()


class FakeGitHub:
    """Just enough of GitHub's API for Add a menu: the Git Data calls an upload makes, kept in memory.
    fail_blob=n drops the signal on the nth file; lose_answer moves the branch but the answer never arrives;
    status=(code, headers, message) answers every call with that error; read_only is a key the account could write
    with but that was given Contents read-only, so GitHub turns away every write."""

    def __init__(self, fail_blob=None, lose_answer=False, status=None, read_only=False):
        self.refs = {"main": "c0"}
        self.commits = {"c0": {"tree": "t0", "parents": [], "message": ""}}
        self.trees = {"t0": {}}
        self.blobs = {}
        self.fail_blob, self.lose_answer, self.status, self.read_only = fail_blob, lose_answer, status, read_only
        self.blob_calls = 0
        self.other = []  # calls an upload shouldn't make, such as the old one-file-at-a-time /contents PUTs

    def commits_on(self, branch):
        out, sha = [], self.refs.get(branch)
        while sha and sha != "c0":
            out.append(sha)
            sha = (self.commits[sha]["parents"] or [None])[0]
        return out

    def files(self, branch):
        sha = self.refs.get(branch)
        return sorted(self.trees[self.commits[sha]["tree"]]) if sha else []

    def handle(self, route):
        req = route.request

        def reply(code, body=None, headers=None):
            route.fulfill(status=code, content_type="application/json", body=json.dumps(body or {}),
                          headers={"access-control-allow-origin": "*", "access-control-expose-headers": "x-ratelimit-remaining", **(headers or {})})

        def lose():
            lost, self.lose_answer = self.lose_answer, False
            return lost

        if self.status:
            code, headers, msg = self.status
            return reply(code, {"message": msg}, headers)
        path = req.url.split("/repos/T-800IsInevitable/gf-drinks", 1)[-1]
        body = json.loads(req.post_data or "{}") if req.method in ("POST", "PATCH") else {}
        sha_of = lambda s: hashlib.sha1(s.encode()).hexdigest()[:12]
        if req.method == "GET" and path == "":
            return reply(200, {"name": "gf-drinks", "permissions": {"push": True}})  # the account's, whatever the key may do
        if self.read_only and req.method != "GET":
            return reply(403, {"message": "Resource not accessible by personal access token"})
        m = re.fullmatch(r"/git/ref/heads/(\w+)", path)
        if req.method == "GET" and m:
            return reply(200, {"object": {"sha": self.refs[m[1]]}}) if m[1] in self.refs else reply(404, {"message": "Not Found"})
        m = re.fullmatch(r"/git/commits/(\w+)", path)
        if req.method == "GET" and m:
            return reply(200, {"tree": {"sha": self.commits[m[1]]["tree"]}})
        if req.method == "POST" and path == "/git/blobs":
            self.blob_calls += 1
            if self.blob_calls == self.fail_blob:
                return route.abort()
            sha = sha_of(body["content"])
            self.blobs[sha] = body["content"]
            return reply(201, {"sha": sha})
        if req.method == "POST" and path == "/git/trees":
            tree = {**self.trees[body["base_tree"]], **{e["path"]: e["sha"] for e in body["tree"]}}
            sha = sha_of(json.dumps(sorted(tree.items())))  # the same files make the same folder, as in git
            self.trees[sha] = tree
            return reply(201, {"sha": sha})
        if req.method == "POST" and path == "/git/commits":
            sha = sha_of(json.dumps(body) + str(len(self.commits)))
            self.commits[sha] = body
            return reply(201, {"sha": sha})
        if req.method == "POST" and path == "/git/refs":
            name = body["ref"].removeprefix("refs/heads/")
            if name in self.refs:
                return reply(422, {"message": "Reference already exists"})
            self.refs[name] = body["sha"]
            return route.abort() if lose() else reply(201, {"object": {"sha": body["sha"]}})
        m = re.fullmatch(r"/git/refs/heads/(\w+)", path)
        if req.method == "PATCH" and m:
            if self.commits[body["sha"]]["parents"] != [self.refs.get(m[1])]:
                return reply(422, {"message": "Update is not a fast forward"})
            self.refs[m[1]] = body["sha"]
            return route.abort() if lose() else reply(200, {"object": {"sha": body["sha"]}})
        self.other.append(f"{req.method} {path}")
        return reply(404, {"message": "Not Found"})


def upload_checks(browser, base, engine):
    """Add a menu with the owner's key, against FakeGitHub. Each upload is one commit on the uploads branch (never
    main), photos are re-saved as JPEG, a dropped signal leaves nothing behind, retrying after a lost answer makes
    no second copy, a rate limit keeps the key, and an expired key is removed with advice that says so."""
    problems = []
    photo_and_pdf = [{"name": "page.png", "mimeType": "image/png", "buffer": PNG},
                     {"name": "menu.pdf", "mimeType": "application/pdf", "buffer": b"%PDF-1.4"}]

    def session(fake):
        # no service worker: in WebKit, requests from a page it controls get past page.route to the real GitHub
        ctx = browser.new_context(color_scheme="light", service_workers="block", **IPHONE)
        ctx.add_init_script("localStorage.setItem('gf-github-key', 'k')")
        page = ctx.new_page()
        page.route("https://api.github.com/**", fake.handle)
        page.goto(base + "#knoops-uk")
        page.wait_for_selector("#list .row")
        open_settings(page)
        page.locator("#openUpload").click()
        page.wait_for_selector("#upload[open]")
        return ctx, page

    def upload(page, name="Test Cafe", files=photo_and_pdf):
        if not page.locator("#upName").input_value():
            page.locator("#upName").fill(name)
            page.locator("#upArea").fill("Berlin")
            page.set_input_files("#upFiles", files=files)
        page.locator("#upSend").click()
        # not wait_for_function: it needs eval, which the app's CSP blocks. "attached": an expired key hides the button
        page.wait_for_selector("#upSend:not([disabled])", state="attached")
        return page.locator("#upStatus").inner_text()

    # two uploads in a row: the first starts the uploads branch from main, the second builds on it
    fake = FakeGitHub()
    ctx, page = session(fake)
    page.locator("#upName").fill("Test Cafe")  # filled by hand to look at the previews before sending
    page.locator("#upArea").fill("Berlin")
    page.set_input_files("#upFiles", files=photo_and_pdf)
    if page.locator("#upThumbs .thumb").count() != 2:
        problems.append(f"{engine} upload: {page.locator('#upThumbs .thumb').count()} previews for 2 files")
    said = [upload(page), upload(page, "Second Cafe", photo_and_pdf[1:])]
    if not page.locator("#upStatus.done").count() or page.locator("#upThumbs .thumb").count():
        problems.append(f"{engine} upload: after sending, the status should say it's done and the previews should clear")
    folders = sorted({f.split("/")[1] for f in fake.files("uploads")})
    if not all(s.startswith("Uploaded") for s in said):
        problems.append(f"{engine} upload: {said}")
    if len(fake.commits_on("uploads")) != 2 or fake.refs["main"] != "c0" or fake.other:
        problems.append(f"{engine} upload: expected one commit per upload on uploads and main untouched; "
                        f"{len(fake.commits_on('uploads'))} commits, main {fake.refs['main']}, other calls {fake.other}")
    first = [f for f in fake.files("uploads") if "test-cafe" in f]
    if [f.split("/")[-1] for f in first] != ["menu-2.pdf", "page-1.jpg", "upload.json"] or len(folders) != 2:
        problems.append(f"{engine} upload: the folders hold {fake.files('uploads')}")
    jpg = next((fake.blobs[fake.trees[fake.commits[fake.refs['uploads']]['tree']][f]] for f in first if f.endswith(".jpg")), "")
    if not base64.b64decode(jpg or "").startswith(b"\xff\xd8"):
        problems.append(f"{engine} upload: the photo wasn't re-saved as a JPEG (blocked by the content security policy?)")
    ctx.close()

    # the signal drops on the second file: nothing arrives, the message says retrying is safe, and the retry works
    fake = FakeGitHub(fail_blob=2)
    ctx, page = session(fake)
    said = upload(page)
    if "uploads" in fake.refs or "safe" not in said:
        problems.append(f"{engine} dropped signal: branch {fake.refs.get('uploads')}, said {said!r}")
    said = upload(page)
    if not said.startswith("Uploaded") or len(fake.commits_on("uploads")) != 1:
        problems.append(f"{engine} retry after dropped signal: said {said!r}, {len(fake.commits_on('uploads'))} commits")
    ctx.close()

    # the upload arrives but its answer is lost: trying again mustn't make a second copy
    fake = FakeGitHub(lose_answer=True)
    ctx, page = session(fake)
    said = [upload(page), upload(page)]
    if len(fake.commits_on("uploads")) != 1 or not said[1].startswith("Uploaded"):
        problems.append(f"{engine} lost answer: {len(fake.commits_on('uploads'))} commits after retrying, said {said}")
    ctx.close()

    # GitHub's rate limit isn't the key's fault (403 with no requests left): the key stays
    fake = FakeGitHub(status=(403, {"x-ratelimit-remaining": "0"}, "API rate limit exceeded"))
    ctx, page = session(fake)
    said = upload(page)
    if "limiting" not in said or not page.evaluate("localStorage.getItem('gf-github-key')"):
        problems.append(f"{engine} rate limit: said {said!r}, key {'kept' if page.evaluate('localStorage.getItem(`gf-github-key`)') else 'removed'}")
    ctx.close()

    # an expired or deleted key: removed, with advice that says so rather than blaming the signal
    fake = FakeGitHub(status=(401, {}, "Bad credentials"))
    ctx, page = session(fake)
    said = upload(page)
    if "no longer works" not in said or "signal" in said or page.evaluate("localStorage.getItem('gf-github-key')") or page.locator("#keySetup").is_hidden():
        problems.append(f"{engine} expired key: said {said!r}, and the key should be removed with its steps reopened")
    ctx.close()
    # a key without write access: the upload says so (not "expired"); saving such a key is refused at once
    fake = FakeGitHub(read_only=True)
    ctx, page = session(fake)
    said = upload(page)
    if "Read and write" not in said or "expired" in said or page.evaluate("localStorage.getItem('gf-github-key')"):
        problems.append(f"{engine} read-only key: said {said!r}, and the key should be removed")
    for fake, keep in ((FakeGitHub(read_only=True), False), (FakeGitHub(), True)):
        page.route("https://api.github.com/**", fake.handle)
        page.evaluate("localStorage.removeItem('gf-github-key')")
        if not page.evaluate("document.getElementById('ownerKey').open"):
            page.locator("#ownerKey summary").click()
        page.locator("#keyInput").fill("k2")
        page.locator("#keySave").click()
        page.wait_for_timeout(500)
        if bool(page.evaluate("localStorage.getItem('gf-github-key')")) != keep:
            problems.append(f"{engine} saving a {'working' if keep else 'read-only'} key: {'refused' if keep else 'kept'}")
        page.unroute("https://api.github.com/**")
    ctx.close()
    print(f"{engine} uploads: one commit each on uploads, JPEG photos, safe retries, rate limit keeps the key, expired key removed, read-only key turned away")
    return problems


def webkit_checks(env):
    """The iPhone runs WebKit: every page loads without errors (a content security policy violation is one), the sheets
    open and close, every address and Back work, and uploads work, in Playwright's WebKit."""
    base, ids, cid = env.base, env.ids, env.cid
    try:
        browser = env.p.webkit.launch()
    except Exception as e:
        return [f"WebKit isn't installed for Playwright (run: python -m playwright install webkit): {e}"]
    problems = []
    for url in ["#all"] + [f"#{r}" for r in ids] + [f"#{cid}"]:
        ctx = browser.new_context(color_scheme="light", **IPHONE)
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda e, errors=errors: errors.append(f"page error: {e}"))
        page.on("console", lambda m, errors=errors: errors.append(f"console {m.type}: {m.text}") if m.type == "error" else None)
        page.goto(base + url)
        page.wait_for_selector("#cityList .row" if url == f"#{cid}" else "#list .row", timeout=15000)
        page.wait_for_timeout(300)
        if url == f"#{ids[0]}":
            row = page.locator("#list .row").first
            row.locator("summary").click()
            row.locator(".staff-btn").click()
            page.wait_for_selector("#staff[open]")
            page.locator("#staff .link-btn").click()
            open_filters(page)
            page.locator("#filters .link-btn").first.click()
            page.wait_for_timeout(300)
            if page.locator("dialog[open]").count():
                problems.append("WebKit: a Done button didn't close its sheet")
        problems += [f"WebKit {url}: {e}" for e in errors]
        ctx.close()
    print(f"WebKit: {len(ids) + 2} pages loaded, sheets open and close")
    for check in (check_pages_and_back, check_focus_and_large_text):
        problems += [f"WebKit: {x}" for x in check(Env(**dict(env.__dict__, browser=browser)))]
    problems += upload_checks(browser, base, "WebKit")
    browser.close()
    return problems


def stand_in_branches(site):
    """One branch per chain, in a line north of King's Cross: enough for the app to have a list in any check."""
    index = json.loads((site / "data" / "restaurants.json").read_text(encoding="utf-8"))
    ids = [r["id"] for r in index["restaurants"] if r.get("osm")]
    return {"fetched": "2026-10-20", "chains": ids, "b": [[n, round(51.5308 + n * 0.002, 5), -0.1238, "", ""] for n in range(len(ids))]}


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        # a weak signal: every answer but the service worker's own file takes this long
        if self.server.lag["s"] and not self.path.startswith("/sw.js"):
            time.sleep(self.server.lag["s"])
        # the branch list is written by the publish job only (tools/fetch_branches.py), so a pull request's check has
        # none: answer a small stand-in rather than a 404 the app's quiet download would log (never written to disk,
        # where a publish could pick it up). The near-me and map checks serve their own through with_branches().
        if self.path.split("?")[0] == "/data/branches.json" and not (Path(self.directory) / "data" / "branches.json").exists():
            body = json.dumps(stand_in_branches(Path(self.directory))).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        super().do_GET()

    def log_request(self, code="-", size="-"):
        self.server.answered.append((self.path, int(code) if str(code).isdigit() else code))


# Python's server queues 5 waiting connections, and a page opening many files at once overflows that on Windows: the page then fails with
# ERR_CONNECTION_REFUSED at random, and a check that passed fails on the next run.
ThreadingHTTPServer.request_queue_size = 128


def serve(root=SITE, lag=None):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(root)))
    httpd.lag, httpd.answered = lag if lag is not None else {"s": 0}, []
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, f"http://127.0.0.1:{httpd.server_address[1]}/"



def check_every_page(env):
    base, ids, browser, args = env.base, env.ids, env.browser, env.args
    problems = []
    # every restaurant page and All: no errors, nothing wider than the screen, items listed (the colour scheme makes no
    # difference to any of that; the themes are checked by u13)
    for rid in [None] + ids:
        where = rid or "all restaurants"
        ctx, page, errors = visit(browser, base + f"#{rid or 'all'}", wait="#list .row, #list .empty")
        page.wait_for_timeout(300)
        rows = page.locator("#list .row").count()
        wide = page.evaluate(WIDE_JS)
        problems += [f"{where}: {e}" for e in errors]
        problems += [f"{where}: too wide: {w}" for w in wide]
        if not rows:
            problems.append(f"{where}: no items listed")
        if args.shots:
            page.screenshot(path=str(args.shots / f"{rid or 'all'}.png"))
        print(f"{where}: {rows} rows, {len(errors)} errors, {len(wide)} too wide")
        ctx.close()
    return problems


def check_pages_and_back(env):
    base, ids, cid, cities, browser, args = env.base, env.ids, env.cid, env.cities, env.browser, env.args
    problems = []
    # the pages, their addresses and Back (site/app.js, "pages, their addresses, and Back")
    rid = ids[0]
    name_of = {r["id"]: r["name"] for r in env.index["restaurants"]}
    where = "() => [document.body.dataset.page, document.querySelector('#pickName').textContent, location.hash]"
    seen_intro = "localStorage.setItem('gf-intro-seen', JSON.stringify(['menus', %s]));" % ", ".join(json.dumps(c) for c in cities)

    def expect(page, what, kind, title, tag):
        """The page is of this kind, named this, at this address."""
        try:
            page.wait_for_selector(f'body[data-page="{kind}"]', timeout=5000)
        except PlaywrightTimeout:
            pass
        page.wait_for_timeout(150)
        got = page.evaluate(where)
        if got != [kind, title, tag]:
            problems.append(f"pages: {what} gave {got}, wanted {[kind, title, tag]}")

    # 1. every kind of address opens its own page from cold, with one heading, one tab marked and nothing in the console
    pages = [("", "home", "Treat Temple"), ("#places", "places", "Places"), ("#saved", "saved", "Saved"), ("#settings", "settings", "Settings"), ("#map", "map", "Map"),
             ("#all", "menu", "All restaurants"), (f"#{rid}", "menu", name_of[rid]), (f"#{cid}", "city", cities[cid]["name"])]
    tab_of = {"home": "home", "settings": "home", "places": "places", "menu": "places", "city": "places", "map": "map", "saved": "saved"}
    for tag, kind, title in pages:
        ctx, page, errors = visit(browser, base + tag, init=seen_intro, wait=f'body[data-page="{kind}"]')
        expect(page, f"a link to {tag or 'the app'}", kind, title, tag)
        marked = page.evaluate("[...document.querySelectorAll('#tabs a[aria-current]')].map((a) => a.dataset.tab)")
        heads = page.evaluate("[...document.querySelectorAll('h1')].filter((h) => h.offsetParent).length")
        if marked != [tab_of[kind]] or heads != 1:
            problems.append(f"pages: {title} marks the tabs {marked} and has {heads} main headings")
        # 2. the Back button of a page opened from a link goes up to the page it's listed on; a tab has none
        back = page.locator("#backBtn")
        if back.is_visible() != (kind in ("settings", "menu", "city")):
            problems.append(f"pages: the back button is {'shown' if back.is_visible() else 'missing'} on {title}")
        elif back.is_visible():
            back.click()
            expect(page, f"Back from a link to {title}", *(("home", "Treat Temple", "") if kind == "settings" else ("places", "Places", "#places")))
            if kind == "city" and section_pressed(page) != ["uk" if not cities[cid] else ("ukcity" if cities[cid].get("group") == "uk" else "intl")]:
                problems.append(f"pages: Back from {title} shows the section {section_pressed(page)}")
        if errors:
            problems.append(f"pages: {title}: {errors[:2]}")
        ctx.close()

    # 3. Back through a visit finds each page as it was left: the scroll, the open row, the part of the menu, the section
    ctx, page, errors = visit(browser, base, init=seen_intro, wait="#homeView:not([hidden])")
    tab(page, "places").click()
    go_section(page, "intl")
    go_section(page, "uk")
    places_row(page, rid).click()
    expect(page, "a restaurant's row", "menu", name_of[rid], f"#{rid}")
    part = menu_of(rid)["items"][-1]["section"]  # a part of the menu with something to order in it
    set_filter(page, "section", part)
    row = page.locator("#list details.row").last
    row.locator("summary").click()
    page.evaluate("window.scrollTo(0, 300)")
    page.wait_for_timeout(200)
    left = page.evaluate("() => [scrollY, document.querySelectorAll('#list .row').length, document.querySelectorAll('#list .row[open]').length]")
    tab(page, "saved").click()
    expect(page, "the Saved tab", "saved", "Saved", "#saved")
    if page.evaluate("scrollY") != 0:
        problems.append("pages: a new page doesn't start at its top")
    if not page.evaluate("document.activeElement === document.querySelector('#pickName')"):
        problems.append("pages: the focus doesn't go to the new page's name")
    page.go_back()
    expect(page, "Back from Saved", "menu", name_of[rid], f"#{rid}")
    now = page.evaluate("() => [scrollY, document.querySelectorAll('#list .row').length, document.querySelectorAll('#list .row[open]').length]")
    if now != left or not left[0] or left[2] != 1:
        problems.append(f"pages: Back found the menu at {now} (scroll, rows, open rows), left at {left}")
    # 4. Back with a sheet open closes the sheet and stays; so a swipe can't take a card away from under the staff
    page.locator("#openStrip").evaluate("(b) => b.click()")
    page.wait_for_selector("#warnings[open]")
    page.go_back()
    page.wait_for_timeout(400)
    if page.locator("#warnings[open]").count():
        problems.append("pages: Back leaves a sheet open")
    expect(page, "Back with a sheet open", "menu", name_of[rid], f"#{rid}")
    # the page under it never goes away, however many sheets are open: one Back closes one sheet
    ctx2, under, errors2 = visit(browser, base, init=seen_intro, wait=HOME_OPEN)
    open_restaurant(under, rid)
    under.wait_for_selector("#list .row")
    under.locator("#list details.row").nth(1).locator("summary").click()
    under.evaluate("window.scrollTo(0, 120)")
    under.wait_for_timeout(200)
    under.evaluate("window.__drawn = new Set(); new MutationObserver(() => window.__drawn.add(document.body.dataset.page)).observe(document.body, { attributes: true, attributeFilter: ['data-page'] })")
    state = "() => [Math.round(scrollY), document.querySelectorAll('#list .row[open]').length, location.hash]"
    before = under.evaluate(state)
    under.locator("#openStrip").evaluate("(b) => b.click()")
    under.locator("#warnBody [data-order-open]").click()
    under.wait_for_selector("#order[open]")
    under.locator("#orderBody input[data-key]").first.click()
    under.locator("#orderCard").click()
    under.wait_for_selector("#staff[open]")
    for n in range(under.locator("dialog[open]").count() - 1, -1, -1):
        under.go_back()
        under.wait_for_timeout(500)
        if under.locator("dialog[open]").count() != n or under.evaluate(state) != before:
            problems.append(f"pages: Back over a sheet left {under.locator('dialog[open]').count()} sheets open, expected {n}, and the page at {under.evaluate(state)}, was {before}")
    if under.evaluate("[...window.__drawn]") not in ([], ["menu"]):
        problems.append(f"pages: while Back closed the sheets, the app drew {under.evaluate('[...window.__drawn]')}")
    under.go_back()
    expect(under, "Back once the sheets are closed", "places", "Places", "#places")
    problems += [f"pages: {e}" for e in errors2]
    ctx2.close()
    # 5. a reload (as after an update) comes back to the same place
    page.evaluate("window.scrollTo(0, 300)")
    page.reload()
    page.wait_for_selector("#list .row")
    page.wait_for_timeout(400)
    again = page.evaluate("() => [scrollY, document.querySelectorAll('#list .row').length]")
    if again != left[:2]:
        problems.append(f"pages: a reload came back at {again} (scroll, rows), was at {left[:2]}")
    page.go_back()
    expect(page, "Back to Places", "places", "Places", "#places")
    page.go_back()
    expect(page, "Back to Home", "home", "Treat Temple", "")
    if page.locator("#recent .pick-opt").count() != 1:
        problems.append("pages: the restaurant just opened isn't under Recent places")
    page.go_forward()
    expect(page, "Forward", "places", "Places", "#places")
    # 6. a search is kept too, and a tab tapped again starts afresh
    search_for(page, name_of[rid])
    page.wait_for_selector(f'#pickList a[href="#{rid}"]')
    places_row(page, rid).click()
    expect(page, "a search result", "menu", name_of[rid], f"#{rid}")
    page.locator("#backBtn").click()
    expect(page, "the back button", "places", "Places", "#places")
    if search_box(page).input_value() != name_of[rid]:
        problems.append("pages: Back to Places lost its search")
    tab(page, "places").click()
    if search_box(page).input_value():
        problems.append("pages: the Places tab tapped again doesn't start afresh")
    # 7. an address that arrives while the app is open (a notification): its page, over whatever sheet was open
    page.evaluate("document.querySelector('[data-addmenu]').click()")
    page.wait_for_selector("#upload[open]")
    page.evaluate("(id) => { location.hash = '#' + id; }", cid)
    expect(page, "an address from a notification", "city", cities[cid]["name"], f"#{cid}")
    if page.locator("dialog[open]").count():
        problems.append("pages: a sheet stayed open over the page a notification opened")
    page.go_back()
    expect(page, "Back from it", "places", "Places", "#places")
    if errors:
        problems.append(f"pages: errors along the way: {errors[:3]}")
    ctx.close()

    # 8. the first screen of a menu on a later visit (390 x 844): the first dish no lower than 260 px, where it was 444,
    # and for most menus seven whole dishes clear of the tabs, under two rows of controls. A guide past its end date has
    # its warning first, whatever it costs: its height (and the gap after it) is added back when counting whole dishes
    size = dict(IPHONE, viewport={"width": 390, "height": 844})
    whole = []
    for r in ids:
        ctx = browser.new_context(**size)
        ctx.add_init_script(seen_intro)
        page = ctx.new_page()
        page.goto(base + f"#{r}")
        page.wait_for_selector("#list .row")
        page.evaluate("document.fonts.ready")
        page.wait_for_timeout(200)
        m = page.evaluate("""() => { const box = (e) => e.getBoundingClientRect(), tabs = box(document.querySelector('#tabs')).top;
            const rows = [...document.querySelectorAll('#list .row')].map(box), stale = document.querySelector('#stale');
            const spare = stale.hidden ? 0 : box(stale).height + 14;
            return { first: Math.round(rows[0].top), whole: rows.filter((b) => b.bottom <= tabs + spare).length, stale: !stale.hidden,
                     controls: [...document.querySelectorAll('.top .search, .top .tools, .top .chips')].filter((e) => e.offsetParent).length }; }""")
        whole.append(m["whole"])
        if (m["first"] > 260 and not m["stale"]) or m["controls"] > 2 or m["whole"] < 5:
            problems.append(f"first screen: {name_of[r]}: first dish at {m['first']} px, {m['whole']} whole dishes, {m['controls']} rows of controls")
        ctx.close()
    if sorted(whole)[len(whole) // 2] < 7:
        problems.append(f"first screen: whole dishes on each menu's first screen: {whole}; most should show 7")

    # 9. a wide window: the tabs go down the side, and no page runs under them
    for width, side in ((768, False), (1024, True), (1440, True)):
        ctx = browser.new_context(viewport={"width": width, "height": 900})
        ctx.add_init_script(seen_intro)
        page = ctx.new_page()
        for tag, kind, title in pages:
            page.goto(base + tag)
            page.wait_for_selector(f'body[data-page="{kind}"]')
            page.wait_for_timeout(250)
            b = page.evaluate("""() => { const box = (s) => document.querySelector(s).getBoundingClientRect(), t = box('#tabs');
                return { tabs: [t.left, t.right, t.top, t.bottom], main: box('main').left, head: box('.titlebar').left, wide: document.documentElement.scrollWidth - innerWidth }; }""")
            beside = b["tabs"][1] < width / 2 and b["tabs"][2] == 0
            if beside != side or b["wide"] > 0 or (side and (b["main"] < b["tabs"][1] or b["head"] < b["tabs"][1])):
                problems.append(f"pages: {title} at {width} px: {b}")
        if args.shots:
            page.screenshot(path=str(args.shots / f"wide-{width}.png"))
        ctx.close()
    print(f"pages: {len(pages)} kinds of address open their page; Back finds each page as it was left and closes a sheet first; "
          f"whole dishes on a menu's first screen: {whole}; tabs at the side from 1000 px")
    return problems


def want_sections(cities):
    """The header's sections (site/app.js SECTIONS): UK franchises always, then each city group that has a city."""
    groups = {c.get("group") for c in cities.values()}
    return ["Chains"] + ["UK cities"] * ("uk" in groups) + ["Abroad"] * (any(g != "uk" for g in groups))


def served_branches():
    """The branch list the test server answers: the site's own when the publish wrote one, else the stand-in."""
    f = SITE / "data" / "branches.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else stand_in_branches(SITE)


def check_uk_cities(env):
    """A UK city lists, under its places, the app's chains with branches inside its bounds (the branch list), one row
    per chain with its count; a row opens that chain's menu under UK franchises. A UK city has no coeliac card chip."""
    base, cities, browser, index = env.base, env.cities, env.browser, env.index
    problems = []
    names = {r["id"]: r["name"] for r in index["restaurants"]}
    branches = served_branches()
    done = 0
    for cid, c in cities.items():
        if c.get("group") != "uk":
            continue
        (s, n), (w, e) = c["bounds"]["lat"], c["bounds"]["lon"]
        want = {}
        for x in branches["b"]:
            rid = branches["chains"][x[0]]
            if rid in names and s < x[1] < n and w < x[2] < e:
                want[rid] = want.get(rid, 0) + 1
        ctx, page, errors = visit(browser, base + f"#{cid}", wait=CITY_READY)
        if want:
            page.wait_for_selector(".chains-here [data-chain]")
        else:
            page.wait_for_timeout(500)
        got = page.evaluate("[...document.querySelectorAll('.chains-here [data-chain]')].map((b) => [b.dataset.chain, b.querySelector('.po-main span').textContent])")
        if sorted(g[0] for g in got) != sorted(want):
            problems.append(f"{cid}: chains listed {sorted(g[0] for g in got)}, expected {sorted(want)}")
        for rid, text in got:
            if rid in want and not text.startswith(f"{want[rid]} branch"):
                problems.append(f"{cid}: {rid} reads {text!r}, expected {want[rid]} branches")
        if chip(page, "card").count():
            problems.append(f"{cid}: a UK city shows a coeliac card chip")
        problems += [f"{cid}: {x}" for x in errors]
        if got:  # a chain's row opens its menu, and Back comes back to the city
            place = None
            if page.locator("#cityList details.row").count():
                page.locator("#cityList details.row").last.locator("summary").click()
                place = page.locator("#cityList details.row").last.get_attribute("data-place")
            page.locator(f'.chains-here [data-chain="{got[0][0]}"]').click()
            page.wait_for_selector("#list .row")
            at = page.evaluate("location.hash"), page_title(page).inner_text()
            if at != ("#" + got[0][0], names[got[0][0]]):
                problems.append(f"{cid}: the {got[0][0]} row went to {at}")
            page.locator(BACK_BUTTON).click()
            page.wait_for_selector(CITY_READY)
            if page_title(page).inner_text() != c["name"]:
                problems.append(f"{cid}: Back from a chain's menu went to {page_title(page).inner_text()!r}")
            still = page.locator("#cityList details.row[open]").evaluate_all("(ds) => ds.map((d) => d.dataset.place)")
            if place and still != [place]:
                problems.append(f"{cid}: Back from a chain's menu finds {still} open, {place!r} was being read")
        done += 1
        ctx.close()
    print(f"uk cities: {done} cities, each listing its chains with their counts, a row opening the chain's menu")
    return problems


def check_the_berlin_page_in_light(env):
    base, cid, cities, index, browser, args = env.base, env.cid, env.cities, env.index, env.browser, env.args
    problems = []
    # each city page, in light and dark, then switching to it and back
    for scheme in ("light", "dark"):
        for cid, c in cities.items():
            where = f"{cid} ({scheme})"
            ctx, page, errors = visit(browser, base + f"#{cid}", scheme=scheme, wait=CITY_READY)
            for d in page.locator("#cityList details").all():  # open every place so its details are checked too
                d.evaluate("el => el.open = true")
            page.wait_for_timeout(200)
            rows = page.locator("#cityList .row").count()
            for i, pl in enumerate(c["places"]):  # each row says who claims what, and shows its warning without opening
                summary = page.locator("#cityList .row summary").nth(i)
                text = summary.inner_text()
                tag = summary.locator(".tag")
                want = pl.get("claimLabel") or CLAIM_TAGS[pl["claim"]]
                if want not in tag.inner_text():
                    problems.append(f"{where}: {pl['name']} tag is {tag.inner_text()!r}, expected {want!r}")
                green = "t-asis" in tag.get_attribute("class")
                if green != (pl["claim"] == "place-all" and not pl.get("caution")):
                    problems.append(f"{where}: {pl['name']} tag is {'green' if green else 'not green'}")
                if pl.get("caution") and pl["flag"] not in text:
                    problems.append(f"{where}: {pl['name']} row doesn't show {pl['flag']!r}")
                if pl["status"] != "confirmed" and "Opening not confirmed" not in text:
                    problems.append(f"{where}: {pl['name']} row doesn't say its opening isn't confirmed")
            wide = page.evaluate(WIDE_JS)
            problems += [f"{where}: {e}" for e in errors]
            problems += [f"{where}: too wide: {w}" for w in wide]
            if rows != len(c["places"]):
                problems.append(f"{where}: {rows} places shown, expected {len(c['places'])}")
            if not page.locator("#ukView").is_hidden():
                problems.append(f"{where}: the UK menus are showing too")
            if args.shots:
                page.screenshot(path=str(args.shots / f"{cid}-{scheme}.png"), full_page=True)
            print(f"{where}: {rows} places, {len(errors)} errors, {len(wide)} too wide")
            ctx.close()
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    page = ctx.new_page()
    page.goto(base + "#places")
    page.wait_for_selector("#region button")
    intl = [c for c, city in cities.items() if city.get("group") != "uk"]
    ukc = [c for c, city in cities.items() if city.get("group") == "uk"]
    # the sections sit on one row under the title and the search box, in this order
    labels = section_names(page)
    if labels != want_sections(cities):
        problems.append(f"the sections read {labels}")
    order = page.evaluate("[...document.querySelector('.top').children].filter((el) => el.offsetParent).map((el) => el.id || el.className)")
    if order != ["titlebar", "searchBox", "tools"]:
        problems.append(f"the header's rows are {order}, expected the title, then the search box, then the sections")
    # each section lists its own: the restaurants, the UK cities, the cities abroad with their country
    listed = lambda: page.evaluate("[...document.querySelectorAll('#pickList a.pick-opt')].map((a) => a.hash.slice(1))")  # noqa: E731
    page.wait_for_selector(f'#pickList a[href="#{env.ids[0]}"]')
    if sorted(listed()) != sorted(["all"] + env.ids):
        problems.append(f"Chains lists {listed()}")
    for section, ids in (("intl", intl), ("ukcity", ukc)):
        if not ids:
            continue
        go_section(page, section)
        if listed() != ids:
            problems.append(f"the {section} section lists {listed()}, expected {ids}")
        for c in ids:
            row = places_row(page, c).inner_text()
            if cities[c]["name"] not in row or (section == "intl" and cities[c]["country"] not in row):
                problems.append(f"the {section} section's row for {c} reads {row!r}")
        if section_pressed(page) != [section]:
            problems.append(f"after tapping {section} the pressed section is {section_pressed(page)}")
    # a city's page: its search, its card, a reload, and Back to the section it's listed under
    cid = intl[0]
    go_section(page, "intl")
    places_row(page, cid).click()
    page.wait_for_selector("#cityList .row")
    if page_title(page).inner_text().strip() != cities[cid]["name"]:
        problems.append(f"{cid}'s row went to {page_title(page).inner_text()!r}")
    search_for(page, cities[cid]["places"][0]["name"])
    if page.locator("#cityList .row").count() < 1:
        problems.append(f"{cid}: searching for the first place found nothing")
    if page.locator(".city-intro").is_visible():
        problems.append(f"{cid}: the introduction still shows while searching")
    search_for(page, "")
    chip(page, "card").click()  # the coeliac card is a chip, so it's on the first screen
    page.wait_for_selector("#gfcard[open]")
    close_sheet(page, "gfcard")
    page.reload()
    page.wait_for_selector("#cityList .row")
    page.locator(BACK_BUTTON).click()
    page.wait_for_selector(PLACES_OPEN)
    if not page.locator("#cityView").is_hidden() or section_pressed(page) != ["intl"]:
        problems.append(f"Back from {cid} left it showing, or went to the section {section_pressed(page)}")
    print(f"places: {labels}, each listing its own; {cid}: search, card, reload, Back to its section")
    ctx.close()
    return problems


def check_berlin_on_a_sunday_evening(env):
    base, cid, cities, browser = env.base, env.cid, env.cities, env.browser
    problems = []
    # the first city on a Sunday evening at a fixed spot (Alexanderplatz): open today, nearest first, saving a place
    alex = ALEX
    ctx = browser.new_context(color_scheme="light", geolocation=alex, permissions=["geolocation"], **IPHONE)
    page = ctx.new_page()
    page.clock.set_fixed_time("2026-11-01T19:00:00+01:00")  # Sunday 1 November, 19:00 in Berlin
    page.goto(base + f"#{cid}")
    page.wait_for_selector("#cityList .row")
    shown = lambda: [n.split("\n")[0].strip().lstrip("★").strip() for n in page.locator("#cityList .row .nm").all_inner_texts()]
    # at 19:00 on Sunday, "still open today" means open now or opening later, not already shut for the day
    for pl in cities[cid]["places"]:
        row = page.locator("#cityList .row", has=page.locator(".nm", has_text=pl["name"])).first.inner_text()
        hrs = [h for h in sunday(pl) if h]
        says = "Open now" if pl["status"] == "confirmed" else "Listed as open now"
        if hrs and max(closes(h) for h in hrs) > 19 * 60 and says not in row:
            problems.append(f"{cid} Sunday 19:00: {pl['name']} ({hrs}) doesn't say {says}")
        if hrs and max(closes(h) for h in hrs) <= 19 * 60 and "Closed now" not in row:
            problems.append(f"{cid} Sunday 19:00: {pl['name']} ({hrs}) doesn't say Closed now")
    # Open near me: what's still open today, nearest first, in one chip
    chip(page, "open now").click()
    page.wait_for_selector(CHIPS["open now"] + CHIP_ON)
    want = sorted(pl["name"] for pl in cities[cid]["places"] if pl["status"] == "confirmed" and any(closes(h) > 19 * 60 for h in sunday(pl)))
    if sorted(shown()) != want:
        problems.append(f"{cid} still open today (Sunday 19:00): shows {sorted(shown())}, expected {want}")
    nearest = [pl for pl in nearest_places(cities[cid], alex) if pl["name"] in want]
    if shown()[:3] != [pl["name"] for pl in nearest[:3]]:
        problems.append(f"{cid} open near me: starts {shown()[:3]}, expected {[pl['name'] for pl in nearest[:3]]}")
    chip(page, "open now").click()
    # the row: the language card first, then All, Open near me, Favourites; no separate Near me or Still open today
    order = page.evaluate("[...document.querySelectorAll('#chips button')].map((b) => b.dataset.card !== undefined ? 'card' : b.dataset.nearopen !== undefined ? 'nearopen' : b.dataset.map !== undefined ? 'map' : b.dataset.kind || '?')")
    if order[:4] != ["card", "all", "nearopen", "fav"] or order[-1] != "map" or "open" in order or page.locator("#chips [data-near]").count():
        problems.append(f"{cid}: the chips run {order}, expected the card, All, Open near me, Favourites, then sections, Map last")
    # a street name isn't a day: searching a weekday finds only places whose own words hold it, never one by its address
    for day in ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag", "maandag", "zondag"):
        search_for(page, day)
        allowed = {pl["name"] for pl in cities[cid]["places"] if day.lower() in place_text(pl)}
        if set(shown()) - allowed:
            problems.append(f"{cid}: searching {day!r} finds {sorted(set(shown()) - allowed)}, which don't say it (a street name?)")
    search_for(page, "")
    first = page.locator("#cityList .row").first
    first.locator("summary").click()
    first.locator(".fav-btn").click()
    page.reload()
    page.wait_for_selector("#cityList .row")
    page.evaluate("window.scrollTo(0, 0)")  # the reload keeps the scroll position, with the header folded away
    page.wait_for_selector(HEADER_SHOWN)
    chip(page, "favourites").click()
    if page.locator("#cityList .row").count() != 1:
        problems.append(f"{cid}: after saving one place and reloading, Saved shows {page.locator('#cityList .row').count()}")
    print(f"{cid}: open on Sunday {len(want)}, nearest to Alexanderplatz {shown()[:1] and nearest[0]['name']}, saving works")
    ctx.close()
    return problems


def check_final_review(env):
    base, ids, cid, cities, browser = env.base, env.ids, env.cid, env.cities, env.browser
    problems = []
    # final review: allowed-milk search, the app's own doubts, which dish a staff card means, and every place's open
    # line at fixed moments. The items and places come from the data, so upkeep of a menu or a city doesn't break this.
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    page = ctx.new_page()
    # a milk that's allowed can be searched for ("soya latte" finds the lattes fine with soya)
    milky = next((rid for rid in ids if any("soya" in (i.get("ok") or []) for i in menu_of(rid)["items"])), None)
    if milky:
        item = next(i for i in menu_of(milky)["items"] if "soya" in (i.get("ok") or []))
        page.goto(base + f"#{milky}")
        page.wait_for_selector("#list .row")
        for q in (f"soya {item['name'].split()[0]}", f"soya milk {item['name'].split()[0]}"):
            search_for(page, q)
            if not page.locator("#list .row").count():
                problems.append(f"{milky}: searching {q!r} finds nothing, though {item['name']!r} is fine with soya")
    # the app's own doubt about an item (a hand-kept menu's "doubt" row) puts it on the Avoid list as Check in store
    doubted = next(((rid, a) for rid in ids for a in menu_of(rid)["avoid"] if a.get("tag") == "Check in store"), None)
    if doubted:
        rid, a = doubted
        page.goto(base + f"#{rid}")
        page.wait_for_selector("#list .row")
        search_for(page, a["name"])
        if page.locator("#list .row").count():
            problems.append(f"{rid}: {a['name']!r} is still listed despite the app's caution")
        if "Check in store" not in page.locator("#avoid").inner_text():
            problems.append(f"{rid}: {a['name']!r} isn't on the Avoid list marked 'Check in store'")
        search_for(page, "")
    # a name used by several dishes (Pho's "Chicken"): the staff card says which one
    shared = next(((rid, n) for rid in ids for n, c in __import__("collections").Counter(i["name"] for i in menu_of(rid)["items"] if not i.get("role")).items() if c > 1), None)
    if shared:
        rid, name = shared
        page.goto(base + f"#{rid}")
        page.wait_for_selector("#list .row")
        search_for(page, name.lower())
        row = page.locator("#list .row").nth([r["name"] for r in page.evaluate(ROWS_JS)].index(name))
        row.locator("summary").click()
        row.locator(".staff-btn").click()
        page.wait_for_selector("#staff[open]")
        sec = page.locator("#staff .staff-sec").inner_text().strip() if page.locator("#staff .staff-sec").count() else ""
        if not sec or sec == name:
            problems.append(f"{rid}: the staff card for {name!r} doesn't say which dish ({sec!r})")
        page.locator("#staff .link-btn").click()
    page.goto(base + "#all")
    page.wait_for_selector("#list .row")
    if page.locator("#cardLaunch").is_visible():
        problems.append("UK all restaurants: shows a coeliac card button")
    ctx.close()

    # every place's open line, at fixed moments, against the app's own reading of its hours (expected_today): with Near me
    # on (only the nearest branch counts), on a Monday, a Tuesday, after coming back to the app later, and late on a Sunday
    geo = {"latitude": 52.50936, "longitude": 13.29682}
    c = cities[cid]
    ctx = browser.new_context(color_scheme="light", geolocation=geo, permissions=["geolocation"], **IPHONE)
    page = ctx.new_page()
    lines_now = lambda: {r["name"]: r["today"] for r in page.evaluate(  # noqa: E731
        "[...document.querySelectorAll('#cityList .row')].map((r) => ({ name: r.dataset.place, today: (r.querySelector('.today') || {}).textContent || '' }))")}

    def expect(label, day, minute, at=None, shown_only=False):
        got = lines_now()
        for pl in c["places"]:
            if shown_only and pl["name"] not in got:  # Open near me shows only what's still open
                continue
            want = expected_today(pl, day, minute, at)
            if not got.get(pl["name"], "").startswith(want):
                problems.append(f"{cid} {label}: {pl['name']} says {got.get(pl['name'])!r}, expected {want!r} from its hours")
    page.clock.set_fixed_time("2026-11-03T15:00:00+01:00")  # Tuesday 15:00
    page.goto(base + f"#{cid}")
    page.wait_for_selector("#cityList .row")
    chip(page, "open now").click()
    page.wait_for_timeout(500)
    expect("Tuesday 15:00 with Open near me", 1, 15 * 60, geo, shown_only=True)
    page.evaluate("window.scrollTo(0, 0)")
    top = page.locator("#cityList .row").first.bounding_box()["y"] if page.locator("#cityList .row").count() else 0
    if top > 450:
        problems.append(f"{cid}: after choosing a filter the first result is at y={top:.0f}, below the fold")
    chip(page, "open now").click()
    page.clock.set_fixed_time("2026-11-02T13:00:00+01:00")
    page.reload()
    page.wait_for_selector("#cityList .row")
    expect("Monday 13:00", 0, 13 * 60)
    page.clock.set_fixed_time("2026-11-03T13:00:00+01:00")
    page.reload()
    page.wait_for_selector("#cityList .row")
    expect("Tuesday 13:00", 1, 13 * 60)
    page.clock.set_fixed_time("2026-11-03T16:00:00+01:00")  # back in the app three hours later: the lines move on
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    page.wait_for_timeout(800)
    expect("after coming back at 16:00", 1, 16 * 60)
    page.clock.set_fixed_time("2026-11-01T21:30:00+01:00")  # a kitchen that closes before the door
    page.reload()
    page.wait_for_selector("#cityList .row")
    expect("Sunday 21:30", 6, 21 * 60 + 30)
    print(f"final review checks: milk search, the app's doubts, which dish a card means; every {cid} place's open line at five moments matches its hours")
    ctx.close()
    return problems


def check_add_a_menu_without_a(env):
    base, browser = env.base, env.browser
    problems = []
    # Add a menu without a key: a way for anyone to send photos, and a real link for the owner's key
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    page = ctx.new_page()
    page.goto(base + "#starbucks-uk")
    page.wait_for_selector("#list .row")
    tips = page.locator("#tips > div")
    if tips.count() != tips.locator("b").count():
        problems.append(f"starbucks-uk: {tips.count() - tips.locator('b').count()} tips have no bold lead-in")
    # an out-of-date guide whose owner has looked for a newer one (latestGuide in restaurant.json): the banner says so
    today = time.strftime("%Y-%m-%d")
    noted = next((r["id"] for r in env.index["restaurants"] if menu_of(r["id"]).get("latestGuide") and (r.get("guide") or {}).get("validUntil", "9") < today), None)
    if noted:
        page.goto(base + f"#{noted}")
        page.wait_for_selector("#list .row")
        if menu_of(noted)["latestGuide"]["note"] not in page.locator("#stale").inner_text():
            problems.append(f"{noted}: the out-of-date banner doesn't say whether a newer guide exists")
    else:
        page.goto(base + f"#{env.ids[0]}")
        page.wait_for_selector("#list .row")
    open_settings(page)
    page.locator("#openUpload").click()
    page.wait_for_selector("#upload[open]")
    if not page.locator("#shareSend").is_visible():
        problems.append("Add a menu: no way to send a menu without the owner's key")
    page.locator("#shareSend").click()
    if "Pick" not in page.locator("#shareStatus").inner_text():
        problems.append("Add a menu: sending with no files gives no guidance")
    if not page.locator('#upload a[href="https://github.com/settings/personal-access-tokens/new"]').count():
        problems.append("Add a menu: the GitHub key address isn't a link")
    print("add a menu: send without a key, key link; tips bold; Knoops banner")
    ctx.close()
    return problems


def check_staff_card_wording_the_german(env):
    base, browser = env.base, env.browser
    problems = []
    # staff card wording, the German card, and saying when it's offline
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    page = ctx.new_page()
    page.goto(base + "#starbucks-uk")
    page.wait_for_selector("#list .row")
    sb = menu_of("starbucks-uk")
    for order, must in (("except", "Any other milk is fine"), ("swap", "instead of")):
        item = next(i for i in sb["items"] if i["order"] == order)
        search_for(page, item["name"])
        row = page.locator("#list .row", has=page.locator(".nm", has_text=item["name"])).first
        row.locator("summary").click()
        row.locator(".staff-btn").click()
        page.wait_for_selector("#staff[open]")
        said = page.locator("#staff .staff-order").inner_text()
        if must not in said or said.count(",") > 1:
            problems.append(f"staff card for {item['name']} ({order}): {said!r}")
        page.locator("#staff .link-btn").click()
    search_for(page, "")
    de = json.loads((SITE / "phrases.json").read_text(encoding="utf-8"))["de"]
    if not any("Fritteuse" in c["text"] for c in de["card"]):
        problems.append("German card has no line about a shared fryer")
    page.evaluate("navigator.serviceWorker.ready")
    page.reload()  # now controlled by the service worker, which keeps the saved copy
    page.wait_for_selector("#list .row")
    page.wait_for_timeout(500)
    ctx.set_offline(True)
    page.reload()
    page.wait_for_selector("#list .row")
    page.wait_for_timeout(5000)  # the service worker waits up to 4s for the network before using the saved copy
    if "offline" not in guide_line(page).inner_text().lower():
        problems.append(f"offline: the header doesn't say so ({guide_line(page).inner_text()!r})")
    print(f"staff card and offline: header {guide_line(page).inner_text()!r}")
    ctx.close()
    return problems


def check_accessibility(env):
    base, cid, browser = env.base, env.cid, env.browser
    problems = []
    # accessibility: Larger Text, contrast, tap targets, VoiceOver labels
    for url, rows in (("#starbucks-uk", "#list .row"), (f"#{cid}", "#cityList .row")):
        ctx = browser.new_context(color_scheme="light", **IPHONE)
        page = ctx.new_page()
        page.goto(base + url)
        page.wait_for_selector(rows)
        page.locator(rows).first.locator("summary").click()
        small = page.evaluate(TAPS_JS)
        problems += [f"{url}: tap target too small: {s}" for s in small]
        if url == "#starbucks-uk":
            open_filters(page)
            status_button(page, "straight").click()  # the other two buttons are now unselected
            ratio = page.evaluate(CONTRAST_JS, '#status button[aria-pressed="false"]')["worst"]
            if ratio < 4.5:
                problems.append(f"{url}: unselected status buttons have contrast {ratio:.2f}:1, under 4.5:1")
            low = page.evaluate("[...document.querySelectorAll('#filters button')].filter((b) => b.getBoundingClientRect().height < 43.5).map((b) => b.textContent.trim())")
            if low:
                problems.append(f"{url}: these buttons in the Filter sheet are under 44pt: {low[:5]}")
            status_button(page, "straight").click()
            close_sheet(page, "filters")
            if page.locator(".milk.no").count() and "not" not in page.locator(".milk.no").first.text_content():
                problems.append(f"{url}: a crossed-out milk isn't read as 'not' by VoiceOver")
        before = page.evaluate(f"parseFloat(getComputedStyle(document.querySelector('{rows} .nm')).fontSize)")
        add_css(page, "html { font-size: 22px !important; }")  # iPhone Larger Text
        page.wait_for_timeout(300)
        after = page.evaluate(f"parseFloat(getComputedStyle(document.querySelector('{rows} .nm')).fontSize)")
        if after <= before:
            problems.append(f"{url}: text doesn't grow with Larger Text ({before}px -> {after}px)")
        problems += [f"{url} with Larger Text: too wide: {w}" for w in page.evaluate(WIDE_JS)]
        print(f"accessibility {url}: {len(small)} small tap targets, text {before}px -> {after}px with Larger Text")
        ctx.close()
    problems += accessibility_audit(env)
    return problems


# the edge of each text field (and the search field's inset edge) against what's behind it: lowest ratio and whose
FIELD_EDGE_JS = r"""() => {
    const rgba = (s) => s.match(/[\d.]+/g).map(Number);
    const lum = ([r, g, b]) => [r, g, b].map((v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; })
        .reduce((a, v, i) => a + v * [0.2126, 0.7152, 0.0722][i], 0);
    const bgOf = (el) => { for (let e = el; e; e = e.parentElement) { const v = rgba(getComputedStyle(e).backgroundColor); if (v.length < 4 || v[3] > 0.99) return v; } return [255, 255, 255]; };
    const ratio = (a, b) => { const [hi, lo] = [lum(a), lum(b)].sort((x, y) => y - x); return (hi + 0.05) / (lo + 0.05); };
    let worst = 21, who = '', n = 0;
    const scope = document.querySelector('dialog[open]') || document;
    for (const el of scope.querySelectorAll('textarea, input:not([type=file]):not([type=checkbox]):not([type=search]), .search')) {
        if (!el.getBoundingClientRect().width || el.closest('[hidden], details:not([open])')) continue;
        const cs = getComputedStyle(el), search = el.classList.contains('search');
        const edge = rgba(search ? (cs.boxShadow.match(/rgba?\([^)]+\)/) || ['rgb(0,0,0,0)'])[0] : cs.borderTopColor);
        if (!search && parseFloat(cs.borderTopWidth) < 1) { worst = 1; who = el.id || el.tagName; continue; }
        const r = Math.min(ratio(edge, bgOf(el.parentElement)), search ? ratio(edge, rgba(cs.backgroundColor)) : 21);
        n++;
        if (r < worst) { worst = r; who = el.id || el.className || el.tagName.toLowerCase(); }
    }
    return { worst, who, n };
}"""
# where the focused element sits against the floating header
FOCUS_JS = """() => { const a = document.activeElement, r = a.getBoundingClientRect(), h = document.querySelector('.top').getBoundingClientRect();
    return { name: (a.textContent || '').trim().slice(0, 20), top: r.top, under: r.top < h.bottom - 1 }; }"""


def accessibility_audit(env):
    """One assertion for each fix from the WCAG 2.2 AA audit (focus, fields, names, status messages, headings, very
    large text). Nothing here names a place, an item or a season."""
    base, ids, cid, browser = env.base, env.ids, env.cid, env.browser
    problems = []
    # the restaurant with the longest list, whichever that is: the focus check walks back up a long list
    rid = max(ids, key=lambda i: len(menu_of(i)["items"]))

    def themed(theme=None):
        ctx = browser.new_context(color_scheme="light", **IPHONE)
        if theme:
            ctx.add_init_script(f"try {{ localStorage.setItem('gf-theme', '{theme}'); }} catch (e) {{}}")
        page = ctx.new_page()
        page.goto(base + f"#{rid}")
        page.wait_for_selector("#list .row")
        return ctx, page

    # 2.4.11: going back up the list with the keyboard, no row is left under the floating header (normal and Larger Text)
    for px in (16, 22):
        ctx, page = themed()
        if px != 16:
            add_css(page, f"html {{ font-size: {px}px !important; }}")
            page.wait_for_timeout(300)
        page.locator("#list .row summary").nth(min(30, page.locator("#list .row summary").count() - 1)).focus()
        page.wait_for_timeout(900)
        under = []
        for _ in range(8):
            page.keyboard.press("Shift+Tab")
            page.wait_for_timeout(450)
            at = page.evaluate(FOCUS_JS)
            if at["under"]:
                under.append(at["name"])
        if under:
            problems.append(f"focus at {px}px text: going up the list, {len(under)} of 8 rows sit under the header ({under[0]!r})")
        ctx.close()

    # 2.4.7 and 1.4.11: the search field shows the keyboard's focus; every field has an edge at 3:1, in every theme
    edges = {}
    for theme in ("light", "dark", "pink-light", "pink-dark", "noir"):
        ctx, page = themed(theme)
        search_box(page).focus()
        ring = page.evaluate("(() => { const c = getComputedStyle(document.querySelector('.search')); return c.outlineStyle !== 'none' && parseFloat(c.outlineWidth) >= 2; })()")
        if not ring:
            problems.append(f"{theme}: the search field shows no outline when it has the keyboard's focus")
        page.locator("#list .row summary").first.click()
        worst = [page.evaluate(FIELD_EDGE_JS)]
        page.evaluate("document.getElementById('upload').showModal()")
        worst.append(page.evaluate(FIELD_EDGE_JS))
        low = min(worst, key=lambda w: w["worst"])
        edges[theme] = round(low["worst"], 2)
        if low["worst"] < 3 or sum(w["n"] for w in worst) < 5:
            problems.append(f"{theme}: a text field's edge ({low['who']}) has contrast {low['worst']:.2f}:1, under 3:1 ({sum(w['n'] for w in worst)} fields looked at)")
        ctx.close()

    ctx, page = themed()
    # 4.1.2: a label VoiceOver never reads (aria-label on a plain span or div) is nowhere; a favourite says so in words
    page.locator("#list .row summary").first.click()
    page.locator("#list .row .fav-btn").first.click()
    page.wait_for_selector("#toast.show")
    lost = page.evaluate("[...document.querySelectorAll('span[aria-label], div[aria-label], p[aria-label], b[aria-label]')].filter((e) => !e.getAttribute('role')).map((e) => e.className + ' ' + e.getAttribute('aria-label'))")
    if lost:
        problems.append(f"aria-label on an element with no role, which VoiceOver doesn't read: {lost[:3]}")
    if "Favourite" not in (page.locator("#list .row .nm").first.text_content() or ""):
        problems.append("a favourite's row doesn't say Favourite in words for VoiceOver")
    # 4.1.3: the notice is in the page from the start (never hidden), and its words arrive after it
    said = page.locator("#toast").inner_text()
    if page.locator("#toast[hidden]").count() or "favourites" not in said:
        problems.append(f"the notice is hidden rather than emptied, or didn't say what happened ({said!r})")
    # 4.1.3: the lists aren't read out as they're redrawn; a search says once how many it found
    if page.locator("#list[aria-live], #cityList[aria-live]").count():
        problems.append("a whole list is a live region, so VoiceOver reads it on every keystroke")
    search_for(page, "a")
    page.wait_for_timeout(300)
    count = page.locator("#resultCount").text_content() or ""
    if page.locator("#resultCount").get_attribute("role") != "status" or str(page.locator("#list .row").count()) not in count:
        problems.append(f"a search doesn't tell VoiceOver how many it found ({count!r} for {page.locator('#list .row').count()} rows)")
    search_for(page, "")
    # the same on a city's page: the line that says it must be showing there too (a line inside a hidden view is silent)
    page.goto(base + f"#{cid}")
    page.wait_for_selector("#cityList .row")
    search_for(page, "a")
    page.wait_for_timeout(300)
    heard = page.evaluate("(() => { const e = document.getElementById('resultCount'); return { hidden: !!e.closest('[hidden]') || getComputedStyle(e).display === 'none', text: e.textContent }; })()")
    if heard["hidden"] or str(page.locator("#cityList .row").count()) not in heard["text"]:
        problems.append(f"{cid}: a search doesn't tell VoiceOver how many it found ({heard['text']!r}, hidden: {heard['hidden']}, {page.locator('#cityList .row').count()} rows)")
    search_for(page, "")
    page.goto(base + f"#{rid}")
    page.wait_for_selector("#list .row")
    # 1.3.1: the page is named by its heading, with the line under it (which guide, or that it's a saved copy) as text
    if next(r["name"] for r in env.index["restaurants"] if r["id"] == rid) != page.locator("h1").inner_text() or not guide_line(page).inner_text().strip():
        problems.append(f"the heading reads {page.locator('h1').inner_text()!r} and the line under it {guide_line(page).inner_text()!r}")
    # 4.1.2: controls that are only a picture have a name
    unnamed = page.evaluate("[...document.querySelectorAll('button, a')].filter((b) => !b.textContent.trim() && !b.getAttribute('aria-label')).map((b) => b.id || b.className)")
    if unnamed:
        problems.append(f"controls with no name: {unnamed[:5]}")
    # 1.3.1: one h1, and no heading skips a level, on the page and in the warnings sheet
    skips = "(root) => { let last = 0; const out = []; for (const h of root.querySelectorAll('h1,h2,h3,h4,h5')) { if (h.closest('[hidden]')) continue; const n = +h.tagName[1]; if (last && n > last + 1) out.push(h.tagName + ' ' + h.textContent.trim().slice(0, 24)); last = n; } return out; }"
    if page.locator("h1").count() != 1:
        problems.append(f"the page has {page.locator('h1').count()} h1 headings, not one")
    jumped = page.evaluate(skips, page.locator("main").element_handle())
    if page.locator("summary h1, summary h2, summary h3").count():
        problems.append("a heading sits inside a summary, where VoiceOver reads it as a button, not a heading")
    page.locator("#openWarnings:visible, #openStrip:visible").first.click()
    page.wait_for_selector("#warnings[open]")
    jumped += page.evaluate(skips, page.locator("#warnings").element_handle())
    if jumped:
        problems.append(f"headings skip a level: {jumped[:3]}")
    page.locator("#warnings .link-btn").first.click()
    # 1.4.1: the map page says where a pin's colour is given in words
    if "Nothing is told by colour alone" not in page.locator("#mapPage").text_content():
        problems.append("the map page doesn't say that its colours are also given in words")
    ctx.close()

    # 1.4.10 and very large text: no page or sheet scrolls sideways, and a header over half the screen stops floating
    ctx, page = themed()
    pinned = page.evaluate("getComputedStyle(document.querySelector('.top')).position")
    add_css(page, "html { font-size: 40px !important; }")
    page.wait_for_timeout(500)
    share = page.evaluate("document.querySelector('.top').getBoundingClientRect().height / innerHeight")
    floating = page.evaluate("getComputedStyle(document.querySelector('.top')).position")
    if pinned != "fixed" or (share > 0.5 and floating == "fixed"):
        problems.append(f"header: {pinned} at normal size; at 40px text it takes {share:.0%} of the screen and is {floating}")
    for sheet, opener in (("warnings", "#openWarnings:visible, #openStrip:visible"), ("filters", "#filterBtn")):
        page.evaluate("window.scrollTo(0, 0)")
        page.wait_for_timeout(400)
        page.locator(opener).first.click()
        page.wait_for_selector(f"#{sheet}[open]")
        wide = page.evaluate("(id) => { const d = document.getElementById(id); return d.scrollWidth - d.clientWidth; }", sheet)
        if wide > 1:
            problems.append(f"the {sheet} sheet at 40px text scrolls sideways by {wide}px")
        page.evaluate("(id) => document.getElementById(id).close()", sheet)
    for go in (lambda: tab(page, "home").click(), lambda: open_places(page), lambda: tab(page, "saved").click(), lambda: open_settings(page)):
        go()
        page.wait_for_timeout(200)
        wide = page.evaluate("document.documentElement.scrollWidth - innerWidth")
        if wide > 1:
            problems.append(f"{page_title(page).inner_text()} at 40px text scrolls sideways by {wide}px")
    ctx.close()

    # Larger Text: the switches and the Filter sheet's buttons go onto a second row sooner than spill out of their own
    # edges, in this machine's font and a wide one (the test machine's and the phone's differ), on a small phone too
    for width in (IPHONE["viewport"]["width"], 320):
        ctx = browser.new_context(**dict(IPHONE, viewport=dict(IPHONE["viewport"], width=width)))
        page = ctx.new_page()
        for url, sheet in ((f"#{rid}", "filters"), ("#places", None)):
            page.goto("about:blank")
            page.goto(base + url)
            page.wait_for_selector(".top .seg button")
            if sheet:
                page.evaluate("(id) => document.getElementById(id).showModal()", sheet)
            for px in (22, 30, 40):
                for font in ("", WIDE_FONT):
                    style = add_css(page, font + f"html {{ font-size: {px}px !important; }}")
                    page.wait_for_timeout(100)
                    torn = page.evaluate("""() => [...document.querySelectorAll('.top button, .top .seg, .top .tools, #filters, #filters button, #filters .status, #filters .chips')]
                        .filter((e) => e.offsetParent || e.open).filter((e) => e.scrollWidth > e.clientWidth + 1).map((e) => e.id || e.textContent.trim())""")
                    if torn:
                        problems.append(f"{url} at {px}px text{' in a wide font' if font else ''}, {width}px wide: these don't fit their own edges: {torn[:6]}")
                    style.remove()
        ctx.close()

    # 2.5.8 and the app's own 44pt rule: a place's addresses are full-height taps (TAPS_JS covers them on the city page)
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    page = ctx.new_page()
    page.goto(base + f"#{cid}")
    page.wait_for_selector("#cityList .row")
    page.locator("#cityList .row summary").first.click()
    short = page.evaluate("[...document.querySelectorAll('#cityList .row[open] .locs a')].filter((a) => a.getBoundingClientRect().height < 43.5).length")
    if short or not page.locator("#cityList .row[open] .locs a").count():
        problems.append(f"{cid}: {short} address links are under 44pt tall (or the open place lists none)")
    ctx.close()
    print(f"accessibility audit: focus clear of the header, field edges {edges}, names, notices, headings and very large text")
    return problems


def check_help_wording(env):
    """What the app says about itself is where the thing is, and true of every row and every city, without a list kept
    by hand: the sections under Places, the tags and the Avoid list in the Filter sheet."""
    base, ids, cities, browser = env.base, env.ids, env.cities, env.browser
    problems = []
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    page = ctx.new_page()
    page.goto(base + f"#{ids[0]}")
    page.wait_for_selector("#list .row")
    about = page.locator("#placesView details").text_content()
    missing = [s for s in want_sections(cities) if s not in about]
    if missing:
        problems.append(f"About these lists under Places doesn't explain {missing}")
    # the Avoid heading covers every reason a row is there (the app's own doubts and may-contain rows too), so it
    # can't say the restaurant calls them all unsuitable
    heading = page.locator("#avoidTitle").text_content() or ""
    if "restaurant says" in heading or "may contain" not in heading:
        problems.append(f"the Avoid heading {heading!r} speaks for the restaurant, or leaves out may-contain rows")
    if "the app has a doubt of its own" not in page.locator("#filters").text_content():
        problems.append("the Filter sheet doesn't say the Avoid list also holds the app's own doubts")
    print(f"help wording: Places explains {want_sections(cities)}; Avoid heading {heading[:40]!r}")
    ctx.close()
    return problems


def check_first_visit(env):
    base, ids, cid, browser = env.base, env.ids, env.cid, env.browser
    problems = []
    # first visit: Home says what the app is and where the cities are, with no "what changed" banner (nothing has changed
    # for a new user), and its button goes to Places
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    page = ctx.new_page()
    page.goto(base)
    page.wait_for_selector("#pickWelcome:not([hidden])")
    page.wait_for_timeout(500)
    if page.locator("#news").is_visible() or page.locator("#recentPart").is_visible() or page.locator("#list .row").count():
        problems.append("first visit: Home shows a 'what changed' banner, recent places or a menu's rows to a new user")
    if any(s not in page.locator("#pickWelcome").inner_text() for s in ("UK cities", "Abroad", "Places")):
        problems.append("first visit: the welcome doesn't point to the cities under Places")
    page.locator('#pickWelcome a[href="#places"]').click()
    page.wait_for_selector(PLACES_OPEN)
    go_section(page, "intl")
    places_row(page, cid).click()
    page.wait_for_selector("#cityList .row")
    tab(page, "home").click()
    page.wait_for_selector(HOME_OPEN)
    if not page.locator("#pickWelcome").is_visible() or not page.locator(f'#recent a[href="#{cid}"]').count():
        problems.append("first visit: back on Home the welcome has gone before the visit is over, or the city isn't under Recent places")
    open_restaurant(page, ids[0])
    page.wait_for_selector("#list .row")
    # wording: the guides do call some (avoided) items gluten free, so don't say they never use the words
    if "don't claim their food is gluten free" in (page.locator("#certText").text_content() or ""):
        problems.append("certified note says the restaurants don't claim their food is gluten free")
    # the first menu opened has the card in full
    if not page.locator("#certNote").is_visible():
        problems.append("first visit: the restaurant chosen first doesn't show the certified-or-not card in full")
        page.locator("#openStrip").click()
    else:
        page.locator("#openWarnings").click()
    page.wait_for_selector("#warnings[open]")
    if "none of these guides use" in page.locator("#warnBody").inner_text():
        problems.append("warnings intro says none of the guides use the words gluten free")
    page.goto(base + "#home")
    page.reload()
    page.wait_for_selector(HOME_OPEN)
    page.wait_for_timeout(300)
    if page.locator("#pickWelcome").is_visible():
        problems.append("second visit: Home still shows the welcome")
    print("first visit: Home's welcome points to Places, a city then a restaurant from there, no changes banner, gone next time; wording checked")
    ctx.close()
    return problems


def check_search(env):
    base, ids, cid, browser = env.base, env.ids, env.cid, env.browser
    problems = []
    # search: the first result sits above the iPhone keyboard (about 340pt tall), and a ruled-out milk is explained
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    page = ctx.new_page()
    word = next(w for i in menu_of(ids[1])["items"] for w in i["name"].split() if len(w) > 3 and w.isalpha())  # a real search on a real menu
    for url, query, rows in ((f"#{ids[0]}", "a", "#list .row"), (f"#{ids[1]}", word.lower(), "#list .row"), (f"#{cid}", "café", "#cityList .row")):
        page.goto(base + url)
        page.wait_for_selector(rows)
        search_for(page, query)
        page.wait_for_timeout(300)
        top = page.locator(rows).first.bounding_box()["y"] if page.locator(rows).count() else None
        if top is None or top > IPHONE["viewport"]["height"] - 340 - 50:
            problems.append(f"search {query!r} on {url}: first result at y={top}, hidden behind the keyboard")
    page.goto(base + "#starbucks-uk")
    page.wait_for_selector("#list .row")
    search_for(page, "oat milk latte")
    page.wait_for_timeout(300)
    note = page.locator("#searchNote")
    if not note.is_visible() or "Oat milk" not in note.inner_text():
        problems.append("search 'oat milk latte': no note explaining oat milk")
    if not page.locator("#list .row").count():
        problems.append("search 'oat milk latte': no lattes listed")
    # what it finds on the Avoid list is never left for later: alone, it's the first thing under the box (above the
    # keyboard), and beside other matches a line above the results says so and goes there. On Home too
    rid, menu = ids[1], menu_of(ids[1])
    names = lambda k: [i["name"].lower() for i in menu[k]]
    only = next(a["name"] for a in menu["avoid"] if not any(a["name"].lower() in n for n in names("items")))
    both = next(w for a in names("avoid") for w in a.split() if len(w) > 4 and w.isalpha() and any(w in n.split() for n in names("items")))
    for where in (f"#{rid}", ""):
        page.goto(base + "#places")
        page.goto(base + where)
        page.wait_for_selector("#list .row" if where else HOME_OPEN)
        search_for(page, only)
        page.wait_for_timeout(300)
        row = page.locator("#avoid .row").first
        if not row.is_visible() or (where and row.bounding_box()["y"] > IPHONE["viewport"]["height"] - 340 - 50):
            problems.append(f"search {only!r} on {where or 'Home'}: its Avoid match isn't above the keyboard ({row.bounding_box()})")
        search_for(page, both)
        page.wait_for_timeout(300)
        line = page.locator("#avoidNote")
        if not line.is_visible() or "on the Avoid list too" not in line.inner_text() or line.bounding_box()["y"] > page.locator("#list .row").first.bounding_box()["y"]:
            problems.append(f"search {both!r} on {where or 'Home'}: nothing above the results says it's on the Avoid list too")
            continue
        line.click()
        page.wait_for_timeout(300)
        y = page.locator("#avoid .row").first.bounding_box()["y"]
        if not 0 < y < IPHONE["viewport"]["height"] - 80 or not page.evaluate("!!document.activeElement.closest('#avoidWrap')"):
            problems.append(f"search {both!r} on {where or 'Home'}: See them leaves the Avoid list at y={y:.0f}, the focus on {page.evaluate('document.activeElement.tagName')}")
    print(f"search: results above the keyboard; 'oat milk latte' explained; {only!r} and {both!r} shown as on the Avoid list at once")
    ctx.close()
    return problems


def check_food_safety(env):
    base, ids, browser = env.base, env.ids, env.browser
    problems = []
    # food safety: a part of a dish or an ingredient listed on its own isn't something to order. No green row
    # may share a name with an Avoid row, and neither kind gets a staff card (Five Guys' sausage was "Hot Dog")
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    page = ctx.new_page()
    for rid in ids:
        built = menu_of(rid)
        page.goto(base + f"#{rid}")
        page.wait_for_selector("#list .row")
        rows = page.evaluate(ROWS_JS)
        avoid = {" ".join(a["name"].lower().split()) for a in built["avoid"]}
        for row in rows:
            if row["green"] and " ".join(row["name"].lower().split()) in avoid:
                problems.append(f"{rid}: {row['name']!r} shows on the list, but an item of the same name is on the Avoid list")
        # counted by name, because one name can be a dish in one section and a part in another (Bill's halloumi)
        for (name, role), n in Counter((i["name"], i["role"]) for i in built["items"] if i.get("role")).items():
            same = [r for r in rows if r["name"] == name]
            right = [r for r in same if not r["staff"] and "No changes needed" not in r["detail"]
                     and ("Part of a dish" in r["small"] if role == "part" else r["tag"] == "Ingredient" and not r["green"])]
            if len(right) < n:
                problems.append(f"{rid}: {name!r} should show as {role} {n} times, without a staff card or 'No changes needed', but does {len(right)} times")
    # the one found by the capability review, named here so it can't pass just by having no role
    page.goto(base + "#five-guys-uk")
    page.wait_for_selector("#list .row")
    sausage = {r["name"]: r for r in page.evaluate(ROWS_JS)}.get("Hot dog sausage")
    if not sausage or sausage["staff"] or "Part of a dish" not in sausage["small"]:
        problems.append(f"five-guys-uk: the sausage isn't listed as 'Hot dog sausage', part of a dish, with no staff card ({sausage})")
    print("food safety: no green row named like an Avoid row; parts and ingredients have no staff card")
    ctx.close()
    return problems


def check_f13_build_an_order(env):
    base, browser = env.base, env.browser
    problems = []
    # F13, build an order: dishes and parts can be ticked (ingredients listed on their own can't), the Avoid list is
    # shown but can't be added, the card lists what was ticked with how to order each and the chain's own cross-contact
    # warning, and a saved order naming an Avoid item or an unknown one (a new guide, or a tampered phone) has no card until they're taken out
    for rid in ("five-guys-uk", "pho-uk"):
        built = menu_of(rid)
        key = lambda i: f"{rid}|{i['section']}|{i['name']}"
        tickable = [i for i in built["items"] if i.get("role") != "ingredient"]
        avoid_names = {a["name"] for a in built["avoid"]}
        saved = [key(tickable[0]), key(built["avoid"][0]), f"{rid}|Nowhere|Nothing of the sort"]
        ctx = browser.new_context(color_scheme="light", **IPHONE)
        ctx.add_init_script(f"if (!sessionStorage.getItem('once')) {{ sessionStorage.setItem('once', '1'); localStorage.setItem('gf-order', {json.dumps(json.dumps({rid: saved}))}); }}")
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda e, errors=errors: errors.append(f"page error: {e}"))
        page.goto(base + f"#{rid}")
        page.wait_for_selector("#list .row")
        # the bar names what's wrong, and its button opens the builder: never a card that is quietly one item short
        for when in ("on opening", "after a reload"):
            said = order_bar(page), page.locator("#orderBarItems").inner_text()
            if said[0] != "Your order · 3 items" or built["avoid"][0]["name"] not in said[1] or "Nothing of the sort" not in said[1]:
                problems.append(f"{rid}: {when} the order bar says {said}, expected 3 items and the names of the two that can't be ordered")
            if when == "on opening":
                page.reload()
                page.wait_for_selector("#list .row")
        page.locator("#orderBarCard").click()
        page.wait_for_timeout(300)
        if page.locator("#staff[open]").count() or not page.locator("#order[open]").count():
            problems.append(f"{rid}: with items that can't be ordered, the bar's button opens the staff card without saying so")
            close_sheet(page, "staff")
            page.locator("#orderBar [data-order-open]").click()
        page.wait_for_selector("#order[open]")
        cut = page.evaluate("Math.round(document.querySelector('#orderCard').getBoundingClientRect().bottom - window.innerHeight)")
        if cut > 0:
            problems.append(f"{rid}: the builder's Show staff button runs {cut}px off the bottom of the screen")
        keys = page.evaluate("[...document.querySelectorAll('#orderBody input[data-key]')].map((b) => b.dataset.key)")
        if sorted(keys) != sorted(key(i) for i in tickable):
            problems.append(f"{rid}: the builder offers {len(keys)} items, expected the {len(tickable)} on the list (parts in, ingredients out)")
        if key(built["avoid"][0]) in keys or page.locator("#orderBody input:checked").count() != 1:
            problems.append(f"{rid}: an Avoid item can be ticked, or a dropped item is still ticked")
        note = page.locator("#orderMine .chg-note").inner_text() if page.locator("#orderMine .chg-note").count() else ""
        if built["avoid"][0]["name"] not in note or "Nothing of the sort" not in note or "Avoid list" not in note:
            problems.append(f"{rid}: the builder doesn't say what can't be ordered ({note!r})")
        # closing it changes nothing; there's a card only once both are taken out by hand
        close_sheet(page, "order")
        page.locator("#orderBarCard").click()
        for left in (2, 1):
            if page.locator("#orderMine .u-bad").count() != left or not page.locator("#orderCard").is_disabled():
                problems.append(f"{rid}: {page.locator('#orderMine .u-bad').count()} items marked in the order, expected {left}, or Show staff works with one there")
            page.locator("#orderMine .u-line", has=page.locator(".u-bad")).first.locator("[data-line-out]").click()
        blocked = page.locator("#orderBody .o-avoid .o-row").count()
        if blocked != len(built["avoid"]):
            problems.append(f"{rid}: {blocked} Avoid items shown as blocked, expected {len(built['avoid'])}")
        change = next((i for i in tickable if i["order"] == "modify"), None)
        picks = [tickable[1]] + ([change] if change else [])
        tick = "(k) => [...document.querySelectorAll('#orderBody input[data-key]')].find((x) => x.dataset.key === k).click()"
        for i in picks:
            page.evaluate(tick, key(i))
        if f"{1 + len(picks)} items" not in page.locator("#orderCount").inner_text():
            problems.append(f"{rid}: after ticking, the builder says {page.locator('#orderCount').inner_text()!r}, expected {1 + len(picks)} items")
        page.locator("#orderCard").click()
        page.wait_for_selector("#staff[open]")
        listed = [t.strip() for t in page.locator("#staffBody .staff-list li b").all_inner_texts()]
        want = [i["name"] for i in [tickable[0]] + picks]
        if sorted(listed) != sorted(want):
            problems.append(f"{rid}: the order card lists {listed}, expected {want}")
        if set(listed) & avoid_names:
            problems.append(f"{rid}: the order card lists something from the Avoid list: {sorted(set(listed) & avoid_names)}")
        card = page.locator("#staffBody").inner_text()
        if change and change["note"] not in card:
            problems.append(f"{rid}: the order card doesn't say how to order {change['name']!r} ({change['note']!r})")
        cc = [n["text"] for n in built["notices"] if n["kind"] == "cross-contact"]
        if not any(t in card for t in cc):
            problems.append(f"{rid}: the order card doesn't quote the chain's own cross-contact warning")
        if rid == "five-guys-uk" and "no bun" not in card.lower():
            problems.append("five-guys-uk: the order card doesn't ask for no bun")
        if "coeliac disease" not in card:
            problems.append(f"{rid}: the order card doesn't say the person has coeliac disease")
        page.locator("#staff .link-btn").click()
        page.locator("#orderClear").click()
        if page.locator("#orderBody input:checked").count() or not page.locator("#orderCard").is_disabled():
            problems.append(f"{rid}: Clear left items ticked, or Show staff enabled with nothing ticked")
        page.keyboard.press("Escape")
        page.wait_for_timeout(100)
        if page.locator("#orderBar").is_visible():
            problems.append(f"{rid}: the order bar stays with nothing in the order")
        # the button in an opened item adds it, and the bar follows, with the staff card one tap away; another page has no bar
        row = page.locator("#list .row", has=page.locator(f'.order-btn[data-order="{key(tickable[0])}"]')).first
        row.locator("summary").click()
        row.locator(".order-btn").click()
        page.wait_for_timeout(100)
        if row.locator(".order-btn").get_attribute("aria-pressed") != "true" or order_bar(page) != "Your order · 1 item":
            problems.append(f"{rid}: Add to order in an opened item didn't add it ({row.locator('.order-btn').inner_text()!r}, bar {order_bar(page)!r})")
        over = page.evaluate("""() => { const t = document.getElementById('toast').getBoundingClientRect(), b = document.getElementById('orderBar').getBoundingClientRect();
            return document.getElementById('toast').classList.contains('show') ? Math.round(t.bottom - b.top) : 'no notice'; }""")
        if over == "no notice" or over > 0:
            problems.append(f"{rid}: the notice that it was added covers the order bar ({over} px)")
        page.locator("#orderBarCard").click()
        page.wait_for_selector("#staff[open]")
        if page.locator("#staffBody .staff-list li b").all_inner_texts() != [tickable[0]["name"]]:
            problems.append(f"{rid}: the order bar's staff card lists {page.locator('#staffBody .staff-list li b').all_inner_texts()}")
        close_sheet(page, "staff")
        tab(page, "saved").click()
        page.wait_for_timeout(200)
        if page.locator("#orderBar").is_visible():
            problems.append(f"{rid}: the order bar shows on Saved")
        problems += [f"{rid} order: {e}" for e in errors]
        print(f"{rid}: order builder offers {len(keys)}, blocks {blocked}; what can't be ordered is named and holds the card back; card lists {len(listed)} with the cross-contact warning")
        ctx.close()
    return problems


def check_dish_questions(env):
    """A dish with something to ask about (tools/asks.py) says so in its opened row and asks it on its staff card. A dish
    without doesn't. An order asks a question once and names the dishes it's for, and not the others."""
    base, browser = env.base, env.browser
    problems, seen = [], set()
    ctx = browser.new_context(color_scheme="light", service_workers="block", **IPHONE)
    page = ctx.new_page()
    page.on("pageerror", lambda e: problems.append(f"dish questions: page error: {e}"))
    for menu in map(menu_of, env.ids):
        names = [x["name"] for x in menu["items"] + menu["avoid"]]
        rows = [i for i in menu["items"] if i["order"] in ("asis", "any", "except", "modify") and not i.get("role") and names.count(i["name"]) == 1]
        plain = next((i for i in rows if not i.get("asks")), None)
        kind = next((k for k in ("fryer", "toaster", "jug") if k not in seen and sum(i.get("asks") == [k] for i in rows) > (k != "toaster")), None)
        if not kind or not plain:
            continue
        seen.add(kind)
        asked, rid = [i for i in rows if i.get("asks") == [kind]][:2], menu["id"]
        page.goto("about:blank")
        page.goto(base + f"#{rid}")
        page.wait_for_selector("#list .row")
        for i in [*asked, plain]:
            row = page.locator("#list .row", has=page.locator(f'.order-btn[data-order="{rid}|{i["section"]}|{i["name"]}"]')).first
            row.locator("summary").click()
            if ("Ask about the" in row.locator(".detail").inner_text()) != (i in asked):
                problems.append(f"{rid}: the opened row of {i['name']!r} is wrong about whether there's something to ask")
            row.locator(".staff-btn").click()
            page.wait_for_selector("#staff[open]")
            own = page.locator("#staffBody .staff-q").all_inner_texts()
            if len(own) != (i in asked) or any(i["name"] in q for q in own):
                problems.append(f"{rid}: the card of {i['name']!r} asks {own}")
            if "clean equipment" not in page.locator("#staffBody").inner_text():
                problems.append(f"{rid}: the card of {i['name']!r} doesn't ask for clean equipment")
            close_sheet(page, "staff")
            row.locator(".order-btn").click()
        page.locator("#orderBarCard").click()
        page.wait_for_selector("#staff[open]")
        whole = page.locator("#staffBody .staff-q").all_inner_texts()
        if len(whole) != 1 or not all(i["name"] in whole[0] for i in asked) or plain["name"] + ":" in whole[0]:
            problems.append(f"{rid}: an order of {[i['name'] for i in [*asked, plain]]} asks {whole}")
        if env.args.shots:
            page.screenshot(path=str(env.args.shots / f"questions-{kind}.png"))
        close_sheet(page, "staff")
        page.locator("#openStrip:visible, #openWarnings:visible").first.click()
        page.wait_for_selector("#warnings[open]")
        if "Those questions are this app's own" not in page.locator("#warnings").inner_text():
            problems.append(f"{rid}: Tips and warnings doesn't say whose questions they are")
    if not seen:
        problems.append("dish questions: no menu has a question to test")
    print(f"dish questions: {', '.join(sorted(seen))} each asked on the dish's own card, once on an order's")
    ctx.close()
    return problems


def check_usual_orders(env):
    """An order saved under a name, with a milk chosen, is one tap from its staff card on Home. When a newer menu moves
    something in it to the Avoid list, drops it, or no longer lists the milk, the card is held back and the item named:
    on Home, on Saved, on the restaurant's page, in the usual's own sheet, and under a card that's already open."""
    base, browser, index = env.base, env.browser, env.index
    problems = []
    milky = lambda i: i["order"] in ("any", "except", "swap") and len(i.get("ok") or []) > 1 and not i.get("role")  # noqa: E731
    old = next(m for m in map(menu_of, env.ids) if any(map(milky, m["items"])))
    rid, names = old["id"], [x["name"] for x in old["items"] + old["avoid"]]
    drink = next(i for i in old["items"] if milky(i) and names.count(i["name"]) == 1)
    plain = next(i for i in old["items"] if i["order"] == "asis" and not i.get("role") and names.count(i["name"]) == 1)
    key = lambda i: f"{rid}|{i['section']}|{i['name']}"  # noqa: E731
    milk, other, label = drink["ok"][1], drink["ok"][0], old["optionLabel"]
    warnings = [n["text"] for n in old["notices"] if n["kind"] == "cross-contact"]

    def changed(what):
        m = json.loads(json.dumps(old))
        if what == "milk":
            next(i for i in m["items"] if key(i) == key(drink)).update(ok=[o for o in drink["ok"] if o != milk])
        else:
            m["items"] = [i for i in m["items"] if key(i) != key(plain)]
            if what == "avoid":
                m["avoid"].append(dict(old["avoid"][0], name=plain["name"], section=plain["section"]))
        m["hash"] = f"{what}-{old['hash']}"
        return m

    state = {"menu": old}

    def serve_index(route):
        idx = json.loads(json.dumps(index))
        if state["menu"] is None:
            idx["restaurants"] = [r for r in idx["restaurants"] if r["id"] != rid]
        else:
            next(r for r in idx["restaurants"] if r["id"] == rid)["hash"] = state["menu"]["hash"]
        route.fulfill(status=200, content_type="application/json", body=json.dumps(idx))

    ctx = browser.new_context(color_scheme="light", service_workers="block", **IPHONE)
    ctx.route("**/data/restaurants.json", serve_index)
    ctx.route(f"**/data/r/{rid}.json", lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps(state["menu"])))
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(f"page error: {e}"))
    text = lambda sel: norm_ws(page.locator(sel).inner_text()) if page.locator(sel).is_visible() else ""  # noqa: E731

    def home(menu=None, hash_=""):
        """The app opened afresh with this menu being the newest."""
        state["menu"] = menu
        page.goto("about:blank")
        page.goto(base + hash_)
        page.wait_for_selector("#usuals .usual" if not hash_ else "#favAlert, #list .row", state="attached")
        page.wait_for_timeout(700)  # the saved menus show first, then the newest

    def card_says(want, where):
        card = text("#staffBody")
        missing = [w for w in want if norm_ws(w) not in card]
        if missing or not any(norm_ws(w) in card for w in warnings):
            problems.append(f"usual orders: {where}, the card lacks {missing or 'the cross-contact warning'}: {card[:200]!r}")

    # 1. one item's own card quotes the cross-contact warning too; then the two go in an order, and a milk is chosen
    page.goto(base + f"#{rid}")
    page.wait_for_selector("#list .row")
    for i in (drink, plain):
        row = page.locator("#list .row", has=page.locator(f'.order-btn[data-order="{key(i)}"]')).first
        row.locator("summary").click()
        if i is drink:
            row.locator(".staff-btn").click()
            page.wait_for_selector("#staff[open]")
            card_says([i["name"]], "on one item's own card")
            close_sheet(page, "staff")
        row.locator(".order-btn").click()
    page.locator("#orderBar [data-order-open]").click()
    page.wait_for_selector("#order[open]")
    pick = page.locator("#orderMine select")
    offered = pick.locator("option").evaluate_all("(os) => os.map((o) => o.value)")
    if offered != [""] + drink["ok"]:
        problems.append(f"usual orders: the {label}s offered for {drink['name']!r} are {offered}, expected any of {drink['ok']}")
    pick.select_option(milk)
    asked = text("#orderMine")
    if f"With {milk}" not in asked:
        problems.append(f"usual orders: with {milk} chosen the order says {asked!r}")
    # ticking further down the list doesn't move the row under the finger
    boxes = page.locator("#orderBody input[data-key]:not(:checked)")
    box = boxes.nth(min(12, boxes.count() - 1))
    box.scroll_into_view_if_needed()
    before = box.evaluate("(b) => { window.__b = b; return b.getBoundingClientRect().top; }")
    box.click()
    jump = page.evaluate("window.__b.getBoundingClientRect().top") - before
    if abs(jump) > 2:
        problems.append(f"usual orders: ticking an item moves the list {jump:.0f}px under the finger")
    page.evaluate("window.__b.click()")
    page.locator("[data-usual-save]").click()  # no name yet
    page.wait_for_timeout(250)
    if page.evaluate("localStorage.getItem('gf-usuals')"):
        problems.append("usual orders: an order was saved without a name")
    page.locator("#usualName").fill("Monday <b>usual</b>")
    page.locator("#usualName").press("Enter")
    if not page.locator("#order[open]").count():
        problems.append("usual orders: Enter in the name box closed the builder")
    page.locator("#orderCard").click()
    page.wait_for_selector("#staff[open]")
    card_says([drink["name"], plain["name"], f"With {milk}"], "from the builder")

    # 2. the app opened afresh: one tap on Home from the card
    home(old)
    if not page.locator("#usuals .usual").count() == 1 or "Monday <b>usual</b>" not in text("#usuals") or text("#favAlert"):
        problems.append(f"usual orders: Home shows {text('#usuals')!r} and the alert {text('#favAlert')!r}")
    page.locator("#usuals [data-usual-card]").click()
    page.wait_for_selector("#staff[open]")
    card_says([drink["name"], plain["name"], f"With {milk}", "My order"], "from Home")

    # 3. newer menus arrive under the open card: it closes rather than go on saying what's no longer so
    state["menu"] = changed("avoid")
    page.evaluate("document.getElementById('refreshBtn').click()")
    page.wait_for_selector("#staff", state="hidden")
    page.wait_for_timeout(250)
    if plain["name"] not in text("#toast"):
        problems.append(f"usual orders: a card closed by a newer menu says {text('#toast')!r}, not what changed")

    # 4. each change between two menus is named everywhere, and there's no way from it to a card
    for what, item, why in (("avoid", plain, "now on the Avoid list"), ("gone", plain, "no longer in the guide"),
                            ("milk", drink, f"no longer listed with {milk}"), (None, plain, "no longer in this app")):
        menu = changed(what) if what else None
        home(menu)
        for where in ("Home", "Saved") + ((f"#{rid}",) if menu else ()):
            if where == "Saved":
                tab(page, "saved").click()
            elif where != "Home":
                home(menu, where)
            said = text("#favAlert")
            if item["name"] not in said or why not in said or (where[0] != "#" and "Check it" not in text("#usuals")):
                problems.append(f"usual orders: {item['name']!r} {why}, and {where} says {said!r} and {text('#usuals')!r}")
        home(menu)
        page.locator("#usuals [data-usual-card]").click()
        page.wait_for_timeout(200)
        if page.locator("#staff[open]").count() or not page.locator("#usual[open]").count() or not page.locator("#usualCard").is_disabled():
            problems.append(f"usual orders: with {item['name']!r} {why}, the usual still leads to a staff card")
            continue
        if item["name"] not in text("#usualBody .chg-note") or why not in text("#usualBody .chg-note"):
            problems.append(f"usual orders: the sheet doesn't name {item['name']!r}, {why}: {text('#usualBody')!r}")

    # 5. putting it right: another milk chosen, or the item taken out, and the card is back with what's left
    home(changed("milk"))
    page.locator("#usuals [data-usual]").click()
    page.locator("#usualBody select").select_option(other)
    page.locator("#usualCard").click()
    page.wait_for_selector("#staff[open]")
    card_says([f"With {other}"], "with another milk chosen")
    home(changed("milk"))  # and it was kept
    page.locator("#usuals [data-usual-card]").click()
    page.wait_for_selector("#staff[open]")
    card_says([f"With {other}"], "with another milk chosen, the next time")
    home(changed("gone"))
    page.locator("#usuals [data-usual]").click()
    page.locator("#usualBody .u-line", has_text=plain["name"]).locator("[data-line-out]").click()
    page.locator("#usualCard").click()
    page.wait_for_selector("#staff[open]")
    listed = page.locator("#staffBody .staff-list li b").all_inner_texts()
    if listed != [drink["name"]]:
        problems.append(f"usual orders: with {plain['name']!r} taken out the card lists {listed}")

    # 6. the order being built is held back by a lost milk as well, and keeps the item
    page.goto("about:blank")
    home(changed("milk"), f"#{rid}")
    if "no longer listed with" not in text("#orderBarItems") or text("#orderBarCard") != "Check it":
        problems.append(f"usual orders: the order bar says {text('#orderBar')!r} with its {label} no longer listed")
    page.locator("#orderBarCard").click()
    page.wait_for_selector("#order[open]")
    if not page.locator("#orderCard").is_disabled():
        problems.append(f"usual orders: the builder offers a card with its {label} no longer listed")
    kept = page.evaluate("localStorage.getItem('gf-usuals')")
    page.locator("#usualName").fill("Monday <b>usual</b>")
    page.locator("[data-usual-save]").click()
    if page.evaluate("localStorage.getItem('gf-usuals')") != kept:
        problems.append(f"usual orders: an order with its {label} no longer listed was saved over a usual")
    page.locator("#orderMine select").select_option("")
    if page.locator("#orderCard").is_disabled():
        problems.append("usual orders: the builder's card stays held back after another choice")

    # a drink taken out and put back starts without the milk it had
    page.locator("#orderMine select").select_option(other)
    box = page.locator(f'#orderBody input[data-key="{key(drink)}"]')
    box.evaluate("(b) => { b.click(); b.click(); }")
    if page.locator("#orderMine select").input_value():
        problems.append(f"usual orders: a drink put back in the order kept its old {label}, {page.locator('#orderMine select').input_value()!r}")
    # newer menus under an open sheet, however far down it is: what changed is said, seen and holds the card back
    for sheet, where, opener, button in (("order", f"#{rid}", "#orderBar [data-order-open]", "#orderCard"), ("usual", "", "#usuals [data-usual]", "#usualCard")):
        if sheet == "usual":  # put the plain item back in it, which step 5 took out
            page.evaluate("""(x) => { const u = JSON.parse(localStorage.getItem('gf-usuals')); u[0].items.push(x); localStorage.setItem('gf-usuals', JSON.stringify(u)); }""",
                          {"key": key(plain), "name": plain["name"], "opt": "", "only": True})
        home(old, where)
        page.locator(opener).first.click()
        page.evaluate("(id) => { const d = document.getElementById(id); d.scrollTop = d.scrollHeight; }", sheet)
        ready = page.locator(button).is_enabled()
        state["menu"] = changed("avoid")
        page.evaluate("document.getElementById('refreshBtn').click()")
        page.wait_for_selector(f"#{sheet} .chg-note")
        page.wait_for_timeout(250)
        if not ready or page.locator(button).is_enabled() or plain["name"] not in text("#toast") or page.evaluate("(id) => document.getElementById(id).scrollTop", sheet):
            problems.append(f"usual orders: {plain['name']!r} moved to Avoid under the open {sheet} sheet: the notice says {text('#toast')!r}, Show staff was "
                            f"{'on' if ready else 'off'} and is {'on' if page.locator(button).is_enabled() else 'off'}")

    # 7. the largest text, in a wide font, on the narrowest phone: nothing in Home's rows or the two sheets runs past its edges
    page.set_viewport_size({"width": 320, "height": 700})
    for where, sheet, opener in (("", "usual", "#usuals [data-usual]"), (f"#{rid}", "order", "#orderBar [data-order-open]")):
        home(changed("milk") if sheet == "usual" else old, where)
        page.locator(opener).first.click()
        for px in (22, 30, 40):
            for font in ("", WIDE_FONT):
                style = add_css(page, font + f"html {{ font-size: {px}px !important; }}")
                page.wait_for_timeout(100)
                torn = page.evaluate("""(id) => [...document.querySelectorAll('#favAlert *, #usuals, #usuals *, #' + id + ', #' + id + ' *')]
                    .filter((e) => (e.offsetParent || e.open) && !e.closest('.vh') && !e.matches('input, select, option') && getComputedStyle(e).display !== 'inline')
                    .filter((e) => e.scrollWidth > e.clientWidth + 1).map((e) => e.id || e.className || e.textContent.trim())""", sheet)
                if torn:
                    problems.append(f"usual orders: {sheet} at {px}px text{' in a wide font' if font else ''}: these don't fit their own edges: {torn[:6]}")
                style.remove()
    page.set_viewport_size(IPHONE["viewport"])

    # 8. Delete takes a second tap
    home(old)
    page.locator("#usuals [data-usual]").click()
    page.locator("#usualDelete").click()
    if not page.locator("#usuals .usual").count():
        problems.append("usual orders: one tap deletes a usual")
    page.locator("#usualDelete").click()
    page.wait_for_selector("#usualPart", state="hidden")
    # damaged ones are passed over, and the sound one beside them still shows
    good = json.loads(kept)[0]
    page.evaluate("(v) => localStorage.setItem('gf-usuals', v)", json.dumps([None, 3, {"name": "No items", "rid": rid, "place": "x"}, dict(good, items=[{"key": 1}]), good]))
    home(old)
    if page.locator("#usuals .usual").count() != 1:
        problems.append(f"usual orders: with damaged ones saved beside a sound one, Home shows {text('#usuals')!r}")
    problems += [f"usual orders: {e}" for e in errors]
    print(f"usual orders: {rid}, saved with {milk}; an item now to avoid, gone, without its {label} or without its restaurant holds the card back, named")
    ctx.close()
    return problems


def check_what_can_i_have(env):
    """What can I have?: Home offers six cravings, each a page of the dishes for it across every chain. Only dishes to order
    (never the Avoid list, a part of a dish, an add-on or an ingredient), each opening in its own menu; a menu saved before
    the page existed is named, and a craving nothing matches says so. Counts are checked against the built menus."""
    base, browser, ids = env.base, env.browser, env.ids
    problems = []
    orders = ("asis", "any", "except", "swap", "modify")

    def expected(c):
        out = {}
        for rid in ids:
            n = sum(1 for i in menu_of(rid)["items"] if not i.get("role") and not i.get("addon") and c in (i.get("cravings") or []) and i["order"] in orders)
            if n:
                out[rid] = n
        return out

    chains = "() => [...document.querySelectorAll('.can-chain')].map((d) => [d.dataset.id, d.querySelectorAll('.can-dish').length, d.open])"
    ctx, page, errors = visit(browser, base, wait="#canHome a")
    homes = page.evaluate("() => [...document.querySelectorAll('#canHome a')].map((a) => [a.getAttribute('href'), Math.round(a.getBoundingClientRect().height)])")
    if [h for h, _ in homes] != [f"#can/{c}" for c in ("hot", "cold", "breakfast", "sweet", "meal", "snack")]:
        problems.append(f"what can I have: Home offers {homes}")
    if any(h < 44 for _, h in homes):
        problems.append(f"what can I have: a button on Home is under 44px tall: {homes}")
    # each has a drawing of its own in an arch, and they keep to two rows on a phone
    drawn = page.evaluate("() => [...document.querySelectorAll('#canHome a')].map((a) => [a.querySelector('.arch path') && a.querySelector('.arch path').getAttribute('d'), Math.round(a.getBoundingClientRect().top)])")
    if len({d for d, _ in drawn if d}) != len(homes) or len({y for _, y in drawn}) != 2:
        problems.append(f"what can I have: Home should show {len(homes)} different drawings in two rows: {drawn}")
    # one tap from Home, and the whole page agrees with the built menus
    page.locator('#canHome a[href="#can/hot"]').click()
    page.wait_for_selector(".can-chain")
    got = page.evaluate(chains)
    if dict((r, n) for r, n, _ in got) != expected("hot"):
        problems.append(f"what can I have: hot drinks per chain are {got}, the menus say {expected('hot')}")
    if [o for _, _, o in got] != [True] + [False] * (len(got) - 1):
        problems.append(f"what can I have: only the first chain should start open: {got}")
    if page.evaluate("[document.body.dataset.page, location.hash, document.querySelector('#pickName').textContent]") != ["can", "#can/hot", "What can I have?"]:
        problems.append("what can I have: the page isn't named or addressed as expected")
    if page.locator("#searchBox").is_visible() or page.locator("#filterBtn").is_visible():
        problems.append("what can I have: the page shows a search box or Filter, which do nothing here")
    page.evaluate("document.querySelectorAll('.can-chain').forEach((d) => { d.open = true; })")
    accredited = [r for r in ids if any("accredit" in n["text"].lower() for n in menu_of(r)["notices"] if n["kind"] == "accreditation")]
    wrong = page.evaluate(KITCHEN_JS, ["#canList .can-dish", accredited])
    if wrong:
        problems.append(f"what can I have: {len(wrong)} dishes are wrong about the kitchen, such as {wrong[0]}")
    note = norm_ws(page.locator("#canNote").inner_text())
    if "Avoid list" not in note or "gluten free" in note.lower() or "certified" in note.lower():
        problems.append(f"what can I have: the note should say the Avoid list is left out, and make no claim of its own: {note!r}")
    if page.locator("#canChips .arch").count():
        problems.append("what can I have: once a craving is chosen, the arches should give way to chips")
    # a chip changes the craving in place: one Back still leaves the page
    depth = page.evaluate("history.length")
    page.locator('#canChips [data-can="sweet"]').click()
    page.wait_for_timeout(300)
    if page.evaluate("[history.length, location.hash]") != [depth, "#can/sweet"]:
        problems.append(f"what can I have: a chip should replace the address, not add one: {page.evaluate('[history.length, location.hash]')}")
    if dict((r, n) for r, n, _ in page.evaluate(chains)) != expected("sweet"):
        problems.append("what can I have: something sweet doesn't match the menus")
    if page.locator("#canChips [aria-pressed='true']").count() != 1:
        problems.append("what can I have: exactly one chip should be pressed")
    # no dish is ever a way round the menu: it opens in its own, with that dish's row open
    dish = page.locator(".can-chain[open] .can-dish").first
    name, href = norm_ws(dish.locator(".nm").evaluate("(e) => e.firstChild.textContent")), dish.get_attribute("href")
    dish.click()
    page.wait_for_selector("#list details.row[open]")
    if page.evaluate("document.body.dataset.page") != "menu" or name not in norm_ws(page.locator("#list details.row[open] .nm").first.inner_text()):
        problems.append(f"what can I have: {name!r} ({href}) didn't open in its menu")
    page.go_back()
    page.wait_for_selector(".can-chain")
    if page.evaluate("location.hash") != "#can/sweet":
        problems.append(f"what can I have: Back from a dish should return to the craving, not {page.evaluate('location.hash')}")
    page.go_back()
    page.wait_for_selector("#canHome a")
    if page.evaluate("document.body.dataset.page") != "home":
        problems.append("what can I have: Back from the page should reach Home")
    ctx.close()
    if errors:
        problems.append(f"what can I have: {errors[:2]}")

    # an address with no craving, or one that isn't one, offers the choice and lists nothing
    for tag in ("#can", "#can/nonsense"):
        ctx, page, errors = visit(browser, base + tag, wait="#canChips")
        page.wait_for_timeout(300)
        if page.locator(".can-chain").count() or "Choose" not in page.locator("#canList").inner_text():
            problems.append(f"what can I have: {tag} should offer the choice and list nothing")
        ctx.close()

    # a menu saved before the page existed (no cravings on its dishes) is named, never silently empty
    rid = ids[0]
    old = {k: v for k, v in menu_of(rid).items()}
    old["items"] = [{k: v for k, v in i.items() if k != "cravings"} for i in old["items"]]
    ctx = browser.new_context(color_scheme="light", service_workers="block", **IPHONE)
    ctx.route(f"**/data/r/{rid}.json", lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps(old)))
    page = ctx.new_page()
    page.goto(base + "#can/hot")
    page.wait_for_selector(".can-chain")
    note = norm_ws(page.locator("#canNote").inner_text())
    name_of = {r["id"]: r["name"] for r in env.index["restaurants"]}
    if name_of[rid] not in note or "before this page" not in note or rid in [r for r, _, _ in page.evaluate(chains)]:
        problems.append(f"what can I have: a menu from before the page should be named in the note and not listed: {note!r}")
    ctx.close()

    # nothing sideways at 320px, or at the largest text, on the page or on Home's buttons
    for where, tag in (("page", "#can/cold"), ("Home", "")):
        ctx, page, errors = visit(browser, base + tag, wait=".can-chain" if tag else "#canHome a")
        add_css(page, WIDE_FONT)
        for width, px in ((320, 0), (393, 40)):
            page.set_viewport_size({"width": width, "height": 800})
            big = add_css(page, f"html {{ font-size: {px}px !important; }}") if px else None
            page.wait_for_timeout(300)
            wide = page.evaluate(WIDE_JS)
            if wide:
                problems.append(f"what can I have: {where} at {width}px with {f'{px}px text' if px else 'normal text'} runs sideways: {wide}")
            if big:
                big.remove()
        ctx.close()

    # a craving nothing matches says so (every dish removed from the menus served)
    ctx = browser.new_context(color_scheme="light", service_workers="block", **IPHONE)
    for r in ids:
        m = json.loads(json.dumps(menu_of(r)))
        for i in m["items"]:
            if "cravings" in i:
                i["cravings"] = [c for c in i["cravings"] if c != "breakfast"]
        ctx.route(f"**/data/r/{r}.json", lambda route, request, m=m: route.fulfill(status=200, content_type="application/json", body=json.dumps(m)))
    page = ctx.new_page()
    page.goto(base + "#can/breakfast")
    page.wait_for_selector("#canList .empty")
    if "Nothing for" not in page.locator("#canList").inner_text():
        problems.append("what can I have: a craving nothing matches should say so")
    ctx.close()
    print(f"what can I have: six cravings from Home; hot and sweet agree with the menus; dishes open in their menus; Back returns")
    return problems


def check_diary_and_trip_pack(env):
    """The visit diary (Saved) and trip packs (a city's page). The diary is health information: it is added, edited and deleted
    on the phone, backed up to a file and restored from one (a file is data: nothing in it is run), and it is never in the
    favourites link or the error details. A kept city opens from its pack when the live list has lost it, with its card."""
    base, browser, cities = env.base, env.browser, env.cities
    problems = []
    first = env.index["restaurants"][0]["name"]
    secret = "zzdiary-secret-words"
    abroad = next(c for c in cities if cities[c].get("group") != "uk" and any(l.get("lat") is not None for p in cities[c]["places"] for l in p["locations"]))
    name = cities[abroad]["name"]
    stored = lambda page, k: json.loads(page.evaluate("(k) => localStorage.getItem(k)", k) or "null")  # noqa: E731
    toast_text = lambda page: (page.wait_for_timeout(350), norm_ws(page.locator("#toast").inner_text()))[1]  # noqa: E731  (the words arrive a moment after the tap)
    rows = "#diaryList .pick-opt"

    ctx, page, errors = visit(browser, base + "#saved", wait="#diaryList .pick-note")
    if "never changes a tag" not in norm_ws(page.locator("#diaryPart").inner_text()):
        problems.append("diary: the part should say it never changes a tag")
    # 1. add a visit
    page.locator("#diaryAdd").click()
    page.wait_for_selector("#diary[open]")
    here = page.evaluate("() => { const d = new Date(); return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0'); }")
    if page.locator("#diaryDate").input_value() != here or page.locator("#diaryDate").get_attribute("max") != here:
        problems.append("diary: a new visit should start today, and not run past it")
    page.locator("#diarySave").click()
    if "say where" not in toast_text(page) or not page.locator("#diary").evaluate("(d) => d.open"):
        problems.append(f"diary: a visit with no place should be refused where it is: {toast_text(page)!r}")
    # return in a box must never close the sheet and lose what was typed
    page.fill("#diaryPlace", first)
    page.fill("#diaryNote", secret)
    for box in ("#diaryPlace", "#diaryDate"):
        page.locator(box).press("Enter")
        page.wait_for_timeout(150)
        if not page.locator("#diary").evaluate("(d) => d.open"):
            problems.append(f"diary: return in {box} closed the sheet and lost the visit")
            page.locator("#diaryAdd").click()
            page.fill("#diaryPlace", first)
    page.fill("#diaryDate", "2999-01-01")
    page.locator("#diarySave").click()
    if "hasn't come yet" not in toast_text(page):
        problems.append(f"diary: a date in the future should be refused: {toast_text(page)!r}")
    page.fill("#diaryDate", "2026-11-02")
    page.locator('#diary [data-care="very"]').click()
    page.locator('#diary [data-back="yes"]').click()
    page.fill("#diaryNote", secret)
    page.locator("#diarySave").click()
    page.wait_for_selector(rows)
    text = norm_ws(page.locator(rows).first.inner_text())
    if page.locator(rows).count() != 1 or not all(w in text for w in (first, "2 Nov 2026", "Very careful", "Go back? Yes", secret)):
        problems.append(f"diary: the new visit reads {text!r}")
    saved = stored(page, "gf-diary")
    if len(saved) != 1 or {k: saved[0][k] for k in ("date", "place", "care", "back", "note")} != {"date": "2026-11-02", "place": first, "care": "very", "back": "yes", "note": secret}:
        problems.append(f"diary: what was kept is {saved}")
    # 2. edit it: a second tap on a chosen answer takes it back
    page.locator(rows).first.click()
    page.wait_for_selector("#diary[open]")
    if page.locator('#diary [data-care="very"]').get_attribute("aria-pressed") != "true" or page.locator("#diaryDelete").is_hidden():
        problems.append("diary: an edited visit should show what was chosen, and offer Delete")
    page.locator('#diary [data-care="very"]').click()
    page.locator('#diary [data-care="fairly"]').click()
    page.locator('#diary [data-back="yes"]').click()
    pressed = page.locator("#diary .chips [aria-pressed='true']").evaluate_all("(bs) => bs.map((b) => b.textContent)")
    if pressed != ["Fairly careful"]:
        problems.append(f"diary: the chosen answers read {pressed}")
    page.locator("#diarySave").click()
    page.wait_for_selector("#diary:not([open])", state="attached")
    text = norm_ws(page.locator(rows).first.inner_text())
    if page.locator(rows).count() != 1 or "Fairly careful" not in text or "Go back?" in text:
        problems.append(f"diary: the edited visit reads {text!r}")
    # 3. never anywhere else: the favourites link and the error details leave it out
    page.evaluate("""() => { window.__out = []; Object.defineProperty(navigator, 'share', { value: async (d) => { window.__out.push(d); }, configurable: true });
        Object.defineProperty(navigator, 'clipboard', { value: { writeText: async (t) => { window.__out.push({ text: t }); } }, configurable: true }); }""")
    open_settings(page)
    page.locator("#copyDetails").click()
    page.wait_for_timeout(200)
    out = json.dumps(page.evaluate("window.__out"))
    if "Treat Temple, app version" not in out or secret in out:
        problems.append("diary: the error details were not copied, or hold the diary")
    ctx.close()
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    ctx.add_init_script(SHARE_MOCK + f"localStorage.setItem('gf-selected', 'all'); localStorage.setItem('gf-diary', JSON.stringify([{{id: 'a', date: '2026-11-02', place: 'X', care: 'very', back: 'yes', note: '{secret}'}}]));"
                        f"localStorage.setItem('gf-notes', JSON.stringify({{'k|s|n': 'plain note'}})); localStorage.setItem('gf-favourites', JSON.stringify(['city:{abroad}|x']));")
    page = ctx.new_page()
    page.goto(base + "#saved")
    page.wait_for_selector("#diaryList .pick-opt")
    page.locator("#list [data-sharefavs]").first.click()
    page.wait_for_timeout(200)
    url = (page.evaluate("window.__shared") or {}).get("url", "")
    code = url.split("#favs=", 1)[-1]
    body = base64.urlsafe_b64decode(code + "=" * (-len(code) % 4)).decode("utf-8", "replace") if "#favs=" in url else ""
    if "#favs=" not in url or secret in body or secret in url or "diary" in body.lower():
        problems.append(f"diary: the favourites link {url[:70]!r} should hold none of the diary: {body[:120]!r}")
    ctx.close()

    # 4. back it up (a download where there is no share sheet, the share sheet where there is), delete, restore
    ctx = browser.new_context(color_scheme="light", accept_downloads=True, **IPHONE)
    ctx.add_init_script("Object.defineProperty(navigator, 'canShare', { value: undefined }); Object.defineProperty(navigator, 'share', { value: undefined });"
                        "if (!localStorage.getItem('gf-diary')) localStorage.setItem('gf-diary', JSON.stringify([{id: 'a', date: '2026-11-02', place: 'Somewhere', care: 'very', back: 'yes', note: 'Asked for clean tongs'}, {id: 'b', date: '2026-12-01', place: 'Elsewhere', care: '', back: 'maybe', note: ''}]));")
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(f"page error: {e}"))
    page.on("console", lambda m: errors.append(f"console {m.type}: {m.text}") if m.type in ("error", "warning") else None)
    page.goto(base + "#saved")
    page.wait_for_selector(rows)
    if "Not backed up yet" not in page.locator("#diaryBacked").inner_text():
        problems.append(f"diary: before a backup it should say so: {page.locator('#diaryBacked').inner_text()!r}")
    order = page.locator(rows).evaluate_all("(bs) => bs.map((b) => b.querySelector('b').textContent)")
    if order != ["Elsewhere", "Somewhere"]:
        problems.append(f"diary: newest visit first expected, got {order}")
    with page.expect_download() as dl:
        page.locator("#diaryBackup").click()
    path = dl.value.path()
    fname = dl.value.suggested_filename
    backup = json.loads(open(path, encoding="utf-8").read())
    if not re.fullmatch(r"treat-temple-diary-\d{4}-\d{2}-\d{2}\.json", fname) or backup.get("app") != "treat-temple-diary" or len(backup.get("entries", [])) != 2:
        problems.append(f"diary: the backup file {fname!r} holds {str(backup)[:100]}")
    page.wait_for_selector("#diaryBacked:has-text('Last backed up')")
    if page.evaluate("localStorage.getItem('gf-diary-backup')") != here_of(page):
        problems.append("diary: the date of the backup wasn't kept")
    raw = open(path, "rb").read()
    # delete both, then restore from the file
    for _ in range(2):
        page.locator(rows).first.click()
        page.wait_for_selector("#diary[open]")
        page.locator("#diaryDelete").click()
        if page.locator("#diaryDelete").inner_text() != "Delete it?" or not page.evaluate("document.getElementById('diary').open"):
            problems.append("diary: Delete should ask a second time before it deletes")
        page.locator("#diaryDelete").click()
        page.wait_for_selector("#diary:not([open])", state="attached")
    if page.locator(rows).count() != 0 or stored(page, "gf-diary") != []:
        problems.append("diary: Delete didn't remove the visits")
    page.set_input_files("#diaryFile", files=[{"name": fname, "mimeType": "application/json", "buffer": raw}])
    page.wait_for_selector(rows)
    if page.locator(rows).count() != 2 or "Added 2 visits" not in toast_text(page):
        problems.append(f"diary: restoring should bring both back: {page.locator(rows).count()}, {toast_text(page)!r}")
    page.set_input_files("#diaryFile", files=[{"name": fname, "mimeType": "application/json", "buffer": raw}])
    page.wait_for_timeout(400)
    if page.locator(rows).count() != 2 or "2 already here" not in toast_text(page):
        problems.append(f"diary: restoring the same file again should add nothing: {toast_text(page)!r}")
    page.set_input_files("#diaryFile", files=[{"name": "x.json", "mimeType": "application/json", "buffer": b'{"hello": 1}'}])
    page.wait_for_timeout(400)
    if "isn't a diary backup" not in toast_text(page) or page.locator(rows).count() != 2:
        problems.append(f"diary: a file that isn't a backup should be refused: {toast_text(page)!r}")
    # a file is data: markup in it shows as words, a damaged entry is skipped, a changed copy of a visit already here is ignored
    evil = {"app": "treat-temple-diary", "v": 1, "saved": "x", "entries": [
        {"id": "e1", "date": "2026-10-01", "place": "<img src=x onerror=alert(1)>", "care": "<b>", "back": "yes", "note": "<script>alert(1)</script>"},
        {"id": "e2", "date": "not a date", "place": "Bad"}, {"id": "a", "date": "2026-01-01", "place": "Changed", "care": "not"}, 7]}
    page.set_input_files("#diaryFile", files=[{"name": "e.json", "mimeType": "application/json", "buffer": json.dumps(evil).encode()}])
    page.wait_for_timeout(400)
    if page.locator("#diaryList img[onerror], #diaryList script, #diaryList b b").count() or "<img src=x" not in page.locator("#diaryList").inner_text():
        problems.append("diary: text from a file should show as words and run nothing")
    if not toast_text(page).startswith("Added 1 visit, 1 already here, 2 skipped"):
        problems.append(f"diary: the restore summary reads {toast_text(page)!r}")
    problems += [f"diary: {e}" for e in errors]
    ctx.close()

    # the share sheet where the phone has one: the file goes to it
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    ctx.add_init_script("window.__got = null; Object.defineProperty(navigator, 'canShare', { value: () => true });"
                        "Object.defineProperty(navigator, 'share', { value: async (d) => { window.__got = { n: d.files[0].name, t: await d.files[0].text() }; } });"
                        "localStorage.setItem('gf-diary', JSON.stringify([{id: 'a', date: '2026-11-02', place: 'Somewhere', care: 'very', back: 'yes', note: ''}]));")
    page = ctx.new_page()
    page.goto(base + "#saved")
    page.wait_for_selector(rows)
    page.locator("#diaryBackup").click()
    page.wait_for_timeout(300)
    got = page.evaluate("window.__got")
    if not got or json.loads(got["t"]).get("app") != "treat-temple-diary" or not got["n"].endswith(".json"):
        problems.append(f"diary: the share sheet should be offered the backup file: {got}")
    ctx.close()

    # damaged saved data: opened without a word, as an empty diary
    for bad in ("{not json", "[null, 3, {\"id\": \"x\"}]", "\"text\""):
        ctx, page, errors = visit(browser, base + "#saved", init=f"localStorage.setItem('gf-diary', {json.dumps(bad)}); localStorage.setItem('gf-trips', {json.dumps(bad)});", wait="#diaryList .pick-note")
        if page.locator(rows).count() or errors or page.locator("#savedTripsPart").is_visible():
            problems.append(f"diary: damaged saved data {bad!r} should open as an empty diary and no packs: {errors[:2]}")
        ctx.close()

    # 5. trip pack: keep a city, see it on Saved, remove it
    ctx, page, errors = visit(browser, base + "#" + abroad, wait=CITY_READY)
    btn = page.locator("#cityFoot [data-trip]")
    if norm_ws(btn.inner_text()) != f"Keep {name} for the trip":
        problems.append(f"trip pack: the button reads {btn.inner_text()!r}")
    btn.click()
    page.wait_for_timeout(200)
    pack = stored(page, "gf-trips")
    if list(pack or {}) != [abroad] or pack[abroad]["city"]["places"] != cities[abroad]["places"] or pack[abroad]["saved"] != here_of(page) or not pack[abroad]["card"]:
        problems.append(f"trip pack: what was kept is {str(pack)[:160]}")
    if norm_ws(btn.inner_text()) != f"Remove the {name} trip pack" or "kept for the trip" not in toast_text(page):
        problems.append(f"trip pack: after keeping, the button reads {btn.inner_text()!r}, the notice {toast_text(page)!r}")
    tab(page, "saved").click()
    page.wait_for_selector("#savedTrips .pick-opt")
    line = norm_ws(page.locator("#savedTrips .pick-opt").first.inner_text())
    if not all(w in line for w in (name, "checked", "card", "tips", "kept")) or "OpenStreetMap" not in page.locator("#savedTripsPart").inner_text():
        problems.append(f"trip pack: Saved lists {line!r}")
    page.locator("#savedTrips [data-trip]").click()
    page.wait_for_timeout(200)
    if page.locator("#savedTripsPart").is_visible() or stored(page, "gf-trips") != {}:
        problems.append("trip pack: Remove should take the pack away")
    problems += [f"trip pack: {e}" for e in errors]
    ctx.close()

    # 6. the live list has lost the city: it opens from its pack, with its card, and says so
    held = {abroad: {"saved": "2026-11-10", "city": cities[abroad], "card": {"language": "Test", "intro": "x", "card": []}}}
    ctx = browser.new_context(color_scheme="light", service_workers="block", **IPHONE)
    ctx.add_init_script("if (!sessionStorage.getItem('once')) { sessionStorage.setItem('once', '1'); localStorage.setItem('gf-trips', " + json.dumps(json.dumps(held)) + "); }")
    ctx.route("**/cities.json", lambda route, request: route.fulfill(status=200, content_type="application/json", body=json.dumps({k: v for k, v in cities.items() if k != abroad})))
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(f"page error: {e}"))
    page.goto(base + "#" + abroad)
    page.wait_for_selector(CITY_READY)
    if page.locator("#cityList .row").count() != len(cities[abroad]["places"]):
        problems.append("trip pack: a kept city should open from its pack when the live list has lost it")
    if norm_ws(page.locator("#cityFoot [data-trip]").inner_text()) != f"Remove the {name} trip pack":
        problems.append("trip pack: a city opened from its pack should offer to remove it")
    if "trip pack, kept" not in page.locator("#cityStale").inner_text() or page.locator("#cityStale").is_hidden():
        problems.append("trip pack: a city opened from its pack should say it is a kept copy, no longer on the list")
    page.locator(SEARCH_BOX).fill("a")
    page.wait_for_timeout(400)
    if not page.locator("#cityStale").is_visible():
        problems.append("trip pack: the kept-copy warning should stay while searching")
    page.locator(SEARCH_BOX).fill("")
    page.locator(CHIPS["section"]).first.click()
    page.wait_for_timeout(300)
    if not page.locator("#cityStale").is_visible():
        problems.append("trip pack: the kept-copy warning should stay with a section chosen")
    open_places(page, "intl")
    if places_row(page, abroad).count():
        problems.append("trip pack: a city the live list has lost should not be listed under Places")
    page.goto(base + "#" + abroad)
    page.wait_for_selector(CITY_READY)
    tab(page, "saved").click()
    page.wait_for_selector("#savedTrips .pick-opt")
    if "no longer on the live list" not in page.locator("#savedTrips").inner_text():
        problems.append("trip pack: Saved should say a pack's city has left the live list")
    page.locator("#savedTrips .pick-opt").first.click()
    page.wait_for_selector(CITY_READY)
    page.locator("#cityFoot [data-trip]").click()
    page.wait_for_timeout(500)
    if page.evaluate("document.body.dataset.page") == "city" or stored(page, "gf-trips") != {}:
        problems.append("trip pack: removing a pack of a city the live list lost should leave the page")
    problems += [f"trip pack: {e}" for e in errors]
    ctx.close()

    # 7. offline, the map says its streets didn't come, and the pins are there
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    ctx.route("https://tile.openstreetmap.org/**", lambda route: route.abort())
    page = ctx.new_page()
    page.goto(base + "#" + abroad)
    page.wait_for_selector(CITY_READY)
    page.locator(CHIPS["map"]).click()
    page.wait_for_selector("#cityMap path.leaflet-interactive")
    page.wait_for_selector("#toast.show, #toast:not(:empty)")
    page.wait_for_timeout(500)
    if "streets couldn't load" not in toast_text(page):
        problems.append(f"offline map: the notice reads {toast_text(page)!r}")
    ctx.close()

    # 8. nothing sideways at 320px or the largest text, with long words, and a finger-sized target for every control
    long_entry = {"id": "L", "date": "2026-11-02", "place": "A" * 40 + " " + "Longplacenamewithoutbreaks" * 3, "care": "very", "back": "maybe", "note": "A long note " * 30}
    held = {abroad: {"saved": "2026-11-10", "city": cities[abroad], "card": None}}
    ctx, page, errors = visit(browser, base + "#saved", wait="#diaryList .pick-opt",
                              init=f"localStorage.setItem('gf-diary', {json.dumps(json.dumps([long_entry, dict(long_entry, id='M', place='Short')]))}); localStorage.setItem('gf-trips', {json.dumps(json.dumps(held))});")
    add_css(page, WIDE_FONT)
    for width, px in ((320, 0), (393, 40)):
        page.set_viewport_size({"width": width, "height": 800})
        big = add_css(page, f"html {{ font-size: {px}px !important; }}") if px else None
        page.wait_for_timeout(300)
        wide = page.evaluate(WIDE_JS)
        small = page.evaluate("""() => ['#diaryAdd', '#diaryBackup', '#diaryRestore', '#diaryList .pick-opt', '#savedTrips .pick-opt', '#savedTrips [data-trip]']
            .flatMap((s) => [...document.querySelectorAll(s)]).filter((e) => e.getBoundingClientRect().height < 44).map((e) => e.id || e.className)""")
        if wide or small:
            problems.append(f"diary: Saved at {width}px with {px or 'normal'} text runs sideways {wide} or has small targets {small}")
        page.locator("#diaryAdd").click()
        page.wait_for_selector("#diary[open]")
        sheet = page.evaluate("""() => { const d = document.getElementById('diary'), w = d.clientWidth;
            return { side: d.scrollWidth > w + 1, small: [...d.querySelectorAll('button, input, textarea')].filter((e) => e.getBoundingClientRect().width && e.getBoundingClientRect().height < 44).map((e) => e.id || e.dataset.care || e.dataset.back) }; }""")
        if sheet["side"] or sheet["small"]:
            problems.append(f"diary: the sheet at {width}px with {px or 'normal'} text runs sideways or has small targets: {sheet}")
        page.locator("#diary .sheet-head .link-btn").click()
        page.wait_for_selector("#diary:not([open])", state="attached")
        if big:
            big.remove()
    problems += [f"diary: {e}" for e in errors]
    ctx.close()
    print("diary and trip pack: add, edit, delete; backup and restore; kept out of the favourites link and error details; a kept city opens from its pack")
    return problems


def here_of(page):
    return page.evaluate("() => { const d = new Date(); return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0'); }")


def check_damaged_and_full_storage(env):
    """What's kept on the phone can be damaged, or the phone can be full. A damaged value never stops the app: every page
    still opens (each pass damages every saved key at once). And with no room, nothing says it was saved when it wasn't."""
    base, browser, ids, cities = env.base, env.browser, env.ids, env.cities
    problems = []
    rid, cid = ids[0], next(c for c in cities if cities[c]["places"])
    keys = sorted(set(re.findall(r'"(gf-[a-z0-9-]+)"', (SITE / "app.js").read_text(encoding="utf-8"))) - {"gf-drinks", "gf-github-key"})
    bads = ["{", "null", "[]", "{}", '"x"', "5", '[null, 1, {"x": 1}]', json.dumps({rid: 5, cid: 5}), json.dumps({rid: {"x": 1}, cid: {"x": 1}}), json.dumps({"restaurants": [{"id": rid}]}), json.dumps({cid: {"places": []}}),
            json.dumps({rid: {"source": "x", "items": [1], "avoid": 5}})]
    for bad in bads:
        ctx = browser.new_context(color_scheme="light", service_workers="block", **IPHONE)
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        for where, ready in (("", "#canHome a"), (f"#{rid}", "#list .row"), ("#saved", "#diaryList > *"), (f"#{cid}", "#cityList .row"), ("#places", "#pickList .pick-opt"), ("#settings", "#errorCount")):
            page.goto(base + "whatsnew.json")  # every key damaged again before each page: an opened page may have mended some
            page.evaluate("([ks, v]) => ks.forEach((k) => localStorage.setItem(k, v))", [keys, bad])
            page.goto(base + where)
            try:
                page.wait_for_selector(ready, timeout=5000, state="attached")
            except Exception:
                errors.append("never drew")
            if errors:
                problems.append(f"damaged storage: with {bad!r} saved, {where or 'Home'} fails: {errors[:2]}")
                errors.clear()
        ctx.close()

    # no room: a favourite and a note say so, and neither is shown as kept
    ctx, page, errors = visit(browser, base + f"#{rid}", init="localStorage.setItem('gf-intro-seen', JSON.stringify(['menus']));", wait="#list .row")
    page.evaluate("() => { Storage.prototype.setItem = () => { throw new DOMException('full', 'QuotaExceededError'); }; }")
    row = page.locator("#list details.row", has=page.locator(".fav-btn")).first
    row.locator("summary").click()
    row.locator(".fav-btn").click()
    page.wait_for_timeout(350)
    said, btn = norm_ws(page.locator("#toast").inner_text()), row.locator(".fav-btn")
    if "Couldn't save" not in said or btn.get_attribute("aria-pressed") != "false" or row.locator(".star").count():
        problems.append(f"full storage: a favourite that wasn't saved reads {btn.inner_text()!r}, with the notice {said!r}")
    page.evaluate("document.getElementById('toast').textContent = ''")
    row.locator("textarea[data-note]").fill("Ask for a clean jug")
    page.wait_for_timeout(800)
    said = norm_ws(page.locator("#toast").inner_text())
    if "Couldn't save" not in said or row.locator(".note-mark").count() or row.locator("textarea[data-note]").input_value() != "Ask for a clean jug":
        problems.append(f"full storage: a note that wasn't saved is marked as kept, or its words went; the notice: {said!r}")
    problems += [f"full storage: {e}" for e in errors]
    ctx.close()
    # favourites from a link, with no room: the sheet stays and nothing says they were added
    item = next(i for i in menu_of(rid)["items"] if not i.get("role"))
    code = base64.urlsafe_b64encode(json.dumps({"v": 2, "f": [f"{rid}|{item['section']}|{item['name']}"], "n": {}}).encode()).decode().rstrip("=")
    ctx, page, errors = visit(browser, base + "#favs=" + code, wait="#favImportAdd")
    page.evaluate("() => { Storage.prototype.setItem = () => { throw new DOMException('full', 'QuotaExceededError'); }; }")
    page.locator("#favImportAdd").click()
    page.wait_for_timeout(350)
    said = norm_ws(page.locator("#toast").inner_text())
    if "Couldn't save" not in said or "Added" in said:
        problems.append(f"full storage: favourites from a link that weren't saved say {said!r}")
    ctx.close()

    # a visit and a usual order, each saved twice over with no room: neither is listed, and nothing says it was kept
    ctx, page, errors = visit(browser, base + "#saved", wait="#diaryAdd")
    page.evaluate("() => { Storage.prototype.setItem = () => { throw new DOMException('full', 'QuotaExceededError'); }; }")
    page.locator("#diaryAdd").click()
    page.fill("#diaryPlace", "A cafe")
    for _ in range(2):
        page.locator("#diarySave").click()
        page.wait_for_timeout(350)
    said = norm_ws(page.locator("#toast").inner_text())
    page.locator("#diaryCancel").click()
    tab(page, "home").click()
    tab(page, "saved").click()
    page.wait_for_selector("#diaryList > *")
    if "Couldn't save" not in said or page.locator("#diaryList [data-diary]").count():
        problems.append(f"full storage: a visit that wasn't saved is listed, or the notice says {said!r}")
    ctx.close()
    ctx, page, errors = visit(browser, base + f"#{rid}", init="localStorage.setItem('gf-intro-seen', JSON.stringify(['menus']));", wait="#list .row")
    row = page.locator("#list details.row", has=page.locator(".order-btn")).first
    row.locator("summary").click()
    row.locator(".order-btn").click()
    page.evaluate("() => { Storage.prototype.setItem = () => { throw new DOMException('full', 'QuotaExceededError'); }; }")
    page.evaluate("document.querySelector('[data-order-open]').click()")
    page.locator("#usualName").fill("Monday")
    for _ in range(2):
        page.locator("[data-usual-save]").click()
        page.wait_for_timeout(350)
    said = norm_ws(page.locator("#toast").inner_text())
    page.goto(base + "#home")
    page.wait_for_timeout(300)
    if "Couldn't save" not in said or page.locator("#usuals .usual").count():
        problems.append(f"full storage: a usual order that wasn't saved is listed, or the notice says {said!r}")
    ctx.close()

    # a place not confirmed open is never the Open near me chip, even when it's the nearest with hours
    place = next(((c, p) for c in cities for p in cities[c]["places"] if len(cities[c]["places"]) >= 4 and p["status"] != "confirmed" and any(l.get("hours") for l in p["locations"])), None)
    if place:
        c, p = place
        at = next(l for l in p["locations"] if l.get("hours"))
        ctx = browser.new_context(color_scheme="light", geolocation={"latitude": at["lat"], "longitude": at["lon"]}, permissions=["geolocation"], **IPHONE)
        ctx.add_init_script("localStorage.setItem('gf-near-auto', 'on'); localStorage.setItem('gf-near-granted', '1');")
        page = ctx.new_page()
        page.clock.set_fixed_time("2026-11-03T12:00:00+01:00")  # a Tuesday at midday
        page.goto(base + f"#{c}")
        page.wait_for_selector("#cityList .row")
        page.wait_for_selector("#chips [data-nearopen]:has-text('Open near:')", timeout=10000)
        words = page.locator("#chips [data-nearopen]").inner_text()
        if p["name"] in words:
            problems.append(f"{c}: the chip says {words!r}, a place not confirmed open")
        ctx.close()
    print(f"damaged and full storage: {len(keys)} saved keys damaged {len(bads)} ways, every page opens; with no room, a favourite, a note and a link say so")
    return problems


def check_logos(env):
    base, index, browser = env.base, env.index, env.browser
    problems = []
    # logos: each restaurant's own mark under Places and in the title, a lettered badge where there's none
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    ctx.add_init_script("localStorage.setItem('gf-selected', 'all')")
    page = ctx.new_page()
    page.goto(base + "#all")
    page.wait_for_selector("#list .row")
    open_places(page)
    page.wait_for_timeout(500)
    marks = page.evaluate("""() => [...document.querySelectorAll('#pickList a.pick-opt')].map((b) => {
        const w = b.querySelector('.logo-wrap'), img = w && w.querySelector('img');
        return { id: b.hash.slice(1), wrap: !!w, img: !!img, loaded: !!img && img.complete && img.naturalWidth > 0, badge: w && w.querySelector('.mono') && getComputedStyle(w.querySelector('.mono')).display !== 'none' };
    })""")
    with_logo = {r["id"] for r in index["restaurants"] if r.get("logo")}
    for m in marks:
        if not m["wrap"]:
            problems.append(f"Places: {m['id']} has no mark")
        elif m["id"] in with_logo and not m["loaded"]:
            problems.append(f"Places: {m['id']}'s logo didn't load")
        elif m["id"] not in with_logo and m["id"] != "all" and not m["badge"]:
            problems.append(f"Places: {m['id']} has no logo and no lettered badge")
    page.goto(base + f"#{sorted(with_logo)[0]}")
    page.wait_for_selector("#list .row")
    if not page.evaluate("(() => { const i = document.querySelector('#pageLogo .logo-wrap img'); return i && i.complete && i.naturalWidth > 0; })()"):
        problems.append("the title doesn't show the chosen restaurant's logo")
    print(f"logos: {len(with_logo)} restaurants with their own mark, {len(marks) - 1 - len(with_logo)} with a lettered badge; title shows the logo")
    ctx.close()
    return problems


def check_wording(env):
    base, ids, cities, browser = env.base, env.ids, env.cities, env.browser
    problems = []
    # wording: the app never calls anything gluten free in its own voice (CLAUDE.md), on any page, sheet or list
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    ctx.add_init_script("localStorage.setItem('gf-selected', 'all')")
    page = ctx.new_page()
    found = set()
    for url in ["#home", "#places", "#saved", "#settings", "#all"] + [f"#{rid}" for rid in ids] + [f"#{c}" for c in cities]:
        page.goto(base + url)
        page.wait_for_selector("#sources:not(:empty)", state="attached")  # the menus are here
        page.wait_for_selector(CITY_READY if url[1:] in cities else "main")
        if url == "#places":  # each section has its own words
            for s in ("ukcity", "intl"):
                go_section(page, s)
                found |= set(page.evaluate(WORDING_JS))
        elif url == "#all" or url[1:] in ids:  # the warnings are only filled in once opened, and the order builder, with its own words for this restaurant
            page.wait_for_selector("#list .row")
            if url == "#all":
                page.locator("#openWarnings:visible, #openStrip:visible").first.click()
            else:
                open_order(page)
            found |= set(page.evaluate(WORDING_JS))
            page.keyboard.press("Escape")
        found |= set(page.evaluate(WORDING_JS))
    problems += [f"calls something gluten free in the app's own voice: {s!r}" for s in sorted(found)]
    print(f"wording: {len(found)} sentences say gluten free without saying whose claim it is")
    ctx.close()
    return problems


def check_u1_content_first(env):
    base, ids, cities, browser = env.base, env.ids, env.cities, env.browser
    problems = []
    # U1, content first: the first menu page ever opened shows the certified-or-not card (and the first tip) in full;
    # after that, and on every other restaurant's first visit, it's one line, the menu starts in the top half of the
    # screen with at least four items showing (an out-of-date banner, kept in full on its own restaurant's page, may
    # push it down by its own height), and every folded word is in the sheet
    half = IPHONE["viewport"]["height"] / 2
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    ctx.add_init_script("localStorage.setItem('gf-selected', 'all')")
    page = ctx.new_page()
    found = set()
    norm_ws = lambda s: " ".join(s.split())
    for url in ["#all"] + [f"#{rid}" for rid in ids] + [f"#{c}" for c in cities]:
        where = url[1:]
        in_city = where in cities
        page.goto(base + url)
        if in_city:
            page.reload()  # a hash change keeps the last city's folds open
        page.wait_for_selector(CITY_READY if in_city else "#list .row")
        if not in_city:
            if where == "all":  # the first menu page ever: the card in full, with at most one tip above it
                if not page.locator("#certNote").is_visible() or page.locator("#openStrip").is_visible() or page.locator("#tips > div").count() > 1:
                    problems.append(f"{where}: the first menu page doesn't show the full card with at most one tip")
                page.reload()  # the second visit: folded
                page.wait_for_selector("#list .row")
            if page.locator("#certNote").is_visible() or page.locator("#tips").is_visible() or not page.locator("#openStrip").is_visible():
                problems.append(f"{where}: the card and tips don't fold into one line (on a restaurant's first visit too)")
            if where == "all" and page.locator("#stale").is_visible():
                problems.append("all restaurants: an out-of-date guide shows as a banner, not in the folded line")
        page.wait_for_timeout(300)
        m = page.evaluate(FIRST_SCREEN_JS, "#cityList" if in_city else "#list")
        # and again in a wide font: the iPhone's font isn't the test machine's, so the layout needs room to spare
        wide = add_css(page, '* { font-family: Verdana, "DejaVu Sans", sans-serif !important; }')
        page.wait_for_timeout(200)
        mw = page.evaluate(FIRST_SCREEN_JS, "#cityList" if in_city else "#list")
        wide.remove()
        for label, mm in (("", m), (" in a wide font", mw)):
            want = min(4, len(cities[url[1:]]["places"])) if in_city else 4  # a city may list fewer places
            if mm["top"] > half + mm["stale"] or mm["rows"] < want:
                problems.append(f"{where}{label}: the menu starts at {mm['top']}pt with {mm['rows']} items on the first screen "
                                f"(wanted the top half, {half:.0f}pt{' plus the out-of-date banner' if mm['stale'] else ''}, and 4 or more)")
        found |= set(page.evaluate(WORDING_JS))
        if in_city:
            if cities[url[1:]].get("group") != "uk" and not chip(page, "card").count():  # a UK city needs no card
                problems.append(f"{where}: no coeliac card chip")
            if page.locator("#cityStrip").is_visible():  # after the first visit the introduction is folded (E11): open it
                page.locator("#cityStrip").click()
            page.locator(".city-intro .more summary").last.click()
            if not page.locator("#cityTips").is_visible() or not page.locator("#cityTips > div").count():
                problems.append(f"{where}: Before you go doesn't open to the tips")
            continue
        built = json.loads((SITE / "data" / "r" / f"{where}.json").read_text(encoding="utf-8")) if where != "all" else None
        strip = page.locator("#openStrip").inner_text()
        if built and built.get("headline") and built["headline"] not in strip:
            problems.append(f"{where}: the folded line {strip!r} doesn't lead with its headline {built['headline']!r}")
        page.locator("#openStrip").click()
        page.wait_for_selector("#warnings[open]")
        sheet = norm_ws(page.locator("#warnBody").inner_text())
        missing = [t for t in (built or {}).get("tips", []) if norm_ws(t) not in sheet]
        if missing or "No gluten listed" not in sheet or "Kitchen not checked" not in sheet:
            problems.append(f"{where}: the Tips and warnings sheet is missing {missing or 'the certified-or-not wording'}")
        page.keyboard.press("Escape")
    problems += [f"calls something gluten free in the app's own voice (folded pages): {s!r}" for s in sorted(found)]
    # "Got it" folds the card straight away on a first visit
    page.goto(base + f"#{ids[0]}")
    page.wait_for_selector("#list .row")
    page.evaluate("localStorage.removeItem('gf-intro-seen')")  # forget every visit, so the reload is a first visit
    page.reload()
    page.wait_for_selector("#list .row")
    page.locator("#introDone").click()
    if page.locator("#certNote").is_visible() or not page.locator("#openStrip").is_visible():
        problems.append(f"{ids[0]}: Got it doesn't fold the card")
    print(f"content first: pages fold after their first visit, menus start in the top half ({half:.0f}pt), sheet has every tip")
    ctx.close()
    return problems


def check_u14(env):
    base, ids, browser = env.base, env.ids, env.browser
    problems = []
    # U14: an item the app decided for itself (the guide wasn't plain) says how, on the item and in the sheet;
    # Settings has no separate list of notes
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    page = ctx.new_page()
    shown = 0
    for rid in ids:
        built = menu_of(rid)
        noted = [(i, "#list") for i in built["items"] if i.get("decided")] + [(a, "#avoid") for a in built["avoid"] if a.get("decided")]
        if not noted:
            continue
        page.goto(base + f"#{rid}")
        page.wait_for_selector("#list .row")
        for i, where in noted:
            search_for(page, i["name"])
            page.wait_for_timeout(200)
            row = page.locator(f"{where} .row", has=page.locator(".nm", has_text=i["name"])).first
            if not row.count():
                problems.append(f"{rid}: {i['name']!r} (noted) isn't listed")
                continue
            row.locator("summary").click()
            if norm_ws(i["decided"]) not in norm_ws(row.locator(".detail").inner_text()):
                problems.append(f"{rid}: {i['name']!r} doesn't say how the app decided it")
            shown += 1
        search_for(page, "")
        page.evaluate("window.scrollTo(0, 0)")
        page.locator("#openStrip:visible, #openWarnings:visible").first.click()  # folded or not
        page.wait_for_selector("#warnings[open]")
        if "How the app decided some items" not in page.locator("#warnBody").text_content():  # not inner_text: h4s are in capitals
            problems.append(f"{rid}: the sheet doesn't list how the app decided some items")
        page.keyboard.press("Escape")
    open_settings(page)
    if re.search(r"classified from ingredients|Notes from the last update", page.locator("#info").inner_text()):
        problems.append("Settings still has the separate list of reading notes")
    print(f"how items were decided: {shown} items say so on the item and in the sheet; none left in Settings")
    ctx.close()
    return problems


def check_u2_and_u3(env):
    base, ids, browser = env.base, env.ids, env.browser
    problems = []
    # U2 and U3: each tag is on its own line under the name and never wraps, and the three status buttons are one even row
    tags_js = """(sel) => [...document.querySelectorAll(sel)].filter((t) => t.offsetParent).map((t) => {
        const nm = t.closest('.nm'), r = t.getBoundingClientRect(), n = nm.getBoundingClientRect();
        const lh = parseFloat(getComputedStyle(t).lineHeight) || 16;
        return { text: t.textContent, lines: Math.round((r.height - 6) / lh), under: (t.parentElement === nm || t.parentElement.matches('.nm > .tag-line')) && r.top >= n.top + 10, wide: r.right > n.right + 1 };
    })"""
    status_js = """() => [...document.querySelectorAll('#status button')].map((b) => {
        const r = b.getBoundingClientRect(), d = b.querySelector('.dot').getBoundingClientRect(), c = b.querySelector('.cnt').getBoundingClientRect();
        return { h: Math.round(r.height), dot: Math.round(d.top), cnt: Math.round(c.top) };
    })"""
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    ctx.add_init_script("localStorage.setItem('gf-selected', 'all')")
    page = ctx.new_page()
    checked_tags = 0
    accredited = [r for r in ids if any("accredit" in n["text"].lower() for n in menu_of(r)["notices"] if n["kind"] == "accreditation")]
    for url in ["#all"] + [f"#{rid}" for rid in ids]:
        where = url[1:]
        page.goto(base + url)
        page.wait_for_selector("#list .row")
        page.evaluate("document.getElementById('avoidWrap').open = true")  # the Avoid list is folded until wanted
        for label, css in (("", None), (" in a wide font", '* { font-family: Verdana, "DejaVu Sans", sans-serif !important; }')):
            style = add_css(page, css) if css else None
            page.wait_for_timeout(150)
            found = page.evaluate(tags_js, "#list .row .tag, #avoid .row .tag")
            checked_tags += len(found)
            bad = [t for t in found if t["lines"] > 1 or not t["under"] or t["wide"]]
            if bad:
                problems.append(f"{where}{label}: {len(bad)} tags wrap or aren't under the name, such as {bad[0]['text']!r}")
            missing = page.evaluate(KITCHEN_JS, ["#list .row", accredited])
            if missing:
                problems.append(f"{where}{label}: {len(missing)} rows are wrong about the kitchen, such as {missing[0]}")
            page.evaluate("document.getElementById('filters').showModal()")  # the status buttons are in the Filter sheet
            buttons = page.evaluate(status_js)
            page.evaluate("document.getElementById('filters').close()")
            hs, dots, cnts = [b["h"] for b in buttons], {b["dot"] for b in buttons}, {b["cnt"] for b in buttons}
            # two when "Needs a change" has nothing in it (it isn't shown); the dot sits beside the count, each in a line
            if len(buttons) not in (2, 3) or max(hs) - min(hs) > 1 or max(hs) > 64 or len(dots) > 1 or len(cnts) > 1:
                problems.append(f"{where}{label}: the status buttons aren't one even row (heights {hs}, dots at {sorted(dots)}, counts at {sorted(cnts)})")
            if style:
                style.remove()
    print(f"tags and status buttons: {checked_tags} tags each on one line under their name; status buttons even")
    ctx.close()
    return problems


def check_u4_and_u5(env):
    """An out-of-date guide is a tag under Places, a line on Home, a few words in All's folded line and the full banner on
    its own page. The header is light: a title, a full-width search box and one row of controls; checking for new menus
    and sharing the app are in Settings, and each menu page shares itself from its foot."""
    base, browser = env.base, env.browser
    problems = []
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    ctx.add_init_script("Object.defineProperty(navigator, 'share', { value: undefined })")  # no share sheet: the link is copied
    page = ctx.new_page()
    page.goto(base + "#all")
    page.wait_for_selector("#list .row")
    page.reload()  # the second visit: the card folded into its line
    page.wait_for_selector("#list .row")
    today = time.strftime("%Y-%m-%d")
    stale_ids = [r["id"] for r in env.index["restaurants"] if (r.get("guide") or {}).get("validUntil", "9") < today]
    if stale_ids:
        if page.locator("#stale").is_visible():
            problems.append("all restaurants: an out-of-date guide shows as a banner")
        if "may be out of date" not in page.locator("#stripText").inner_text():
            problems.append("all restaurants: the folded line doesn't say a guide may be out of date")
        open_places(page, "uk")
        if any("Out of date" not in places_row(page, rid).inner_text() for rid in stale_ids):
            problems.append(f"Places: {stale_ids} aren't all tagged Out of date")
        tab(page, "home").click()
        # a search on Home mixes every menu, with that line stepped aside: the menu's own heading says it there
        search_for(page, next(i["name"] for i in menu_of(stale_ids[0])["items"] if not i.get("role")))
        head = page.locator("#list .rest-h", has_text=next(r["name"] for r in env.index["restaurants"] if r["id"] == stale_ids[0]))
        if "Out of date" not in head.first.inner_text():
            problems.append(f"{stale_ids[0]}: a search on Home lists its items with no word that its guide is out of date")
        search_for(page, "")
        page.locator("#stale .stale-line").click()  # Home's line opens its page or, for several guides, the chains
        if len(stale_ids) > 1:
            places_row(page, stale_ids[0]).click()
        page.wait_for_selector("#list .row")
        if "was due a check by" not in page.locator("#stale").inner_text() or page.evaluate("location.hash") != f"#{stale_ids[0]}":
            problems.append(f"{stale_ids[0]}: Home's line doesn't open its page with the full out-of-date banner")
    page.goto(base + "#all")
    page.wait_for_selector("#list .row")
    rows = page.evaluate("[...document.querySelector('.top').children].filter((e) => e.offsetParent).map((e) => e.id || e.className)")
    if rows != ["titlebar", "searchBox", "tools"]:
        problems.append(f"a menu's header rows are {rows}")
    search = page.locator(".search").bounding_box()
    if search["width"] < IPHONE["viewport"]["width"] - 40:
        problems.append(f"the search box is {search['width']:.0f}pt wide, not the full width")
    page.locator("#menuFoot [data-sharepage]").click()
    page.wait_for_selector("#toast.show")  # no share sheet in the test browser: the link is copied or shown
    open_settings(page)
    if not page.locator("#shareBtn").is_visible():
        problems.append("Settings has no Share this app")
    page.locator("#refreshBtn").click()
    page.wait_for_selector("#refreshBtn:not([disabled])")
    if not page.locator("#lastChecked").inner_text().startswith("Last checked today at"):
        problems.append(f"Settings: after Check for new menus it says {page.locator('#lastChecked').inner_text()!r}")
    print(f"header: title, search {search['width']:.0f}pt wide and one row of controls; {len(stale_ids)} out-of-date guides on Home, under Places and in All's folded line; refresh and share in Settings")
    ctx.close()
    return problems


def check_u6(env):
    """Settings is a page of headed sections, each with its control showing and its longer help folded; the install steps
    go once the app is on the Home Screen."""
    base, browser = env.base, env.browser
    problems = []
    for standalone in (False, True):
        ctx = browser.new_context(color_scheme="light", **IPHONE)
        if standalone:
            ctx.add_init_script("Object.defineProperty(navigator, 'standalone', { get: () => true })")
        page = ctx.new_page()
        page.goto(base + "#settings")
        page.wait_for_selector(SETTINGS_OPEN)
        page.wait_for_selector("#themes button")
        heads = [h for h in page.locator("#info h2").all_inner_texts() if h]
        want = ["Appearance", "New menus", "Location", "Favourites and notes", "Warnings", "Add a menu", "Good to know", "About"]
        if [h for h in heads if h in want] != want or page.locator("#info details[open]").count():
            problems.append(f"Settings: the sections are {heads}, expected {want} with their help folded")
        hidden = [b for b in ("#themes button", "#refreshBtn", "#nearAutoBtn", "#info [data-sharefavs]", "#openWarnings2", "#openUpload", "#whatsNewBtn", "#shareBtn", "#copyDetails")
                  if not page.locator(b).first.is_visible()]
        if hidden:
            problems.append(f"Settings: {hidden} aren't showing without opening a fold")
        page.evaluate("document.querySelectorAll('#info details').forEach((d) => { d.open = true; })")
        if page.locator("#installHelp").is_visible() == standalone:
            problems.append(f"Settings: the install steps are {'shown' if standalone else 'missing'} when the app is {'on the Home Screen' if standalone else 'in the browser'}")
        page.locator("#openWarnings2").click()
        page.wait_for_selector("#warnings[open]")
        ctx.close()
    print(f"settings: {len(want)} sections with their controls showing and help folded, install steps hidden on the Home Screen")
    return problems


def check_u8(env):
    base, index, browser = env.base, env.index, env.browser
    problems = []
    # U8: the guide's own warnings come cross-contact first, and every quote is still there word for word
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    page = ctx.new_page()
    page.goto(base + "#starbucks-uk")
    page.wait_for_selector("#list .row")
    page.locator("#openStrip:visible, #openWarnings:visible").first.click()
    page.wait_for_selector("#warnings[open]")
    labels = page.locator("#warnBody .w-label").all_text_contents()
    sb = menu_of("starbucks-uk")
    sheet = norm_ws(page.locator("#warnBody").text_content())
    # a guide prints an allergen update only in the seasons it has one, so that label may be absent; when it's there,
    # cross-contact still comes before it
    later = [x for x in ("Other allergen updates", "Recipes and ingredients", "What the guide covers", "Nutrition") if x in labels]
    if "Cross-contact" not in labels or not later or any(labels.index("Cross-contact") > labels.index(x) for x in later):
        problems.append(f"Starbucks warnings aren't cross-contact first: {labels}")
    lost = [n["text"] for n in sb["notices"] if norm_ws(n["text"]) not in sheet]
    if lost:
        problems.append(f"Starbucks warnings lost or changed quotes: {lost[:2]}")
    print(f"warnings order: {labels[:3]}; {len(sb['notices'])} quotes intact")
    ctx.close()
    return problems


def check_u9(env):
    base, ids, index, browser = env.base, env.ids, env.index, env.browser
    problems = []
    # U9: Places lists the last used restaurant first, then those with favourites, then A to Z; guide dates are month and year
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    ctx.add_init_script("localStorage.setItem('gf-last-restaurant', 'pret-uk'); "
                        "localStorage.setItem('gf-favourites', JSON.stringify(['starbucks-uk|S|N']))")
    page = ctx.new_page()
    page.goto(base + "#all")
    page.wait_for_selector("#list .row")
    open_places(page)
    order = page.evaluate("[...document.querySelectorAll('#pickList a.pick-opt')].map((a) => a.hash.slice(1))")
    names = {r["id"]: r["name"] for r in index["restaurants"]}
    rest = sorted((i for i in ids if i not in ("pret-uk", "starbucks-uk")), key=lambda i: names[i])
    if order != ["all", "pret-uk", "starbucks-uk"] + rest:
        problems.append(f"Places' order is {order}, expected last used, then favourites, then A to Z")
    lines = page.locator("#pickList .po-main span").all_text_contents()
    if any(re.search(r"\b\d{1,2} [A-Z][a-z]{2} \d{4}\b", t) for t in lines):
        problems.append(f"Places: a guide date still has the day in it: {[t for t in lines if re.search(r'[0-9] [A-Z][a-z]{2} [0-9]{4}', t)]}")
    if not any("Last used" in t for t in lines):
        problems.append("Places: the last used restaurant isn't marked")
    print(f"Places' order: {order[:3]}, dates are month and year")
    ctx.close()
    return problems


def check_u10(env):
    base, browser = env.base, env.browser
    problems = []
    # U10: Add a menu has one big photo button instead of the browser's file box, with a preview of each pick
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    page = ctx.new_page()
    page.goto(base + "#knoops-uk")
    page.wait_for_selector("#list .row")
    open_settings(page)
    page.locator("#openUpload").click()
    page.wait_for_selector("#upload[open]")
    btn = page.locator("#keySetup .photo-btn")
    if not btn.is_visible() or btn.bounding_box()["height"] < 56 or "Take photos or choose a PDF" not in btn.inner_text():
        problems.append("Add a menu: no big 'Take photos or choose a PDF' button")
    if page.locator("#shareFiles").bounding_box()["width"] > 2:
        problems.append("Add a menu: the browser's own file box still shows")
    page.set_input_files("#shareFiles", files=[{"name": "page.png", "mimeType": "image/png", "buffer": PNG},
                                               {"name": "menu.pdf", "mimeType": "application/pdf", "buffer": b"%PDF-1.4"}])
    if page.locator("#shareThumbs .thumb").count() != 2 or page.locator("#shareThumbs img").count() != 1 or "2 files chosen" not in page.locator("#shareThumbs").inner_text():
        problems.append(f"Add a menu: the previews are {page.locator('#shareThumbs').inner_text()!r} with {page.locator('#shareThumbs .thumb').count()} thumbnails")
    print("add a menu: photo button, 2 previews")
    ctx.close()
    return problems


def check_u11(env):
    base, ids, browser = env.base, env.ids, env.browser
    problems = []
    # U11: the Avoid list is folded until it's wanted, and repeated names say which one is which. The restaurant is
    # whichever one has a name twice on its Avoid list (Blank Street's croissants, one per city list)
    import collections
    repeat = next(((rid, n) for rid in ids for n, c in collections.Counter(a["name"] for a in menu_of(rid)["avoid"]).items() if c > 1), (ids[0], None))
    rid, name = repeat
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    ctx.add_init_script("localStorage.setItem('gf-selected', 'all')")
    page = ctx.new_page()
    page.goto(base + f"#{rid}")
    page.wait_for_selector("#list .row")
    bs = menu_of(rid)
    if page.locator("#avoidWrap").evaluate("el => el.open") or page.locator("#avoid .row").first.is_visible():
        problems.append(f"{rid}: the Avoid list is open before it's wanted")
    if f"({len(bs['avoid'])})" not in page.locator("#avoidTitle").inner_text():
        problems.append(f"{rid}: the Avoid heading {page.locator('#avoidTitle').inner_text()!r} doesn't count {len(bs['avoid'])}")
    page.locator("#avoidWrap > summary").click()
    if not page.locator("#avoid .row").first.is_visible():
        problems.append(f"{rid}: tapping the Avoid heading doesn't open it")
    small = []
    if name:
        small = page.evaluate("(name) => [...document.querySelectorAll('#avoid .row')].filter((r) => r.querySelector('.nm').childNodes[0].textContent.trim() === name)"
                              ".map((r) => r.querySelector('.nm small')?.textContent || '')", name)
        if len(small) < 2 or len(set(small)) != len(small) or "" in small:
            problems.append(f"{rid}: repeated {name!r} rows don't say which is which: {small}")
    page.locator("#avoidWrap > summary").click()
    search_for(page, (name or bs["avoid"][0]["name"]).split()[-1].lower())
    if not page.locator("#avoid .row").first.is_visible():
        problems.append(f"{rid}: searching for an Avoid item doesn't open the matches on the Avoid list")
    search_for(page, "")
    if page.locator("#avoidWrap").evaluate("el => el.open"):
        problems.append(f"{rid}: the Avoid list stays open after the search is cleared")
    page.evaluate("window.scrollTo(0, 0)")
    set_filter(page, "gluten")
    if not page.locator("#avoid .row").first.is_visible() or page.locator("#list .row").count():
        problems.append(f"{rid}: choosing Avoid in the Filter sheet doesn't open the Avoid list on its own")
    if "Avoid" not in page.locator("#filterNote").inner_text() or not page.locator("#filterOn").is_visible():
        problems.append(f"{rid}: with a filter on, the page doesn't say what it's narrowed to ({page.locator('#filterNote').inner_text()!r})")
    page.locator("#filterNote [data-showall]").click()
    if page.locator("#filterNote").is_visible() or not page.locator("#list .row").count():
        problems.append(f"{rid}: Show everything doesn't clear the filter")
    if page.evaluate("document.activeElement.id") != "filterBtn":
        problems.append(f"{rid}: Show everything leaves the focus on {page.evaluate('document.activeElement.tagName')}, not Filter")
    print(f"avoid list ({rid}): folded, counts {len(bs['avoid'])}, opens on a tap, a search and the Avoid button; repeats say which: {small[:2]}")
    ctx.close()
    return problems


def check_u12(env):
    """The first visit's welcome on Home: what the app is, that nothing is certified, and where the cities are, in a few
    short paragraphs with its button clear of the tabs on the first screen."""
    base, browser = env.base, env.browser
    problems = []
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    page = ctx.new_page()
    page.goto(base)
    page.wait_for_selector("#pickWelcome:not([hidden])")
    page.wait_for_timeout(500)
    welcome = norm_ws(page.locator("#pickWelcome").inner_text())
    if "Nothing here is certified gluten free" not in welcome or page.locator("#pickWelcome p").count() > 3:
        problems.append(f"first run: the welcome is {welcome!r}")
    for s in page.evaluate(WORDING_JS):
        problems.append(f"first run welcome calls something gluten free in the app's own voice: {s!r}")
    button, tabs = page.locator("#pickWelcome a").bounding_box(), page.locator("#tabs").bounding_box()
    if button["y"] + button["height"] > tabs["y"]:
        problems.append(f"first run: the welcome's button ends at {button['y'] + button['height']:.0f}pt, under the tabs at {tabs['y']:.0f}pt")
    print(f"first run: a short welcome, its button ending at {button['y'] + button['height']:.0f}pt, clear of the tabs")
    ctx.close()
    return problems


def check_themes(env):
    """The theme picker: every theme and mode is kept under gf-theme and is back after a reload before anything is drawn,
    Pink on Match phone follows the phone while the app is open, Noir offers no mode and gives back the one before it,
    and a sheet on a wide window is a panel at the side."""
    base, browser = env.base, env.browser
    problems = []
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    page = ctx.new_page()
    page.goto(base + "#settings")
    page.wait_for_selector("#themes button")
    now = lambda: page.evaluate("[localStorage.getItem('gf-theme'), document.documentElement.getAttribute('data-theme')]")
    steps = [("[data-skin=pink]", ["pink-auto", "pink-light"]), ("[data-mode=dark]", ["pink-dark", "pink-dark"]), ("[data-skin=noir]", ["noir-dark", "noir"]),
             ("[data-skin=clay]", ["dark", "dark"]), ("[data-mode=light]", ["light", "light"]), ("[data-mode=auto]", ["auto", None])]
    for sel, want in steps:
        page.locator("#info " + sel).click()
        if now() != want:
            problems.append(f"themes: {sel} left {now()}, expected {want}")
        if page.locator("#info " + sel).get_attribute("aria-pressed") != "true" or not page.evaluate("(s) => document.activeElement.matches(s)", sel):
            problems.append(f"themes: {sel} isn't shown as chosen, or lost the focus")
        if page.locator("#themeModes").is_visible() == (want[1] == "noir"):
            problems.append(f"themes: light and dark are {'offered' if want[1] == 'noir' else 'missing'} with {want[0]}")
        bar = page.evaluate("[document.querySelector('meta[name=theme-color]').content, getComputedStyle(document.documentElement).getPropertyValue('--bg').trim()]")
        if bar[0] != bar[1]:
            problems.append(f"themes: the browser's bar is {bar[0]} on a {bar[1]} page with {want[0]}")
        page.reload()
        page.wait_for_selector("#themes button")
        if now() != want:
            problems.append(f"themes: after a reload {want} became {now()}")
    page.locator("#info [data-skin=pink]").click()
    page.emulate_media(color_scheme="dark")
    page.wait_for_timeout(100)
    if now() != ["pink-auto", "pink-dark"]:
        problems.append(f"themes: the phone went dark and Pink on Match phone is {now()}")
    ctx.close()
    ctx = browser.new_context(viewport={"width": 1280, "height": 800})
    page = ctx.new_page()
    page.goto(base + "#settings")
    page.wait_for_selector("#openWarnings2")
    page.locator("#openWarnings2").click()
    page.wait_for_selector("#warnings[open]")
    box = page.locator("#warnings").bounding_box()
    if abs(box["x"] + box["width"] - 1268) > 1 or box["y"] < 11 or box["y"] + box["height"] > 789 or box["width"] > 441:
        problems.append(f"themes: on a wide window the warnings sheet sits at {box}")
    ctx.close()
    print("themes: three themes and their modes kept and followed; a side panel on a wide window")
    return problems


def check_u13(env):
    base, cid, browser, p = env.base, env.cid, env.browser, env.p
    problems = []
    # U13: amber only for items that need a change; banners and notes are neutral. Contrast of the tags, buttons and
    # notes is checked in all six looks
    amber_js = """() => {
        const probe = document.createElement('i'); probe.style.background = 'var(--warn-bg)'; document.body.appendChild(probe);
        const swap = getComputedStyle(probe).backgroundColor; probe.remove();
        return ['#stale', '#searchNote', '#openWarnings', '#openStrip'].filter((s) => getComputedStyle(document.querySelector(s)).backgroundColor === swap);
    }"""
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    page = ctx.new_page()
    for theme in ("auto", "light", "dark", "pink-light", "pink-dark", "noir"):
        looks = [("#starbucks-uk", ".tag, .pill-warn, .fav-btn, .certnote p, .detail, .more summary, .group-h small, #tabs span, .top button, .guide, .ob-main b, .ob-main small", True),
                 ("#knoops-uk", ".stale, .stale a, .note-line, .note-line em, .filter-note span, .filter-note button, #filters p, #filters h3, #filters button, #filters li", False),
                 ("#blank-street-uk", ".tag", False)]
        for url, sel, open_row in looks:
            page.goto(base + url)
            page.wait_for_selector("#list .row")
            page.evaluate("(t) => (t === 'auto' ? document.documentElement.removeAttribute('data-theme') : document.documentElement.setAttribute('data-theme', t))", theme)
            if open_row:
                page.locator("#list .row").first.locator("summary").click()
                page.locator("#list .row").first.locator(".fav-btn").click()  # also checks the saved look
                page.evaluate("document.getElementById('avoidWrap').open = true")
            if url == "#knoops-uk":  # a filter on, and the sheet it was chosen in
                open_filters(page)
                status_button(page, "straight").click()
            if url == "#starbucks-uk":
                page.locator("#list .row").first.locator(".order-btn").click()  # the order bar
                search_for(page, "oat milk latte")
                page.wait_for_timeout(250)
                sel += ", .search-note, .t-bad"
            got = page.evaluate(CONTRAST_JS, sel)
            if got["worst"] < 4.5:
                problems.append(f"{theme} theme, {url[1:]}: contrast {got['worst']:.2f}:1 on {got['who']}")
            amber = page.evaluate(amber_js)
            if amber:
                problems.append(f"{theme} theme, {url[1:]}: {amber} are amber, which is for items that need a change")
            page.evaluate("localStorage.clear()")
    for where, ready, sel in ((cid, "#cityList .row", ".tag, .city-intro p, .more summary, .stale, .chg"), ("home", "#recent .pick-opt", ".pick-opt b, .pick-opt span, .group-h, .pill, .guide, .stale-line"),
                              ("places", "#pickList .tag, #pickList .pick-opt", ".pick-opt b, .pick-opt span, .tag, .seg button, .link-btn"), ("settings", SETTINGS_OPEN, ".settings p, .settings h2, .settings button, .settings summary"),
                              ("map", MAP_OPEN, ".map-key span, .more summary, #mapStatus")):
        page.goto(base + f"#{where}")
        page.wait_for_selector(ready)
        for theme in ("auto", "light", "dark", "pink-light", "pink-dark", "noir"):
            page.evaluate("(t) => (t === 'auto' ? document.documentElement.removeAttribute('data-theme') : document.documentElement.setAttribute('data-theme', t))", theme)
            got = page.evaluate(CONTRAST_JS, sel)
            if got["worst"] < 4.5:
                problems.append(f"{theme} theme, {where}: contrast {got['worst']:.2f}:1 on {got['who']}")
    print("contrast and amber: tags, buttons and notes in all six looks")
    ctx.close()
    return problems


def check_s1(env):
    base, browser = env.base, env.browser
    problems = []
    # S1: saved favourites come first as "Your favourites" (grouped by restaurant on All), not while searching or on a section chip
    def usual(rid, n):
        built = menu_of(rid)
        return [(f"{rid}|{i['section']}|{i['name']}", i["name"]) for i in built["items"] if not i.get("role")][n:n + 2]
    favs = usual("starbucks-uk", 3) + usual("pret-uk", 5)
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    ctx.add_init_script("localStorage.setItem('gf-selected', 'all'); localStorage.setItem('gf-intro-seen', JSON.stringify(['all', 'starbucks-uk']));"
                        f"localStorage.setItem('gf-favourites', JSON.stringify({json.dumps([k for k, _ in favs])}))")
    page = ctx.new_page()
    page.goto(base + "#starbucks-uk")
    page.wait_for_selector("#list .row")
    heads = page.locator("#list .group-h").all_inner_texts()
    first_rows = page.evaluate("[...document.querySelector('#list .card').querySelectorAll('.row .nm')].map((n) => n.childNodes[1]?.textContent || n.childNodes[0].textContent)")
    want = [n for k, n in favs if k.startswith("starbucks-uk")]
    if not heads or not heads[0].startswith("Your favourites") or [x.strip() for x in first_rows] != want:
        problems.append(f"Starbucks: Your favourites is {heads[:1]} with {first_rows}, expected {want}")
    page.locator("#list .card").first.locator(".fav-btn").first.evaluate("el => el.closest('.row').open = true")
    search_for(page, want[0][:6])
    if any(h.startswith("Your favourites") for h in page.locator("#list .group-h").all_inner_texts()):
        problems.append("Starbucks: Your favourites still shows while searching")
    search_for(page, "")
    set_filter(page, "section")
    if any(h.startswith("Your favourites") for h in page.locator("#list .group-h").all_inner_texts()):
        problems.append("Starbucks: Your favourites shows on a section chip")
    page.goto(base + "#all")
    page.reload()
    page.wait_for_selector("#list .row")
    subs = page.evaluate("[...document.querySelectorAll('#list > *')].slice(0, 5).map((e) => e.className + ':' + e.textContent.slice(0, 14))")
    names = page.evaluate("[...document.querySelectorAll('#list > .sub-h')].slice(0, 2).map((e) => e.textContent)")
    if not page.locator("#list .group-h").first.inner_text().startswith("Your favourites") or names != ["Pret A Manger", "Starbucks"]:
        problems.append(f"All: Your favourites should list favourites first, grouped by restaurant ({names}, {subs})")
    print(f"your favourites: {len(favs)} favourites first on a restaurant and on All, hidden while searching")
    ctx.close()
    return problems


def check_food_and_drinks(env):
    """Food and Drinks: each shows only its half of the menu (list, sections, status counts and Avoid rows); All
    shows both; a search covers everything; a restaurant with only one half shows everything whatever was chosen; a shared
    link to an item in the other half still opens it; a menu with no food or drink data (an older saved copy) is never
    hidden. Expected numbers come from the built menus."""
    base, browser = env.base, env.browser
    problems = []
    menu = menu_of("pizza-express-uk")
    half = lambda row, k: row["course"] in (k, "both")  # a row in neither list shows under both halves
    listed = {k: sum(1 for i in menu["items"] if half(i, k) and i.get("role") != "ingredient") for k in ("food", "drink")}
    avoided = {k: sum(1 for a in menu["avoid"] if half(a, k)) for k in ("food", "drink")}
    sections = {k: {i["section"] for i in menu["items"] if half(i, k)} for k in ("food", "drink")}
    ctx = browser.new_context(color_scheme="light", service_workers="block", **IPHONE)
    ctx.add_init_script("localStorage.setItem('gf-intro-seen', JSON.stringify(['all', 'pizza-express-uk', 'blank-street-uk', 'greggs-uk']));")
    page = ctx.new_page()
    page.goto(base + "#pizza-express-uk")
    page.wait_for_selector("#list .row")
    labels = chip(page, "course").all_inner_texts()
    if labels != ["All", "Food", "Drinks"]:
        problems.append(f"PizzaExpress: the control under the search box reads {labels}, expected All, Food, Drinks")
    count = lambda k: int(status_button(page, k).locator(".cnt").text_content()) if status_button(page, k).count() else 0
    slugs = {}
    for k in ("food", "drink"):
        course_chip(page, k).click()
        heads = {h.split("\n")[0].strip() for h in page.locator("#list .group-h").all_inner_texts()} - {"Your favourites"}
        wrong = sorted(h for h in heads if h not in sections[k])
        shown, avoid = count("straight") + count("change"), count("gluten")
        if wrong or shown != listed[k] or avoid != avoided[k]:
            problems.append(f"PizzaExpress {k}: sections {wrong} don't belong, or {shown} listed and {avoid} to avoid "
                            f"(expected {listed[k]} and {avoided[k]})")
        if "only" not in page.locator("#avoidTitle").inner_text():
            problems.append(f"PizzaExpress {k}: the Avoid heading should say it shows {k} only")
        slugs[k] = page.locator("#avoid .row").first.get_attribute("data-slug")
    # a shared link to a food Avoid row, on a phone showing drinks: the row still opens
    page.goto(base + "#pizza-express-uk/" + slugs["food"])
    page.wait_for_timeout(500)
    row = page.locator(f'#avoid .row[data-slug="{slugs["food"]}"]')
    if not row.count() or not row.first.evaluate("el => el.open"):
        problems.append("PizzaExpress: a link to a food Avoid row didn't open it while Drinks was chosen")
    search_for(page, "pizza")
    if chip(page, "course").first.is_visible() or page.locator("#list .row").count() <= 20:
        problems.append("PizzaExpress: a search should hide the control and cover food and drinks")
    search_for(page, "")
    course_chip(page, "all").click()
    if page.locator("#list .row").count() < listed["food"] + listed["drink"]:
        problems.append("PizzaExpress: All should show food and drinks together")
    # All restaurants: some purely food and some purely drinks across them, so the choice is offered there too
    page.evaluate("localStorage.setItem('gf-selected', 'all')")
    page.goto(base + "#all")
    page.reload()
    page.wait_for_selector("#list .row")
    if chip(page, "course").count() != 3:
        problems.append("All restaurants should offer Food and Drinks")
    # Blank Street lists drinks only: with Food remembered it shows everything, and offers no choice
    page.evaluate("localStorage.setItem('gf-course', 'food')")
    page.goto(base + "#blank-street-uk")
    page.reload()  # a hash change alone keeps the choice in memory; opening the app reads the remembered one
    page.wait_for_selector("#list .row, #avoid .row")
    bs = menu_of("blank-street-uk")
    if chip(page, "course").count() or count("gluten") != len(bs["avoid"]):
        problems.append("Blank Street lists drinks only, so it should offer no choice and show its whole Avoid list")
    # a remembered value that isn't food or drink (a corrupted or renamed one) shows everything
    page.evaluate("localStorage.setItem('gf-course', 'drinks')")
    page.goto(base + "#pizza-express-uk")
    page.reload()
    page.wait_for_selector("#list .row")
    if count("gluten") != len(menu["avoid"]):
        problems.append(f"PizzaExpress: with a stored choice of 'drinks' (not one the app knows), {count('gluten')} of its "
                        f"{len(menu['avoid'])} Avoid rows show")
    ctx.close()
    # a menu with no food or drink data (an older saved copy): All with Drinks chosen still shows all of it
    old = {k: v for k, v in menu_of("greggs-uk").items() if k != "stats"}
    old["stats"] = {k: v for k, v in menu_of("greggs-uk")["stats"].items() if k not in ("food", "drinks")}
    for row in old["items"] + old["avoid"]:
        row.pop("course", None)
    ctx = browser.new_context(color_scheme="light", service_workers="block", **IPHONE)
    ctx.add_init_script("localStorage.setItem('gf-intro-seen', JSON.stringify(['all'])); localStorage.setItem('gf-course', 'drink');"
                        "localStorage.setItem('gf-selected', 'all');")
    ctx.route("**/data/r/greggs-uk.json", lambda route: route.fulfill(content_type="application/json", body=json.dumps(old)))
    page = ctx.new_page()
    page.goto(base + "#all")
    page.wait_for_selector("#list .row")
    # on All, Drinks narrows the other restaurants, but every Greggs row (food ones included) has no course, so all show
    greggs_avoid = page.evaluate("""() => { const h = [...document.querySelectorAll('#avoid .sub-h')].find((e) => e.textContent.trim() === 'Greggs');
        return h && h.nextElementSibling ? h.nextElementSibling.querySelectorAll('.row').length : 0; }""")
    if greggs_avoid != len(old["avoid"]):
        problems.append(f"Greggs from an older saved copy: {greggs_avoid} of its {len(old['avoid'])} Avoid rows show with Drinks chosen")
    ctx.close()
    # a menu whose rows all show under both (a new restaurant not yet sorted): no choice offered, nothing said to be "only"
    unsorted = menu_of("pizza-express-uk")
    for row in unsorted["items"] + unsorted["avoid"]:
        row["course"] = "both"
    ctx = browser.new_context(color_scheme="light", service_workers="block", **IPHONE)
    ctx.add_init_script("localStorage.setItem('gf-intro-seen', JSON.stringify(['all', 'pizza-express-uk'])); localStorage.setItem('gf-course', 'food');")
    ctx.route("**/data/r/pizza-express-uk.json", lambda route: route.fulfill(content_type="application/json", body=json.dumps(unsorted)))
    page = ctx.new_page()
    page.goto(base + "#pizza-express-uk")
    page.wait_for_selector("#list .row")
    if chip(page, "course").count() or "only" in page.locator("#avoidTitle").inner_text():
        problems.append("PizzaExpress with every row under both: it should offer no Food and Drinks and say nothing is 'only'")
    print(f"food and drinks: PizzaExpress {listed['food']} food and {listed['drink']} drinks listed, Avoid split too; "
          "links, search, one-sided and older menus show everything")
    ctx.close()
    return problems


def check_avoid_rows_without_a_list(env):
    """An Avoid row with a reason but no gluten list (check.py allows one), or an empty list, still draws: tag "Avoid",
    its reason or "The guide lists gluten.", and no error (avoidTag and avoidWhy in app.js)."""
    base, browser = env.base, env.browser
    problems = []
    menu = menu_of("pizza-express-uk")
    menu["avoid"][0] = {k: v for k, v in menu["avoid"][0].items() if k not in ("gluten", "tag")} | {"reason": "Made with beer batter."}
    menu["avoid"][1] = {k: v for k, v in menu["avoid"][1].items() if k not in ("reason", "tag")} | {"gluten": []}
    names = [menu["avoid"][0]["name"], menu["avoid"][1]["name"]]
    ctx = browser.new_context(color_scheme="light", service_workers="block", **IPHONE)
    ctx.add_init_script("localStorage.setItem('gf-intro-seen', JSON.stringify(['all', 'pizza-express-uk']));")
    ctx.route("**/data/r/pizza-express-uk.json", lambda route: route.fulfill(content_type="application/json", body=json.dumps(menu)))
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(base + "#pizza-express-uk")
    page.wait_for_selector("#list .row")
    page.locator("#avoidWrap").evaluate("el => el.open = true")
    for name, why in zip(names, ("Made with beer batter.", "The guide lists gluten.")):
        row = page.locator("#avoid .row", has=page.locator(".nm", has_text=name)).first
        tag = row.locator(".tag").inner_text() if row.count() else None
        row.evaluate("el => el.open = true") if row.count() else None
        text = row.inner_text() if row.count() else ""
        if tag != "Avoid" or why not in text:
            problems.append(f"Avoid row {name!r} with no gluten list: tag {tag!r}, text {text[:80]!r}")
    problems += [f"Avoid rows without a list: {e}" for e in errors]
    print(f"avoid rows without a list: {len(names)} drawn with 'Avoid' and their reason, {len(errors)} errors")
    ctx.close()
    return problems


def check_f1(env):
    base, browser = env.base, env.browser
    problems = []
    # F1: the screen stays lit while a staff or coeliac card is open, comes back after the phone let go of it, and the card is in large type
    wake_mock = ("window.__wl = { requests: 0, released: 0, last: null };"
                 "Object.defineProperty(navigator, 'wakeLock', { value: { request: async () => { const ls = [];"
                 " const s = { addEventListener: (t, f) => ls.push(f), release: async () => { window.__wl.released++; ls.forEach((f) => f()); } };"
                 " window.__wl.requests++; window.__wl.last = s; return s; } } });")
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    ctx.add_init_script(wake_mock + "localStorage.setItem('gf-selected', 'all');")
    page = ctx.new_page()
    page.goto(base + "#knoops-uk")
    page.wait_for_selector("#list .row")
    row = page.locator("#list .row").first
    row.locator("summary").click()
    row.locator(".staff-btn").click()
    page.wait_for_selector("#staff[open]")
    wl = lambda: page.evaluate("({ requests: window.__wl.requests, released: window.__wl.released })")
    if wl()["requests"] != 1:
        problems.append(f"Show staff: the screen isn't kept on ({wl()})")
    size = page.evaluate("parseFloat(getComputedStyle(document.querySelector('#staff .staff-name')).fontSize)")
    over = page.evaluate("(() => { const d = document.getElementById('staff'); return d.scrollWidth - d.clientWidth; })()")
    if size < 36 or over > 1:
        problems.append(f"Show staff: the card's type is {size}px and {over}px too wide")
    page.evaluate("window.__wl.last.release()")  # the phone lets go when the app is hidden
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    page.wait_for_timeout(200)
    if wl()["requests"] != 2:
        problems.append(f"Show staff: the screen isn't kept on again on coming back ({wl()})")
    page.locator("#staff .link-btn").click()
    page.wait_for_timeout(100)
    if wl()["released"] != 2:
        problems.append(f"Show staff: the screen lock isn't let go of when the card closes ({wl()})")
    open_places(page, "intl")
    places_row(page, env.cid).click()
    page.wait_for_selector("#cityList .row")
    chip(page, "card").click()
    page.wait_for_selector("#gfcard[open]")
    if wl()["requests"] != 3:
        problems.append(f"Coeliac card: the screen isn't kept on ({wl()})")
    page.locator("#gfcard .link-btn").click()
    page.wait_for_timeout(100)
    if wl()["released"] != 3:
        problems.append(f"Coeliac card: the screen lock isn't let go of ({wl()})")
    print("wake lock: kept on for the staff card and the coeliac card, again on returning, let go on Done; staff card type", size)
    ctx.close()
    return problems


def check_f4(env):
    base, cid, browser = env.base, env.cid, env.browser
    problems = []
    # F4: "Something wrong?" on an item and a place opens a ready message (and, for the owner, a GitHub issue)
    SHARE_MOCK = "window.__shared = null; Object.defineProperty(navigator, 'share', { value: async (d) => { window.__shared = d; } });"
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    ctx.add_init_script(SHARE_MOCK + "localStorage.setItem('gf-selected', 'all');")
    page = ctx.new_page()
    page.goto(base + "#knoops-uk")
    page.wait_for_selector("#list .row")
    row = page.locator("#list .row").first
    item_name = page.evaluate(ROWS_JS)[0]["name"]
    row.locator("summary").click()
    row.locator("[data-wrong]").click()
    page.wait_for_selector("#report[open]")
    msg = page.locator("#reportText").input_value()
    if not all(w in msg for w in ("Restaurant: Knoops", f"Item: {item_name}", "The app shows:", "Guide: ", "Link: ")) or not msg.endswith("What happened: "):
        problems.append(f"Something wrong?: the message is {msg!r}")
    if page.locator("#reportIssue").is_visible():
        problems.append("Something wrong?: the GitHub issue button shows without the owner's key")
    page.locator("#reportText").press("End")
    page.keyboard.type("It has changed")
    page.locator("#reportSend").click()
    page.wait_for_timeout(200)
    shared = page.evaluate("window.__shared")
    if not shared or "It has changed" not in shared["text"] or page.locator("#report[open]").count():
        problems.append(f"Something wrong?: sending shared {shared}")
    page.goto(base + f"#{cid}")
    page.wait_for_selector("#cityList .row")
    place = page.locator("#cityList .row").first
    place.locator("summary").click()
    place.locator("[data-wrong-place]").click()
    page.wait_for_selector("#report[open]")
    msg = page.locator("#reportText").input_value()
    if "Place: " not in msg or "List checked: " not in msg or "Link: " not in msg:
        problems.append(f"Something wrong?: the place message is {msg!r}")
    ctx.close()
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    ctx.add_init_script("localStorage.setItem('gf-github-key', 'k'); localStorage.setItem('gf-selected', 'all');")
    page = ctx.new_page()
    page.goto(base + "#knoops-uk")
    page.wait_for_selector("#list .row")
    page.locator("#list .row").first.locator("summary").click()
    page.locator("#list .row").first.locator("[data-wrong]").click()
    page.wait_for_selector("#report[open]")
    if not page.locator("#reportIssue").is_visible():
        problems.append("Something wrong?: the owner has no GitHub issue button")
    print("something wrong: a ready message for an item and a place, sent through the share sheet; the owner also gets a GitHub issue")
    ctx.close()
    return problems


def check_f6(env):
    base, ids, browser = env.base, env.ids, env.browser
    problems = []
    # F6: a link to one item opens its restaurant, scrolls to it and opens it; every item in a guide has its own link;
    # a link to an item that has changed lands on the restaurant with a note
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    ctx.add_init_script(SHARE_MOCK)
    page = ctx.new_page()
    for rid in ids:
        page.goto(base + f"#{rid}")
        page.wait_for_selector("#list .row")
        page.evaluate("document.getElementById('avoidWrap').open = true")
        slugs = page.evaluate("[...document.querySelectorAll('#list .row, #avoid .row')].map((d) => d.dataset.slug)")
        if len(slugs) != len(set(slugs)) or "" in slugs or None in slugs:
            dupes = sorted({x for x in slugs if slugs.count(x) > 1})
            problems.append(f"{rid}: {len(dupes)} item links are shared by more than one item, such as {dupes[:2]}")
    page.goto(base + "#starbucks-uk")
    page.wait_for_selector("#list .row")
    want = page.evaluate("document.querySelectorAll('#list .row')[5].dataset.slug")
    avoid_slug = page.evaluate("(() => { document.getElementById('avoidWrap').open = true; return document.querySelector('#avoid .row').dataset.slug; })()")
    ctx.close()
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    ctx.add_init_script(SHARE_MOCK)
    page = ctx.new_page()
    for target, where in ((want, "#list"), (avoid_slug, "#avoid")):
        page.goto(base + f"#starbucks-uk/{target}")  # a fresh visit: the menus load before the link is followed
        page.wait_for_selector(f'{where} .row[data-slug="{target}"]', state="attached")
        page.wait_for_timeout(300)
        row = page.locator(f'{where} .row[data-slug="{target}"]').first
        box = row.bounding_box()
        if not row.evaluate("el => el.open") or box is None or not (0 <= box["y"] < IPHONE["viewport"]["height"]):
            problems.append(f"the link to {target!r} doesn't open the item on screen (box {box})")
        if where == "#avoid" and not page.locator("#avoidWrap").evaluate("el => el.open"):
            problems.append("the link to an Avoid item leaves the Avoid list folded")
    row.locator("[data-share-item]").click()
    page.wait_for_timeout(150)
    shared = page.evaluate("window.__shared")
    if not shared or not shared["url"].endswith(f"#starbucks-uk/{avoid_slug}"):
        problems.append(f"Share this item shared {shared}")
    page.goto(base + "#starbucks-uk/no-such-drink-any-more")
    page.wait_for_selector("#toast.show")
    if "changed" not in page.locator("#toast").inner_text() or "Starbucks" not in page_title(page).inner_text():
        problems.append("a link to an item that has changed doesn't land on its restaurant with a note")
    print(f"item links: unique within every guide, open and scroll to the item, Avoid items too, shared from the row ({want})")
    ctx.close()
    return problems


def check_s2(env):
    base, cid, browser = env.base, env.cid, env.browser
    problems = []
    # S2: on Berlin time the app offers Berlin once; on UK time again, it offers the way back
    def tz_ctx(zone, init=""):
        c = browser.new_context(color_scheme="light", timezone_id=zone, **IPHONE)
        c.add_init_script("localStorage.setItem('gf-selected', 'all');" + init)
        return c
    ctx = tz_ctx("Europe/Berlin")
    page = ctx.new_page()
    page.goto(base + "#all")
    page.wait_for_selector("#tzOffer:not([hidden])")
    if "You're on Berlin time" not in page.locator("#tzOffer").inner_text():
        problems.append(f"Berlin time: the offer says {page.locator('#tzOffer').inner_text()!r}")
    page.locator('#tzOffer [data-tz="yes"]').click()
    page.wait_for_selector("#cityList .row")
    page.reload()
    page.wait_for_selector("#cityList .row")
    page.wait_for_timeout(300)
    if page.locator("#tzOffer").is_visible():
        problems.append("Berlin time: the offer comes back after it was accepted")
    ctx.close()
    ctx = tz_ctx("Europe/Berlin")
    page = ctx.new_page()
    page.goto(base + "#all")
    page.wait_for_selector("#tzOffer:not([hidden])")
    page.locator('#tzOffer [data-tz="no"]').click()
    page.reload()
    page.wait_for_selector("#list .row")
    page.wait_for_timeout(300)
    if page.locator("#tzOffer").is_visible() or page.locator("#ukView").is_hidden():
        problems.append("Berlin time: after Not now the offer returns, or the UK menus went")
    ctx.close()
    ctx = tz_ctx("Europe/London", "if (!localStorage.getItem('gf-tz-asked')) localStorage.setItem('gf-tz-asked', 'Europe/Berlin');")
    page = ctx.new_page()
    page.goto(base + f"#{cid}")
    page.wait_for_selector("#tzOffer:not([hidden])")
    if "back on UK time" not in page.locator("#tzOffer").inner_text():
        problems.append(f"UK time again: the offer says {page.locator('#tzOffer').inner_text()!r}")
    page.locator('#tzOffer [data-tz="yes"]').click()
    page.wait_for_selector(PLACES_OPEN)
    if page.locator("#cityView").is_visible() or section_pressed(page) != ["uk"]:
        problems.append("UK time again: accepting didn't go back to the UK menus")
    ctx.close()
    # back on UK time and opened on Home, the trip is over: the next one is offered afresh
    ctx = tz_ctx("Europe/London", "localStorage.setItem('gf-tz-asked', 'Europe/Berlin');")
    page = ctx.new_page()
    page.goto(base)
    page.wait_for_selector(HOME_OPEN)
    page.wait_for_timeout(500)
    if page.locator("#tzOffer").is_visible() or page.evaluate("localStorage.getItem('gf-tz-asked')") != "Europe/London":
        problems.append("UK time again: Home still remembers the last trip as answered, so the next one isn't offered")
    ctx.close()
    ctx = tz_ctx("Europe/London")
    page = ctx.new_page()
    page.goto(base + "#all")
    page.wait_for_selector("#list .row")
    page.wait_for_timeout(300)
    if page.locator("#tzOffer").is_visible():
        problems.append("UK time: the app offers Berlin though the phone is on UK time")
    print("time zone: Berlin offered once on Berlin time (yes or not now), UK offered again on returning, nothing on UK time")
    ctx.close()
    return problems


def check_s3(env):
    base, cid, cities, browser = env.base, env.cid, env.cities, env.browser
    problems = []
    # S3: "Open near me" does both in one tap, and a second tap turns both off
    alex, nearest = ALEX, nearest_places(cities[cid], ALEX)
    ctx = browser.new_context(color_scheme="light", geolocation=alex, permissions=["geolocation"], **IPHONE)
    page = ctx.new_page()
    page.clock.set_fixed_time("2026-11-01T19:00:00+01:00")
    page.goto(base + f"#{cid}")
    page.wait_for_selector("#cityList .row")
    listed = lambda: [n.split(chr(10))[0].strip().lstrip("★").strip() for n in page.locator("#cityList .row .nm").all_inner_texts()]
    pressed = lambda name: chip(page, name).get_attribute("aria-pressed")
    chip(page, "open now").click()
    page.wait_for_selector(CHIPS["open now"] + CHIP_ON)
    open_nearest = [pl["name"] for pl in nearest if pl["status"] == "confirmed" and any(closes(h) > 19 * 60 for h in sunday(pl))]
    states = {"all": pressed("all")}
    if listed() != open_nearest or states != {"all": "false"}:
        problems.append(f"Open near me: shows {listed()}, expected {open_nearest}; chips pressed: {states}")
    chip(page, "open now").click()
    if pressed("open now") != "false" or pressed("all") != "true":
        problems.append("Open near me: a second tap doesn't turn it off")
    # the distance order doesn't follow you to another city (a small one has no chip to turn it off), and All clears it
    chip(page, "open now").click()
    page.wait_for_selector(CHIPS["open now"] + CHIP_ON)
    small = next((c for c, city in cities.items() if 0 < len(city["places"]) < 4), None)
    if small:
        page.goto(base + f"#{small}")
        page.wait_for_selector("#cityList .row")
        if page.evaluate("document.body.classList.contains('searching')"):
            problems.append(f"Open near me in {cid} left {small} sorted by distance, its introduction hidden, with no chip to undo it")
        page.goto(base + f"#{cid}")
        page.wait_for_selector("#cityList .row")
    chip(page, "open now").click()
    page.wait_for_selector(CHIPS["open now"] + CHIP_ON)
    chip(page, "all").click()
    if page.evaluate("document.body.classList.contains('searching')") or pressed("all") != "true":
        problems.append("Open near me: All doesn't clear its distance order")
    ctx.close()
    # with location refused it shows what's open today, pressed, and a second tap turns it off
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    page = ctx.new_page()
    page.clock.set_fixed_time("2026-11-01T19:00:00+01:00")
    page.goto(base + f"#{cid}")
    page.wait_for_selector("#cityList .row")
    chip(page, "open now").click()
    page.wait_for_selector(CHIPS["open now"] + CHIP_ON)
    if sorted(listed()) != sorted(open_nearest):
        problems.append(f"Open near me without location: shows {sorted(listed())}, expected what's open today {sorted(open_nearest)}")
    chip(page, "open now").click()
    if pressed("open now") != "false" or pressed("all") != "true":
        problems.append("Open near me without location: a second tap doesn't turn it off")
    print(f"open near me: {len(open_nearest)} places open on Sunday evening, nearest first, one tap on, one tap off; "
          "not carried to another city, cleared by All; without location, what's open today, pressed")
    ctx.close()
    return problems


def check_s4_and_s5(env):
    base, cid, cities, browser = env.base, env.cid, env.cities, env.browser
    problems = []
    # S4 and S5: a search that finds nothing here shows matches elsewhere, and a way to send a menu
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    ctx.add_init_script("localStorage.setItem('gf-selected', 'all')")
    page = ctx.new_page()
    page.goto(base + "#knoops-uk")
    page.wait_for_selector("#list .row")
    search_for(page, "burger")
    page.wait_for_selector("#list .empty")
    link = page.locator('#listExtras [data-elsewhere="all"]')
    if not re.match(r"\d+ match(es)? at (another restaurant|other restaurants)", link.inner_text()):
        problems.append(f"empty search at Knoops: the link to other restaurants says {link.inner_text() if link.count() else None!r}")
    else:
        link.click()
        page.wait_for_selector("#list .rest-h")
        if search_box(page).input_value() != "burger" or "Five Guys" not in " ".join(page.locator("#list .rest-h").all_inner_texts()):
            problems.append("empty search at Knoops: the link doesn't open All with the same search")
    place = cities[cid]["places"][0]["name"]
    page.goto(base + "#starbucks-uk")
    page.wait_for_selector("#list .row")
    search_for(page, place.split()[0])
    page.wait_for_selector("#list .empty")
    if not page.locator(f'#listExtras [data-elsewhere="{cid}"]').count():
        problems.append(f"empty search for a Berlin place ({place}): no link to the Berlin places")
    else:
        page.locator(f'#listExtras [data-elsewhere="{cid}"]').click()
        page.wait_for_selector("#cityList .row")
        if place not in page.locator("#cityList").inner_text() or search_box(page).input_value() != place.split()[0]:
            problems.append("empty search: the link to Berlin doesn't keep the search")
    search_for(page, "burger")
    page.wait_for_selector("#cityList .empty")
    if not page.locator('#cityList [data-elsewhere="uk"]').count():
        problems.append("empty search in Berlin: no link to matches on the UK menus")
    else:
        page.locator('#cityList [data-elsewhere="uk"]').click()
        page.wait_for_selector("#list .row")
        if search_box(page).input_value() != "burger" or page.locator("#ukView").is_hidden():
            problems.append("empty search in Berlin: the link doesn't open the UK menus with the same search")
    search_for(page, "zzzzzz")
    page.wait_for_selector("#list .empty")
    page.locator("#listExtras [data-addmenu]").click()
    page.wait_for_selector("#upload[open]")
    page.locator("#uploadClose").click()
    open_places(page)
    page.locator("#pickList [data-addmenu]").click()
    page.wait_for_selector("#upload[open]")
    print("empty searches: matches at other restaurants, in Berlin and on the UK menus; Add a menu from Places and under an empty search")
    ctx.close()
    return problems


def check_f2(env):
    base, cid, cities, browser = env.base, env.cid, env.cities, env.browser
    problems = []
    # F2: favourites travel in a link. The link holds exactly what's saved; opening it on another phone sorts each one
    # against the menus as they are now: new ones are added, saved ones skipped, a renamed section followed, and
    # anything now on the Avoid list or gone is listed but not added
    sb = menu_of("starbucks-uk")
    pret = menu_of("pret-uk")
    dishes = [i for i in sb["items"] if not i.get("role")]
    key = lambda rid, i: f"{rid}|{i['section']}|{i['name']}"
    moved = next(i for i in pret["items"] if not i.get("role") and sum(" ".join(x["name"].lower().split()) == " ".join(i["name"].lower().split()) for x in pret["items"]) == 1)
    place = cities[cid]["places"][0]["name"]
    mine = [key("starbucks-uk", dishes[0]), key("starbucks-uk", dishes[1]), f"city:{cid}|{place}"]
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    ctx.add_init_script(SHARE_MOCK + "localStorage.setItem('gf-selected', 'all');"
                        f"localStorage.setItem('gf-favourites', JSON.stringify({json.dumps(mine)}))")
    page = ctx.new_page()
    page.goto(base + "#saved")
    page.wait_for_selector("#list .row")
    if page.locator("#savedPlaces .pick-opt").count() != 1:
        problems.append("Saved: the favourite place in a city isn't listed")
    page.locator("#list [data-sharefavs]").click()
    page.wait_for_timeout(150)
    url = (page.evaluate("window.__shared") or {}).get("url", "")
    code = url.split("#favs=", 1)[-1]
    try:
        carried = json.loads(base64.urlsafe_b64decode(code + "=" * (-len(code) % 4)))["f"]
    except Exception:
        carried = None
    if "#favs=" not in url or sorted(carried or []) != sorted(mine):
        problems.append(f"Share my favourites: the link {url[:60]!r} holds {carried}, expected {mine}")
    ctx.close()
    link_keys = [key("starbucks-uk", dishes[0]),                         # new on this phone: added
                 key("starbucks-uk", dishes[1]),                         # already saved here: skipped
                 f"pret-uk|An old section name|{moved['name']}",         # its section was renamed: follows its name
                 key("starbucks-uk", sb["avoid"][0]),                    # now on the Avoid list: not added
                 "knoops-uk|Hot chocolate|A drink that has gone",        # gone: not added
                 f"city:{cid}|{place}"]                                  # a Berlin place: added
    code = base64.urlsafe_b64encode(json.dumps({"v": 1, "f": link_keys}).encode()).decode().rstrip("=")
    ctx = browser.new_context(color_scheme="light", **IPHONE)  # a new phone: no restaurant chosen yet
    ctx.add_init_script(f"if (!sessionStorage.getItem('seeded')) {{ sessionStorage.setItem('seeded', '1'); "
                        f"localStorage.setItem('gf-favourites', JSON.stringify({json.dumps([link_keys[1]])})); }}")
    page = ctx.new_page()
    page.goto(base + "#favs=" + code)
    page.wait_for_selector("#favImport[open]")
    body = norm_ws(page.locator("#favImportBody").inner_text())
    for want in ("To add (3)", "1 is already saved", "Not added (2)", "is now on the Avoid list", "is no longer in the guide"):
        if want not in body:
            problems.append(f"favourites link: the sheet doesn't say {want!r} ({body[:200]!r})")
    if "favs=" in page.url:
        problems.append("favourites link: the link stays in the address")
    page.locator("#favImportAdd").click()
    saved = set(page.evaluate("JSON.parse(localStorage.getItem('gf-favourites'))"))
    want = {link_keys[0], link_keys[1], key("pret-uk", moved), link_keys[5]}
    if saved != want:
        problems.append(f"favourites link: saved {sorted(saved)}, expected {sorted(want)}")
    if page_title(page).inner_text() != "Saved" or page.locator("#list .row").count() != 3 or page.locator("#savedPlaces .pick-opt").count() != 1:
        problems.append(f"favourites link: after adding, {page_title(page).inner_text()} shows {page.locator('#list .row').count()} items and {page.locator('#savedPlaces .pick-opt').count()} places")
    page.reload()
    page.wait_for_selector("#list .row")
    page.wait_for_timeout(300)
    if page.locator("#favImport[open]").count():
        problems.append("favourites link: reloading asks again")
    page.goto(base + "#favs=not-a-real-link")
    page.wait_for_selector("#toast.show")
    if "damaged" not in page.locator("#toast").inner_text():
        problems.append("favourites link: a damaged link doesn't say so")
    # V7: a note that comes with a link is shown in full before anything is added, and a note on an Avoid row is left out
    avoid_key = key("starbucks-uk", sb["avoid"][0])
    code = base64.urlsafe_b64encode(json.dumps({"v": 2, "f": [link_keys[0]], "n": {link_keys[0]: "ask for a clean jug", avoid_key: "staff said it is fine"}}).encode()).decode().rstrip("=")
    page.goto(base + "#favs=" + code)
    page.wait_for_selector("#favImport[open]")
    body = norm_ws(page.locator("#favImportBody").inner_text())
    if "Notes in the link (1)" not in body or "ask for a clean jug" not in body or "staff said it is fine" in body:
        problems.append(f"favourites link: the notes aren't shown before adding, or a note on an Avoid row got through ({body[:200]!r})")
    # a favourite whose place, or whole restaurant, has left the app is still counted on Saved: named there, with a way to let it go
    lost = ["city:atlantis|Somewhere Gone", "gone-uk|Drinks|Something Gone"]
    ctx2, page2, errors2 = visit(browser, base + "#saved", init=f"if (!sessionStorage.getItem('once')) {{ sessionStorage.setItem('once', '1'); localStorage.setItem('gf-favourites', JSON.stringify({json.dumps(lost)})); }}",
                                 wait="#savedPlaces [data-unfav]")
    if page2.locator("#savedPlaces [data-unfav]").count() != 2 or "Somewhere Gone (no longer in the app)" not in norm_ws(page2.locator("#savedPlaces").inner_text()):
        problems.append(f"saved: favourites that have left the app read {norm_ws(page2.locator('#savedPlaces').inner_text())!r}")
    for _ in lost:
        page2.locator("#savedPlaces [data-unfav]").first.click()
    if json.loads(page2.evaluate("localStorage.getItem('gf-favourites')")) or not guide_line(page2).inner_text().startswith("0 favourites"):
        problems.append(f"saved: removing them leaves {page2.evaluate('localStorage.getItem(`gf-favourites`)')} ({guide_line(page2).inner_text()!r})")
    problems += [f"saved: {e}" for e in errors2]
    ctx2.close()
    print(f"favourites link: round trip of {len(mine)}; opening one adds 3, skips 1 already saved, follows a renamed section, leaves out 2; notes shown first")
    ctx.close()
    return problems


def check_o5(env):
    browser = env.browser
    problems = []
    # O5: a new release loads without restarting the app. The first service worker doesn't reload the page; a newer one
    # reloads it by itself when nothing is open, and otherwise offers "Updated. Tap to reload"
    tmp = Path(tempfile.mkdtemp()) / "site"
    shutil.copytree(SITE, tmp)
    httpd2, base2 = serve(tmp)
    v = int(re.search(r"const APP_VERSION = (\d+);", (SITE / "app.js").read_text(encoding="utf-8")).group(1))

    def release(n):
        for name, old, new in (("app.js", r"const APP_VERSION = \d+;", f"const APP_VERSION = {n};"),
                               ("sw.js", r'const CACHE = "gf-menus-v\d+"', f'const CACHE = "gf-menus-v{n}"')):
            f = tmp / name
            f.write_text(re.sub(old, new, f.read_text(encoding="utf-8")), encoding="utf-8")

    ctx = browser.new_context(color_scheme="light", **IPHONE)
    ctx.add_init_script("localStorage.setItem('gf-selected', 'all')")
    page = ctx.new_page()
    page.goto(base2 + "#all")
    page.wait_for_selector("#list .row")
    page.evaluate("navigator.serviceWorker.ready")
    for _ in range(50):
        if page.evaluate("!!navigator.serviceWorker.controller"):
            break
        page.wait_for_timeout(100)
    page.wait_for_timeout(500)
    version = lambda: page.evaluate("document.documentElement.dataset.version")
    if page.evaluate("performance.getEntriesByType('navigation')[0].type") == "reload" or version() != str(v):
        problems.append("new release: the first visit reloaded itself")
    release(v + 1)
    try:
        with page.expect_navigation(timeout=20000):
            page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        page.wait_for_selector("#list .row")
    except Exception as e:
        problems.append(f"new release: coming back to the app didn't load it ({e.__class__.__name__})")
    if version() != str(v + 1):
        problems.append(f"new release: the app is on {version()} after an idle update, expected {v + 1}")
    release(v + 2)
    page.locator("#list .row").first.locator("summary").click()  # reading an item: don't pull the page away
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    try:
        page.wait_for_selector("#updateBar:not([hidden])", timeout=20000)
        if version() != str(v + 1):
            problems.append("new release: the app reloaded while an item was open")
        with page.expect_navigation(timeout=20000):
            page.locator("#updateBar").click()
        page.wait_for_selector("#list .row")
        if version() != str(v + 2):
            problems.append(f"new release: tapping Updated loaded {version()}, expected {v + 2}")
    except Exception as e:
        problems.append(f"new release: with an item open there's no 'Updated. Tap to reload' ({e.__class__.__name__})")
    print(f"new release: first visit stays put; {v} -> {v + 1} reloads quietly; {v + 1} -> {v + 2} waits for a tap while an item is open")
    ctx.close()
    httpd2.shutdown()
    shutil.rmtree(tmp.parent, ignore_errors=True)
    return problems


def check_o8(env):
    ids, index, browser = env.ids, env.index, env.browser
    problems = []
    # O8: a quick start on a weak signal. The app's own files come from the phone at once and the menus saved on the
    # phone show straight away; newer menus replace them when they arrive ("Menus updated"). Unchanged menus are
    # checked rather than downloaded again, and a signal too weak to answer in time still says it's the saved copy
    tmp = Path(tempfile.mkdtemp()) / "site"
    shutil.copytree(SITE, tmp)
    lag = {"s": 0}
    httpd3, base3 = serve(tmp, lag)
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    ctx.add_init_script("localStorage.setItem('gf-selected', 'all')")
    page = ctx.new_page()
    page.goto(base3 + "#all")
    page.wait_for_selector("#list .row")
    page.evaluate("navigator.serviceWorker.ready")
    for _ in range(50):
        if page.evaluate("!!navigator.serviceWorker.controller"):
            break
        page.wait_for_timeout(100)
    page.reload()  # controlled now, so the menus go through the service worker
    page.wait_for_selector("#list .row")
    page.wait_for_timeout(1000)
    # 1. menus that haven't changed come back "not modified"
    httpd3.answered.clear()
    page.reload()
    page.wait_for_selector("#list .row")
    page.wait_for_timeout(1000)
    codes = [c for path, c in httpd3.answered if path.startswith("/data/restaurants.json")]
    if 304 not in codes:
        problems.append(f"weak signal: unchanged menus were downloaded again (answers {codes}, expected 304 not modified)")
    menus_asked = lambda: sorted({path.split("?")[0].split("/")[-1][:-5] for path, _ in httpd3.answered if path.startswith("/data/r/")})
    if menus_asked():  # the index's fingerprints say nothing changed: that one request is the whole check
        problems.append(f"weak signal: with nothing changed the app still asked for menu files: {menus_asked()}")
    # 2. a slow signal: the app is on screen before anything arrives, then the newer menus replace the saved ones
    rf = tmp / "data" / "r" / f"{ids[0]}.json"
    d = json.loads(rf.read_text(encoding="utf-8"))
    d["tips"] = d.get("tips", []) + ["Weak signal check: a newer menu."]
    d["hash"] = "newer-" + d.get("hash", "")  # as the build would: a changed menu gets a new fingerprint
    rf.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    ix = json.loads((tmp / "data" / "restaurants.json").read_text(encoding="utf-8"))
    ix["built"] = "2099-01-01T00:00:00Z"
    next(r for r in ix["restaurants"] if r["id"] == ids[0])["hash"] = d["hash"]
    (tmp / "data" / "restaurants.json").write_text(json.dumps(ix, ensure_ascii=False), encoding="utf-8")
    # 1.2s a file: slower than the app may take to appear, but every menu still answers within the 4s wait,
    # even though the browser fetches only six at a time
    lag["s"] = 1.2
    httpd3.answered.clear()
    t0 = time.monotonic()
    page.reload(wait_until="commit")
    page.wait_for_selector("#list .row", timeout=15000)
    shown = time.monotonic() - t0
    if shown > 0.8:
        problems.append(f"weak signal: the app took {shown:.1f}s to appear, waiting on a network that takes 1.2s")
    try:
        page.locator("#toast", has_text="Menus updated").wait_for(state="visible", timeout=15000)
    except Exception:
        problems.append(f"weak signal: no 'Menus updated' when the newer menus arrived (toast: {page.locator('#toast').inner_text()!r})")
    if "Weak signal check" not in (page.evaluate("localStorage.getItem('gf-data-v2')") or ""):
        problems.append("weak signal: the newer menus weren't kept on the phone")
    if "offline" in guide_line(page).inner_text().lower():
        problems.append("weak signal: a slow answer that came in time was called offline")
    if menus_asked() != [ids[0]]:
        problems.append(f"weak signal: one menu's fingerprint changed and the app asked for {menus_asked()}, expected only {ids[0]}")
    # 3. too slow to answer in time: still on screen at once, and the header says these are the saved menus. A newer
    # menu is out meanwhile: each answer comes too late to show, but is kept, so the phone catches up over the next opens
    d["tips"] = d["tips"] + ["Very weak signal check: a newer menu still."]
    d["hash"] = "later-" + d["hash"]
    rf.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    ix["built"] = "2099-02-01T00:00:00Z"
    next(r for r in ix["restaurants"] if r["id"] == ids[0])["hash"] = d["hash"]
    (tmp / "data" / "restaurants.json").write_text(json.dumps(ix, ensure_ascii=False), encoding="utf-8")
    lag["s"] = 6
    t0 = time.monotonic()
    page.reload(wait_until="commit")
    page.wait_for_selector("#list .row", timeout=15000)
    shown2 = time.monotonic() - t0
    page.wait_for_timeout(9000)  # the index, then each menu, waits up to 4s for the network before using the saved copy
    line = guide_line(page).inner_text()
    if shown2 > 1.5 or "offline" not in line.lower():
        problems.append(f"very weak signal: the app took {shown2:.1f}s to appear and the header says {line!r}")
    # the same 6s signal on the next opens: the index that came late is on the phone now, then the menu it names
    opens = 0
    for opens in range(1, 4):
        page.reload(wait_until="commit")
        page.wait_for_selector("#list .row", timeout=15000)
        page.wait_for_timeout(11500)  # 4s for the index, 4s for the menu, and the late answers land by 10s
        if "Very weak signal check" in (page.evaluate("localStorage.getItem('gf-data-v2')") or ""):
            break
    else:
        problems.append("very weak signal: answers that came after the 4s wait were thrown away, so three more opens on a 6s signal never showed the newer menu")
    lag["s"] = 0
    print(f"weak signal: unchanged menus answered {sorted(set(codes))} and no menu file was asked for; on screen in {shown:.1f}s with a 1.2s network, then "
          f"'Menus updated'; in {shown2:.1f}s with a 6s one, then {line!r}, and the newer menu after {opens} more opens")
    ctx.close()
    httpd3.shutdown()
    shutil.rmtree(tmp.parent, ignore_errors=True)
    return problems


def check_o4(env):
    base, browser = env.base, env.browser
    problems = []
    # O4: a simple error log. The last 20 errors stay on the phone, and Settings copies them with the app version and menu date
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    ctx.grant_permissions(["clipboard-read", "clipboard-write"], origin=base.rstrip("/"))
    ctx.add_init_script("localStorage.setItem('gf-selected', 'all')")
    page = ctx.new_page()  # no pageerror handler here: the errors are on purpose
    page.goto(base + "#all")
    page.wait_for_selector("#list .row")
    v = re.search(r"const APP_VERSION = (\d+);", (SITE / "app.js").read_text(encoding="utf-8")).group(1)
    page.evaluate("setTimeout(() => { throw new Error('Test error one'); })")
    page.evaluate("void Promise.reject(new Error('Test rejection two'))")
    page.wait_for_timeout(300)
    logged = json.loads(page.evaluate("localStorage.getItem('gf-errors')"))
    if [e["msg"] for e in logged] != ["Uncaught Error: Test error one", "Unhandled: Test rejection two"] or any(e["v"] != int(v) for e in logged):
        problems.append(f"error log: recorded {[e['msg'] for e in logged]}")
    for n in range(25):
        page.evaluate(f"setTimeout(() => {{ throw new Error('Burst {n}'); }})")
    page.wait_for_timeout(500)
    logged = json.loads(page.evaluate("localStorage.getItem('gf-errors')"))
    if len(logged) != 20 or logged[-1]["msg"] != "Uncaught Error: Burst 24" or logged[0]["msg"] != "Uncaught Error: Burst 5":
        problems.append(f"error log: kept {len(logged)} errors, from {logged[0]['msg']!r} to {logged[-1]['msg']!r}; expected the last 20")
    page.reload()
    page.wait_for_selector("#list .row")
    open_settings(page)
    if "20 errors recorded" not in page.locator("#errorCount").inner_text():
        problems.append(f"error log: Settings says {page.locator('#errorCount').inner_text()!r} after a reload, expected 20 errors")
    page.locator("#copyDetails").click()
    page.wait_for_timeout(300)
    copied = page.evaluate("navigator.clipboard.readText()")
    built = json.loads((SITE / "data" / "restaurants.json").read_text(encoding="utf-8"))["built"]
    for want in (f"app version {v}", f"Menus built: {built}", "Last 20 errors:", "Burst 24", "(v" + v + ")"):
        if want not in copied:
            problems.append(f"error log: the copied details don't include {want!r}")
    if re.search(r"Burst [0-4](?!\d)", copied):
        problems.append("error log: the copied details include an error older than the last 20")
    print(f"error log: {len(logged)} kept of 30, survives a reload, copied with version {v} and menu date")
    ctx.close()
    return problems


def check_f12(env):
    base, ids, browser = env.base, env.ids, env.browser
    problems = []
    # F12: what changed since you last looked. The phone keeps each restaurant's menu as you last saw it and compares
    # the newest with that, so a guide you never saw (two out between visits) can't hide an item that now contains gluten
    sb_now = menu_of("starbucks-uk")
    trim = lambda d: {"source": d["source"], "guide": {k: d["guide"][k] for k in ("title", "version") if d["guide"].get(k)},
                      "items": [{k: i[k] for k in ("name", "section", "order", "ok", "not", "note") if k in i} for i in d["items"]],
                      "avoid": [{k: a[k] for k in ("name", "section", "gluten") if k in a} for a in d["avoid"]]}
    COUNT_LABELS = (("nowAvoid", "now contain gluten"), ("nowOk", "no longer to avoid"), ("changed", "ordered differently"),
                    ("added", "new"), ("removed", "gone"))
    count_text = lambda c: ", ".join(f"{len(c[k])} {label}" for k, label in COUNT_LABELS if c[k])

    def looked_ctx(baseline, extra=""):
        c = browser.new_context(color_scheme="light", **IPHONE)
        c.add_init_script("if (!sessionStorage.getItem('seeded')) { sessionStorage.setItem('seeded', '1');"
                          "localStorage.setItem('gf-selected', 'all'); localStorage.setItem('gf-changes-seen', '[]');"
                          f"localStorage.setItem('gf-looked', JSON.stringify({{'starbucks-uk': {json.dumps(baseline)}}})); {extra} }}")
        return c

    # 1. you last looked at the real summer drinks guide; two guides have come out since
    summer = json.loads((SITE.parent / "tests" / "fixtures" / "changes" / "starbucks-drinks-summer-2026.json").read_text(encoding="utf-8"))
    want = py_changes.compare(summer, trim(sb_now))
    ctx = looked_ctx(summer)
    page = ctx.new_page()
    page.goto(base + "#starbucks-uk")
    page.wait_for_selector("#list .row")
    news = norm_ws(page.locator("#news").inner_text()) if page.locator("#news").is_visible() else ""
    if "has new guides" not in news or f"Since the {want['since']} guide you last looked at" not in news or count_text(want) not in news:
        problems.append(f"since you last looked (summer guide): the note says {news!r}, expected {count_text(want)!r} since {want['since']}")
    page.locator("#news [data-news]").click()
    page.wait_for_selector("#changes[open]")
    parts = page.locator("#changesBody h3.chg-part").all_text_contents()
    if parts != ["Since you last looked", "This guide's own list"]:
        problems.append(f"since you last looked: What changed shows {parts}, expected both lists")
    page.keyboard.press("Escape")
    ctx.close()

    # 2. a drink that had no gluten listed when you last looked is now on the Avoid list, and one is ordered differently
    gone_bad = sb_now["avoid"][0]
    moved = next(i for i in sb_now["items"] if i.get("order") in ("any", "except") and not i.get("role"))
    base_menu = trim(sb_now)
    base_menu["source"], base_menu["guide"] = "an-older-guide.pdf", {"title": "Spring Beverages"}
    base_menu["avoid"] = [a for a in base_menu["avoid"] if a["name"] != gone_bad["name"]]
    base_menu["items"].append({"name": gone_bad["name"], "section": gone_bad["section"], "order": "asis"})
    for i in base_menu["items"]:
        if i["name"] == moved["name"] and i["section"] == moved["section"]:
            i.update(order="asis", ok=[], **{"not": []})
    want = py_changes.compare(base_menu, trim(sb_now))
    ctx = looked_ctx(base_menu)
    page = ctx.new_page()
    page.goto(base + "#starbucks-uk")
    page.wait_for_selector("#list .row")
    row = page.locator("#news .news-row").first
    if not row.count() or "bad" not in (row.get_attribute("class") or "") or "1 now contain gluten" not in row.inner_text():
        problems.append(f"since you last looked: no red note for the drink that now contains gluten ({row.inner_text() if row.count() else None!r})")
    search_for(page, gone_bad["name"])
    avoid_row = page.locator("#avoid .row", has=page.locator(".nm", has_text=gone_bad["name"])).first
    if not avoid_row.count() or "Now contains gluten" not in avoid_row.inner_text():
        problems.append(f"since you last looked: {gone_bad['name']!r} on the Avoid list isn't marked 'Now contains gluten'")
    else:
        avoid_row.locator("summary").click()
        if "you last looked at" not in avoid_row.locator(".detail").inner_text():
            problems.append("since you last looked: the item's note doesn't say it's since the guide you last looked at")
    search_for(page, moved["name"])
    mrow = page.locator("#list .row", has=page.locator(".nm", has_text=moved["name"])).first
    if not mrow.count() or "Order changed" not in mrow.inner_text():
        problems.append(f"since you last looked: {moved['name']!r} isn't marked 'Order changed'")
    search_for(page, "")
    page.locator("#news [data-news]").first.click()
    page.wait_for_selector("#changes[open]")
    body = page.locator("#changesBody").inner_text()
    if gone_bad["name"] not in body or "Now contain gluten (1)" not in body.replace("NOW CONTAIN", "Now contain"):
        problems.append(f"since you last looked: What changed doesn't list {gone_bad['name']!r} as now containing gluten")
    page.keyboard.press("Escape")
    # 3. Dismiss: that's looked at; the note doesn't come back, and the next comparison starts from here
    page.locator("#news [data-seen]").first.click()
    page.reload()
    page.wait_for_selector("#list .row")
    base_now = page.evaluate("JSON.parse(localStorage.getItem('gf-looked'))['starbucks-uk'].source")
    if page.locator("#news").is_visible() or base_now != sb_now["source"]:
        problems.append(f"since you last looked: after Dismiss the note is {'still there' if page.locator('#news').is_visible() else 'gone'}, and the phone's copy is {base_now!r}")
    ctx.close()

    # an item listed when you last looked that's now the app's own doubt (Check in store, no gluten named) is said to be
    # now to check in store, as the Avoid list says, not to contain gluten
    doubted = next(((rid, a) for rid in ids for a in menu_of(rid)["avoid"] if a.get("tag") == "Check in store" and not a.get("gluten")), None)
    if doubted:
        rid, a = doubted
        older = trim(menu_of(rid))
        older["source"], older["guide"] = "an-older-guide.pdf", {"title": "Older menu"}
        older["avoid"] = [x for x in older["avoid"] if (x["name"], x["section"]) != (a["name"], a["section"])]
        older["items"].append({"name": a["name"], "section": a["section"], "order": "asis"})
        ctx = browser.new_context(color_scheme="light", **IPHONE)
        ctx.add_init_script("if (!sessionStorage.getItem('seeded')) { sessionStorage.setItem('seeded', '1');"
                            "localStorage.setItem('gf-selected', 'all'); localStorage.setItem('gf-changes-seen', '[]');"
                            f"localStorage.setItem('gf-looked', JSON.stringify({{{json.dumps(rid)}: {json.dumps(older)}}})); }}")
        page = ctx.new_page()
        page.goto(base + f"#{rid}")
        page.wait_for_selector("#list .row")
        note = page.locator("#news .news-row").first.inner_text() if page.locator("#news .news-row").count() else ""
        if "1 now to check in store" not in note or "now contain gluten" in note:
            problems.append(f"{rid}: the note for {a['name']!r}, now the app's doubt, says {note!r}")
        search_for(page, a["name"])
        avoid_row = page.locator("#avoid .row", has=page.locator(".nm", has_text=a["name"])).first
        if not avoid_row.count() or "Now to check in store" not in avoid_row.inner_text():
            problems.append(f"{rid}: {a['name']!r} on the Avoid list isn't marked 'Now to check in store'")
        search_for(page, "")
        page.locator("#news [data-news]").first.click()
        page.wait_for_selector("#changes[open]")
        body = page.locator("#changesBody").inner_text().lower()
        if "now to check in store (1)" not in body:  # the guide's own list may still have real gluten changes
            problems.append(f"{rid}: What changed doesn't list {a['name']!r} as now to check in store")
        page.keyboard.press("Escape")
        ctx.close()

    # 4. updating from an older app: the menus already on the phone become what you last looked at, with no false alarm
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    ctx.add_init_script("localStorage.setItem('gf-selected', 'all')")
    page = ctx.new_page()
    page.goto(base + "#starbucks-uk")
    page.wait_for_selector("#list .row")
    page.evaluate("localStorage.removeItem('gf-looked'); localStorage.setItem('gf-changes-seen', JSON.stringify(JSON.parse(localStorage.getItem('gf-data-v2')).restaurants.map((r) => r.id + '@' + r.source)))")
    page.reload()
    page.wait_for_selector("#list .row")
    kept = page.evaluate("Object.keys(JSON.parse(localStorage.getItem('gf-looked') || '{}')).length")
    if kept != len(ids) or page.locator("#news").is_visible():
        problems.append(f"updating the app: {kept} restaurants remembered (expected {len(ids)}), note showing: {page.locator('#news').is_visible()}")
    ctx.close()

    # 5. when you last looked at exactly the guide the build compared with, the two lists agree and only one shows
    theirs = sb_now.get("changes") or {}
    if theirs.get("added"):
        added = {(x["section"], x["name"]) for x in theirs["added"]}
        prior = trim(sb_now)
        prior["source"], prior["guide"] = theirs["sinceSource"], {"title": theirs["since"]}
        prior["items"] = [i for i in prior["items"] if (i["section"], i["name"]) not in added]
        for k in ("removed", "nowOk", "changed", "nowAvoid"):
            if theirs.get(k):
                prior = None
                break
        if prior:
            ctx = looked_ctx(prior)
            page = ctx.new_page()
            page.goto(base + "#starbucks-uk")
            page.wait_for_selector("#list .row")
            news = page.locator("#news").inner_text() if page.locator("#news").is_visible() else ""
            if "has a new guide" not in news:
                problems.append(f"since you last looked (same as the guide's list): the note says {news!r}")
            page.locator("#news [data-news]").first.click()
            page.wait_for_selector("#changes[open]")
            if page.locator("#changesBody h3.chg-part").count():
                problems.append("since you last looked: the two lists agree but What changed shows both")
            ctx.close()
    print("since you last looked: a missed guide, a drink now on the Avoid list and a changed order are all shown and marked; "
          "Dismiss moves the starting point; updating the app raises no false alarm; agreeing lists show once")
    return problems


def check_x5(env):
    base, index, browser = env.base, env.index, env.browser
    problems = []
    # X5: a restaurant's own name at the start of a search in All restaurants narrows to it
    # ("pret latte" means lattes at Pret), and an everyday word finds the menu's own word ("chips" -> "fries")
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    ctx.add_init_script("localStorage.setItem('gf-selected', 'all')")
    page = ctx.new_page()
    page.goto(base + "#all")
    page.wait_for_selector("#list .row")
    for q, want_restaurant, want_name in (("pret latte", "Pret A Manger", "latte"), ("five guys fries", "Five Guys", "fries")):
        search_for(page, q)
        page.wait_for_timeout(300)
        heads = page.locator("#list .rest-h").all_inner_texts()
        if any(want_restaurant not in h for h in heads) or not heads:
            problems.append(f"search {q!r}: restaurant headings are {heads}, expected only {want_restaurant!r}")
        names = [r["name"] for r in page.evaluate(ROWS_JS)]
        if not any(want_name in n.lower() for n in names):
            problems.append(f"search {q!r}: no row named like {want_name!r} ({names})")
    search_for(page, "chips")
    page.wait_for_timeout(300)
    names = [r["name"] for r in page.evaluate(ROWS_JS)]
    if not any("fries" in n.lower() for n in names):
        problems.append(f"search 'chips': no Fries found, the everyday-word alias isn't matching ({names})")
    # a short word or the start of a food word isn't a restaurant: "a latte" is everyone's lattes, not Pret A Manger's,
    # and "str" (typing "strawberry") isn't Blank Street
    for q in ("a latte", "str"):
        search_for(page, q)
        page.wait_for_timeout(300)
        heads = page.locator("#list .rest-h").all_inner_texts()
        if len(heads) < 2:
            problems.append(f"search {q!r}: narrowed to {heads}, as if it named a restaurant")
    search_for(page, "")
    # a restaurant built from two guides (Starbucks: drinks and food) names both in the footer, by their own titles
    two = next((r for r in index["restaurants"] if len(menu_of(r["id"]).get("guides") or []) > 1), None)
    if two:
        titles = [g["title"].lower() for g in menu_of(two["id"])["guides"] if g.get("title") and g["title"] != "Allergen guide"]
        want = " and ".join([", ".join(titles[:-1]), titles[-1]]) + " guides" if len(titles) > 1 else None
        if want and want not in page.locator("#sources").inner_text():
            problems.append(f"footer: {two['name']}'s guide name doesn't name both guides ({want!r})")
    search_for(page, "")
    print("search: a restaurant's own name narrows results, and 'chips' finds 'fries'")
    ctx.close()
    return problems


def check_x6(env):
    base, browser = env.base, env.browser
    problems = []
    # X6: a saved favourite that's changed shows in full on its own restaurant's page and on All,
    # but elsewhere only a short line points to where it is
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    ctx.add_init_script("localStorage.setItem('gf-favourites', JSON.stringify("
                         "['pret-uk|Hot drinks|Gone From Pret','starbucks-uk|Hot drinks|Gone From Starbucks']))")
    page = ctx.new_page()
    page.goto(base + "#five-guys-uk")
    page.wait_for_selector("#list .row")
    alert = page.locator("#favAlert")
    if alert.is_hidden():
        problems.append("favourites changed elsewhere: the alert doesn't show on an unrelated restaurant's page")
    text = alert.inner_text()
    if "saved item" not in text or "Pret" not in text or "Starbucks" not in text:
        problems.append(f"favourites changed elsewhere: short line is {text!r}, expected to name both restaurants")
    if "Gone From Pret" in text:
        problems.append("favourites changed elsewhere: the full warning shows on an unrelated restaurant's page")
    page.locator("[data-gotorest]").first.click()
    page.wait_for_selector("#list .row")
    if "pret-uk" not in page.url or "Gone From Pret" not in page.locator("#favAlert").inner_text():
        problems.append(f"favourites changed: following the line (url {page.url!r}) doesn't show Pret's full warning")
    open_restaurant(page, "all")
    page.wait_for_selector("#list .row")
    allt = page.locator("#favAlert").inner_text()
    if "Gone From Pret" not in allt or "Gone From Starbucks" not in allt:
        problems.append(f"favourites changed: All doesn't show both full warnings ({allt!r})")
    print("favourites changed: short line elsewhere, full detail on its own page and on All")
    ctx.close()
    return problems


def check_x3(env):
    base, browser = env.base, env.browser
    problems = []
    # X3: "What changed" stays reopenable from Warnings and from Settings, even once the dismissable news banner is gone
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    page = ctx.new_page()
    page.goto(base + "#starbucks-uk")
    page.wait_for_selector("#list .row")
    if page.locator("#news").is_visible():
        page.locator("#news [data-seen]").click()
    page.locator("#openWarnings").click()
    page.wait_for_selector("#warnings[open]")
    link = page.locator("#warnBody [data-whatchanged]")
    if not link.count():
        problems.append("starbucks-uk: no 'What changed' link in Warnings once the news banner is dismissed")
    else:
        link.first.click()
        page.wait_for_selector("#changes[open]")
        if not page.locator("#changesBody").inner_text().strip():
            problems.append("starbucks-uk: 'What changed' from Warnings opened an empty dialog")
        page.keyboard.press("Escape")
    page.keyboard.press("Escape")
    open_settings(page)
    if not page.locator("#infoSources [data-whatchanged]").count():
        problems.append("starbucks-uk: no 'What changed' link in Settings, 'Menus in this app'")
    print("what changed: reopenable from Warnings and Settings once the news banner is dismissed")
    ctx.close()
    return problems


def check_x9(env):
    base, browser = env.base, env.browser
    problems = []
    # X9: the out-of-date banner stays on a restaurant's own page while searching, and its staff cards say it too
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    page = ctx.new_page()
    stale_id = next((r["id"] for r in env.index["restaurants"] if (r.get("guide") or {}).get("validUntil", "9") < time.strftime("%Y-%m-%d")), None)
    if not stale_id:
        print("out-of-date guide: none today, so its banner and staff card can't be checked")
        return problems
    page.goto(base + f"#{stale_id}")
    page.wait_for_selector("#list .row")
    if not page.locator("#stale").is_visible():
        problems.append(f"{stale_id}: the out-of-date banner isn't showing")
    search_for(page, menu_of(stale_id)["items"][0]["name"].split()[0].lower())
    page.wait_for_timeout(200)
    if not page.locator("#stale").is_visible():
        problems.append(f"{stale_id}: the out-of-date banner goes while searching")
    search_for(page, "")
    ends = menu_of(stale_id)["guide"]["validUntil"]
    fresh_id = next(r["id"] for r in env.index["restaurants"] if (r.get("guide") or {}).get("validUntil", "9") >= time.strftime("%Y-%m-%d"))
    for rid, old in ((stale_id, True), (fresh_id, False)):
        page.goto(base + f"#{rid}")
        page.wait_for_selector("#list .row .staff-btn", state="attached")
        page.locator("#list details.row", has=page.locator(".staff-btn")).first.locator("summary").click()
        page.locator("#list details.row[open] .staff-btn").first.click()
        page.wait_for_selector("#staff[open]")
        said = norm_ws(page.locator("#staffBody").inner_text())
        if ("may be out of date" in said) != old or (old and ends[:4] not in said):
            problems.append(f"{rid}: its staff card {'does not say' if old else 'says'} the guide may be out of date: {said[-200:]!r}")
        close_sheet(page, "staff")
    print(f"out-of-date guide ({stale_id}): its banner stays while searching, and its staff card says so")
    ctx.close()
    # the app left open past a guide's last day, or for weeks with no signal, says so when it's next looked at, and the
    # row being read stays open. Only a guide that names its season is said to have covered up to a date
    back = "document.dispatchEvent(new Event('visibilitychange'))"
    now = time.strftime("%Y-%m-%d")
    guides = [r for r in env.index["restaurants"] if r["guide"]["validUntil"] >= now]
    for r in [x for x in (next((g for g in guides if g["guide"].get("runs")), None), next((g for g in guides if not g["guide"].get("runs")), None)) if x]:
        last = datetime.fromisoformat(r["guide"]["validUntil"] + "T12:00:00")
        ctx = browser.new_context(color_scheme="light", service_workers="block", **IPHONE)
        page = ctx.new_page()
        page.clock.install(time=last)
        page.goto(base + f"#{r['id']}")
        page.wait_for_selector("#list .row")
        if page.locator("#stale").is_visible():
            problems.append(f"{r['id']}: out of date on its guide's last day")
        page.locator("#list details.row summary").first.click()
        page.clock.set_system_time(last + timedelta(days=1))
        page.evaluate(back)
        try:
            page.wait_for_selector("#stale:not([hidden])", timeout=3000)
        except PlaywrightTimeout:
            problems.append(f"{r['id']}: no out-of-date banner when the app is looked at again the day after its guide ends")
        said = page.locator("#stale").inner_text()
        if ("covered up to" in said) != bool(r["guide"].get("runs")):
            problems.append(f"{r['id']}: the banner gives the wrong kind of date: {said!r}")
        if not page.locator("#list details.row[open]").count():
            problems.append(f"{r['id']}: the row being read closed when the day changed")
        page.route("**/data/**", lambda route: route.abort())
        for days in (2, 15):  # the signal goes, then stays away for two weeks
            page.clock.set_system_time(last + timedelta(days=days))
            page.evaluate(back)
            page.wait_for_timeout(300)
        if not page.locator("#age").is_visible():
            problems.append(f"{r['id']}: two weeks with no signal and the page doesn't say how old the menus are")
        ctx.close()
    print("left open: the out-of-date banner and the menus' age show when the app is looked at again")
    return problems


def check_x11(env):
    base, browser = env.base, env.browser
    problems = []
    # X11: the toast sits within both edges and doesn't need a tall oval for a two-restaurant message
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    page = ctx.new_page()
    page.goto(base + "#five-guys-uk")
    page.wait_for_selector("#list .row")
    page.evaluate("document.getElementById('toast').textContent = 'New guides: Pret, Starbucks';"
                   "document.getElementById('toast').classList.add('show');")
    box = page.locator("#toast").bounding_box()
    vw = IPHONE["viewport"]["width"]
    if box["x"] < 8 or box["x"] + box["width"] > vw - 8:
        problems.append(f"toast: box {box} isn't within the screen's edges (viewport {vw}px wide)")
    if box["height"] > 50:
        problems.append(f"toast: 'New guides: Pret, Starbucks' is {box['height']:.0f}px tall, more than one line")
    print(f"toast: 'New guides: Pret, Starbucks' fits in {box['width']:.0f}x{box['height']:.0f}")
    ctx.close()
    return problems


def check_x12(env):
    base, browser = env.base, env.browser
    problems = []
    # X12: the Send button doesn't touch the field above it
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    page = ctx.new_page()
    page.goto(base + "#knoops-uk")
    page.wait_for_selector("#list .row")
    open_settings(page)
    page.locator("#openUpload").click()
    page.wait_for_selector("#upload[open]")
    field_box = page.locator("label.field", has=page.locator("#shareName")).bounding_box()
    btn_box = page.locator("#shareSend").bounding_box()
    gap = btn_box["y"] - (field_box["y"] + field_box["height"])
    if gap < 8:
        problems.append(f"Add a menu: the Send button sits {gap:.0f}px from the field above it")
    print(f"Add a menu: Send button is {gap:.0f}px below the field above it")
    ctx.close()
    return problems


def check_add_a_menu_with_the(env):
    base, browser = env.base, env.browser
    problems = []
    # Add a menu with the owner's key: one commit per upload, retries, rate limits and expired keys
    problems += upload_checks(browser, base, "Chromium")
    return problems


def check_f3(env):
    base, browser = env.base, env.browser
    problems = []
    # F3: the app asks the phone to keep its storage, and says the answer in Settings
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    page = ctx.new_page()
    page.goto(base + "#knoops-uk")
    page.wait_for_selector("#list .row")
    page.wait_for_timeout(300)
    open_settings(page)
    state = page.locator("#storageState")
    if state.is_hidden():
        problems.append("Settings: the storage line doesn't show (navigator.storage should be available in Chromium)")
    elif not state.inner_text().strip():
        problems.append("Settings: the storage line is empty")
    print(f"storage: {'hidden' if state.is_hidden() else state.inner_text()!r}")
    ctx.close()
    return problems


def check_o6(env):
    base, browser = env.base, env.browser
    problems = []
    # O6: a content security policy is in place
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    page = ctx.new_page()
    page.goto(base + "#all")
    csp = page.evaluate("document.querySelector('meta[http-equiv=\"Content-Security-Policy\"]')?.content || ''")
    for want in ("script-src 'self'", "connect-src 'self' https://api.github.com", "object-src 'none'"):
        if want not in csp:
            problems.append(f"content security policy is missing {want!r} ({csp!r})")
    print(f"content security policy: {csp!r}")
    ctx.close()
    return problems


def check_tap_through_one_restaurant(env):
    base, ids, browser, args = env.base, env.ids, env.browser, env.args
    problems = []
    # tap through one restaurant
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(f"page error: {e}"))
    page.goto(base + f"#{ids[0]}")
    page.wait_for_selector("#list .row")
    first = page.locator("#list .row").first
    name = first.locator(".nm").inner_text().split("\n")[0].strip()
    first.locator("summary").click()
    first.locator(".staff-btn").click()
    page.wait_for_selector("#staff[open]")
    shown = page.locator("#staff .staff-name").inner_text().strip()
    if shown != name:
        problems.append(f"Show staff: card shows {shown!r}, expected {name!r}")
    if args.shots:
        page.screenshot(path=str(args.shots / "staff-card.png"))
    page.locator("#staff .link-btn").click()
    first.locator(".fav-btn").click()
    if "Saved" not in first.locator(".fav-btn").inner_text():
        problems.append("Save: the button didn't change to Saved")
    before = page.locator("#list .row").count()
    # Avoid: always shown (Needs a change isn't, on a menu with nothing in it, such as this one may be)
    set_filter(page, "gluten")
    after = page.locator("#list .row").count()
    if after > before:
        problems.append(f"Status button: list grew from {before} to {after} rows")
    page.reload()
    page.wait_for_selector("#avoid .row")
    open_filters(page)
    if status_button(page, "gluten").get_attribute("aria-pressed") != "true":
        problems.append("Status button choice wasn't remembered after reloading")
    problems += [f"tap-through: {e}" for e in errors]
    print(f"tap-through on {ids[0]}: staff card for {name!r}, status filter {before} -> {after} rows")
    ctx.close()
    return problems


def check_f7_map(env):
    base, browser, cities, cid = env.base, env.browser, env.cities, env.cid
    problems = []
    # F7: the Map chip on a city page draws one pin per location, a pin's Open opens that place's row, and the map
    # goes away when the chip is tapped again. OpenStreetMap's tiles are answered here with a blank tile, so the
    # check neither needs signal nor fetches from their server.
    c = cities[cid]
    ctx, page, errors = visit(browser, base + f"#{cid}", wait="#cityList .row")
    page.route("https://tile.openstreetmap.org/**", lambda route: route.fulfill(status=200, content_type="image/png", body=PNG))
    chip(page, "map").click()
    page.wait_for_selector("#cityMap .leaflet-interactive", timeout=15000)
    page.wait_for_timeout(500)
    want = sum(len(p["locations"]) for p in c["places"])
    pins = page.locator("#cityMap path.leaflet-interactive").count()
    if pins != want:
        problems.append(f"map: {pins} pins for {want} locations in {cid}")
    if chip(page, "map").get_attribute("aria-pressed") != "true":
        problems.append("map: the Map chip isn't shown as pressed while the map is open")
    if "OpenStreetMap" not in page.locator("#cityMap .leaflet-control-attribution").inner_text():
        problems.append("map: no OpenStreetMap attribution")
    # a pin's popup opens the place's row
    page.locator("#cityMap path.leaflet-interactive").first.click(force=True)
    page.wait_for_selector("#cityMap .leaflet-popup [data-place-open]", timeout=5000)
    # the pins, the zoom buttons and a popup's close button are each a fingertip wide (44pt), as on the map page
    small = page.evaluate("""() => [...document.querySelectorAll('#cityMap path.leaflet-interactive, #cityMap .leaflet-bar a, #cityMap a.leaflet-popup-close-button')]
        .map((e) => [e.getBoundingClientRect(), e]).filter(([r]) => r.width < 43.5 || r.height < 43.5)
        .map(([r, e]) => (e.getAttribute('class') || e.tagName) + ' ' + Math.round(r.width) + 'x' + Math.round(r.height)).slice(0, 4)""")
    if small or not page.locator("#cityMap a.leaflet-popup-close-button").count() or page.locator("#cityMap .leaflet-bar a").count() < 2:
        problems.append(f"map: on the city map these are smaller than a fingertip (or missing): {small}")
    name = page.locator("#cityMap .leaflet-popup [data-place-open]").get_attribute("data-place-open")
    page.locator("#cityMap .leaflet-popup [data-place-open]").click()
    page.wait_for_timeout(300)
    opened = page.locator(f'#cityList details.row[open][data-place="{name}"]').count()
    if not opened:
        problems.append(f"map: Open on {name!r}'s pin didn't open its row")
    page.evaluate("window.scrollTo(0, 0)")
    page.wait_for_selector(HEADER_SHOWN)
    page.wait_for_timeout(300)
    chip(page, "map").click()
    page.wait_for_timeout(300)
    if page.locator("#cityMap").count():
        problems.append("map: still there after the chip was tapped again")
    problems += [f"map: {e}" for e in errors]
    print(f"map: {pins} pins in {cid}, a pin opens {name!r}, chip toggles it off")
    ctx.close()
    return problems


def branch_list(index, at, rows):
    """A data/branches.json for the checks: rows are (restaurant id, km due north of at, street, opening_hours)."""
    ids = [r["id"] for r in index["restaurants"] if r.get("osm")]
    dlat = 1 / 111.2
    return {"fetched": "2026-10-20", "chains": ids,
            "b": sorted([ids.index(rid), round(at["latitude"] + km * dlat, 5), at["longitude"], street, hours] for rid, km, street, hours in rows)}


def with_branches(browser, at, listing, init="", **kw):
    """A phone at `at` whose app gets `listing` as its branch list (None: the list is missing), with every request
    that leaves the app's own server recorded. The service worker is blocked, so the list isn't served from its cache."""
    ctx = browser.new_context(color_scheme="light", geolocation=at, permissions=["geolocation"], service_workers="block", **IPHONE, **kw)
    ctx.add_init_script("localStorage.setItem('gf-selected', 'all');" + init)
    out = []
    ctx.on("request", lambda r: out.append(r.url) if not r.url.startswith("http://127.0.0.1") else None)
    ctx.route("**/data/branches.json", lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps(listing))
              if listing is not None else route.fulfill(status=404, body=""))
    ctx.route("https://tile.openstreetmap.org/**", lambda route: route.fulfill(status=200, content_type="image/png", body=PNG))
    return ctx, out


def check_newer_menus_while_reading(env):
    """Newer menus arriving under an open row leave it open, with a note half typed still there. And while a check is slow,
    menus last checked over a week ago say how old they are, until the answer comes."""
    base, browser, index = env.base, env.browser, env.index
    problems = []
    rid = env.ids[0]
    ctx = browser.new_context(color_scheme="light", service_workers="block", **IPHONE)
    page = ctx.new_page()
    page.on("pageerror", lambda e: problems.append(f"newer menus: page error: {e}"))
    page.goto(base + f"#{rid}")
    page.wait_for_selector("#list .row")
    page.wait_for_timeout(500)
    # the next check is held back until the row is open and a note is being typed, then finds a newer menu
    newer = menu_of(rid)
    newer["tips"], newer["hash"] = newer["tips"] + ["A new tip."], "newer"
    idx = json.loads(json.dumps(index))
    next(r for r in idx["restaurants"] if r["id"] == rid)["hash"] = "newer"
    held = []
    ctx.route("**/data/restaurants.json", lambda route: held.append(route))
    ctx.route(f"**/data/r/{rid}.json", lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps(newer)))
    page.evaluate("localStorage.setItem('gf-last-checked', new Date(Date.now() - 9 * 864e5).toISOString())")
    page.reload()
    page.wait_for_selector("#list .row")
    if page.locator("#age").is_visible():
        problems.append("newer menus: the age line shows before the check has had a chance to answer")
    row = page.locator("#list .row").nth(1)
    slug = row.get_attribute("data-slug")
    row.locator("summary").click()
    row.locator("textarea[data-note]").type("half a no")
    page.wait_for_selector("#age:not([hidden])", timeout=8000)
    held[0].fulfill(status=200, content_type="application/json", body=json.dumps(idx))
    page.wait_for_selector('#toast.show:has-text("Menus updated")', timeout=8000)
    if page.locator("#age").is_visible():
        problems.append("newer menus: the age line stays after a good check")
    got = page.evaluate("() => { const t = document.activeElement; return [t.closest('.row') && t.closest('.row').open && t.closest('.row').dataset.slug, t.value]; }")
    if got != [slug, "half a no"]:
        problems.append(f"newer menus: the open row and its half-typed note became {got}, expected {[slug, 'half a no']}")
    ctx.close()
    print("newer menus: an open row and a half-typed note survive; a slow check says how old the menus are")
    return problems


def check_compare_chains(env):
    """Compare chains: every chain gives the same five rows, each quote is in its guide's notices word for word, three at
    most, and Back returns to Places. And only a chain whose own guide says it's accredited is ever said to say so."""
    base, browser = env.base, env.browser
    problems = []
    ctx, page, errors = visit(browser, base + "#places", wait="#pickList .pick-opt")
    page.locator('#pickList a[href="#compare"]').click()
    page.wait_for_selector("#compareChips button")
    if "Choose" not in page.locator("#compareList").inner_text():
        problems.append("compare: with nothing chosen it should offer the choice")
    for n in range(0, len(env.ids), 3):
        three = env.ids[n:n + 3]
        for rid in three:
            page.locator(f'#compareChips [data-compare="{rid}"]').click()
        for rid in three:
            card, m = page.locator(f'.cmp[data-id="{rid}"]'), menu_of(rid)
            heads, said = card.locator("dt").all_inner_texts(), [norm_ws(x["text"]) for x in m["notices"]]
            if len(heads) != 5 or any(not t.strip() for t in card.locator("dd").all_inner_texts()):
                problems.append(f"compare: {rid} has rows {heads}, expected five with something in each")
            for q in card.locator("blockquote").evaluate_all("(qs) => qs.map((q) => q.firstChild.textContent)"):
                if norm_ws(q) not in said:
                    problems.append(f"compare: {rid} quotes {q!r}, which isn't in its guide's notices")
            if (card.locator("dd").first.locator("blockquote").count() > 0) != any("accredit" in t.lower() for t in said):
                problems.append(f"compare: {rid} is wrong about whether its guide says it's accredited")
        if len(three) == 3 and len(env.ids) > n + 3 and n == 0:
            page.locator(f'#compareChips [data-compare="{env.ids[3]}"]').click()
            if page.locator(".cmp").count() != 3:
                problems.append("compare: a fourth chain was added")
            if env.args.shots:
                page.screenshot(path=str(env.args.shots / "compare.png"), full_page=True)
        for rid in three:
            page.locator(f'#compareChips [data-compare="{rid}"]').click()
    if page.evaluate("document.documentElement.scrollWidth > innerWidth"):
        problems.append("compare: the page scrolls sideways")
    page.go_back()
    page.wait_for_selector("#pickList .pick-opt")
    if page.evaluate("document.body.dataset.page") != "places":
        problems.append("compare: Back should return to Places")
    for rid in env.ids:
        page.goto(base + f"#{rid}")
        page.wait_for_selector("#list .row")
        page.locator("#openStrip:visible, #openWarnings:visible").first.click()
        page.wait_for_selector("#warnings[open]")
        ours = norm_ws(page.locator("#warnBody .w-intro").inner_text() + " " + page.locator("#certText").text_content() + " " + page.locator("#stripText").text_content())
        if ("accredited by Coeliac UK" in ours) != any("accredit" in x["text"].lower() for x in menu_of(rid)["notices"]):
            problems.append(f"{rid}: the app is wrong about whether its guide says it's accredited: {ours[:300]!r}")
        close_sheet(page, "warnings")
    ctx.close()
    print("compare: five rows for every chain, quotes word for word; accreditation claimed only where the guide says so")
    return problems + [f"compare: {e}" for e in errors]


def check_hungry_now(env):
    """Near me on What can I have?: one tap, with the look-around staying off, puts the chains near you first: open ones
    by distance, then hours not known, then closed. An open branch stands in for a nearer closed one of the same chain."""
    base, browser, index = env.base, env.browser, env.index
    problems = []
    a, b, c = [r["id"] for r in index["restaurants"] if r.get("osm") and any("hot" in i.get("cravings", []) for i in menu_of(r["id"])["items"])][-3:]
    at = {"latitude": 51.5308, "longitude": -0.1238}
    week, late = "Mo-Su 08:00-20:00; PH off", "Mo-Su 18:00-20:00"
    listing = branch_list(index, at, [(c, 0.1, "", late), (b, 0.2, "", ""), (a, 0.3, "Shut Street", late), (a, 0.6, "Open Street", week)])
    ctx, outside = with_branches(browser, at, listing)
    page = ctx.new_page()
    page.on("pageerror", lambda e: problems.append(f"hungry now: page error: {e}"))
    page.clock.set_fixed_time("2026-11-03T12:00:00+00:00")  # a Tuesday at midday
    page.goto(base + "#can/hot")
    page.wait_for_selector(".can-chain")
    heads = lambda: [[d.get_attribute("data-id"), norm_ws(d.locator("summary .po-main").inner_text())] for d in page.locator(".can-chain").all()]  # noqa: E731
    if any(" m " in t for _, t in heads()):
        problems.append("hungry now: distances show before Near me was tapped")
    page.locator("#canNearBtn").click()
    page.wait_for_selector('.can-chain[open] summary:has-text(" m ")', timeout=15000)
    got = heads()
    if [x for x, _ in got[:3]] != [a, b, c]:
        problems.append(f"hungry now: the order is {got[:4]}, expected open {a}, unknown {b}, closed {c}")
    for (_, text), want in zip(got, ("600 m · open until 20:00 (not bank holidays) · Open Street", "200 m · hours not known", "100 m · opens 18:00")):
        if want not in text:
            problems.append(f"hungry now: {text!r} doesn't say {want!r}")
    if page.evaluate("localStorage.getItem('gf-near-auto')") == "on":
        problems.append("hungry now: one tap switched the look-around on")
    if "OpenStreetMap" not in page.locator("#canNote").inner_text():
        problems.append("hungry now: the note doesn't say where the hours are from")
    if outside:
        problems.append(f"hungry now: requests left the phone: {outside[:3]}")
    if env.args.shots:
        page.wait_for_timeout(3500)
        page.screenshot(path=str(env.args.shots / "hungry-now.png"))
    ctx.close()
    # refused: it says so, and the list stays
    ctx = browser.new_context(color_scheme="light", service_workers="block", **IPHONE)
    page = ctx.new_page()
    page.goto(base + "#can/hot")
    page.wait_for_selector(".can-chain")
    page.locator("#canNearBtn").click()
    page.wait_for_selector('#canNearNote:has-text("Location Services")', timeout=15000)
    if not page.locator(".can-chain").count():
        problems.append("hungry now: with no location the list has gone")
    ctx.close()
    print("hungry now: open first, then hours not known, then closed; one tap leaves the look-around off")
    return problems


def check_f8_near_me(env):
    base, browser, index = env.base, env.browser, env.index
    problems = []
    # F8: Near me on All restaurants finds the app's chains within a kilometre in the branch list (data/branches.json,
    # fetched weekly by the publish job), lists them nearest first with their menu and directions, and keeps the answer.
    # Nothing about where you are leaves the phone. Without a list it shows the last answer and says why.
    chains = [r for r in index["restaurants"] if r.get("osm")]
    pret = next((r for r in chains if r["id"] == "pret-uk"), chains[0])
    other = next((r for r in chains if r["id"] != pret["id"]), None)
    at = {"latitude": 51.5308, "longitude": -0.1238}  # King's Cross
    rows_in = [(pret["id"], 0.3, "Euston Road", ""), (pret["id"], 0.8, "Euston Road", ""), (pret["id"], 5, "Far Away Road", "")]
    if other:
        rows_in.append((other["id"], 0.8, "", ""))
    listing = branch_list(index, at, rows_in)
    ctx, outside = with_branches(browser, at, listing)
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(f"page error: {e}"))
    page.on("console", lambda m: errors.append(f"console {m.type}: {m.text}") if m.type == "error" else None)
    page.goto(base)
    page.wait_for_selector("#sources:not(:empty)", state="attached")
    chip(page, "near me").click()
    page.wait_for_selector("#near[open] .near-list li", timeout=15000)
    rows = [norm_ws(t) for t in page.locator("#near .near-list li .nm").all_inner_texts()]
    want_first = f"{pret['name']} 300 m · Euston Road · 2 within 1 km"  # the branch 5 km away isn't counted
    if not rows or rows[0] != want_first:
        problems.append(f"near me: first row {rows[0] if rows else None!r}, expected {want_first!r}")
    if other and (len(rows) != 2 or not rows[1].startswith(f"{other['name']} 800 m")):
        problems.append(f"near me: rows {rows}, expected {other['name']} second at 800 m")
    if "list from 20 Oct" not in norm_ws(page.locator("#nearBody").inner_text()):
        problems.append("near me: doesn't say how old the branch list is")
    if outside:
        problems.append(f"near me: requests left the phone: {outside[:3]}")
    href = page.locator("#near .near-list li").first.locator("a").get_attribute("href")
    if not href.startswith("https://maps.apple.com/?ll="):
        problems.append(f"near me: directions link {href!r}")
    page.locator("#near .near-list li").first.locator("[data-gonear]").click()
    page.wait_for_timeout(300)
    if page.locator("#near[open]").count() or pret["name"] not in page_title(page).inner_text():
        problems.append("near me: Menu didn't open the restaurant's page")
    page.go_back()
    page.wait_for_selector(HOME_OPEN)
    if norm_ws(chip(page, "near me").inner_text()) != "Near me" or page.locator("#homeNear .pick-opt").count():
        problems.append("near me: Home shows what's near without the look-around, or its button isn't plain")
    saved = page.evaluate("localStorage.getItem('gf-near')")
    ctx.close()
    # no list on this phone yet: the last answer, with a note saying so
    ctx, _ = with_branches(browser, at, None, "localStorage.setItem('gf-near', " + json.dumps(saved) + ")")
    page = ctx.new_page()
    page.goto(base)
    page.wait_for_selector("#sources:not(:empty)", state="attached")
    chip(page, "near me").click()
    page.wait_for_selector("#near[open] .near-list li", timeout=15000)
    body = norm_ws(page.locator("#nearBody").inner_text())
    if "last answer" not in body or "today at" not in body or pret["name"] not in body or "isn't on this phone yet" not in body:
        problems.append(f"near me without the list: {body[:160]!r}")
    ctx.close()
    problems += [f"near me: {e}" for e in errors]
    # E1: the look around when the app opens. Switched on, permission granted: Home shows the nearest chains with their
    # distance and hours, Places gets a Near you group, a reload keeps both, and a row opens the chain's menu
    listing = branch_list(index, at, [(pret["id"], 0.3, "Euston Road", "24/7")] + rows_in[1:])
    near_rows = lambda: [norm_ws(t) for t in page.locator("#homeNear .pick-opt").all_inner_texts()]  # noqa: E731

    def settled():  # the look-around runs after the menus load: give it up to ten seconds to fill Home's list
        for _ in range(40):
            if near_rows():
                break
            page.wait_for_timeout(250)
        return near_rows()[0] if near_rows() else ""
    ctx, outside = with_branches(browser, at, listing, "localStorage.setItem('gf-near-auto', 'on')")
    page = ctx.new_page()
    # a call to anywhere the policy forbids is blocked before it's a request, so it shows only as a console error
    page.on("console", lambda m: problems.append(f"look around console {m.type}: {m.text}") if m.type == "error" else None)
    page.goto(base)
    for when in ("on opening", "after a reload"):
        first = settled()
        if not all(w in first for w in (pret["name"], "300 m", "open now", "Euston Road")) or norm_ws(chip(page, "near me").inner_text()) != "All near me":
            problems.append(f"look around {when}: Home's first row reads {first!r}, its button {chip(page, 'near me').inner_text()!r}")
        if when == "on opening":
            page.reload()
    open_places(page, "uk")
    heads = [norm_ws(t).lower() for t in page.locator("#pickList .group-h").all_inner_texts()]
    first = norm_ws(page.locator("#pickList .pick-opt").first.inner_text())
    if heads[:2] != ["near you", "chains"] or pret["name"] not in first or "300 m" not in first or "open now" not in first:
        problems.append(f"look around: Places starts with {heads[:2]}, first {first[:80]!r}")
    tab(page, "home").click()
    page.locator("#homeNear .pick-opt").first.click()
    page.wait_for_selector("#list .row")
    if page_title(page).inner_text() != pret["name"]:
        problems.append(f"look around: Home's first row opened {page_title(page).inner_text()!r}")
    if outside:
        problems.append(f"look around: requests left the phone: {outside[:3]}")
    ctx.close()
    # abroad (Alexanderplatz): the position is taken, but there's no UK chain to name
    ctx, _ = with_branches(browser, ALEX, listing, "localStorage.setItem('gf-near-auto', 'on')")
    page = ctx.new_page()
    page.goto(base)
    page.wait_for_selector("#sources:not(:empty)", state="attached")
    page.wait_for_timeout(1200)
    if near_rows() or norm_ws(chip(page, "near me").inner_text()) != "Near me":
        problems.append(f"look around: in Berlin Home lists {near_rows()}")
    if page.evaluate("localStorage.getItem('gf-near-granted')") != "1":  # it did run: the position was read
        problems.append("look around: in Berlin it never read the position")
    ctx.close()
    # not switched on: nothing on opening; the first answer to a tap offers the choice, and Keep checking switches it on
    ctx, _ = with_branches(browser, at, listing)
    page = ctx.new_page()
    page.goto(base)
    page.wait_for_selector("#sources:not(:empty)", state="attached")
    page.wait_for_timeout(1200)
    if near_rows() or page.evaluate("localStorage.getItem('gf-near-granted')") is not None:
        problems.append(f"look around: it ran on opening without being switched on ({near_rows()})")
    chip(page, "near me").click()
    page.wait_for_selector("#near[open] .near-list li", timeout=15000)
    if not page.locator("#near [data-near-ask]").count():
        problems.append("look around: the first answer doesn't offer Keep checking")
    page.locator('#near [data-near-auto="on"]').click()
    page.wait_for_timeout(300)
    if page.evaluate("localStorage.getItem('gf-near-auto')") != "on" or page.locator("#near [data-near-ask]").count():
        problems.append("look around: Keep checking didn't switch it on")
    page.keyboard.press("Escape")
    if pret["name"] not in settled():
        problems.append("look around: once switched on, Home doesn't show the nearest chain")
    ctx.close()
    print(f"near me: {rows}; nothing leaves the phone; without the list the last answer; the look around on opening: Home, Near you under Places, nothing abroad, the opt-in")
    return problems


def check_f16_live_map(env):
    base, browser, index, cities = env.base, env.browser, env.index, env.cities
    problems = []
    # F16: the Map tab. It follows the phone, draws the chains' branches from the branch
    # list for the part of the map on screen (none when zoomed out past a town), pins every city list's place, and a pin's
    # Menu or Open goes to the page or the row. Nothing but the map's tiles leaves the phone. Leaving it takes the map down, and Back finds it where it was.
    chains = [r for r in index["restaurants"] if r.get("osm")]
    pret = next((r for r in chains if r["id"] == "pret-uk"), chains[0])
    at = {"latitude": 51.5308, "longitude": -0.1238}  # King's Cross
    dlat = 1 / 111.2
    listing = branch_list(index, at, [(pret["id"], 0.3, "Euston Road", "24/7"), (pret["id"], -0.6, "", ""), (pret["id"], 30, "", "")])

    def opened(ctx):
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(f"page error: {e}"))
        page.on("console", lambda m: errors.append(f"console {m.type}: {m.text}") if m.type == "error" else None)
        page.goto(base + "#all")
        page.wait_for_selector("#list .row")
        tab(page, "map").click()
        page.wait_for_selector(MAP_OPEN + " #liveMap .leaflet-pane", state="attached", timeout=15000)
        return page, errors

    def until(page, test, ms=8000):
        for _ in range(ms // 100):
            if test():
                return True
            page.wait_for_timeout(100)
        return False

    status = lambda page: norm_ws(page.locator("#mapStatus").inner_text())  # noqa: E731
    dot = lambda page: page.locator("#liveMap path.you-dot").bounding_box()  # noqa: E731
    pin = lambda page: page.locator("#liveMap path.pin-branch").first.bounding_box()  # noqa: E731
    ctx, outside = with_branches(browser, at, listing)
    page, errors = opened(ctx)
    until(page, lambda: "branches" in status(page))
    want = "2 branches of the app's chains within 1.5 km of you. From OpenStreetMap's list of 20 Oct, which misses some; its hours may be out of date."
    if status(page) != want:
        problems.append(f"live map: the status reads {status(page)!r}, expected {want!r}")
    if not page.locator("#liveMap path.you-dot").count():
        problems.append("live map: no dot for where you are")
    branches = page.locator("#liveMap path.pin-branch").count()
    if branches != 2:
        problems.append(f"live map: {branches} branch pins on screen, expected 2 (the one 30 km away isn't)")
    places = page.locator("#liveMap path.pin-place").count()
    want_places = sum(1 for c in cities.values() for p in c["places"] for l in p["locations"] if l.get("lat") is not None)
    if places != want_places:
        problems.append(f"live map: {places} pins for the city lists' places, expected {want_places}")
    if "OpenStreetMap" not in page.locator("#liveMap .leaflet-control-attribution").inner_text():
        problems.append("live map: no OpenStreetMap attribution")
    # moving: the map follows (the pins move under a dot that stays put)
    before_dot, before_pin = dot(page), pin(page)
    ctx.set_geolocation({"latitude": at["latitude"] + 0.6 * dlat, "longitude": at["longitude"]})
    until(page, lambda: abs(pin(page)["y"] - before_pin["y"]) > 20, 4000)
    page.wait_for_timeout(500)
    if abs(pin(page)["y"] - before_pin["y"]) < 20 or abs(dot(page)["y"] - before_dot["y"]) > 20:
        problems.append(f"live map: after moving the dot went {before_dot['y']:.0f} -> {dot(page)['y']:.0f} and a pin {before_pin['y']:.0f} -> {pin(page)['y']:.0f}; the map didn't follow")
    # dragging the map away stops the following; zoomed out past a town the chains' pins go, with a hint saying why
    box = page.locator("#liveMap").bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] * 0.1
    page.mouse.move(x, y)
    page.mouse.down()
    for step in range(1, 21):
        page.mouse.move(x, y + box["height"] * 0.04 * step)
    page.mouse.up()
    page.wait_for_timeout(800)
    if not page.locator("#mapFollow").is_visible():
        problems.append("live map: after dragging the map away, there's no button back to you")
    for _ in range(4):
        page.locator("#liveMap .leaflet-control-zoom-out").click()
        page.wait_for_timeout(400)
    if page.locator("#liveMap path.pin-branch").count() or not page.locator("#mapHint").is_visible():
        problems.append(f"live map zoomed out: {page.locator('#liveMap path.pin-branch').count()} branch pins, hint showing {page.locator('#mapHint').is_visible()}")
    page.locator("#mapFollow").click()
    page.wait_for_timeout(800)
    if page.locator("#mapFollow").is_visible() or page.locator("#mapHint").is_visible() or not page.locator("#liveMap path.pin-branch").count():
        problems.append("live map: back to you, the pins didn't come back or the buttons are still showing")
    # a branch's Menu opens the chain's page and closes the map
    page.locator("#liveMap path.pin-branch").first.click(force=True)
    page.wait_for_selector("#liveMap .leaflet-popup [data-map-menu]", timeout=5000)
    popup = norm_ws(page.locator("#liveMap .leaflet-popup-content").inner_text())
    if pret["name"] not in popup or " away" not in popup:
        problems.append(f"live map: a branch's popup reads {popup!r}")
    page.wait_for_timeout(500)  # the map makes room for the popup
    left = pin(page)
    page.locator("#liveMap .leaflet-popup [data-map-menu]").click()
    page.wait_for_timeout(400)
    if page.locator(MAP_OPEN).count() or pret["name"] not in page_title(page).inner_text():
        problems.append("live map: Menu didn't open the chain's page")
    if page.locator("#liveMap .leaflet-pane").count():
        problems.append("live map: the map is still up after leaving the page")
    page.go_back()
    page.wait_for_selector("#liveMap path.pin-branch", state="attached", timeout=15000)
    page.wait_for_timeout(800)
    if not left or abs(pin(page)["y"] - left["y"]) > 160:  # the same streets, give or take the room the popup took
        problems.append(f"live map: Back found a branch's pin at {pin(page)}, left at {left}")
    off_map = [u for u in outside if not u.startswith("https://tile.openstreetmap.org/")]
    if off_map:
        problems.append(f"live map: requests left the phone other than map tiles: {off_map[:3]}")
    problems += [f"live map: {e}" for e in errors]
    ctx.close()
    # abroad: a word on why there are no chains, and a place's Open opens its row on its city's page
    ctx, _ = with_branches(browser, ALEX, listing)
    page, errors = opened(ctx)
    until(page, lambda: "Outside the UK" in status(page))
    if "Outside the UK" not in status(page):
        problems.append(f"live map abroad: status {status(page)!r}")
    for _ in range(2):  # out to the city, so some of its places are on screen
        page.locator("#liveMap .leaflet-control-zoom-out").click()
        page.wait_for_timeout(400)
    box = page.locator("#liveMap").bounding_box()
    inside = [b for b in (p.bounding_box() for p in page.locator("#liveMap path.pin-place").all())
              if b and box["x"] + 20 < b["x"] < box["x"] + box["width"] - 60 and box["y"] + 60 < b["y"] < box["y"] + box["height"] - 60]
    if not inside:
        problems.append("live map abroad: no place pins on screen around Alexanderplatz")
    else:
        page.mouse.click(inside[0]["x"] + inside[0]["width"] / 2, inside[0]["y"] + inside[0]["height"] / 2)
        page.wait_for_selector("#liveMap .leaflet-popup [data-map-place]", timeout=5000)
        b = page.locator("#liveMap .leaflet-popup [data-map-place]")
        name, cid = b.get_attribute("data-map-place"), b.get_attribute("data-city")
        b.click()
        page.wait_for_timeout(400)
        if page.locator(MAP_OPEN).count() or not page.locator(f'#cityList details.row[open][data-place="{name}"]').count():
            problems.append(f"live map abroad: Open on {name!r} didn't open its row on {cid}'s page")
    problems += [f"live map abroad: {e}" for e in errors]
    ctx.close()
    # location refused: the map still opens with every pin it can show, and says why there's no dot
    ctx = browser.new_context(color_scheme="light", service_workers="block", **IPHONE)
    ctx.add_init_script("localStorage.setItem('gf-selected', 'all')")
    ctx.route("**/data/branches.json", lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps(listing)))
    ctx.route("https://tile.openstreetmap.org/**", lambda route: route.fulfill(status=200, content_type="image/png", body=PNG))
    page, errors = opened(ctx)
    until(page, lambda: "Location is off" in status(page))
    if "Location is off" not in status(page) or page.locator("#liveMap path.you-dot").count():
        problems.append(f"live map without location: status {status(page)!r}")
    if page.locator("#liveMap path.pin-place").count() != want_places:
        problems.append("live map without location: the city lists' places aren't all pinned")
    problems += [f"live map without location: {e}" for e in errors]
    ctx.close()
    # no branch list on this phone yet: the map still opens, with the city lists' places, and says so
    ctx, _ = with_branches(browser, at, None)
    page, errors = opened(ctx)
    until(page, lambda: "isn't on this phone yet" in status(page), 4000)
    page.wait_for_timeout(1000)  # and a position arriving doesn't overwrite it
    if page.locator("#liveMap path.pin-branch").count() or page.locator("#liveMap path.pin-place").count() != want_places:
        problems.append("live map without the list: wrong pins")
    want = "The list of the chains' branches isn't on this phone yet: it downloads when the app has signal. Only the city lists' places show for now."
    if status(page) != want:
        problems.append(f"live map without the list: status {status(page)!r}")
    problems += [f"live map without the list: {e}" for e in errors if "404" not in e]
    ctx.close()
    print(f"live map: {branches} branches and {places} places pinned, the dot followed, zoomed out the chains go with a hint, "
          "Menu and Open, nothing but tiles left the phone, abroad, without location, without the list")
    return problems


def check_whats_new(env):
    base, browser = env.base, env.browser
    problems = []
    # What's new: the "Update N is live!" notification opens ?whatsnew (a query, so the release before reads it as
    # nothing), which shows each announced release's notes and then drops the query, so a reload doesn't open it again.
    # Settings opens it too, and its words keep to the app's rule on gluten free.
    notes = json.loads((SITE / "whatsnew.json").read_text(encoding="utf-8"))
    app_v = int(re.search(r"APP_VERSION = (\d+)", (SITE / "app.js").read_text(encoding="utf-8")).group(1))
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    ctx.add_init_script("localStorage.setItem('gf-selected', 'all')")
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(f"page error: {e}"))
    page.goto(base + "?whatsnew")
    page.wait_for_selector("#whatsNew[open] .news-items", timeout=15000)
    body = norm_ws(page.locator("#whatsNewBody").inner_text())
    if notes[0]["title"] not in body or f"Update {notes[0]['version']}" not in body:
        problems.append(f"what's new: {body[:120]!r}")
    if notes[0]["version"] == app_v and "(this one)" not in body:
        problems.append("what's new: the release on the phone isn't marked as this one")
    if "whatsnew" in page.url:
        problems.append(f"what's new: the address still asks for it ({page.url})")
    problems += [f"what's new says gluten free in the app's own voice: {s!r}" for s in page.evaluate(WORDING_JS) if s in body]
    page.locator("#whatsNew .link-btn[value=close]").click()
    page.reload()
    page.wait_for_selector(HOME_OPEN)
    page.wait_for_timeout(500)
    if page.locator("dialog[open]").count():
        problems.append("what's new: a reload opened something it shouldn't")
    open_settings(page)
    page.locator("#whatsNewBtn").click()
    page.wait_for_selector("#whatsNew[open] .news-items", timeout=5000)
    problems += [f"what's new: {e}" for e in errors]
    ctx.close()
    print(f"what's new: {len(notes)} releases, opened by ?whatsnew and from Settings")
    return problems


def check_e_review(env):
    base, cid, cities, browser, index = env.base, env.cid, env.cities, env.browser, env.index
    problems = []
    # E3: the new-guide note says whether the favourites there survived; E4: a restaurant this phone hasn't seen gets a
    # note and a New tag until it's opened; E6: on All after the first visit an out-of-date
    # guide is a few words in the folded line; E8: Show staff is the filled button, on one row with its neighbours; E12:
    # the warnings count keeps its space; E9: a request's state; E7 and E11: one icon on the time-zone offer, and the
    # city introduction folds after the first visit
    changed = next((r for r in index["restaurants"] if (menu_of(r["id"]).get("changes") or {}).get("added")), None)
    newcomer = next(r["id"] for r in index["restaurants"] if not changed or r["id"] != changed["id"])
    name = next(r["name"] for r in index["restaurants"] if r["id"] == newcomer)
    known = {r["id"]: {"seen": "2026-10-01T00:00:00Z", "new": False} for r in index["restaurants"] if r["id"] != newcomer}
    stale_id = next((r["id"] for r in index["restaurants"] if (r.get("guide") or {}).get("validUntil", "9") < time.strftime("%Y-%m-%d")), None)
    seeds = ["localStorage.setItem('gf-selected', 'all')", "localStorage.setItem('gf-intro-seen', JSON.stringify(['all']))",
             "localStorage.setItem('gf-changes-seen', '[]')", f"localStorage.setItem('gf-known-restaurants', {json.dumps(json.dumps(known))})"]
    if changed:
        c = menu_of(changed["id"])["changes"]
        touched = {(x["section"], x["name"]) for k in ("added", "changed", "nowAvoid", "removed") for x in c.get(k) or []}
        steady = next(i for i in menu_of(changed["id"])["items"] if not i.get("role") and (i["section"], i["name"]) not in touched)
        seeds.append(f"localStorage.setItem('gf-favourites', {json.dumps(json.dumps([changed['id'] + '|' + steady['section'] + '|' + steady['name']]))})")
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    ctx.add_init_script("; ".join(seeds))
    page = ctx.new_page()
    page.goto(base + "#all")
    page.wait_for_selector("#list .row")
    news = norm_ws(page.locator("#news").inner_text())
    if not changed:
        print("new-guide note: no guide has changed today, so the favourites line can't be checked")
    elif "Your favourite here is unchanged." not in news:
        problems.append(f"new-guide note: no word on the favourite ({news[:160]!r})")
    if not stale_id:
        print("out-of-date line: no guide is out of date today, so its fold can't be checked")
    if f"{name} is new here." not in news:
        problems.append(f"new restaurant: no note on All ({news[:160]!r})")
    if stale_id:
        strip = norm_ws(page.locator("#stripText").inner_text())
        if page.locator("#stale").is_visible() or "may be out of date" not in strip:
            problems.append(f"all restaurants after the first visit: the out-of-date line isn't folded into the strip ({strip!r})")
    open_places(page)
    tag = places_row(page, newcomer).locator(".tag")
    if not tag.count() or norm_ws(tag.inner_text()) != "New":
        problems.append("new restaurant: no New tag under Places")
    page.go_back()
    page.locator(f'#news [data-gotorest="{newcomer}"]').click()
    page.wait_for_selector("#list .row")
    page.wait_for_timeout(200)
    if page.locator("#news").is_visible() and f"{name} is new here" in norm_ws(page.locator("#news").inner_text()):
        problems.append("new restaurant: opening it didn't clear the note")
    open_places(page)
    if places_row(page, newcomer).locator(".tag").count():
        problems.append("new restaurant: the New tag stays after opening it")
    page.go_back()
    page.wait_for_selector("#list .row")
    row = page.locator("#list .row", has=page.locator(".staff-btn")).first
    row.locator("summary").click()
    page.wait_for_timeout(200)
    accent = page.evaluate("() => { const b = document.createElement('button'); b.className = 'pill-btn'; document.body.appendChild(b); const c = getComputedStyle(b).backgroundColor; b.remove(); return c; }")
    if page.evaluate("(el) => getComputedStyle(el).backgroundColor", row.locator(".staff-btn").element_handle()) != accent:
        problems.append("opened item: Show staff isn't the filled button")
    # Show staff has a full-width row of its own; the others share the row under it
    boxes = {h.get_attribute("class"): h.bounding_box() for h in row.locator(".foot-btns > *").all()}
    staff_box, rest = boxes.get("staff-btn"), [b for c, b in boxes.items() if c != "staff-btn" and b]
    if not staff_box or staff_box["width"] < row.locator(".foot-btns").bounding_box()["width"] - 2:
        problems.append("opened item: Show staff doesn't have the full width")
    if rest and (len({round(b["y"]) for b in rest}) > 1 or min(b["y"] for b in rest) < staff_box["y"] + staff_box["height"]):
        problems.append("opened item: Add to order and Save aren't on one row under Show staff")
    ctx.close()
    ctx, page, errors = visit(browser, base + f"#{index['restaurants'][0]['id']}")
    if page.evaluate("parseFloat(getComputedStyle(document.querySelector('#warnCount')).marginLeft)") <= 0:
        problems.append("Read the warnings: the count has no space before it")
    ctx.close()
    old = json.dumps([{"name": "Testarossa Kitchen", "area": "London", "url": "", "at": "2026-10-01T10:00:00Z", "how": "shared"}])  # a made-up place
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    ctx.add_init_script(f"localStorage.setItem('gf-selected', 'all'); localStorage.setItem('gf-requests', {json.dumps(old)})")
    page = ctx.new_page()
    page.goto(base + "#all")
    page.wait_for_selector("#list .row")
    open_settings(page)
    page.locator("#openUpload").click()
    page.wait_for_selector("#upload[open]")
    text = norm_ws(page.locator("#reqList").inner_text())
    if "not in the app yet" not in text or "ask whoever looks after the app" not in text:
        problems.append(f"requests: the state line reads {text[:120]!r}")
    if "goes to whoever shared this app" not in page.locator("#reqHow").inner_text() or page.locator("#reqSend").inner_text() != "Send…":
        problems.append("requests: without the key the sheet should say plainly that Send passes it on")
    ctx.close()
    ctx = browser.new_context(color_scheme="light", timezone_id=cities[cid].get("timeZone", "Europe/Berlin"), **IPHONE)
    ctx.add_init_script(f"localStorage.setItem('gf-selected', 'all'); localStorage.setItem('gf-intro-seen', JSON.stringify(['all', {json.dumps(cid)}]))")
    page = ctx.new_page()
    page.goto(base + "#all")
    page.wait_for_selector("#tzOffer:not([hidden])")
    if page.evaluate("getComputedStyle(document.querySelector('#tzOffer .tz-btns'), '::before').content") != "none":
        problems.append("time-zone offer: a second icon beside the buttons")
    page.goto(base + f"#{cid}")
    page.wait_for_selector("#cityList .row")
    if not page.locator("#cityStrip").is_visible() or page.locator("#cityIntroBox").is_visible():
        problems.append("city: the introduction doesn't fold after the first visit")
    page.locator("#cityStrip").click()
    page.wait_for_timeout(200)
    if not page.locator("#cityIntroBox").is_visible():
        problems.append("city: tapping the folded line doesn't show the introduction")
    ctx.close()
    print("experience review: the favourites line, a New tag and note, the folded out-of-date line, filled Show staff, the count's space, request state, one icon, the city fold")
    return problems


def check_f10_read_aloud(env):
    base, browser, cities, cid = env.base, env.browser, env.cities, env.cid
    problems = []
    # F10: Say it reads a phrase in the card's language with the phone's voice for it; without that voice the card
    # says so; without speech at all there are no buttons
    c = cities[cid]
    lang = c["language"]
    phrases = json.loads((SITE / "phrases.json").read_text(encoding="utf-8"))[lang]
    want_lang = {"de": "de-DE", "nl": "nl-NL"}.get(lang, lang)
    mock = ("window.__said = []; window.__voices = %s;"
            "Object.defineProperty(window, 'speechSynthesis', { value: { getVoices: () => window.__voices, cancel() {}, addEventListener() {},"
            " speak(u) { window.__said.push([u.text, u.lang, u.voice ? u.voice.name : null]); } } });"
            "window.SpeechSynthesisUtterance = function (t) { this.text = t; };")
    ctx, page, errors = visit(browser, base + f"#{cid}", init=mock % json.dumps([{"lang": want_lang, "name": "Anna"}, {"lang": "en-GB", "name": "Daniel"}]), wait="#cityList .row")
    chip(page, "card").click()
    page.wait_for_selector("#gfcard[open]")
    if page.locator("#gfcard .say-btn").count() != len(phrases["card"]):
        problems.append(f"read aloud: {page.locator('#gfcard .say-btn').count()} Say buttons for {len(phrases['card'])} phrases")
    page.locator("#gfcard .say-btn").nth(1).click()
    said = page.evaluate("window.__said")
    if said != [[phrases["card"][1]["text"], want_lang, "Anna"]]:
        problems.append(f"read aloud: said {said}, expected the second phrase in {want_lang} with the Anna voice")
    if page.locator("#gfcard .voice-note").inner_text().strip():
        problems.append("read aloud: a voice note shows although a voice for the language is installed")
    ctx.close()
    ctx, page, errors2 = visit(browser, base + f"#{cid}", init=mock % json.dumps([{"lang": "en-GB", "name": "Daniel"}]), wait="#cityList .row")
    chip(page, "card").click()
    page.wait_for_selector("#gfcard[open]")
    note = page.locator("#gfcard .voice-note").inner_text()
    if f"No {phrases['language']} voice" not in note or "Spoken Content" not in note:
        problems.append(f"read aloud: without a {phrases['language']} voice the card should say how to add one, not {note!r}")
    ctx.close()
    ctx, page, errors3 = visit(browser, base + f"#{cid}", init="Object.defineProperty(window, 'speechSynthesis', { value: undefined }); window.SpeechSynthesisUtterance = undefined;", wait="#cityList .row")
    chip(page, "card").click()
    page.wait_for_selector("#gfcard[open]")
    if page.locator("#gfcard .say-btn").count():
        problems.append("read aloud: Say buttons show on a phone without speech")
    ctx.close()
    problems += [f"read aloud: {e}" for e in errors + errors2 + errors3]
    print(f"read aloud: {len(phrases['card'])} phrases in {want_lang}, voice note without a voice, no buttons without speech")
    return problems


def check_f11_notes(env):
    base, browser, ids, cid = env.base, env.browser, env.ids, env.cid
    problems = []
    # F11: a note typed in an opened item is kept on the phone and marks the row; it travels in the favourites link
    # and comes back on another phone; city places take notes too
    rid = ids[0]
    ctx, page, errors = visit(browser, base + f"#{rid}", init=SHARE_MOCK + "localStorage.setItem('gf-selected', 'all');")
    row = page.locator("#list .row").first
    row.locator("summary").click()
    box = row.locator("textarea[data-note]")
    if not box.count():
        problems.append("notes: an opened item has no note box")
        ctx.close()
        return problems
    key = box.get_attribute("data-note")
    box.fill("Ask for a clean jug")
    page.wait_for_timeout(600)
    if not row.locator(".nm .note-mark").count():
        problems.append("notes: the row shows no mark after a note was typed")
    page.reload()
    page.wait_for_selector("#list .row")
    row = page.locator("#list .row").first
    if not row.locator(".nm .note-mark").count() or row.locator("textarea[data-note]").input_value() != "Ask for a clean jug":
        problems.append("notes: the note or its mark didn't survive a reload")
    row.locator("summary").click()
    row.locator("textarea[data-note]").fill("")
    page.wait_for_timeout(600)
    if row.locator(".nm .note-mark").count() or page.evaluate("JSON.parse(localStorage.getItem('gf-notes') || '{}')") != {}:
        problems.append("notes: clearing the box should remove the note and its mark")
    row.locator("textarea[data-note]").fill("Ask for a clean jug")
    page.wait_for_timeout(600)
    row.locator(".fav-btn").click()  # the link carries favourites and notes
    open_settings(page)
    page.locator("#info [data-sharefavs]").click()
    page.wait_for_timeout(300)
    url = (page.evaluate("window.__shared") or {}).get("url", "")
    code = url.split("#favs=")[-1] if "#favs=" in url else ""
    carried = json.loads(base64.urlsafe_b64decode(code + "=" * (-len(code) % 4)).decode("utf-8")) if code else {}
    if carried.get("n", {}).get(key) != "Ask for a clean jug" or key not in carried.get("f", []):
        problems.append(f"notes: the favourites link should carry the note: {carried}")
    # every note is listed on Saved, and opens its item
    tab(page, "saved").click()
    note = page.locator("#savedNotes a.pick-opt")
    if note.count() != 1 or "Ask for a clean jug" not in note.inner_text():
        problems.append(f"notes: Saved lists {note.all_inner_texts()}")
    else:
        note.click()
        page.wait_for_selector("#list .row[open]")
        if page.locator("#list .row[open] textarea[data-note]").first.get_attribute("data-note") != key:
            problems.append("notes: a note on Saved didn't open its item")
    ctx.close()
    # another phone opens the link: the favourite and its note arrive
    ctx, page, errors2 = visit(browser, base + "#favs=" + code, wait="#favImport[open]")
    body = norm_ws(page.locator("#favImportBody").inner_text())
    if "Notes in the link (1)" not in body or "Ask for a clean jug" not in body:  # shown in full before it's added (V7)
        problems.append(f"notes: the import sheet doesn't show the note: {body!r}")
    page.locator("#favImportAdd").click()
    page.wait_for_timeout(400)
    if page.evaluate("JSON.parse(localStorage.getItem('gf-notes') || '{}')") != {key: "Ask for a clean jug"}:
        problems.append("notes: the note didn't arrive with the favourite")
    ctx.close()
    # a city place
    ctx, page, errors3 = visit(browser, base + f"#{cid}", wait="#cityList .row")
    prow = page.locator("#cityList .row").first
    prow.locator("summary").click()
    if not prow.locator("textarea[data-note]").count():
        problems.append("notes: an opened city place has no note box")
    ctx.close()
    problems += [f"notes: {e}" for e in errors + errors2 + errors3]
    print(f"notes: kept and marked on {rid}, carried in the favourites link, taken on another phone, and on city places")
    return problems


def check_f14_guide_link(env):
    base, browser, ids, index = env.base, env.browser, env.ids, env.index
    problems = []
    # F14: "Guide page 7" in an opened item is a link to the published guide at that page, the guide itself is served,
    # a restaurant with two guides links each row to its own, and the footer offers the guides
    with_two = next((r["id"] for r in index["restaurants"] if len(menu_of(r["id"]).get("guideFiles") or {}) > 1), None)
    checked = []
    for rid in [i for i in ids if menu_of(i).get("guideFiles")][:2] + ([with_two] if with_two else []):
        m = menu_of(rid)
        ctx, page, errors = visit(browser, base + f"#{rid}")
        # one item from each guide (src) that cites a page
        for src in sorted({i.get("src", 0) for i in m["items"] if i.get("pages")}):
            item = next(i for i in m["items"] if i.get("pages") and i.get("src", 0) == src)
            want = (m["guideFiles"].get(m["guides"][src]["source"]) if m.get("guides") else m["guideFiles"].get(m["source"])) or ""
            search_for(page, item["name"])
            page.wait_for_timeout(300)
            row = page.locator("#list .row, #avoid .row").filter(has_text=item["name"]).first
            row.locator("summary").click()
            link = row.locator(".guide-link")
            if not link.count():
                problems.append(f"guide link: {rid} {item['name']!r} has no link to its guide")
                continue
            href = link.get_attribute("href")
            if href != f"{want}#page={item['pages'][0]}":
                problems.append(f"guide link: {rid} {item['name']!r} links to {href!r}, expected {want!r} at page {item['pages'][0]}")
            status = page.evaluate("(h) => fetch(h.split('#')[0]).then((r) => r.status + ' ' + (r.headers.get('content-type') || ''))", href)
            if not status.startswith("200") or "pdf" not in status:
                problems.append(f"guide link: {href} isn't served as a PDF ({status})")
            checked.append(f"{rid} p{item['pages'][0]}")
            search_for(page, "")
            page.wait_for_timeout(200)
        foot = page.locator("#sources").inner_text()
        if "Open the" not in foot:
            problems.append(f"guide link: {rid}'s footer has no link to open the guide")
        problems += [f"guide link {rid}: {e}" for e in errors]
        ctx.close()
    print(f"guide links: {', '.join(checked)}; footers offer the guides")
    return problems


def check_f15_requests(env):
    base, browser, index = env.base, env.browser, env.index
    problems = []
    # F15: asking for a place by name: with the owner's key it lands as one JSON file under inbox/requests/ on the
    # uploads branch (never main); a place already in the app is pointed to instead; without the key it becomes a
    # link, which fills the form in on the owner's phone rather than filing by itself
    fake = FakeGitHub()
    ctx = browser.new_context(color_scheme="light", service_workers="block", **IPHONE)
    ctx.add_init_script("localStorage.setItem('gf-github-key', 'k'); localStorage.setItem('gf-selected', 'all')")
    page = ctx.new_page()
    page.route("https://api.github.com/**", fake.handle)
    page.goto(base + "#all")
    page.wait_for_selector("#list .row")
    open_settings(page)
    page.locator("#openUpload").click()
    page.wait_for_selector("#upload[open]")
    page.locator("#reqName").fill("Wagamama")
    page.locator("#reqArea").fill("London")
    page.locator("#reqUrl").fill("wagamama.com")
    page.locator("#reqSend").click()
    page.wait_for_selector("#reqStatus.done", timeout=10000)
    files = [f for f in fake.files("uploads") if f.startswith("inbox/requests/")]
    if len(files) != 1 or not files[0].endswith("-wagamama-london.json") or fake.refs["main"] != "c0":
        problems.append(f"requests: expected one request file on uploads and main untouched; {fake.files('uploads')}, main {fake.refs['main']}")
    else:
        blob = fake.blobs[fake.trees[fake.commits[fake.refs["uploads"]]["tree"]][files[0]]]
        meta = json.loads(base64.b64decode(blob).decode("utf-8"))
        if (meta.get("name"), meta.get("area"), meta.get("url")) != ("Wagamama", "London", "https://wagamama.com"):
            problems.append(f"requests: the file says {meta}")
    listed = norm_ws(page.locator("#reqList").inner_text())
    if "Wagamama (London)" not in listed or "asked" not in listed or "not in the app yet" not in listed:  # E9's honest state line
        problems.append(f"requests: the phone's own list says {listed!r}")
    # a place that's already here
    have = index["restaurants"][0]
    page.locator("#reqName").fill(have["name"].lower())
    page.locator("#reqArea").fill("UK")
    page.locator("#reqSend").click()
    page.wait_for_timeout(300)
    said = norm_ws(page.locator("#reqStatus").inner_text())
    if "already in the app" not in said or len([f for f in fake.files("uploads") if f.startswith("inbox/requests/")]) != 1:
        problems.append(f"requests: asking for {have['name']} again said {said!r}")
    page.locator("#reqStatus [data-gotorest-req]").click()
    page.wait_for_timeout(300)
    if page.locator("#upload[open]").count() or have["name"] not in page_title(page).inner_text():
        problems.append("requests: Open it didn't open the restaurant that's already here")
    ctx.close()
    # without the key: a link to pass on
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    ctx.add_init_script(SHARE_MOCK + "localStorage.setItem('gf-selected', 'all')")
    page = ctx.new_page()
    page.goto(base + "#all")
    page.wait_for_selector("#list .row")
    open_settings(page)
    page.locator("#openUpload").click()
    page.wait_for_selector("#upload[open]")
    page.locator("#reqName").fill("Honest Burgers")
    page.locator("#reqArea").fill("Brighton")
    page.locator("#reqSend").click()
    page.wait_for_selector("#reqStatus.done", timeout=10000)
    shared = page.evaluate("window.__shared") or {}
    link = shared.get("url", "")
    if "#request=" not in link or "Honest Burgers" not in shared.get("text", ""):
        problems.append(f"requests: without the key the request should be shared as a link: {shared}")
    ctx.close()
    # the owner opens the link: the form is filled in, nothing is filed until Ask for it is tapped
    fake = FakeGitHub()
    ctx = browser.new_context(color_scheme="light", service_workers="block", **IPHONE)
    ctx.add_init_script("localStorage.setItem('gf-github-key', 'k')")
    page = ctx.new_page()
    page.route("https://api.github.com/**", fake.handle)
    page.goto(link)
    page.wait_for_selector("#upload[open]")
    page.wait_for_timeout(300)
    if page.locator("#reqName").input_value() != "Honest Burgers" or page.locator("#reqArea").input_value() != "Brighton" or "uploads" in fake.refs:
        problems.append("requests: the link should fill the form in and file nothing by itself")
    page.locator("#reqSend").click()
    page.wait_for_selector("#reqStatus.done", timeout=10000)
    if not any(f.endswith("-honest-burgers-brighton.json") for f in fake.files("uploads")):
        problems.append(f"requests: Ask for it after the link didn't file the request: {fake.files('uploads')}")
    ctx.close()
    print("requests: filed as one JSON file on uploads, a known place is pointed to, a link without the key, filed from the link on tap")
    return problems


def check_city_requests(env):
    base, browser, cities = env.base, env.browser, env.cities
    problems = []
    # asking for a whole city: from a city list's "A city not here?", filed with the owner's key as one request with
    # kind "city" on the uploads branch; a city already here is pointed to; without the key it's a link that fills the
    # city form in on the owner's phone
    name = "Llanfairpwll"
    if any(c["name"] == name for c in cities.values()):
        return [f"city requests: {name} is in cities.json now; pick another made-up city for this check"]
    cid = next(iter(cities))
    fake = FakeGitHub()
    ctx = browser.new_context(color_scheme="light", service_workers="block", **IPHONE)
    ctx.add_init_script("localStorage.setItem('gf-github-key', 'k')")
    page = ctx.new_page()
    page.route("https://api.github.com/**", fake.handle)
    page.goto(base + "#" + cid)
    page.wait_for_selector("#cityList .row")
    open_places(page)  # on the city's own section
    page.locator("#pickList [data-askcity]").click()
    page.wait_for_selector("#upload[open]")
    page.wait_for_timeout(300)
    if not page.locator("#cityName").is_visible():
        problems.append("city requests: A city not here? didn't open the city form")
    page.locator("#cityName").fill(name)
    page.locator("#cityCountry").fill("UK")
    page.locator("#citySend").click()
    page.wait_for_selector("#cityStatus.done", timeout=10000)
    files = [f for f in fake.files("uploads") if f.startswith("inbox/requests/")]
    if len(files) != 1 or not files[0].endswith("-city-llanfairpwll-uk.json") or fake.refs["main"] != "c0":
        problems.append(f"city requests: expected one city request on uploads and main untouched; {fake.files('uploads')}, main {fake.refs['main']}")
    else:
        blob = fake.blobs[fake.trees[fake.commits[fake.refs["uploads"]]["tree"]][files[0]]]
        meta = json.loads(base64.b64decode(blob).decode("utf-8"))
        if (meta.get("kind"), meta.get("name"), meta.get("area")) != ("city", name, "UK"):
            problems.append(f"city requests: the file says {meta}")
    listed = norm_ws(page.locator("#reqList").inner_text())
    if f"The city of {name} (UK)" not in listed or "not in the app yet" not in listed:
        problems.append(f"city requests: the phone's own list says {listed!r}")
    # a city that's already here: pointed to, and Open it goes there
    page.locator("#cityName").fill(cities[cid]["name"].upper())
    page.locator("#cityCountry").fill(cities[cid]["country"])
    page.locator("#citySend").click()
    page.wait_for_timeout(300)
    said = norm_ws(page.locator("#cityStatus").inner_text())
    if "already in the app" not in said or len([f for f in fake.files("uploads") if f.startswith("inbox/requests/")]) != 1:
        problems.append(f"city requests: asking for {cities[cid]['name']} again said {said!r}")
    page.locator("#cityStatus [data-gotocity-req]").click()
    page.wait_for_timeout(300)
    if page.locator("#upload[open]").count() or not page.url.endswith("#" + cid):
        problems.append(f"city requests: Open it didn't open {cid}: {page.url}")
    ctx.close()
    # without the key: a link to pass on, which fills the city form in on the owner's phone and files only on a tap
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    ctx.add_init_script(SHARE_MOCK)
    page = ctx.new_page()
    page.goto(base + "#" + cid)
    page.wait_for_selector("#cityList .row")
    open_places(page)
    page.locator("#pickList [data-askcity]").click()
    page.wait_for_selector("#upload[open]")
    page.locator("#cityName").fill(name)
    page.locator("#cityCountry").fill("Wales")
    page.locator("#citySend").click()
    page.wait_for_selector("#cityStatus.done", timeout=10000)
    shared = page.evaluate("window.__shared") or {}
    link = shared.get("url", "")
    if "#request=" not in link or name not in shared.get("text", ""):
        problems.append(f"city requests: without the key the request should be shared as a link: {shared}")
    ctx.close()
    fake = FakeGitHub()
    ctx = browser.new_context(color_scheme="light", service_workers="block", **IPHONE)
    ctx.add_init_script("localStorage.setItem('gf-github-key', 'k')")
    page = ctx.new_page()
    page.route("https://api.github.com/**", fake.handle)
    page.goto(link)
    page.wait_for_selector("#upload[open]")
    page.wait_for_timeout(300)
    if page.locator("#cityName").input_value() != name or page.locator("#cityCountry").input_value() != "Wales" \
            or page.locator("#reqName").input_value() or "uploads" in fake.refs:
        problems.append("city requests: the link should fill the city form in and file nothing by itself")
    page.locator("#citySend").click()
    page.wait_for_selector("#cityStatus.done", timeout=10000)
    if not any(f.endswith("-city-llanfairpwll-wales.json") for f in fake.files("uploads")):
        problems.append(f"city requests: Ask for it after the link didn't file the city request: {fake.files('uploads')}")
    ctx.close()
    print("city requests: asked from a city list, filed as a city request on uploads, a known city pointed to, a link without the key, filed from the link on tap")
    return problems


def check_f5_push(env):
    base, browser = env.base, env.browser
    problems = []
    # F5: in the Home Screen app, Settings offers notifications; switching them on subscribes with the app's public key
    # and shows the phone's address to send; switching off takes it back; in Safari the section doesn't show
    # (the phone's notification and push machinery is stood in for here; sending is tools/push.py's, tested in tests/)
    mock = """
      Object.defineProperty(navigator, 'standalone', { get: () => true });
      window.__sub = null; window.__opts = null;
      const fakeSub = () => ({ endpoint: 'https://push.example/abc', toJSON: () => ({ endpoint: 'https://push.example/abc', keys: { p256dh: 'k', auth: 'a' } }), unsubscribe: async () => { window.__sub = null; return true; } });
      const pm = { getSubscription: async () => window.__sub, subscribe: async (o) => { window.__opts = o; window.__sub = fakeSub(); return window.__sub; } };
      window.Notification = { permission: 'default', requestPermission: async () => { window.Notification.permission = 'granted'; return 'granted'; } };
      window.PushManager = window.PushManager || function () {};
      Object.defineProperty(navigator.serviceWorker, 'ready', { get: () => Promise.resolve({ pushManager: pm }) });
    """
    ctx, page, errors = visit(browser, base + "#knoops-uk", init=mock)
    open_settings(page)
    if page.locator("#pushHelp").is_hidden():
        problems.append("push: Settings doesn't offer notifications in the Home Screen app")
    page.locator("#pushOn").click()
    page.wait_for_selector("#pushBox:not([hidden])", timeout=5000)
    shown = page.locator("#pushSub").input_value()
    key_len = page.evaluate("window.__opts && window.__opts.applicationServerKey && window.__opts.applicationServerKey.length")
    if "https://push.example/abc" not in shown or key_len != 65 or not page.evaluate("window.__opts.userVisibleOnly"):
        problems.append(f"push: subscribed with key length {key_len}, shows {shown[:60]!r}")
    # the box says who to send the address to; the steps for saving it are the owner's, in the README
    if "Send this to whoever looks after the app" not in page.locator("#pushBox").inner_text():
        problems.append("push: the box doesn't say who to send the address to")
    # the same check code as tools/push.py lists for this address (tests/test_push.py pins it)
    if "f7a263f8" not in page.locator("#pushCode").inner_text():
        problems.append(f"push: check code shows {page.locator('#pushCode').inner_text()!r}, not push.py's f7a263f8")
    page.locator("#pushOff").click()
    page.wait_for_selector("#pushOn:not([hidden])", timeout=5000)
    if page.evaluate("window.__sub") is not None or not page.locator("#pushBox").is_hidden():
        problems.append("push: Switch off didn't unsubscribe")
    problems += [f"push: {e}" for e in errors]
    ctx.close()
    ctx, page, errors = visit(browser, base + "#knoops-uk")
    open_settings(page)
    if not page.locator("#pushHelp").is_hidden():
        problems.append("push: the notifications section shows outside the Home Screen app")
    ctx.close()
    # a phone subscribed with the app's old key pair: the subscription is let go and a tap asked for (an iPhone
    # subscribes only from a tap), saying why
    ctx, page, errors = visit(browser, base + "#knoops-uk", init=mock + "window.__sub = fakeSub(); localStorage.setItem('gf-push', '{\"endpoint\":\"https://push.example/old\"}');")
    open_settings(page)
    page.wait_for_selector("#pushOn:not([hidden])", timeout=5000)
    if page.evaluate("window.__sub") is not None or "new key" not in page.locator("#pushState").inner_text():
        problems.append(f"push: an old-key subscription wasn't let go with a reason: {page.locator('#pushState').inner_text()!r}")
    page.locator("#pushOn").click()
    page.wait_for_selector("#pushBox:not([hidden])", timeout=5000)
    page.reload()
    open_settings(page)
    page.wait_for_selector("#pushBox:not([hidden])", timeout=5000)  # subscribed again with the new key: kept this time
    if page.evaluate("window.__sub") is None:
        problems.append("push: a subscription made with the new key was let go")
    problems += [f"push (new key): {e}" for e in errors]
    ctx.close()
    sw = (SITE / "sw.js").read_text(encoding="utf-8")
    for want in ('addEventListener("push"', 'addEventListener("notificationclick"', "setAppBadge", "nowAvoid"):
        if want not in sw:
            problems.append(f"push: sw.js has no {want}")
    print("push: offered only in the Home Screen app; subscribe shows the address and check code with the app's key; switch off unsubscribes; an old key's subscription is let go")
    return problems


def check_c1_mixed_load(env):
    base, browser, ids, index = env.base, env.browser, env.ids, env.index
    problems = []
    # C1: a new guide arrives on a weak signal: the index is new, but one menu file is still the copy saved on the phone
    # (what the service worker hands back when the network is slow, marked X-GF-Offline). The next opens, with everything
    # new, must take the new menu: an item the guide moved to Avoid mustn't stay green, and "New guides" is said once.
    # Along the way: only a menu whose fingerprint changed is asked for, and a file that doesn't match the index's
    # fingerprint counts as not checked.
    rid = ids[0]
    old = menu_of(rid)
    names = [i["name"] for i in old["items"]]
    item = next(i for i in old["items"] if i["order"] == "asis" and not i.get("role") and names.count(i["name"]) == 1)
    new = json.loads(json.dumps(old))
    new["items"] = [i for i in new["items"] if i["name"] != item["name"]]
    new["avoid"].append(dict(old["avoid"][0], name=item["name"], section=item["section"]))
    new["source"], new["hash"] = "newer-" + old["source"], "newer-" + old["hash"]
    new_index = json.loads(json.dumps(index))
    new_index["built"] = "2099-01-01T00:00:00Z"
    next(r for r in new_index["restaurants"] if r["id"] == rid).update(source=new["source"], hash=new["hash"])
    state = {"index": index, "file": old, "saved": False}
    asked = []

    def answer(route, body, saved=False):
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body), headers={"X-GF-Offline": "1"} if saved else {})

    ctx = browser.new_context(color_scheme="light", service_workers="block", **IPHONE)
    ctx.route("**/data/restaurants.json", lambda route: answer(route, state["index"]))
    ctx.route(f"**/data/r/{rid}.json", lambda route: answer(route, state["file"], state["saved"]))
    ctx.on("request", lambda r: asked.append(r.url.split("/data/r/")[1].split(".json")[0]) if "/data/r/" in r.url else None)
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(f"page error: {e}"))
    green = lambda: page.evaluate("""(name) => [...document.querySelectorAll('#list details.row')].filter((d) => {
        const nm = d.querySelector('.nm'), t = [...nm.childNodes].filter((n) => n.nodeType === 3).map((n) => n.textContent).join('').trim();
        return t === name && d.querySelector('summary .tag.t-asis, summary .tag.t-any'); }).length""", item["name"])
    kept = lambda: next(r for r in json.loads(page.evaluate("localStorage.getItem('gf-data-v2')"))["restaurants"] if r["id"] == rid)

    def open_app(first=False):
        asked.clear()
        toasts = set()
        page.goto(base + f"#{rid}") if first else page.reload()
        page.wait_for_selector("#list .row")
        for _ in range(12):
            page.wait_for_timeout(100)
            toasts.add(norm_ws(page.locator("#toast").inner_text()))
        return toasts

    open_app(first=True)  # 1. the old guide
    if green() != 1:
        problems.append(f"mixed load: the check's own item {item['name']!r} isn't on the green list to start with ({green()} rows)")
    state.update(index=new_index, saved=True)
    open_app()  # 2. the new index, with this restaurant's file still the saved copy
    line = guide_line(page).inner_text()
    if "offline" not in line.lower():
        problems.append(f"mixed load: a menu answered from the saved copy isn't called offline ({line!r})")
    page.evaluate("localStorage.removeItem('gf-last-checked')")
    state.update(saved=False)
    open_app()  # 2b. the same older file without the mark (a server halfway through a publish): still not a full check
    line = guide_line(page).inner_text()
    checked = page.evaluate("localStorage.getItem('gf-last-checked')")
    if "offline" not in line.lower() or checked:
        problems.append(f"mixed load: a menu file older than the index counted as a full check (header {line!r}, last checked {checked!r})")
    state.update(file=new)
    toasts3 = open_app()  # 3. everything new
    if asked != [rid]:
        problems.append(f"mixed load: with one menu's fingerprint changed the app asked for {asked}, expected only {rid}")
    if kept()["hash"] != new["hash"] or green() or not any(a["name"] == item["name"] for a in kept()["avoid"]):
        problems.append(f"mixed load: after a full load the phone still holds the old guide ({kept()['source']}): "
                        f"{item['name']!r} is green in {green()} rows though the new guide says Avoid")
    if "offline" in guide_line(page).inner_text().lower():
        problems.append("mixed load: a full load is still called offline")
    toasts4 = open_app()  # 4. and again: nothing new now
    if asked:
        problems.append(f"mixed load: an open with nothing changed asked for menu files again: {asked}")
    if kept()["hash"] != new["hash"] or green() or any("New guides" in t for t in toasts4):
        problems.append(f"mixed load: on the next open the phone holds {kept()['source']}, {green()} green rows for the Avoid item, and said {sorted(t for t in toasts4 if t)}")
    # 5. the restaurant on screen leaves the app while it's open: Home, not a page that can't be drawn
    fewer = json.loads(json.dumps(new_index))
    fewer["built"] = "2099-01-02T00:00:00Z"
    fewer["restaurants"] = [r for r in fewer["restaurants"] if r["id"] != rid]
    state.update(index=fewer)
    page.evaluate("localStorage.removeItem('gf-last-checked'); document.dispatchEvent(new Event('visibilitychange'))")  # a check a minute ago isn't repeated
    try:
        page.wait_for_selector(HOME_OPEN, timeout=5000)
    except PlaywrightTimeout:
        problems.append(f"mixed load: with {rid} gone from the app, its page stays ({page_title(page).inner_text()!r}, {guide_line(page).inner_text()!r})")
    if "offline" in guide_line(page).inner_text().lower():
        problems.append("mixed load: a restaurant leaving the app reads as offline")
    problems += [f"mixed load: {e}" for e in errors]
    print(f"mixed load: {rid} with one file from the saved copy, then a full load: the new guide is kept ({item['name']!r} off the green list), "
          f"said {sorted(t for t in toasts3 if t)} once, and an unchanged open asks for no menu file")
    ctx.close()
    return problems


def check_c2_odd_links(env):
    base, browser = env.base, env.browser
    problems = []
    # C2: a link ending in a word every JavaScript object answers to (#constructor, #__proto__) is not a city: Home
    # shows, nothing is saved as the section, and a phone already stuck on one recovers on its next open
    for word in ("constructor", "__proto__"):
        for how in ("opened at the link", "the link followed while open", "saved by an older release"):
            ctx = browser.new_context(color_scheme="light", **IPHONE)
            ctx.add_init_script("localStorage.setItem('gf-selected', 'all');" + (
                f"if (!sessionStorage.getItem('once')) {{ sessionStorage.setItem('once', '1'); localStorage.setItem('gf-region', '{word}'); }}" if how.startswith("saved") else ""))
            page = ctx.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            try:
                page.goto(base + (f"#{word}" if how.startswith("opened") else ""))
                page.wait_for_selector(HOME_OPEN, timeout=8000)
                if how.startswith("the link"):
                    open_restaurant(page, "all")  # from a page, so Home is seen to open
                    page.evaluate("(w) => { location.hash = '#' + w; }", word)
                    page.wait_for_selector(HOME_OPEN, timeout=3000)
                page.wait_for_timeout(300)
                page.reload()
                page.wait_for_selector(HOME_OPEN, timeout=8000)
                open_restaurant(page, "all")
                page.wait_for_selector("#list .row", timeout=8000)
            except Exception as e:
                problems.append(f"#{word} ({how}): Home or the menus don't show ({e.__class__.__name__})")
            saved = page.evaluate("localStorage.getItem('gf-region')")
            if saved == word or errors:
                problems.append(f"#{word} ({how}): saved section {saved!r}, errors {errors[:2]}")
            ctx.close()
    print("odd links: #constructor and #__proto__ show Home, opened, followed or already saved")
    return problems


# The saved keys a phone holds that the app writes again for itself on every load, so a test can't expect them back as they
# were (the time zone last asked about moves on once a trip is over, so the next one is offered)
REWRITTEN = {"gf-data-v2", "gf-cities", "gf-phrases", "gf-last-checked", "gf-looked", "gf-tz-asked", "gf-trips"}  # a trip pack follows the live city and card


def first_release_menu(r):
    """A menu as the first release with several restaurants saved it: no courses, roles, notices, logos or fingerprints."""
    keep = lambda o, keys: {k: o[k] for k in keys.split() if k in o}  # noqa: E731
    return {**keep(r, "id name type covers optionLabel officialUrl tips source guide rule sections"), "warnings": [],
            "stats": keep(r["stats"], "rows items avoid"),
            "items": [keep(i, "name section sub order ok not note standard standardFrom pages") for i in r["items"]],
            "avoid": [keep(a, "name section sub gluten pages") for a in r["avoid"]]}


def item_slug(name):
    """An item's part of its link (site/app.js slugOf), worked out here so that a link made by an old release is what's tested."""
    plain = re.sub(r"[\u0300-\u036f]", "", unicodedata.normalize("NFKD", name.lower()))
    return re.sub(r"^-|-$", "", re.sub(r"[^a-z0-9]+", "-", plain))


def link_code(o):
    """What follows #favs= or #request= in a link (site/app.js toB64url)."""
    return base64.urlsafe_b64encode(json.dumps(o, ensure_ascii=False).encode("utf-8")).decode().rstrip("=")


def check_old_phone(env):
    base, browser, ids, cities = env.base, env.browser, env.ids, env.cities
    problems = []
    # An update never loses what's on the phone. Two phones are filled in the way older releases saved things, and the app
    # must show all of it and leave it there: one from the first releases (no signal, so the old menus are what it has to
    # work with), and one holding every key there is.
    menus = [menu_of(i) for i in ids]
    fine = lambda m, c: [i for i in m["items"] if i["order"] in ("asis", "any", "except") and i.get("course") == c and not i.get("role") and not i.get("addon")  # noqa: E731
                         and [item_slug(x["name"]) for x in m["items"] + m["avoid"]].count(item_slug(i["name"])) == 1]
    r = next(m for m in menus if len(fine(m, "drink")) > 1 and fine(m, "food") and any(i["order"] in ("swap", "modify") for i in m["items"]))
    drink, drink2 = fine(r, "drink")[:2]
    rid, key = r["id"], lambda i: f"{r['id']}|{i['section']}|{i['name']}"
    with_places = [c for c in cities if cities[c]["places"]]
    uk_city = [c for c in with_places if cities[c].get("group") == "uk"][-1]
    abroad = [c for c in with_places if cities[c].get("group") != "uk"][-1]
    place = cities[abroad]["places"][0]["name"]
    city_key = f"city:{abroad}|{place}"
    day = "2026-11-20T12:00:00.000Z"
    old_menus = {"built": "2026-11-01T06:00:00Z", "restaurants": [first_release_menu(m) for m in menus]}

    def phone(saved, offline=False):
        """The app opened at Home on a phone already holding these keys (set from another page of the site, before the app first runs)."""
        ctx = browser.new_context(color_scheme="light", service_workers="block", **IPHONE)
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(f"page error: {e}"))
        page.goto(base + "whatsnew.json")
        page.evaluate("(o) => Object.entries(o).forEach(([k, v]) => localStorage.setItem(k, v))",
                      {k: v if isinstance(v, str) else json.dumps(v) for k, v in saved.items()})
        if offline:
            ctx.route(re.compile(r"/(data/|cities\.json|phrases\.json)"), lambda route: route.abort())
        page.goto(base)
        page.wait_for_selector("#recent .pick-opt", timeout=15000)
        page.wait_for_timeout(500)
        return ctx, page, errors

    def shown(page):
        """Which kinds of item the Filter sheet says are showing."""
        open_filters(page)
        now = [k for k in ("straight", "change", "gluten") if status_button(page, k).get_attribute("aria-pressed") == "true"]
        close_sheet(page, "filters")
        return now

    # 1. the first releases: what was shown was kept by hiding kinds of item ("gf-show"), and menus were much plainer
    first = {"gf-data-v2": old_menus, "gf-selected": rid, "gf-favourites": [key(drink)], "gf-theme": "dark", "gf-install-tip-dismissed": "1",
             "gf-show": {"straight": True, "change": False, "gluten": False}}
    for offline in (True, False):
        where = "the first releases' phone" + (", no signal" if offline else "")
        try:
            ctx, page, errors = phone(first, offline)
        except Exception as e:
            problems.append(f"{where}: the menus don't show ({e.__class__.__name__})")
            continue
        first_row = page.locator("#recent .pick-opt").first
        if r["name"] not in first_row.inner_text():
            problems.append(f"{where}: Home's recent places start with {first_row.inner_text()!r}, not the restaurant last used, {r['name']}")
        first_row.click()
        page.wait_for_selector("#list .row")
        if offline != ("offline" in guide_line(page).inner_text().lower()):
            problems.append(f"{where}: the header reads {guide_line(page).inner_text()!r}")
        if page.evaluate("document.documentElement.dataset.theme") != "dark" or page.locator("#installTip").is_visible():
            problems.append(f"{where}: the theme or the dismissed install tip was forgotten")
        if shown(page) != ["straight"]:
            problems.append(f"{where}: the choice of what to show wasn't carried over from gf-show")
        tab(page, "saved").click()
        if page.locator("#list .row").count() != 1 or drink["name"] not in page.locator("#list .row .nm").inner_text():
            problems.append(f"{where}: Saved lists {page.locator('#list .row .nm').all_inner_texts()}, expected {drink['name']!r}")
        if json.loads(page.evaluate("localStorage.getItem('gf-favourites')")) != first["gf-favourites"]:
            problems.append(f"{where}: the saved favourites changed on opening")
        problems += [f"{where}: {e}" for e in errors]
        ctx.close()

    # 2. every key the app knows, each in the oldest form that release wrote
    full = {"gf-data-v2": old_menus, "gf-cities": cities, "gf-phrases": {}, "gf-last-checked": day, "gf-looked": {},
            "gf-selected": rid, "gf-last-restaurant": rid, "gf-recent": [rid, uk_city], "gf-region": "uk", "gf-last-city": abroad, "gf-last-uk-city": uk_city,
            "gf-favourites": [key(drink), city_key], "gf-notes": {key(drink): "Ask for a clean jug", city_key: "Book ahead"},
            "gf-order": {rid: [key(drink), key(drink2)]}, "gf-order-opts": {},
            "gf-usuals": [{"name": "Monday", "rid": rid, "place": "Any name", "items": [{"key": key(drink), "name": drink["name"], "opt": "", "only": True}]}],
            "gf-pick": {"straight": True, "change": False, "gluten": False}, "gf-show": {"straight": False, "change": True, "gluten": True},
            "gf-course": "drink", "gf-theme": "pink-dark", "gf-install-tip-dismissed": "1", "gf-welcome-seen": "1",
            "gf-intro-seen": ["all", rid],  # before release 33 each restaurant was marked on its own
            "gf-changes-seen": [f"{m['id']}@{m['source']}" for m in menus],
            "gf-known-restaurants": {i: {"seen": day, "new": False} for i in ids},
            "gf-requests": [{"name": "Somewhere Else", "area": "Leeds", "url": "", "at": day, "how": "shared"},
                            {"kind": "city", "name": "Atlantis", "area": "Greece", "url": "", "at": day, "how": "filed"}],
            "gf-errors": [{"at": day, "v": 30, "msg": "An old error", "where": "app.js:1"}], "gf-tz-asked": "Europe/Berlin",
            "gf-near": {"when": day, "rows": [], "at": [51.5, -0.1], "fetched": "2026-11-01"}, "gf-near-auto": "off", "gf-near-granted": "1",
            "gf-github-key": "k", "gf-push": {"endpoint": "https://push.example/old"}, "gf-push-key": "k",
            "gf-diary": [{"id": "old1", "date": "2026-11-02", "place": "Any place", "care": "very", "back": "yes", "note": "Asked for a clean board"}], "gf-diary-backup": "2026-11-10",
            "gf-trips": {abroad: {"saved": "2026-11-10", "city": cities[abroad], "card": None}}}
    # a key added to the app belongs in this list, and one taken out of the app has been lost from somebody's phone
    code = "".join(f.read_text(encoding="utf-8") for f in SITE.glob("*.js") if f.name != "sw.js")
    used = set(re.findall(r'"(gf-[a-z0-9-]+)"', code)) - {"gf-drinks"}  # the repository's name
    if used != set(full):
        problems.append(f"saved data: this check's phone lacks {sorted(used - set(full))}, and the app no longer reads {sorted(set(full) - used)}")
    ctx, page, errors = phone(full)
    for k, v in full.items():
        now = page.evaluate("(k) => localStorage.getItem(k)", k)
        if now is None or (k not in REWRITTEN and now != (v if isinstance(v, str) else json.dumps(v)) and json.loads(now) != v):
            problems.append(f"saved data: opening the app changed {k} from {str(v)[:80]} to {str(now)[:80]}")
    pack = json.loads(page.evaluate("localStorage.getItem('gf-trips')")).get(abroad) or {}
    if pack.get("saved") != "2026-11-10" or pack.get("city", {}).get("name") != cities[abroad]["name"]:
        problems.append(f"saved data: the trip pack kept before this release lost its date or its city: {str(pack)[:100]}")
    mirrored = page.evaluate("""() => new Promise((ok) => { setTimeout(() => ok("no answer"), 3000);
        const o = indexedDB.open("gf", 1); o.onerror = () => ok("no copy"); o.onupgradeneeded = () => { o.transaction.abort(); ok("no copy"); };
        o.onsuccess = () => { const g = o.result.transaction("kv").objectStore("kv").get("favs"); g.onsuccess = () => ok(g.result || "no copy"); }; })""")
    if mirrored != full["gf-favourites"]:
        problems.append(f"saved data: the copy of the favourites that notifications read holds {mirrored}")
    if page.evaluate("document.documentElement.dataset.theme") != "pink-dark":
        problems.append(f"saved data: the theme is {page.evaluate('document.documentElement.dataset.theme')!r}")
    recent = page.locator("#recent .pick-opt").evaluate_all("(as) => as.map((a) => a.getAttribute('href').slice(1))")
    if recent != full["gf-recent"]:
        problems.append(f"saved data: Home's recent places are {recent}")
    for sel, what in (("#installTip", "the install tip"), ("#pickWelcome", "the welcome"), ("#news", "a note about a new guide or restaurant")):
        if page.locator(sel).is_visible():
            problems.append(f"saved data: {what} shows again after being dismissed")
    page.locator("#recent .pick-opt").first.click()
    page.wait_for_selector("#list .row")
    if course_chip(page, "drink").get_attribute("aria-pressed") != "true" or shown(page) != ["straight"]:
        problems.append("saved data: Drinks, or the choice of what to show, was forgotten")
    if not re.search(r"\b2 items", order_bar(page)):
        problems.append(f"saved data: an order of two reads {order_bar(page)!r}")
    tab(page, "saved").click()
    row = page.locator("#list details.row")
    if row.count() != 1 or drink["name"] not in row.locator(".nm").inner_text():
        problems.append(f"saved data: Saved lists {page.locator('#list .row .nm').all_inner_texts()}, expected {drink['name']!r}")
    else:
        row.locator("summary").click()
        if row.locator("textarea[data-note]").input_value() != "Ask for a clean jug":
            problems.append(f"saved data: the note on {drink['name']!r} reads {row.locator('textarea[data-note]').input_value()!r}")
    open_places(page, "uk")
    if "Last used" not in places_row(page, rid).first.inner_text():
        problems.append(f"saved data: Places doesn't say {r['name']} was last used")
    open_settings(page)
    page.locator("#openUpload").click()
    page.wait_for_selector("#upload[open]")
    asked = norm_ws(page.locator("#reqList").inner_text())
    if "Somewhere Else (Leeds)" not in asked or "The city of Atlantis (Greece)" not in asked:
        problems.append(f"saved data: what was asked for from this phone reads {asked!r}")
    page.locator("#uploadClose").click()
    open_places(page, "intl")
    places_row(page, abroad).click()
    page.wait_for_selector("#cityList .row")
    note = page.locator("#cityList textarea[data-note]").evaluate_all("(ts, k) => ts.filter((t) => t.dataset.note === k).map((t) => t.value)", city_key)
    if note != ["Book ahead"]:
        problems.append(f"saved data: the note on {place!r} reads {note}")
    problems += [f"saved data: {e}" for e in errors]
    ctx.close()

    # the same phone before there were recent places: they start from where it was last
    ctx, page, errors = phone({k: v for k, v in full.items() if k != "gf-recent"})
    recent = page.locator("#recent .pick-opt").evaluate_all("(as) => as.map((a) => a.getAttribute('href').slice(1))")
    if recent != [rid, uk_city, abroad]:
        problems.append(f"saved data: with no recent places kept yet, Home shows {recent}, expected {[rid, uk_city, abroad]}")
    ctx.close()

    # 3. every kind of link the app or a notification has ever made, opened on a phone with nothing saved, and followed
    # with the app already open
    avoid = next(a for a in r["avoid"] if [item_slug(x["name"]) for x in r["items"] + r["avoid"]].count(item_slug(a["name"])) == 1)
    twice = next(((m, i) for m in menus for i in m["items"] if len(g := [x for x in m["items"] + m["avoid"] if item_slug(x["name"]) == item_slug(i["name"])]) > 1
                  and [x["section"] for x in g].count(i["section"]) == 1), None)
    opened = lambda page, name: page.locator("details.row[open] .nm", has_text=name).first.wait_for(timeout=8000)  # noqa: E731
    titled = lambda page, name: page.locator("#pickName", has_text=name).wait_for(timeout=8000)  # noqa: E731

    def form(page, field, value):
        page.wait_for_selector("#upload[open]", timeout=8000)
        page.wait_for_timeout(300)
        assert page.locator(field).input_value() == value, f"{field} holds {page.locator(field).input_value()!r}"

    def favs(page, note):
        page.wait_for_selector("#favImport[open]", timeout=8000)
        body = norm_ws(page.locator("#favImportBody").inner_text())
        assert "To add (2)" in body and drink["name"] in body and place in body and (note in body if note else "Notes" not in body), body[:160]

    both = [key(drink), city_key]
    links = [("a restaurant", f"#{rid}", lambda p: titled(p, r["name"])),
             ("a UK city", f"#{uk_city}", lambda p: titled(p, cities[uk_city]["name"])),
             ("a city abroad", f"#{abroad}", lambda p: titled(p, cities[abroad]["name"])),
             ("an item", f"#{rid}/{item_slug(drink['name'])}", lambda p: opened(p, drink["name"])),
             ("an item on the Avoid list", f"#{rid}/{item_slug(avoid['name'])}", lambda p: opened(p, avoid["name"])),
             ("an item that has gone", f"#{rid}/an-item-that-has-gone", lambda p: p.locator("#toast.show", has_text="has changed").wait_for(timeout=8000)),
             ("favourites, first form", "#favs=" + link_code({"v": 1, "f": both}), lambda p: favs(p, "")),
             ("favourites with notes", "#favs=" + link_code({"v": 2, "f": both, "n": {both[0]: "Ask for a clean jug"}}), lambda p: favs(p, "Ask for a clean jug")),
             ("a restaurant asked for", "#request=" + link_code({"v": 1, "name": "Somewhere Else", "area": "Leeds", "url": ""}), lambda p: form(p, "#reqName", "Somewhere Else")),
             ("a city asked for", "#request=" + link_code({"v": 1, "name": "Atlantis", "area": "Greece", "url": "", "kind": "city"}), lambda p: form(p, "#cityName", "Atlantis")),
             ("What's new", "?whatsnew", lambda p: p.wait_for_selector("#whatsNew[open] .news-items", timeout=8000))]
    if twice:
        m2, i2 = twice
        links.append(("an item whose name is used twice", f"#{m2['id']}/{item_slug(i2['name'])}--{item_slug(i2['section'])}", lambda p: opened(p, i2["name"])))
    for what, link, lands in links:
        for how in ("opened", "followed"):
            if how == "followed" and not link.startswith("#"):
                continue  # a query always loads the page afresh
            ctx = browser.new_context(color_scheme="light", service_workers="block", **IPHONE)
            page = ctx.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(f"page error: {e}"))  # noqa: B023
            try:
                if how == "followed":
                    page.goto(base + f"#{next(i for i in ids if i != rid)}")
                    page.wait_for_selector("#list .row")
                    page.wait_for_timeout(300)
                    page.evaluate("(h) => { location.hash = h; }", link)
                else:
                    page.goto(base + link)
                lands(page)
            except Exception as e:
                problems.append(f"link to {what} ({how}): {link[:60]} didn't open it ({str(e).splitlines()[0][:200]})")
            problems += [f"link to {what} ({how}): {e}" for e in errors]
            ctx.close()
    print(f"an old phone: a first release's phone with and without signal, {len(full)} saved keys kept and shown, {len(links)} kinds of link opened and followed")
    return problems


def check_c3_coming_back(env):
    base, browser, ids, cid = env.base, env.browser, env.ids, env.cid
    problems = []
    # C3: coming back to the app doesn't shut the row being read. On a city page the open lines move on in place; on the
    # menus a lost signal changes the header line only. And once a check has failed with the last good one over a week
    # ago, a line says how old the menus are, with Check now; a good check takes it away.
    back = "document.dispatchEvent(new Event('visibilitychange'))"
    ctx = browser.new_context(color_scheme="light", service_workers="block", **IPHONE)
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(f"page error: {e}"))
    page.goto(base + f"#{cid}")
    page.wait_for_selector("#cityList .row")
    row = page.locator("#cityList details.row").first
    row.locator("summary").click()
    row.locator("textarea[data-note]").fill("Coming back check")
    page.wait_for_timeout(700)
    page.evaluate(back)
    page.wait_for_timeout(700)
    if page.locator("#cityList details.row[open]").count() != 1:
        problems.append(f"coming back: the open place on {cid} was shut")
    page.evaluate("localStorage.removeItem('gf-notes')")
    # the menus: an item open, the signal gone, the last good check ten days ago
    page.goto(base + f"#{ids[0]}")
    page.reload()
    page.wait_for_selector("#list .row")
    page.wait_for_timeout(700)
    if page.locator("#age:not([hidden])").count():
        problems.append("coming back: the how-old line shows with the menus just checked")
    page.locator("#list details.row").first.locator("summary").click()
    page.evaluate("localStorage.setItem('gf-last-checked', new Date(Date.now() - 10 * 864e5).toISOString())")
    cut = lambda route: route.abort()
    ctx.route("**/data/restaurants.json", cut)
    page.evaluate(back)
    for _ in range(40):
        if "offline" in guide_line(page).inner_text().lower():
            break
        page.wait_for_timeout(100)
    else:
        problems.append("coming back: with the signal gone the header doesn't say offline")
    if not re.search(r"Offline, checked \d{1,2} \w{3}$", guide_line(page).inner_text().strip()):
        problems.append(f"coming back: offline, the header doesn't say when the menus were last checked ({guide_line(page).inner_text()!r})")
    if page.locator("#list details.row[open]").count() != 1:
        problems.append("coming back: the open item was shut when the signal went")
    age = norm_ws(page.locator("#age").inner_text()) if page.locator("#age:not([hidden])").count() else ""
    if not re.search(r"Menus last checked on \d{1,2} \w{3} \d{4}\. Check in store before ordering\.", age):
        problems.append(f"coming back: no line saying how old the menus are after a failed check ten days on ({age!r})")
    search_for(page, "a")
    if not page.locator("#age").is_visible():
        problems.append("coming back: the line saying how old the menus are goes while searching")
    search_for(page, "")
    page.locator("#list details.row:not([open]) > summary").first.click()  # the search shut the open item
    btn = page.locator("#age [data-checknow]")
    if not btn.count() or btn.bounding_box()["height"] < 43.5:
        problems.append("coming back: the how-old line has no Check now button of tap size")
    else:
        ctx.unroute("**/data/restaurants.json", cut)
        btn.click()
        for _ in range(40):
            if not page.locator("#age:not([hidden])").count():
                break
            page.wait_for_timeout(100)
        else:
            problems.append("coming back: the how-old line stays after a good check")
        if "offline" in guide_line(page).inner_text().lower() or page.locator("#list details.row[open]").count() != 1:
            problems.append("coming back: after Check now the header still says offline, or the open item was shut")
    problems += [f"coming back: {e}" for e in errors]
    print(f"coming back: an open place and an open item stay open; offline after ten days says {age!r}, gone after Check now")
    ctx.close()
    return problems


def check_c4_city_cold_start(env):
    base, browser, cid, cities = env.base, env.browser, env.cid, env.cities
    problems = []
    # C4: a cold start on a city page shows the list kept on the phone at once, with the card chip and the way back,
    # while the network is still silent; a newer list replaces it when it arrives
    ctx = browser.new_context(color_scheme="light", service_workers="block", **IPHONE)
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(f"page error: {e}"))
    page.goto(base + f"#{cid}")
    page.wait_for_selector("#cityList .row")
    page.wait_for_timeout(500)
    rows = page.locator("#cityList .row").count()
    card = chip(page, "card").count()
    held = []
    hold = lambda route: held.append(route)
    ctx.route("**/cities.json", hold)
    ctx.route("**/phrases.json", hold)
    page.reload(wait_until="commit")
    try:
        page.wait_for_selector("#cityList .row", timeout=3000)
    except Exception:
        problems.append(f"city cold start: {cid} waits on the network with nothing on screen")
    if page.locator("#cityList .row").count() != rows or page.locator(BACK_BUTTON).is_hidden() or chip(page, "card").count() != card:
        problems.append(f"city cold start: before the network answers {page.locator('#cityList .row').count()} of {rows} places show, "
                        f"Back hidden: {page.locator(BACK_BUTTON).is_hidden()}, card chips {chip(page, 'card').count()} of {card}")
    newer = json.loads(json.dumps(cities))
    newer[cid]["places"][0]["name"] += " (cold start check)"
    for route in held:
        if "cities.json" in route.request.url:
            route.fulfill(status=200, content_type="application/json", body=json.dumps(newer, ensure_ascii=False))
        else:
            route.continue_()
    try:
        page.locator("#cityList .row", has_text="(cold start check)").first.wait_for(timeout=5000)
    except Exception:
        problems.append("city cold start: the newer list didn't replace the saved one when it arrived")
    problems += [f"city cold start: {e}" for e in errors]
    print(f"city cold start: {rows} {cid} places on screen before the network answers, then the newer list")
    ctx.close()
    return problems


def check_c5_fields_and_saves(env):
    base, browser, ids, cid, index = env.base, env.browser, env.ids, env.cid, env.index
    problems = []
    # C5: every field is at least 16px (below that an iPhone zooms the page when it's tapped); a menu that can't be saved
    # on the phone is logged once; sharing favourites says when notes go with them; a UK branch's hours are read in UK
    # time wherever the phone's clock is
    small_js = """() => [...new Set([...document.querySelectorAll('input, textarea, select')].filter((e) => e.offsetParent && parseFloat(getComputedStyle(e).fontSize) < 16)
        .map((e) => (e.id || e.className || e.tagName) + ' ' + getComputedStyle(e).fontSize))]"""
    for where, sel in ((ids[0], "#list"), (cid, "#cityList")):
        ctx, page, _ = visit(browser, base + f"#{where}", wait=f"{sel} .row")
        page.locator(f"{sel} details.row").first.locator("summary").click()
        page.wait_for_timeout(200)
        if not page.locator(f"{sel} textarea").count():
            problems.append(f"fields: no note box in an opened row on {where} to measure")
        small = page.evaluate(small_js)
        if small:
            problems.append(f"fields: under 16px on {where}, so an iPhone zooms in on a tap: {small}")
        ctx.close()
    # the phone's storage refuses the menus
    full = ("const set = Storage.prototype.setItem; Storage.prototype.setItem = function (k, v) {"
            " if (k === 'gf-data-v2') throw new DOMException('full', 'QuotaExceededError'); return set.call(this, k, v); };")
    ctx, page, _ = visit(browser, base + "#all", init="localStorage.setItem('gf-selected', 'all');" + full)
    page.wait_for_timeout(800)
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    page.wait_for_timeout(500)
    logged = [e for e in json.loads(page.evaluate("localStorage.getItem('gf-errors')") or "[]") if "save the menus" in e.get("msg", "")]
    if len(logged) != 1:
        problems.append(f"saves: menus that couldn't be saved on the phone were logged {len(logged)} times, expected once")
    ctx.close()
    # favourites with a note: the button and the message say the notes go too
    first = next(i for i in menu_of(ids[0])["items"] if not i.get("role"))
    key = f"{ids[0]}|{first['section']}|{first['name']}"
    for notes in ({key: "Ask for a clean jug"}, {}):
        ctx, page, _ = visit(browser, base + "#all", init=SHARE_MOCK + "localStorage.setItem('gf-selected', 'all');"
                             f"localStorage.setItem('gf-favourites', JSON.stringify({json.dumps([key])}));"
                             f"localStorage.setItem('gf-notes', JSON.stringify({json.dumps(notes)}));")
        tab(page, "saved").click()
        btn = page.locator("#list [data-sharefavs]")
        label = norm_ws(btn.inner_text())
        page.evaluate("document.documentElement.style.setProperty('font-size', '22px', 'important')")  # Larger Text
        lines = page.evaluate("""() => { const r = document.createRange(); r.selectNodeContents(document.querySelector('#list [data-sharefavs]'));
            return new Set([...r.getClientRects()].map((x) => Math.round(x.top))).size; }""")
        btn.click()
        page.wait_for_timeout(150)
        text = (page.evaluate("window.__shared") or {}).get("text", "")
        if notes and ("and notes (1)" not in label or "with my notes" not in text or lines > 2):  # two lines are fine at Larger Text (the font differs by machine); three would be cramped
            problems.append(f"sharing with a note: button {label!r} on {lines} lines, message {text!r}")
        if not notes and ("notes" in label or "notes" in text):
            problems.append(f"sharing without notes: button {label!r}, message {text!r}")
        ctx.close()
    # a branch that shuts at 19:00, looked at at 18:30 UK time from a phone on Berlin time (19:30 there)
    chain = next(r for r in index["restaurants"] if r.get("osm"))
    at = {"latitude": 51.5308, "longitude": -0.1238}
    ctx, _ = with_branches(browser, at, branch_list(index, at, [(chain["id"], 0.3, "Euston Road", "Mo-Su 07:00-19:00")]), timezone_id="Europe/Berlin")
    page = ctx.new_page()
    page.clock.set_fixed_time("2026-11-03T18:30:00Z")
    page.goto(base)
    page.wait_for_selector(HOME_OPEN)
    chip(page, "near me").click()
    page.wait_for_selector("#near[open] .near-list li", timeout=15000)
    body = norm_ws(page.locator("#nearBody").inner_text())
    if "open until 19:00" not in body:
        problems.append(f"UK hours on a phone abroad: 18:30 in the UK, a branch open to 19:00 reads {body[:140]!r}")
    ctx.close()
    print("fields and saves: every field 16px or more; a failed save logged once; sharing names the notes; UK branch hours in UK time")
    return problems


def check_city_with_no_places(env):
    """A city may have no place that meets the app's bar (cities.json: an empty "places" with a sentence in "none").
    Its page says so where the places would be, links the list it was checked against, keeps its tips and footnotes,
    and has no tags introduction, no filters and no map chip; Places, search, the look-around, the map page,
    sharing and asking for the city again all work, with no errors. A city with places is drawn as before."""
    base, browser, cities, index = env.base, env.browser, env.cities, env.index
    problems = []
    empty = [c for c, city in cities.items() if not city["places"]]
    if not empty:
        print("city with no places: none in cities.json, nothing to check")
        return problems
    all_pins = sum(1 for c in cities.values() for p in c["places"] for l in p["locations"] if l.get("lat") is not None)
    chain = next((r for r in index["restaurants"] if r.get("osm")), None)
    for cid in empty:
        c = cities[cid]
        if not (c.get("none") or "").strip():
            problems.append(f"{cid}: no places and no 'none' sentence to show instead")
            continue
        # the phone stands in the middle of the city with the look-around on, and one chain's branch 300 m north
        at = {"latitude": sum(c["bounds"]["lat"]) / 2, "longitude": sum(c["bounds"]["lon"]) / 2}
        listing = branch_list(index, at, [(chain["id"], 0.3, "High Street", "")] if chain else [])
        ctx, _ = with_branches(browser, at, listing, init=SHARE_MOCK + "localStorage.setItem('gf-near-auto', 'on'); localStorage.setItem('gf-near-granted', '1');")
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda e, errors=errors: errors.append(f"page error: {e}"))
        page.on("console", lambda m, errors=errors: errors.append(f"console {m.type}: {m.text}") if m.type == "error" else None)
        page.goto(base + f"#{cid}")
        page.wait_for_selector("#cityList .city-none")
        page.wait_for_timeout(800)  # the look-around has answered and the page has been drawn again

        def shown(when):
            out = []
            if norm_ws(page.locator("#cityList .city-none").inner_text()) != norm_ws(c["none"]):
                out.append("the 'none' sentence isn't shown where the places would be")
            link = page.locator("#cityList .empty-links a")
            if link.count() != 1 or link.get_attribute("href") != c["list"]["url"] or norm_ws(link.inner_text()) != c["list"]["name"]:
                out.append("no link to the list it was checked against")
            if page.locator("#cityList .row").count():
                out.append("rows are listed")
            heads = [norm_ws(h).lower() for h in page.locator("#cityList h2.group-h").all_inner_texts()]
            if any(not h.startswith("the app's chains here") for h in heads):
                out.append(f"headings with nothing under them: {heads}")
            if not guide_line(page).inner_text().startswith("No places · checked "):
                out.append(f"the header line reads {guide_line(page).inner_text()!r}")
            if page.locator("#cityTagsMore").is_visible() or page.locator("#cityIntroLine").is_visible() or page.locator("#cityStrip").is_visible():
                out.append("the tags introduction shows, with no tags to explain")
            if page.locator("#chips [data-map], #chips [data-nearopen], #chips [data-kind], #cityMap").count():
                out.append("filters or a map are offered for no places")
            if re.search(r"\b0 (places?|say|are|is)\b", page.locator("#cityView").inner_text()):
                out.append("the page counts zero places")
            if page_title(page).inner_text().strip() != c["name"]:
                out.append(f"the title reads {page_title(page).inner_text()!r}")
            return [f"{cid} ({when}): {x}" for x in out]

        problems += shown("first visit")
        if chain and page.locator(".chains-here [data-chain]").count() != 1:
            problems.append(f"{cid}: the app's chain with a branch there isn't listed under the sentence")
        if page.evaluate(WIDE_JS):
            problems.append(f"{cid}: too wide: {page.evaluate(WIDE_JS)}")
        # the tips and the footnotes are all there
        page.locator("#cityTipsLabel").click()
        if page.locator("#cityTips > div").count() != len(c["tips"]) or not page.locator("#cityTips").is_visible() or f"({len(c['tips'])})" not in page.locator("#cityTipsLabel").inner_text():
            problems.append(f"{cid}: Before you go doesn't open to its {len(c['tips'])} tips")
        foot = norm_ws(page.locator("#cityFoot").inner_text())
        if any(norm_ws(n) not in foot for n in c.get("footNotes", [])) or c["list"]["name"] not in foot or "each place's own website" in foot:
            problems.append(f"{cid}: the footnotes read {foot!r}")
        # a search that finds nothing says so in the usual way, and clearing it brings the sentence back
        search_for(page, "zzqqzz")
        page.wait_for_timeout(300)
        if page.locator("#cityList .city-none").count() or "No places match" not in page.locator("#cityList").inner_text():
            problems.append(f"{cid}: a search that finds nothing reads {norm_ws(page.locator('#cityList').inner_text())[:80]!r}")
        search_for(page, "")
        page.wait_for_timeout(300)
        # coming back to the app runs the opening-hours timer and the look-around again
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        page.wait_for_timeout(700)
        problems += shown("after a search and coming back")
        # the share text doesn't promise any places, and Places lists it, saying it has none
        page.locator("#cityFoot [data-sharepage]").click()
        page.wait_for_timeout(300)
        shared = page.evaluate("window.__shared") or {}
        if not str(shared.get("url", "")).endswith("#" + cid) or "Places in" in shared.get("text", "") or c["name"] not in shared.get("text", ""):
            problems.append(f"{cid}: sharing it gives {shared}")
        open_places(page)
        opt = places_row(page, cid)
        said = norm_ws(opt.inner_text()) if opt.count() else ""
        if not said.endswith("No places") or "Places that say" in said or re.search(r"\b0 places?\b", said):
            problems.append(f"{cid}: its row under Places reads {said!r}")
        # asking for it again says it's already there
        page.locator("#pickList [data-askcity]").click()
        page.wait_for_selector("#upload[open]")
        page.locator("#cityName").fill(c["name"].lower())
        page.locator("#cityCountry").fill(c["country"])
        page.locator("#citySend").click()
        page.wait_for_timeout(300)
        if "already in the app" not in norm_ws(page.locator("#cityStatus").inner_text()):
            problems.append(f"{cid}: asking for it again said {norm_ws(page.locator('#cityStatus').inner_text())!r}")
        else:
            page.locator("#cityStatus [data-gotocity-req]").click()
            page.wait_for_timeout(300)
        if page.locator("dialog[open]").count() or not page.url.endswith("#" + cid):
            problems.append(f"{cid}: Open it didn't go back to its page: {page.url}")
        # the map page opens there with every other city's pins and none of its own
        tab(page, "map").click()
        page.wait_for_selector(MAP_OPEN)
        page.wait_for_selector("#liveMap path.you-dot", state="attached", timeout=15000)
        page.wait_for_timeout(500)
        if page.locator("#liveMap path.pin-place").count() != all_pins:
            problems.append(f"{cid}: the map page has {page.locator('#liveMap path.pin-place').count()} place pins, expected {all_pins}")
        page.go_back()
        page.wait_for_selector("#cityList .city-none")
        # the second visit is the same: there's no introduction to fold away
        page.reload()
        page.wait_for_selector("#cityList .city-none")
        page.wait_for_timeout(500)
        problems += shown("second visit")
        problems += [f"{cid}: {e}" for e in errors]
        print(f"city with no places: {cid} says so, links {c['list']['by']}'s list, {len(c['tips'])} tips, no tags, filters or map; Places, search, share, map page and asking again work; {len(errors)} errors")
        ctx.close()
    # and a city with places is drawn as before: every place a row, with the tags introduction and its count
    full = next(c for c, city in cities.items() if city["places"] and city.get("group") == cities[empty[0]].get("group"))
    ctx, page, errors = visit(browser, base + f"#{full}", wait="#cityList .row")
    n = len(cities[full]["places"])
    line = guide_line(page).inner_text()
    if page.locator("#cityList .row").count() != n or page.locator("#cityList .city-none").count() or not line.startswith(f"{n} place"):
        problems.append(f"{full}: with places, {page.locator('#cityList .row').count()} of {n} rows show and the header reads {line!r}")
    if not page.locator("#cityIntroLine").is_visible() or not page.locator("#cityTagsMore").is_visible() or "own website" not in norm_ws(page.locator("#cityFoot").inner_text()):
        problems.append(f"{full}: with places, the tags introduction or the sources line is missing")
    problems += [f"{full}: {e}" for e in errors]
    ctx.close()
    return problems


def check_ux_review(env):
    """Fixes from the UX review: a notice shows above an open sheet; a first load that fails offers Try again; a city's
    tags introduction agrees with its count; placeholders are readable in every theme; closing Near me returns to its
    chip; a row's buttons keep their labels inside at the largest text sizes; an English line under a list's name
    abroad is marked as the app's."""
    base, browser, ids, cities, index = env.base, env.browser, env.ids, env.cities, env.index
    problems = []
    # 1. a notice raised from a sheet is drawn on top of it (inside it), and goes back to the page when the sheet closes
    ctx, page, errors = visit(browser, base + "#all", init="localStorage.setItem('gf-selected', 'all')")
    page.locator("#openStrip:visible, #openWarnings:visible").first.click()
    page.wait_for_selector("#warnings[open]")
    page.evaluate("document.getElementById('refreshBtn').click()")  # any notice will do: Check for new menus always gives one
    page.wait_for_selector("#toast.show")
    top = page.evaluate("""() => { const t = document.getElementById('toast'), r = t.getBoundingClientRect();
        return [document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2) === t, t.parentElement.id, r.top >= 0 && r.bottom <= innerHeight]; }""")
    if top != [True, "warnings", True]:
        problems.append(f"notices: with Tips and warnings open the notice isn't on top of the sheet (on top, inside, on screen: {top})")
    page.keyboard.press("Escape")
    page.wait_for_timeout(200)
    if page.evaluate("document.getElementById('toast').parentElement.tagName") != "BODY":
        problems.append("notices: after the sheet closed the notice stayed inside it")
    # 2. placeholders (the only sign of what the search covers) reach 4.5:1 in every theme
    ratio_js = r"""(sel) => {
        const el = document.querySelector(sel);
        const rgba = (s) => s.match(/[\d.]+/g).map(Number);
        const lum = ([r, g, b]) => [r, g, b].map((v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; }).reduce((a, v, i) => a + v * [0.2126, 0.7152, 0.0722][i], 0);
        const bgOf = (e0) => { for (let e = e0; e; e = e.parentElement) { const v = rgba(getComputedStyle(e).backgroundColor); if (v.length < 4 || v[3] > 0.99) return v; } return [255, 255, 255]; };
        const [hi, lo] = [lum(rgba(getComputedStyle(el, '::placeholder').color)), lum(bgOf(el))].sort((x, y) => y - x);
        return (hi + 0.05) / (lo + 0.05);
    }"""
    worst = 21
    for theme in ("light", "dark", "pink-light", "pink-dark", "noir"):
        page.evaluate("(t) => document.documentElement.setAttribute('data-theme', t)", theme)
        for sel in (SEARCH_BOX, ".field input"):
            r = page.evaluate(ratio_js, sel)
            worst = min(worst, r)
            if r < 4.5:
                problems.append(f"placeholders: {sel} is {r:.2f}:1 in {theme}")
    page.evaluate("document.documentElement.removeAttribute('data-theme')")
    problems += [f"notices: {e}" for e in errors]
    ctx.close()
    # 3. the first load fails: the page says so with Try again, here and under Places, and a retry that works shows the menus
    ctx = browser.new_context(color_scheme="light", service_workers="block", **IPHONE)
    page = ctx.new_page()
    cut = lambda route: route.abort()  # noqa: E731
    ctx.route("**/data/restaurants.json", cut)
    page.goto(base + "#all")
    retry = page.locator("#loadError [data-retry]")
    retry.wait_for()
    said = norm_ws(page.locator("#loadError").inner_text())
    if "Check your signal, then try again." not in said or retry.bounding_box()["height"] < 43.5:
        problems.append(f"first load: after it failed the page reads {said!r}, or Try again is under tap size")
    open_places(page, "uk")
    if not retry.is_visible() or page.locator("#pickList .pick-opt").count() or "Loading" in page.locator("#pickList").inner_text():
        problems.append(f"first load: after it failed, Places reads {norm_ws(page.locator('main').inner_text())[:120]!r}")
    page.go_back()
    retry.click()  # still no signal: the button comes back
    page.wait_for_timeout(500)
    if not page.locator("#loadError [data-retry]:not([disabled])").is_visible() or guide_line(page).inner_text() != "Couldn't load menus":
        problems.append("first load: a second failure doesn't leave Try again ready")
    ctx.unroute("**/data/restaurants.json", cut)
    retry.click()
    page.wait_for_selector("#list .row")
    if retry.is_visible():
        problems.append("first load: after Try again worked, the failure still shows")
    ctx.close()
    # 4. each city's tags introduction agrees with its counts, an abroad list's English line says it's the app's, and
    # the app's own "Its website" under a quote is in English whatever the quote's language
    ctx, page, errors = visit(browser, base + "#all", init="localStorage.setItem('gf-selected', 'all')")
    for cid, c in cities.items():
        if not c["places"]:
            continue
        page.goto(base + f"#{cid}")
        page.reload()
        page.wait_for_selector("#cityList .row")
        intro = norm_ws(page.locator("#cityIntro").text_content())
        counts = {k: sum(1 for p in c["places"] if p["claim"] == k) for k in ("place-all", "list-all", "place-part", "separate")}
        if re.search(r"\b1 (say|are|have)\b", intro) or re.search(r"\b([2-9]|\d\d+) (says|is)\b", intro):
            problems.append(f"{cid}: About the tags doesn't agree with its counts: {intro!r}")
        if counts["place-all"] and f"{counts['place-all']} {'says so itself' if counts['place-all'] == 1 else 'say so themselves'}" not in intro:
            problems.append(f"{cid}: About the tags doesn't count its {counts['place-all']} own claims: {intro!r}")
        if ("That's its claim" in intro) != (len(c["places"]) == 1):
            problems.append(f"{cid}: About the tags speaks of {'several places' if len(c['places']) == 1 else 'one place'}: {intro!r}")
        abroad = c.get("language", "en") != "en"
        marked = page.evaluate("""() => [...document.querySelectorAll('#cityList .detail > div[data-quote]')].filter((d) => /^From /.test(d.textContent))
            .map((d) => /\\(in English, by the app\\)$/.test(d.textContent.trim()))""")
        if any(m != abroad for m in marked):
            problems.append(f"{cid}: " + ("an English line from a list abroad isn't marked as the app's" if abroad else "a UK listing is marked as the app's English"))
        if page.evaluate("[...document.querySelectorAll('#cityList blockquote cite')].filter((e) => e.lang !== 'en-GB').length"):
            problems.append(f"{cid}: 'Its website' under a quote isn't marked as English")
    problems += [f"tags introduction: {e}" for e in errors]
    ctx.close()
    # 5. closing Near me puts the focus back on its chip
    chain = next((r for r in index["restaurants"] if r.get("osm")), None)
    if chain:
        at = {"latitude": 51.5308, "longitude": -0.1238}
        ctx, _ = with_branches(browser, at, branch_list(index, at, [(chain["id"], 0.3, "Euston Road", "")]))
        page = ctx.new_page()
        page.goto(base)
        page.wait_for_selector(HOME_OPEN)
        chip(page, "near me").focus()
        page.keyboard.press("Enter")
        page.wait_for_selector("#near[open] .near-list li", timeout=15000)
        page.keyboard.press("Escape")
        page.wait_for_timeout(300)
        if not page.evaluate("!!document.activeElement && document.activeElement.id === 'nearBtn'"):
            problems.append(f"near me: closing the sheet left the focus on {page.evaluate('document.activeElement.tagName')}, not its button")
        ctx.close()
    # 6. at the largest text sizes a row's buttons keep their labels inside
    ctx, page, _ = visit(browser, base + f"#{ids[0]}")
    page.evaluate("document.documentElement.style.setProperty('font-size', '32px', 'important')")
    page.locator("#list details.row").first.locator("summary").click()
    page.wait_for_timeout(300)
    spilt = page.evaluate("""() => [...document.querySelectorAll('#list details.row[open] .foot-btns > *')].filter((b) => b.scrollWidth > b.clientWidth + 1)
        .map((b) => b.textContent.trim() + ' ' + b.scrollWidth + '>' + b.clientWidth)""")
    if spilt or not page.locator("#list details.row[open] .foot-btns > *").count():
        problems.append(f"larger text: at 32px these buttons spill out of their pills (or none was found): {spilt}")
    ctx.close()
    print(f"ux review: notices show above a sheet; placeholders at least {worst:.1f}:1; a failed first load offers Try again; "
          f"tags introductions agree with their counts; Near me returns the focus; buttons hold their labels at 32px")
    return problems


# how far the order bar covers the last thing on the page (under 0: it's clear)
OVER_JS = """() => {
    const last = [...document.querySelectorAll('main button, main a, main p')].filter((e) => !e.closest('[hidden]') && e.getBoundingClientRect().height).pop();
    return Math.round(last.getBoundingClientRect().bottom - document.querySelector('#orderBar').getBoundingClientRect().top);
}"""


# at the top of a page the header is unfolded and still, and the page has made room for it and for the order bar
BARS_STILL_JS = """() => {
    const top = document.querySelector('.top'), px = (n) => parseFloat(document.documentElement.style.getPropertyValue(n));
    return !(scrollY < 160 && top.classList.contains('collapsed')) && !top.getAnimations({ subtree: true }).length &&
        (top.classList.contains('collapsed') || px('--top-h') === top.offsetHeight) && px('--order-h') === document.querySelector('#orderBar').offsetHeight + 8;
}"""


def bars_still(page):
    """Wait for the header to finish unfolding and for the page to make room for it and the order bar: the page grows as
    they do, so its end isn't where it was, and a busy machine takes longer over it than a fixed pause. If they never
    settle, OVER_JS finds the bar over the last line."""
    for _ in range(100):
        if page.evaluate(BARS_STILL_JS):
            return
        page.wait_for_timeout(100)


def check_focus_and_large_text(env):
    """A sheet closed after a tap gives the focus back to what opened it (Safari doesn't focus a button on a tap), also when
    that was redrawn or has gone under the sheet; a craving chip keeps it; Saved's favourites have a heading. At very large
    text the order bar covers nothing at the end of the page and says in full what holds a card back, the menu keeps some
    room, and the coeliac card, Near me, All restaurants and the map's hint stay inside the screen. Run in WebKit too."""
    base, browser, cid = env.base, env.browser, env.cid
    problems = []
    milky = lambda i: i["order"] in ("any", "except", "swap") and len(i.get("ok") or []) > 1 and not i.get("role")  # noqa: E731
    menu = next(m for m in map(menu_of, env.ids) if m["avoid"] and any(map(milky, m["items"])))
    rid, names = menu["id"], [x["name"] for x in menu["items"] + menu["avoid"]]
    drink = next(i for i in menu["items"] if milky(i) and names.count(i["name"]) == 1)
    bad = min((a for a in menu["avoid"] if names.count(a["name"]) == 1), key=lambda a: abs(len(a["name"]) - 18))
    key = lambda i: f"{rid}|{i['section']}|{i['name']}"  # noqa: E731
    usual = lambda name, opt: {"name": name, "rid": rid, "place": "x", "items": [{"key": key(drink), "name": drink["name"], "opt": opt, "only": True}]}  # noqa: E731
    at = {"latitude": 51.5308, "longitude": -0.1238}
    chain = next(r["id"] for r in env.index["restaurants"] if r.get("osm"))
    listing = branch_list(env.index, at, [(chain, 0.3, "", "")])

    def phone(url, wait, **saved):
        saved = {"gf-intro-seen": ["menus", cid], "gf-favourites": [key(drink)], **{k.replace("_", "-"): v for k, v in saved.items()}}
        ctx, _ = with_branches(browser, at, listing, "".join(f"localStorage.setItem({json.dumps(k)}, {json.dumps(json.dumps(v))});" for k, v in saved.items()))
        page = ctx.new_page()
        page.goto(base + url)
        page.wait_for_selector(wait)
        page.wait_for_timeout(400)
        return ctx, page

    # 1. every way a sheet opens: by a tap, closed by Done and by Escape. No keyboard ring after a tap; there is one after a key
    good, held = usual("Good", drink["ok"][0]), usual("Held", "no such milk")
    for url, opener, sheet, back in ((f"#{rid}", "#filterBtn", "filters", "#filterBtn"), ("#saved", "#diaryAdd", "diary", "#diaryAdd"),
                                     ("", "#nearBtn", "near", "#nearBtn"), (f"#{cid}", CHIPS["card"], "gfcard", CHIPS["card"]),
                                     ("", "#usuals [data-usual]", "usual", "#usuals [data-usual]"),          # redrawn once its milk is changed
                                     (f"#{rid}", "#favAlert [data-usual]", "usual", "#pickName")):  # gone once a milk is chosen
        for how in ("Done", "Escape"):
            ctx, page = phone(url, opener, gf_usuals=[held if "favAlert" in opener else good])
            page.locator(opener).first.tap()
            page.wait_for_selector(f"#{sheet}[open]")
            page.wait_for_timeout(200)
            if sheet == "usual":
                page.locator("#usual select").first.select_option(drink["ok"][1])
            if how == "Done":
                page.locator(f"#{sheet} .sheet-head .link-btn").tap()
            else:
                page.keyboard.press("Escape")
            page.wait_for_selector(f"#{sheet}", state="hidden")
            page.wait_for_timeout(200)
            got = page.evaluate("""(sel) => { const a = document.activeElement; return { back: a === document.querySelector(sel), at: a.tagName + '#' + a.id, ring: getComputedStyle(a).outlineStyle !== 'none' }; }""", back)
            if not got["back"]:
                problems.append(f"focus: {sheet} opened from {opener} and closed by {how} leaves the focus on {got['at']}, not {back}")
            elif got["ring"] != (how == "Escape") and back != "#pickName":  # the page's name isn't a control and never shows one
                problems.append(f"focus: after {how} on {sheet}, {back} {'shows' if got['ring'] else 'has no'} keyboard ring")
            ctx.close()

    # a sheet that a link opens, in a tab already in use, has nothing to do with the last tap: back to the page's name
    ctx, page = phone("", "#nearBtn")
    tab(page, "saved").tap()
    page.wait_for_timeout(300)
    code = base64.urlsafe_b64encode(json.dumps({"v": 2, "f": [key(drink)], "n": {}}).encode("utf-8")).decode("ascii").rstrip("=")
    page.evaluate("(code) => { location.hash = 'favs=' + code; }", code)
    page.wait_for_selector("dialog[open]")
    page.keyboard.press("Escape")
    page.wait_for_selector("dialog[open]", state="hidden")
    page.wait_for_timeout(200)
    if page.evaluate("document.activeElement.id") != "pickName":
        problems.append("focus: a sheet opened by a link sends it to the last control tapped: " + page.evaluate("document.activeElement.outerHTML.slice(0, 80)"))
    ctx.close()

    # 2. choosing another craving keeps the focus on its chip
    ctx, page = phone("#can/hot", ".can-chain")
    page.locator('#canChips [data-can="sweet"]').tap()
    page.wait_for_timeout(300)
    if page.evaluate("document.activeElement.dataset.can") != "sweet":
        problems.append(f"focus: a craving chip sends it to {page.evaluate('document.activeElement.tagName')}")
    ctx.close()

    # 3. Saved: the favourites have a heading, with each restaurant's one level under it, and only while not searching
    ctx, page = phone("#saved", "#list .row")
    heads = page.evaluate("[...document.querySelectorAll('#list h2, #list h3')].map((h) => h.tagName + ' ' + h.firstChild.textContent)")
    if heads[:1] != ["H2 Your favourites"] or [h[:2] for h in heads[1:]] != ["H3"]:
        problems.append(f"Saved: the headings over the favourites are {heads}")
    ctx.close()

    # 4. the order bar, as it comes and with something holding the card back, up to the largest text
    for order, what in (([key(drink)], "an order"), ([key(bad), key(drink)], "a held-back order")):
        ctx, page = phone(f"#{rid}", "#orderBar:not([hidden])", gf_order={rid: order})
        for px in (16, 22, 32, 40, 53):
            for font in ("", WIDE_FONT):
                style = add_css(page, font + f"html {{ font-size: {px}px !important; }}")
                page.evaluate("window.scrollTo(0, 0)")
                page.wait_for_timeout(350)
                said = f"{what} at {px}px text{' in a wide font' if font else ''}"
                room = page.evaluate("""() => { const t = document.querySelector('.top'), b = document.querySelector('#orderBar').getBoundingClientRect();
                    return (b.top - (getComputedStyle(t).position === 'fixed' ? t.getBoundingClientRect().bottom : 0)) / innerHeight; }""")
                if px <= 40 and room < 0.25:
                    problems.append(f"{said}: the header and the order bar leave the menu {room:.0%} of the screen")
                cut = page.evaluate("(() => { const s = document.querySelector('#orderBarItems'); return s.scrollHeight > s.clientHeight + 1 || s.scrollWidth > s.clientWidth + 1; })()")
                if cut and "held" in what and px <= 40 and not (font and px > 22):  # a wide font at the largest sizes may need its fifth line
                    problems.append(f"{said}: what holds the card back is cut short ({page.locator('#orderBarItems').inner_text()!r})")
                bars_still(page)
                page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
                page.wait_for_timeout(350)
                over = page.evaluate(OVER_JS)
                if over > 0:
                    problems.append(f"{said}: the bar covers {over}px of the page's last line")
                style.remove()
        ctx.close()

    # an order begun on the page, with no change of text size to prompt it: the bar is measured when it appears
    ctx, page = phone(f"#{rid}", "#list .row")
    page.locator("#list .row summary").first.click()
    page.locator("#list .row[open] .order-btn").first.click()
    page.wait_for_selector("#orderBar:not([hidden])")
    bars_still(page)
    page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
    page.wait_for_timeout(350)
    over = page.evaluate(OVER_JS)
    if over > 0:
        problems.append(f"an order begun on the page: the bar covers {over}px of the page's last line")
    ctx.close()

    # 5. nothing sideways at the largest text
    for url, wait, opener, sheet in ((f"#{cid}", CHIPS["card"], CHIPS["card"], "gfcard"), ("", "#nearBtn", "#nearBtn", "near"), ("#all", "#list .rest-h", None, None), ("#map", "#liveMap", None, None)):
        ctx, page = phone(url, wait)
        if opener:
            page.locator(opener).first.tap()
            page.wait_for_selector("#near .near-list li" if sheet == "near" else f"#{sheet}[open]")
        for px in (32, 40, 48, 53):
            for font in ("", WIDE_FONT):
                style = add_css(page, font + f"html {{ font-size: {px}px !important; }}")
                page.wait_for_timeout(150)
                wide = page.evaluate("(id) => { const d = id ? document.getElementById(id) : document.documentElement; return d.scrollWidth - (id ? d.clientWidth : screen.width); }", sheet)
                if url == "#map":
                    wide = page.evaluate("(() => { const h = document.getElementById('mapHint'); h.hidden = false; const r = h.getBoundingClientRect(); return Math.ceil(Math.max(-r.left, r.right - screen.width)); })()")
                if wide > 1:
                    problems.append(f"{sheet or url} at {px}px text{' in a wide font' if font else ''} runs {wide}px past the edge")
                style.remove()
        ctx.close()
    print("focus and large text: sheets give the focus back after a tap, chips keep it; the order bar, coeliac card, Near me and All restaurants fit at up to 53px")
    return problems


def check_saved_dishes_follow(env):
    """A favourite follows a renamed section, with its note, only when no other dish had its name; the same guide read
    again still says what's now to avoid."""
    base, ids, browser = env.base, env.ids, env.browser
    problems = []
    low = lambda s: " ".join(s.lower().split())
    trim = lambda d: {"source": d["source"], "guide": {}, "items": [{k: i[k] for k in ("name", "section", "order", "ok", "not", "note") if k in i} for i in d["items"]],
                      "avoid": [{k: a[k] for k in ("name", "section", "gluten") if k in a} for a in d["avoid"]]}
    rid, dish = next((r, i) for r in ids for i in menu_of(r)["items"] if not i.get("role")
                     and sum(low(x["name"]) == low(i["name"]) for x in menu_of(r)["items"] + menu_of(r)["avoid"]) == 1)
    menu, old = menu_of(rid), {"name": dish["name"], "section": "An older section", "order": "asis"}
    key, now = f"{rid}|An older section|{dish['name']}", f"{rid}|{dish['section']}|{dish['name']}"
    for twin in (False, True):
        was = trim(menu)
        was["source"] = "an-older-guide.pdf"
        was["items"] = [old] + [i for i in was["items"] if twin or low(i["name"]) != low(dish["name"])]
        ctx, page, errors = visit(browser, base + f"#{rid}", init="if (!sessionStorage.getItem('once')) { sessionStorage.setItem('once', '1');"
                                  f"localStorage.setItem('gf-looked', JSON.stringify({{{json.dumps(rid)}: {json.dumps(was)}}}));"
                                  f"localStorage.setItem('gf-notes', JSON.stringify({{{json.dumps(key)}: 'no sauce'}}));"
                                  f"localStorage.setItem('gf-favourites', JSON.stringify([{json.dumps(key)}])); }}")
        saved, notes = (page.evaluate(f"JSON.parse(localStorage.getItem('{k}'))") for k in ("gf-favourites", "gf-notes"))
        want = key if twin else now
        if saved != [want] or notes != {want: "no sauce"}:
            problems.append(f"favourite in a renamed section ({'one of two' if twin else 'the only one'} with its name): saved {saved}, notes {notes}, expected {want!r}")
        if page.locator("#favAlert").is_visible() != twin:
            problems.append(f"favourite ({'one of two' if twin else 'the only one'} with its name): the alert is {'missing' if twin else 'showing'}")
        problems += [f"favourite in a renamed section: {e}" for e in errors]
        ctx.close()
    # the same guide, read again: an item the phone last saw on the list is on the Avoid list
    bad = next(a for a in menu["avoid"] if a.get("gluten"))
    was = trim(menu)
    was["avoid"] = [a for a in was["avoid"] if low(a["name"]) != low(bad["name"])]
    was["items"].append({"name": bad["name"], "section": bad["section"], "order": "asis"})
    ctx, page, errors = visit(browser, base + f"#{rid}", init="if (!sessionStorage.getItem('once')) { sessionStorage.setItem('once', '1');"
                              f"localStorage.setItem('gf-looked', JSON.stringify({{{json.dumps(rid)}: {json.dumps(was)}}})); }}")
    news = norm_ws(page.locator("#news").inner_text()) if page.locator("#news").is_visible() else ""
    if "has a correction" not in news or "now contain gluten" not in news:
        problems.append(f"the same guide read again: the note says {news!r}")
    else:
        page.locator("#news [data-news]").first.click()
        page.wait_for_selector("#changes[open]")
        if bad["name"] not in page.locator("#changesBody").inner_text() or "reading of it was corrected" not in page.locator("#changesBody").inner_text():
            problems.append("the same guide read again: What changed doesn't name the item and say the reading was corrected")
        close_sheet(page, "changes")
        page.locator("#news [data-seen]").first.click()
        page.reload()
        page.wait_for_selector("#list .row")
        if page.locator("#news").is_visible():
            problems.append("the same guide read again: the note comes back after Dismiss")
    problems += [f"the same guide read again: {e}" for e in errors]
    ctx.close()
    print("saved dishes: a renamed section is followed with its note, one of two dishes with a name isn't; a corrected guide is said once")
    return problems


def check_search_words(env):
    """A word that is a milk, or the start of a chain's name, still finds the dish it's in; a misspelling is offered, not guessed."""
    base, ids, browser = env.base, env.ids, env.browser
    problems = []
    words = lambda s: re.findall(r"[a-z]+", s.lower())
    menus = {rid: menu_of(rid) for rid in ids}
    rows = [(rid, i) for rid in ids for i in menus[rid]["items"] + menus[rid]["avoid"]]
    milks = {w for _, i in rows for o in i.get("not") or [] for w in words(o)} - {w for _, i in rows for o in i.get("ok") or [] for w in words(o)}
    ctx = browser.new_context(color_scheme="light", **IPHONE)
    ctx.add_init_script("localStorage.setItem('gf-selected', 'all')")
    page = ctx.new_page()
    page.goto(base + "#all")
    page.wait_for_selector("#list .row")
    found = lambda: page.evaluate("[...document.querySelectorAll('#list .row .nm, #avoid .row .nm')].map((n) => n.firstChild.textContent.trim() || n.textContent)")
    named = list(dict.fromkeys(i["name"] for _, i in rows if len(words(i["name"])) > 1 and set(words(i["name"])) & milks))
    eaten = {i["name"] for _, i in rows if i["course"] == "food" and not i.get("not")}
    for name in named[:: max(1, len(named) // 12)]:
        search_for(page, name)
        page.wait_for_timeout(200)
        if not any(name in f for f in found()):
            problems.append(f"search {name!r}: the dish of that name isn't found ({found()[:3]})")
        # in the name of something to eat the word isn't a milk, so nothing is said about milks
        if name in eaten and page.locator("#searchNote").is_visible():
            problems.append(f"search {name!r}: answered as if it asked for a milk ({norm_ws(page.locator('#searchNote').inner_text())[:90]!r})")
    # a dish word that also starts a chain's name
    chain = {r["id"]: words(r["name"]) for r in env.index["restaurants"]}
    both = next(((w, rid) for rid, i in rows for w in words(i["name"]) if len(w) > 3
                 and any(o != rid and any(n.startswith(w) and n != w for n in ns) for o, ns in chain.items())
                 and not any(n.startswith(w) for n in chain[rid])), None)
    if both:
        search_for(page, both[0])
        page.wait_for_timeout(200)
        shown = " ".join(page.locator("#list .rest-h, #avoid > .sub-h").all_inner_texts()).lower()
        name = next(r["name"] for r in env.index["restaurants"] if r["id"] == both[1])
        if name.lower() not in shown:
            problems.append(f"search {both[0]!r}: {name}'s dish isn't shown, only {shown[:120]!r}")
    # one letter missing
    dish = next(w for _, i in rows for w in words(i["name"]) if len(w) > 7 and w.isascii())
    wrong = dish[:4] + dish[5:]
    search_for(page, wrong)
    page.wait_for_timeout(200)
    if page.locator("#list .row, #avoid .row").count() or "or the Avoid list" not in page.locator("#list").inner_text():
        problems.append(f"search {wrong!r}: it doesn't say neither list has it ({page.locator('#list').inner_text()[:120]!r})")
    if not page.locator("#list [data-mean]").count():
        problems.append(f"search {wrong!r}: nothing offered for the misspelling of {dish!r}")
    else:
        page.locator("#list [data-mean]").click()
        page.wait_for_timeout(200)
        if not page.locator("#list .row, #avoid .row").count():
            problems.append(f"search {wrong!r}: Did you mean finds nothing")
    print(f"search words: {len(named)} dishes named after a ruled-out milk are found; {both and both[0]!r} isn't only a chain; {wrong!r} offers the dish")
    ctx.close()
    return problems


def check_long_menus_and_first_screens(env):
    """A menu opens on dishes, a long one jumps to its sections, the welcome stays on Home, and out-of-date guides are one line."""
    base, ids, browser = env.base, env.ids, env.browser
    problems = []
    ctx, page, errors = visit(browser, base, wait="#pickWelcome:not([hidden])")
    tab(page, "saved").click()
    page.wait_for_selector("#savedView:not([hidden])")
    if page.locator("#pickWelcome").is_visible():
        problems.append("the welcome card follows from Home to Saved")
    jumped = 0
    for rid in ids:
        menu = menu_of(rid)
        first = next(s for s in menu["sections"] if any(i["section"] == s for i in menu["items"]))
        if all(i.get("addon") or i.get("role") for i in menu["items"] if i["section"] == first):
            problems.append(f"{rid}: opens on {first!r}, which has no dish to order")
        page.goto(base + f"#{rid}")
        page.wait_for_selector("#list .row")
        heads = page.locator("#list .group-h")
        jump = page.locator("#list .jump")
        if heads.count() < 6:
            continue
        if jump.count() != 1:
            problems.append(f"{rid}: {heads.count()} sections and no Jump to")
            continue
        jumped += 1
        box = jump.bounding_box()
        if box["height"] < 44 or box["width"] < 44:
            problems.append(f"{rid}: Jump to is {box['width']:.0f} by {box['height']:.0f}pt")
        jump.click()
        page.wait_for_selector("#jumpTo[open]")
        page.locator("#jumpBody [data-to]").nth(heads.count() - 3).click()
        page.wait_for_timeout(300)
        at = page.evaluate("""() => { const h = document.activeElement; return { on: h.matches('.group-h'), top: h.getBoundingClientRect().top,
            under: document.querySelector('.top').getBoundingClientRect().bottom }; }""")
        if not at["on"] or not at["under"] - 1 <= at["top"] < 300 or page.locator("#jumpTo[open]").count():
            problems.append(f"{rid}: Jump to leaves the section's heading at {at}")
    problems += [f"long menus: {e}" for e in errors]
    ctx.close()
    ctx = browser.new_context(color_scheme="light", service_workers="block", **IPHONE)
    page = ctx.new_page()
    page.clock.install(time=datetime.now() + timedelta(days=800))
    page.goto(base)
    page.wait_for_selector("#stale:not([hidden])")
    lines = page.locator("#stale .stale-line")
    said = lines.first.inner_text()
    if lines.count() != 1 or not said.startswith(f"{len(ids)} guides") or any(r["name"] not in said for r in env.index["restaurants"]):
        problems.append(f"{len(ids)} out-of-date guides on Home: {lines.count()} lines, the first {said!r}")
    lines.first.click()
    page.wait_for_selector("#placesView:not([hidden])")
    if page.locator("#placesView .tag", has_text="Out of date").count() != len(ids):
        problems.append("the out-of-date line on Home doesn't open the chains, each tagged Out of date")
    ctx.close()
    print(f"long menus: every menu opens on a dish; {jumped} jump to their sections; one line on Home for {len(ids)} out-of-date guides")
    return problems


CHECKS = [
    ("saved_dishes_follow", check_saved_dishes_follow),
    ("search_words", check_search_words),
    ("long_menus", check_long_menus_and_first_screens),
    ("focus_and_large_text", check_focus_and_large_text),
    ("pages_and_back", check_pages_and_back),
    ("city_with_no_places", check_city_with_no_places),
    ("ux_review", check_ux_review),
    ("c1_mixed_load", check_c1_mixed_load),
    ("c2_odd_links", check_c2_odd_links),
    ("old_phone", check_old_phone),
    ("c3_coming_back", check_c3_coming_back),
    ("c4_city_cold_start", check_c4_city_cold_start),
    ("c5_fields_and_saves", check_c5_fields_and_saves),
    ("every_page", check_every_page),
    ("what_can_i_have", check_what_can_i_have),
    ("diary_and_trip_pack", check_diary_and_trip_pack),
    ("damaged_and_full_storage", check_damaged_and_full_storage),
    ("e_review", check_e_review),
    ("the_berlin_page_in_light", check_the_berlin_page_in_light),
    ("uk_cities", check_uk_cities),
    ("berlin_on_a_sunday_evening", check_berlin_on_a_sunday_evening),
    ("final_review", check_final_review),
    ("add_a_menu_without_a", check_add_a_menu_without_a),
    ("staff_card_wording_the_german", check_staff_card_wording_the_german),
    ("accessibility", check_accessibility),
    ("help_wording", check_help_wording),
    ("first_visit", check_first_visit),
    ("search", check_search),
    ("food_safety", check_food_safety),
    ("f13_build_an_order", check_f13_build_an_order),
    ("dish_questions", check_dish_questions),
    ("usual_orders", check_usual_orders),
    ("logos", check_logos),
    ("wording", check_wording),
    ("u1_content_first", check_u1_content_first),
    ("u14", check_u14),
    ("u2_and_u3", check_u2_and_u3),
    ("u4_and_u5", check_u4_and_u5),
    ("u6", check_u6),
    ("u8", check_u8),
    ("u9", check_u9),
    ("u10", check_u10),
    ("u11", check_u11),
    ("u12", check_u12),
    ("u13", check_u13),
    ("themes", check_themes),
    ("s1", check_s1),
    ("food_and_drinks", check_food_and_drinks),
    ("avoid_rows_without_a_list", check_avoid_rows_without_a_list),
    ("f1", check_f1),
    ("f4", check_f4),
    ("f6", check_f6),
    ("s2", check_s2),
    ("s3", check_s3),
    ("s4_and_s5", check_s4_and_s5),
    ("f2", check_f2),
    ("o5", check_o5),
    ("o8", check_o8),
    ("o4", check_o4),
    ("f12", check_f12),
    ("x5", check_x5),
    ("x6", check_x6),
    ("x3", check_x3),
    ("x9", check_x9),
    ("x11", check_x11),
    ("x12", check_x12),
    ("add_a_menu_with_the", check_add_a_menu_with_the),
    ("f3", check_f3),
    ("o6", check_o6),
    ("tap_through_one_restaurant", check_tap_through_one_restaurant),
    ("f7_map", check_f7_map),
    ("newer_menus_while_reading", check_newer_menus_while_reading),
    ("compare_chains", check_compare_chains),
    ("hungry_now", check_hungry_now),
    ("f8_near_me", check_f8_near_me),
    ("f16_live_map", check_f16_live_map),
    ("whats_new", check_whats_new),
    ("f10_read_aloud", check_f10_read_aloud),
    ("f11_notes", check_f11_notes),
    ("f14_guide_link", check_f14_guide_link),
    ("f15_requests", check_f15_requests),
    ("city_requests", check_city_requests),
    ("f5_push", check_f5_push),
]


class Env:
    """What every check shares: the server, the restaurants, the first city, the browser and the arguments."""

    def __init__(self, **kw):
        self.__dict__.update(kw)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--shots", type=Path, help="save a screenshot of each page here")
    ap.add_argument("--only", help="run only the checks whose name contains this (see CHECKS; 'webkit' for the WebKit pass)")
    ap.add_argument("--list", action="store_true", help="list the checks and stop")
    args = ap.parse_args()
    if args.list:
        for name, _ in CHECKS:
            print(name)
        print("webkit")
        return
    index = json.loads((SITE / "data" / "restaurants.json").read_text(encoding="utf-8"))
    ids = [r["id"] for r in index["restaurants"]]
    cities = json.loads((SITE / "cities.json").read_text(encoding="utf-8"))
    cid = next(iter(cities))
    httpd, base = serve()
    problems = []
    if args.shots:
        args.shots.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as p:
        browser = p.chromium.launch()
        env = Env(base=base, ids=ids, cid=cid, cities=cities, index=index, browser=browser, args=args, p=p)
        for name, check in CHECKS:
            if args.only and args.only not in name:
                continue
            problems += check(env)
        browser.close()

        # the iPhone runs WebKit, not Chromium: every page, the sheets and uploads again in Safari's engine
        if not args.only or args.only in "webkit":
            problems += webkit_checks(env)
    httpd.shutdown()

    if problems:
        print("\nUI CHECK FAILED:")
        for pr in problems:
            print(" -", pr)
        sys.exit(1)
    print("UI checks passed")


if __name__ == "__main__":
    main()
