"""試運転ボット（bot/demo.py 練習モード）のテスト:  python -m unittest -v"""
import os
import random
import unittest

from bot import config as C
from bot import demo, engine, run
from bot.backtest import run as replay, summarize

T0 = 1767225600000


def choppy_down(n=6 * 60, base=10_000_000, seed=7):
    """ゆるやかに下げながら上下する相場（本番の20日高値は抜けない）。"""
    rnd, bars, p = random.Random(seed), [], base
    for i in range(n):
        o = p
        p = p * (1 - 0.0008 + 0.02 * (1 if (i // 9) % 2 else -1) / 9 + rnd.gauss(0, 0.004))
        h, l = max(o, p) * 1.002, min(o, p) * 0.998
        bars.append((o, h, l, p, 100.0, T0 + i * C.BAR_MS))
    return bars


class DemoTest(unittest.TestCase):
    def setUp(self):
        self.saved = {k: getattr(C, k) for k in demo.DEMO}
        self.saved_fn = (engine.signal, engine.risk_filter, run.step)
        self.saved_paths = (run.STATE, run.STATUS, run.PUBLIC)
        self.saved_env = {k: os.environ.get(k) for k in ("ROOT_BOT_NOTIFY", "LIVE_TRADING")}
        self.saved_pairs = C.PAIRS

    def tearDown(self):
        for k, v in self.saved.items():
            setattr(C, k, v)
        engine.signal, engine.risk_filter, run.step = self.saved_fn
        run.STATE, run.STATUS, run.PUBLIC = self.saved_paths
        for k, v in self.saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        C.PAIRS = self.saved_pairs

    def test_apply_is_paper_and_separate(self):
        os.environ["LIVE_TRADING"] = "yes"
        C.MODE = "live"
        demo.apply()
        self.assertEqual(C.MODE, "paper")
        self.assertNotIn("LIVE_TRADING", os.environ)
        self.assertEqual(os.environ["ROOT_BOT_NOTIFY"], "no")
        for p in (run.STATE, run.STATUS, run.PUBLIC):
            self.assertEqual(p.parent, demo.DATA)          # 本番の data/state.json 等には書かない
        self.assertNotIn("dashboard", str(run.PUBLIC))

    def test_practice_trades_every_bar(self):
        C.PAIRS = ["btc_jpy"]
        data = {"btc_jpy": choppy_down()}
        main = summarize(replay(data))
        demo.apply()
        C.PAIRS = ["btc_jpy"]
        from bot import backtest
        orig = backtest.step
        backtest.step = run.step                            # 過去データ再生も練習用の step を使う
        try:
            st = replay(data)
        finally:
            backtest.step = orig
        s = summarize(st)
        self.assertEqual(main["trades"], 0)                 # 本番の条件では売買なし
        n_bars = len(data["btc_jpy"]) - 122
        self.assertGreater(s["trades"], n_bars * 0.8)       # 練習モードはほぼ毎足で1往復
        self.assertTrue(any(t["reason"].startswith("練習買い") for t in st["trades"]))
        self.assertTrue(any(t["reason"].startswith("練習売り") for t in st["trades"]))
        self.assertTrue(st["bot_stats"]["btc_jpy"]["trades"] > 0)


if __name__ == "__main__":
    unittest.main()
