"""
Kripto Tarayıcı — v1
Binance USDT çiftlerini tarar, hacimli kırılımları bulur, Telegram'a sinyal gönderir
ve her sinyali 20 $'lık sanal işlem olarak takip eder.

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

BASE = "https://data-api.binance.vision"  # Sadece piyasa verisi, anahtar gerektirmez
HERE = os.path.dirname(os.path.abspath(__file__))
STATE_PATH = os.path.join(HERE, "state", "state.json")
TG_TOKEN = os.environ.get("TELEGRAM_TOKEN", "").strip()
TG_CHAT = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
HOUR_MS = 3_600_000
Q15_MS = 900_000

session = requests.Session()


# ------------------------------------------------------------------ yardımcılar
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


def ema(values, n):
    k = 2 / (n + 1)
    e = sum(values[:n]) / n
    for v in values[n:]:
        e = v * k + e * (1 - k)
    return e


def fp(p):
    """Fiyatı okunur biçimde yaz."""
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


def tv_link(symbol):
    return f"https://www.tradingview.com/chart/?symbol=BINANCE:{symbol}"


# ------------------------------------------------------------------ Telegram
def tg(method, **params):
    if not TG_TOKEN:
        print(f"[telegram yok] {method}: {params.get('text', '')[:300]}")
        return {}
    try:
        r = requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/{method}",
                          json=params, timeout=20)
        return r.json()
    except requests.RequestException as e:
        print("Telegram hatası:", e)
        return {}


def send(text):
    tg("sendMessage", chat_id=TG_CHAT, text=text, parse_mode="HTML",
       disable_web_page_preview=True)


# ------------------------------------------------------------------ durum
def load_state():
    if os.path.exists(STATE_PATH):
        with open(STATE_PATH, encoding="utf-8") as f:
            return json.load(f)
    return {}


def save_state(state):
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)
    os.replace(tmp, STATE_PATH)


# ------------------------------------------------------------------ piyasa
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


def btc_regime():
    ks = closed(klines("BTCUSDT", "1h", 30))
    last = ks[-1]["c"]
    ch4 = (last / ks[-5]["c"] - 1) * 100
    ch24 = (last / ks[-25]["c"] - 1) * 100
    ok = ch4 > C.BTC_BLOCK_4H and ch24 > C.BTC_BLOCK_24H
    return ok, last, ch4, ch24


def analyze(symbol):
    need = max(C.VOLUME_LOOKBACK, C.BREAKOUT_LOOKBACK, C.EMA_TREND) + 5
    ks = closed(klines(symbol, C.INTERVAL, need + 2))
    if len(ks) < need:
        return None
    last, prev = ks[-1], ks[:-1]

    avg_vol = sum(k["qv"] for k in prev[-C.VOLUME_LOOKBACK:]) / C.VOLUME_LOOKBACK
    if avg_vol <= 0:
        return None
    vr = last["qv"] / avg_vol
    if vr < C.VOLUME_SPIKE:
        return None

    hh = max(k["h"] for k in prev[-C.BREAKOUT_LOOKBACK:])
    if last["c"] <= hh:
        return None

    gain = (last["c"] / last["o"] - 1) * 100
    if not (C.MIN_CANDLE_GAIN <= gain <= C.MAX_CANDLE_GAIN):
        return None

    rng = last["h"] - last["l"]
    if rng <= 0 or (last["c"] - last["l"]) / rng < C.MIN_CLOSE_POSITION:
        return None

    if last["c"] <= ema([k["c"] for k in ks], C.EMA_TREND):
        return None

    ch24 = (last["c"] / ks[-25]["c"] - 1) * 100
    if ch24 > C.MAX_CHANGE_24H:
        return None

    return dict(symbol=symbol, close=last["c"], vr=vr, gain=gain, ch24=ch24,
                breakout=hh, score=vr * (1 + gain / 100))


# ------------------------------------------------------------------ sanal işlemler
def trade_value(tr, price):
    """İşlemin şu anki değeri (satılsa eline geçecek $)."""
    fee = C.FEE_PCT / 100
    return tr["realized"] + tr["qty"] * tr["remaining"] * price * (1 - fee)


def sell(tr, portion, price):
    fee = C.FEE_PCT / 100
    tr["realized"] += tr["qty"] * portion * price * (1 - fee)
    tr["remaining"] = round(tr["remaining"] - portion, 6)


def close_trade(tr, price, reason, t, btc_price):
    sell(tr, tr["remaining"], price)
    tr["status"] = "closed"
    tr["reason"] = reason
    tr["closed"] = t
    tr["exit"] = price
    tr["btc_exit"] = btc_price
    tr["pnl"] = tr["realized"] - C.VIRTUAL_STAKE


def open_trade(state, sig, base, entry, btc_price):
    fee = C.FEE_PCT / 100
    t = now_ms()
    tr = dict(
        id=f"{sig['symbol']}-{t}", symbol=sig["symbol"], base=base,
        entry=entry, t1=entry * (1 + C.TARGET1_PCT / 100),
        t2=entry * (1 + C.TARGET2_PCT / 100), stop=entry * (1 - C.STOP_PCT / 100),
        opened=t, last_check=t - (t % Q15_MS), qty=C.VIRTUAL_STAKE * (1 - fee) / entry,
        remaining=1.0, realized=0.0, stage=0, status="open", real=False,
        btc_entry=btc_price, vr=round(sig["vr"], 2), gain=round(sig["gain"], 2),
    )
    state.setdefault("trades", []).append(tr)
    return tr


def update_trade(tr, btc_price):
    """Açık işlemi 15 dakikalık mumlarla ilerletir. Olayları döndürür."""
    events = []
    ks = closed(klines(tr["symbol"], "15m", 1000, start=tr["last_check"]))
    max_ms = C.MAX_HOLD_HOURS * HOUR_MS
    for k in ks:
        if k["t"] < tr["last_check"]:
            continue
        tr["last_check"] = k["ct"] + 1
        if tr["stage"] == 0:
            if k["l"] <= tr["stop"]:  # aynı mumda ikisi de olduysa kötüsünü varsay
                close_trade(tr, tr["stop"], "stop", k["ct"], btc_price)
                events.append("stop")
                break
            if k["h"] >= tr["t1"]:
                sell(tr, 0.5, tr["t1"])
                tr["stage"] = 1
                tr["stop"] = tr["entry"]  # stop başa baş noktasına
                events.append("t1")
                if k["h"] >= tr["t2"]:
                    close_trade(tr, tr["t2"], "t2", k["ct"], btc_price)
                    events.append("t2")
                    break
                continue
        else:
            if k["l"] <= tr["stop"]:
                close_trade(tr, tr["stop"], "basabas", k["ct"], btc_price)
                events.append("basabas")
                break
            if k["h"] >= tr["t2"]:
                close_trade(tr, tr["t2"], "t2", k["ct"], btc_price)
                events.append("t2")
                break
        if k["ct"] - tr["opened"] >= max_ms:
            close_trade(tr, k["c"], "sure", k["ct"], btc_price)
            events.append("sure")
            break
    return events


EVENT_TEXT = {
    "t1": "🎯 <b>{base}</b> Hedef 1'e ulaştı ({t1} $). Yarısı satıldı, stop giriş fiyatına çekildi.",
    "t2": "🏁 <b>{base}</b> Hedef 2'ye ulaştı ({t2} $). İşlem kapandı: <b>{pnl}</b>",
    "stop": "🛑 <b>{base}</b> stop oldu ({stop} $). İşlem kapandı: <b>{pnl}</b>",
    "basabas": "⚖️ <b>{base}</b> başa baş noktasından kapandı. Sonuç: <b>{pnl}</b>",
    "sure": "⏱ <b>{base}</b> {h} saatte sonuçlanmadı, kapatıldı. Sonuç: <b>{pnl}</b>",
}


def event_message(tr, ev):
    pnl = tr.get("pnl")
    pnl_txt = f"{C.VIRTUAL_STAKE:.0f} $ → {tr['realized']:.2f} $ ({usd(pnl)})" if pnl is not None else ""
    star = " ⭐ gerçek işlem" if tr.get("real") else ""
    return EVENT_TEXT[ev].format(
        base=tr["base"], t1=fp(tr["t1"]), t2=fp(tr["t2"]), stop=fp(tr["stop"]),
        pnl=pnl_txt, h=C.MAX_HOLD_HOURS) + star


# ------------------------------------------------------------------ mesajlar
def signal_message(sig, base, entry):
    t1 = entry * (1 + C.TARGET1_PCT / 100)
    t2 = entry * (1 + C.TARGET2_PCT / 100)
    st = entry * (1 - C.STOP_PCT / 100)
    rr = (C.TARGET1_PCT * 0.5 + C.TARGET2_PCT * 0.5) / C.STOP_PCT
    return (
        f"🟢 <b>{base}/USDT</b> — Kırılım + {sig['vr']:.1f}x hacim\n"
        f"Giriş: {fp(entry)} – {fp(entry * 1.01)} $\n"
        f"🎯 Hedef 1: {fp(t1)} $ (+%{C.TARGET1_PCT:.0f}) → yarısını sat\n"
        f"🎯 Hedef 2: {fp(t2)} $ (+%{C.TARGET2_PCT:.0f})\n"
        f"🛑 Stop: {fp(st)} $ (−%{C.STOP_PCT:.0f})\n"
        f"Risk/Ödül ≈ 1 : {rr:.1f}\n"
        f"Mum: {pct(sig['gain'])} | 24s: {pct(sig['ch24'])}\n"
        f"📈 <a href=\"{tv_link(sig['symbol'])}\">TradingView grafiği</a>\n"
        f"🧪 Sanal işlem açıldı: {C.VIRTUAL_STAKE:.0f} $\n"
        f"<i>Gerçekten alırsan: /aldim {base}</i>"
    )


def status_text(state, prices):
    opens = [t for t in state.get("trades", []) if t["status"] == "open"]
    if not opens:
        return "📭 Açık sanal işlem yok."
    lines = ["📊 <b>Açık işlemler</b>"]
    total_in = total_now = 0.0
    for tr in opens:
        p = prices.get(tr["symbol"], tr["entry"])
        v = trade_value(tr, p)
        total_in += C.VIRTUAL_STAKE
        total_now += v
        h = (now_ms() - tr["opened"]) / HOUR_MS
        tag = " 🎯H1" if tr["stage"] == 1 else ""
        star = " ⭐" if tr.get("real") else ""
        lines.append(f"• <b>{tr['base']}</b>{tag}{star}: {fp(tr['entry'])} → {fp(p)} $ | "
                     f"{C.VIRTUAL_STAKE:.0f} $ → <b>{v:.2f} $</b> ({h:.0f} sa)")
    lines.append(f"\nToplam: {total_in:.0f} $ → <b>{total_now:.2f} $</b> ({usd(total_now - total_in)})")
    return "\n".join(lines)


def report_text(state, days=None):
    trades = state.get("trades", [])
    cut = now_ms() - days * 24 * HOUR_MS if days else 0
    done = [t for t in trades if t["status"] == "closed" and t["closed"] >= cut]
    title = f"Son {days} gün" if days else "Tüm zamanlar"
    if not done:
        return f"📈 <b>{title}</b>\nHenüz kapanmış sanal işlem yok."
    fee = C.FEE_PCT / 100
    wins = [t for t in done if t["pnl"] > 0]
    pnl = sum(t["pnl"] for t in done)
    btc = sum(C.VIRTUAL_STAKE * (1 - fee) ** 2 * (t["btc_exit"] / t["btc_entry"]) - C.VIRTUAL_STAKE
              for t in done)
    best = max(done, key=lambda t: t["pnl"])
    worst = min(done, key=lambda t: t["pnl"])
    reasons = {}
    for t in done:
        reasons[t["reason"]] = reasons.get(t["reason"], 0) + 1
    names = {"t2": "Hedef 2", "stop": "Stop", "basabas": "Başa baş", "sure": "Süre doldu"}
    reason_txt = ", ".join(f"{names.get(k, k)}: {v}" for k, v in reasons.items())
    verdict = "✅ Sistem BTC'yi tutmaktan iyi." if pnl > btc else "⚠️ Sadece BTC tutmak daha iyiydi."
    real = [t for t in done if t.get("real")]
    real_txt = (f"\n⭐ Gerçek işlemlerin ({len(real)}): {usd(sum(t['pnl'] for t in real))}"
                if real else "")
    return (
        f"📈 <b>{title} — Sanal işlem raporu</b>\n"
        f"Kapanan işlem: {len(done)} | Kazanan: {len(wins)} (%{100 * len(wins) / len(done):.0f})\n"
        f"Yatırılan: {len(done) * C.VIRTUAL_STAKE:.0f} $ → Sonuç: <b>{usd(pnl)}</b>\n"
        f"Aynı paralarla BTC tutsaydın: {usd(btc)}\n"
        f"{verdict}\n"
        f"Sonuçlar: {reason_txt}\n"
        f"En iyi: {best['base']} {usd(best['pnl'])} | En kötü: {worst['base']} {usd(worst['pnl'])}"
        f"{real_txt}"
    )


HELP = (
    "🤖 <b>Kripto Tarayıcı</b>\n"
    "Her 15 dakikada Binance USDT çiftlerini tarar.\n\n"
    "/durum — açık sanal işlemler\n"
    "/rapor — tüm zamanların sonucu\n"
    "/hafta — son 7 günün sonucu\n"
    "/aldim XYZ — o işlemi gerçekten aldığını işaretle\n"
    "/yardim — bu mesaj\n\n"
    "<i>Komutlar bir sonraki taramada (en geç ~15 dk) cevaplanır.</i>"
)


def handle_commands(state, prices):
    res = tg("getUpdates", offset=state.get("tg_offset", 0), timeout=0)
    for u in res.get("result", []):
        state["tg_offset"] = u["update_id"] + 1
        m = u.get("message") or {}
        if str(m.get("chat", {}).get("id")) != TG_CHAT:
            continue  # başkası yazdıysa yok say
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
        elif cmd == "/aldim":
            if len(parts) < 2:
                send("Kullanım: /aldim XYZ")
                continue
            base = parts[1].upper().replace("USDT", "")
            hits = [t for t in state.get("trades", []) if t["status"] == "open" and t["base"] == base]
            if hits:
                hits[-1]["real"] = True
                send(f"⭐ {base} gerçek işlem olarak işaretlendi.")
            else:
                send(f"{base} için açık sanal işlem bulamadım.")
        elif cmd in ("/start", "/yardim", "/help"):
            send(HELP)


# ------------------------------------------------------------------ ana akış
def run(state):
    if not TG_CHAT and TG_TOKEN:
        raise RuntimeError("TELEGRAM_CHAT_ID tanımlı değil.")
    if not state.get("welcomed"):
        send("✅ <b>Kripto Tarayıcı aktif.</b>\n\n" + HELP)
        state["welcomed"] = True

    syms = universe()
    tick = tickers()
    prices = {s: float(t["lastPrice"]) for s, t in tick.items()}
    btc_ok, btc_price, btc4, btc24 = btc_regime()

    # 1) açık işlemleri güncelle
    for tr in [t for t in state.get("trades", []) if t["status"] == "open"]:
        try:
            for ev in update_trade(tr, btc_price):
                send(event_message(tr, ev))
        except Exception as e:  # tek coin hatası sistemi durdurmasın
            print("Güncelleme hatası", tr["symbol"], e)

    # 2) komutlar
    handle_commands(state, prices)

    # 3) yeni sinyaller
    open_syms = {t["symbol"] for t in state.get("trades", []) if t["status"] == "open"}
    n_open = len(open_syms)
    cooldown = state.setdefault("last_signal", {})
    t0 = now_ms()
    candidates = []
    for s, base in syms.items():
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

    signals = []
    if btc_ok and n_open < C.MAX_OPEN_TRADES:
        with ThreadPoolExecutor(max_workers=8) as ex:
            for r in ex.map(lambda s: _safe_analyze(s), candidates):
                if r:
                    signals.append(r)
        signals.sort(key=lambda x: x["score"], reverse=True)
        room = min(C.MAX_SIGNALS_PER_RUN, C.MAX_OPEN_TRADES - n_open)
        for sig in signals[:room]:
            base = syms[sig["symbol"]]
            entry = prices.get(sig["symbol"], sig["close"])
            open_trade(state, sig, base, entry, btc_price)
            cooldown[sig["symbol"]] = t0
            send(signal_message(sig, base, entry))
    elif not btc_ok and not state.get("btc_block_notified"):
        send(f"🔒 BTC düşüşte (4s {pct(btc4)}, 24s {pct(btc24)}). Yeni sinyaller durduruldu.")
        state["btc_block_notified"] = True
    if btc_ok and state.get("btc_block_notified"):
        send("🔓 BTC toparlandı, sinyal taraması yeniden açık.")
        state["btc_block_notified"] = False

    # 4) haftalık rapor
    local = datetime.now(ZoneInfo(C.TIMEZONE))
    week = local.strftime("%G-W%V")
    if (local.weekday() == C.WEEKLY_REPORT_DAY and local.hour >= C.WEEKLY_REPORT_HOUR
            and state.get("last_weekly") != week):
        send(report_text(state, 7) + "\n\n" + report_text(state))
        state["last_weekly"] = week

    # eski cooldown kayıtlarını temizle
    state["last_signal"] = {s: v for s, v in cooldown.items()
                            if t0 - v < C.COOLDOWN_HOURS * HOUR_MS}
    state["last_run"] = local.strftime("%Y-%m-%d %H:%M")
    state.pop("last_error", None)
    print(f"Tarandı: {len(candidates)} aday, {len(signals)} sinyal, "
          f"{n_open} açık işlem, BTC {'açık' if btc_ok else 'kapalı'}")


def _safe_analyze(s):
    try:
        return analyze(s)
    except Exception as e:
        print("Analiz hatası", s, e)
        return None


if __name__ == "__main__":
    state = load_state()
    code = 0
    try:
        run(state)
    except Exception as e:
        traceback.print_exc()
        msg = str(e)[:300]
        if state.get("last_error") != msg:  # aynı hatayı tekrar tekrar gönderme
            send(f"⚠️ Tarayıcı hatası:\n<code>{html.escape(msg)}</code>")
            state["last_error"] = msg
        code = 1
    finally:
        save_state(state)  # hata olsa bile açılan işlemler kaybolmasın
    sys.exit(code)
