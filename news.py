"""Tin Telegram mỗi ngày: lịch tin đỏ (ảnh hưởng mạnh) từ 7:00 hôm nay đến 8:00 hôm sau, giờ VN.
Lấy dư 1 giờ để tin ra sát 7:00 hôm sau vẫn được báo trước.

Nguồn: file lịch tuần của Forex Factory, chỉ có Chủ nhật - thứ Bảy của tuần hiện tại.
Lỗi ở đây không được làm hỏng phần quét vùng: daily_news() tự bắt mọi lỗi.
"""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import requests

URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
START_H = 7                 # giờ VN bắt đầu
AVOID = timedelta(minutes=30)
WARN_AFTER = 4               # sau N lượt không tải được lịch thì báo cho người dùng
VN = timezone(timedelta(hours=7))
NY = ZoneInfo("America/New_York")
SESSIONS = [("PHIÊN Á SÁNG NAY", 7, 14), ("PHIÊN ÂU", 14, 19), ("PHIÊN MỸ", 19, 29), ("RẠNG SÁNG MAI", 29, 32)]  # giờ VN, 29 = 5:00 hôm sau
DAYS = ["thứ Hai", "thứ Ba", "thứ Tư", "thứ Năm", "thứ Sáu", "thứ Bảy", "Chủ nhật"]
# Họp lãi suất của mọi ngân hàng trung ương luôn được báo, kể cả khi nguồn không xếp mức đỏ.
BANK = ["federal funds rate", "refinancing rate", "bank rate", "cash rate", "policy rate", "overnight rate",
        "monetary policy statement", "rate statement", "fomc statement", "press conference"]
BANK_BAN = ["treasury", "prime minister"]
# Cụm đứng trước được xét trước. Không khớp cụm nào thì chỉ in tên gốc.
NAMES = [
    ("adp non-farm", "Việc làm tư nhân ADP"), ("non-farm employment", "Bảng lương phi nông nghiệp (NFP)"),
    ("average hourly earnings", "Thu nhập theo giờ"), ("unemployment rate", "Tỷ lệ thất nghiệp"),
    ("unemployment claims", "Đơn xin trợ cấp thất nghiệp"), ("claimant count", "Đơn xin trợ cấp thất nghiệp"),
    ("employment change", "Thay đổi việc làm"), ("jolts", "Số việc làm đang tuyển"),
    ("pce price", "Lạm phát PCE"), ("cpi", "Lạm phát CPI"), ("ppi", "Giá sản xuất PPI"),
    ("retail sales", "Doanh số bán lẻ"), ("gdp", "GDP"), ("pmi", "Chỉ số PMI"),
    ("boj outlook", "Báo cáo triển vọng BOJ"), ("boj summary", "Tóm tắt ý kiến họp BOJ"), ("boj policy rate", "Lãi suất Nhật (BOJ)"),
    ("minutes", "Biên bản họp ngân hàng trung ương"), ("boj press", "Họp báo BOJ"), ("press conference", "Họp báo ngân hàng trung ương"),
    ("federal funds rate", "Lãi suất Fed"), ("refinancing rate", "Lãi suất ECB"), ("bank rate", "Lãi suất Anh"),
    ("cash rate", "Lãi suất"), ("policy rate", "Lãi suất"), ("overnight rate", "Lãi suất Canada"),
    ("statement", "Tuyên bố chính sách"), ("speaks", "Phát biểu"), ("testifies", "Điều trần"),
]


def fetch_calendar():
    r = requests.get(URL, timeout=20, headers={"User-Agent": "Mozilla/5.0"})
    r.raise_for_status()
    return r.json()


def window(now):
    """Khoảng 25 giờ của ngày hiện tại, hoặc None nếu chưa tới 7:00 giờ VN hay là cuối tuần."""
    x = now.astimezone(VN)
    if x.hour < START_H or x.weekday() > 4:
        return None
    a = x.replace(hour=START_H, minute=0, second=0, microsecond=0)
    return a, a + timedelta(hours=25)


def wanted(e):
    n, imp = e["title"].lower(), e.get("impact")
    if imp == "High":
        return True
    if imp not in ("Medium", "Low"):
        return False
    return (any(k in n for k in BANK) and not any(k in n for k in BANK_BAN)) or (imp == "Medium" and "boj" in n)


def boj_decision(c, title):
    n = title.lower()
    return c == "JPY" and ("policy rate" in n or "monetary policy statement" in n)


def span(t, c, title):
    """Khoảng nên tránh. BOJ không có giờ công bố cố định (thường 9:30-11:00 giờ VN) nên tránh cả 9:00-12:00."""
    if boj_decision(c, title):
        d = (t + timedelta(days=1) if t.hour >= 12 else t).replace(minute=0, second=0, microsecond=0)
        return d.replace(hour=9), d.replace(hour=12)
    return t - AVOID, t + AVOID


def when(t, c, title):
    """Thời điểm dùng để xếp tin vào ngày và phiên. BOJ: giờ trong nguồn chỉ là ước tính, lấy đầu khoảng nên tránh."""
    return span(t, c, title)[0] if boj_decision(c, title) else t


def red_events(raw, a, b):
    """Tin cần báo trong [a, b): (giờ VN, đồng tiền, tên, đỏ?). Báo lỗi nếu file không phải của tuần này,
    để không nói nhầm 'không có tin'."""
    ev = [(datetime.fromisoformat(e["date"].replace("Z", "+00:00")), e) for e in raw]
    if any(t.tzinfo is None for t, _ in ev):
        raise ValueError("lịch thiếu múi giờ")
    d = a.astimezone(NY).date()
    sun = d - timedelta(days=(d.weekday() + 1) % 7)
    if not ev or not all(sun <= t.astimezone(NY).date() <= sun + timedelta(days=7) for t, _ in ev):
        raise ValueError("lịch không phải của tuần này")
    if not {e.get("impact") for _, e in ev} & {"High", "Medium", "Low"}:
        raise ValueError("lịch đổi định dạng mức ảnh hưởng")
    out = {(t.astimezone(VN), e["country"], e["title"], e["impact"] == "High") for t, e in ev if wanted(e)}
    return sorted((x for x in out if a <= when(*x[:3]) < b), key=lambda x: (when(*x[:3]), x))


def merge(spans):
    out = []
    for x, y in sorted(spans):
        if out and x <= out[-1][1]:
            out[-1][1] = max(out[-1][1], y)
        else:
            out.append([x, y])
    return out


def name(title):
    vn = next((v for k, v in NAMES if k in title.lower()), None)
    return f"{vn} – {title}" if vn else title


def build(ev, a, b):
    hm = lambda t: t.strftime("%H:%M") + ("" if t.date() == a.date() else f" ({t:%d/%m})")
    L = [f"📅 TIN LỚN – {DAYS[a.weekday()]} {a:%d/%m}", f"Từ {a:%H:%M} {a:%d/%m} đến {b:%H:%M} {b:%d/%m} (giờ VN)"]
    if not ev:
        L += ["", "✅ Không có tin lớn trong khoảng này."]
    else:
        base = a.replace(hour=0)
        for s, h0, h1 in SESSIONS:
            L += ["", s]
            n0 = len(L)
            for t, c, n, red in ev:
                boj = boj_decision(c, n)
                if base + timedelta(hours=h0) <= when(t, c, n) < base + timedelta(hours=h1):
                    L.append(f"{'🔴' if red else '🟠'} {'Khoảng 9:30-11:00' if boj else format(t, '%H:%M')}  {'Tất cả' if c == 'All' else c}  {name(n)}")
            if len(L) == n0:
                L.append("Không có tin lớn")
        L += ["", "⛔ TRÁNH GIAO DỊCH"]
        sp = [(span(t, c, n), c) for t, c, n, _ in ev]
        for x, y in merge([q for q, _ in sp]):
            hit = {c for (p, q), c in sp if x <= p and q <= y}
            if "CNY" in hit:   # không quét cặp CNY; tin Trung Quốc chủ yếu ảnh hưởng AUD và NZD
                hit = hit - {"CNY"} | {"AUD", "NZD"}
            cur = sorted("mọi đồng tiền" if c == "All" else c for c in hit)
            L.append(f"{hm(x)} – {hm(y)}: các cặp có {', '.join(cur)}")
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
