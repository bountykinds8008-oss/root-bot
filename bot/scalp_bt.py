"""1分トレードの過去検証：bitbank の1分足で、v1（毎分張って1分後に決済）と v2 の数値の組み合わせを比べる。

  python -m bot.scalp_bt --days 14

- 判断と決済は bot/scalp.py の signal / exit_reason をそのまま使う（本番の仮想売買と同じ）
- 1分足の終値を「その分の中値」とみなし、スプレッドは今の板（ticker）で測った値を使う
- 期間の前半70%で一番よかった数値を選び、残り30%（選ぶときに使っていない期間）で確かめる
- 結果は data/scalp_bt.json
"""
import argparse
import itertools
import json
import time
from pathlib import Path

from . import bitbank, scalp
from .lab import PAIRS

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "scalp_bt.json"   # --grid fine のときは scalp_bt_fine.json

GRID = {"mode": ["mom", "rev"], "fast": [3, 5, 10], "slow": [15, 60], "k": [1.5, 2.0, 3.0, 4.0],
        "tp": [0.0015, 0.003, 0.006, 0.01], "sl": [0.003, 0.006, 0.01], "hold": [20, 60, 120],
        "sides": ["both", "long"]}
# 1回目の検証で「より慎重な端（k=4・損切り1%・120分）」が上位だったので、その先を確かめる細かい表
GRID_FINE = {"mode": ["mom"], "fast": [3, 5], "slow": [15, 60], "k": [4.0, 6.0, 8.0],
             "tp": [0.003, 0.006, 0.01], "sl": [0.01, 0.015, 0.02], "hold": [120, 240], "sides": ["both", "long"]}


def spreads():
    out = {}
    for p in PAIRS:
        xs = []
        for _ in range(5):
            try:
                t = bitbank.ticker(p)
                xs.append((t["sell"] - t["buy"]) / ((t["sell"] + t["buy"]) / 2))
            except Exception:
                pass
            time.sleep(0.3)
        out[p] = sorted(xs)[len(xs) // 2] if xs else 0.001
    return out


def sim(bars, pair, spread, R, t_from=0, t_to=None):
    """bars＝[(ts, close)]。資金1で始めた最終資産・取引の記録を返す。"""
    cash, pos, h, trades = 1.0, None, [], []
    peak, mdd = 1.0, 0.0
    need = R["slow"] + 1
    for ts, c in bars:
        if ts < t_from or (t_to and ts >= t_to):
            continue
        bid, ask = c * (1 - spread / 2), c * (1 + spread / 2)
        h.append(c)
        if len(h) > need:
            del h[0]
        if pos:
            why, px = scalp.exit_reason(pos, bid, ask, pair, ts, R)
            if why:
                r = scalp.net_ret(pos, bid, ask, pair)[0]
                cash = pos["cash"] * (1 + r)
                trades.append(r)
                pos = None
                peak = max(peak, cash); mdd = min(mdd, cash / peak - 1)
            continue
        side, _ = scalp.signal(h, pair, spread, R)
        if side:
            pos = {"side": side, "entry": ask if side == "long" else bid, "ts": ts, "cash": cash}
    if pos:
        r = scalp.net_ret(pos, bid, ask, pair)[0]
        cash = pos["cash"] * (1 + r); trades.append(r)
    return cash, trades, mdd


def sim_v1(bars, pair, spread, t_from=0, t_to=None):
    """v1：毎分、直近3分の向きに張って1分後に決済。"""
    cash, h, pend, n = 1.0, [], None, 0
    f = scalp.fee(pair)
    for ts, c in bars:
        if ts < t_from or (t_to and ts >= t_to):
            continue
        if pend:
            side, e = pend
            r = (c / e - 1) if side > 0 else (e - c) / e
            cash *= 1 + r - spread - 2 * f
            n += 1
        h.append(c); h[:] = h[-4:]
        pend = ((1 if h[-1] >= h[0] else -1), c) if len(h) == 4 else None
    return cash, n


def run_set(data, sp, R, t_from=0, t_to=None):
    finals, n, wins, mdds = [], 0, 0, []
    for p, bars in data.items():
        cash, tr, mdd = sim(bars, p, sp[p], R, t_from, t_to)
        finals.append(cash); n += len(tr); wins += sum(1 for r in tr if r > 0); mdds.append(mdd)
    return {"ret": round(sum(finals) / len(finals) - 1, 5), "trades": n,
            "win_rate": round(wins / n, 3) if n else None, "worst_pair_dd": round(min(mdds), 4)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=14)
    ap.add_argument("--grid", default="wide", choices=["wide", "fine"])
    a = ap.parse_args()
    grid = GRID_FINE if a.grid == "fine" else GRID
    data = {}
    for p in PAIRS:
        rows = bitbank.candles(p, "1min", days=a.days)
        data[p] = [(int(r[5]), float(r[3])) for r in rows]
    sp = spreads()
    t0 = min(b[0][0] for b in data.values()); t1 = max(b[-1][0] for b in data.values())
    cut = t0 + int((t1 - t0) * 0.7)

    v1 = {}
    for name, (fa, fb) in {"all": (0, None), "train": (0, cut), "test": (cut, None)}.items():
        res = [sim_v1(data[p], p, sp[p], fa, fb) for p in PAIRS]
        v1[name] = {"ret": round(sum(r[0] for r in res) / len(res) - 1, 5), "trades": sum(r[1] for r in res)}

    rows = []
    keys = list(grid)
    base = dict(scalp.RULES)
    for vals in itertools.product(*grid.values()):
        R = {**base, **dict(zip(keys, vals))}
        tr = run_set(data, sp, R, 0, cut)
        rows.append({"rules": R, "train": tr})
    ok = [r for r in rows if r["train"]["trades"] >= 20]
    ok.sort(key=lambda r: r["train"]["ret"], reverse=True)
    for r in ok[:15]:
        r["test"] = run_set(data, sp, r["rules"], cut, None)
        r["test_2x_spread"] = run_set(data, {p: s * 2 for p, s in sp.items()}, r["rules"], cut, None)
    best = ok[0] if ok else None
    out = {"generated_at": int(time.time() * 1000), "days": a.days, "grid": a.grid, "from": t0, "to": t1, "cut": cut,
           "spreads": sp, "v1": v1, "best": best, "top": ok[:15], "combos": len(rows),
           "note": "前半70%で選び、後半30%で確認。1分足の終値を中値とみなす。仮想の検証で、将来の利益の保証ではない"}
    (OUT.with_name("scalp_bt_fine.json") if a.grid == "fine" else OUT).write_text(json.dumps(out, ensure_ascii=False, indent=1))
    print(json.dumps({"spreads": sp, "v1": v1, "best": best}, ensure_ascii=False, indent=1))
    for r in ok[:15]:
        print(json.dumps({k: r["rules"][k] for k in keys}), r["train"], r.get("test"), r.get("test_2x_spread"))


if __name__ == "__main__":
    main()
