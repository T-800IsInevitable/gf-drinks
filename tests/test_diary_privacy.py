"""The visit diary is health information: phone only. Nothing that builds a link, a report, an upload or the error details
may touch it. The diary's own code sits between two markers in app.js; anywhere else a mention has to be one of the few
known ones, so a new use outside the block fails here and gets looked at."""
import pathlib
import re
import unittest

SITE = pathlib.Path(__file__).resolve().parent.parent / "site"
START, END = "// ---------- visit diary and trip packs", "// ---------- toast ----------"
ALLOWED = (r"self\.gfDiary; // site/diary\.js", r'^\s*diary: \(id\) => openDiary\(diary\.find', r"^\s*renderDiary\(\);$")


class DiaryPrivacy(unittest.TestCase):
    def test_app_mentions_stay_in_the_diary_block(self):
        text = (SITE / "app.js").read_text(encoding="utf-8").replace("\r\n", "\n")
        self.assertEqual((text.count(START), text.count(END)), (1, 1))
        a, b = text.index(START), text.index(END)
        outside = (text[:a] + text[b:]).splitlines()
        strays = [ln.strip() for ln in outside if re.search(r"diary", ln, re.I) and not any(re.search(p, ln) for p in ALLOWED)]
        self.assertEqual(strays, [], "the diary is named outside its own block")

    def test_no_other_file_reads_it(self):
        for f in SITE.glob("*.js"):
            if f.name in ("app.js", "diary.js", "sw.js"):  # sw.js only lists diary.js among the files it saves
                continue
            self.assertIsNone(re.search(r"(?i)diary", f.read_text(encoding="utf-8")), f.name)
        sw = (SITE / "sw.js").read_text(encoding="utf-8").replace('"diary.js"', "")
        self.assertIsNone(re.search(r"(?i)diary", sw), "sw.js")

    def test_nothing_copies_all_of_the_phone_storage(self):
        # a dump of every saved key (an export, a debug report) would carry the diary out without naming it
        for f in SITE.glob("*.js"):
            self.assertIsNone(re.search(r"localStorage\.key\(|keys\(localStorage|entries\(localStorage|in localStorage", f.read_text(encoding="utf-8")), f.name)

    def test_outgoing_builders_do_not_name_it(self):
        text = (SITE / "app.js").read_text(encoding="utf-8").replace("\r\n", "\n")
        for name in ("favsLink", "errorDetails", "shareFavs", "reportItem", "reportPlace"):
            m = re.search(r"(?:function " + name + r"\(|const " + name + r" = )", text)
            self.assertTrue(m, name)
            body = text[m.start():m.start() + 3000].split("\n  function ")[0]
            self.assertIsNone(re.search(r"(?i)diary", body), name)


if __name__ == "__main__":
    unittest.main()
