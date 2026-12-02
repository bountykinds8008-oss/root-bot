"""試運転ボット（練習モード）：作戦ラボが選んだ作戦（チャンピオン）で仮想売買する。本番の root_bot とは別に動く。

  python -m bot.demo

- data/lab.json のチャンピオン（最大3つ）× 5銘柄に、資金を等分して並べて動かす（作戦どうしの勝負）
- 判断は bot/lab.py の Sleeve.on_bar（過去検証と同じ関数）。足の確定で判断し、すぐ今の値段で売買
- 実行が遅れて足を飛ばしたら、飛ばした足を古い順に処理（その間の売買は当時の始値で記録）
- チャンピオンが入れ替わったら、持ち高を今の値段で全部売り、資金を新しい作戦に等分しなおす
- lab.json がまだ無いときは、よく動く作戦（移動平均の交差 6×24）で動かす

安全のための約束：
- 必ず仮想売買。取引所に注文は出さない（APIキーも使わない）
- 状態は data/demo/ に別保存。本番ボットの data/state.json・画面用 status.json・通知には触れない
- 利益を狙うが保証はない。マイナスになっても止めない（練習なので）
"""
import json
import sys
import time
from datetime import datetime
from pathlib import Path

from . import bitbank
from . import lab
from .lab import JST, PAIRS, Feat, Sleeve, make_ctx

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data" / "demo"
STATE = DATA / "state.json"
STATUS = DATA / "status.json"
LAB = ROOT / "data" / "lab.json"
START_JPY = 100_000
VERSION = "lab1"
FALLBACK = [{"fam": "ema", "f": 6, "s": 24, "k": 3, "flt": "none"}]


def champions():
    try:
        ch = json.loads(LAB.read_text()).get("champions") or []
        if ch:
            return [c["s"] for c in ch]
    except Exception:
        pass
    return FALLBACK


def key(s, pair):
    return f"{lab.sid(s)}|{pair}"


def new_state(equity, champs, now):
    st = {"version": VERSION, "mode": "paper", "total_start_equity": START_JPY, "champions": champs,
          "sleeves": {}, "last_ts": {}, "trades": [], "equity_history": [], "monthly": {},
          "runs": [], "bot_stats": {}, "month": None, "month_start_equity": None, "started_at": now,
          "log": []}
    share = equity / (len(champs) * len(PAIRS))
    for s in champs:
        for p in PAIRS:
            st["sleeves"][key(s, p)] = {"cash": share, "pos": None, "pend": None}
    return st


def record(st, pair, s, t, now):
    t = {**t, "pair": pair, "strategy": lab.label(s), "strategy_id": lab.sid(s),
         "fee": round(t["fee"], 2), "pnl": None if t["pnl"] is None else round(t["pnl"], 2)}
    t["ts"] = int(t["ts"] if t["ts"] else now)
    st["trades"].append(t)
    if t["side"] == "sell":
        b = st["bot_stats"].setdefault(pair, {"trades": 0, "wins": 0, "streak": 0, "best_streak": 0, "pnl": 0.0})
        b["trades"] += 1
        b["pnl"] = round(b["pnl"] + t["pnl"], 2)
        if t["pnl"] > 0:
            b["wins"] += 1; b["streak"] += 1; b["best_streak"] = max(b["best_streak"], b["streak"])
        else:
            b["streak"] = 0


def _find(champs, sid_):
    return next(x for x in champs if lab.sid(x) == sid_)


def step(st, market, fng, now):
    """market[pair] = {"bars": 確定足, "bid", "ask"}。更新した状態と資産を返す。"""
    champs = champions()
    ids = [lab.sid(s) for s in champs]
    if st is None or st.get("version") != VERSION:
        st = new_state(START_JPY, champs, now)
    elif [lab.sid(s) for s in st["champions"]] != ids:
        # 作戦の入れ替え：全部売って等分しなおす
        eq = 0.0
        for k, d in st["sleeves"].items():
            sid_, pair = k.split("|")
            s = _find(st["champions"], sid_)
            sl = Sleeve(s, pair, 0, d)
            if sl.pos and pair in market:
                sl._sell(market[pair]["bid"], now, "作戦入れ替え")
                for t in sl.trades:
                    record(st, pair, s, t, now)
            eq += sl.value(market[pair]["bid"] if pair in market else (sl.pos["entry"] if sl.pos else 0))
        old = st
        st = new_state(eq, champs, now)
        for k in ("trades", "equity_history", "monthly", "runs", "bot_stats", "started_at", "log",
                  "month", "month_start_equity"):
            st[k] = old[k]
        st["log"].append([now, "作戦を入れ替え：" + " / ".join(lab.label(s) for s in champs)])

    ctx = make_ctx({p: m["bars"] for p, m in market.items()}, fng)
    for pair, m in market.items():
        F = Feat(m["bars"], ctx, pair)
        if not F.t:
            continue
        last = st["last_ts"].get(pair)
        todo = [len(F.t) - 1] if last is None else [i for i, t in enumerate(F.t) if t > last]
        st["last_ts"][pair] = F.t[-1]
        for s in champs:
            d = st["sleeves"].get(key(s, pair))
            if d is None:
                continue
            sl = Sleeve(s, pair, 0, d)
            for i in todo:
                sl.on_bar(F, i)
            if sl.pend:                                   # 確定した足で出たサイン → 今の値段で売買
                px = m["ask"] if sl.pend == "buy" else m["bid"]
                sl.fill(px, now, len(F.t), F, "買い" if sl.pend == "buy" else "売り（手じまいサイン）")
            if sl.pos and sl.pos.get("stop") and m["bid"] <= sl.pos["stop"]:
                sl._sell(m["bid"], now, "損切り")
            for t in sl.trades:
                record(st, pair, s, t, now)
            st["sleeves"][key(s, pair)] = sl.dump()

    equity = 0.0
    for k, d in st["sleeves"].items():
        pair = k.split("|")[1]
        px = market[pair]["bid"] if pair in market else (d["pos"]["entry"] if d["pos"] else 0)
        equity += d["cash"] + (d["pos"]["amt"] * px if d["pos"] else 0.0)
    mk = datetime.fromtimestamp(now / 1000, JST).strftime("%Y-%m")
    if st["month"] != mk:
        st["month"], st["month_start_equity"] = mk, equity
        st["monthly"].setdefault(mk, {})["start"] = equity
    st["monthly"].setdefault(mk, {})["end"] = equity
    st["equity_history"] = (st["equity_history"] + [[now, round(equity, 2)]])[-3000:]
    st["trades"] = st["trades"][-1000:]
    st["runs"] = ([r for r in st["runs"] if r > now - 7 * 864e5] + [now])[-400:]
    return st, equity


def status(st, market, equity, now):
    pos, league = [], {}
    for k, d in st["sleeves"].items():
        sid_, pair = k.split("|")
        s = _find(st["champions"], sid_)
        px = market[pair]["bid"] if pair in market else None
        val = d["cash"] + (d["pos"]["amt"] * (px or d["pos"]["entry"]) if d["pos"] else 0.0)
        lg = league.setdefault(sid_, {"strategy": lab.label(s), "value": 0.0})
        lg["value"] += val
        if d["pos"]:
            p = d["pos"]
            pos.append({"pair": pair, "strategy": lab.label(s), "entry": p["entry"], "price": px,
                        "amount": p["amt"], "stop": p.get("stop"), "opened_at": p["ts"],
                        "pnl_pct": (px / p["entry"] - 1) if px else None})
    for v in league.values():
        v["value"] = round(v["value"], 2)
    base = st["month_start_equity"]
    return {
        "updated_at": now, "mode": "paper", "kind": "lab-demo", "equity": round(equity, 2),
        "total_start_equity": st["total_start_equity"], "month": st["month"], "month_start_equity": base,
        "month_return": equity / base - 1 if base else 0.0,
        "positions": pos, "trades": st["trades"][-200:], "bot_stats": st["bot_stats"],
        "champions": [lab.label(s) for s in st["champions"]],
        "league": list(league.values()), "equity_history": st["equity_history"],
        "monthly": st["monthly"], "runs": st["runs"][-200:], "log": st["log"][-30:],
        "started_at": st["started_at"],
    }


def main():
    now = int(time.time() * 1000)
    st = json.loads(STATE.read_text()) if STATE.exists() else None
    market = {}
    for pair in PAIRS:
        try:
            t = bitbank.ticker(pair)
            market[pair] = {"bars": bitbank.candles(pair, "4hour"), "bid": t["buy"], "ask": t["sell"]}
        except Exception as e:
            print(f"[warn] {pair}: {e}", file=sys.stderr)
    fng = lab.fetch_fng(limit=60)
    st, equity = step(st, market, fng, now)
    DATA.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(st, ensure_ascii=False))
    STATUS.write_text(json.dumps(status(st, market, equity, now), ensure_ascii=False))
    print(json.dumps({"equity": round(equity), "positions": sum(1 for d in st["sleeves"].values() if d["pos"]),
                      "trades": len(st["trades"])}, ensure_ascii=False))


if __name__ == "__main__":
    main()
