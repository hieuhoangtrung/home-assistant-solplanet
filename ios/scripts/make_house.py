"""Copy the animated house (SVG + CSS) from the phone web app into the iOS app bundle.

Run after changing the drawing in cloud/public/index.html:  python3 ios/scripts/make_house.py
"""
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[2]
src = (ROOT / "cloud/public/index.html").read_text()
i = src.index('<svg id="houseArt"')
svg = src[i:src.index("</svg>", i) + 6]
j = src.index("/* house illustration")
css = src[j:src.index("</style>", j)]

page = f"""<!doctype html>
<html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1, user-scalable=no">
<style>
html, body {{ margin: 0; padding: 0; background: transparent; overflow: hidden; -webkit-user-select: none; user-select: none; }}
{css}</style></head>
<body>
{svg}
<script>
// Called from Swift: same rules as the web app (dashes run toward where the power goes).
function flow(id, w, forward) {{
  const el = document.getElementById("flow-" + id);
  if (!el) return;
  el.classList.toggle("on", Math.abs(w) >= 60);
  el.classList.toggle("back", !forward);
  el.style.setProperty("--flow-s", Math.min(Math.max(2.4 - Math.abs(w) / 1000 * 0.2, 0.5), 2.4).toFixed(2) + "s");
}}
function update(pv, load, batt, grid) {{
  document.getElementById("houseArt").classList.toggle("night", pv < 30);
  flow("solar", pv, true);
  flow("batt", batt, batt < 0);
  flow("house", load, true);
  flow("grid", grid, grid < 0);
}}
</script>
</body></html>
"""
out = ROOT / "ios/SolarBattery/Resources/house.html"
out.write_text(page)
print("wrote", out.relative_to(ROOT), len(page), "bytes")
