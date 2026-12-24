"""Printable annual report (always a draft), built entirely in memory.

Text is drawn directly on the canvas and never parsed as markup, so journal notes
cannot trigger external requests. Rows taller than a page continue on the next one.
"""

from decimal import Decimal as D, localcontext
from functools import lru_cache
from io import BytesIO
import unicodedata

from reportlab.lib.pagesizes import A4, landscape
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFError, TTFont
from reportlab.pdfgen.canvas import Canvas

from . import tax
from .declarations import RULE
from .ledger import ASSETS, k4_groups, money

NAVY, BLUE, GRAY = "#13233D", "#1854A0", "#44546B"
LINE, HEAD, STRIPE, NOTICE, AMBER = "#C9D3E0", "#DFE9F5", "#F6F8FB", "#FFF6E3", "#8A5200"
REGULAR, BOLD = "Helvetica", "Helvetica-Bold"
MARGIN, TOP, BOTTOM = 36, 62, 48
PAD = 4
# Used only for characters outside the standard fonts. Vera ships with reportlab.
FALLBACKS = (
    ("K4FlowDejaVu", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    ("K4FlowVera", "Vera.ttf"),
)


def number(value):
    """Swedish notation with every stored decimal. Nothing is rounded here."""
    if not value:
        value = value.copy_abs()
    return format(value, ",f").replace(",", " ").replace(".", ",")


def text_of(value):
    if value is None or value == "":
        return "–"
    if isinstance(value, D):
        return number(value)
    text = unicodedata.normalize("NFC", str(value)).replace("\r\n", "\n").replace("\r", "\n")
    return "".join(c if c == "\n" or unicodedata.category(c) != "Cc" else " " for c in text)


@lru_cache(maxsize=1)
def fallback():
    for name, path in FALLBACKS:
        try:
            pdfmetrics.registerFont(TTFont(name, path))
            return name
        except (TTFError, OSError):
            continue
    return None


def fitted(text, font=REGULAR):
    """Pick a font for the text. Characters without a glyph stay visible as [U+XXXX]."""
    try:
        text.encode("cp1252")
        return text, font
    except UnicodeEncodeError:
        name = fallback()
    glyphs = pdfmetrics.getFont(name).face.charToGlyph if name else {}
    text = "".join(
        c if c == "\n" or (ord(c) < 0x10000 and ord(c) in glyphs) else f"[U+{ord(c):04X}]" for c in text
    )
    return text, name or font


@lru_cache(maxsize=8192)
def char_width(char, font, size):
    return pdfmetrics.stringWidth(char, font, size)


def measure(text, font, size):
    return sum(char_width(c, font, size) for c in text)


def wrap(text, font, size, width):
    """Break at spaces, and inside words such as transaction IDs that are too long."""
    lines = []
    for paragraph in text.split("\n"):
        line, used = "", 0
        for word in paragraph.split(" "):
            length = measure(word, font, size)
            space = char_width(" ", font, size) if line else 0
            if used + space + length <= width:
                line += (" " if line else "") + word
                used += space + length
                continue
            if line:
                lines.append(line)
            line, used = "", 0
            if length <= width:
                line, used = word, length
                continue
            for char in word:
                step = char_width(char, font, size)
                if line and used + step > width:
                    lines.append(line)
                    line, used = "", 0
                line += char
                used += step
        lines.append(line)
    return lines


def share(wanted, room):
    """Narrow columns keep their width and the wide ones divide what is left."""
    widths = dict.fromkeys(wanted, 0)
    left = dict(wanted)
    while left:
        limit = room / len(left)
        small = [key for key, width in left.items() if width <= limit]
        if not small:
            return widths | dict.fromkeys(left, limit)
        for key in small:
            widths[key] = left.pop(key)
            room -= widths[key]
    return widths


def column_widths(wanted, numeric, room):
    spare = room - sum(wanted)
    if spare >= 0:
        return [w + spare / len(wanted) for w in wanted]
    amounts = {i: w for i, w in enumerate(wanted) if numeric[i]}
    texts = {i: w for i, w in enumerate(wanted) if not numeric[i]}
    # Keep amounts on one line whenever the text columns still get a readable width.
    if texts and room - sum(amounts.values()) >= sum(min(w, 55) for w in texts.values()):
        widths = amounts | share(texts, room - sum(amounts.values()))
    else:
        widths = share(dict(enumerate(wanted)), room)
    return [widths[i] for i in range(len(wanted))]


class Pages(Canvas):
    """Delay page output until the total number of pages is known."""

    def __init__(self, *args, year, **kwargs):
        super().__init__(*args, **kwargs)
        self.year = year
        self.saved = []
        self.outline_rows = []

    def showPage(self):
        self.saved.append({k: v for k, v in self.__dict__.items() if k != "saved"})
        self.outline_rows = []
        self._startPage()

    def save(self):
        for index, state in enumerate(self.saved, 1):
            self.__dict__.update(state)
            for key, y, title in self.outline_rows:
                self.bookmarkHorizontal(key, 0, y)
                self.addOutlineEntry(title, key)
            self.furniture(index, len(self.saved))
            super().showPage()
        super().save()

    def furniture(self, index, total):
        width, height = self._pagesize
        self.setStrokeColor(LINE)
        self.setLineWidth(0.6)
        self.line(MARGIN, height - 44, width - MARGIN, height - 44)
        self.line(MARGIN, 36, width - MARGIN, 36)
        self.setFillColor(NAVY)
        self.setFont(BOLD, 9)
        self.drawString(MARGIN, height - 36, f"K4Flow  |  Årsrapport {self.year}")
        self.setFillColor(AMBER)
        self.drawRightString(width - MARGIN, height - 36, "UTKAST")
        self.setFillColor(GRAY)
        self.setFont(REGULAR, 8)
        self.drawString(MARGIN, 24, f"Regelversion {RULE}  |  Utkast, ingen bekräftelse på inlämning")
        self.drawRightString(width - MARGIN, 24, f"Sida {index} av {total}")


class Report:
    def __init__(self, year):
        self.buffer = BytesIO()
        self.page = Pages(self.buffer, pagesize=A4, lang="sv-SE", year=year)
        self.page.setTitle(f"K4Flow | Årsrapport {year} | Utkast")
        self.page.setAuthor("K4Flow")
        self.page.setSubject(f"Utkast, regelversion {RULE}")
        self.bookmarks = 0
        self.size(A4)

    def size(self, pagesize):
        self.page.setPageSize(pagesize)
        self.width, self.height = pagesize
        self.room = self.width - 2 * MARGIN
        self.y = self.height - TOP

    def new_page(self, pagesize=None):
        self.page.showPage()
        self.size(pagesize or (self.width, self.height))

    def need(self, height):
        if self.y - height < BOTTOM:
            self.new_page()

    def write(self, x, y, text, font, size, color, right=False):
        self.page.setFillColor(color)
        self.page.setFont(font, size)
        (self.page.drawRightString if right else self.page.drawString)(x, y, text)

    def paragraph(self, text, size=9, color=GRAY):
        for line in wrap(text, REGULAR, size, self.room):
            self.need(size + 4)
            self.write(MARGIN, self.y - size, line, REGULAR, size, color)
            self.y -= size + 4
        self.y -= 5

    def heading(self, title, follow=70, bookmark=True):
        """Keep the title together with the beginning of what it introduces."""
        title, font = fitted(text_of(title).replace("\n", " "), BOLD)
        lines = wrap(title, font, 13, self.room)
        self.need(len(lines) * 17 + 8 + follow)
        if bookmark:
            self.bookmarks += 1
            key = f"del{self.bookmarks}"
            self.page.outline_rows.append((key, self.y, title))
        for line in lines:
            self.write(MARGIN, self.y - 13, line, font, 13, NAVY)
            self.y -= 17
        self.y -= 6

    def table(self, headers, rows, title=None, size=8, total=False):
        """Draw every row. Headers, and the title if given, repeat on each new page."""
        rows = [tuple(row) for row in rows]
        if any(len(row) != len(headers) for row in rows):
            raise ValueError("Antalet värden på en rad stämmer inte med rubrikerna.")
        numeric = [
            any(isinstance(row[i], (int, D)) for row in rows)
            and all(isinstance(row[i], (int, D)) or row[i] in (None, "") for row in rows)
            for i in range(len(headers))
        ]
        last = len(rows) - 1 if total else None
        heads = [fitted(text_of(h), BOLD) for h in headers]
        cells = [
            [fitted(text_of(value), BOLD if n == last else REGULAR) for value in row]
            for n, row in enumerate(rows)
        ]
        wanted = [
            2 * PAD + 0.1 + max(
                measure(line, font, size)
                for text, font in (heads[i], *(row[i] for row in cells))
                for line in text.split("\n")
            )
            for i in range(len(headers))
        ]
        widths = column_widths(wanted, numeric, self.room)
        edges = [MARGIN + sum(widths[:i]) for i in range(len(widths))]
        leading = size + 2.5

        def broken(row):
            return [(wrap(text, font, size, w - 2 * PAD), font) for (text, font), w in zip(row, widths)]

        def draw(row, start, count, fill, color):
            height = count * leading + 2 * PAD
            if fill:
                self.page.setFillColor(fill)
                self.page.rect(MARGIN, self.y - height, self.room, height, fill=1, stroke=0)
            self.page.setStrokeColor(LINE)
            self.page.setLineWidth(0.4)
            self.page.line(MARGIN, self.y - height, MARGIN + self.room, self.y - height)
            for (lines, font), x, width, right in zip(row, edges, widths, numeric):
                y = self.y - PAD - size
                for line in lines[start:start + count]:
                    self.write(x + (width - PAD if right else PAD), y, line, font, size, color, right)
                    y -= leading
            self.y -= height

        head = broken(heads)
        head_lines = max(len(lines) for lines, _ in head)

        def top():
            draw(head, 0, head_lines, HEAD, NAVY)

        def continued():
            self.new_page()
            if title:
                self.heading(f"{title} (fortsättning)", 0, bookmark=False)
            top()

        first = broken(cells[0]) if cells else []
        first_lines = min(max((len(lines) for lines, _ in first), default=0), 6)
        self.need((head_lines + first_lines) * leading + 4 * PAD)
        top()
        for n, cell in enumerate(cells):
            row = broken(cell)
            count = max(len(lines) for lines, _ in row)
            fill = HEAD if n == last else STRIPE if n % 2 else None
            available = int((self.y - BOTTOM - 2 * PAD) // leading)
            full_page = int((self.height - TOP - BOTTOM - 60 - head_lines * leading) // leading)
            if count > available and (count <= full_page or available < 3):
                continued()
            start = 0
            while start < count:
                available = max(int((self.y - BOTTOM - 2 * PAD) // leading), 1)
                step = min(count - start, available)
                draw(row, start, step, fill, NAVY)
                start += step
                if start < count:
                    continued()
        self.y -= 16

    def tiles(self, items):
        gap = 10
        width = (self.room - gap * (len(items) - 1)) / len(items)
        self.need(62)
        for i, (label, value) in enumerate(items):
            x = MARGIN + i * (width + gap)
            self.page.setFillColor(STRIPE)
            self.page.setStrokeColor(LINE)
            self.page.setLineWidth(0.6)
            self.page.roundRect(x, self.y - 50, width, 50, 5, fill=1, stroke=1)
            self.write(x + 9, self.y - 17, label, REGULAR, 8, GRAY)
            value = number(value)
            size = min(14, 14 * (width - 18) / measure(value, BOLD, 14))
            self.write(x + 9, self.y - 38, value, BOLD, size, BLUE)
        self.y -= 66

    def finish(self):
        self.page.showPage()
        self.page.save()
        return self.buffer.getvalue()


def cover(report, year, marked):
    report.write(MARGIN, report.y - 26, f"Årsrapport {year}", BOLD, 26, NAVY)
    report.y -= 44
    report.write(
        MARGIN, report.y - 10, f"Kryptovalutor  |  Inkomstår {year}  |  Deklarationsår {year + 1}",
        REGULAR, 10, GRAY,
    )
    report.y -= 26
    status = f"Lokalt klarmarkerat {text_of(marked)}" if marked else "Inte klarmarkerat"
    status, font = fitted(f"UTKAST  |  {status}  |  Regelversion {RULE}", BOLD)
    lines = [(line, font, 10, AMBER) for line in wrap(status, font, 10, report.room - 24)]
    note = (
        "Preliminärt underlag från din lokala journal. Det är ingen officiell blankett och ingen bekräftelse "
        "på inlämning till Skatteverket. En klarmarkering är bara din egen anteckning i K4Flow."
    )
    lines += [(line, REGULAR, 9, NAVY) for line in wrap(note, REGULAR, 9, report.room - 24)]
    height = 14 * len(lines) + 14
    report.page.setFillColor(NOTICE)
    report.page.roundRect(MARGIN, report.y - height, report.room, height, 5, fill=1, stroke=0)
    y = report.y - 18
    for line, font, size, color in lines:
        report.write(MARGIN + 12, y, line, font, size, color)
        y -= 14
    report.y -= height + 18


def rounded(value):
    with localcontext() as ctx:
        ctx.prec = 120
        return money(D(value))


def summary(report, portfolio):
    estimates = tax.overview(portfolio)
    columns = list(portfolio)
    if len(columns) > 1:
        columns.append(tax.TOTAL)
    main = estimates[columns[-1]]
    report.heading("Årssammanfattning")
    report.tiles(
        [
            ("Vinster, SEK", money(main["gain"])),
            ("Förluster, SEK", money(main["loss"])),
            ("Resultat, SEK", money(main["result"])),
            ("Uppskattad skatt, SEK", money(main["tax"])),
        ]
    )

    def across(field):
        values = [data[field] for data in portfolio.values()]
        if len(values) > 1:
            with localcontext() as ctx:
                ctx.prec = 120
                values.append(sum(values))
        return map(rounded, values)

    rows = [("Försäljningspris", *across("price")), ("Omkostnadsbelopp", *across("basis"))]
    for label, key in (
        ("Vinster", "gain"),
        ("Förluster", "loss"),
        ("Resultat", "result"),
        (f"Avdragsgill förlust ({tax.DEDUCTIBLE:.0%})", "deductible"),
        ("Underlag för skatt", "base"),
        (f"Uppskattad skatt ({tax.RATE:.0%})", "tax"),
        ("Uppskattad skattereduktion", "reduction"),
        ("Resultat efter uppskattad skatt", "after"),
    ):
        rows.append((label, *(rounded(estimates[column][key]) for column in columns)))
    report.table(("Belopp i SEK", *columns), rows, "Årssammanfattning", 9)
    report.paragraph(
        "Belopp i sammanfattningen är avrundade till ören och förluster visas som positiva tal. "
        "Skatten är en uppskattning som förutsätter att du inte har andra kapitalinkomster eller avdrag. "
        f"Skattereduktionen räknas med {tax.RATE:.0%} upp till {number(tax.LIMIT)} kr och "
        f"{tax.EXCESS_RATE:.0%} på resten."
        + (" Kolumnen för båda tillgångarna räknas gemensamt och behöver inte vara summan av kolumnerna."
           if len(portfolio) > 1 else "")
    )


def balances(report, portfolio):
    fields = [
        ("Ingående saldo", "opening"),
        ("Köpt eller mottaget", "bought"),
        ("Sålt", "sold"),
        ("Avgifter i krypto", "fees"),
        ("Justerat", "adjusted"),
        ("Utgående saldo", "qty"),
    ]
    rows = [(label, *(data[key] for data in portfolio.values())) for label, key in fields]
    rows.append(("Kvarvarande omkostnad, SEK", *(rounded(d["cost"]) for d in portfolio.values())))
    rows.append(
        (
            "Genomsnittlig omkostnad per enhet, SEK",
            *(rounded(d["average"]) if d["qty"] else None for d in portfolio.values()),
        )
    )
    report.heading("Saldon")
    report.table(("Antal och omkostnad", *portfolio), rows, "Saldon", 9)


def groups(report, portfolio):
    title = "K4-grupper, avsnitt D"
    rows = [(coin, group, qty, *map(rounded, values)) for coin, data in portfolio.items()
            for group, qty, *values in k4_groups(data)]
    report.heading(title)
    if not rows:
        report.paragraph("Inga bokförda avyttringar under året.")
        return
    with localcontext() as ctx:
        ctx.prec = 120
        sums = [sum(row[i] for row in rows) for i in range(3, 7)]
    report.table(
        ("Tillgång", "Grupp", "Antal", "Försäljningspris", "Omkostnad", "Vinst", "Förlust"),
        [*rows, ("Summa", "", None, *sums)],
        title, 9, total=True,
    )
    report.paragraph(
        "Belopp i SEK, avrundade till ören per grupp. Antal visas utan avrundning. "
        "Kontrollera avrundningen i e-tjänsten innan du lämnar in."
    )


def document(year, portfolio, sections, marked=None):
    """Return the annual draft as PDF bytes. `marked` is only a local review date."""
    portfolio = {coin: portfolio[coin] for coin in ASSETS if coin in portfolio}
    if not portfolio:
        raise ValueError("Välj minst en tillgång.")
    report = Report(year)
    cover(report, year, marked)
    if len(portfolio)==1:
        report.paragraph(f"Endast {next(iter(portfolio))}. Uppskattningen gäller enbart den valda tillgången.")
    summary(report, portfolio)
    balances(report, portfolio)
    if sections:
        report.new_page(landscape(A4))
    groups(report, portfolio)
    for title, headers, rows in sections:
        report.heading(title)
        if rows:
            report.table(headers, rows, title)
        else:
            report.paragraph("Inga poster.")
    return report.finish()
