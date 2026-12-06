"""Render a lightweight, honest SVG projection of actual Companion 3D vectors.

This is a 2D perspective preview of the same data sent to Blender, not a
Blender render or a newly inferred embedding. No external libraries needed.
"""
import json
import math
from pathlib import Path
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parents[2]
DATA = json.loads((ROOT / "docs/showcase/semantic-space-points.json").read_text())
OUT = ROOT / "docs/showcase/semantic-space-preview.svg"
PALETTE = {
    "3D printing": "#4fd5ed", "Fabrication": "#f5a96c", "Travel": "#aa87f6",
    "Sports": "#f3d16f", "Food & dining": "#ef8587",
    "People & family": "#efa4d2", "Vehicles": "#9cc8e3",
    "Outdoors": "#79d7a1", "Technology": "#8dafea", "Other": "#c3cbd0",
}
assert DATA["schema_version"] == 2 and DATA["points_are_actual_projections"]
assert sum(g["plotted_vector_count"] for g in DATA["datasets"]) == len(DATA["points"])
markup = [
 '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1180 650" role="img" aria-labelledby="title description">',
 '<title id="title">Actual BlackBox Companion semantic embeddings · separate 256D and 384D spaces</title>',
 '<desc id="description">Perspective visualization of stored source-bound vectors. 1591 sampled observations from 256 dimensions and 9 from 384 dimensions. Position uses reproducible seeded projections and cannot be compared across source embedding dimensions.</desc>',
 '<defs><linearGradient id="bg" x2="1" y2="1"><stop stop-color="#06131e"/><stop offset="1" stop-color="#182838"/></linearGradient><filter id="glow"><feGaussianBlur stdDeviation="2.5"/></filter></defs>',
 '<style>text{font-family:ui-sans-serif,system-ui,sans-serif}.muted{fill:#96b3c5}.headline{fill:#f4fafc;font-weight:700} .dots{animation:pulse 5s ease-in-out infinite}@keyframes pulse{50%{opacity:.86}}@media(prefers-reduced-motion:reduce){.dots{animation:none}}</style>',
 '<rect width="1180" height="650" rx="20" fill="url(#bg)"/>',
 '<text x="32" y="43" font-size="13" letter-spacing="2" fill="#8cdae2">BLACKBOX COMPANION  /  REAL EMBEDDING SPACE</text>',
 '<text x="32" y="82" class="headline" font-size="29">The structure already hiding inside my footage</text>',
 '<text x="32" y="113" class="muted" font-size="14">1,600 actual projected observations · separate vector models · no reanalysis</text>',
 '<path d="M595 154 V573" stroke="#7493a3" stroke-width="1.5" stroke-dasharray="5 8" opacity=".46"/>',
 '<text x="245" y="161" class="headline" font-size="19">256-D OBSERVATIONS</text>',
 '<text x="245" y="184" class="muted" font-size="13">7,244 stored vectors · 1,591 shown</text>',
 '<text x="793" y="161" class="headline" font-size="19">384-D OBSERVATIONS</text>',
 '<text x="793" y="184" class="muted" font-size="13">9 stored vectors · 9 shown</text>',
 '<g class="dots">',
]
for point in sorted(DATA["points"], key=lambda item: item["position"][2]):
    x, y, z = point["position"]
    sx = 580 + 18.0 * x + 4.3 * z
    sy = 375 - 17.8 * y - 4.5 * z
    radius = max(1.3, min(3.6, 2.0 + .085 * z))
    color = PALETTE[point["theme"]]
    opacity = max(.35, min(.97, .72 + .015 * z))
    markup.append(
        f'<circle cx="{sx:.2f}" cy="{sy:.2f}" r="{radius:.2f}" '
        f'fill="{color}" opacity="{opacity:.2f}">'
        f'<title>{escape(point["theme"])} · {point["embedding_dimensions"]}D source embedding</title></circle>'
    )
markup += [
 '</g>',
 '<rect x="28" y="574" width="1124" height="50" rx="10" fill="#1c3441" opacity=".88"/>',
 '<text x="45" y="595" fill="#b9d4dd" font-size="13">Colors: inferred scene themes · Each dot = one existing embedding · Distances across the dashed divider are not meaningful</text>',
 '<text x="45" y="615" fill="#779daa" font-size="11">Separate seeded 3D projections · Original footage, identifiers, and descriptive text excluded from this SVG</text>',
 '</svg>',
]
OUT.write_text("\n".join(markup) + "\n")
print("Rendered actual-data preview:", OUT, "dots:", len(DATA["points"]))
