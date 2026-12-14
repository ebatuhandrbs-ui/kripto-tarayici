# ============================================================
#  KRİPTO TARAYICI v2 — AYARLAR
#  Stratejiyi değiştirmek için sadece bu dosyayı düzenlemen yeterli.
# ============================================================

# --- Bildirim modu ---
# Keşif aşamasında düşük tut: sistem bulduğu çoğu fırsatı yazar, hepsini kaydeder.
# Veri biriktikçe yükselt (örn. 60): sadece güçlü fırsatlar gelir. Kayıt yine de tümü için sürer.
NOTIFY_MIN_SCORE = 30           # Bu puanın altındaki sinyaller sadece kaydedilir, mesaj gelmez
STRONG_SCORE = 75               # Bu puan ve üstü "🔥 Güçlü fırsat" olarak işaretlenir
MAX_NOTIFY_PER_RUN = 4          # Bir taramada en fazla kaç sinyal mesajı (en yüksek puanlılar)

# --- Tarama ---
QUOTE = "USDT"
MIN_QUOTE_VOLUME_24H = 3_000_000  # 24s hacmi bundan düşük coinler taranmaz (pompa ve satamama riski)
MAX_CHANGE_24H = 30.0           # Son 24 saatte %30'dan fazla yükselmişse atla (geç kalınmış)
MAX_CANDLE_GAIN = 12.0          # Sinyal mumu %12'den fazla sıçramışsa atla (tuzak riski)

# --- Kurulum tipleri ---
# KIRILIM: son 24 saatin zirvesi hacimle yukarı kırıldı
BREAKOUT_LOOKBACK = 24
BREAKOUT_MIN_RVOL = 1.5         # Hacim, 48 saatlik ortalamanın en az 1,5 katı
# GERI_CEKILME: yükseliş trendinde fiyat EMA20'ye geri çekildi ve oradan döndü
PULLBACK_RSI_MIN = 40
PULLBACK_RSI_MAX = 60

# --- Bitcoin acil fren ---
BTC_BLOCK_4H = -2.5             # BTC son 4 saatte %2,5'ten fazla düştüyse yeni sinyal yok
BTC_BLOCK_24H = -6.0            # BTC son 24 saatte %6'dan fazla düştüyse yeni sinyal yok

# --- İşlem planı (R tabanlı) ---
# R = giriş ile stop arasındaki mesafe. Stop oluşursa kayıp 1R'dir.
ATR_STOP_MULT = 2.0             # Stop = giriş − 2 × ATR (1 saatlik)
MIN_STOP_PCT = 3.0              # Stop girişten en az %3 uzakta
MAX_STOP_PCT = 12.0             # Stop girişten en fazla %12 uzakta
T1_R = 1.5                      # Hedef 1 = giriş + 1,5R → yarısını sat, stop başa başa
TRAIL_ATR_MULT = 2.5            # Kalan yarı: zirveden 2,5 × ATR geride takip eden stop
MAX_HOLD_HOURS = 120            # 5 gün içinde kapanmazsa sanal işlem kapanır

# --- Sanal işlem defteri ---
VIRTUAL_STAKE = 20.0            # Her sinyale sanal olarak yatırılan miktar ($)
FEE_PCT = 0.1                   # Alış ve satışta komisyon (%)
SLIPPAGE_PCT = 0.2              # Gerçekçilik payı: alışta ve satışta fiyat bu kadar aleyhine (%)

# --- Sınırlar ---
COOLDOWN_HOURS = 24             # Aynı coin için 24 saat içinde ikinci sinyal yok
MAX_OPEN_TRADES = 40            # Aynı anda en fazla 40 açık sanal işlem (veri toplamak için geniş)

# --- Raporlar ---
TIMEZONE = "Europe/Istanbul"
DAILY_SUMMARY_HOUR = 21         # Her akşam 21:00'den sonra günlük özet
WEEKLY_REPORT_DAY = 6           # 0=Pazartesi ... 6=Pazar

# Taranmayacak coinler (stabil coinler, fiat, altın tokenleri)
EXCLUDED_BASES = {
    "USDC", "FDUSD", "TUSD", "USDP", "DAI", "BUSD", "USDD", "PYUSD", "USDE",
    "EUR", "EURI", "AEUR", "TRY", "BRL", "GBP", "PAXG", "XAUT", "XUSD", "USD1", "RLUSD",
}
