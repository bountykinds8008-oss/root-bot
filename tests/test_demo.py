"""作戦ラボ（bot/lab.py）と練習モード（bot/demo.py）のテスト:  python -m unittest -v"""
import json
import math
import random
import statistics
import tempfile
import unittest
from pathlib import Path

from bot import demo, lab

T0 = lab.START - 200 * lab.BAR_MS


def walk(base, n, seed, drift=0.0):
    rnd, p, out = random.Random(seed), base, []
    for i in range(n):
        o = p
        c = p * math.exp(rnd.gauss(drift, 0.012))
        h, l = max(o, c) * math.exp(abs(rnd.gauss(0, .004))), min(o, c) * math.exp(-abs(rnd.gauss(0, .004)))
        out.append((o, h, l, c, 100.0, T0 + i * lab.BAR_MS))
        p = c
    return out


class LabTest(unittest.TestCase):
    def test_no_free_lunch_on_random_walk(self):
        # 値動きがでたらめなら、作戦の成績の真ん中はプラスにならない（未来を見ていない確認）
        data = {p: walk(b, 6 * 365 * 5, s) for s, (p, b) in enumerate(zip(lab.PAIRS, [1e7, 100, 2e4, 4e5, 9e4]))}
        rows, _ = lab.evaluate(data, {}, lab.grid()[::3])
        self.assertTrue(rows)
        self.assertLess(statistics.median(r["train"]["total"] for r in rows), 0.05)

    def test_sleeve_decides_on_close_trades_next_open(self):
        bars = walk(100, 400, 3, drift=0.003)
        F = lab.Feat(bars, lab.make_ctx({"btc_jpy": bars}, {}), "btc_jpy")
        sl = lab.Sleeve({"fam": "mom", "n": 6, "th": 0.0, "k": 2.5, "flt": "none"}, "btc_jpy", 1.0)
        for i in range(len(bars)):
            sl.on_bar(F, i)
        buys = [t for t in sl.trades if t["side"] == "buy"]
        self.assertTrue(buys)
        idx = {b[5]: i for i, b in enumerate(bars)}
        for t in buys:          # 買値＝その足の始値（＋すべり）＝サインの次の足
            self.assertAlmostEqual(t["price"], bars[idx[t["ts"]]][0] * (1 + lab.SLIP))


class DemoTest(unittest.TestCase):
    def setUp(self):
        self.saved = demo.LAB
        self.tmp = tempfile.TemporaryDirectory()
        demo.LAB = Path(self.tmp.name) / "lab.json"

    def tearDown(self):
        demo.LAB = self.saved
        self.tmp.cleanup()

    def market(self, n):
        out = {}
        for s, (p, b) in enumerate(zip(lab.PAIRS, [1e7, 100, 2e4, 4e5, 9e4])):
            bars = walk(b, 600, s + 10)[:n]
            out[p] = {"bars": bars, "bid": bars[-1][3] * 0.9995, "ask": bars[-1][3] * 1.0005}
        return out

    def test_paths_are_separate(self):
        for p in (demo.STATE, demo.STATUS):
            self.assertEqual(p.parent.name, "demo")
        self.assertNotIn("dashboard", str(demo.STATUS))

    def test_runs_trades_and_swaps(self):
        st, now = None, T0 + 600 * lab.BAR_MS
        for n in range(300, 600, 7):        # 7本ずつ飛ばしながら実行（遅れの後追い）
            st, eq = demo.step(st, self.market(n), {}, now + n)
        self.assertGreater(sum(1 for t in st["trades"] if t["side"] == "sell"), 5)
        self.assertEqual(st["champions"], demo.FALLBACK)
        before = eq
        # 作戦が入れ替わると、全部売って資金を等分しなおす（資産はほぼ変わらない）
        demo.LAB.write_text(json.dumps({"champions": [
            {"s": {"fam": "rsi", "lo": 30, "hi": 60, "k": 3, "flt": "none"}},
            {"s": {"fam": "brk", "n": 24, "m": 12, "k": None, "flt": "none"}}]}))
        st, eq = demo.step(st, self.market(599), {}, now + 1000)
        self.assertEqual(len(st["champions"]), 2)
        self.assertEqual(len(st["sleeves"]), 2 * len(lab.PAIRS))
        self.assertAlmostEqual(eq, before, delta=before * 0.02)
        s = demo.status(st, self.market(599), eq, now)
        self.assertEqual(s["mode"], "paper")
        self.assertEqual(len(s["league"]), 2)


if __name__ == "__main__":
    unittest.main()


class ScalpTest(unittest.TestCase):
    def test_trades_every_minute_both_ways(self):
        from bot import scalp
        st, rnd, px = scalp.new_state(0), random.Random(1), {p: 100.0 for p in lab.PAIRS}
        for m in range(60):
            for p in px:
                px[p] *= math.exp(rnd.gauss(0, 0.002))
            q = {p: {"bid": v * 0.9995, "ask": v * 1.0005} for p, v in px.items()}
            scalp.tick(st, q, m * 60_000)
        s = scalp.status(st, q, 60 * 60_000)
        self.assertEqual(s["total"]["trades"], 59 * len(lab.PAIRS))     # 毎分・全銘柄で決済
        self.assertTrue(any(v["short"] for v in st["stats"].values()))  # 下にも張る
        self.assertTrue(any(v["long"] for v in st["stats"].values()))
        self.assertLess(s["equity"], s["total_start_equity"])           # 手数料ぶん減る
        self.assertEqual(s["mode"], "paper")
