import os
import sys
import json
from datetime import datetime, timezone, timedelta

import numpy as np
import pandas as pd
import requests
import yfinance as yf

# ===================== THÔNG SỐ (chỉnh ở đây) =====================
PAIRS = [
    "EURUSD", "GBPUSD", "EURGBP", "AUDUSD", "EURAUD", "GBPAUD",
    "USDJPY", "GBPJPY", "EURJPY",
    "USDCAD", "AUDCAD", "EURCAD", "GBPCAD",
    # --- thêm mới ---
    "CHFJPY", "AUDJPY", "CADJPY", "NZDJPY",
    "NZDUSD", "USDCHF", "AUDNZD", "EURCHF",
]
TIMEFRAMES = ["M15", "H1", "H4"]
SWING_N = 5            # số nến mỗi bên để xác định đỉnh/đáy swing
RR = 3.0               # tỷ lệ R:R cho TP (1:3)
MAX_BARS_TO_CHOCH = 20 # CHoCH phải xảy ra trong tối đa N nến sau cú quét
RECENT_BARS = {"M5": 4, "M15": 3, "H1": 3, "H4": 3}  # chỉ báo setup mới nếu CHoCH xảy ra trong N nến gần nhất
SCAN_BARS = 60         # quét lại N nến gần nhất
SL_BUFFER = 0.1        # đệm SL = 10% khoảng rủi ro
STATE_FILE = "state.json"
# ---- Chiến lược 2: Rút chân + xác nhận ----
STRAT2_TIMEFRAMES = ["M15", "H1", "H4"]  # khung quét của chiến lược 2
STRAT1_ENABLED = False  # False = tắt báo Sweep-CHoCH-FVG (chiến lược 1); True = bật lại
SEND_TOUCH_ALERT = False  # False = không báo tin 🎯 "giá đã chạm vùng FVG" (chỉ có ở chiến lược 1)
MOM_ATR = 1.7      # nhịp đẩy trong 6 nến gần nhất phải dài >= N lần ATR(14)
TOUCH_ATR = 0.1    # chạm vùng tham chiếu: sai số cho phép = N lần ATR
WICK_RATIO = 0.5   # râu nến chiếm tối thiểu 50% chiều dài nến
MIN_RR2 = 1.5      # bỏ qua tín hiệu nếu R:R tới biên ngày nhỏ hơn mức này
SWING_LOOKBACK = 100  # tìm đỉnh/đáy swing cũ trong N nến gần nhất
# ===================================================================

TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")
VN_TZ = timezone(timedelta(hours=7))


def send_telegram(text, only_first=False):
    # TELEGRAM_CHAT_ID có thể chứa nhiều nơi nhận, cách nhau bằng dấu phẩy
    # ví dụ: 123456789,-1001234567890,@ten_kenh
    chat_ids = [c.strip() for c in CHAT_ID.split(",") if c.strip()]
    if not TOKEN or not chat_ids:
        print("Thiếu TELEGRAM_TOKEN / TELEGRAM_CHAT_ID")
        print(text)
        return
    if only_first:
        chat_ids = chat_ids[:1]
    for cid in chat_ids:
        try:
            r = requests.post(
                f"https://api.telegram.org/bot{TOKEN}/sendMessage",
                data={"chat_id": cid, "text": text},
                timeout=20,
            )
            if r.status_code != 200:
                print("Telegram lỗi", cid, r.text)
        except Exception as e:
            print("Telegram lỗi", cid, e)


_RAW = {}


def get_data(pair, tf):
    interval, period = {
        "M5": ("5m", "5d"),
        "M15": ("15m", "10d"),
    }.get(tf, ("1h", "60d"))
    ckey = (pair, interval)
    if ckey not in _RAW:
        _RAW[ckey] = yf.download(
            f"{pair}=X", interval=interval, period=period,
            progress=False, auto_adjust=False,
        )
    df = _RAW[ckey]
    if df is None or df.empty:
        return None
    df = df.copy()
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    df = df[["Open", "High", "Low", "Close"]].dropna()
    idx = pd.to_datetime(df.index)
    idx = idx.tz_localize("UTC") if idx.tz is None else idx.tz_convert("UTC")
    df.index = idx
    step = {"M5": timedelta(minutes=5), "M15": timedelta(minutes=15)}.get(
        tf, timedelta(hours=1)
    )
    if tf == "H4":
        df = df.resample("4h", origin="start_day").agg(
            {"Open": "first", "High": "max", "Low": "min", "Close": "last"}
        ).dropna()
        step = timedelta(hours=4)
    now = datetime.now(timezone.utc)
    if len(df) and df.index[-1].to_pydatetime() + step > now:
        df = df.iloc[:-1]  # bỏ nến chưa đóng
    if len(df) < 60:
        return None
    return df


def last_price(pair, tf):
    """Giá mới nhất Yahoo trả về lúc bot chạy (kể cả nến chưa đóng)."""
    interval = {"M5": "5m", "M15": "15m"}.get(tf, "1h")
    df = _RAW.get((pair, interval))
    try:
        if isinstance(df.columns, pd.MultiIndex):
            df = df.copy()
            df.columns = df.columns.get_level_values(0)
        v = df["Close"].dropna()
        return float(v.iloc[-1]) if len(v) else None
    except Exception:
        return None


def pivots(h, l, n):
    ph, pl = [], []
    for i in range(n, len(h) - n):
        if h[i] == h[i - n:i + n + 1].max():
            ph.append(i)
        if l[i] == l[i - n:i + n + 1].min():
            pl.append(i)
    return ph, pl


def find_setups(h, l, c):
    """Tìm setup BUY: quét đáy -> CHoCH lên -> FVG tăng. (SELL dùng dữ liệu đảo dấu)"""
    N = len(c)
    ph, pl = pivots(h, l, SWING_N)
    out = []
    for s in range(max(SWING_N * 2, N - SCAN_BARS), N):
        cand = [p for p in pl if p + SWING_N < s]
        if not cand:
            continue
        p = cand[-1]
        lvl = l[p]
        if s - 1 > p and l[p + 1:s].min() < lvl:
            continue
        # 1) Liquidity sweep: râu quét qua đáy rồi đóng cửa quay lại
        if not (l[s] < lvl and c[s] > lvl):
            continue
        hs = [q for q in ph if q + SWING_N <= s]
        if not hs:
            continue
        choch_lvl = h[hs[-1]]
        # 2) CHoCH: đóng cửa phá đỉnh swing gần nhất
        c_idx = None
        for j in range(s + 1, min(N, s + 1 + MAX_BARS_TO_CHOCH)):
            if l[j] < l[s]:
                break
            if c[j] > choch_lvl:
                c_idx = j
                break
        if c_idx is None:
            continue
        # 3) FVG tăng trong nhịp đẩy từ điểm quét tới CHoCH
        k = None
        for j in range(c_idx, s, -1):
            if j - 2 >= s - 1 and h[j - 2] < l[j]:
                k = j
                break
        if k is None:
            continue
        bottom, top = h[k - 2], l[k]
        sl_ref = l[s:c_idx + 1].min()
        risk = top - sl_ref
        if risk <= 0:
            continue
        sl = sl_ref - SL_BUFFER * risk
        tp = top + RR * (top - sl)
        status, touch = "pending", None
        for j in range(c_idx + 1, N):
            if c[j] < sl:
                status = "invalid"
                break
            if l[j] <= top:
                status, touch = "touched", j
                break
            if h[j] >= tp:
                status = "invalid"
                break
        out.append(dict(s=s, c=c_idx, k=k, top=top, bottom=bottom,
                        sl=sl, tp=tp, status=status, touch=touch))
    return out


def fmt(x, pair=""):
    return f"{x:.3f}" if "JPY" in pair else f"{x:.5f}"


def build_msg(kind, pair, tf, side, st, t_choch, price=None):
    arrow = "🟢 BUY" if side == "BUY" else "🔴 SELL"
    z1, z2 = sorted([st["top"], st["bottom"]])
    head = "🔔 SETUP MỚI" if kind == "new" else "🎯 GIÁ ĐÃ CHẠM VÙNG FVG"
    tail = ("Chờ giá hồi về vùng FVG rồi cân nhắc vào lệnh."
            if kind == "new" else "Có thể xem xét vào lệnh theo kế hoạch.")
    t = t_choch.astimezone(VN_TZ).strftime("%d/%m %H:%M")
    gia = f"Giá hiện tại: {fmt(price, pair)}\n" if price is not None else ""
    return (
        f"{head}\n{pair} • {tf} • {arrow}\n"
        f"Quét thanh khoản ✅ → CHoCH ✅ → FVG ✅\n"
        f"CHoCH lúc: {t} (GMT+7)\n\n"
        f"{gia}"
        f"Vùng FVG: {fmt(z1, pair)} – {fmt(z2, pair)}\n"
        f"Entry: {fmt(st['top'], pair)}\n"
        f"SL: {fmt(st['sl'], pair)}\n"
        f"TP (1:{RR:g}): {fmt(st['tp'], pair)}\n\n"
        f"{tail}\n(Chỉ là gợi ý, tự kiểm tra biểu đồ trước khi vào lệnh.)"
    )


def load_state():
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_state(state):
    hb = state.pop("_heartbeat", None)
    keys = list(state.keys())[-300:]
    state = {k: state[k] for k in keys}
    if hb:
        state["_heartbeat"] = hb
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=0)


def weekly_heartbeat(state):
    """Mỗi tuần 1 lần (lượt chạy đầu tiên của thứ 2, giờ UTC) gửi tin kiểm tra."""
    now = datetime.now(timezone.utc)
    if now.weekday() != 0:
        return
    week = now.strftime("%G-W%V")
    if state.get("_heartbeat") == week:
        return
    count = 0
    for k in state:
        if k.startswith("_"):
            continue
        try:
            t = datetime.fromisoformat(k.split("|")[3])
            if now - t <= timedelta(days=7):
                count += 1
        except Exception:
            pass
    t_vn = now.astimezone(VN_TZ).strftime("%d/%m %H:%M")
    send_telegram(
        "✅ KIỂM TRA HÀNG TUẦN\n"
        "Bot vẫn hoạt động bình thường.\n"
        f"Thời gian: {t_vn} (GMT+7)\n"
        f"Đang quét: {len(PAIRS)} cặp × {len(TIMEFRAMES)} khung\n"
        f"Setup đã ghi nhận trong 7 ngày qua: {count}",
        only_first=True,
    )
    state["_heartbeat"] = week


def atr14(h, l, c):
    prev = np.roll(c, 1)
    prev[0] = c[0]
    tr = np.maximum(h - l, np.maximum(np.abs(h - prev), np.abs(l - prev)))
    return pd.Series(tr).rolling(14).mean().to_numpy()


def find_setups2(o, h, l, c, day):
    """Chiến lược 2 (dạng BUY): động lượng giảm -> chạm đáy cũ -> nến rút chân
    -> nến giữ giá -> nến tăng xác nhận. SELL dùng dữ liệu đảo dấu."""
    N = len(c)
    atr = atr14(h, l, c)
    _, pl = pivots(h, l, SWING_N)
    dlow = {}
    for i in range(N):
        dlow[day[i]] = min(dlow.get(day[i], l[i]), l[i])
    days = sorted(dlow)
    out = []
    for r in range(max(30, N - SCAN_BARS), N - 2):
        a = atr[r - 1]
        if np.isnan(a) or a <= 0:
            continue
        rng = h[r] - l[r]
        if rng <= 0:
            continue
        # nến rút chân: râu dưới dài
        if min(o[r], c[r]) - l[r] < WICK_RATIO * rng:
            continue
        # động lượng: nhịp giảm nhanh và mạnh trước đó
        if h[r - 6:r].max() - l[r] < MOM_ATR * a:
            continue
        # vùng tham chiếu: đáy swing cũ hoặc đáy ngày hôm trước
        levels = []
        for p in pl:
            if p >= r - SWING_LOOKBACK and p + SWING_N < r:
                levels.append((l[p], "đáy swing cũ"))
        prev_days = [d for d in days if d < day[r]]
        if prev_days:
            levels.append((dlow[prev_days[-1]], "đáy ngày hôm trước"))
        ref = None
        for lv, name in sorted(levels, key=lambda x: -x[0]):
            if l[r] <= lv + TOUCH_ATR * a and c[r] >= lv:
                ref = (lv, name)
                break
        if ref is None:
            continue
        # giữ giá + xác nhận
        k = None
        for j in range(r + 1, min(N, r + 5)):
            if l[j] < l[r]:
                break
            if j >= r + 2 and c[j] > o[j] and c[j] > h[j - 1]:
                k = j
                break
        if k is None:
            continue
        entry = c[k]
        sl_ref = l[r - 6:k + 1].min()
        risk = entry - sl_ref
        if risk <= 0:
            continue
        sl = sl_ref - SL_BUFFER * risk
        risk = entry - sl
        today = day[:k + 1] == day[k]
        tp = h[:k + 1][today].max()
        if tp <= entry:
            continue
        rr = (tp - entry) / risk
        if rr < MIN_RR2:
            continue
        status = "ok"
        for j in range(k + 1, N):
            if c[j] < sl or h[j] >= tp:
                status = "invalid"
                break
        out.append(dict(r=r, k=k, entry=entry, sl=sl, tp=tp, rr=rr,
                        level=ref[0], ref_name=ref[1], status=status))
    return out


def build_msg2(pair, tf, side, st, t_confirm, price=None):
    arrow = "🟢 BUY" if side == "BUY" else "🔴 SELL"
    ref_name = st["ref_name"]
    if side == "SELL":
        ref_name = ref_name.replace("đáy", "đỉnh")
    edge = "đỉnh ngày" if side == "BUY" else "đáy ngày"
    t = t_confirm.astimezone(VN_TZ).strftime("%d/%m %H:%M")
    gia = f"Giá hiện tại: {fmt(price, pair)}\n" if price is not None else ""
    return (
        "🔔 CHIẾN LƯỢC VÙNG THANH KHOẢN\n"
        f"{pair} • {tf} • {arrow}\n"
        f"Động lượng ✅ → {ref_name} ✅ → Rút chân ✅ → Xác nhận ✅\n"
        f"Nến xác nhận lúc: {t} (GMT+7)\n\n"
        f"{gia}"
        f"Vùng tham chiếu: {fmt(st['level'], pair)}\n"
        f"Entry (giá đóng cửa nến xác nhận): {fmt(st['entry'], pair)}\n"
        f"SL: {fmt(st['sl'], pair)}\n"
        f"TP ({edge}): {fmt(st['tp'], pair)}\n"
        f"R:R ≈ 1:{st['rr']:.1f}\n\n"
        "Vào lệnh ngay khi nến xác nhận đóng cửa, không chờ giá hồi.\n"
        "(Chỉ là gợi ý, tự kiểm tra biểu đồ trước khi vào lệnh.)"
    )


def run_strategy2(pair, tf, df, times, state, price=None):
    o = df["Open"].to_numpy(dtype=float)
    h = df["High"].to_numpy(dtype=float)
    l = df["Low"].to_numpy(dtype=float)
    c = df["Close"].to_numpy(dtype=float)
    N = len(c)
    # ngày giao dịch forex bắt đầu 22:00 UTC (5 giờ chiều New York, giờ mùa đông)
    day = np.array([(t + timedelta(hours=2)).date().toordinal() for t in times])
    for side in ("BUY", "SELL"):
        if side == "BUY":
            sets = find_setups2(o, h, l, c, day)
        else:
            raw = find_setups2(-o, -l, -h, -c, day)
            sets = []
            for r in raw:
                r = dict(r)
                for key in ("entry", "sl", "tp", "level"):
                    r[key] = -r[key]
                sets.append(r)
        for st in sets:
            key = f"{pair}|{tf}|{side}|{times[st['r']].isoformat()}|S2"
            if key in state:
                continue
            if st["status"] == "invalid":
                continue
            if N - 1 - st["k"] > RECENT_BARS[tf]:
                continue
            send_telegram(build_msg2(pair, tf, side, st, times[st["k"]], price))
            state[key] = "sent"


def main():
    if "--test" in sys.argv:
        send_telegram("✅ Bot quét tín hiệu đã kết nối Telegram thành công.")
        return

    state = load_state()
    weekly_heartbeat(state)
    for pair in PAIRS:
        for tf in TIMEFRAMES:
            try:
                df = get_data(pair, tf)
            except Exception as e:
                print(pair, tf, "lỗi dữ liệu:", e)
                continue
            if df is None:
                print(pair, tf, "không có dữ liệu")
                continue
            times = list(df.index)
            h = df["High"].to_numpy(dtype=float)
            l = df["Low"].to_numpy(dtype=float)
            c = df["Close"].to_numpy(dtype=float)
            N = len(c)
            price = last_price(pair, tf)

            if tf in STRAT2_TIMEFRAMES:
                try:
                    run_strategy2(pair, tf, df, times, state, price)
                except Exception as e:
                    print(pair, tf, "lỗi chiến lược 2:", e)

            for side in (("BUY", "SELL") if STRAT1_ENABLED else ()):
                if side == "BUY":
                    sets = find_setups(h, l, c)
                else:
                    raw = find_setups(-l, -h, -c)
                    sets = []
                    for r in raw:
                        r = dict(r)
                        for key in ("top", "bottom", "sl", "tp"):
                            r[key] = -r[key]
                        sets.append(r)

                for st in sets:
                    key = f"{pair}|{tf}|{side}|{times[st['s']].isoformat()}"
                    cur = state.get(key)
                    if cur in ("done", "touched"):
                        continue
                    if st["status"] == "invalid":
                        if cur is not None:
                            state[key] = "done"
                        continue
                    if cur is None:
                        if N - 1 - st["c"] > RECENT_BARS[tf]:
                            continue
                        send_telegram(build_msg("new", pair, tf, side, st, times[st["c"]], price))
                        state[key] = "new"
                        cur = "new"
                    if SEND_TOUCH_ALERT and cur == "new" and st["status"] == "touched":
                        send_telegram(build_msg("touch", pair, tf, side, st, times[st["c"]], price))
                        state[key] = "touched"
    save_state(state)


if __name__ == "__main__":
    main()
