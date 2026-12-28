"""Synthetic documents only. Names, numbers and ids are invented."""
import json
from unittest import TestCase

from app.doc_analysis import analyze
from app.imports import digest

TXID = "0123456789abcdef" * 4
SIGNATURE = "5" + "abcdefgh" * 10 + "XYZ2345"
ORDER = "a1b2c3d4-1111-4222-8333-abcdef012345"
EMPTY = dict(provider="Okänd", role="Okänd", status="Okänd", stamp="", sek="", fee_sek="", fee_units="",
             asset="", units="", refs=[])

MOONPAY = f"""MoonPay
Order confirmation
You bought 0,00123456 BTC
Purchase date
June 7, 2024 12:01
Rate
1 BTC = 388 802,59 kr
Amount 480,00 kr
MoonPay fee 15,00 kr
Network fee 5,00 kr
Total paid 500,00 kr
Payment method Card payment
Status: Completed
Order ID: {ORDER}"""

RAMP = """Transaction completed
BOUGHT 0,00100000 BTC
for 510,00 kr
Total 510,00 kr
Fees & Promo illegible 10,00 kr
Rate 1BTC = 500 000,00 kr
You received
Amount 0,00100000 BTC
Service provider Ramp Swaps (Ireland) Ltd.
Completed 7 jun. 2024 12:01"""

OLD_RAMP = """Transaction completed
Bought 0,001235 BTC
for 500,00 kr
Completed 7 jun. 2024 12:00
Service provider Ramp Swaps (Ireland) Ltd.
Fees in total 20,00 kr
Price 1 BTC = 388 802,49 kr
Fees in total 20,00 kr"""

CARD = """MoonPay
-500,00 kr
7 juni 2024, 12:01
Status
Slutförd
Kort
Revolut-kort ••1234
Kortbetalning"""

TOPUP = """Revolut
Påfyllning
+500,00 kr
Från
Swedbank
7 juni 2024 11:55
Status Slutförd"""

BANK = """Swedbank
Kontohändelse
Kortköp MOONPAY
Belopp -500,00 kr
Bokföringsdag 2024-06-07
Saldo 12 345,67 kr"""

SAFELLO = """Safello
Orderbekräftelse
Köp 0,002 BTC
Datum 2024-06-07 12:01
Avgift 10,00 kr
Totalt 1 000,00 kr
Status: Genomförd
Ordernummer: TEST12345678"""

RECEIVED = f"""Exodus
Received
+1.2345 SOL
≈ 1 999,00 kr
Jun 7, 2024 12:03 PM
Transaction ID
{SIGNATURE}"""

SENT = f"""Exodus
Sent
-0.01 BTC
Network Fee
0.00002 BTC
Jun 7, 2024 12:03 PM
Status Completed
Transaction ID
{TXID}"""


class Base(TestCase):
    def check(self, text, **expected):
        result = analyze(text)
        self.assertEqual(json.loads(json.dumps(result)), result)
        self.assertEqual(set(result), set(EMPTY))
        self.assertEqual({k: result[k] for k in expected}, expected)
        return result


class Providers(Base):
    def whole(self, text, **expected):
        self.assertEqual(self.check(text), {**EMPTY, **expected})

    def test_moonpay_split_fee(self):
        self.whole(MOONPAY, provider="MoonPay", role="Köp", status="Slutförd", stamp="2024-06-07 12:01", sek="500",
                   fee_sek="20", asset="BTC", units="0.00123456", refs=[digest(ORDER)])

    def test_ramp(self):
        self.whole(RAMP, provider="Ramp", role="Köp", status="Slutförd", stamp="2024-06-07 12:01", sek="510",
                   fee_sek="10", asset="BTC", units="0.001")

    def test_older_ramp(self):
        self.whole(OLD_RAMP, provider="Ramp", role="Köp", status="Slutförd", stamp="2024-06-07 12:00", sek="500",
                   fee_sek="20", asset="BTC", units="0.001235")

    def test_revolut_card_payment(self):
        self.whole(CARD, provider="Revolut", role="Kortbetalning", status="Slutförd", stamp="2024-06-07 12:01", sek="500")

    def test_revolut_topup(self):
        self.whole(TOPUP, provider="Revolut", role="Påfyllning", status="Slutförd", stamp="2024-06-07 11:55", sek="500")

    def test_bank(self):
        self.whole(BANK, provider="Bank", role="Bank", sek="500")

    def test_safello(self):
        self.whole(SAFELLO, provider="Safello", role="Köp", status="Slutförd", stamp="2024-06-07 12:01", sek="1000",
                   fee_sek="10", asset="BTC", units="0.002", refs=[digest("test12345678")])

    def test_exodus(self):
        self.whole(RECEIVED, provider="Exodus", role="Mottaget", stamp="2024-06-07 12:03", asset="SOL",
                   units="1.2345", refs=[digest(SIGNATURE)])
        self.whole(SENT, provider="Exodus", role="Skickat", status="Slutförd", stamp="2024-06-07 12:03", asset="BTC",
                   units="0.01", fee_units="0.00002", refs=[digest(TXID)])

    def test_unknown(self):
        for text in (None, "", "  \n", "x" * 400001, "0,1 BTC " * 40000, "Kvitto\nKöp kaffe"):
            self.assertEqual(analyze(text), EMPTY)


class Roles(Base):
    def test_merchant_is_not_the_issuer(self):
        self.check(CARD.replace("Revolut-kort", "Visa"), provider="Okänd", role="Kortbetalning")
        self.check(CARD.replace("\nKortbetalning", ""), provider="Revolut", role="Kortbetalning")
        self.check(MOONPAY.replace("Card payment", "Revolut card"), provider="MoonPay", role="Köp")
        self.check(SAFELLO + "\nBetalat från\nSwedbank", provider="Safello", role="Köp")
        self.check(BANK.replace("MOONPAY", "REVOLUT TOP-UP"), provider="Bank", role="Bank")
        self.check(BANK.replace("Kortköp MOONPAY", "MoonPay"), provider="Bank", role="Bank")

    def test_two_issuers(self):
        self.check(SAFELLO + "\nMoonPay", provider="Okänd")

    def test_seller_sends_to_wallet(self):
        self.check(MOONPAY + "\n0,00123456 BTC sent to your wallet", role="Köp", units="0.00123456")
        self.check("MoonPay\nYou paid 500,00 kr\nYou received 0,00123456 BTC", role="Köp", sek="500")
        self.check("MoonPay\nYou received 0,00123456 BTC", role="Okänd")

    def test_sale_and_swap_are_unknown(self):
        self.check("MoonPay\nYou sold 2.5 SOL\nYou received 3 400,00 kr", provider="MoonPay", role="Okänd", asset="SOL")
        self.check("Exodus\nExchange\nSent 0.0123 BTC\nReceived 5.4321 SOL", role="Okänd", asset="", units="")

    def test_wallet_words(self):
        self.check("Exodus\nSend Receive\nReceived Bitcoin\n0.01 BTC", role="Mottaget")
        self.check("Exodus\nMottaget\n0,01 BTC", role="Mottaget", units="0.01")
        self.check("Exodus\nSkickat\n0,01 BTC", role="Skickat")
        self.check("Exodus\nSending Bitcoin\n-0.01 BTC\nPending", role="Skickat", status="Pågår")
        self.check("Exodus\nReceiving\n0.01 BTC\nPending", role="Mottaget", status="Pågår")
        self.check("Exodus\nReceived\n-0.01 BTC", role="Okänd")
        self.check("Exodus\nSent\n+0.01 BTC", role="Okänd")
        self.check("Exodus\n0.01 BTC", role="Okänd")

    def test_list_and_quote_describe_no_transaction(self):
        rows = "Exodus\nReceived 0.01 BTC Jun 7, 2024 12:03\nReceived 0.02 BTC Jun 8, 2024 12:03\n" + TXID
        self.assertEqual(self.check(rows), dict(EMPTY, provider="Exodus"))
        self.check(MOONPAY + "\nQuote refreshes in 5 s", role="Okänd", status="Okänd", sek="", refs=[])


class Status(Base):
    def test_declined(self):
        for line in ("Declined", "Status: Avvisad", "Payment failed", "Betalningen nekades", "Status\nAvbruten",
                     "Declined by issuer", "Avvisad: otillräckligt saldo", "Your payment was declined", "Misslyckades",
                     "Refunded"):
            with self.subTest(line):
                self.check(MOONPAY.replace("Status: Completed", line), role="Köp", status="Avvisad", sek="500")
                self.check(CARD.replace("Status\nSlutförd", line), role="Kortbetalning", status="Avvisad", sek="500")

    def test_pending(self):
        for line in ("Pending", "Status: Pågår", "In progress", "Betalningen behandlas", "Status\nVäntar", "Transaction processing"):
            with self.subTest(line):
                self.check(MOONPAY.replace("Status: Completed", line), role="Köp", status="Pågår", sek="500")
        self.check(RAMP.replace("Transaction completed", "In progress").replace("Completed 7", "Created 7"),
                   provider="Ramp", role="Köp", status="Pågår", sek="510", units="0.001")
        self.check(SENT.replace("Completed", "Pending"), role="Skickat", status="Pågår", units="0.01")

    def test_uncertain(self):
        plain = MOONPAY.replace("Status: Completed", "{}")
        for line in ("", "Completed transactions cannot be refunded", "Status: Not completed", "Completed\nFailed",
                     "Payments can be declined"):
            with self.subTest(line):
                self.check(plain.format(line), status="Okänd")
        self.check(plain.format("Status: Failed\nCompleted"), status="Avvisad")


class Times(Base):
    def stamp(self, line):
        return analyze(MOONPAY.replace("June 7, 2024 12:01", line))["stamp"]

    def test_time(self):
        for line, expected in {
            "2024-06-07T10:01:00Z": "2024-06-07 12:01", "2024-01-07 23:30 UTC": "2024-01-08 00:30",
            "7 juni 2024 kl. 12.01": "2024-06-07 12:01", "2024-06-07\nTid: 12:01": "2024-06-07 12:01",
            "2024-06-07 12:00": "2024-06-07 12:00", "2024-06-07": "", "06/07/2024 12:01": "",
            "2024-10-27 02:30": "", "2024-06-07 12:01 PST": "", "7 juni 12:01": "",
        }.items():
            with self.subTest(line):
                self.assertEqual(self.stamp(line), expected)

    def test_different_times(self):
        self.check(CARD + "\n8 juni 2024 13:00", stamp="")


class Amounts(Base):
    def test_other_currency(self):
        result = analyze(MOONPAY.replace(" kr", " EUR"))
        self.assertEqual(result, dict(analyze(MOONPAY), sek="", fee_sek="", currency="EUR",
                                     foreign="500", foreign_fee="20", purchase_day="2024-06-07"))

    def test_foreign_card_and_topup(self):
        text = "Revolut\nCard payment\n2024-06-07\nCompleted\nOriginal amount 20 USD\nCharged 210 SEK"
        self.assertEqual(analyze(text)["debit"], "210")
        self.assertNotIn("foreign", analyze(text.replace("Card payment", "Money added")))
        self.assertNotIn("debit", analyze(text.replace("Completed", "Pending")))
        self.assertNotIn("debit", analyze(text + "\nCharged 212 SEK"))

    def test_contradictions(self):
        self.check(MOONPAY.replace("Total paid 500,00", "Total paid 900,00"), sek="", fee_sek="", units="", asset="BTC")
        self.check(MOONPAY + "\nTotal 600,00 kr", sek="")
        self.check(MOONPAY + "\nNetwork fee 7,00 kr", fee_sek="")
        self.check(MOONPAY + "\nYou bought 0,00999999 BTC", units="")

    def test_repeated_text(self):
        for text in (MOONPAY, RAMP, OLD_RAMP, CARD, TOPUP, BANK, SAFELLO, RECEIVED, SENT):
            with self.subTest(text[:20]):
                self.assertEqual(analyze(text + "\n" + text), analyze(text))

    def test_unlabelled_price_without_total(self):
        self.check(MOONPAY.replace("Total paid 500,00 kr\n", ""), sek="", fee_sek="20")

    def test_zero_is_not_unknown(self):
        text = MOONPAY.replace("MoonPay fee 15,00 kr\nNetwork fee 5,00 kr", "Fee 0,00 kr").replace("Total paid 500", "Total paid 480")
        self.check(text, sek="480", fee_sek="0")

    def test_crypto_fee(self):
        self.check(MOONPAY.replace("Network fee 5,00 kr", "Network fee 0,00001 BTC"), fee_sek="15", fee_units="0.00001")
        self.check(MOONPAY.replace("Network fee 5,00 kr", "Network fee 0,00001 BTC (5,00 kr)"), fee_sek="", fee_units="0.00001")
        self.check(SENT.replace("0.00002 BTC", "0.00002 SOL"), fee_units="", units="0.01")
        self.check(SENT.replace("Network Fee", "Estimated fee"), fee_units="", units="0.01")
        self.check(SENT + "\nTotal 0.01002 BTC", fee_units="0.00002", units="0.01")
        self.check(SENT + "\nTotal 0.02 BTC", units="")

    def test_payment(self):
        self.check(CARD + "\nAvgift 5,00 kr\nTotalt 505,00 kr", sek="505", fee_sek="5")
        self.check(CARD + "\nAvgift 5,00 kr", sek="", fee_sek="5")
        self.check(CARD + "\n-600,00 kr", sek="")
        self.check(CARD.replace("-500,00 kr", "-€45.00"), sek="")
        self.check(CARD.replace("••1234", "1234 500,00 kr"), sek="500")

    def test_ocr(self):
        self.check(MOONPAY.replace("0,00123456 BTC", "O,OOl23456 BIC"), units="0.00123456")
        self.check(MOONPAY.replace("0,00123456 BTC", "1,234 SOL"), units="")


class References(Base):
    def refs(self, *lines):
        return analyze("\n".join(("Exodus", "Received", *lines)))["refs"]

    def test_same_id_from_any_provider(self):
        expected = [digest(ORDER)]
        for text in (MOONPAY, CARD + "\nTransaction ID\n" + ORDER.upper(), SAFELLO.replace("TEST12345678", ORDER)):
            self.assertEqual(analyze(text)["refs"], expected)

    def test_transaction_ids(self):
        for lines in ([TXID], [TXID.upper()], ["https://example.com/tx/" + TXID], ["Transaction ID", TXID[:40], TXID[40:]],
                      [TXID.replace("0", "O").replace("1", "l")], [TXID, TXID, "Status"]):
            with self.subTest(lines):
                self.assertEqual(self.refs(*lines), [digest(TXID)])
        for cut in (30, 44, 82, 86):
            self.assertEqual(self.refs("Transaction ID", SIGNATURE[:cut], SIGNATURE[cut:], "Status"), [digest(SIGNATURE)])

    def test_incomplete_ids(self):
        for lines in ([TXID[:-1]], [TXID[:8] + "..." + TXID[-8:]], ["Transaction ID", TXID[:20] + "…"],
                      ["Transaction ID: " + TXID[:12] + " …"], ["Transaction ID", TXID[:40], TXID[40:-1]],
                      ["Transaction ID", TXID[:40]+"…", TXID[40:]], ["Order ID " + ORDER[:-3]], ["Order ID", ORDER[:24]],
                      ["Order ID a1b2c3d4 e5f6a7b8"], ["Order ID 1234567"], ["Order ID •••• 12345678"]):
            with self.subTest(lines):
                self.assertEqual(self.refs(*lines), [])

    def test_wrapped_order(self):
        for cut in (24, 28):
            self.assertEqual(self.refs("Order ID", ORDER[:cut], ORDER[cut:]), [digest(ORDER)])

    def test_other_numbers(self):
        for line in ("Customer ID 1234567890", "Kort 1234567890123456", "OCR 1234567890", "Referens 1234567890",
                     "Order date 2024-06-07", "Block hash " + TXID, "Address bc1q" + "a1" * 19, "Order ID 2024-06-07"):
            with self.subTest(line):
                self.assertEqual(self.refs(line), [])

    def test_no_raw_text(self):
        self.assertNotIn(ORDER, json.dumps(analyze(MOONPAY)))
