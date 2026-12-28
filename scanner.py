"""Bot báo tín hiệu theo phương pháp Trading Geek (H4 -> M15 -> M5), gửi ảnh qua Telegram.

Tin 1 (CHẠM): giá chạm vùng cung/cầu M15 thuận xu hướng H4 -> chờ xác nhận, CHƯA vào lệnh.
Tin 2 (LỆNH): M5 đã quét thanh khoản + market shift -> có Entry, SL, TP 2R.
Quy tắc và số mặc định lấy từ mục 2, 3, 5, 6 của tài liệu đặc tả. Chỉ dùng nến đã đóng.
Lệnh bán: đổi dấu giá rồi chạy đúng công thức của lệnh mua.

  python scanner.py          quét và gửi tin mới
  python scanner.py --test   gửi tin thử kèm ảnh cho người nhận đầu tiên
"""
import io
import os
import sys
import json
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import requests
import yfinance as yf

from news import daily_news

# ===================== THÔNG SỐ (chỉnh ở đây) =====================
PAIRS = [
    "GBPUSD", "EURUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF", "NZDUSD",
    "EURJPY", "GBPJPY", "AUDJPY", "NZDJPY", "CADJPY", "CHFJPY",
    "EURGBP", "EURAUD", "EURCAD", "EURCHF", "GBPAUD", "GBPCAD", "AUDCAD", "AUDNZD",
]
ONLY_FIRST = True         # True = chỉ gửi người nhận đầu tiên (chạy thử); False = gửi tất cả
SEND_TOUCH = True         # gửi tin 1 (chạm vùng)
SEND_ORDER = False        # gửi tin 2 (vào lệnh: Entry/SL/TP)
MAX_AGE_MIN = 40          # chỉ gửi sự kiện xảy ra trong N phút gần nhất (bot gọi 30 phút/lần)
PIVOT_K = 2               # số nến mỗi bên để xác nhận đỉnh/đáy
ATR_N = 14
IMPULSE_BODY = 1.5        # nến bung có thân >= N lần thân trung bình 20 nến trước
IMBALANCE_ATR = 1.0       # giá phải rời vùng ít nhất N lần ATR
MIN_ZONE_ATR = 0.2        # bỏ vùng quá mỏng
USE_DISCOUNT = True       # chỉ mua ở nửa dưới, bán ở nửa trên nhịp H4
HRL_REBOUND_ATR = 0.5
ZONE_LEAVE_ATR = 2.0
LEFT_IND_ATR = 1.0        # inducement loại A
IND_REACT_ATR = 0.5       # inducement loại B
DOUBLE_BOTTOM_ATR = 0.1
SWEEP_MIN_PIPS = 0.5
SWEEP_MAX_BARS = 3
SWEEP_REBOUND_ATR = 0.5
SHIFT_MAX_BARS = 24
STOP_BUFFER_PIPS = 2
REWARD_R = 2.0
MIN_STOP_PIPS = 5
MAX_STOP_ATR = 2.0
PENDING_MAX_BARS = 24
SESSION = (8, 17)         # giờ London, tự đổi theo giờ mùa hè
TOUCH_FROM_VN = 7         # gửi tin chạm vùng từ giờ này đến 24:00 giờ VN, thứ 2 - thứ 6
ASIA_CCY = ("AUD", "NZD", "JPY")   # trước phiên London chỉ báo các cặp có đồng tiền này
STATE_FILE = "state.json"
# ===================================================================

TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")
VN_TZ = timezone(timedelta(hours=7))
LONDON = ZoneInfo("Europe/London")
M5, M15, H4 = timedelta(minutes=5), timedelta(minutes=15), timedelta(hours=4)


def send_telegram(text, only_first=False, photo=None):
    """Gửi chữ, hoặc ảnh kèm chú thích. Trả về True nếu có ít nhất một nơi nhận được."""
    # TELEGRAM_CHAT_ID có thể chứa nhiều nơi nhận, cách nhau bằng dấu phẩy
    chat_ids = [c.strip() for c in CHAT_ID.split(",") if c.strip()]
    if not TOKEN or not chat_ids:
        print("Thiếu TELEGRAM_TOKEN / TELEGRAM_CHAT_ID")
        print(text)
        return False
    if only_first:
        chat_ids = chat_ids[:1]
    api, ok = f"https://api.telegram.org/bot{TOKEN}", False
    for cid in chat_ids:
        try:
            r = None
            if photo:
                r = requests.post(f"{api}/sendPhoto", data={"chat_id": cid, "caption": text[:1024]},
                                  files={"photo": ("bieu_do.png", photo, "image/png")}, timeout=40)
            if r is None or r.status_code != 200:  # không có ảnh, hoặc gửi ảnh lỗi -> gửi chữ
                if r is not None:
                    print("Telegram lỗi ảnh", r.status_code)
                r = requests.post(f"{api}/sendMessage", data={"chat_id": cid, "text": text}, timeout=20)
            if r.status_code == 200:
                ok = True
            else:
                print("Telegram lỗi", r.status_code)
        except Exception as e:
            print("Telegram lỗi", type(e).__name__)  # không in e: có thể chứa token
    return ok


# --------------------------- DỮ LIỆU ---------------------------
def fetch(pair, interval, period):
    df = yf.download(f"{pair}=X", interval=interval, period=period, progress=False, auto_adjust=False)
    if df is None or df.empty:
        return None
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    df = df[["Open", "High", "Low", "Close"]].dropna()
    idx = pd.to_datetime(df.index)
    df.index = idx.tz_localize("UTC") if idx.tz is None else idx.tz_convert("UTC")
    return df[~df.index.duplicated(keep="last")].sort_index()


def to_h4(h1):
    return h1.resample("4h", origin="start_day").agg(
        {"Open": "first", "High": "max", "Low": "min", "Close": "last"}).dropna()


def closed(df, step, now):
    return df[df.index + step <= now]


def get_frames(pair, now):
    m5, m15, h1 = fetch(pair, "5m", "10d"), fetch(pair, "15m", "30d"), fetch(pair, "1h", "60d")
    if m5 is None or m15 is None or h1 is None:
        return None
    return closed(m5, M5, now), closed(m15, M15, now), closed(to_h4(h1), H4, now)


# --------------------------- CẤU TRÚC ---------------------------
class Bars:
    def __init__(self, df, sign):
        o, h, l, c = (df[x].to_numpy(dtype=float) for x in ("Open", "High", "Low", "Close"))
        self.o, self.c = sign * o, sign * c
        self.h, self.l = (h, l) if sign > 0 else (-l, -h)
        self.t = list(df.index.to_pydatetime())
        pc = np.r_[self.o[:1], self.c[:-1]]
        tr = np.maximum(self.h, pc) - np.minimum(self.l, pc)
        self.atr = pd.Series(tr).rolling(ATR_N, min_periods=1).mean().to_numpy()

    def pivot_high(self, i):
        k, h = PIVOT_K, self.h
        return i >= k and h[i] > h[i - k:i].max() and h[i] >= h[i + 1:i + k + 1].max()

    def pivot_low(self, i):
        k, l = PIVOT_K, self.l
        return i >= k and l[i] < l[i - k:i].min() and l[i] <= l[i + 1:i + k + 1].min()


class Structure:
    """dir: 1 tăng, -1 giảm, 0 chưa rõ. s = chỉ số nến tạo mức strong, w = nến tạo mức weak."""
    def __init__(self, b):
        self.b, self.dir, self.s, self.w, self.bos = b, 0, None, None, None
        self.ph, self.pl = [], []   # pivot đã xác nhận

    def step(self, n):
        """Xử lý nến n vừa đóng. Trả về 'bos' khi cấu trúc phá lên (BOS tăng hoặc đổi sang tăng)."""
        b, i = self.b, n - PIVOT_K
        if i >= 0:
            if b.pivot_high(i): self.ph.append(i)
            if b.pivot_low(i): self.pl.append(i)
        c = b.c[n]
        lo = lambda a: a + int(np.argmin(b.l[a:n + 1]))
        hi = lambda a: a + int(np.argmax(b.h[a:n + 1]))
        if self.dir == 0:
            if self.ph and c > b.h[self.ph[-1]]:
                self.dir, self.s, self.w, self.bos = 1, lo(self.ph[-1]), None, n
                return "bos"
            if self.pl and c < b.l[self.pl[-1]]:
                self.dir, self.s, self.w, self.bos = -1, hi(self.pl[-1]), None, n
            return None
        if self.dir == 1:
            if c < b.l[self.s]:
                self.dir, self.s, self.w, self.bos = -1, hi(self.s), None, n
            elif self.w is not None and c > b.h[self.w]:
                self.s, self.w, self.bos = lo(self.w), None, n
                return "bos"
            elif self.w is None and self.ph and self.ph[-1] == i and i >= self.bos:
                self.w = hi(self.bos)
        else:
            if c > b.h[self.s]:
                self.dir, self.s, self.w, self.bos = 1, lo(self.s), None, n
                return "bos"
            elif self.w is not None and c < b.l[self.w]:
                self.s, self.w, self.bos = hi(self.w), None, n
            elif self.w is None and self.pl and self.pl[-1] == i and i >= self.bos:
                self.w = lo(self.bos)
        return None

    def top(self, n):
        """Chỉ số đỉnh B của nhịp tăng: weakHigh, chưa có thì đỉnh cao nhất từ BOS."""
        return self.w if self.w is not None else self.bos + int(np.argmax(self.b.h[self.bos:n + 1]))


def build_zone(b, p, n):
    """Pivot method: vùng = trọn nến p. None nếu không đủ mất cân bằng."""
    if p < 21 or p >= n:
        return None
    lo, hi = b.l[p], b.h[p]
    body = np.abs(b.c - b.o)
    seg = slice(p + 1, n + 1)
    big = ((b.c[seg] > b.o[seg]) & (body[seg] >= IMPULSE_BODY * body[p - 20:p].mean())).any()
    if not big or b.c[seg].max() - hi < IMBALANCE_ATR * b.atr[p - 1] or hi - lo < MIN_ZONE_ATR * b.atr[n]:
        return None
    return {"p": p, "bos": n, "low": lo, "high": hi, "mid": (lo + hi) / 2,
            "dead": False, "mitigated": False, "used": False}


# --------------------------- MÁY TRẠNG THÁI ---------------------------
class Engine:
    """Chạy lại toàn bộ nến M5 theo thứ tự thời gian, ghi các sự kiện vào self.events."""
    def __init__(self, m5, m15, h4, pip, sign):
        self.sign, self.pip = sign, pip
        self.m5, self.m15, self.h4 = Bars(m5, sign), Bars(m15, sign), Bars(h4, sign)
        self.st15, self.st4 = Structure(self.m15), Structure(self.h4)
        self.zones, self.locks, self.events = [], {}, []
        self.last_ph = None          # đỉnh nội bộ M15 gần nhất chưa bị phá
        self.n15 = self.n4 = -1
        self.ph5, self.pl5 = [], []
        self.fill_i = -1             # nến M5 mà lệnh vừa khớp
        self.reset()

    def reset(self):
        self.state, self.active, self.I, self.setup = "WaitZone", None, None, None

    def run(self):
        for i, t in enumerate(self.m5.t):
            now = t + M5
            self.fill(i)             # xét khớp trước: giá chạm Entry trong nến thì lệnh đã khớp, dù nến đóng phá vùng
            while self.n4 + 1 < len(self.h4.t) and self.h4.t[self.n4 + 1] + H4 <= now:
                self.n4 += 1
                self.st4.step(self.n4)
            while self.n15 + 1 < len(self.m15.t) and self.m15.t[self.n15 + 1] + M15 <= now:
                self.n15 += 1
                self.step15(self.n15)
            if self.n15 >= 0 and self.n4 >= 0:
                self.step5(i)
            for z in self.zones:     # đánh dấu sau step5: lần chạm này vẫn được xét
                if t >= self.m15.t[z["bos"]] + M15 and self.m5.l[i] <= z["mid"]:
                    z["mitigated"] = True
        return self

    def fill(self, i):
        """Lệnh chờ khớp khi giá chạm Entry. Cùng nến đó chỉ xét SL, không xét TP."""
        s, low = self.setup, self.m5.l[i]
        if self.state != "WaitFill" or low > s["entry"]: return
        s["status"], s["fill"], self.active["used"], self.state, self.fill_i = "khop", self.m5.t[i], True, "InTrade", i
        if low <= s["sl"]: s["status"] = "sl"; self.reset()

    def step15(self, n):
        b, st = self.m15, self.st15
        ev = st.step(n)
        if st.ph and st.ph[-1] == n - PIVOT_K:
            self.last_ph = st.ph[-1]
        ps = {st.s} if ev == "bos" else set()
        if self.last_ph is not None and b.c[n] > b.h[self.last_ph]:   # BOS nội bộ
            ps.add(self.last_ph + int(np.argmin(b.l[self.last_ph:n + 1])))
            self.last_ph = None
        for p in ps:
            if all(z["p"] != p for z in self.zones):
                z = build_zone(b, p, n)
                if z: self.zones.append(z)
        for z in self.zones:
            if b.c[n] < z["low"]: z["dead"] = True
            # trước khi có dữ liệu M5 thì đánh dấu đã dùng bằng nến M15
            if n > z["bos"] and b.t[n] < self.m5.t[0] and b.l[n] <= z["mid"]: z["mitigated"] = True
        self.zones = [z for z in self.zones if not z["dead"] or z is self.active][-60:]
        if self.active and self.state != "InTrade" and (self.active["dead"] or
                                                        (ev == "bos" and self.state != "WaitFill")):
            if self.setup: self.setup["status"] = "huy"
            self.reset()

    def is_hrl(self, B):
        b, st, n = self.m15, self.st15, self.n15
        q = [i for i in st.ph if st.bos < i < B]
        if not q or b.h[B] <= b.h[q[-1]]:
            return False
        Q = b.h[q[-1]]
        hit = [j for j in range(B, min(B + 3, n + 1)) if b.c[j] < Q and b.h[B] - b.c[j] >= HRL_REBOUND_ATR * b.atr[j]]
        pl = [i for i in st.pl if i < B]
        return bool(hit and pl and (b.c[hit[0]:n + 1] < b.l[pl[-1]]).any())

    def pick(self):
        """Trả về (near, extreme, loại, vùng cần chờ)."""
        st = self.st15
        A, B = st.s, st.top(self.n15)
        ok = [z for z in self.zones if not (z["dead"] or z["mitigated"] or z["used"])]
        ext = next((z for z in ok if z["p"] == A), None)
        near = max((z for z in ok if A < z["p"] < B), key=lambda z: z["high"], default=None)
        kind = self.locks.get((A, B)) or ("HRL" if self.is_hrl(B) else "LRL")
        return near, ext, kind, (ext if kind == "HRL" else near or ext), (A, B)

    def eq4(self):
        b, st = self.h4, self.st4
        top = b.h[st.w] if st.w is not None else b.h[st.s:self.n4 + 1].max()
        return (b.l[st.s] + top) / 2

    def emit(self, kind, i, **kw):
        z = self.active
        self.events.append(dict(kind=kind, i=i, time=self.m5.t[i] + M5, zone=dict(z), n15=self.n15,
                                zone_time=self.m15.t[z["p"]], **kw))
        return self.events[-1]

    def step5(self, i):
        b = self.m5
        j = i - PIVOT_K
        new_pl = False
        if j >= 0:
            if b.pivot_high(j): self.ph5.append(j)
            if b.pivot_low(j): self.pl5.append(j); new_pl = True
        if self.fill_i == i: return   # lệnh vừa khớp ở nến này, đã xét trong fill()
        if self.state == "InTrade":
            s = self.setup
            if b.l[i] <= s["sl"]: s["status"] = "sl"; self.reset()
            elif b.h[i] >= s["tp"]: s["status"] = "tp"; self.reset()
            return
        if self.st4.dir != 1 or self.st15.dir != 1:
            if self.setup: self.setup["status"] = "huy"
            self.reset(); return
        atr, atr15 = b.atr[i], self.m15.atr[self.n15]
        if self.state == "WaitZone":
            near, _, kind, z, key = self.pick()
            if near and b.l[i] <= near["high"]: self.locks.setdefault(key, kind)
            if z is None or b.l[i] > z["high"] or b.t[i] < self.m15.t[z["bos"]] + M15: return
            if USE_DISCOUNT and z["mid"] > self.eq4(): return
            self.active, self.touch = z, i
            self.emit("touch", i, loai=kind, cho="extreme" if z["p"] == self.st15.s else "near")
            self.I = self.left_inducement(z, i, atr15)
            if self.I is not None and self.ph5:
                self.M, self.sw, self.state = b.h[self.ph5[-1]], i, "CheckSweep"
            else:
                self.I, self.state = None, "WaitInducement"
        elif self.state == "WaitInducement":
            z = self.active
            if new_pl and j >= self.touch and z["low"] <= b.l[j] <= z["high"]:
                self.I, self.Ii, self.state = b.l[j], j, "WaitSweep"
        elif self.state == "WaitSweep":
            if new_pl and j > self.Ii and abs(b.l[j] - self.I) <= DOUBLE_BOTTOM_ATR * atr:
                self.I = min(self.I, b.l[j])
            if b.l[i] < self.I - SWEEP_MIN_PIPS * self.pip:
                R = b.h[self.Ii + 1:i].max()
                if R - self.I < IND_REACT_ATR * atr:
                    self.I, self.state = None, "WaitInducement"
                else:
                    self.M, self.sw, self.state = R, i, "CheckSweep"
        if self.state == "CheckSweep":
            self.low = b.l[self.sw:i + 1].min()
            if b.c[i] > self.I and b.c[i] - self.low >= SWEEP_REBOUND_ATR * atr and self.M > self.I:
                self.valid, self.state = i, "WaitShift"
                if b.c[i] > self.M: self.place(i, atr15)
            elif i - self.sw + 1 >= SWEEP_MAX_BARS:
                self.I, self.state = None, "WaitInducement"
        elif self.state == "WaitShift":
            if b.l[i] < self.low or i - self.valid > SHIFT_MAX_BARS:
                self.I, self.state = None, "WaitInducement"
            elif b.c[i] > self.M:
                self.place(i, atr15)
        elif self.state == "WaitFill":
            s = self.setup
            if b.h[i] >= s["tp"] or i - s["i"] >= PENDING_MAX_BARS or not in_session(b.t[i] + M5):
                s["status"], self.active["used"] = "huy", True
                self.reset()
        if self.state in ("WaitInducement", "WaitSweep", "CheckSweep", "WaitShift") and \
                b.h[i] > self.active["high"] + ZONE_LEAVE_ATR * atr15:
            self.active["used"] = True
            self.reset()

    def left_inducement(self, z, i, atr15):
        b, t0 = self.m5, self.m15.t[z["bos"]] + M15
        for j in reversed(self.pl5):
            if b.t[j] < t0: break
            if j < i and z["high"] < b.l[j] <= z["high"] + LEFT_IND_ATR * atr15 and \
                    (j + 1 == i or b.l[j + 1:i].min() >= b.l[j]) and b.l[i] < b.l[j] - SWEEP_MIN_PIPS * self.pip:
                return b.l[j]
        return None

    def place(self, i, atr15):
        b = self.m5
        e = self.sw + int(np.argmin(b.l[self.sw:i + 1]))
        E, SL = b.h[e], b.l[e] - STOP_BUFFER_PIPS * self.pip
        R1 = E - SL
        room = self.m15.h[self.st15.top(self.n15)] - E
        eps = 1e-9
        if not in_session(b.t[i] + M5) or R1 < MIN_STOP_PIPS * self.pip - eps or R1 > MAX_STOP_ATR * atr15 \
                or room < REWARD_R * R1 - eps or b.c[i] <= E:
            self.reset(); return
        self.setup = self.emit("order", i, entry=E, sl=SL, tp=E + REWARD_R * R1, sweep=e, shift=i,
                               M=self.M, I=self.I, touch=self.touch, status="cho")
        self.state = "WaitFill"


def in_session(t):
    x = t.astimezone(LONDON)
    return x.weekday() < 5 and SESSION[0] <= x.hour + x.minute / 60 <= SESSION[1]


def touch_ok(pair, t):
    """Có gửi tin chạm vùng của cặp này lúc t không (t = lúc nến M5 đóng). Trừ 1 phút để nến đóng đúng 24:00
    vẫn thuộc ngày hôm đó. Từ phiên London (15:00, mùa hè 14:00 giờ VN) trở đi báo mọi cặp."""
    x = t.astimezone(VN_TZ) - timedelta(minutes=1)
    if x.weekday() > 4 or x.hour < TOUCH_FROM_VN:
        return False
    return x.hour >= 15 or in_session(t) or any(c in pair for c in ASIA_CCY)


# --------------------------- ẢNH VÀ CHỮ ---------------------------
def pip_of(pair):
    return 0.01 if "JPY" in pair else 0.0001


def fmt(x, pair):
    return f"{x:.{3 if 'JPY' in pair else 5}f}"


def real(ev, sign):
    """Đổi giá về dấu thật (lệnh bán chạy trên giá đổi dấu)."""
    z = ev["zone"]
    r = {k: sign * ev[k] for k in ("entry", "sl", "tp", "M", "I") if k in ev}
    r["top"], r["bot"] = (z["high"], z["low"]) if sign > 0 else (-z["low"], -z["high"])
    return r


def draw(pair, ev, sign, m5, m15):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Rectangle
    UP, DOWN, INK, GRID = "#1D9E75", "#D85A30", "#2C2C2C", "#E6E6E6"
    ZC = "#378ADD" if sign > 0 else "#C2457A"
    r, order = real(ev, sign), ev["kind"] == "order"
    vn = lambda t: t.astimezone(VN_TZ)

    def candles(ax, df, extra):
        o, h, l, c = (df[x].to_numpy(float) for x in ("Open", "High", "Low", "Close"))
        col = [UP if b >= a else DOWN for a, b in zip(o, c)]
        x = np.arange(len(df))
        ax.vlines(x, l, h, color=col, lw=1)
        ax.bar(x, np.maximum(np.abs(c - o), (h.max() - l.min()) * 5e-4), .68, np.minimum(o, c), color=col)
        ax.set_xlim(-1, len(df) + extra)
        tk = np.linspace(0, len(df) - 1, 5).astype(int)
        ax.set_xticks(tk, [vn(df.index[i]).strftime("%H:%M\n%d/%m") for i in tk])
        ax.yaxis.tick_right()
        ax.yaxis.set_major_formatter(lambda v, _: fmt(v, pair))
        ax.tick_params(length=0, labelsize=11, colors="#5E5E5E")
        ax.grid(color=GRID, lw=.6); ax.set_axisbelow(True)
        for s in ax.spines.values(): s.set_visible(False)
        return h.max(), l.min()

    def zone(ax, x0, x1):
        ax.add_patch(Rectangle((x0, r["bot"]), x1 - x0, r["top"] - r["bot"], fc=ZC, alpha=.22, ec=ZC, lw=1.2, zorder=.5))
        ax.plot([x0, x1], [(r["top"] + r["bot"]) / 2] * 2, color=ZC, lw=.9, ls=(0, (4, 3)), zorder=.6)

    def note(ax, x, y, text, up, col=INK, dx=0, gap=46):
        ax.annotate(text, (x, y), xytext=(dx, gap if up else -gap), textcoords="offset points", ha="center",
                    va="bottom" if up else "top", fontsize=12, color=col, fontweight="bold",
                    arrowprops=dict(arrowstyle="-|>", color=col, lw=1.6),
                    bbox=dict(fc="white", ec="none", alpha=.85, pad=1.5), zorder=9)

    fig, axs = plt.subplots(2 if order else 1, 1, figsize=(10.8, 13.5 if order else 9.6), dpi=100, squeeze=False,
                            gridspec_kw=dict(height_ratios=[1, 1.15]) if order else None)
    ax, tz = axs[0][0], pd.Timestamp(ev["zone_time"])
    ten = "VÙNG CẦU" if sign > 0 else "VÙNG CUNG"
    # --- M15 ---
    # nến M15 chứa lúc chạm có thể chưa đóng -> ghép từ M5 đã có tới lúc báo
    t_ev = pd.Timestamp(ev["time"])
    d5 = m5[m5.index < t_ev]
    a = m15[m15.index + M15 <= t_ev]
    part = d5[d5.index >= a.index[-1] + M15]
    if len(part):
        a = pd.concat([a, part.resample("15min").agg({"Open": "first", "High": "max", "Low": "min", "Close": "last"}).dropna()])
    pos = a.index.get_loc(tz)
    a = a.iloc[max(0, min(pos - 15, len(a) - 90)):]
    a = a.iloc[-220:]
    x0 = max(a.index.searchsorted(tz), 0) - .5
    hi, lo = candles(ax, a, 6)
    zone(ax, x0, len(a) + 6)
    hi, lo = max(hi, r["top"]), min(lo, r["bot"])
    pad = (hi - lo) * .16
    ax.set_ylim(lo - pad, hi + pad * .5)
    ax.text(x0 + .6, r["bot"] - (hi - lo) * .012 if sign > 0 else r["top"] + (hi - lo) * .012,
            f"{ten}  {fmt(r['bot'], pair)} – {fmt(r['top'], pair)}", color=ZC, fontsize=12, fontweight="bold",
            va="top" if sign > 0 else "bottom")
    tt = m5.index[ev["touch"] if order else ev["i"]]
    xt = int(a.index.searchsorted(tt, side="right")) - 1
    yt = a["Low" if sign > 0 else "High"].iloc[xt]
    note(ax, xt, a["High" if sign > 0 else "Low"].iloc[xt], "Giá chạm vùng", sign > 0, dx=-30)
    ax.set_title("Khung M15", loc="left", fontsize=13, color="#5E5E5E")
    # --- M5 ---
    if order:
        ax = axs[1][0]
        k0 = max(0, ev["touch"] - 20)
        b = m5.iloc[k0:max(ev["i"] + 1, k0 + 45)]
        b = b[b.index < t_ev]
        n, ext = len(b), max(14, int(len(b) * .3))
        hi, lo = candles(ax, b, ext)
        zone(ax, -1, n + ext)
        xe = ev["sweep"] - k0
        for a0, a1, col in ((r["entry"], r["tp"], UP), (r["entry"], r["sl"], DOWN)):
            ax.add_patch(Rectangle((n, min(a0, a1)), ext, abs(a1 - a0), fc=col, alpha=.16, ec="none"))
        for lab, y, col in (("TP", r["tp"], UP), ("Entry", r["entry"], INK), ("SL", r["sl"], DOWN)):
            ax.plot([xe if lab == "Entry" else n, n + ext], [y, y], color=col, lw=1.6)
            ax.text(n + ext - .4, y, f"{lab} {fmt(y, pair)}", color=col, fontsize=12, fontweight="bold", ha="right",
                    va="bottom" if ((lab != "SL") == (sign > 0)) else "top")
        hi, lo = max(hi, r["tp"], r["sl"]), min(lo, r["tp"], r["sl"])
        pad = (hi - lo) * .16
        ax.set_ylim(lo - pad, hi + pad)
        side = "Low" if sign > 0 else "High"
        note(ax, xe, b[side].iloc[xe], "Quét thanh khoản", sign < 0, dx=-20, gap=28)
        xs = ev["shift"] - k0
        note(ax, xs, b["High" if sign > 0 else "Low"].iloc[xs], "Market shift", sign > 0, dx=-34, gap=34)
        ax.plot([max(0, xe - 8), xs + .5], [r["M"]] * 2, color=INK, lw=1, ls=(0, (4, 3)))
        ax.set_title("Khung M5: xác nhận", loc="left", fontsize=13, color="#5E5E5E")
    head = f"{pair}  {'MUA' if sign > 0 else 'BÁN'}  ·  " + ("Đủ điều kiện theo phương pháp" if order else "Chạm vùng, chờ xác nhận")
    fig.suptitle(head, x=.03, y=.985, ha="left", fontsize=19, fontweight="bold", color=INK)
    fig.text(.03, .012, f"Lúc {vn(ev['time']).strftime('%H:%M %d/%m/%Y')} giờ VN · Trading Geek H4/M15/M5 · giá Yahoo", fontsize=11, color="#5E5E5E")
    fig.tight_layout(rect=(.01, .03, .99, .955))
    buf = io.BytesIO(); fig.savefig(buf, format="png", facecolor="white"); plt.close(fig)
    return buf.getvalue()


def build_msg(pair, ev, sign):
    r, buy = real(ev, sign), sign > 0
    p = lambda x: fmt(x, pair)
    t = ev["time"].astimezone(VN_TZ).strftime("%H:%M %d/%m")
    zone = f"{'Vùng cầu' if buy else 'Vùng cung'} M15: {p(r['bot'])} – {p(r['top'])}"
    trend = f"Xu hướng H4 và M15: {'tăng' if buy else 'giảm'}"
    if ev["kind"] == "touch":
        return (f"🎯 {pair} – GIÁ CHẠM {'VÙNG CẦU' if buy else 'VÙNG CUNG'}\n"
                f"{zone}\n{trend}\nLúc: {t} (giờ VN)\n\n"
                f"⏳ CHƯA vào lệnh. Chờ M5 quét thanh khoản rồi đóng cửa {'vượt đỉnh' if buy else 'thủng đáy'} gần nhất.\n"
                f"❌ Bỏ vùng nếu M15 đóng cửa {'dưới ' + p(r['bot']) if buy else 'trên ' + p(r['top'])}.")
    pips = abs(r["entry"] - r["sl"]) / pip_of(pair)
    st = {"khop": "Giá đã hồi về Entry trước khi tin này được gửi, kiểm tra giá hiện tại."}.get(
        ev["status"], "Lệnh chờ, giá chưa hồi về Entry.")
    return (f"{'🟢' if buy else '🔴'} {pair} – {'MUA' if buy else 'BÁN'}: ĐỦ ĐIỀU KIỆN THEO PHƯƠNG PHÁP\n"
            f"{'Buy' if buy else 'Sell'} limit: {p(r['entry'])}\nSL: {p(r['sl'])} ({pips:.1f} pip)\n"
            f"TP: {p(r['tp'])} ({REWARD_R:g}R)\n{zone}\n{trend}\nLúc: {t} (giờ VN)\n\n{st}\n"
            f"Hủy nếu quá {PENDING_MAX_BARS * 5 // 60} giờ chưa khớp.\n"
            "⚠️ Chưa lọc tin mạnh và spread. Phương pháp chưa backtest xong, không bảo đảm thắng.")


def load_state():
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_state(state):
    meta = {k: v for k, v in state.items() if k.startswith("_")}   # _heartbeat, _news: không bị cắt bớt
    keys = [k for k in state if not k.startswith("_")][-300:]
    state = {**{k: state[k] for k in keys}, **meta}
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
        f"Đang quét: {len(PAIRS)} cặp, phương pháp Trading Geek (H4/M15/M5)\n"
        f"Tin đã gửi trong 7 ngày qua: {count}",
        only_first=True,
    )
    state["_heartbeat"] = week


def scan_pair(pair, frames):
    """Trả về danh sách (sign, sự kiện) theo thứ tự thời gian."""
    out = []
    for sign in (1, -1):
        out += [(sign, e) for e in Engine(*frames, pip_of(pair), sign).run().events]
    return sorted(out, key=lambda x: x[1]["time"])


def ev_key(pair, sign, ev):
    return f"{pair}|M15|{'BUY' if sign > 0 else 'SELL'}|{ev['zone_time'].isoformat()}|TG-{ev['kind']}"


def main():
    now = datetime.now(timezone.utc)
    if "--test" in sys.argv:
        frames = get_frames(PAIRS[0], now)
        evs = scan_pair(PAIRS[0], frames) if frames else []
        if evs:
            sign, ev = ([x for x in evs if x[1]["kind"] == ("order" if SEND_ORDER else "touch")] or evs)[-1]
            ok = send_telegram("🧪 TIN THỬ, tín hiệu cũ, không vào lệnh.\n\n" + build_msg(PAIRS[0], ev, sign), True,
                               draw(PAIRS[0], ev, sign, *frames[:2]))
        else:
            ok = send_telegram("🧪 Bot Trading Geek đã kết nối Telegram. Hiện chưa có vùng nào để vẽ thử.", True)
        sys.exit(0 if ok else 1)

    state = load_state()
    weekly_heartbeat(state)
    daily_news(state, lambda text: send_telegram(text, ONLY_FIRST))
    errors = 0
    # bỏ qua cặp chắc chắn không có tin để gửi ở lượt này, đỡ tải Yahoo
    old = now - timedelta(minutes=MAX_AGE_MIN)
    pairs = [p for p in PAIRS if SEND_ORDER or touch_ok(p, now) or touch_ok(p, old)]
    print("Quét", len(pairs), "cặp")
    for pair in pairs:
        try:
            frames = get_frames(pair, now)
            if frames is None or min(map(len, frames)) < 60:
                print(pair, "không đủ dữ liệu"); errors += 1
                continue
            evs = scan_pair(pair, frames)
            print(pair, "nến M5 cuối", frames[0].index[-1], "| sự kiện trong cửa sổ:", len(evs))
            for sign, ev in evs:
                key = ev_key(pair, sign, ev)
                if key in state or now - ev["time"] > timedelta(minutes=MAX_AGE_MIN):
                    continue
                if ev["kind"] == "touch" and (not SEND_TOUCH or not touch_ok(pair, ev["time"])):
                    continue
                if ev["kind"] == "order" and not SEND_ORDER:
                    continue
                if ev["kind"] == "order" and ev["status"] in ("sl", "tp", "huy"):
                    continue  # đã xong hoặc đã hủy trước khi kịp gửi
                try:
                    photo = draw(pair, ev, sign, *frames[:2])
                except Exception as e:
                    print(pair, "lỗi vẽ ảnh:", repr(e)); photo = None
                if send_telegram(build_msg(pair, ev, sign), ONLY_FIRST, photo):
                    state[key] = "sent"
        except Exception as e:
            print(pair, "lỗi:", repr(e)); errors += 1
    save_state(state)
    if pairs and errors == len(pairs):
        sys.exit("Không quét được cặp nào")


if __name__ == "__main__":
    main()
