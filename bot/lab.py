"""作戦ラボ：いろいろなデータ源と売買ルールを総当たりで試し、練習モード（試運転）で動かす作戦を選ぶ。

  python -m bot.lab            … 過去データで総当たり検証 → data/lab.json（上位の作戦＝チャンピオン）
GitHub Actions「作戦ラボ」が毎週（＋ .github/lab-request を push したとき）実行する。
練習モード（bot/demo.py）は data/lab.json のチャンピオンを毎回読み、同じ判断関数で仮想売買する。

データ源
  1. bitbank 4時間足（5銘柄の価格・出来高）
  2. ビットコインの流れ（BTCが長い平均線より上か）… 相場全体の地合い
  3. Fear & Greed Index（alternative.me、毎日の市場心理 0〜100）… 1日遅らせて使う（未来を見ない）
  4. 銘柄どうしの強さ比べ（直近5日の上昇率の順位）

売買ルールの種類（すべて買いから入る。判断は足の確定、売買は次の足の始値＝未来を見ない）
  brk  … 高値ブレイク（N本の高値を上抜けで買い、M本の安値割れで売り）
  ema  … 移動平均の交差（短い線が長い線を上抜けで買い、下抜けで売り）
  rsi  … 売られすぎ買い（RSIが低いと買い、戻ったら売り。最長2日）
  bb   … ボリンジャー逆張り（平均−z×標準偏差を割ったら買い、平均に戻ったら売り）
  mom  … 勢い（N本の上昇率がしきい値超で買い、マイナスで売り）
各ルール × 絞り込み（なし / BTC地合い / 心理=恐怖 / 心理=強気 / 強い銘柄だけ）× 損切り幅。

選び方：成績（Calmar＝年率÷最大の落ち込み）を
3つの期間（2021-22・2023-24・2025〜）でいちばん悪い期間の値が高い順。売買が少なすぎるもの（週1回未満）は「動かない」ので外す。
注意：最近の期間も選ぶのに使っているので、本当の答え合わせは「練習モードでのこれからの成績」。
利益は保証されない。
"""
import itertools
import json
import math
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import bitbank
from .indicators import atr as _atr, ema as _ema, rsi as _rsi

JST = timezone(timedelta(hours=9))
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "lab.json"
PAIRS = ["btc_jpy", "xrp_jpy", "sol_jpy", "eth_jpy", "bnb_jpy"]
BAR_MS = 4 * 3600_000
BPY = 6 * 365
TAKER = {"btc_jpy": 0.0010}
SLIP = 0.0005
SPLIT = int(datetime(2025, 1, 1, tzinfo=JST).timestamp() * 1000)
START = int(datetime(2021, 1, 1, tzinfo=JST).timestamp() * 1000)
MID = int(datetime(2023, 1, 1, tzinfo=JST).timestamp() * 1000)
# 成績は3つの期間（2021-22 / 2023-24 / 2025〜）それぞれで測り、いちばん悪い期間の値で順位をつける
MIN_TRADES_PER_WEEK = 1.0
N_CHAMPIONS = 3

FAMILY_NAMES = {"brk": "高値ブレイク", "ema": "移動平均の交差", "rsi": "売られすぎ買い",
                "bb": "ボリンジャー逆張り", "mom": "勢い"}
FILTER_NAMES = {"none": "", "btc": "＋BTC地合い", "fear": "＋心理=恐怖のとき",
                "greed": "＋心理=強気のとき", "rs": "＋強い銘柄だけ",
                "btcgreed": "＋BTC地合い＋心理=強気"}


def fee(pair):
    return TAKER.get(pair, 0.0012)


# ---------------- データ ----------------
def fetch_bars(pair, y0, y1):
    rows = {}
    for y in range(y0, y1 + 1):
        try:
            for r in bitbank.candles_year(pair, "4hour", y):
                rows[r[5]] = r
        except Exception as e:
            print(f"[skip] {pair} {y}: {e}", file=sys.stderr)
        time.sleep(0.2)
    return [rows[t] for t in sorted(rows)]


def fetch_fng(limit=0):
    """Fear & Greed Index（日付の始まりUTCの時刻ms → 値）。取れなければ空。"""
    try:
        req = urllib.request.Request(f"https://api.alternative.me/fng/?limit={limit}&format=json",
                                     headers={"User-Agent": "root-bot"})
        with urllib.request.urlopen(req, timeout=20) as r:
            d = json.loads(r.read().decode())["data"]
        return {int(x["timestamp"]) * 1000: int(x["value"]) for x in d}
    except Exception as e:
        print(f"[warn] fear&greed: {e}", file=sys.stderr)
        return {}


# ---------------- 特徴量（必要なものだけ計算して覚えておく） ----------------
class Feat:
    def __init__(self, bars, ctx, pair):
        self.bars, self.ctx, self.pair = bars, ctx, pair
        self.t = [b[5] for b in bars]
        self.o = [b[0] for b in bars]; self.h = [b[1] for b in bars]
        self.l = [b[2] for b in bars]; self.c = [b[3] for b in bars]
        self._m = {}

    def get(self, key):
        if key in self._m:
            return self._m[key]
        kind, *a = key
        c = self.c
        if kind == "atr":
            v = _atr(self.bars, 14)
        elif kind == "ema":
            v = _ema(c, a[0])
        elif kind == "rsi":
            v = _rsi(c, 14)
        elif kind == "hi":      # 直前N本の最高値（今の足は含めない）
            v = _roll(self.h, a[0], max)
        elif kind == "lo":
            v = _roll(self.l, a[0], min)
        elif kind == "ret":
            n = a[0]
            v = [c[i] / c[i - n] - 1 if i >= n else None for i in range(len(c))]
        elif kind == "bb":      # 20本の平均と標準偏差
            n, v = 20, []
            for i in range(len(c)):
                if i < n - 1:
                    v.append(None); continue
                w = c[i - n + 1:i + 1]; m = sum(w) / n
                v.append((m, (sum((x - m) ** 2 for x in w) / n) ** .5))
        elif kind == "btc":     # BTCの終値が120本（20日）平均線より上
            v = [self.ctx["btc_up"].get(t) for t in self.t]
        elif kind == "fng":
            v = [self.ctx["fng_at"](t) for t in self.t]
        elif kind == "rank":    # 直近30本の上昇率の順位（0が一番強い）
            v = [self.ctx["rank"].get((self.pair, t)) for t in self.t]
        else:
            raise KeyError(key)
        self._m[key] = v
        return v


def _roll(vals, n, fn):
    from collections import deque
    out, dq = [None] * len(vals), deque()
    better = (lambda a, b: a >= b) if fn is max else (lambda a, b: a <= b)
    for i in range(len(vals)):
        if i >= n:
            out[i] = vals[dq[0]]
        while dq and better(vals[i], vals[dq[-1]]):
            dq.pop()
        dq.append(i)
        if dq[0] <= i - n:
            dq.popleft()
    return out


def make_ctx(data, fng):
    """銘柄をまたぐ情報（BTC地合い・心理・強さ順位）を作る。"""
    btc = data.get("btc_jpy") or []
    bc = [b[3] for b in btc]; be = _ema(bc, 120)
    btc_up = {b[5]: (bc[i] > be[i]) if i >= 120 else None for i, b in enumerate(btc)}
    days = sorted(fng)

    def fng_at(t, _days=days):
        # 足が確定した時点で「前日まで」に出ていた値だけ使う（未来を見ない）
        if not _days:
            return None
        lim = t + BAR_MS - 86_400_000
        lo, hi = 0, len(_days) - 1
        if _days[0] > lim:
            return None
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if _days[mid] <= lim:
                lo = mid
            else:
                hi = mid - 1
        return fng[_days[lo]]

    rets = {}
    for p, bars in data.items():
        c = [b[3] for b in bars]
        for i, b in enumerate(bars):
            if i >= 30:
                rets.setdefault(b[5], []).append((c[i] / c[i - 30] - 1, p))
    rank = {}
    for t, xs in rets.items():
        for r, (_, p) in enumerate(sorted(xs, reverse=True)):
            rank[(p, t)] = r
    return {"btc_up": btc_up, "fng_at": fng_at, "rank": rank}


# ---------------- 作戦（判断関数：過去検証と練習モードで共通） ----------------
def sid(s):
    return "-".join(f"{k}{v}" for k, v in sorted(s.items()))


def label(s):
    f = s["fam"]
    p = {"brk": f"{s.get('n')}本高値/{s.get('m')}本安値", "ema": f"{s.get('f')}×{s.get('s')}",
         "rsi": f"RSI<{s.get('lo')}→>{s.get('hi')}", "bb": f"−{s.get('z')}σ",
         "mom": f"{s.get('n')}本で+{s.get('th', 0):.0%}"}[f]
    stop = f"・損切り{s['k']}×ATR" if s.get("k") else ""
    return f"{FAMILY_NAMES[f]}（{p}）{FILTER_NAMES[s['flt']]}{stop}"


def entry_ok(s, F, i):
    c = F.c[i]
    f = s["fam"]
    if f == "brk":
        hi = F.get(("hi", s["n"]))[i]
        sig = hi is not None and c > hi
    elif f == "ema":
        a, b = F.get(("ema", s["f"])), F.get(("ema", s["s"]))
        sig = i > s["s"] and a[i] > b[i] and a[i - 1] <= b[i - 1]
    elif f == "rsi":
        sig = i > 30 and F.get(("rsi",))[i] < s["lo"]
    elif f == "bb":
        v = F.get(("bb",))[i]
        sig = v is not None and v[1] > 0 and c < v[0] - s["z"] * v[1]
    elif f == "mom":
        r = F.get(("ret", s["n"]))[i]
        sig = r is not None and r > s["th"]
    else:
        sig = False
    if not sig:
        return False
    flt = s["flt"]
    if flt == "btc":
        return F.get(("btc",))[i] is True
    if flt == "fear":
        v = F.get(("fng",))[i]
        return v is not None and v <= 45
    if flt == "greed":
        v = F.get(("fng",))[i]
        return v is not None and v >= 55
    if flt == "btcgreed":
        v = F.get(("fng",))[i]
        return F.get(("btc",))[i] is True and v is not None and v >= 55
    if flt == "rs":
        r = F.get(("rank",))[i]
        return r is not None and r <= 1
    return True


def exit_ok(s, F, i, pos):
    c, f = F.c[i], s["fam"]
    if f == "brk":
        lo = F.get(("lo", s["m"]))[i]
        return lo is not None and c < lo
    if f == "ema":
        return F.get(("ema", s["f"]))[i] < F.get(("ema", s["s"]))[i]
    if f == "rsi":
        return F.get(("rsi",))[i] > s["hi"] or i - pos["i"] >= 12
    if f == "bb":
        v = F.get(("bb",))[i]
        return v is not None and c > v[0] or i - pos["i"] >= 12
    if f == "mom":
        r = F.get(("ret", s["n"]))[i]
        return r is not None and r < 0
    return True


class Sleeve:
    """1つの作戦 × 1銘柄の財布。on_bar を足ごとに呼ぶ（過去検証と練習モードで同じ動き）。

    cash … 円（または検証では倍率）、pos … 持ち高 {"amt","entry","i","stop","high","ts"}、
    pend … 次の足の始値で出す注文 "buy"/"sell"
    """

    def __init__(self, s, pair, cash, d=None):
        self.s, self.pair = s, pair
        d = d or {}
        self.cash = d.get("cash", cash)
        self.pos = d.get("pos")
        self.pend = d.get("pend")
        self.trades = []

    def dump(self):
        return {"cash": self.cash, "pos": self.pos, "pend": self.pend}

    def value(self, px):
        return self.cash + (self.pos["amt"] * px if self.pos else 0.0)

    def fill(self, px, ts, i, F, why):
        """保留中の注文を価格 px で約定させる。"""
        side, self.pend = self.pend, None
        fe = fee(self.pair)
        if side == "buy" and not self.pos and self.cash > 0:
            p = px * (1 + SLIP)
            f = self.cash * fe
            amt = (self.cash - f) / p
            a = F.get(("atr",))[max(0, i - 1)]
            k = self.s.get("k")
            self.pos = {"amt": amt, "entry": p, "i": i, "ts": ts, "high": p,
                        "stop": p - k * a if k else None, "cost": self.cash}
            self.trades.append({"ts": ts, "side": "buy", "price": p, "fee": f, "pnl": None, "reason": why})
            self.cash = 0.0
        elif side == "sell" and self.pos:
            self._sell(px, ts, why)

    def _sell(self, px, ts, why):
        p = px * (1 - SLIP)
        gross = self.pos["amt"] * p
        f = gross * fee(self.pair)
        pnl = gross - f - self.pos["cost"]
        self.trades.append({"ts": ts, "side": "sell", "price": p, "fee": f, "pnl": pnl, "reason": why,
                            "amt": self.pos["amt"]})
        self.cash, self.pos = gross - f, None

    def on_bar(self, F, i, open_px=None):
        """足 i（確定済み）を処理する。open_px＝この足の始値で約定させる保留注文の価格。"""
        ts = F.t[i]
        if self.pend:
            self.fill(F.o[i] if open_px is None else open_px, ts, i, F,
                      "買い" if self.pend == "buy" else "売り（手じまいサイン）")
        if self.pos and self.pos.get("stop") and F.l[i] <= self.pos["stop"] and i > self.pos["i"] - 1:
            self._sell(min(self.pos["stop"], F.o[i]), ts, "損切り")
        if self.pos:
            k = self.s.get("k")
            if k:
                self.pos["high"] = max(self.pos["high"], F.c[i])
                self.pos["stop"] = max(self.pos["stop"], self.pos["high"] - k * F.get(("atr",))[i])
            if exit_ok(self.s, F, i, self.pos):
                self.pend = "sell"
        elif entry_ok(self.s, F, i):
            self.pend = "buy"


# ---------------- 過去検証 ----------------
def grid():
    out = []
    flts = ["none", "btc", "fear", "greed", "rs", "btcgreed"]
    for n, m, k in itertools.product([12, 24, 36, 48, 72, 90, 120, 180], [6, 12, 24, 40], [None, 2.5, 4]):
        if m < n:
            out.append({"fam": "brk", "n": n, "m": m, "k": k})
    for (f, s), k in itertools.product([(6, 24), (9, 30), (12, 48), (24, 96)], [None, 3]):
        out.append({"fam": "ema", "f": f, "s": s, "k": k})
    for lo, hi in itertools.product([25, 30, 35], [50, 60, 70]):
        out.append({"fam": "rsi", "lo": lo, "hi": hi, "k": 3})
    for z in [1.5, 2.0, 2.5]:
        out.append({"fam": "bb", "z": z, "k": 3})
    for n, th in itertools.product([6, 12, 30, 60], [0.0, 0.02, 0.05, 0.1]):
        out.append({"fam": "mom", "n": n, "th": th, "k": 2.5})
    return [{**s, "flt": fl} for s in out for fl in flts]


def sim_pair(s, F):
    sl = Sleeve(s, F.pair, 1.0)
    curve = []
    for i in range(len(F.t)):
        sl.on_bar(F, i)
        curve.append((F.t[i], sl.value(F.c[i])))
    return curve, sl.trades


def portfolio(curves, t0, t1, times):
    """5銘柄に1/5ずつ（データがまだない銘柄の分は現金）。期間の頭を1に合わせる。"""
    idx = {p: dict(cv) for p, cv in curves.items()}
    last = {p: 1.0 for p in curves}
    base, eq = None, []
    for t in times:
        if t >= t1:
            break
        for p in curves:
            v = idx[p].get(t)
            if v is not None:
                last[p] = v
        if t < t0:
            continue
        cur = dict(last)
        if base is None:
            base = cur
        eq.append((t, sum(cur[p] / base[p] for p in curves) / len(curves)))
    return eq


def metrics(eq, trades, t0, t1):
    if len(eq) < 20:
        return None
    peak, mdd = 0, 0
    for _, v in eq:
        peak = max(peak, v); mdd = min(mdd, v / peak - 1)
    yrs = (eq[-1][0] - eq[0][0]) / (365 * 86_400_000)
    tot = eq[-1][1] - 1
    cagr = (eq[-1][1]) ** (1 / yrs) - 1 if yrs > 0 and eq[-1][1] > 0 else -1
    months, cur, start, prev = {}, None, None, None
    for t, v in eq:
        mk = datetime.fromtimestamp(t / 1000, JST).strftime("%Y-%m")
        if mk != cur:
            if cur:
                months[cur] = prev / start - 1
            cur, start = mk, prev if prev else v
        prev = v
    months[cur] = prev / start - 1
    sells = [x for x in trades if x["side"] == "sell" and t0 <= x["ts"] < t1]
    wins = sum(1 for x in sells if x["pnl"] > 0)
    weeks = max(1e-9, yrs * 52)
    return {"total": round(tot, 4), "cagr": round(cagr, 4), "mdd": round(mdd, 4),
            "calmar": round(cagr / -mdd, 3) if mdd < 0 else (9.99 if cagr > 0 else 0),
            "trades": len(sells), "per_week": round(len(sells) / weeks, 2),
            "win_rate": round(wins / len(sells), 3) if sells else None,
            "hit5": sum(1 for r in months.values() if r >= 0.05), "months": len(months),
            "neg_months": sum(1 for r in months.values() if r < 0)}


def evaluate(data, fng, strategies, now_ms=None):
    ctx = make_ctx(data, fng)
    feats = {p: Feat(b, ctx, p) for p, b in data.items() if b}
    times = sorted(set().union(*[set(F.t) for F in feats.values()]))
    end = (now_ms or times[-1] + 1)
    rows = []
    for s in strategies:
        if s["flt"] in ("fear", "greed", "btcgreed") and not fng:
            continue
        curves, trades = {}, []
        for p, F in feats.items():
            cv, tr = sim_pair(s, F)
            curves[p] = cv
            trades += tr
        tr_m = metrics(portfolio(curves, START, SPLIT, times), trades, START, SPLIT)
        rc_m = metrics(portfolio(curves, SPLIT, end, times), trades, SPLIT, end)
        p1 = metrics(portfolio(curves, START, MID, times), trades, START, MID)
        p2 = metrics(portfolio(curves, MID, SPLIT, times), trades, MID, SPLIT)
        if not tr_m or not rc_m or not p1 or not p2:
            continue
        cal = [p1["calmar"], p2["calmar"], rc_m["calmar"]]
        rows.append({"id": sid(s), "s": s, "label": label(s), "train": tr_m, "recent": rc_m,
                     "periods": {"2021-22": p1["total"], "2023-24": p2["total"], "2025-": rc_m["total"]},
                     "score": round(min(cal), 3)})
    # 比較用：ただ持ち続けた場合
    hold = {p: [(t, F.c[i] / F.c[0]) for i, t in enumerate(F.t)] for p, F in feats.items()}
    base = {"train": metrics(portfolio(hold, START, SPLIT, times), [], START, SPLIT),
            "recent": metrics(portfolio(hold, SPLIT, end, times), [], SPLIT, end)}
    return rows, base


def choose(rows, n=N_CHAMPIONS):
    """よく動く（週1回以上）作戦から、いちばん悪い期間の成績が高い順に選ぶ。
    ① 1位の半分以上の成績がある中で、種類（ルール）が違うものを優先
    ② 足りなければ、ルール＋絞り込みの組み合わせが違うものを上から"""
    active = [r for r in rows if r["recent"]["per_week"] >= MIN_TRADES_PER_WEEK
              and r["train"]["per_week"] >= MIN_TRADES_PER_WEEK]
    active.sort(key=lambda r: (r["score"], r["recent"]["total"]), reverse=True)
    if not active:
        return [], active
    best = active[0]["score"]
    picked, fams, combos = [], set(), set()
    for r in active:
        if len(picked) == n:
            break
        if r["s"]["fam"] not in fams and (r is active[0] or r["score"] >= best * 0.5 > 0):
            picked.append(r); fams.add(r["s"]["fam"]); combos.add((r["s"]["fam"], r["s"]["flt"]))
    for r in active:
        if len(picked) == n:
            break
        c = (r["s"]["fam"], r["s"]["flt"])
        if r not in picked and c not in combos:
            picked.append(r); combos.add(c)
    return picked, active


def main():
    y1 = datetime.now(JST).year
    t0 = time.time()
    data = {p: fetch_bars(p, 2020, y1) for p in PAIRS}
    fng = fetch_fng()
    strategies = grid()
    print(f"bars: { {p: len(b) for p, b in data.items()} }  fng days: {len(fng)}  作戦数: {len(strategies)}")
    rows, base = evaluate(data, fng, strategies)
    champs, active = choose(rows)
    out = {
        "generated": datetime.now(JST).isoformat(timespec="seconds"),
        "split": "2025-01-01", "sources": {
            "bitbank_4h": {p: len(b) for p, b in data.items()},
            "fear_greed_days": len(fng)},
        "n_strategies": len(rows), "n_active": len(active),
        "buy_and_hold": base,
        "champions": [{"id": r["id"], "s": r["s"], "label": r["label"], "train": r["train"],
                       "recent": r["recent"], "periods": r["periods"], "score": r["score"]} for r in champs],
        "top": [{"id": r["id"], "label": r["label"], "score": r["score"], "periods": r["periods"],
                 "train": r["train"], "recent": r["recent"]} for r in active[:20]],
        "positive_both": sum(1 for r in active if r["train"]["total"] > 0 and r["recent"]["total"] > 0),
        "positive_all3": sum(1 for r in active if min(r["periods"].values()) > 0),
        "seconds": round(time.time() - t0),
    }
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1))
    print(json.dumps({k: out[k] for k in ("n_strategies", "n_active", "positive_both", "seconds")}))
    for r in champs:
        print(r["label"], r["score"], r["train"]["total"], r["recent"]["total"], r["recent"]["per_week"])


if __name__ == "__main__":
    main()
