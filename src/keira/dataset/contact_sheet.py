import html
import json
from pathlib import Path

_TEMPLATE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Keira candidates</title>
<style>
body {{ font-family: sans-serif; margin: 16px; background: #111; color: #eee; }}
.grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); gap: 16px; }}
figure {{ margin: 0; text-align: center; }}
img {{ width: 100%; height: auto; border-radius: 6px; }}
.num {{ font-size: 2.5rem; font-weight: bold; }}
.ok {{ color: #6c6; }}
.bad {{ color: #e77; font-size: 0.85rem; }}
</style>
</head>
<body>
<div class="grid">
{cells}
</div>
</body>
</html>
"""


def build_contact_sheet(candidates_dir: Path) -> Path:
    manifest = json.loads((candidates_dir / "manifest.json").read_text(encoding="utf-8"))
    numbers = []
    for name in manifest:
        stem = Path(name).stem
        if not stem.startswith("candidate_") or not stem[len("candidate_"):].isdigit():
            continue
        if (candidates_dir / name).exists():
            numbers.append(int(stem[len("candidate_"):]))
    def badge(n: int) -> str:
        qa = manifest[f"candidate_{n:02d}.png"].get("qa")
        if qa is None:
            return ""
        if qa["passed"]:
            return '<div class="ok">QA ok</div>'
        return f'<div class="bad">QA: {html.escape("; ".join(qa["issues"]))}</div>'

    cells = "\n".join(
        f'<figure><img src="candidate_{n:02d}.png" alt="candidate {n}">'
        f'<div class="num">{n}</div>{badge(n)}</figure>'
        for n in sorted(numbers)
    )
    out = candidates_dir / "contact_sheet.html"
    out.write_text(_TEMPLATE.format(cells=cells), encoding="utf-8")
    return out
