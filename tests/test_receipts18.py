"""Swedish and English receipts. All texts are invented."""
import subprocess
from unittest import TestCase
from unittest.mock import patch

from app import documents


def one(text):
    row, = documents.suggestions(text)
    return row


class Statements(TestCase):
    def test_swedish_rows(self):
        rows = documents.suggestions(
            "Revolut\nSymbol Typ Kvantitet Pris Värde Avgifter Datum\n"
            "BTC Köp 0,02 500 000,00 SEK 10 000,00 SEK 100,00 SEK 2 mars 2024 08:01:00\n"
            "SOL   Sälj   2,5   1\u00a0000,00 kr   2\u00a0500,00 kr   25,00 kr   3 okt. 2024 kl. 14.05\n"
            "BTC Skickat 0,01 500 000,00 SEK 5 000,00 SEK 3,40 SEK 2024-05-04 10:00\n"
            "BTC Insättning 0,03 500 000,00 SEK 15 000,00 SEK 0 SEK 5 maj 2024, 09:30\n")
        self.assertEqual(rows[0], dict(asset="BTC", kind="Köp", units="0.02", stamp="2024-03-02T08:01:00",
                                       value="10000", fee="100", currency="SEK"))
        self.assertEqual(rows[1], dict(asset="SOL", kind="Sälj", units="2.5", stamp="2024-10-03T14:05:00",
                                       value="2500", fee="25", currency="SEK"))
        self.assertEqual([(r["kind"], r["value"], r["fee"]) for r in rows[2:]],
                         [("Utgående", "", "3.4"), ("Inkommande", "", "")])

    def test_decomposed_letters(self):
        self.assertEqual(one("BTC Ko\u0308p 0,02 5 SEK 10 SEK 1 SEK 2 mars 2024")["kind"], "Köp")

    def test_transfer_without_direction_is_shown_but_not_guessed(self):
        row = one("BTC Överföring 0,02 500 000,00 SEK 10 000,00 SEK 1,00 SEK 2 mars 2024 08:01")
        self.assertEqual((row["kind"], row["units"], row["value"]), ("", "0.02", ""))
        self.assertEqual(one("BTC Överföring ut 0,02 2 mars 2024 08:01")["kind"], "Utgående")

    def test_suffix_euro_and_unfinished(self):
        row = one("BTC Köp 0,02 50 000,00 € 1 000,00 € 10,00 € 2 mars 2024 08:01")
        self.assertEqual((row["value"], row["fee"], row["currency"]), ("1000", "10", "EUR"))
        self.assertEqual(one("BTC Köp 0,02 5 SEK 10 SEK 1 SEK 2 mars 2024 08:01 Misslyckades")["kind"], "")

    def test_statement_without_rows(self):
        for text in ("Kontoutdrag för krypto\n0,5 BTC", "Antal Pris Värde Avgift\n0,5 BTC"):
            with self.assertRaises(ValueError):
                documents.suggestions(text)
        self.assertEqual(one("Köp 0,5 BTC\nVisas på ditt kontoutdrag som BUTIK")["kind"], "Köp")


class Dates(TestCase):
    def stamp(self, text):
        return one("Köp 0,1 BTC\n" + text)["stamp"]

    def test_formats(self):
        for text, expected in {
            "2 mars 2024": "2024-03-02T12:00:00",
            "Den 2 MARS 2024 kl. 08.01": "2024-03-02T08:01:00",
            "2:a maj 2024 08:01": "2024-05-02T08:01:00",
            "2 aug. 2024, 08:01:09": "2024-08-02T08:01:09",
            "2024-03-02 kl 08:01": "2024-03-02T08:01:00",
            "2024-03-02T08:01:00Z": "2024-03-02T09:01:00",
            "2024-07-02 08:01 UTC": "2024-07-02T10:01:00",
            "2024-07-02 08:01 +02:00": "2024-07-02T08:01:00",
            "2024-07-02 08:01 (GMT+1)": "2024-07-02T09:01:00",
            "Mar 2, 2024, 8:01:00 PM": "2024-03-02T20:01:00",
            "March 2, 2024": "2024-03-02T12:00:00",
            "13/03/2024 08:01": "2024-03-13T08:01:00",
            "13.03.2024": "2024-03-13T12:00:00",
            "Datum: 2024-03-02\nTid: 08:01": "2024-03-02T08:01:00",
            "2024-03-02\nOrder 2024-03-02 08:01": "2024-03-02T08:01:00",
            "Datum 2024-03-02 08:01\nUtskriven 2024-04-01 10:00": "2024-03-02T08:01:00",
            "Beställd 2024-03-01\nGenomförd 2024-03-02 08:01": "2024-03-02T08:01:00",
        }.items():
            with self.subTest(text):
                self.assertEqual(self.stamp(text), expected)

    def test_uncertain_is_empty(self):
        for text in ("02/03/2024", "02.03.2024", "31 februari 2024", "2024-03-02 25:01", "2024-03-02 08:01 PST",
                     "2024-10-27 02:30", "2024-03-01\n2024-03-02", "Utskriven 2024-04-01", "2 mars 24"):
            with self.subTest(text):
                self.assertEqual(self.stamp(text), "")

    def test_amount_is_not_a_clock(self):
        self.assertEqual(self.stamp("2024-03-02 10.50 SEK"), "2024-03-02T12:00:00")


class Receipts(TestCase):
    def test_swedish_purchase(self):
        row = one("Kvitto\nDu köpte 0,01 BTC\nDatum: 2 mars 2024 kl. 08:01\nKurs 1 BTC = 500 000 SEK\n"
                  "Belopp 5 000,00 kr\nHandelsavgift 75,00 kr\nNätverksavgift 25,50 kr\nTotalt inkl. avgifter 5 100,50 kr")
        self.assertEqual(row, dict(asset="BTC", kind="Köp", units="0.01", stamp="2024-03-02T08:01:00",
                                   value="5100.5", fee="100.5", currency="SEK"))

    def test_english_sale_uses_payout(self):
        row = one("You sold 2 SOL\nTotal 300.00 EUR\nTotal fees 4.50 EUR\nYou receive 295.50 EUR")
        self.assertEqual((row["kind"], row["value"], row["fee"], row["currency"]), ("Sälj", "295.5", "4.5", "EUR"))

    def test_transfers(self):
        for text, kind in {"Skickat 0,1 BTC": "Utgående", "Mottaget\n0,1 BTC": "Inkommande", "Uttag 0,1 BTC": "Utgående",
                           "You received 0.1 BTC": "Inkommande", "Transaktionstyp: Insättning\n0,1 BTC": "Inkommande",
                           "Egen flytt 0,1 BTC": "", "Typ: Växling\nKöp\n0,1 BTC": "", "Köp\nSkickat 0,1 BTC": "",
                           "Köp 0,1 BTC\nStatus: Väntar": "", "Saldo 0,1 BTC": ""}.items():
            with self.subTest(text):
                row = one(text + "\nTotalt 100 SEK\nAvgift 2 SEK")
                self.assertEqual((row["kind"], row["value"], row["fee"]), (kind, "", "2"))

    def test_uncertain_values(self):
        for text in ("Belopp 1000 SEK\nAvgift 10 SEK",                 # With or without the fee?
                     "Totalt 100 EUR\nTotalt 1150 SEK", "Totalt 1 234:50 kr", "Totalt 1.234 SEK",
                     "Totalt exkl. avgift 1000 SEK", "Totalt saldo 1000 SEK",
                     "Totalt\nAvgift\n1000 SEK\n10 SEK"):
            with self.subTest(text):
                self.assertEqual(one("Köp 0,1 BTC\n" + text)["value"], "")
        self.assertEqual(one("Sälj 0,1 BTC\nTotalt 1000 SEK\nAvgift 10 SEK")["value"], "")

    def test_fees(self):
        for text, fee in {"Avgift: 10 SEK": "10", "Avgift 1,5 % 15 SEK": "15", "Avgift 10 SEK\nAvgift 10 SEK": "10",
                          "Handelsavgift 5 SEK\nKortavgift 2 SEK\nSumma avgifter 7 SEK": "7",
                          "Avgift\n10 SEK": "10", "Avgift 0 SEK": "",
                          "Avgifter 10 SEK\nNätverksavgift 2 SEK": "", "Handelsavgift 5 SEK\nKortavgift 2 EUR": "",
                          "Uppskattad avgift 5 SEK": "", "En avgift på 5 SEK kan tillkomma": "",
                          "Avgift 5 EUR": ""}.items():
            with self.subTest(text):
                self.assertEqual(one("Köp 0,1 BTC\nTotalt 1000 SEK\n" + text)["fee"], fee)

    def test_quantity(self):
        for text, units in {"0,1 BTC\nAntal 0,10 BTC": "0.1", "0,1 BTC\nSaldo 5 BTC": "0.1", "0,1 BTC\n0,2 BTC": "",
                            "0,1 BTC\nNätverksavgift 0,0001 BTC": "", "Nätverksavgift 0,0001 BTC": "",
                            "1 234 SOL": "", "1,234 SOL": "", "0,125 SOL": "0.125", "0,5 Bitcoin": "0.5"}.items():
            with self.subTest(text):
                self.assertEqual(one("Köp\n" + text)["units"], units)


class Providers(TestCase):
    def test_issuer(self):
        for text, name in {
            "Revolut\nBTC": "Revolut", "Crypto Account Statement      Revolut Digital Assets Europe Ltd": "Revolut",
            "MoonPay\nBetalmetod: Revolut": "MoonPay", "Kvitto från MoonPay": "MoonPay",
            "Frågor? support@moonpay.com": "MoonPay", "Ramp Network": "Ramp", "Ramp Swaps Ltd, London": "Ramp",
            "https://ramp.network": "Ramp", "Exodus\nSkickat 0,1 BTC": "Exodus", "Exodus Movement, Inc.": "Exodus",
        }.items():
            with self.subTest(text):
                self.assertEqual(documents.provider(text), name)

    def test_mentions_are_not_issuers(self):
        for text in ("", "Program för on-ramp", "Ramp up your savings", "Betalt med Revolut", "Payment method\nRevolut",
                     "Payment method      Revolut", "Till min Exodus wallet", "Exodus wallet address: abc",
                     "Exodus\nMoonPay", "revolut.com.example.org", "Powered by MoonPay"):
            with self.subTest(text):
                self.assertEqual(documents.provider(text), "Kvitto")


class Approval(TestCase):
    def form(self, **changes):
        row = one("Köp 0,1 BTC\n2 mars 2024 08:01\nTotalt 1 000 SEK\nAvgift 10 SEK")
        return {"reviewed": "yes", "count": "1", "provider": "MoonPay", **{k + "_0": v for k, v in row.items()}, **changes}

    def test_providers(self):
        for name in ("Revolut", "MoonPay", "Ramp", "Exodus", "Kvitto"):
            record, = documents.confirmed(self.form(provider=name))
            self.assertEqual((record["source"], record["review"], record["original"], record["fiat_charge"]),
                             (name, True, "1000", "10"))

    def test_manual_approval_is_required(self):
        for changes in (dict(reviewed=""), dict(provider="Okänd"), dict(kind_0=""), dict(value_0=""), dict(stamp_0="")):
            with self.subTest(changes), self.assertRaises(ValueError):
                documents.confirmed(self.form(**changes))
        form = self.form()
        del form["provider"]
        with self.assertRaises(ValueError):
            documents.confirmed(form)

    def test_ocr_languages(self):
        def run(cmd, stdout, **_):
            self.assertEqual(cmd[cmd.index("-l") + 1], "eng+swe")
            stdout.write("Köp 0,1 BTC".encode())
        with patch.object(subprocess, "run", side_effect=run) as mocked:
            self.assertEqual(documents.extract(b"\x89PNG\r\n\x1a\n"), "Köp 0,1 BTC")
        mocked.assert_called_once()
