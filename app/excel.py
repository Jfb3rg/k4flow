import os
import threading
from io import BytesIO
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from . import charges, tax, declarations
from .ledger import ASSETS, money, report, k4_groups, k4_view, line_result

LOCK = threading.Lock()


def workbook(db, selected_year=None, *, portfolio=None, sections=()):
    wb = Workbook()
    summary = wb.active
    summary.title = "K4-utkast"
    summary.append(
        [
            "Inkomstår",
            "Valuta",
            "Pris SEK",
            "Omkostnad SEK",
            "Vinst",
            "Förlust",
            "Netto",
            "Saldo",
            "Kvar SEK",
            "Kontroll",
        ]
    )
    disposals = wb.create_sheet("Avyttringar")
    disposals.append(
        [
            "Inkomstår",
            "Valuta",
            "Tid Stockholm",
            "ID",
            "Typ",
            "Antal",
            "Pris SEK",
            "Omkostnad SEK",
            "Resultat SEK",
            "Kontroll",
        ]
    )
    groups = wb.create_sheet("K4 per grupp")
    groups.append(
        [
            "Inkomstår",
            "Valuta",
            "Grupp",
            "Antal",
            "Pris SEK",
            "Omkostnad SEK",
            "Vinst",
            "Förlust",
        ]
    )
    if selected_year:
        annual = wb.create_sheet("Årsöversikt", 0)
        wb.active = annual
        annual.append(["Inkomstår", "Tillgång", "Ingående saldo", "Köpt eller mottaget", "Sålt",
                       "Avgifter i krypto", "Utgående saldo", "Omkostnad kvar SEK",
                       "Realiserat SEK", "Status", "Regelversion"])
    fee_sheet = wb.create_sheet("Avgifter")
    fee_sheet.append(["Inkomstår", "Datum", "Tillgång", "Typ", "Belopp", "Valuta", "Resultat i SEK", "Förklaring"])
    notes = {r["event"]: tuple(r)[1:] for r in db.execute("SELECT event,wallet,tag,note FROM event_notes")}
    moves = []
    portfolios = {}
    for asset in (portfolio if portfolio is not None else ASSETS):
        sheet = wb.create_sheet(asset)
        sheet.append(
            [
                "Tid Stockholm",
                "Typ",
                "Antal",
                "Avgift",
                "Avgift SEK",
                "Original",
                "Valuta",
                "SEK",
                "Källa",
                "Saldo",
                "Omkostnad kvar",
                "Resultat",
                "Kurs",
                "Kursdatum",
                "ID", "Plånbok", "Märkning", "Anteckning",
            ]
        )
        rows = [] if portfolio is not None else db.execute(
            "SELECT * FROM events WHERE asset=? AND cancelled=0 ORDER BY instant,id",
            (asset,),
        ).fetchall()
        years = [selected_year] if selected_year else sorted({int(r["stamp"][:4]) for r in rows})
        for year in years:
            d = portfolio[asset] if portfolio is not None else report(rows, year)
            d = k4_view(d)
            for fee in charges.annual(db, {asset: d})["lines"]:
                fee_sheet.append([year, fee["date"], asset, fee["label"], fee["amount"], fee["currency"],
                                  money(fee["result"]) if "result" in fee else None, fee["effect"]])
            portfolios.setdefault(year, {})[asset] = dict(gain=d["gain"], loss=d["loss"])
            if selected_year:
                annual.append([year, asset, d["opening"], d["bought"], d["sold"],
                               d["fees"], d["qty"], money(d["cost"]),
                               money(d["result"]), "Preliminärt utkast",declarations.RULE])
            n = summary.max_row + 1
            summary.append(
                [
                    year,
                    asset,
                    *[
                        money(d[k])
                        for k in ("price", "basis", "gain", "loss", "result")
                    ],
                    d["qty"],
                    money(d["cost"]),
                    f"=ROUND(C{n}-D{n}-G{n},2)",
                ]
            )
            for group in k4_groups(d):
                groups.append([year, asset, *group])
            for r in reversed(d["entries"]):
                if r["kind"] == "Egen flytt":
                    moves.append([r["stamp"], r["id"], asset, r["source"].split(" · uppskattning")[0],
                                  notes.get(r["id"], ("", "", ""))[2], r["fee"], float(r["fee_value"]),
                                  "Uppskattat" if "uppskattning" in r["source"] else "Angivet"])
                for part in r["parts"]:
                    z = disposals.max_row + 1
                    disposals.append(
                        [
                            year,
                            asset,
                            r["stamp"],
                            r["id"],
                            part["label"],
                            part["units"],
                            money(part["price"]),
                            money(part["basis"]),
                            line_result(part),
                            f"=ROUND(G{z}-H{z},2)-I{z}",
                        ]
                    )
                sheet.append(
                    [
                        r["stamp"],
                        r["kind"],
                        r["units"],
                        r["fee"],
                        float(r["fee_value"]),
                        float(r["original"]),
                        r["currency"],
                        float(r["sek"]),
                        r["source"],
                        r["balance"],
                        money(r["remaining"]),
                        money(r["change"]) if r["change"] is not None else None,
                        r["rate"],
                        r["observed"],
                        r["id"], *notes.get(r["id"], ("", "", "")),
                    ]
                )
    estimates = wb.create_sheet("Skatteöversikt")
    individual = wb.create_sheet("Skatt per valuta")
    for ws in (estimates, individual):
        ws.append(["Inkomstår", "Tillgång", "Vinster", "Förluster", "Resultat före skatt",
                   "Avdrag för förlust (70 %)", "Skatteunderlag", "Beräknad skatt (30 %)",
                   "Möjlig skattereduktion", "Resultat efter skatt", "Antaganden"])
    for year, amounts in sorted(portfolios.items()):
        for coin, t in tax.overview(amounts).items():
            if portfolio is not None and len(portfolio)==1:
                if coin not in portfolio:
                    continue
                ws=estimates
            else:
                ws = estimates if coin == tax.TOTAL else individual
            ws.append([year, coin, t["gain"], -t["loss"], t["result"], -t["deductible"],
                       t["base"], t["tax"], t["reduction"], t["after"],
                       "Uppskattning i SEK utan andra kapitalposter. Tillräcklig skatt antas. "
                       "Underskott ger 30 % upp till 100 000 kr och 21 % över. "
                       + ("Gäller bara vald tillgång." if len(amounts)==1 else "Se Skatteöversikt för totalen.")])
    if portfolio is not None and len(portfolio)==1:
        wb.remove(individual)
    for title, headers, entries in sections:
        if title=="Avgifter":
            continue
        ws=wb.create_sheet(title)
        ws.append(headers)
        for entry in entries:
            ws.append(entry)
    if moves:
        transfers = wb.create_sheet("Egna flyttar")
        transfers.append(["Tid Stockholm", "Journalpost", "Tillgång", "Från → till / källa",
                          "Flyttat belopp och anteckning", "Avgift i krypto", "Avgiftsvärde SEK", "Värdering"])
        for move in sorted(moves):
            transfers.append(move)
    for ws in wb:
        ws.sheet_properties.pageSetUpPr.fitToPage=True
        ws.page_setup.orientation="landscape"
        ws.page_setup.fitToWidth=1
        ws.page_setup.fitToHeight=0
        ws.print_title_rows="1:1"
        ws.oddFooter.center.text="K4Flow · &A · Sida &P av &N"
        for row in ws:
            for cell in row:
                if cell.data_type == "f" and not (
                    ws in (summary, disposals) and cell.column == 10
                ):
                    cell.data_type = "s"
        ws.freeze_panes = "A2"
        ws.auto_filter.ref = ws.dimensions
        for c in ws[1]:
            c.font = Font(color="FFFFFF", bold=True)
            c.fill = PatternFill("solid", fgColor="172B48")
            ws.column_dimensions[get_column_letter(c.column)].width = 22
    for ws in (estimates, individual):
        for col in ("F", "H", "I", "J"):
            ws.column_dimensions[col].width = 29
        ws.column_dimensions["K"].width = 55
        for row in ws.iter_rows(min_row=2):
            row[-1].alignment = Alignment(wrap_text=True, vertical="top")
            ws.row_dimensions[row[0].row].height = 65
            for cell in row[2:10]:
                cell.number_format = '#,##0.00'
    for title,col in (("Årskontroller","D"),("Kurser","H"),("Saldoavstämning","F"),("Öppna frågor till och med året","E"),("Avgifter","H")):
        if title in wb:
            ws=wb[title]
            ws.column_dimensions[col].width=70
            for cell in ws[col][1:]:
                cell.alignment=Alignment(wrap_text=True,vertical="top")
                ws.row_dimensions[cell.row].height=min(390,20*(1+len(str(cell.value))//53))
    if moves:
        for column in ("D","E"):
            transfers.column_dimensions[column].width = 55
            for cell in transfers[column][1:]:
                cell.alignment = Alignment(wrap_text=True, vertical="top")
                transfers.row_dimensions[cell.row].height = 80
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def refresh(db, path):
    with LOCK:
        target = Path(path).with_name("K4Flow-utkast.xlsx")
        tmp = target.with_suffix(".tmp")
        try:
            db.execute("BEGIN")
            contents = workbook(db)
            db.commit()
            tmp.write_bytes(contents)
            os.replace(tmp, target)
        except Exception:
            db.rollback()
            return False
    return True
