"""Tin Telegram mỗi ngày: lịch tin đỏ (ảnh hưởng mạnh) từ 12:00 hôm nay đến 13:00 hôm sau, giờ VN.
Lấy dư 1 giờ để tin ra sát 12:00 hôm sau vẫn được báo trước.

Nguồn: file lịch tuần của Forex Factory, chỉ có Chủ nhật - thứ Bảy của tuần hiện tại.
Lỗi ở đây không được làm hỏng phần quét vùng: daily_news() tự bắt mọi lỗi.
"""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import requests

URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
START_H = 12                 # giờ VN bắt đầu
AVOID = timedelta(minutes=30)
WARN_AFTER = 4               # sau N lượt không tải được lịch thì báo cho người dùng
VN = timezone(timedelta(hours=7))
NY = ZoneInfo("America/New_York")
SESSIONS = [("CHIỀU NAY VÀ PHIÊN ÂU", 12, 19), ("PHIÊN MỸ", 19, 29), ("PHIÊN Á SÁNG HÔM SAU", 29, 37)]  # giờ VN, 29 = 5:00 hôm sau
DAYS = ["thứ Hai", "thứ Ba", "thứ Tư", "thứ Năm", "thứ Sáu", "thứ Bảy", "Chủ nhật"]
# Cụm đứng trước được xét trước. Không khớp cụm nào thì chỉ in tên gốc.
NAMES = [
    ("adp non-farm", "Việc làm tư nhân ADP"), ("non-farm employment", "Bảng lương phi nông nghiệp (NFP)"),
    ("average hourly earnings", "Thu nhập theo giờ"), ("unemployment rate", "Tỷ lệ thất nghiệp"),
    ("unemployment claims", "Đơn xin trợ cấp thất nghiệp"), ("claimant count", "Đơn xin trợ cấp thất nghiệp"),
    ("employment change", "Thay đổi việc làm"), ("jolts", "Số việc làm đang tuyển"),
    ("pce price", "Lạm phát PCE"), ("cpi", "Lạm phát CPI"), ("ppi", "Giá sản xuất PPI"),
    ("retail sales", "Doanh số bán lẻ"), ("gdp", "GDP"), ("pmi", "Chỉ số PMI"),
    ("minutes", "Biên bản họp ngân hàng trung ương"), ("press conference", "Họp báo ngân hàng trung ương"),
    ("federal funds rate", "Lãi suất Fed"), ("refinancing rate", "Lãi suất ECB"), ("bank rate", "Lãi suất Anh"),
    ("cash rate", "Lãi suất"), ("policy rate", "Lãi suất"), ("overnight rate", "Lãi suất Canada"),
    ("statement", "Tuyên bố chính sách"), ("speaks", "Phát biểu"), ("testifies", "Điều trần"),
]


def fetch_calendar():
    r = requests.get(URL, timeout=20, headers={"User-Agent": "Mozilla/5.0"})
    r.raise_for_status()
    return r.json()


def window(now):
    """Khoảng 25 giờ của ngày hiện tại, hoặc None nếu chưa tới 12:00 giờ VN hay là cuối tuần."""
    x = now.astimezone(VN)
    if x.hour < START_H or x.weekday() > 4:
        return None
    a = x.replace(hour=START_H, minute=0, second=0, microsecond=0)
    return a, a + timedelta(hours=25)


def red_events(raw, a, b):
    """Tin đỏ trong [a, b). Báo lỗi nếu file không phải của tuần này, để không nói nhầm 'không có tin'."""
    ev = [(datetime.fromisoformat(e["date"].replace("Z", "+00:00")), e) for e in raw]
    if any(t.tzinfo is None for t, _ in ev):
        raise ValueError("lịch thiếu múi giờ")
    d = a.astimezone(NY).date()
    sun = d - timedelta(days=(d.weekday() + 1) % 7)
    if not ev or not all(sun <= t.astimezone(NY).date() <= sun + timedelta(days=7) for t, _ in ev):
        raise ValueError("lịch không phải của tuần này")
    if not {e.get("impact") for _, e in ev} & {"High", "Medium", "Low"}:
        raise ValueError("lịch đổi định dạng mức ảnh hưởng")
    out = {(t.astimezone(VN), e["country"], e["title"]) for t, e in ev if e.get("impact") == "High" and a <= t < b}
    return sorted(out)


def merge(times):
    out = []
    for t in sorted(times):
        if out and t - AVOID <= out[-1][1]:
            out[-1][1] = t + AVOID
        else:
            out.append([t - AVOID, t + AVOID])
    return out


def name(title):
    vn = next((v for k, v in NAMES if k in title.lower()), None)
    return f"{vn} – {title}" if vn else title


def build(ev, a, b):
    hm = lambda t: t.strftime("%H:%M") + ("" if t.date() == a.date() else f" ({t:%d/%m})")
    L = [f"📅 TIN LỚN – {DAYS[a.weekday()]} {a:%d/%m}", f"Từ {a:%H:%M} {a:%d/%m} đến {b:%H:%M} {b:%d/%m} (giờ VN)"]
    if not ev:
        L += ["", "✅ Không có tin đỏ trong khoảng này."]
    else:
        base = a.replace(hour=0)
        for s, h0, h1 in SESSIONS:
            L += ["", s]
            part = [e for e in ev if base + timedelta(hours=h0) <= e[0] < base + timedelta(hours=h1)]
            L += [f"🔴 {t:%H:%M}  {'Tất cả' if c == 'All' else c}  {name(n)}" for t, c, n in part] or ["Không có tin đỏ"]
        L += ["", "⛔ TRÁNH GIAO DỊCH"]
        for x, y in merge({e[0] for e in ev}):
            cur = sorted({"mọi đồng tiền" if e[1] == "All" else e[1] for e in ev if x <= e[0] <= y})
            L.append(f"{hm(x)} – {hm(y)}: các cặp có {', '.join(cur)}")
    if a.weekday() == 4:
        L += ["", "Chưa gồm sáng thứ Hai."]
    return "\n".join(L + ["", "Nguồn: Forex Factory. Giờ ra tin có thể thay đổi."])


def daily_news(state, send, now=None):
    """Gửi 1 tin mỗi ngày. Lỗi thì lượt quét sau thử lại; lỗi nhiều lượt liền thì báo một lần."""
    try:
        w = window(now or datetime.now(timezone.utc))
        if w is None:
            return
        day = w[0].strftime("%Y-%m-%d")
        if state.get("_news") == day:
            return
        try:
            text = build(red_events(fetch_calendar(), *w), *w)
        except Exception as e:
            old = state.get("_news_err", "").split("|")
            n = int(old[1]) + 1 if old[0] == day else 1
            print("Lịch tin lỗi lần", n, repr(e))
            if n == WARN_AFTER:
                send("⚠️ Hôm nay bot chưa lấy được lịch tin lớn. Hãy tự xem forexfactory.com/calendar trước khi giao dịch.")
            state["_news_err"] = f"{day}|{n}"
            return
        if send(text):
            state["_news"] = day
            state.pop("_news_err", None)
            print("Đã gửi lịch tin", day)
    except Exception as e:
        print("Lịch tin lỗi:", repr(e))
