"""
Kripto Tarayıcı — v2 (trend takibi + öğrenme verisi)

- Binance USDT çiftlerini tarar, iki kurulum tipi arar: KIRILIM ve GERI_CEKILME.
- Her sinyale 0–100 arası bir kalite puanı verir.
- Her sinyali sanal işlem olarak takip eder: ATR stop, 1,5R'de yarı satış, takip eden stop.
- Her sinyalin ~20 özelliğini ve sonucunu (R cinsinden) kaydeder: ileride makine öğrenmesi verisi.

Emir GÖNDERMEZ. Sadece herkese açık piyasa verisini okur.
"""
import html
import json
import math
import os
import sys
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from zoneinfo import ZoneInfo

import requests

import config as C

VERSION = 2
BASE = "https://data-api.binance.vision"  # Sadece piyasa verisi, anahtar gerektirmez
HERE = os.path.dirname(os.path.abspath(__file__))
STATE_PATH = os.path.join(HERE, "state", "state.json")
TG_TOKEN = os.environ.get("TELEGRAM_TOKEN", "").strip()
TG_CHAT = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
HOUR_MS = 3_600_000
Q15_MS = 900_000
TZ = ZoneInfo(C.TIMEZONE)

session = requests.Session()


# ================================================================== yardımcılar
def now_ms():
    return int(time.time() * 1000)


def get(path, params=None, retries=3):
    last_err = None
    for i in range(retries):
        try:
            r = session.get(BASE + path, params=params, timeout=20)
            if r.status_code in (418, 429):
                time.sleep(5 * (i + 1))
                continue
            r.raise_for_status()
            return r.json()
        except requests.RequestException as e:
            last_err = e
            time.sleep(2 * (i + 1))
    raise RuntimeError(f"Binance isteği başarısız: {path} ({last_err})")


def klines(symbol, interval, limit=100, start=None):
    p = {"symbol": symbol, "interval": interval, "limit": limit}
    if start is not None:
        p["startTime"] = int(start)
    raw = get("/api/v3/klines", p)
    return [
        dict(t=k[0], o=float(k[1]), h=float(k[2]), l=float(k[3]),
             c=float(k[4]), qv=float(k[7]), ct=int(k[6]))
        for k in raw
    ]


def closed(ks):
    t = now_ms()
    return [k for k in ks if k["ct"] < t]


def fp(p):
    if p >= 100:
        return f"{p:,.2f}"
    if p >= 1:
        return f"{p:.4f}"
    d = max(4, -int(math.floor(math.log10(p))) + 3)
    return f"{p:.{d}f}"


def pct(x):
    return f"{'+' if x >= 0 else ''}{x:.1f}%"


def usd(x):
    return f"{'+' if x >= 0 else '−'}{abs(x):.2f} $"


def rfmt(x):
    return f"{'+' if x >= 0 else '−'}{abs(x):.2f}R"


def tv_link(symbol):
    return f"https://www.tradingview.com/chart/?symbol=BINANCE:{symbol}"


def local_now():
    return datetime.now(TZ)


# ================================================================== göstergeler
def ema_series(vals, n):
    if len(vals) < n:
        return []
    k = 2 / (n + 1)
    e = sum(vals[:n]) / n
    out = [e]
    for v in vals[n:]:
        e = v * k + e * (1 - k)
        out.append(e)
    return out


def rsi(closes, n=14):
    if len(closes) <= n:
        return 50.0
    gains = losses = 0.0
    for i in range(1, n + 1):
        d = closes[i] - closes[i - 1]
        gains += max(d, 0)
        losses += max(-d, 0)
    ag, al = gains / n, losses / n
    for i in range(n + 1, len(closes)):
        d = closes[i] - closes[i - 1]
        ag = (ag * (n - 1) + max(d, 0)) / n
        al = (al * (n - 1) + max(-d, 0)) / n
    if al == 0:
        return 100.0
    return 100 - 100 / (1 + ag / al)


def true_ranges(ks):
    return [max(ks[i]["h"] - ks[i]["l"], abs(ks[i]["h"] - ks[i - 1]["c"]),
                abs(ks[i]["l"] - ks[i - 1]["c"])) for i in range(1, len(ks))]


def atr(ks, n=14):
    tr = true_ranges(ks)
    if len(tr) < n:
        return None
    a = sum(tr[:n]) / n
    for x in tr[n:]:
        a = (a * (n - 1) + x) / n
    return a


def adx(ks, n=14):
    if len(ks) < 2 * n + 2:
        return None
    tr = true_ranges(ks)
    pdm, mdm = [], []
    for i in range(1, len(ks)):
        up = ks[i]["h"] - ks[i - 1]["h"]
        dn = ks[i - 1]["l"] - ks[i]["l"]
        pdm.append(up if up > dn and up > 0 else 0.0)
        mdm.append(dn if dn > up and dn > 0 else 0.0)
    s_tr, s_p, s_m = sum(tr[:n]), sum(pdm[:n]), sum(mdm[:n])
    dxs = []
    for i in range(n, len(tr) + 1):
        if i > n:
            s_tr = s_tr - s_tr / n + tr[i - 1]
            s_p = s_p - s_p / n + pdm[i - 1]
            s_m = s_m - s_m / n + mdm[i - 1]
        if s_tr == 0:
            dxs.append(0.0)
            continue
        pdi, mdi = 100 * s_p / s_tr, 100 * s_m / s_tr
        dxs.append(0.0 if pdi + mdi == 0 else 100 * abs(pdi - mdi) / (pdi + mdi))
    if len(dxs) < n:
        return None
    a = sum(dxs[:n]) / n
    for x in dxs[n:]:
        a = (a * (n - 1) + x) / n
    return a


# ================================================================== Telegram
def tg(method, **params):
    if not TG_TOKEN:
        print(f"[telegram yok] {method}: {str(params.get('text', ''))[:400]}")
        return {}
    try:
        r = requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/{method}",
                          json=params, timeout=20)
        return r.json()
    except requests.RequestException as e:
        print("Telegram hatası:", e)
        return {}


def send(text):
    r = tg("sendMessage", chat_id=TG_CHAT, text=text, parse_mode="HTML",
           disable_web_page_preview=True)
    if r and not r.get("ok", True):
        # biçimlendirme hatası olursa mesajı kaybetme: düz metin olarak gönder
        print("Telegram reddetti:", r.get("description"))
        plain = text
        for tag in ("<b>", "</b>", "<i>", "</i>", "<code>", "</code>"):
            plain = plain.replace(tag, "")
        tg("sendMessage", chat_id=TG_CHAT, text=html.unescape(plain),
           disable_web_page_preview=True)


# ================================================================== durum
def load_state():
    if os.path.exists(STATE_PATH):
        with open(STATE_PATH, encoding="utf-8") as f:
            return json.load(f)
    return {}


def save_state(state):
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, STATE_PATH)


def migrate(state):
    """v1 durum dosyasını v2'ye çevirir. Eski işlemler arşivlenir."""
    if state.get("version") == VERSION:
        return state
    new = {"version": VERSION, "trades": [], "tg_offset": state.get("tg_offset", 0),
           "v1_archive": state.get("trades", [])}
    return new


# ================================================================== piyasa
def universe():
    info = get("/api/v3/exchangeInfo")
    out = {}
    for s in info.get("symbols", []):
        if s.get("status") != "TRADING" or s.get("quoteAsset") != C.QUOTE:
            continue
        if not s.get("isSpotTradingAllowed", True):
            continue
        if s["baseAsset"] in C.EXCLUDED_BASES:
            continue
        out[s["symbol"]] = s["baseAsset"]
    return out


def tickers():
    return {t["symbol"]: t for t in get("/api/v3/ticker/24hr")}


def btc_context():
    h1 = closed(klines("BTCUSDT", "1h", 30))
    d1 = closed(klines("BTCUSDT", "1d", 40))
    last = h1[-1]["c"]
    ch4 = (last / h1[-5]["c"] - 1) * 100
    ch24 = (last / h1[-25]["c"] - 1) * 100
    e20 = ema_series([k["c"] for k in d1], 20)
    return dict(
        price=last, ch4=ch4, ch24=ch24,
        ok=ch4 > C.BTC_BLOCK_4H and ch24 > C.BTC_BLOCK_24H,
        trend_1d=bool(e20) and d1[-1]["c"] > e20[-1],
        ret7d=(d1[-1]["c"] / d1[-8]["c"] - 1) * 100,
    )


def analyze(symbol, btc, qv24):
    """Kurulum varsa özellik sözlüğü döndürür, yoksa None."""
    ks = closed(klines(symbol, "1h", 130))
    if len(ks) < 80:
        return None
    last, prev = ks[-1], ks[:-1]
    closes = [k["c"] for k in ks]

    gain = (last["c"] / last["o"] - 1) * 100
    if gain > C.MAX_CANDLE_GAIN:
        return None
    ch24 = (last["c"] / ks[-25]["c"] - 1) * 100
    if ch24 > C.MAX_CHANGE_24H:
        return None

    avg_vol = sum(k["qv"] for k in prev[-48:]) / 48
    rvol = last["qv"] / avg_vol if avg_vol > 0 else 0
    rng = last["h"] - last["l"]
    close_pos = (last["c"] - last["l"]) / rng if rng > 0 else 0.5
    e20 = ema_series(closes, 20)
    e50 = ema_series(closes, 50)
    rsi1h = rsi(closes)

    setup = None
    hh = max(k["h"] for k in prev[-C.BREAKOUT_LOOKBACK:])
    if (last["c"] > hh and rvol >= C.BREAKOUT_MIN_RVOL and gain >= 0.5
            and close_pos >= 0.5):
        setup = "KIRILIM"
    elif (e20[-1] > e50[-1] and last["l"] <= e20[-1] * 1.005 and last["c"] > e20[-1]
          and last["c"] > last["o"] and C.PULLBACK_RSI_MIN <= rsi1h <= C.PULLBACK_RSI_MAX):
        setup = "GERI_CEKILME"
    if not setup:
        return None

    a = atr(ks)
    if not a:
        return None
    # üst zaman dilimleri
    h4 = closed(klines(symbol, "4h", 70))
    d1 = closed(klines(symbol, "1d", 40))
    e50_4h = ema_series([k["c"] for k in h4], 50)
    e20_1d = ema_series([k["c"] for k in d1], 20)
    trend_4h = bool(e50_4h) and len(e50_4h) > 4 and h4[-1]["c"] > e50_4h[-1] and e50_4h[-1] > e50_4h[-4]
    trend_1d = bool(e20_1d) and d1[-1]["c"] > e20_1d[-1]
    ret7d = (d1[-1]["c"] / d1[-8]["c"] - 1) * 100 if len(d1) >= 8 else 0.0
    ln = local_now()

    return dict(
        symbol=symbol, setup=setup, close=last["c"],
        rvol=round(rvol, 2), gain=round(gain, 2), ch24=round(ch24, 2),
        close_pos=round(close_pos, 2), rsi=round(rsi1h, 1),
        adx=round(adx(ks) or 0, 1), atr=a, atr_pct=round(a / last["c"] * 100, 2),
        ema20_dist=round((last["c"] / e20[-1] - 1) * 100, 2),
        ema_stack=e20[-1] > e50[-1],
        trend_4h=trend_4h, trend_1d=trend_1d,
        rs_btc_7d=round(ret7d - btc["ret7d"], 2),
        btc_trend_1d=btc["trend_1d"], btc_ch24=round(btc["ch24"], 2),
        log_qv=round(math.log10(max(qv24, 1)), 2),
        hour=ln.hour, weekday=ln.weekday(),
    )


def score(f):
    """0–100 kalite puanı. Kural tabanlı; ileride makine öğrenmesi modeliyle değişecek."""
    s = 20
    s += 20 if f["trend_4h"] else 0
    s += 15 if f["trend_1d"] else 0
    s += 10 if f["btc_trend_1d"] else 0
    s += 10 if f["rs_btc_7d"] > 0 else 0
    s += 5 if f["rs_btc_7d"] > 10 else 0
    s += 10 if f["adx"] >= 25 else 0
    s += 5 if 50 <= f["rsi"] <= 70 else 0
    s -= 10 if f["rsi"] > 80 else 0
    s += 5 if f["rvol"] >= 2 else 0
    s += 5 if f["log_qv"] >= 7 else 0          # 24s hacim ≥ 10 milyon $
    s -= 10 if f["ch24"] > 15 else 0
    return max(0, min(100, s))


def grade(s):
    return "A" if s >= 70 else "B" if s >= 50 else "C"


# ================================================================== sanal işlemler
def stake_risk(tr):
    """1R'nin dolar karşılığı."""
    return C.VIRTUAL_STAKE * (tr["entry"] - tr["stop0"]) / tr["entry"]


def sell(tr, portion, price):
    fee = C.FEE_PCT / 100
    slip = C.SLIPPAGE_PCT / 100
    tr["realized"] += tr["qty"] * portion * price * (1 - slip) * (1 - fee)
    tr["remaining"] = round(tr["remaining"] - portion, 6)


def value_now(tr, price):
    fee, slip = C.FEE_PCT / 100, C.SLIPPAGE_PCT / 100
    return tr["realized"] + tr["qty"] * tr["remaining"] * price * (1 - slip) * (1 - fee)


def close_trade(tr, price, reason, t, btc_price):
    sell(tr, tr["remaining"], price)
    tr.update(status="closed", reason=reason, closed=t, exit=price, btc_exit=btc_price)
    tr["pnl"] = round(tr["realized"] - C.VIRTUAL_STAKE, 4)
    tr["r"] = round(tr["pnl"] / stake_risk(tr), 3)


def open_trade(state, f, base, entry, btc_price, notified):
    fee, slip = C.FEE_PCT / 100, C.SLIPPAGE_PCT / 100
    stop_dist = C.ATR_STOP_MULT * f["atr"]
    stop_dist = min(max(stop_dist, entry * C.MIN_STOP_PCT / 100), entry * C.MAX_STOP_PCT / 100)
    stop = entry - stop_dist
    t = now_ms()
    feats = {k: v for k, v in f.items() if k not in ("symbol", "close", "atr")}
    tr = dict(
        id=f"{f['symbol']}-{t}", symbol=f["symbol"], base=base, setup=f["setup"],
        score=f["score"], grade=grade(f["score"]), notified=notified, real=False,
        entry=entry, stop0=stop, stop=stop, t1=entry + C.T1_R * stop_dist,
        trail=C.TRAIL_ATR_MULT * f["atr"], peak=entry, trough=entry,
        opened=t, last_check=t - (t % Q15_MS),
        qty=C.VIRTUAL_STAKE * (1 - fee) / (entry * (1 + slip)),
        remaining=1.0, realized=0.0, stage=0, status="open",
        btc_entry=btc_price, f=feats,
    )
    state["trades"].append(tr)
    return tr


def update_trade(tr, btc_price):
    """Açık işlemi 15 dakikalık mumlarla ilerletir. Olay listesi döndürür."""
    events = []
    ks = closed(klines(tr["symbol"], "15m", 1000, start=tr["last_check"]))
    R = tr["entry"] - tr["stop0"]
    for k in ks:
        if k["t"] < tr["last_check"]:
            continue
        tr["last_check"] = k["ct"] + 1
        # aynı mumda stop ve hedef birlikteyse kötüsünü varsay: önce stop
        if k["l"] <= tr["stop"]:
            fill = min(tr["stop"], k["o"])  # boşluklu düşüşte açılış fiyatından
            tr["trough"] = min(tr["trough"], k["l"])
            reason = "stop" if tr["stage"] == 0 else "takip_stop"
            close_trade(tr, fill, reason, k["ct"], btc_price)
            events.append(reason)
            break
        tr["peak"] = max(tr["peak"], k["h"])
        tr["trough"] = min(tr["trough"], k["l"])
        if tr["stage"] == 0 and k["h"] >= tr["t1"]:
            sell(tr, 0.5, tr["t1"])
            tr["stage"] = 1
            tr["stop"] = tr["entry"]
            events.append("t1")
        if tr["stage"] == 1:
            tr["stop"] = max(tr["stop"], tr["peak"] - tr["trail"])
        if k["ct"] - tr["opened"] >= C.MAX_HOLD_HOURS * HOUR_MS:
            close_trade(tr, k["c"], "sure", k["ct"], btc_price)
            events.append("sure")
            break
    tr["mfe_r"] = round((tr["peak"] - tr["entry"]) / R, 2)
    tr["mae_r"] = round((tr["entry"] - tr["trough"]) / R, 2)
    return events


REASON = {"stop": "Stop", "takip_stop": "Takip eden stop", "sure": "Süre doldu"}


def event_message(tr, ev):
    star = " ⭐" if tr.get("real") else ""
    if ev == "t1":
        return (f"🎯 <b>{tr['base']}</b>{star} Hedef 1'e ulaştı ({fp(tr['t1'])} $).\n"
                f"Yarısını sat. Kalan yarı için stop artık giriş fiyatında: {fp(tr['entry'])} $.\n"
                f"Sonrasında stop, zirveden {fp(tr['trail'])} $ geriden takip edecek.")
    return (f"{'🏁' if tr['pnl'] > 0 else '🛑'} <b>{tr['base']}</b>{star} kapandı — "
            f"{REASON.get(ev, ev)} ({fp(tr['exit'])} $)\n"
            f"Sonuç: <b>{rfmt(tr['r'])}</b> | {C.VIRTUAL_STAKE:.0f} $ → {tr['realized']:.2f} $")


# ================================================================== mesajlar
def signal_message(tr):
    R = tr["entry"] - tr["stop0"]
    f = tr["f"]
    strong = tr["score"] >= C.STRONG_SCORE
    head = "🔥 <b>GÜÇLÜ FIRSAT</b>\n" if strong else ""
    kind = "Kırılım" if tr["setup"] == "KIRILIM" else "Geri çekilmeden dönüş"
    ok = lambda b: "✅" if b else "❌"
    return (
        f"{head}🟢 <b>{tr['base']}/USDT</b> — {kind}\n"
        f"Puan: <b>{tr['score']}/100 ({tr['grade']})</b>\n\n"
        f"Giriş: {fp(tr['entry'])} $\n"
        f"🛑 Stop: {fp(tr['stop0'])} $ (−%{R / tr['entry'] * 100:.1f})\n"
        f"🎯 Hedef 1: {fp(tr['t1'])} $ (+%{C.T1_R * R / tr['entry'] * 100:.1f}) → yarısını sat\n"
        f"Kalan yarı: takip eden stop ile\n\n"
        f"{ok(f['trend_4h'])} 4s trend  {ok(f['trend_1d'])} Günlük trend  {ok(f['btc_trend_1d'])} BTC trend\n"
        f"BTC'ye göre 7g: {pct(f['rs_btc_7d'])} | RSI {f['rsi']:.0f} | ADX {f['adx']:.0f} | Hacim {f['rvol']:.1f}x\n"
        f"📈 <a href=\"{tv_link(tr['symbol'])}\">TradingView grafiği</a>\n"
        f"<i>Gerçekten alırsan: /aldim {tr['base']}</i>"
    )


def stats(trades):
    if not trades:
        return None
    rs = [t["r"] for t in trades]
    wins = [r for r in rs if r > 0]
    return dict(n=len(rs), win=len(wins) / len(rs) * 100, avg=sum(rs) / len(rs), total=sum(rs))


def status_text(state, prices):
    opens = [t for t in state["trades"] if t["status"] == "open"]
    if not opens:
        return "📭 Açık sanal işlem yok."
    lines = [f"📊 <b>Açık işlemler ({len(opens)})</b>"]
    tot = 0.0
    for tr in sorted(opens, key=lambda t: -t["score"])[:25]:
        p = prices.get(tr["symbol"], tr["entry"])
        r_now = (value_now(tr, p) - C.VIRTUAL_STAKE) / stake_risk(tr)
        tot += r_now
        h = (now_ms() - tr["opened"]) / HOUR_MS
        tag = " 🎯" if tr["stage"] == 1 else ""
        star = " ⭐" if tr.get("real") else ""
        lines.append(f"• <b>{tr['base']}</b> [{tr['grade']}]{tag}{star}: {rfmt(r_now)} ({h:.0f} sa)")
    lines.append(f"\nAçık işlemlerin toplamı: <b>{rfmt(tot)}</b>")
    return "\n".join(lines)


def report_text(state, days=None):
    cut = now_ms() - days * 24 * HOUR_MS if days else 0
    done = [t for t in state["trades"] if t["status"] == "closed" and t["closed"] >= cut]
    title = f"Son {days} gün" if days else "Tüm zamanlar"
    if not done:
        return f"📈 <b>{title}</b>\nHenüz kapanmış sanal işlem yok."
    s = stats(done)
    fee = C.FEE_PCT / 100
    btc_r = sum((C.VIRTUAL_STAKE * (1 - fee) ** 2 * t["btc_exit"] / t["btc_entry"] - C.VIRTUAL_STAKE)
                / stake_risk(t) for t in done)
    verdict = "✅ Sistem BTC'yi tutmaktan iyi." if s["total"] > btc_r else "⚠️ Sadece BTC tutmak daha iyiydi."
    eq = peak = dd = 0.0
    for t in sorted(done, key=lambda t: t["closed"]):
        eq += t["r"]
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    lines = [
        f"📈 <b>{title} — Sanal işlem raporu</b>",
        f"Kapanan: {s['n']} | Kazanan: %{s['win']:.0f}",
        f"Toplam: <b>{rfmt(s['total'])}</b> | İşlem başına: {rfmt(s['avg'])}",
        f"Aynı işlemlerde BTC tutsaydın: {rfmt(btc_r)}",
        verdict,
        f"En büyük düşüş: {rfmt(-dd)} (zirveden en derin geri çekilme)",
    ]
    for g in ("A", "B", "C"):
        sg = stats([t for t in done if t["grade"] == g])
        if sg:
            lines.append(f"  {g}: {sg['n']} işlem, %{sg['win']:.0f} kazanan, ort. {rfmt(sg['avg'])}")
    real = [t for t in done if t.get("real")]
    if real:
        lines.append(f"⭐ İşaretlediğin işlemlerin sanal sonucu ({len(real)}): {rfmt(sum(t['r'] for t in real))}")
    lines.append(f"\n<i>1R ≈ {C.VIRTUAL_STAKE:.0f} $'lık işlemde stop olunca kaybedilen tutar.</i>")
    return "\n".join(lines)


def analysis_text(state):
    done = [t for t in state["trades"] if t["status"] == "closed"]
    if len(done) < 10:
        return f"🔬 Analiz için en az 10 kapanmış işlem gerekiyor (şu an {len(done)})."
    groups = [
        ("Kurulum", lambda t: "Kırılım" if t["setup"] == "KIRILIM" else "Geri çekilme"),
        ("Not", lambda t: t["grade"]),
        ("4s trend", lambda t: "var" if t["f"]["trend_4h"] else "yok"),
        ("Günlük trend", lambda t: "var" if t["f"]["trend_1d"] else "yok"),
        ("BTC trendi", lambda t: "yukarı" if t["f"]["btc_trend_1d"] else "aşağı"),
        ("BTC'ye göre güç", lambda t: "güçlü" if t["f"]["rs_btc_7d"] > 0 else "zayıf"),
        ("ADX (trend gücü)", lambda t: "25 ve üstü" if t["f"]["adx"] >= 25 else "25 altı"),
        ("Hacim", lambda t: "2x ve üstü" if t["f"]["rvol"] >= 2 else "2x altı"),
    ]
    lines = [f"🔬 <b>Neyin işe yaradığı ({len(done)} işlem)</b>", "<i>grup: işlem sayısı | kazanan % | ort. R</i>"]
    for name, key in groups:
        buckets = {}
        for t in done:
            buckets.setdefault(key(t), []).append(t)
        parts = []
        for k, v in sorted(buckets.items()):
            s = stats(v)
            parts.append(f"{k}: {s['n']} | %{s['win']:.0f} | {rfmt(s['avg'])}")
        lines.append(f"\n<b>{name}</b>\n" + "\n".join(parts))
    lines.append("\n<i>30'dan az işlemli gruplar henüz güvenilir değil.</i>")
    return "\n".join(lines)


def daily_text(state, day_start):
    new = [t for t in state["trades"] if t["opened"] >= day_start]
    done = [t for t in state["trades"] if t["status"] == "closed" and t["closed"] >= day_start]
    opens = [t for t in state["trades"] if t["status"] == "open"]
    g = {x: sum(1 for t in new if t["grade"] == x) for x in "ABC"}
    lines = [f"🌙 <b>Günlük özet</b>",
             f"Yeni sinyal: {len(new)} (A:{g['A']} B:{g['B']} C:{g['C']}) | Açık: {len(opens)}"]
    if done:
        s = stats(done)
        lines.append(f"Bugün kapanan: {s['n']} işlem, toplam <b>{rfmt(s['total'])}</b>")
        for t in sorted(done, key=lambda t: -t["r"])[:8]:
            lines.append(f"• {t['base']} [{t['grade']}] {rfmt(t['r'])} — {REASON.get(t['reason'], t['reason'])}")
    allc = stats([t for t in state["trades"] if t["status"] == "closed"])
    if allc:
        lines.append(f"\nBaşından beri: {allc['n']} işlem, %{allc['win']:.0f} kazanan, toplam {rfmt(allc['total'])}")
    return "\n".join(lines)


HELP = (
    "🤖 <b>Kripto Tarayıcı v2</b>\n"
    "Her 15 dakikada Binance'i tarar. Her sinyali puanlar, sanal olarak takip eder\n"
    "ve sonucunu öğrenme verisi olarak kaydeder.\n\n"
    "/durum — açık sanal işlemler\n"
    "/hafta — son 7 günün sonucu\n"
    "/rapor — tüm zamanların sonucu\n"
    "/analiz — hangi özellikler işe yarıyor\n"
    "/aldim XYZ — o işlemi gerçekten aldığını işaretle (anlık bildirim alırsın)\n"
    "/yardim — bu mesaj\n\n"
    "<i>Komutlar bir sonraki taramada (en geç ~15 dk) cevaplanır.</i>"
)


def handle_commands(state, prices):
    res = tg("getUpdates", offset=state.get("tg_offset", 0), timeout=0)
    for u in res.get("result", []):
        state["tg_offset"] = u["update_id"] + 1
        m = u.get("message") or {}
        if str(m.get("chat", {}).get("id")) != TG_CHAT:
            continue
        parts = (m.get("text") or "").strip().split()
        if not parts:
            continue
        cmd = parts[0].split("@")[0].lower()
        if cmd == "/durum":
            send(status_text(state, prices))
        elif cmd == "/rapor":
            send(report_text(state))
        elif cmd == "/hafta":
            send(report_text(state, 7))
        elif cmd == "/analiz":
            send(analysis_text(state))
        elif cmd == "/aldim":
            if len(parts) < 2:
                send("Kullanım: /aldim XYZ")
                continue
            base = parts[1].upper().replace("USDT", "")
            hits = [t for t in state["trades"] if t["status"] == "open" and t["base"] == base]
            if hits:
                hits[-1]["real"] = True
                send(f"⭐ {base} gerçek işlem olarak işaretlendi. Hedef ve stop anlarında anlık mesaj alacaksın.")
            else:
                send(f"{base} için açık sanal işlem bulamadım.")
        elif cmd in ("/start", "/yardim", "/help"):
            send(HELP)


# ================================================================== ana akış
def run(state):
    if not TG_TOKEN or not TG_CHAT:
        raise RuntimeError("Telegram bilgileri eksik: GitHub'da TELEGRAM_TOKEN ve "
                           "TELEGRAM_CHAT_ID secret'larını ekle (Kurulum Adım 4).")
    if state.get("version") != VERSION:
        old = dict(state)
        state.clear()
        state.update(migrate(old))
        send("🚀 <b>Kripto Tarayıcı v2 aktif.</b>\n\n" + HELP)

    syms = universe()
    tick = tickers()
    prices = {s: float(t["lastPrice"]) for s, t in tick.items()}
    btc = btc_context()

    # 1) açık işlemleri güncelle (anlık mesaj sadece gerçek işlemler için)
    for tr in [t for t in state["trades"] if t["status"] == "open"]:
        try:
            for ev in update_trade(tr, btc["price"]):
                if tr.get("real"):
                    send(event_message(tr, ev))
        except Exception as e:
            print("Güncelleme hatası", tr["symbol"], e)

    # 2) komutlar
    handle_commands(state, prices)

    # 3) yeni sinyaller
    open_syms = {t["symbol"] for t in state["trades"] if t["status"] == "open"}
    cooldown = state.setdefault("last_signal", {})
    t0 = now_ms()
    candidates = []
    for s in syms:
        t = tick.get(s)
        if not t or s in open_syms:
            continue
        if float(t["quoteVolume"]) < C.MIN_QUOTE_VOLUME_24H:
            continue
        if float(t["priceChangePercent"]) > C.MAX_CHANGE_24H:
            continue
        if t0 - cooldown.get(s, 0) < C.COOLDOWN_HOURS * HOUR_MS:
            continue
        candidates.append(s)

    found = []
    if btc["ok"] and len(open_syms) < C.MAX_OPEN_TRADES:
        def job(s):
            try:
                return analyze(s, btc, float(tick[s]["quoteVolume"]))
            except Exception as e:
                print("Analiz hatası", s, e)
                return None
        with ThreadPoolExecutor(max_workers=8) as ex:
            found = [r for r in ex.map(job, candidates) if r]
        for f in found:
            f["score"] = score(f)
        found.sort(key=lambda x: x["score"], reverse=True)
        room = C.MAX_OPEN_TRADES - len(open_syms)
        notified = 0
        for f in found[:room]:
            want = f["score"] >= C.NOTIFY_MIN_SCORE and (
                notified < C.MAX_NOTIFY_PER_RUN or f["score"] >= C.STRONG_SCORE)
            tr = open_trade(state, f, syms[f["symbol"]], prices.get(f["symbol"], f["close"]),
                            btc["price"], want)
            cooldown[f["symbol"]] = t0
            if want:
                send(signal_message(tr))
                notified += 1
    if not btc["ok"] and not state.get("btc_block_notified"):
        send(f"🔒 BTC sert düşüşte (4s {pct(btc['ch4'])}, 24s {pct(btc['ch24'])}). Yeni sinyaller durduruldu.")
        state["btc_block_notified"] = True
    elif btc["ok"] and state.get("btc_block_notified"):
        send("🔓 BTC toparlandı, tarama yeniden açık.")
        state["btc_block_notified"] = False

    # 4) günlük özet ve haftalık rapor
    ln = local_now()
    today = ln.strftime("%Y-%m-%d")
    if ln.hour >= C.DAILY_SUMMARY_HOUR and state.get("last_daily") != today:
        day_start = int(ln.replace(hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000)
        send(daily_text(state, day_start))
        state["last_daily"] = today
        week = ln.strftime("%G-W%V")
        if ln.weekday() == C.WEEKLY_REPORT_DAY and state.get("last_weekly") != week:
            send(report_text(state, 7) + "\n\n" + analysis_text(state))
            state["last_weekly"] = week

    state["last_signal"] = {s: v for s, v in cooldown.items() if t0 - v < C.COOLDOWN_HOURS * HOUR_MS}
    state["last_run"] = ln.strftime("%Y-%m-%d %H:%M")
    state.pop("last_error", None)
    print(f"v2 tarandı: {len(candidates)} aday, {len(found)} sinyal, "
          f"{len(open_syms)} açık, BTC {'açık' if btc['ok'] else 'kapalı'}")


if __name__ == "__main__":
    state = load_state()
    code = 0
    try:
        run(state)
    except Exception as e:
        traceback.print_exc()
        msg = str(e)[:300]
        if state.get("last_error") != msg:
            send(f"⚠️ Tarayıcı hatası:\n<code>{html.escape(msg)}</code>")
            state["last_error"] = msg
        code = 1
    finally:
        save_state(state)
    sys.exit(code)
