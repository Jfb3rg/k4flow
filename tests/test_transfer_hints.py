import unittest
from datetime import datetime

from app.reconcile import HINT_SKEW, HINT_WINDOW, TZ, transfer_hints

T0 = 1_700_000_000
DAY = 86400


def item(txid, kind, atoms, ts, fee=0, imported=None, **flags):
    row = dict(txid=txid, kind=kind, atoms=atoms, fee=fee, timestamp=ts,
               time=datetime.fromtimestamp(ts, TZ).strftime("%Y-%m-%d %H:%M"),
               event=None, ignored=0, stale=0, conflict=0, imported=imported)
    row.update(flags)
    return row


def out(txid, sent, ts, fee=1000, **kw):
    return item(txid, "out", -sent - fee, ts, fee=fee, **kw)


def paired(a, b):
    return a.get("other_time") == b["time"] and b.get("other_time") == a["time"]


class TransferHintTests(unittest.TestCase):
    def test_fee_adjusted_exact_pair(self):
        o, i = out("abc", 5_000_000, T0), item("fil-1", "in", 5_000_000, T0 + 3600)
        transfer_hints([o, i])
        self.assertTrue(paired(o, i))

    def test_amount_including_fee_is_not_a_match(self):
        o = out("abc", 5_000_000, T0, fee=1000)
        i = item("fil-1", "in", 5_001_000, T0 + 60)
        transfer_hints([o, i])
        self.assertNotIn("other_time", o)
        self.assertNotIn("other_time", i)

    def test_off_by_one_is_not_a_match(self):
        o, i = out("abc", 5_000_000, T0), item("fil-1", "in", 4_999_999, T0 + 60)
        transfer_hints([o, i])
        self.assertNotIn("other_time", i)

    def test_repeated_amount_far_apart_still_pairs(self):
        o1, i1 = out("a1", 2_000_000, T0), item("fil-1", "in", 2_000_000, T0 + 600)
        o2, i2 = out("a2", 2_000_000, T0 + 90 * DAY), item("fil-2", "in", 2_000_000, T0 + 90 * DAY + 600)
        transfer_hints([o1, i2, i1, o2])
        self.assertTrue(paired(o1, i1))
        self.assertTrue(paired(o2, i2))

    def test_two_receipts_in_window_is_ambiguous(self):
        o = out("abc", 2_000_000, T0)
        i1, i2 = item("fil-1", "in", 2_000_000, T0 + 60), item("fil-2", "in", 2_000_000, T0 + 7200)
        transfer_hints([o, i1, i2])
        for r in (o, i1, i2):
            self.assertNotIn("other_time", r)

    def test_two_sends_in_window_is_ambiguous(self):
        o1, o2 = out("a1", 2_000_000, T0), out("a2", 2_000_000, T0 + 1800)
        i = item("fil-1", "in", 2_000_000, T0 + 3600)
        transfer_hints([o1, o2, i])
        for r in (o1, o2, i):
            self.assertNotIn("other_time", r)

    def test_second_receipt_for_neighbour_send_blocks_both(self):
        # o1-i1 look unique from o1, but i1 also sees o2 within the window.
        o1, i1 = out("a1", 2_000_000, T0), item("fil-1", "in", 2_000_000, T0 + DAY - 60)
        o2 = out("a2", 2_000_000, T0 + DAY - 120)
        transfer_hints([o1, i1, o2])
        for r in (o1, i1, o2):
            self.assertNotIn("other_time", r)

    def test_booked_lookalike_still_blocks(self):
        o = out("abc", 2_000_000, T0)
        i1 = item("fil-1", "in", 2_000_000, T0 + 60)
        i2 = item("fil-2", "in", 2_000_000, T0 + 120, event=7)
        transfer_hints([o, i1, i2])
        self.assertNotIn("other_time", o)
        self.assertNotIn("other_time", i1)
        self.assertNotIn("other_time", i2)

    def test_stale_duplicate_does_not_block(self):
        o, i = out("abc", 2_000_000, T0), item("fil-1", "in", 2_000_000, T0 + 60)
        old = item("fil-0", "in", 2_000_000, T0 + 60, stale=1)
        transfer_hints([o, i, old])
        self.assertTrue(paired(o, i))
        self.assertNotIn("other_time", old)

    def test_small_clock_skew_is_tolerated(self):
        o, i = out("abc", 2_000_000, T0), item("fil-1", "in", 2_000_000, T0 - HINT_SKEW)
        transfer_hints([o, i])
        self.assertTrue(paired(o, i))

    def test_receipt_well_before_send_is_rejected(self):
        o, i = out("abc", 2_000_000, T0), item("fil-1", "in", 2_000_000, T0 - HINT_SKEW - 1)
        transfer_hints([o, i])
        self.assertNotIn("other_time", o)

    def test_window_edges(self):
        o, i = out("abc", 2_000_000, T0), item("fil-1", "in", 2_000_000, T0 + HINT_WINDOW)
        transfer_hints([o, i])
        self.assertTrue(paired(o, i))
        o, i = out("abc", 2_000_000, T0), item("fil-1", "in", 2_000_000, T0 + HINT_WINDOW + 1)
        transfer_hints([o, i])
        self.assertNotIn("other_time", o)

    def test_two_chain_ids_never_pair(self):
        o, i = out("abc", 2_000_000, T0), item("def", "in", 2_000_000, T0 + 60)
        transfer_hints([o, i])
        self.assertNotIn("other_time", o)

    def test_resolved_or_priced_items_get_no_hint(self):
        for flags in (dict(event=3), dict(ignored=1), dict(conflict=1),
                      dict(imported={"original": "500", "source": "Kraken"})):
            o, i = out("abc", 2_000_000, T0), item("fil-1", "in", 2_000_000, T0 + 60, **flags)
            transfer_hints([o, i])
            self.assertNotIn("other_time", o, flags)
            self.assertNotIn("other_time", i, flags)

    def test_unsafe_shapes_are_skipped(self):
        bad = [
            item("fil-1", "out", 2_000_000, T0, fee=0),  # positive atoms on a send
            item("fil-2", "out", -1000, T0, fee=1000),  # fee only, nothing sent
            item("fil-3", "out", -2_000_000, T0, fee=-5),  # negative fee
            item("fil-4", "in", 0, T0),
            item("fil-5", "transfer", -1000, T0, fee=1000),
        ]
        partner = item("abc", "in", 2_000_000, T0 + 60)
        transfer_hints(bad + [partner])
        for r in bad + [partner]:
            self.assertNotIn("other_time", r)

    def test_origin_from_exodus_note(self):
        i = item("fil-1", "in", 2_000_000, T0,
                 imported={"original": None, "source": "Exodus · Från Ledger"})
        transfer_hints([i])
        self.assertEqual(i["origin"], "Ledger")
        self.assertNotIn("other_time", i)

    def test_origin_not_set_on_resolved_item(self):
        i = item("fil-1", "in", 2_000_000, T0, event=4,
                 imported={"original": None, "source": "Exodus · Från Ledger"})
        transfer_hints([i])
        self.assertNotIn("origin", i)

    def test_order_independent(self):
        o, i = out("abc", 2_000_000, T0), item("fil-1", "in", 2_000_000, T0 + 60)
        transfer_hints([i, o])
        self.assertTrue(paired(o, i))


if __name__ == "__main__":
    unittest.main()
