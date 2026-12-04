#!/usr/bin/env python3
"""Fetch current reservation dates/time slots from each boutique and update data.json.

- Visit dates and time slots are read from the official reservation pages.
- Request periods are computed from each store's weekly rule (see RULES).
- New official notices are written to alerts.md so the workflow can open an issue.
- On any fetch failure the previous values are kept and the failure is reported.
"""
import datetime as dt
import html
import http.cookiejar
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data.json"
ALERTS = ROOT / "alerts.md"
JST = dt.timezone(dt.timedelta(hours=9))
UA = "Mozilla/5.0 (compatible; reservation-link-list/1.0; +https://github.com/yusei098123/rolex-reservation-links)"

# Weekly request window relative to the Monday of the visit week:
# (start offset days, start time, end offset days, end time)
RULES = {
    "lexia": (-14, "11:00", -8, "23:59"),
    "omotesando": (-13, "11:00", -8, "23:59"),
    "hilton": (-12, "10:00", -8, "23:59"),
    "sogo": (-14, "10:00", -8, "23:59"),
}

NOTICE_SITES = {
    "lexia": "https://www.rolexboutique-lexia.jp/",
    "omotesando": "https://www.rolexboutique-omotesando-tokyo.jp/rolex/",
    "hilton": "https://www.rolexboutique-hiltonplaza-osaka.jp/",
    "sogo": "https://www.rolexboutique-sogo-seibu.jp/",
    "im": "https://www.rolexboutique-im.jp/",
}

WD = "月火水木金土日"


def opener():
    o = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    o.addheaders = [("User-Agent", UA), ("Accept-Language", "ja")]
    return o


def fetch(o, url, data=None):
    body = urllib.parse.urlencode(data).encode() if data else None
    with o.open(url, body, timeout=30) as r:
        return r.read().decode("utf-8", "ignore")


def fetch_slots(select_url, func):
    """Return (sorted visit dates, ordered unique time slots) for one reservation type."""
    o = opener()
    page = fetch(o, select_url)
    form = re.search(r'<form[^>]*action="([^"]+/reservation)"', page)
    token = re.search(r'name="_token" value="([^"]+)"', page)
    if not form or not token:
        raise RuntimeError("予約フォームが見つかりません")
    time.sleep(1)
    page = fetch(o, html.unescape(form.group(1)),
                 {"_token": token.group(1), "is_selected": "true", "func_distinction": str(func)})
    dates = sorted(set(re.findall(r'<option[^>]*value="(\d{4}-\d{2}-\d{2}) 00:00:00"', page)))
    # Time options are listed per date as <option value="id" class="YYYY-MM-DD 00:00:00">HH:MM</option>
    slots = []
    for t in re.findall(r'<option[^>]*class="\d{4}-\d{2}-\d{2} 00:00:00"[^>]*>\s*(\d{1,2}:\d{2})', page):
        if t not in slots:
            slots.append(t)
    slots.sort(key=lambda s: int(s.replace(":", "")))
    if "ご希望来店日" not in page:
        raise RuntimeError("日程選択ページを開けませんでした")
    return dates, slots


def request_window(rule, first_date):
    d = dt.date.fromisoformat(first_date)
    monday = d - dt.timedelta(days=d.weekday())
    s_off, s_t, e_off, e_t = RULES[rule]
    s = dt.datetime.combine(monday + dt.timedelta(days=s_off), dt.time.fromisoformat(s_t), JST)
    e = dt.datetime.combine(monday + dt.timedelta(days=e_off), dt.time.fromisoformat(e_t), JST)
    return {"start": s.isoformat(), "end": e.isoformat()}


def md(d):
    d = dt.date.fromisoformat(d)
    return f"{d.month}/{d.day}（{WD[d.weekday()]}）"


def days_text(dates):
    if not dates:
        return "—"
    start = dt.date.fromisoformat(dates[0])
    week = {(start + dt.timedelta(days=i)).isoformat() for i in range(7)}
    missing = sorted(week - set(dates))
    if not missing:
        return "月〜日"
    return "・".join(md(m) for m in missing) + "は選べません"


def check_notices(data, alerts):
    known = data.setdefault("notices", {})
    for site, url in NOTICE_SITES.items():
        try:
            page = fetch(opener(), url)
        except Exception as e:  # noqa: BLE001
            alerts.append(f"- お知らせ一覧を取得できませんでした（{site}）：{e}")
            continue
        found = []
        for href, text in re.findall(r'href="([^"]*info/20\d\d/\d\d/\d+\.html)"[^>]*>(.*?)</a>', page, re.S):
            full = urllib.parse.urljoin(url, href)
            title = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text))).strip()
            if full not in [f["url"] for f in found]:
                found.append({"url": full, "title": title})
        old = {n["url"] for n in known.get(site, [])}
        if site in known:
            for n in found:
                if n["url"] not in old:
                    alerts.append(f"- 新しいお知らせ（{site}）：[{n['title']}]({n['url']})")
        known[site] = found
        time.sleep(1)


def main():
    data = json.loads(DATA.read_text(encoding="utf-8"))
    before = json.dumps(data, ensure_ascii=False, sort_keys=True)
    alerts = []
    now = dt.datetime.now(JST)

    for s in data["stores"]:
        auto = s.get("auto")
        if not auto:
            continue
        try:
            dates, slots = fetch_slots(auto["select_url"], auto.get("func", 1))
            extra = ""
            if auto.get("daytona_func"):
                _, dslots = fetch_slots(auto["select_url"], auto["daytona_func"])
                if dslots:
                    extra = "デイトナ専用枠：" + " / ".join(dslots)
            if dates:
                s["visit"] = f"{md(dates[0])}〜{md(dates[-1])}"
                s["days"] = days_text(dates)
                s["request"] = request_window(auto["rule"], dates[0])
            else:
                s["visit"] = "選べる日がありません（受付外）"
                s["days"] = "—"
                s["request"] = None
                alerts.append(f"- {s['name']}：予約ページで選べる来店日がありません。休止の可能性があります。")
            s["slots"] = " / ".join(slots) if slots else "—"
            s["slots_extra"] = extra
            s["fetched_at"] = now.isoformat(timespec="minutes")
            s["fetch_ok"] = True
        except Exception as e:  # noqa: BLE001
            s["fetch_ok"] = False
            alerts.append(f"- {s['name']}：予約ページを取得できませんでした（前回の情報のまま）：{e}")
        time.sleep(2)

    check_notices(data, alerts)

    after_core = json.dumps({**data, "checked_at": None, "stores": [{**x, "fetched_at": None} for x in data["stores"]]},
                            ensure_ascii=False, sort_keys=True)
    before_core = json.loads(before)
    before_core = json.dumps({**before_core, "checked_at": None,
                              "stores": [{**x, "fetched_at": None} for x in before_core["stores"]]},
                             ensure_ascii=False, sort_keys=True)
    data["checked_at"] = now.isoformat(timespec="minutes")
    if after_core != before_core:
        data["updated_at"] = now.isoformat(timespec="minutes")
    DATA.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    if alerts:
        ALERTS.write_text("自動チェックで確認が必要な点がありました。\n\n" + "\n".join(alerts) + "\n", encoding="utf-8")
    print("\n".join(alerts) or "no alerts")
    return 0


if __name__ == "__main__":
    sys.exit(main())
