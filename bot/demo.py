"""試運転ボット（練習モード：勝ち負けに関係なく売買する仮想売買）。本番用の root_bot とは別に動き、お互いに影響しない。

  python -m bot.demo

ねらい：本番の条件（20日高値の上抜け）は厳しく、相場によっては何週間も売買が起きない。
練習モードでは条件を見ずに、新しい4時間足が来るたびに
  「持っていなければ買う → 次の足で売る（途中で2×ATR下がったら損切り）」
をくり返す。買い→売り→損益→成績記録の流れを毎日たくさん見て覚えるためのもので、
利益を狙った設定ではない（手数料の分、続けるほど負けやすい）。

安全のための約束：
- 必ず仮想売買（paper）。config.MODE や環境変数 LIVE_TRADING に関係なく、本番の注文は出さない
- 状態は data/demo/ に別保存。本番ボットの data/state.json・画面用 status.json には触れない
- スマホ通知（ntfy）は送らない
"""
import os

from . import config as C
from . import engine, run

DEMO = {
    "MODE": "paper",          # 試運転は必ず仮想売買
    "DON_IN": 12,             # （画面用の目安。売買判断には使わない）
    "DON_OUT": 6,
    "STOP_ATR": 2.0,          # 持っている間に 買値−2×ATR まで下がったら損切り
    "TRAIL_ATR": 2.0,
    "MAKER_ENTRY": False,     # 指値で待たずに、すぐ成行で買う
    "COOLDOWN_BARS": -1,      # 売ったその回に、すぐ次を買ってよい
    "MONTHLY_MAX_LOSS": 0.99, # 月−20%の停止はしない（練習を止めない。仮想のお金なので）
}

BUY_LABEL = "練習買い（次の足まで持つ）"
SELL_LABEL = "練習売り（4時間たった）"

DATA = run.ROOT / "data" / "demo"


def practice_signal(bars, _orig=engine.signal):
    """条件を見ない：いつでも「買い」、持っていれば次の足で「売り」。"""
    s = _orig(bars)
    if s:
        s = {**s, "entry": True, "exit_trend": True}
    return s


def practice_step(state, broker, market, now_ms, _orig=engine.step):
    """本番と同じ engine.step を使い、取引の理由だけ練習用の言葉に置きかえる。"""
    n = len(state["trades"])
    summary = _orig(state, broker, market, now_ms)
    for t in state["trades"][n:]:
        if t["reason"].endswith("トレンド買い"):
            t["reason"] = t["reason"].replace("トレンド買い", BUY_LABEL)
        elif t["reason"].startswith("トレンド終了"):
            t["reason"] = t["reason"].replace("トレンド終了", SELL_LABEL)
    return summary


def apply():
    """設定と保存先を練習用に差し替える（このプロセスの中だけ）。"""
    for k, v in DEMO.items():
        setattr(C, k, v)
    engine.signal = practice_signal
    engine.risk_filter = lambda *a, **k: None  # 安全フィルターも使わない（必ず売買する）
    run.step = practice_step
    run.STATE = DATA / "state.json"
    run.STATUS = DATA / "status.json"
    run.PUBLIC = DATA / "status_public.json"   # 画面（Vercel）用の公開フォルダには書かない
    os.environ["ROOT_BOT_NOTIFY"] = "no"       # 通知は送らない
    os.environ.pop("LIVE_TRADING", None)        # 念のため本番の鍵を外す
    DATA.mkdir(parents=True, exist_ok=True)


def main():
    apply()
    run.main()


if __name__ == "__main__":
    main()
