// Apply the saved theme before the first paint, so the page doesn't flash the wrong colours. Loaded as a file rather
// than written inline, so the content security policy needs no hash of its text (a stale hash would break the app).
// What is saved under gf-theme: "auto", "light" or "dark" (Clay), "pink-auto", "pink-light" or "pink-dark",
// or "noir-auto", "noir-light" or "noir-dark": Noir looks the same in all three, and remembers the mode to go back to.
// Clay on auto sets no attribute, and styles.css follows the phone. Pink on auto asks the phone here.
function gfTheme(t) {
  if (t === "pink-auto") t = matchMedia("(prefers-color-scheme: dark)").matches ? "pink-dark" : "pink-light";
  if (t && t.startsWith("noir-")) t = "noir";
  if (t && t !== "auto") document.documentElement.setAttribute("data-theme", t); else document.documentElement.removeAttribute("data-theme");
}
try { gfTheme(localStorage.getItem("gf-theme")); } catch (e) {}
