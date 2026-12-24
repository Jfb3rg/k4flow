"""One private A4 summary for manual entry, built entirely in memory."""

from io import BytesIO

from reportlab.lib.pagesizes import A4
from reportlab.pdfgen.canvas import Canvas

from .ledger import k4_groups
from .declarations import RULE, entry_quantity


def number(value, quantity=False):
    if not value:
        return "0" if quantity else "0,00"
    text = format(value, ",f" if quantity else ",.2f")
    if quantity and "." in text:
        text = text.rstrip("0").rstrip(".")
    return text.replace(",", " ").replace(".", ",")


def document(portfolio, year, marked, warnings, ongoing, missing, other, *, older=()):
    buf = BytesIO()
    page = Canvas(buf, pagesize=A4)
    page.setTitle(f"K4Flow | K4-underlag {year}")
    page.setAuthor("K4Flow")
    navy, blue, gray, white = "#13233D", "#1854A0", "#44546B", "#FFFFFF"

    def box(x, y, w, h, color):
        page.setFillColor(color)
        page.roundRect(x, y, w, h, 7, fill=1, stroke=0)

    def label(x, y, text, size=10, color=navy, bold=False, right=False, width=520):
        font = "Helvetica-Bold" if bold else "Helvetica"
        page.setFillColor(color)
        length = page.stringWidth(text, font, size)
        page.setFont(font, min(size, size * width / max(length, 1)))
        (page.drawRightString if right else page.drawString)(x, y, text)

    rows = [(coin, *row) for coin, data in portfolio.items() for row in k4_groups(data)]
    box(30, 707, 535, 103, navy)
    label(48, 786, "K4Flow   /   KRYPTOVALUTOR", 10, "#FFBE66", True)
    label(48, 751, "K4-underlag   /   Avsnitt D", 23, white, True)
    label(545, 751, str(year), 24, white, True, True)
    label(
        48, 724, f"Inkomstår {year}    |    Deklarationsår {year+1}    |    Klarmarkerat {marked}", 10, white
    )
    title="Underlag för manuell överföring till Skatteverket" if len(portfolio)>1 else (
        f"Endast {next(iter(portfolio))} · Del av årets underlag")
    label(33, 677, title, 14, navy, True)
    label(
        33,
        657,
        "K4Flow testversion. Detta är ingen officiell blankett eller bekräftelse på inlämning.",
        10,
        gray,
    )
    label(33, 638, "Belopp i SEK. Summa bygger på gruppraderna, avrundade till ören.", 10, gray)
    cols = (178, 281, 381, 469, 556)
    widths = (83, 96, 93, 82, 82)
    box(30, 589, 535, 31, blue)
    label(38, 601, "Tillgång", 9, white, True)
    for x, title in zip(cols, ["Antal", "Försäljningspris", "Omkostnad", "Vinst", "Förlust"]):
        label(x, 601, title, 9, white, True, True)
    y = 566
    for i, (coin, group, *values) in enumerate(rows):
        if not i % 2:
            box(30, y - 10, 535, 30, "#EEF4FB")
        label(38, y, coin, 10, navy, True)
        label(65, y, group, 8, gray)
        for j, (x, value, width) in enumerate(zip(cols, values, widths)):
            label(x, y, number(value, j == 0), 9, navy, False, True, width)
        entered=entry_quantity(values[0])
        if entered != values[0]:
            hint=("0 + Övriga upplysningar" if entered is None else
                  "Avrundas till 0, kontrollera" if not entered else "E-tjänst " + number(entered,True))
            label(178,y-7,hint,6.5,blue,False,True,97)
        y -= 31
    if not rows:
        label(38, y, "Inga bokförda avyttringar under året.", 11, gray)
        y -= 31
    box(30, y - 13, 535, 33, navy)
    label(38, y, "Summa", 10, white, True)
    for j in range(1, 5):
        label(cols[j], y, number(sum(r[j + 2] for r in rows)), 9, white, True, True, widths[j])

    label(33, 315, "Så läser du sammanställningen", 14, navy, True)
    lines = [
        "För över varje tillgång och grupp för sig. Kvitta inte förluster mot vinster här.",
        "Förluster visas med hela beloppet. Skatteverket gör eventuell reducering.",
        "Noll avser affärer utan vinst eller förlust. Bokförda avgiftsavyttringar ingår.",
        "Kontrollera belopp, avrundning och antal i e-tjänsten innan du lämnar in.",
    ]
    for i, line in enumerate(lines):
        label(33, 292 - i * 17, line, 10, gray)
    box(30, 121, 535, 90, "#FFF2D8" if warnings or ongoing or missing or other else "#E6F5EE")
    label(44, 188, "Kontroll före inlämning", 12, navy, True)
    label(
        44,
        166,
        f"Kontrollpunkter {warnings}   |   Ofullständiga importrader för året {missing}   |   Övriga år {other}",
    )
    label(
        44,
        146,
        (
            "Inkomståret pågår. Nya affärer kan ändra beloppen."
            if ongoing
            else "Klarmarkeringen är din egen. Hämta ett nytt underlag efter ändringar."
        ),
    )
    if older:
        coin,period,issue=older[0]
        more=f" (+{len(older)-1} till)" if len(older)>1 else ""
        label(44,128,f"Äldre underlag · {coin} {period} · {issue}{more}",9,navy,True,width=501)
    if warnings:
        label(33,98,"Öppna checklistan under Deklaration. Granska markerade områden innan du använder beloppen.",9,navy,True)
    label(33, 77, "Källa: bokförda händelser för " + " och ".join(portfolio) + " i din lokala journal.", 9, gray)
    label(555, 77, "Regelversion " + RULE, 9, gray, False, True, 205)
    label(33, 59, "Se skatteverket.se, Kryptovalutor och förenklad redovisning.", 9, gray)
    label(555, 59, "1 / 1", 9, gray, False, True)
    page.showPage()
    page.save()
    return buf.getvalue()
