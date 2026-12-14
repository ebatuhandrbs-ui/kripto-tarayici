# ============================================================
#  KRİPTO TARAYICI — AYARLAR
#  Stratejiyi değiştirmek için sadece bu dosyayı düzenlemen yeterli.
# ============================================================

# --- Tarama ---
INTERVAL = "1h"                 # Grafik zaman dilimi (1 saatlik mumlar)
QUOTE = "USDT"                  # Sadece USDT çiftleri taranır
MIN_QUOTE_VOLUME_24H = 500_000  # 24 saatlik hacmi bundan düşük coinler elenir (satamama riski)
MAX_CHANGE_24H = 25.0           # Son 24 saatte %25'ten fazla yükselmişse atla (geç kalınmış pompa)

# --- Sinyal koşulları ---
VOLUME_SPIKE = 3.0              # Son mumun hacmi, ortalamanın en az 3 katı olmalı
VOLUME_LOOKBACK = 48            # Hacim ortalaması için bakılan mum sayısı (48 saat)
BREAKOUT_LOOKBACK = 24          # Son 24 saatin en yükseğini yukarı kırmalı
EMA_TREND = 50                  # Fiyat 50 mumluk ortalamanın üstünde olmalı (yükseliş trendi)
MIN_CANDLE_GAIN = 1.0           # Sinyal mumu en az %1 yükselmiş olmalı
MAX_CANDLE_GAIN = 12.0          # Tek mumda %12'den fazla sıçrama = tuzak riski, atla
MIN_CLOSE_POSITION = 0.6        # Mum, aralığının üst %40'ında kapanmalı (uzun üst fitil = satış baskısı)

# --- Bitcoin piyasa filtresi ---
BTC_BLOCK_4H = -2.0             # BTC son 4 saatte %2'den fazla düştüyse yeni sinyal yok
BTC_BLOCK_24H = -5.0            # BTC son 24 saatte %5'ten fazla düştüyse yeni sinyal yok

# --- İşlem planı ---
TARGET1_PCT = 10.0              # Hedef 1: +%10 → yarısını sat, stop'u giriş fiyatına çek
TARGET2_PCT = 20.0              # Hedef 2: +%20 → kalanını sat
STOP_PCT = 6.0                  # Zarar-kes: -%6
MAX_HOLD_HOURS = 72             # 72 saat içinde sonuçlanmazsa sanal işlem kapanır

# --- Sanal işlem defteri ---
VIRTUAL_STAKE = 20.0            # Her sinyale sanal olarak yatırılan miktar ($)
FEE_PCT = 0.1                   # Alış ve satışta komisyon (%)

# --- Sınırlar ---
COOLDOWN_HOURS = 24             # Aynı coin için 24 saat içinde ikinci sinyal yok
MAX_SIGNALS_PER_RUN = 3         # Bir taramada en fazla 3 sinyal (en güçlüler)
MAX_OPEN_TRADES = 15            # Aynı anda en fazla 15 açık sanal işlem

# --- Rapor ---
TIMEZONE = "Europe/Istanbul"
WEEKLY_REPORT_DAY = 6           # 0=Pazartesi ... 6=Pazar
WEEKLY_REPORT_HOUR = 21         # Pazar 21:00'den sonra haftalık rapor

# Taranmayacak coinler (stabil coinler, fiat, altın tokenleri)
EXCLUDED_BASES = {
    "USDC", "FDUSD", "TUSD", "USDP", "DAI", "BUSD", "USDD", "PYUSD", "USDE",
    "EUR", "EURI", "AEUR", "TRY", "BRL", "GBP", "PAXG", "XUSD", "USD1", "RLUSD",
}
