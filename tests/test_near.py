"""買いライン接近の通知：近づいたら1回だけ、離れたらまた知らせられる"""
import unittest

from bot import notify


class NearAlertTest(unittest.TestCase):
    def st(self, gap, **kw):
        return {"mode": "paper", "positions": {}, "orders": {},
                "scan": {"sol_jpy": {"gap": gap, "break_level": 12000.0, "close": 12000.0 / (1 + gap)}}, **kw}

    def test_once_then_reset(self):
        out = []
        s = self.st(0.015)
        self.assertEqual(notify.near_alerts(s, lambda *a, **k: out.append(a[0])), ["sol_jpy"])
        self.assertEqual(notify.near_alerts(s, lambda *a, **k: out.append(a[0])), [])     # 2回目は鳴らさない
        s["scan"]["sol_jpy"]["gap"] = 0.05                                                    # 離れたら解除
        notify.near_alerts(s, lambda *a, **k: None)
        s["scan"]["sol_jpy"]["gap"] = 0.01
        self.assertEqual(notify.near_alerts(s, lambda *a, **k: out.append(a[0])), ["sol_jpy"])
        self.assertEqual(len(out), 2)

    def test_skip_far_and_held(self):
        self.assertEqual(notify.near_alerts(self.st(0.03), lambda *a, **k: None), [])
        self.assertEqual(notify.near_alerts(self.st(0.01, positions={"sol_jpy": {}}), lambda *a, **k: None), [])


if __name__ == "__main__":
    unittest.main()
