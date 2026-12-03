"""1分トレード（仮想売買）：5銘柄それぞれ、毎分「上がるか下がるか」を決めて売買し、1分後に決済する。

  python -m bot.scalp --minutes 330 --push-every 1

- 毎分：持っている分を決済 → 直近3分の値動きの向きに張る（上なら買い、下なら空売り）
  ※空売りは仮想の計算だけ（bitbankの現物では空売りはできない）
- 約定：買いは売値(ask)、売りは買値(bid)で。手数料はテイカー（BTC 0.1%、ほか0.12%）を毎回引く
- 「手数料なし」の成績も並べて記録（向きを当てる力だけを見るため）
- 必ず仮想売買。取引所に注文は出さない。マイナスになっても止めない（練習用）
- 状態は data/scalp/。GitHub Actions「1分トレード」が約5時間半ずつ回し、
  途中経過を1分ごとにブランチ scalp-data に保存する（main は汚さない）
"""
import argparse
import json
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from . import bitbank
from .lab import JST, PAIRS

ROOT = Path(__file__).resolve().parent.parent
DIR = ROOT / "data" / "scalp"
STATE = DIR / "state.json"
STATUS = DIR / "status.json"
START_JPY = 100_000
LOOKBACK = 3          # 何分前と比べて向きを決めるか
FEE = {"btc_jpy": 0.0010}


def fee(pair):
    return FEE.get(pair, 0.0012)


def new_state(now):
    share = START_JPY / len(PAIRS)
    return {"version": 1, "started_at": now, "total_start_equity": START_JPY,
            "cash": {p: share for p in PAIRS}, "nofee": {p: share for p in PAIRS},
            "pos": {}, "hist": {p: [] for p in PAIRS}, "trades": [], "stats": {}, "minutes": 0}


def tick(st, quotes, now):
    """quotes[pair] = {"bid","ask"}。1分ぶんの処理（決済 → 新しく張る）。"""
    for pair, q in quotes.items():
        bid, ask = q["bid"], q["ask"]
        mid = (bid + ask) / 2
        s = st["stats"].setdefault(pair, {"trades": 0, "hits": 0, "pnl": 0.0, "fees": 0.0, "long": 0, "short": 0})
        # ① 決済
        p = st["pos"].pop(pair, None)
        if p:
            if p["side"] == "long":
                exit_px = bid
                gross = (exit_px - p["entry"]) * p["amt"]
                nf = (mid - p["mid"]) / p["mid"]
            else:
                exit_px = ask
                gross = (p["entry"] - exit_px) * p["amt"]
                nf = (p["mid"] - mid) / p["mid"]
            f = exit_px * p["amt"] * fee(pair)
            pnl = gross - f - p["fee"]
            st["cash"][pair] += p["margin"] + gross - f
            st["nofee"][pair] *= 1 + nf
            s["trades"] += 1; s["pnl"] = round(s["pnl"] + pnl, 2); s["fees"] = round(s["fees"] + f + p["fee"], 2)
            s["hits"] += nf > 0
            st["trades"].append({"ts": now, "pair": pair, "side": "決済(" + ("買い" if p["side"] == "long" else "空売り") + ")",
                                 "open": round(p["entry"], 6), "close": round(exit_px, 6),
                                 "pnl": round(pnl, 2), "fee": round(f + p["fee"], 2), "hit": nf > 0,
                                 "reason": p["reason"]})
        # ② 向きを決めて張る
        h = st["hist"].setdefault(pair, [])
        h.append(mid)
        del h[:-(LOOKBACK + 1)]
        if len(h) > LOOKBACK and h[-1] != h[0]:
            up = h[-1] > h[0]
            reason = f"直近{LOOKBACK}分で{'上げ' if up else '下げ'}→{'上' if up else '下'}に張る"
        else:
            last = st["trades"][-1]["side"] if st["trades"] else ""
            up = "空売り" not in last
            reason = "値動きなし→前回と同じ向き"
        cash = st["cash"][pair]
        if cash < 100:            # ほぼ使い切ったら張れない（記録は続ける）
            continue
        px = ask if up else bid
        f = cash * fee(pair)
        amt = (cash - f) / px
        st["pos"][pair] = {"side": "long" if up else "short", "entry": px, "mid": mid, "amt": amt,
                           "margin": cash - f, "fee": f, "ts": now, "reason": reason}
        st["cash"][pair] = 0.0
        s["long" if up else "short"] += 1
    st["minutes"] += 1
    st["trades"] = st["trades"][-3000:]
    st["eqh"] = (st.get("eqh", []) + [[now, round(equity(st, quotes), 2)]])[-1440:]   # 資産の推移（1日分）
    return st


def equity(st, quotes):
    eq = sum(st["cash"].values())
    for pair, p in st["pos"].items():
        q = quotes.get(pair) or {"bid": p["entry"], "ask": p["entry"]}
        if p["side"] == "long":
            eq += p["margin"] + (q["bid"] - p["entry"]) * p["amt"]
        else:
            eq += p["margin"] + (p["entry"] - q["ask"]) * p["amt"]
    return eq


def status(st, quotes, now):
    eq = equity(st, quotes)
    tot = {"trades": 0, "hits": 0, "pnl": 0.0, "fees": 0.0}
    for s in st["stats"].values():
        for k in tot:
            tot[k] += s[k]
    day = [t for t in st["trades"] if t["ts"] > now - 86_400_000]
    return {"updated_at": now, "updated_jst": datetime.fromtimestamp(now / 1000, JST).strftime("%m/%d %H:%M"),
            "mode": "paper", "kind": "1分トレード", "equity": round(eq, 2),
            "total_start_equity": st["total_start_equity"],
            "nofee_equity": round(sum(st["nofee"].values()), 2),
            "minutes": st["minutes"], "total": {**tot, "hit_rate": round(tot["hits"] / tot["trades"], 4) if tot["trades"] else None},
            "last24h": {"trades": len(day), "pnl": round(sum(t["pnl"] for t in day), 2),
                        "fees": round(sum(t["fee"] for t in day), 2),
                        "hit_rate": round(sum(t["hit"] for t in day) / len(day), 4) if day else None},
            "by_pair": st["stats"], "positions": st["pos"], "trades": st["trades"][-60:],
            "equity_history": st.get("eqh", []), "runs": [t for t, _ in st.get("eqh", [])[-200:]]}


def save(st, quotes, now):
    DIR.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(st, ensure_ascii=False))
    STATUS.write_text(json.dumps(status(st, quotes, now), ensure_ascii=False, indent=1))


def push():
    """途中経過をブランチ scalp-data に保存（GitHub Actions の中だけ）。"""
    cmds = ["git add -f data/scalp",
            "git -c user.name=root-bot -c user.email=root-bot@users.noreply.github.com commit -q -m scalp",
            "git push -q -f origin HEAD:refs/heads/scalp-data"]
    for c in cmds:
        subprocess.run(c, shell=True, cwd=ROOT, check=False)


def quotes_now():
    out = {}
    for pair in PAIRS:
        try:
            t = bitbank.ticker(pair)
            out[pair] = {"bid": t["buy"], "ask": t["sell"]}
        except Exception as e:
            print(f"[warn] {pair}: {e}", file=sys.stderr)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=int, default=1)
    ap.add_argument("--push-every", type=int, default=0)
    a = ap.parse_args()
    st = json.loads(STATE.read_text()) if STATE.exists() else new_state(int(time.time() * 1000))
    t_end = time.time() + a.minutes * 60
    n, q, now = 0, {}, int(time.time() * 1000)
    while True:
        t0 = time.time()
        now = int(t0 * 1000)
        q = quotes_now()
        if q:
            tick(st, q, now)
            save(st, q, now)
        n += 1
        if a.push_every and n % a.push_every == 0:
            push()
        if t0 + 60 > t_end:
            break
        time.sleep(max(0, 60 - (time.time() - t0)))
    if a.push_every:
        push()
    print(json.dumps(status(st, q, now)["total"], ensure_ascii=False))


if __name__ == "__main__":
    main()
