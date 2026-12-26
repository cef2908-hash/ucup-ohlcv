from http.server import BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
import urllib.request
import json

BINANCE_MAP = {
    "BTC/USD": "BTCUSDT",
    "XAU/USD": "PAXGUSDT",
    "ETH/USD": "ETHUSDT",
}

KRAKEN_MAP = {
    "BTC/USD": "XBTUSD",
    "XAU/USD": "PAXGUSD",
    "ETH/USD": "ETHUSD",
}

INTERVAL_TO_SEC = {
    "1m": 60,
    "5m": 300,
    "15m": 900,
    "1h": 3600,
    "4h": 14400,
    "1d": 86400,
}

def calc_ema(values, period):
    k = 2 / (period + 1)
    ema = values[0]
    for v in values[1:]:
        ema = v * k + ema * (1 - k)
    return ema

def calc_rsi(closes, period=14):
    gains, losses = [], []
    for i in range(1, len(closes)):
        diff = closes[i] - closes[i - 1]
        gains.append(max(diff, 0.0))
        losses.append(max(-diff, 0.0))
    avg_gain = sum(gains[-period:]) / period
    avg_loss = sum(losses[-period:]) / period
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))

def calc_atr(highs, lows, closes, period=14):
    trs = []
    for i in range(1, len(closes)):
        tr = max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1])
        )
        trs.append(tr)
    return sum(trs[-period:]) / period

def fetch_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))

def fetch_ohlcv(pair, tf):
    # 1. Coba Binance
    b_sym = BINANCE_MAP.get(pair, "BTCUSDT")
    try:
        raw = fetch_json(f"https://api.binance.com/api/v3/klines?symbol={b_sym}&interval={tf}&limit=100")
        highs = [float(c[2]) for c in raw]
        lows = [float(c[3]) for c in raw]
        closes = [float(c[4]) for c in raw]
        volumes = [float(c[5]) for c in raw]
        return f"binance:{b_sym}", highs, lows, closes, volumes
    except Exception:
        pass

    # 2. Fallback ke Kraken (lebih jarang kena 451)
    k_sym = KRAKEN_MAP.get(pair, "XBTUSD")
    sec = INTERVAL_TO_SEC.get(tf, 300)
    interval_min = max(1, sec // 60)
    data = fetch_json(f"https://api.kraken.com/0/public/OHLC?pair={k_sym}&interval={interval_min}")
    if data.get("error"):
        raise RuntimeError(f"Kraken error: {data['error']}")
    result = data.get("result", {})
    key = next((k for k in result.keys() if k != "last"), None)
    if not key:
        raise RuntimeError("Data OHLC kosong")
    rows = result[key][-100:]
    highs = [float(r[2]) for r in rows]
    lows = [float(r[3]) for r in rows]
    closes = [float(r[4]) for r in rows]
    volumes = [float(r[6]) for r in rows]
    return f"kraken:{k_sym}", highs, lows, closes, volumes

class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        qs = parse_qs(urlparse(self.path).query)
        pair = qs.get("pair", ["BTC/USD"])[0]
        tf = qs.get("tf", ["5m"])[0]

        try:
            source, highs, lows, closes, volumes = fetch_ohlcv(pair, tf)

            price = closes[-1]
            ema20 = calc_ema(closes[-50:], 20)
            ema50 = calc_ema(closes[-80:], 50)
            rsi14 = calc_rsi(closes, 14)
            atr14 = calc_atr(highs, lows, closes, 14)
            swing_high = max(highs[-20:-1])
            swing_low = min(lows[-20:-1])
            vol_avg = sum(volumes[-20:-1]) / 19

            score = 50
            reasons = []
            if ema20 > ema50:
                score += 15
                reasons.append("EMA 20 di atas EMA 50 (bullish)")
            else:
                score -= 15
                reasons.append("EMA 20 di bawah EMA 50 (bearish)")

            if rsi14 < 35:
                score += 15
                reasons.append(f"RSI 14 oversold ({rsi14:.1f})")
            elif rsi14 > 65:
                score -= 15
                reasons.append(f"RSI 14 overbought ({rsi14:.1f})")

            if price > swing_high:
                score += 15
                reasons.append(f"BOS naik di atas {swing_high:.2f}")
            elif price < swing_low:
                score -= 15
                reasons.append(f"BOS turun di bawah {swing_low:.2f}")

            if vol_avg > 0 and volumes[-1] > vol_avg * 1.3:
                reasons.append("Volume tinggi > 1.3x rata-rata")

            if score >= 65:
                signal = "BUY"
                sl = round(price - 1.5 * atr14, 2)
                tp1 = round(price + 2.0 * atr14, 2)
                tp2 = round(price + 3.5 * atr14, 2)
            elif score <= 35:
                signal = "SELL"
                sl = round(price + 1.5 * atr14, 2)
                tp1 = round(price - 2.0 * atr14, 2)
                tp2 = round(price - 3.5 * atr14, 2)
            else:
                signal = "WAIT"
                sl = tp1 = tp2 = None

            payload = {
                "pair": pair,
                "source": source,
                "timeframe": tf,
                "price": round(price, 2),
                "signal": signal,
                "confidence": max(0, min(100, abs(score - 50) * 2)),
                "entry": round(price, 2),
                "sl": sl,
                "tp1": tp1,
                "tp2": tp2,
                "ema20": round(ema20, 2),
                "ema50": round(ema50, 2),
                "rsi14": round(rsi14, 1),
                "atr14": round(atr14, 2),
                "reasons": reasons,
            }
            self.send_response(200)
        except Exception as e:
            payload = {"error": str(e)}
            self.send_response(500)

        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(json.dumps(payload).encode("utf-8"))
