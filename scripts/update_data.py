"""関 浩哉選手（登録番号 4851）の応援ページ用データを公式サイトから作る。

GitHub Actions が 20 分ごとに動かし、data/<登録番号>.json を書き換える。
ページ（index.html）はこの JSON を読むだけで、ブラウザから公式サイトへは取りに行かない。

- Python の標準ライブラリだけで動く（pip 不要）
- 公式サイトに負荷をかけないよう、1 本ずつ 3 秒あけて取る
- 期別成績・コース別・過去 3 節は 1 日 1 回だけ取り、ほかの回は前回の JSON を使う
- 取れなかった項目は前回の値を残し、errors に書く（ページは日付で古さを判断する）

使い方: python scripts/update_data.py [登録番号] [--save-html DIR]
"""
from __future__ import annotations

import html as htmllib
import json
import pathlib
import re
import sys
import time
import unicodedata
import urllib.request
from datetime import date, datetime, timedelta, timezone

BASE = "https://www.boatrace.jp/owpc/pc"
JST = timezone(timedelta(hours=9))
INTERVAL = 3.0
UA = "Mozilla/5.0 (compatible; kids-cheer-page/2.0)"
ROOT = pathlib.Path(__file__).resolve().parent.parent

VENUES = {
    "01": "桐生", "02": "戸田", "03": "江戸川", "04": "平和島", "05": "多摩川", "06": "浜名湖",
    "07": "蒲郡", "08": "常滑", "09": "津", "10": "三国", "11": "びわこ", "12": "住之江",
    "13": "尼崎", "14": "鳴門", "15": "丸亀", "16": "児島", "17": "宮島", "18": "徳山",
    "19": "下関", "20": "若松", "21": "芦屋", "22": "福岡", "23": "唐津", "24": "大村",
}
GRADE_CLASS = {"SG": "SG", "G1": "G1", "G2": "G2", "G3": "G3", "ippan": "一般"}

_last = 0.0
_save_dir: pathlib.Path | None = None
errors: list[str] = []
requests_made = 0


# ---------------------------------------------------------------- 取得と文字の整え
def get(path: str) -> str | None:
    """公式サイトのページ。取れなければ None（errors に記録）。"""
    global _last, requests_made
    wait = INTERVAL - (time.monotonic() - _last)
    if wait > 0:
        time.sleep(wait)
    _last = time.monotonic()
    url = BASE + path
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "ja"})
            with urllib.request.urlopen(req, timeout=30) as res:
                body = res.read().decode("utf-8", errors="replace")
            requests_made += 1
            if _save_dir:
                name = re.sub(r"[^0-9A-Za-z]+", "_", path).strip("_")[:90]
                (_save_dir / f"{name}.html").write_text(body, encoding="utf-8")
            return body
        except OSError as e:
            if attempt == 2:
                errors.append(f"取得失敗 {path}: {e}")
            else:
                # 公式サイトが GitHub のサーバーに一時的に 403 を返すことがあるので、間をあけてやり直す
                time.sleep(20 if attempt == 0 else 45)
    return None


def text(fragment: str) -> str:
    """タグを除いた文字列（全角英数は半角に、空白は1つに）。"""
    s = htmllib.unescape(re.sub(r"<[^>]+>", " ", fragment or ""))
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", s)).strip()


def tds(fragment: str) -> list[str]:
    return [text(x) for x in re.findall(r"<td[^>]*>(.*?)</td>", fragment, re.S)]


def tbodies(h: str) -> list[str]:
    return re.findall(r"<tbody[^>]*>(.*?)</tbody>", h, re.S)


def section(h: str, label: str) -> str:
    """見出し label から次の見出しまで。"""
    i = h.find(f'mainLabel">{label}<')
    if i < 0:
        return ""
    j = h.find('class="title9"', i + 10)
    return h[i:j] if j > 0 else h[i:]


def grade_of(fragment: str) -> str:
    m = re.search(r"\bis-(SG|G1|G2|G3|ippan)([ab]?)\b", fragment)
    if not m:
        return "一般"
    if m.group(1) == "G1" and m.group(2) == "a":
        return "PG1"
    return GRADE_CLASS[m.group(1)]


def venue_of(fragment: str) -> tuple[str, str]:
    m = re.search(r"text_place\d_(\d{2})", fragment) or re.search(r"jcd=(\d{2})", fragment)
    jcd = m.group(1) if m else ""
    alt = re.search(r'alt="([^"]+)"', fragment)
    return jcd, VENUES.get(jcd) or (alt.group(1) if alt else "")


def iso(slash: str) -> str:
    return slash.replace("/", "-")


def hd(d: date) -> str:
    return d.strftime("%Y%m%d")


def person(name: str) -> str:
    return re.sub(r"\s+", " ", name).strip()


# ---------------------------------------------------------------- 各ページの読み取り
def parse_profile(h: str) -> dict:
    info = {text(k): text(v) for k, v in re.findall(r"<dt>(.*?)</dt>\s*<dd>(.*?)</dd>", h, re.S)}
    name = re.search(r'class="racer1_bodyName">(.*?)</p>', h, re.S)
    kana = re.search(r'class="racer1_bodyKana">(.*?)</p>', h, re.S)
    out = {
        "name": person(text(name.group(1))) if name else "",
        "kana": person(text(kana.group(1))) if kana else "",
        "grade": info.get("級別", ""),
        "branch": (info.get("支部", "") + "支部") if info.get("支部") else "",
        "term": info.get("登録期", ""),
    }
    today = None
    for tb in tbodies(section(h, "本日出走予定")):
        cells = re.findall(r"<td([^>]*)>(.*?)</td>", tb, re.S)
        d = re.search(r"\d{4}/\d{2}/\d{2}", tb)
        if not d:
            continue
        jcd, venue = venue_of(tb)
        title = next((text(b) for a, b in cells if "is-fBold" in a), "")
        rnos = sorted({int(x) for x in re.findall(r"racelist\?rno=(\d+)", tb)})
        today = {"date": iso(d.group(0)), "jcd": jcd, "venue": venue, "grade": grade_of(tb),
                 "title": title, "rnos": rnos}
    sched = []
    for tb in tbodies(section(h, "出場予定")):
        ds = re.findall(r"\d{4}/\d{2}/\d{2}", tb)
        if len(ds) < 2:
            continue
        cells = re.findall(r"<td([^>]*)>(.*?)</td>", tb, re.S)
        jcd, venue = venue_of(tb)
        sched.append({"start": iso(ds[0]), "end": iso(ds[1]), "jcd": jcd, "venue": venue,
                      "grade": grade_of(tb), "title": next((text(b) for a, b in cells if "is-fBold" in a), "")})
    return {"profile": out, "today": today, "schedule": sched}


def parse_raceindex(h: str, toban: str, day: date) -> dict:
    """その日のレース一覧：大会名・日程（日ごとの「初日」等）・その選手が出るレース。"""
    title = re.search(r'class="heading2_titleName">(.*?)<', h, re.S)
    head = re.search(r'class="heading2_title ([^"]*)"', h)
    days = []
    tabs = re.search(r'<div class="tab2 is-type1__3rdadd">(.*?)</ul>', h, re.S)
    for m, dd, label in re.findall(r"(\d{1,2})月(\d{1,2})日<span>(.*?)</span>", tabs.group(1) if tabs else ""):
        y = day.year + (1 if int(m) < day.month - 6 else -1 if int(m) > day.month + 6 else 0)
        days.append({"date": date(y, int(m), int(dd)).isoformat(), "label": text(label)})
    races = []
    for tb in tbodies(h):
        rno = re.search(r"racelist\?rno=(\d+)", tb)
        if not rno or f"toban={toban}" not in tb:
            continue
        cells = re.findall(r"<td[^>]*>(.*?)</td>", tb, re.S)
        members, boat = [], 0
        racer_cells = [c for c in cells if "racersearch/profile?toban=" in c]
        for i, c in enumerate(racer_cells[:6], 1):
            a = re.search(r"toban=(\d{4})[^>]*>(.*?)</a>", c, re.S)
            members.append(person(text(a.group(2))) if a else "")
            if a and a.group(1) == toban:
                boat = i
        deadline = next((text(c) for c in cells if re.fullmatch(r"\d{1,2}:\d{2}", text(c))), "")
        races.append({"rno": int(rno.group(1)), "boat": boat, "deadline": deadline, "members": members})
    return {"title": text(title.group(1)) if title else "", "grade": grade_of(head.group(1)) if head else "",
            "days": days, "races": races}


def race_heading(h: str) -> str:
    m = re.search(r'class="title16_titleDetail__add2020">(.*?)</h3>', h, re.S)
    if not m:
        return ""
    t = text(m.group(1))
    return re.sub(r"\s*\d{4}m$", "", t).strip()


def parse_result(h: str, toban: str) -> dict | None:
    """結果ページからその選手の着順・ST・進入コース。結果が出ていなければ None。"""
    mine = None
    for tb in tbodies(h):
        m = re.match(r"(\S+) ([1-6]) (\d{4}) (.+?)(?: (\d'[\d\"]+))?$", text(tb))
        if m and m.group(3) == toban:
            mine = {"pos": m.group(1), "boat": int(m.group(2)), "time": m.group(5) or ""}
    if not mine:
        return None
    course, st = 0, ""
    i = h.find("スタート情報")
    if i >= 0:
        tb = re.search(r"<tbody[^>]*>(.*?)</tbody>", h[i:], re.S)
        for c, (b, s) in enumerate(re.findall(r"([1-6])\s+(F?L?\.\d\d|F|L|K)", text(tb.group(1)) if tb else ""), 1):
            if int(b) == mine["boat"]:
                course, st = c, s
    km = re.search(r"決まり手</th>.*?<td[^>]*>(.*?)</td>", h, re.S)
    pos = mine["pos"]
    rank = int(pos) if pos.isdigit() else None
    return {"rank": rank, "rankText": f"{pos}着" if rank else pos, "boat": mine["boat"], "course": course,
            "st": st, "time": mine["time"],
            # 決まり手は1着の艇のもの。関選手が1着のときだけ載せる
            "kimarite": text(km.group(1)) if (km and rank == 1) else ""}


def parse_pointrank(h: str, toban: str) -> dict | None:
    rows = []
    for tb in tbodies(h):
        c = tds(tb)
        if len(c) >= 8 and c[0].isdigit() and re.fullmatch(r"\d{4}", c[1]):
            rows.append(c)
    if not rows:
        return None
    mine = next((c for c in rows if c[1] == toban), None)
    if not mine:
        return None
    as_of = re.search(r">\s*([^<>]{1,20}時点)", h)
    border = next((c[4] for c in rows if c[0] == "18"), "")

    def num(x):
        try:
            return float(x)
        except ValueError:
            return None
    return {"asOf": text(as_of.group(1)) if as_of else "", "rank": int(mine[0]), "total": len(rows),
            "rate": num(mine[4]), "record": mine[5].replace(" ", ""), "points": int(mine[6]) if mine[6].isdigit() else None,
            "minus": int(mine[7]) if mine[7].isdigit() else 0, "border18": num(border)}


def parse_back3(h: str) -> dict:
    past = []
    for tb in tbodies(section(h, "過去3節成績")):
        ds = re.findall(r"\d{4}/\d{2}/\d{2}", tb)
        if len(ds) < 2:
            continue
        cells = re.findall(r"<td([^>]*)>(.*?)</td>", tb, re.S)
        jcd, venue = venue_of(tb)
        title = next((text(b) for a, b in cells if "is-fBold" in a), "")
        record = text(cells[-1][1]) if cells else ""
        past.append({"start": iso(ds[0]), "end": iso(ds[1]), "jcd": jcd, "venue": venue, "grade": grade_of(tb),
                     "title": title, "record": record.split()})
    win = None
    for tb in tbodies(section(h, "直近の優勝情報")):
        d = re.search(r"\d{4}/\d{2}/\d{2}", tb)
        if d:
            cells = re.findall(r"<td([^>]*)>(.*?)</td>", tb, re.S)
            jcd, venue = venue_of(tb)
            win = {"date": iso(d.group(0)), "venue": venue, "grade": grade_of(tb),
                   "title": next((text(b) for a, b in cells if "is-fBold" in a), "")}
            break
    return {"past3": past, "recentWin": win}


def parse_season(h: str) -> dict | None:
    t = text(h)
    def pick(pat):
        m = re.search(pat, t)
        return m.group(1) if m else ""
    out = {
        "period": pick(r"集計期間[:：]\s*([\d/]+\s*-\s*[\d/]+)").replace(" ", ""),
        "winRate": pick(r"勝率 (\d+\.\d+)"),
        "quinella": pick(r"2連対率 ([\d.]+%)"),
        "trio": pick(r"3連対率 ([\d.]+%)"),
        "runs": pick(r"出走回数 (\d+)回"),
        "finals": pick(r"優出回数 (\d+)回"),
        "wins": pick(r"優勝回数 (\d+)回"),
        "avgSt": pick(r"平均スタートタイミング (\d?\.\d+)"),
        "firstRate": pick(r"1着 ([\d.]+%)"),
    }
    return out if out["winRate"] else None


def parse_course(h: str) -> list[dict] | None:
    tables = {}
    for tb in re.findall(r"<table.*?</table>", h, re.S):
        t = text(tb)
        for key in ("コース別進入率", "コース別3連対率", "コース別平均スタートタイミング"):
            if t.startswith(key):
                tables[key] = t
    if "コース別3連対率" not in tables:
        return None
    def series(key, pat):
        return {int(a): b for a, b in re.findall(pat, tables.get(key, ""))}
    trio = series("コース別3連対率", r"\b([1-6]) ([\d.]+)%")
    st = series("コース別平均スタートタイミング", r"\b([1-6]) (\d\.\d\d)")
    entry = series("コース別進入率", r"\b([1-6]) ([\d.]+)%")
    return [{"course": c, "trio": float(trio[c]) if c in trio else None, "st": st.get(c, ""),
             "entry": float(entry[c]) if c in entry else None} for c in range(1, 7)]


# ---------------------------------------------------------------- 組み立て
def race_detail(jcd: str, day: date, race: dict, toban: str, want_result: bool) -> dict:
    """1レース分：レース名、結果（出ていれば）。"""
    r = dict(race)
    r["status"] = "before"
    if want_result:
        h = get(f"/race/raceresult?rno={race['rno']}&jcd={jcd}&hd={hd(day)}")
        res = parse_result(h, toban) if h else None
        if h:
            r["raceName"] = race_heading(h) or r.get("raceName", "")
        if res:
            r.update(res)
            r["status"] = "done"
            return r
    if not r.get("raceName"):
        h = get(f"/race/racelist?rno={race['rno']}&jcd={jcd}&hd={hd(day)}")
        if h:
            r["raceName"] = race_heading(h)
    return r


def main() -> int:
    global _save_dir
    args = [a for a in sys.argv[1:]]
    if "--save-html" in args:
        i = args.index("--save-html")
        _save_dir = pathlib.Path(args[i + 1])
        _save_dir.mkdir(parents=True, exist_ok=True)
        del args[i:i + 2]
    toban = args[0] if args else "4851"
    out_path = ROOT / "data" / f"{toban}.json"
    prev = json.loads(out_path.read_text(encoding="utf-8")) if out_path.exists() else {}

    now = datetime.now(JST)
    today = now.date()
    tomorrow = today + timedelta(days=1)
    data = {
        "version": 2, "toban": toban, "generatedAt": now.isoformat(timespec="seconds"),
        "date": today.isoformat(),
        "profile": prev.get("profile") or {}, "series": None, "todayRaces": [], "standing": None,
        "tomorrow": None, "upcoming": prev.get("upcoming") or [], "past3": prev.get("past3") or [],
        "recentWin": prev.get("recentWin"), "season": prev.get("season"), "course": prev.get("course"),
        "slowDate": prev.get("slowDate", ""), "errors": [],
    }

    # 1) プロフィール（本日出走予定・出場予定）
    prof = None
    h = get(f"/data/racersearch/profile?toban={toban}")
    if h and "racer1_bodyName" in h:
        prof = parse_profile(h)
        data["profile"] = prof["profile"]
        data["upcoming"] = prof["schedule"]
    else:
        errors.append("プロフィールが読めませんでした")

    # 2) 今日の大会を決める：本日出走予定 → 前回のデータの大会（期間内なら）
    cur = None
    if prof and prof["today"] and prof["today"]["date"] == today.isoformat():
        t = prof["today"]
        cur = {"jcd": t["jcd"], "venue": t["venue"], "grade": t["grade"], "title": t["title"]}
    elif prev.get("series") and prev["series"].get("start", "") <= today.isoformat() <= prev["series"].get("end", ""):
        s = prev["series"]
        cur = {k: s[k] for k in ("jcd", "venue", "grade", "title")}
    elif prof is None and prev.get("upcoming"):
        s = next((x for x in prev["upcoming"] if x["start"] <= today.isoformat() <= x["end"]), None)
        if s:
            cur = {k: s[k] for k in ("jcd", "venue", "grade", "title")}

    if cur:
        h = get(f"/race/raceindex?jcd={cur['jcd']}&hd={hd(today)}")
        idx = parse_raceindex(h, toban, today) if h else None
        if idx and idx["days"]:
            label = next((d["label"] for d in idx["days"] if d["date"] == today.isoformat()), "")
            data["series"] = {**cur, "title": idx["title"] or cur["title"], "grade": idx["grade"] or cur["grade"],
                              "start": idx["days"][0]["date"], "end": idx["days"][-1]["date"],
                              "days": idx["days"], "todayLabel": label}
            races = idx["races"]
            if not races and prof and prof["today"]:
                races = [{"rno": n, "boat": 0, "deadline": "", "members": []} for n in prof["today"]["rnos"]]
            prev_done = {r["rno"]: r for r in (prev.get("todayRaces") or [])
                         if prev.get("date") == today.isoformat() and r.get("status") == "done"}
            for race in sorted(races, key=lambda r: r["rno"]):
                if race["rno"] in prev_done:          # 結果が出たレースは取り直さない
                    data["todayRaces"].append(prev_done[race["rno"]])
                    continue
                passed = bool(race["deadline"]) and now.strftime("%H:%M") >= race["deadline"].zfill(5)
                data["todayRaces"].append(race_detail(cur["jcd"], today, race, toban, want_result=passed))
            h = get(f"/race/pointrank?jcd={cur['jcd']}&hd={hd(today)}")
            data["standing"] = parse_pointrank(h, toban) if h else None
        else:
            errors.append("今日のレース一覧が読めませんでした")
            if prev.get("date") == today.isoformat():
                for k in ("series", "todayRaces", "standing"):
                    data[k] = prev.get(k)

    # 3) あしたのレース：今の大会があした も続く、または あした 大会が始まる
    t_src = None
    if data["series"] and any(d["date"] == tomorrow.isoformat() for d in data["series"]["days"]):
        t_src = data["series"]
    else:
        t_src = next((s for s in data["upcoming"] if s["start"] == tomorrow.isoformat()), None)
    if t_src:
        h = get(f"/race/raceindex?jcd={t_src['jcd']}&hd={hd(tomorrow)}")
        idx = parse_raceindex(h, toban, tomorrow) if h else None
        label = ""
        if idx:
            label = next((d["label"] for d in idx["days"] if d["date"] == tomorrow.isoformat()), "")
        tom = {"date": tomorrow.isoformat(), "jcd": t_src["jcd"], "venue": t_src["venue"],
               "grade": (idx and idx["grade"]) or t_src["grade"], "title": (idx and idx["title"]) or t_src["title"],
               "dayLabel": label, "races": []}
        if idx and idx["races"]:
            for race in idx["races"]:
                tom["races"].append(race_detail(t_src["jcd"], tomorrow, race, toban, want_result=False))
        data["tomorrow"] = tom

    # 4) 期別・コース別・過去3節は 1 日 1 回
    if data["slowDate"] != today.isoformat() or not data["season"]:
        ok = True
        h = get(f"/data/racersearch/back3?toban={toban}")
        if h:
            b = parse_back3(h)
            if b["past3"]:
                data["past3"] = b["past3"]
            data["recentWin"] = b["recentWin"] or data["recentWin"]
        else:
            ok = False
        h = get(f"/data/racersearch/season?toban={toban}")
        s = parse_season(h) if h else None
        if s:
            data["season"] = s
        else:
            ok = False
        h = get(f"/data/racersearch/course?toban={toban}")
        c = parse_course(h) if h else None
        if c:
            data["course"] = c
        else:
            ok = False
        if ok:
            data["slowDate"] = today.isoformat()

    data["errors"] = errors
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"ok: {out_path.name} requests={requests_made} errors={len(errors)}")
    for e in errors:
        print("  -", e)
    # プロフィールすら取れないときは失敗として知らせる（前回の JSON は残る）
    return 0 if prof else 1


if __name__ == "__main__":
    sys.exit(main())
