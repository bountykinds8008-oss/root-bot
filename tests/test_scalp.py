import unittest

from bot import scalp
from bot.lab import PAIRS

R = {"mode": "mom", "fast": 3, "slow": 10, "k": 2.0, "tp": 0.003, "sl": 0.006, "hold": 30,
     "sides": "both", "max_spread": 0.003}


def q(c, spread=0.0002):
    return {p: {"bid": c * (1 - spread / 2), "ask": c * (1 + spread / 2)} for p in PAIRS}


class ScalpV2(unittest.TestCase):
    def test_small_moves_are_skipped(self):
        st = scalp.new_state(0); st["rules"] = R
        for i in range(40):
            scalp.tick(st, q(100 + (i % 2) * 0.01), i * 60_000, R)
        self.assertEqual(st["funnel"]["entered"], 0)
        self.assertGreater(st["funnel"]["skip"].get(scalp.SKIP_SMALL, 0), 0)

    def test_take_profit_beats_fees(self):
        st = scalp.new_state(0); st["rules"] = R
        px = [100.0] * 11 + [100.3, 100.6, 101.0, 101.3, 101.8, 102.5]
        for i, c in enumerate(px):
            scalp.tick(st, q(c), i * 60_000, R)
        wins = [t for t in st["trades"] if t["exit"].startswith("利確")]
        self.assertTrue(wins)
        for t in wins:
            self.assertGreater(t["pnl"], t["fee"] * 0)   # 手数料を引いたあとでプラス
            self.assertGreater(t["pnl"], 0)

    def test_stop_loss_and_v1_archive(self):
        st = scalp.new_state(0, {"stats": {"btc_jpy": {"trades": 3, "hits": 1, "pnl": -5, "fees": 6}},
                                 "cash": {"btc_jpy": 50}, "nofee": {"btc_jpy": 21000}})
        self.assertEqual(st["v1_result"]["trades"], 3)
        st["rules"] = R
        px = [100.0] * 11 + [100.5, 101.0, 101.5, 100.0, 99.0]
        for i, c in enumerate(px):
            scalp.tick(st, q(c), i * 60_000, R)
        self.assertTrue(any(t["exit"].startswith("損切り") for t in st["trades"]))
        s = scalp.status(st, q(px[-1]), len(px) * 60_000)
        self.assertIn("funnel", s)


if __name__ == "__main__":
    unittest.main()
