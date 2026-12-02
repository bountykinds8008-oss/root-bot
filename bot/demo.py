"""試運転ボット（条件をゆるめた仮想売買）。本番用の root_bot とは別に動き、お互いに影響しない。

  python -m bot.demo

ねらい：本番の条件（20日高値の上抜け）は厳しく、相場によっては何週間も売買が起きない。
そこで条件をゆるめた「試運転」を並べて走らせ、買い→損切り/手じまい→成績記録の流れが
実際に動くことを確かめる。利益を出すための設定ではない（過去データでの検証もしていない）。

安全のための約束：
- 必ず仮想売買（paper）。config.MODE や環境変数 LIVE_TRADING に関係なく、本番の注文は出さない
- 状態は data/demo/ に別保存。本番ボットの data/state.json・画面用 status.json には触れない
- スマホ通知（ntfy）は送らない
"""
import os

from . import config as C
from . import run

# ---- ゆるめる設定（本番の値は config.py のまま）----
DEMO = {
    "MODE": "paper",          # 試運転は必ず仮想売買
    "DON_IN": 12,             # 本番120本（20日）→ 12本（2日）の高値を上抜けたら買い
    "DON_OUT": 6,             # 本番40本（約7日）→ 6本（1日）の安値を割ったら手じまい
    "STOP_ATR": 2.0,          # 本番4×ATR → 2×ATR で損切り（早めに結果が出る）
    "TRAIL_ATR": 2.0,         # 本番4×ATR → 2×ATR で追従損切り
    "MAKER_WAIT_BARS": 1,     # 指値で待つのは4時間足1本まで（その後は成行）
}

DATA = run.ROOT / "data" / "demo"


def apply():
    """設定と保存先を試運転用に差し替える（このプロセスの中だけ）。"""
    for k, v in DEMO.items():
        setattr(C, k, v)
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
