"""1分トレード（仮想売買）v2：「手数料負けしない値幅」が取れそうなときだけ入り、取れたら決済する。

  python -m bot.scalp --minutes 330 --push-every 1

v1（毎分張って1分後に決済）は、向きの当たり率は約50%で、1回の値幅が手数料より小さく
手数料負けした（10万円→約900円。手数料なしなら約+13%）。v2 では次のように変えた。

- 入る条件（そろわないときは「見（けん）」＝見送り）
  ① 直近 fast 分の動きが「往復コスト（手数料×2＋スプレッド）」の k 倍以上
  ② 直近 slow 分の大きな流れと同じ向き（mode=mom のとき）
  ③ スプレッドが広すぎない
- 決済（毎分チェック）
  ・利確：手数料を差し引いたあとの利益が tp 以上（＝決済すれば必ず手数料に勝っている）
  ・損切り：手数料を差し引いたあとの損が sl 以上
  ・時間切れ：hold 分たったら、その時点の値段で決済
- 約定：買いは売値(ask)、売りは買値(bid)。手数料はテイカー（BTC 0.1%、ほか 0.12%）を毎回引く
- 空売りは仮想の計算だけ（bitbankの現物では空売りはできない）。sides="long" で買いだけにできる
- 数値（RULES）は bot/scalp_bt.py の過去1分足での検証で選ぶ（前半で選び、後半で確かめる）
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
VERSION = 2
FEE = {"btc_jpy": 0.0010}

# 検証で選んだ数値（bot/scalp_bt.py。結果は data/scalp_bt.json・scalp_bt_fine.json）
# 2026-12-04 の検証（1分足14日・前半70%で選び後半30%で確認）：
#   v1（毎分売買）は前半・後半とも資金がほぼゼロ。v2 はどの数値も後半はマイナスだったが、損は大きく縮んだ。
#   下の数値は前半 +2.05%（68回・勝率71%）、後半 −1.25%（45回・勝率62%）、スプレッド2倍でも −1.25%。
#   後半の結果も見て「前後半でぶれが小さいもの」を選んだので、後半は完全な未使用データではない。
#   ・5分で往復コストの4倍以上動き、60分の流れも同じ向きのときだけ入る（それ以外は見）
#   ・利確は手数料を引いたあとで +0.6%、損切りは −2%、最長240分。買いだけ（現物でも同じことができる）
RULES = {"mode": "mom", "fast": 5, "slow": 60, "k": 4.0, "tp": 0.006, "sl": 0.02, "hold": 240,
         "sides": "long", "max_spread": 0.003}

SKIP_SMALL = "動きが小さい（手数料負けしやすい）"
SKIP_TREND = "大きな流れと逆"
SKIP_SPREAD = "スプレッドが広い"
SKIP_SHORT = "空売りはしない設定"
SKIP_WARM = "データ集め中"


def fee(pair):
    return FEE.get(pair, 0.0012)


def cost(pair, spread):
    """往復コスト（割合）＝ 手数料×2 ＋ スプレッド。"""
    return 2 * fee(pair) + spread


# ---------------- 判断（本番の仮想売買と過去検証で同じ関数を使う） ----------------
def signal(h, pair, spread, R=RULES):
    """h＝1分ごとの中値（古い順）。("long"|"short", 理由) か (None, 見送り理由) を返す。"""
    if len(h) <= R["slow"]:
        return None, SKIP_WARM
    if spread > R["max_spread"]:
        return None, SKIP_SPREAD
    mf = h[-1] / h[-1 - R["fast"]] - 1
    ms = h[-1] / h[-1 - R["slow"]] - 1
    c = cost(pair, spread)
    if abs(mf) < R["k"] * c:
        return None, SKIP_SMALL
    if R["mode"] == "mom":
        up = mf > 0
        if (ms > 0) != up:
            return None, SKIP_TREND
        why = f"{R['fast']}分で{mf * 100:+.2f}%（コストの{abs(mf) / c:.1f}倍）・{R['slow']}分の流れも同じ向き"
    else:
        up = mf < 0
        why = f"{R['fast']}分で{mf * 100:+.2f}%（コストの{abs(mf) / c:.1f}倍）の行き過ぎ→戻りに張る"
    if not up and R["sides"] == "long":
        return None, SKIP_SHORT
    return ("long" if up else "short"), why


def net_ret(pos, bid, ask, pair):
    """今決済したときの、手数料（入り＋出）を差し引いた損益の割合と決済値段。"""
    if pos["side"] == "long":
        px = bid
        gross = px / pos["entry"] - 1
    else:
        px = ask
        gross = (pos["entry"] - px) / pos["entry"]
    return gross - fee(pair) - fee(pair) * px / pos["entry"], px


def exit_reason(pos, bid, ask, pair, now, R=RULES):
    r, px = net_ret(pos, bid, ask, pair)
    if r >= R["tp"]:
        return f"利確（手数料差し引き後 {r * 100:+.2f}%）", px
    if r <= -R["sl"]:
        return f"損切り（手数料差し引き後 {r * 100:+.2f}%）", px
    if now - pos["ts"] >= R["hold"] * 60_000 - 5_000:
        return f"時間切れ{R['hold']}分（{r * 100:+.2f}%）", px
    return None, px


# ---------------- 状態 ----------------
def new_state(now, prev=None):
    st = {"version": VERSION, "started_at": now, "total_start_equity": START_JPY,
          "cash": {p: START_JPY / len(PAIRS) for p in PAIRS}, "pos": {}, "hist": {p: [] for p in PAIRS},
          "trades": [], "stats": {}, "minutes": 0, "rules": RULES,
          "funnel": {"checked": 0, "skip": {}, "entered": 0}}
    if prev:   # v1 の結果は消さずに残す
        tot = {"trades": 0, "hits": 0, "pnl": 0.0, "fees": 0.0}
        for s in prev.get("stats", {}).values():
            for k in tot:
                tot[k] += s.get(k, 0)
        st["v1_result"] = {"started_at": prev.get("started_at"), "ended_at": now,
                           "minutes": prev.get("minutes"), "equity": round(sum(prev.get("cash", {}).values()), 2),
                           "nofee_equity": round(sum(prev.get("nofee", {}).values()), 2), **{k: round(v, 2) for k, v in tot.items()},
                           "note": "毎分張って1分後に決済。値幅が手数料より小さく手数料負け"}
    return st


def _stat(st, pair):
    return st["stats"].setdefault(pair, {"trades": 0, "hits": 0, "pnl": 0.0, "fees": 0.0, "long": 0, "short": 0})


def tick(st, quotes, now, R=None):
    """quotes[pair] = {"bid","ask"}。1分ぶんの処理（決済の判定 → 持っていなければ入るか判定）。"""
    R = R or st.get("rules") or RULES
    for pair, q in quotes.items():
        bid, ask = q["bid"], q["ask"]
        mid = (bid + ask) / 2
        spread = (ask - bid) / mid
        s = _stat(st, pair)
        h = st["hist"].setdefault(pair, [])
        h.append(mid)
        del h[:-(R["slow"] + 1)]
        # ① 決済の判定
        p = st["pos"].get(pair)
        if p:
            why, px = exit_reason(p, bid, ask, pair, now, R)
            if why:
                del st["pos"][pair]
                gross = (px - p["entry"]) * p["amt"] if p["side"] == "long" else (p["entry"] - px) * p["amt"]
                f = px * p["amt"] * fee(pair)
                pnl = gross - f - p["fee"]
                st["cash"][pair] += p["margin"] + gross - f
                s["trades"] += 1; s["hits"] += pnl > 0
                s["pnl"] = round(s["pnl"] + pnl, 2); s["fees"] = round(s["fees"] + f + p["fee"], 2)
                st["trades"].append({"ts": now, "pair": pair, "side": "決済(" + ("買い" if p["side"] == "long" else "空売り") + ")",
                                     "open": round(p["entry"], 6), "close": round(px, 6), "opened_at": p["ts"],
                                     "hold_min": round((now - p["ts"]) / 60_000), "pnl": round(pnl, 2),
                                     "fee": round(f + p["fee"], 2), "hit": pnl > 0, "reason": p["reason"], "exit": why})
            continue           # 決済した分は次の分から入り直す（同じ分で入り直さない）
        # ② 入るか判定（そろわなければ見送り＝見）
        st["funnel"]["checked"] += 1
        side, why = signal(h, pair, spread, R)
        if side is None:
            st["funnel"]["skip"][why] = st["funnel"]["skip"].get(why, 0) + 1
            continue
        cash = st["cash"][pair]
        if cash < 100:
            continue
        px = ask if side == "long" else bid
        f = cash * fee(pair)
        st["pos"][pair] = {"side": side, "entry": px, "amt": (cash - f) / px, "margin": cash - f, "fee": f,
                           "ts": now, "reason": why}
        st["cash"][pair] = 0.0
        st["funnel"]["entered"] += 1
        s[side] += 1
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
    fn = st["funnel"]
    pos = {}
    for pair, p in st["pos"].items():
        q = quotes.get(pair)
        r = net_ret(p, q["bid"], q["ask"], pair)[0] if q else None
        R = st.get("rules") or RULES
        pos[pair] = {**p, "net_pct": None if r is None else round(r, 5),
                     "tp_pct": R["tp"], "sl_pct": R["sl"], "until": p["ts"] + R["hold"] * 60_000}
    return {"updated_at": now, "updated_jst": datetime.fromtimestamp(now / 1000, JST).strftime("%m/%d %H:%M"),
            "mode": "paper", "kind": "1分トレード", "version": VERSION, "rules": st.get("rules") or RULES,
            "started_at": st["started_at"], "equity": round(eq, 2),
            "total_start_equity": st["total_start_equity"],
            "nofee_equity": round(eq + tot["fees"], 2),
            "minutes": st["minutes"], "total": {**tot, "hit_rate": round(tot["hits"] / tot["trades"], 4) if tot["trades"] else None},
            "last24h": {"trades": len(day), "pnl": round(sum(t["pnl"] for t in day), 2),
                        "fees": round(sum(t["fee"] for t in day), 2),
                        "hit_rate": round(sum(t["hit"] for t in day) / len(day), 4) if day else None},
            "funnel": {**fn, "pass_rate": round(fn["entered"] / fn["checked"], 4) if fn["checked"] else None},
            "by_pair": st["stats"], "positions": pos, "trades": st["trades"][-60:],
            "v1_result": st.get("v1_result"),
            "equity_history": st.get("eqh", []), "runs": [t for t, _ in st.get("eqh", [])[-200:]]}


def load_state(now):
    st = json.loads(STATE.read_text()) if STATE.exists() else None
    if not st or st.get("version") != VERSION:
        st = new_state(now, st)
    st["rules"] = RULES      # 数値を変えたら次の回から反映（持ち高はそのまま）
    return st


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


def warm_up(st):
    """再開直後でも判断できるよう、直近の1分足の終値で値動きの記録を埋める。"""
    need = (st.get("rules") or RULES)["slow"] + 1
    for pair in PAIRS:
        if len(st["hist"].get(pair, [])) >= need:
            continue
        try:
            bars = bitbank.candles(pair, "1min", days=2)
            st["hist"][pair] = [b[3] for b in bars][-need:]
        except Exception as e:
            print(f"[warn] warm {pair}: {e}", file=sys.stderr)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=int, default=1)
    ap.add_argument("--push-every", type=int, default=0)
    a = ap.parse_args()
    st = load_state(int(time.time() * 1000))
    warm_up(st)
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
