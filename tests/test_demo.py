"""試運転ボット（bot/demo.py）のテスト:  python -m unittest -v"""
import os
import random
import unittest

from bot import config as C
from bot import demo, run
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
    KEYS = list(demo.DEMO) + []

    def setUp(self):
        self.saved = {k: getattr(C, k) for k in demo.DEMO}
        self.saved_paths = (run.STATE, run.STATUS, run.PUBLIC)
        self.saved_env = {k: os.environ.get(k) for k in ("ROOT_BOT_NOTIFY", "LIVE_TRADING")}
        self.saved_pairs = C.PAIRS

    def tearDown(self):
        for k, v in self.saved.items():
            setattr(C, k, v)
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

    def test_demo_trades_where_main_does_not(self):
        C.PAIRS = ["btc_jpy"]
        data = {"btc_jpy": choppy_down()}
        main = summarize(replay(data))
        demo.apply()
        C.PAIRS = ["btc_jpy"]
        st = replay(data)
        s = summarize(st)
        self.assertEqual(main["trades"], 0)
        self.assertGreater(s["trades"], 0)                  # ゆるめた条件では売買が起きる
        self.assertTrue(st.get("bot_stats", {}).get("btc_jpy"))  # キャラ成績も記録される


if __name__ == "__main__":
    unittest.main()
