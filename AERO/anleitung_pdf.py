"""
Baut ANLEITUNG.pdf aus ANLEITUNG.md (Markdown -> HTML -> Chromium).

Nicht Teil des Programms, nur ein Werkzeug fuer die Doku. Braucht zusaetzlich
die Pakete markdown und playwright samt einem Chromium:

    python -m pip install markdown playwright
    python -m playwright install chromium
    python anleitung_pdf.py                 # schreibt ANLEITUNG.pdf daneben

Mit --chrome PFAD laesst sich ein vorhandenes Chromium angeben.
"""

from __future__ import annotations

import argparse
import asyncio
import re
from datetime import date
from pathlib import Path

HIER = Path(__file__).resolve().parent

CSS = """
@page { size: A4; margin: 22mm 20mm 20mm 20mm; }
:root { --akzent:#253494; --rot:#cf2027; --text:#1c1f24; --grau:#5b6270; --linie:#dfe3e8; --fl:#f4f6f9; }
html { font-family: "Segoe UI", "Liberation Sans", "DejaVu Sans", Arial, sans-serif; font-size: 10.5pt;
       color: var(--text); line-height: 1.5; -webkit-print-color-adjust: exact; print-color-adjust: exact; }
body { margin: 0; }
.titel { height: 245mm; display: flex; flex-direction: column; justify-content: center; page-break-after: always; }
.titel .band { height: 6px; width: 80px; background: var(--rot); margin-bottom: 18px; }
.titel h1 { font-size: 34pt; margin: 0 0 6px; color: var(--akzent); letter-spacing: -0.5px; }
.titel .unter { font-size: 13pt; color: var(--grau); margin-bottom: 28px; }
.titel .intro { max-width: 150mm; font-size: 11pt; }
.titel .meta { margin-top: 40px; color: var(--grau); font-size: 9.5pt; border-top: 1px solid var(--linie); padding-top: 10px; }
.inhalt { page-break-after: always; }
.inhalt h2 { border: none; margin-top: 0; }
.inhalt ul { list-style: none; padding-left: 0; font-size: 11.5pt; }
.inhalt li { padding: 5px 0; border-bottom: 1px dotted var(--linie); }
.inhalt a { color: var(--text); text-decoration: none; }
h2 { font-size: 17pt; color: var(--akzent); margin: 0 0 10px; padding-bottom: 5px;
     border-bottom: 2px solid var(--akzent); page-break-before: always; page-break-after: avoid; }
h3 { font-size: 12.5pt; color: var(--akzent); margin: 18px 0 6px; page-break-after: avoid; }
p, li { orphans: 3; widows: 3; }
ul, ol { padding-left: 20px; } li { margin: 3px 0; }
a { color: var(--akzent); }
code { font-family: "Consolas", "DejaVu Sans Mono", monospace; font-size: 9pt; background: var(--fl);
       border: 1px solid var(--linie); border-radius: 3px; padding: 0 3px; }
pre { background: var(--fl); border: 1px solid var(--linie); border-left: 3px solid var(--akzent);
      border-radius: 4px; padding: 8px 10px; white-space: pre-wrap; word-break: break-all; page-break-inside: avoid; }
pre code { border: none; background: none; padding: 0; }
table { border-collapse: collapse; width: 100%; margin: 10px 0 14px; font-size: 9.5pt; }
tr { page-break-inside: avoid; }
th { background: var(--akzent); color: #fff; text-align: left; padding: 6px 8px; }
td { padding: 5px 8px; border-bottom: 1px solid var(--linie); vertical-align: top; }
tr:nth-child(even) td { background: var(--fl); }
blockquote { margin: 10px 0; padding: 6px 12px; border-left: 3px solid var(--rot); background: #fdf3f3; }
strong { color: #111; }
"""


def listen_reparieren(text: str) -> str:
    """GitHub-Markdown ist bei Listen grosszuegiger als Python-Markdown:
    Leerzeile vor einer Liste ergaenzen, Unterpunkte auf 4 Leerzeichen."""
    aus, vorher, im_code = [], "", False
    for zeile in text.split("\n"):
        if zeile.startswith("```"):
            im_code = not im_code
        if not im_code:
            if re.match(r"^ {2,3}([*-] )", zeile):
                zeile = "    " + zeile.lstrip()
            ist_punkt = bool(re.match(r"^\s*([*-]|\d+\.) ", zeile))
            war_liste = bool(re.match(r"^\s*([*-]|\d+\.) ", vorher)) or vorher.startswith(" ")
            if ist_punkt and vorher.strip() and not war_liste and not vorher.startswith("|"):
                aus.append("")
        aus.append(zeile)
        vorher = zeile
    return "\n".join(aus)


def html_bauen(quelle: Path, stand: str) -> str:
    import markdown

    text = listen_reparieren(quelle.read_text(encoding="utf-8"))
    _titel, rest = text.split("\n", 1)
    intro, _, rumpf = rest.partition("\n---\n")
    md = markdown.Markdown(extensions=["tables", "fenced_code", "toc", "sane_lists"],
                           extension_configs={"toc": {"toc_depth": "2-2"}})
    koerper = re.sub(r"<hr\s*/?>", "", md.convert(rumpf))
    intro_html = markdown.markdown(intro, extensions=["tables"])
    return f"""<!doctype html><html lang="de"><head><meta charset="utf-8">
<title>Aero Studio - Anleitung</title><style>{CSS}</style></head><body>
<section class="titel"><div class="band"></div><h1>Aero Studio</h1>
<div class="unter">Anleitung · Rennschmiede Pforzheim</div>
<div class="intro">{intro_html}</div>
<div class="meta">Stand {stand} · Regelwerk FS Rules 2027 v1.0 · Quelle: AERO/ANLEITUNG.md im
Repository Jonger1/RSP25-26-Fahrwerk-Vergleich</div></section>
<section class="inhalt"><h2>Inhalt</h2>{md.toc}</section>
{koerper}
</body></html>"""


async def _drucken(html_datei: Path, ziel: Path, chrome: str | None) -> None:
    from playwright.async_api import async_playwright

    fuss = ('<div style="width:100%;font-size:8pt;color:#5b6270;padding:0 20mm;'
            'display:flex;justify-content:space-between;font-family:sans-serif">'
            '<span>Aero Studio – Anleitung</span><span>Seite <span class="pageNumber">'
            '</span> von <span class="totalPages"></span></span></div>')
    async with async_playwright() as p:
        browser = await p.chromium.launch(executable_path=chrome) if chrome \
            else await p.chromium.launch()
        seite = await browser.new_page()
        await seite.goto(html_datei.resolve().as_uri())
        await seite.pdf(path=str(ziel), format="A4", print_background=True,
                        display_header_footer=True, header_template="<div></div>",
                        footer_template=fuss,
                        margin={"top": "20mm", "bottom": "18mm",
                                "left": "20mm", "right": "20mm"})
        await browser.close()


def main(argv: list[str] | None = None) -> int:
    teil = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    teil.add_argument("--quelle", type=Path, default=HIER / "ANLEITUNG.md")
    teil.add_argument("--aus", type=Path, default=HIER / "ANLEITUNG.pdf")
    teil.add_argument("--stand", default=f"{date.today():%d.%m.%Y}")
    teil.add_argument("--chrome", default=None, help="Pfad zu einem Chromium")
    arg = teil.parse_args(argv)

    html_datei = arg.aus.with_suffix(".tmp.html")
    html_datei.write_text(html_bauen(arg.quelle, arg.stand), encoding="utf-8")
    try:
        asyncio.run(_drucken(html_datei, arg.aus, arg.chrome))
    finally:
        html_datei.unlink(missing_ok=True)
    print(f"Geschrieben: {arg.aus}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
