#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
深圳线下活动聚合 -> iCalendar 订阅源（零新账号）
- 数据源：RSSHub 公共实例（feeds.json 可配置）
- 解析：正则（豆瓣同城描述已半结构化，无需 LLM / API Key）
- 产出：events.json（去重状态）、public/events.ics（日历订阅）、public/index.html（看板）

用法：python shenzhen_events.py
"""
import json
import re
import os
import sys
import html
import hashlib
import datetime
import time
import urllib.request
from urllib.parse import quote
import urllib.error
import xml.etree.ElementTree as ET

BASE = os.path.dirname(os.path.abspath(__file__))
FEEDS_FILE = os.path.join(BASE, "feeds.json")
STATE_FILE = os.path.join(BASE, "events.json")
# 手动补录：小红书 / 公众号等抓不到的活动，人工维护这个文件，每次运行合并入库
MANUAL_FILE = os.path.join(BASE, "manual_events.json")
# 产物输出到项目根目录：便于 GitHub Pages（main 分支 /(root)）直接 serve，
# 也便于本地直接双击 index.html 预览。
ICS_FILE = os.path.join(BASE, "events.ics")
HTML_FILE = os.path.join(BASE, "index.html")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")

# 深圳真实行政区 -> 计划单选值
PLAN_DISTRICTS = {
    "福田区": "福田", "南山区": "南山", "罗湖区": "罗湖",
    "宝安区": "宝安", "龙华区": "龙华", "龙岗区": "龙岗",
    "坪山区": "其他", "盐田区": "其他", "光明区": "其他", "大鹏新区": "其他",
}
# 豆瓣类型 -> 计划类型
TYPE_MAP = {
    "展览": "展览", "音乐": "演出", "戏剧": "演出", "电影": "演出", "话剧": "演出",
    "讲座": "讲座", "课程": "讲座", "沙龙": "讲座",
    "聚会": "其他", "运动": "其他", "旅行": "其他", "公益": "其他",
    "市集": "市集", "亲子": "亲子",
}
PLAN_TYPES = ["展览", "演出", "讲座", "市集", "亲子", "其他"]


def clip(s, n=800):
    """清理 HTML 残留并截断，作为活动介绍文案。"""
    s = re.sub(r"<[^>]+>", " ", s or "")
    s = re.sub(r"\s+", " ", s).strip()
    return s[:n] + ("…" if len(s) > n else "")


# 常见场馆/地标 -> 行政区（给区域仍是"其他"的深圳活动补齐区域标注）
DISTRICT_HINTS = [
    ("南山", ("海上世界", "蛇口", "华侨城", "世界之窗", "欢乐谷", "深圳湾", "人才公园",
             "万象天地", "何香凝", "南山", "文化创意园", "西丽", "留仙洞")),
    ("福田", ("市民中心", "莲花山", "深圳音乐厅", "关山月", "福田", "深业上城", "会展中心",
             "中心书城", "深圳图书馆", "当代艺术", "香蜜", "COCO Park")),
    ("罗湖", ("罗湖", "东门", "万象城", "深圳大剧院", "梧桐山", "洪湖")),
    ("宝安", ("宝安", "欢乐港湾", "海滨文化公园", "国际机场", "F518", "西湾")),
    ("龙华", ("龙华", "观澜", "大浪", "民治", "白石龙")),
    ("龙岗", ("龙岗", "大运", "坂田", "布吉", "甘坑")),
    ("盐田", ("盐田", "大梅沙", "小梅沙", "中英街")),
    ("坪山", ("坪山",)),
    ("光明", ("光明", "虹桥公园")),
    ("大鹏", ("大鹏", "较场尾", "金沙湾")),
]


def enrich_district(ev):
    """city=深圳 且区域仍是"其他"时，按标题/地点里的场馆关键词补行政区。幂等。"""
    if ev.get("city") != "深圳" or ev.get("district") not in ("", "其他"):
        return
    text = (ev.get("title") or "") + " " + (ev.get("location") or "")
    for name, keys in DISTRICT_HINTS:
        if any(k in text for k in keys):
            ev["district_raw"] = name + ("新区" if name == "大鹏" else "区")
            ev["district"] = name
            return


def load_manual():
    """手动补录活动（manual_events.json）。缺字段给默认值。
    id 用 man: + 标题哈希：公众号捕捉常从同一篇盘点文章里拆出多个活动，
    链接相同，按链接算 id 会互相覆盖（一篇文章 N 个活动只剩 1 个）；
    手动条目的唯一性在标题，链接只做展示跳转用。"""
    if not os.path.exists(MANUAL_FILE):
        return []
    with open(MANUAL_FILE, encoding="utf-8") as f:
        data = json.load(f)
    evs = []
    for raw in data.get("events", []):
        ev = dict(raw)
        ev.setdefault("city", "深圳")
        ev.setdefault("source", "手动补录")
        ev.setdefault("district_raw", "")
        ev.setdefault("district", "其他")
        ev.setdefault("category", "其他")
        ev.setdefault("is_free", "未知")
        ev.setdefault("price", "")
        ev.setdefault("location", "")
        ev.setdefault("intro", "")
        title_key = re.sub(r"\s+", "", (raw.get("title") or "").strip().lower())
        ev["id"] = "man:" + hashlib.md5(title_key.encode("utf-8")).hexdigest()[:16]
        evs.append(ev)
    return evs


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", "replace")


def parse_douban_event(item):
    title = (item.findtext("title") or "").strip()
    link = (item.findtext("link") or "").strip()
    desc = item.findtext("description") or ""
    text = re.sub(r"<[^>]+>", " ", desc)
    text = re.sub(r"\s+", " ", text).strip()
    m = re.search(
        r"(\d{4}-\d{2}-\d{2})(?:\s*(?:~|至|—|-)\s*(\d{4}-\d{2}-\d{2}))?"
        r"\s*/\s*(.*?)\s*/\s*(.*?)\s*/\s*(.*)$",
        text,
    )
    if not m:
        return None
    date_start = m.group(1)
    date_end = m.group(2)
    place = (m.group(3) or "").strip()
    dtype = (m.group(4) or "").strip()
    price = (m.group(5) or "").strip()

    district_raw = "其他"
    location = place
    sp = place.split(" ", 1)
    if sp[0].endswith("区"):
        district_raw = sp[0]
        location = sp[1].strip() if len(sp) > 1 else ""

    district = PLAN_DISTRICTS.get(district_raw, "其他")
    category = TYPE_MAP.get(dtype, "其他")
    if category not in PLAN_TYPES:
        category = "其他"
    if any(k in title for k in ("亲子", "儿童", "少儿")):
        category = "亲子"

    if "免费" in price:
        is_free = "免费"
    elif re.search(r"\d", price):
        is_free = "收费"
    else:
        is_free = "未知"

    return {
        "title": title,
        "date_start": date_start,
        "date_end": date_end,
        "district_raw": district_raw,
        "district": district,
        "location": location,
        "category": category,
        "price": price,
        "is_free": is_free,
        "intro": clip(text),
        "link": link,
    }


def fetch_html(url, retries=2):
    """抓 HTML。政府站对境外/云机房 IP 时常 reset，加少量重试；
    本地宝有反爬风控，重试反而会激怒它，调用时传 retries=0。"""
    last = None
    for i in range(retries + 1):
        try:
            u = "http://" + url[8:] if url.startswith("https://") else url
            req = urllib.request.Request(u, headers={
                "User-Agent": UA,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "zh-CN,zh;q=0.9",
            })
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.read().decode("utf-8", "replace")
        except Exception as e:
            last = e
            if i < retries:
                time.sleep(2 + 3 * i)
    raise last


def _gov_category(title):
    if any(k in title for k in ("展览", "画展", "艺术展", "美术展")):
        return "展览"
    if any(k in title for k in ("演出", "戏曲", "戏剧", "话剧", "音乐会", "歌舞", "展演", "杂技")):
        return "演出"
    if any(k in title for k in ("讲座", "读书", "论坛", "沙龙", "分享", "讲坛")):
        return "讲座"
    if "市集" in title:
        return "市集"
    if any(k in title for k in ("亲子", "儿童", "少儿", "研学")):
        return "亲子"
    return "其他"


def _gov_free(title):
    if re.search(r"收费|购票|票价|门票|¥|\d+\s*元", title):
        return "收费"
    return "免费"


GOV_KEYWORDS = ("展览", "活动", "演出", "展", "戏曲", "戏剧", "读书", "市集",
                "音乐", "美术", "文化", "开幕", "启幕", "赛事", "比赛", "展演")


def parse_gov_event(feed):
    """解析深圳文旅局官网 HTML 列表页（文化服务 / 工作动态）。
    政府站活动为新闻稿式，仅列表级信息：标题 + 发布日期 + 链接。
    类型按标题关键词判定；是否免费默认'免费'（官方活动绝大多数为免费）。"""
    raw = fetch_html(feed["url"])
    out = []
    for m in re.finditer(r"<li[^>]*>(.*?)</li>", raw, re.S):
        blk = m.group(1)
        a = re.search(
            r'<a[^>]*href=["\']([^"\']+)["\'][^>]*?(?:title=["\']([^"\']*)["\'])?>(.*?)</a>',
            blk, re.S)
        if not a:
            continue
        href, title_attr, inner = a.group(1), a.group(2) or "", a.group(3) or ""
        title = (title_attr or re.sub(r"<[^>]+>", "", inner)).strip()
        if not title:
            continue
        dm = re.search(r"\d{4}[-/年]\d{1,2}[-/月]\d{1,2}", blk)
        if not dm:
            continue
        if not any(k in title for k in GOV_KEYWORDS):
            continue
        date = dm.group(0).replace("年", "-").replace("月", "-").replace("日", "").replace("/", "-")
        parts = re.split(r"[-/]", date)
        if len(parts) != 3:
            continue
        try:
            date = "%04d-%02d-%02d" % (int(parts[0]), int(parts[1]), int(parts[2]))
        except ValueError:
            continue
        if href.startswith("/"):
            href = "http://wtl.sz.gov.cn" + href
        elif href.startswith("//"):
            href = "http:" + href
        out.append({
            "title": title,
            "date_start": date,
            "date_end": None,
            "district_raw": "其他",
            "district": "其他",
            "location": "",
            "category": _gov_category(title),
            "price": "" if _gov_free(title) == "免费" else "详见原文",
            "is_free": _gov_free(title),
            "link": href,
        })
    return out


# ---------- 深圳本地宝 · 活动汇总（sz.bendibao.com/xiuxian/） ----------
# 首页为服务端渲染，约 40 张 .main-block-single 卡片，字段：
#   标题 / 活动地址 / 活动亮点 / 活动时间（仅约 4 成有值）/ 详情链接。
# 没有付费字段，也无分页，只能按文案与标题关键词推断费用。
# 首页混入香港展览（油麻地、九龙寨城、西九 M+ 等），按城市标注后可保留。

# 城市识别：地标关键词 -> 城市（深圳周边 + 港澳都收）
BDB_CITY_HINTS = [
    ("香港", ("香港", "九龙", "西九", "油麻地", "中环", "尖沙咀", "铜锣湾",
              "湾仔", "沙田", "大埔", "元朗", "M+")),
    ("澳门", ("澳门", "氹仔", "路环")),
    ("广州", ("广州",)),
    ("东莞", ("东莞",)),
    ("惠州", ("惠州",)),
    ("珠海", ("珠海",)),
    ("佛山", ("佛山",)),
    ("中山", ("中山市",)),
    ("江门", ("江门",)),
]
BDB_FREE_RE = re.compile(r"免费")
BDB_PAID_RE = re.compile(r"演唱会|音乐节|巡演|音乐剧|话剧|儿童剧|购票|售票|票价|门票")
BDB_DISTRICT_RE = re.compile(r"(福田|南山|罗湖|宝安|龙华|龙岗|盐田|坪山|光明|大鹏)")


def _bdb_strip(s):
    s = re.sub(r"<[^>]+>", "", s or "")
    return re.sub(r"\s+", " ", s).strip()


def _bdb_timerange(raw):
    """'2026.11.20-2027.02.28' / '2026.12.19' / '2026.07.18起' -> (start, end, note)
    部分区块是 JS 模板占位（形如 '+data.res[item].dates_format[0]+'），直接判为无时间。"""
    if not raw or "data.res" in raw or "+" in raw:
        return None, None, ""
    s = raw.replace(" ", "")
    m = re.search(r"(20\d{2})\.(\d{1,2})\.(\d{1,2})"
                  r"(?:\s*[-~—至]\s*(20\d{2})\.(\d{1,2})\.(\d{1,2}))?", s)
    if not m:
        return None, None, ""
    try:
        start = "%04d-%02d-%02d" % (int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None, None, ""
    end = None
    if m.group(4):
        try:
            end = "%04d-%02d-%02d" % (int(m.group(4)), int(m.group(5)), int(m.group(6)))
        except ValueError:
            end = None
    return start, end, "活动时间: " + raw.strip()


def _bdb_category(title):
    if re.search(r"演唱会|音乐节|巡演|音乐会|音乐剧|话剧|儿童剧|戏曲|戏剧", title):
        return "演出"
    if re.search(r"博物馆|美术馆|艺术馆", title) or \
            re.search(r"展(?!演)", title):
        return "展览"
    return _gov_category(title)


def _bdb_city(text):
    """从标题/地址判断城市。默认深圳（这是深圳站）。"""
    for city, keys in BDB_CITY_HINTS:
        if any(k in text for k in keys):
            return city
    return "深圳"


def parse_bendibao_event(feed):
    """解析本地宝深圳活动汇总首页。只保留能确定活动日期的条目，
    活动时间缺失的（约六成）直接丢弃——宁缺勿造。

    注意：本地宝有反爬风控，短时间多次访问会被 302 到 /challenge?reason=highrisk
    （JS 拼图验证），严重时直接断连。命中时静默跳过，不影响其他源。"""
    raw = fetch_html(feed["url"], retries=0)
    if "请完成拼图验证" in raw or "challenge-container" in raw or "/challenge?" in raw:
        print("bendibao: 命中反爬拼图验证，本次跳过", file=sys.stderr)
        return []
    if '<div class="main-block-single"' not in raw:
        print("bendibao: 页面结构不符（可能改版或空页），本次跳过", file=sys.stderr)
        return []
    out = []
    for blk in raw.split('<div class="main-block-single"')[1:]:
        mt = re.search(r'main-single-block-titles">([\s\S]*?)</div>', blk)
        title = _bdb_strip(mt.group(1)) if mt else ""
        if not title:
            continue
        ma = re.search(r'活动地址</span>\s*<span[^>]*>([\s\S]*?)</span>', blk)
        addr = _bdb_strip(ma.group(1)) if ma else ""
        mh = re.search(r'活动亮点</span>\s*<span[^>]*>([\s\S]*?)</span>', blk)
        hl = _bdb_strip(mh.group(1)) if mh else ""
        mtm = re.search(r'time-dia-hover">([\s\S]*?)</span>', blk)
        ml = re.search(r'href="([^"]+)" class="ticket-buttons"', blk)
        link = ml.group(1) if ml else ""
        if not link:
            continue

        # 城市识别：深圳 + 周边（莞惠广珠佛中江）+ 港澳都收
        city = _bdb_city(title + " " + addr)

        date_start, date_end, note = _bdb_timerange(
            _bdb_strip(mtm.group(1)) if mtm else "")
        if not date_start:
            continue

        if city != "深圳":
            district_raw, district = city, "周边"
        else:
            md = BDB_DISTRICT_RE.search(addr) or BDB_DISTRICT_RE.search(title)
            if md:
                name = md.group(1)
                district_raw = name + ("新区" if name == "大鹏" else "区")
            else:
                district_raw = "其他"
            district = PLAN_DISTRICTS.get(district_raw, "其他")

        text = title + " " + hl
        if BDB_FREE_RE.search(text):
            is_free, price = "免费", "免费"
        elif BDB_PAID_RE.search(text):
            is_free, price = "收费", "需购票"
        else:
            is_free, price = "未知", ""

        out.append({
            "title": title,
            "date_start": date_start,
            "date_end": date_end,
            "city": city,
            "district_raw": district_raw,
            "district": district,
            "location": addr or hl[:40],
            "category": _bdb_category(title),
            "price": price,
            "is_free": is_free,
            "link": link,
            "intro": clip(hl),
            "time_note": note,
        })
    return out


# ---------- Timable · 中国香港活动 ----------
# https://timable.com/hk/cn 为简体版，页面内嵌 window.__remixContext（Remix SSR 数据），
# 含 100+ 条 Event：name / permalink / sections(起止时间) / fees(票价)。无需解析 DOM。

def _hk_date(ts):
    """Timable 时间戳是 UTC，转香港时间（UTC+8）取日期。"""
    if not ts:
        return None
    try:
        dt = datetime.datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (dt + datetime.timedelta(hours=8)).date()


def _hk_category(name):
    if re.search(r"市集|夜市|墟市", name):
        return "市集"
    if re.search(r"演唱会|音乐会|音乐节|音乐|艺术节|剧场|话剧|音乐剧|栋笃笑|舞蹈|戏曲|演奏|演出", name):
        return "演出"
    if re.search(r"亲子|儿童|小童|童趣", name):
        return "亲子"
    if re.search(r"讲座|分享会|工作坊|论坛|导赏|课程", name):
        return "讲座"
    if re.search(r"展览|博物馆|美术馆|艺术展|博览会|展览会|展会|装置|期间限定|展", name):
        return "展览"
    return "其他"


def _walk_events(obj):
    if isinstance(obj, dict):
        if obj.get("__typename") == "Event" and obj.get("name"):
            yield obj
        for v in obj.values():
            yield from _walk_events(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk_events(v)


def parse_timable_event(feed):
    raw = fetch_html(feed["url"])
    m = re.search(r"window\.__remixContext\s*=\s*(\{[\s\S]*?\});\s*</script>", raw)
    if not m:
        print("timable: 未找到 __remixContext 数据，可能改版，本次跳过", file=sys.stderr)
        return []
    try:
        data = json.loads(m.group(1))
    except ValueError as e:
        print("timable: SSR 数据解析失败:", e, file=sys.stderr)
        return []

    uniq = {}
    for ev in _walk_events(data):
        uniq[ev["id"]] = ev

    out = []
    for ev in uniq.values():
        sections = ev.get("sections") or []
        starts = [d for d in (_hk_date(s.get("startDatetime")) for s in sections) if d]
        ends = []
        for s in sections:
            d = _hk_date(s.get("toThisDay")) or _hk_date(s.get("endDatetime"))
            if d:
                ends.append(d)
        if not starts:
            continue
        name = (ev.get("name") or "").strip()
        if not name:
            continue

        fees = [f.get("fee") for f in (ev.get("fees") or [])
                if isinstance(f.get("fee"), (int, float)) and f.get("fee") > 0]
        if fees:
            is_free, price = "收费", "HK$%d 起" % int(min(fees))
        else:
            is_free, price = "免费", "免费"

        # 场地多数写在名称尾部，形如「XXX＠东港城」
        mv = re.search(r"[@＠]\s*([^\s@＠]{2,20})\s*$", name)
        d_start, d_end = min(starts), (max(ends) if ends else None)
        note = "活动时间: %s ~ %s" % (d_start, d_end) if d_end else "活动时间: %s 起" % d_start
        raw_desc = ev.get("description") or ""
        if not isinstance(raw_desc, str):
            raw_desc = json.dumps(raw_desc, ensure_ascii=False) if raw_desc else ""
        intro = clip(raw_desc, 600)

        out.append({
            "title": name,
            "date_start": d_start.isoformat(),
            "date_end": d_end.isoformat() if d_end else None,
            "city": "香港",
            "district_raw": "香港",
            "district": "周边",
            "location": mv.group(1) if mv else "",
            "category": _hk_category(name),
            "price": price,
            "is_free": is_free,
            "link": "https://timable.com/hk/cn/event/%s/%s" % (ev["id"], ev.get("permalink") or ""),
            "intro": intro,
            "time_note": note,
        })
    return out


# ---------- 深圳市内补充源（2027-01 重启时新增） ----------

def parse_szyyt_event(feed):
    """深圳音乐厅演出排期页（SSR，约 12 场，无分页）。"""
    raw = fetch_html(feed["url"])
    out = []
    for m in re.finditer(
            r'<div class="name" title="([^"]+)"[^>]*>.*?<div class="time">\s*([^<]+?)\s*</div>'
            r'.*?href="(/performance/show_\d+\.html)"', raw, re.S):
        title = html.unescape(m.group(1)).strip()
        tstr = m.group(2).strip()
        dm = re.search(r"(20\d{2})[./-](\d{1,2})[./-](\d{1,2})", tstr)
        if not dm:
            continue
        date = "%s-%02d-%02d" % (dm.group(1), int(dm.group(2)), int(dm.group(3)))
        out.append({
            "title": title,
            "date_start": date,
            "date_end": None,
            "city": "深圳",
            "district_raw": "福田区",
            "district": "福田",
            "location": "深圳音乐厅",
            "category": "演出",
            "price": "需购票",
            "is_free": "收费",
            "link": "https://www.szyyt.com" + m.group(3),
            "time_note": "开演时间: " + tstr,
        })
    return out


def parse_gsy_event(feed):
    """关山月美术馆「正在展出」列表（SSR，3 个展，含展期）。
    按 <tr> 限域，避免把相邻展览的展期错配到当前标题。"""
    raw = fetch_html(feed["url"])
    out = []
    for tr in re.findall(r"<tr[\s\S]*?</tr>", raw):
        if "展出时间" not in tr:
            continue
        ma = re.search(r'<a[^>]+href="/exhibition_detail\.action\?id=(\d+)"[^>]*>([^<]+)</a>', tr)
        mt = re.search(
            r"展出时间[:：]?\s*(20\d{2}-\d{1,2}-\d{1,2})\s*至\s*(20\d{2}-\d{1,2}-\d{1,2})", tr)
        if not (ma and mt):
            continue
        out.append({
            "title": html.unescape(ma.group(2)).strip(),
            "date_start": mt.group(1),
            "date_end": mt.group(2),
            "city": "深圳",
            "district_raw": "福田区",
            "district": "福田",
            "location": "关山月美术馆",
            "category": "展览",
            "price": "免费",
            "is_free": "免费",
            "link": "http://www.gsyart.com/exhibition_detail.action?id=" + ma.group(1),
        })
    return out


def parse_hdx_event(feed):
    """活动行深圳列表页（SSR）。feed.url 含 {page} 占位，抓前 3 页（约 60 条）。
    卡片字段：标题 / 时间串（今天 / 明天 / 后天 / MM/DD 周X [~ MM/DD 周X]）/ 城市。
    费用列表页基本不给，仅有"早鸟特惠"角标，多数标"未知"。
    跨年区间（如 12/10 ~ 01/10）在 1 月抓时 d2<d1，按起始年回退一年处理。"""
    today = datetime.date.today()
    out, seen = [], set()

    def _y(mon):
        # 月份 >= 当前月 -> 今年；差 6 个月以上视为明年年初；差得少是今年过去月份（会被过期清理）
        if mon >= today.month:
            return today.year
        return today.year + 1 if (today.month - mon) >= 6 else today.year

    for page in (1, 2, 3):
        try:
            raw = fetch_html(feed["url"].replace("{page}", str(page)))
        except Exception as e:
            print("hdx: 第 %d 页抓取失败 -> %s" % (page, e), file=sys.stderr)
            continue
        for card in re.split(r"search-tab-content-item-mesh", raw)[1:]:
            mid = re.search(r"/event/(\d+)", card)
            mt = re.search(r'target="_blank">([^<]+)</a>', card)
            mtime = re.search(r'item-dress[^"]*">\s*<p>\s*([^<]+?)\s*</p>', card)
            mp = re.search(r'item-dress-pp">([^<]+)</span>', card)
            if not (mid and mt and mtime):
                continue
            eid = mid.group(1)
            if eid in seen:
                continue
            if "深圳" not in (mp.group(1) if mp else ""):
                continue
            seen.add(eid)
            title = html.unescape(mt.group(1)).strip()
            time_raw = mtime.group(1).strip()

            dates = re.findall(r"(\d{1,2})/(\d{1,2})", time_raw)
            d1 = d2 = None
            if "今天" in time_raw:
                d1 = today
            elif "明天" in time_raw or "后天" in time_raw:
                d1 = today + datetime.timedelta(days=2 if "后天" in time_raw else 1)
            elif dates:
                try:
                    d1 = datetime.date(_y(int(dates[0][0])), int(dates[0][0]), int(dates[0][1]))
                except ValueError:
                    continue
            if len(dates) >= 2:
                try:
                    d2 = datetime.date(_y(int(dates[1][0])), int(dates[1][0]), int(dates[1][1]))
                except ValueError:
                    d2 = None
            if not d1:
                continue
            if d2 and d2 < d1:  # 跨年区间：起始年在上一年
                try:
                    d1 = d1.replace(year=d1.year - 1)
                except ValueError:
                    continue
                if d2 < d1:
                    continue

            if re.search(r"早鸟|特惠|购票|票价|门票|[¥￥]\s*\d+|\d+\s*元", title) or \
                    "earlyBird-ticket" in card:
                is_free, price = "收费", "需购票"
            elif re.search(r"公益|免费", title):
                is_free, price = "免费", "免费"
            else:
                is_free, price = "未知", ""

            out.append({
                "title": title,
                "date_start": d1.isoformat(),
                "date_end": d2.isoformat() if d2 else None,
                "city": "深圳",
                "district_raw": "其他",
                "district": "其他",
                "location": "",
                "category": _bdb_category(title),
                "price": price,
                "is_free": is_free,
                "link": "https://www.huodongxing.com/event/" + eid,
                "time_note": "活动时间: " + time_raw,
            })
    return out


# ---------- 深圳活动网（szhuodong.com）· 聚合活动文章 ----------
# WordPress 聚合站，SSR。公众号活动的常见转载地（大巡游、街有戏等都能搜到它）。
# 分类页只有标题无日期，需抓文章详情页提取"演出/活动时间、地点"；
# 正文是纯海报图或资讯综述（无结构化时间）的文章跳过——宁缺勿造。
SZHD_AD_RE = re.compile(r"配镜|视力筛查|镜片|价格表|套餐|秒杀|拼团|招聘|招商|加盟|冲量")
SZHD_CACHE_FILE = os.path.join(BASE, "szhd_cache.json")  # 已处理文章 id（本地缓存，不上传）


def _szhd_cache_load():
    try:
        with open(SZHD_CACHE_FILE, encoding="utf-8") as f:
            return set(json.load(f))
    except Exception:
        return set()


def _szhd_cache_save(ids):
    try:
        with open(SZHD_CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(sorted(ids)[-5000:], f)
    except OSError:
        pass
SZHD_CAT_MAP = {"ycww": "演出", "zlzh": "展览", "qzhd": "亲子", "gyhd": "其他",
                "hwhd": "演出", "chms": "市集", "tjmp": "其他", "dsjz": "其他",
                "yhhd": "其他", "qt": "其他"}


def _szhd_dates(raw, anchor=None):
    """'2027年1月1日（周五）19:30' / '2026年10月15日—18日' / '12月31日' / '至2027-02-21'
    -> (start, end)。无年份的月日以文章发布日为锚点就近取年（老文章的"五一/六一"
    活动不会因此被伪造成明年）；d2<d1 视为跨年区间。"""
    today = datetime.date.today()
    anchor = anchor or today
    dates = []
    for m in re.finditer(r"(20\d{2})\s*[年./\-]\s*(\d{1,2})\s*[月./\-]\s*(\d{1,2})", raw):
        try:
            dates.append(datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3))))
        except ValueError:
            pass
    if not dates:
        for m in re.finditer(r"(\d{1,2})月(\d{1,2})日", raw):
            for y in (anchor.year, anchor.year + 1, anchor.year - 1):
                try:
                    d = datetime.date(y, int(m.group(1)), int(m.group(2)))
                except ValueError:
                    break
                if abs((d - anchor).days) <= 200:
                    dates.append(d)
                    break
    if not dates:
        return None, None
    if len(dates) == 1 and re.match(r"\s*[至到]", raw):
        return today, dates[0]  # "至2027-02-21"：正在进行，今天起
    start, end = dates[0], (dates[1] if len(dates) >= 2 else None)
    if end and end < start:  # 跨年区间（12月—次年1月）
        try:
            start = start.replace(year=start.year - 1)
        except ValueError:
            return None, None
        if end < start:
            return None, None
    return start, end


def _szhd_body(raw):
    """截取文章正文容器，避免把'相关文章'里其他活动的字段误抓进来。"""
    i = raw.find("entry-content")
    if i < 0:
        return ""
    raw = raw[i:]
    for stop in ("entry-footer", "相关文章", "relatedposts", "post-tags",
                 "jp-relatedposts", "entry-tags"):
        j = raw.find(stop)
        if j > 0:
            raw = raw[:j]
    return raw[:40000]


def _art_label(text, names):
    """从正文文本里按标签名取值；'时间'这类泛标签跳过'抢票时间'。"""
    for nm in names:
        for m in re.finditer(nm + r"[:：]\s*([^\n]{2,100})", text):
            pre = text[max(0, m.start() - 2):m.start()]
            if "抢票" in pre + nm:
                continue
            v = m.group(1).strip()
            if v:
                return v
    return ""


def parse_szhd_event(feed, known_ids=None):
    """深圳活动网分类页。feed.url 可含多个分类页，用 | 分隔。
    known_ids: 已入库的链接集合——从里面抽出文章 id，提取过的详情页不再抓，省请求。"""
    known = set()
    for u in (known_ids or set()):
        m = re.search(r"szhuodong\.com/(\d{4}/\d{2}/\d+)\.html$", u or "")
        if m:
            known.add(m.group(1))
    known |= _szhd_cache_load()  # 提取过（无论是否产出活动）的文章不再抓
    done = set()
    out, seen = [], set()
    for cat_url in (feed.get("url") or "").split("|"):
        cat_url = cat_url.strip()
        if not cat_url:
            continue
        slug = cat_url.rstrip("/").rsplit("/", 1)[-1]
        cat = SZHD_CAT_MAP.get(slug, "")
        try:
            listing = fetch_html(cat_url, retries=0)
        except Exception as e:
            print("szhd: 分类页抓取失败 %s -> %s" % (slug, e), file=sys.stderr)
            continue
        for mu, aid, mt in re.findall(
                r'href="(https://www\.szhuodong\.com/(\d{4}/\d{2}/\d+)\.html)"[^>]*>'
                r'([\s\S]{4,120}?)</a>', listing):
            title = html.unescape(_bdb_strip(mt))
            if aid in seen or not title or SZHD_AD_RE.search(title):
                continue
            seen.add(aid)
            if aid in known:
                continue
            try:
                raw_detail = fetch_html("https://www.szhuodong.com/%s.html" % aid, retries=0)
            except Exception:
                continue
            done.add(aid)  # 详情抓到了就算处理过（提取失败也别反复重试同一篇）
            # 发布日期：既是年份锚点，也用来跳过太久远的旧文（活动早结束了）
            mp = re.search(r'datetime="(20\d{2})-(\d{2})-(\d{2})T', raw_detail)
            published = None
            if mp:
                try:
                    published = datetime.date(int(mp.group(1)), int(mp.group(2)), int(mp.group(3)))
                except ValueError:
                    published = None
            if published and (datetime.date.today() - published).days > 45:
                continue
            body = _szhd_body(raw_detail)
            if not body:
                continue
            text = re.sub(r"[ \t\u3000]+", " ", re.sub(r"<[^>]+>", "\n", body))
            time_raw = html.unescape(_art_label(text, ["演出时间", "活动时间", "展览时间", "展期", "时间"]))
            place = html.unescape(_art_label(text, ["演出地点", "活动地点", "展览地点", "地点", "地址"]))
            d1, d2 = _szhd_dates(time_raw or "", anchor=published)
            if not d1:
                continue
            if re.search(r"免费|公益|惠民|抢票", title + time_raw):
                is_free, price = "免费", "免费"
            elif re.search(r"购票|票价|门票|[¥￥]\s*\d|\d+\s*元/?[张票]", title + text[:600]):
                is_free, price = "收费", "需购票"
            else:
                is_free, price = "未知", ""
            if _bdb_city(title + " " + place) != "深圳":
                city, district_raw, district = _bdb_city(title + " " + place), "其他", "周边"
            else:
                md = BDB_DISTRICT_RE.search(place or "") or BDB_DISTRICT_RE.search(title)
                district_raw = (md.group(1) + ("新区" if md.group(1) == "大鹏" else "区")) if md else "其他"
                city, district = "深圳", PLAN_DISTRICTS.get(district_raw, "其他")
            out.append({
                "title": title,
                "date_start": d1.isoformat(),
                "date_end": d2.isoformat() if d2 else None,
                "city": city,
                "district_raw": district_raw,
                "district": district,
                "location": place,
                "category": cat or _bdb_category(title),
                "price": price,
                "is_free": is_free,
                "link": "https://www.szhuodong.com/%s.html" % aid,
                "intro": clip(text.replace("\n", " ")[:300]),
                "time_note": "活动时间: " + time_raw,
            })
    if done:
        _szhd_cache_save(done | _szhd_cache_load())
    return out


PARSERS = {"douban_event": parse_douban_event, "gov_event": parse_gov_event,
           "bendibao_event": parse_bendibao_event, "timable_event": parse_timable_event,
           "szyyt_event": parse_szyyt_event, "gsy_event": parse_gsy_event,
           "hdx_event": parse_hdx_event, "szhd_event": parse_szhd_event}


def process_feed(feed, known_ids=None):
    parser_name = feed.get("parser", "douban_event")
    if parser_name == "gov_event":
        evs = parse_gov_event(feed)
    elif parser_name == "bendibao_event":
        evs = parse_bendibao_event(feed)
    elif parser_name == "timable_event":
        evs = parse_timable_event(feed)
    elif parser_name == "szyyt_event":
        evs = parse_szyyt_event(feed)
    elif parser_name == "gsy_event":
        evs = parse_gsy_event(feed)
    elif parser_name == "hdx_event":
        evs = parse_hdx_event(feed)
    elif parser_name == "szhd_event":
        evs = parse_szhd_event(feed, known_ids)
    else:
        raw = fetch(feed["url"])
        root = ET.fromstring(raw)
        evs = []
        for item in root.iter("item"):
            ev = parse_douban_event(item)
            if ev:
                evs.append(ev)
    for ev in evs:
        ev["source"] = feed["name"]
        ev.setdefault("city", "深圳")
        ev["id"] = event_id(ev)
    return evs


def norm_link(u):
    """链接规范化：去掉协议、查询串、锚点、尾斜杠。
    本地宝等站点会变 http/https，协议一变 id 就漂移，同活动会重复入库。"""
    u = (u or "").strip()
    u = re.sub(r"^https?://", "", u, flags=re.I)
    u = u.split("#")[0].split("?")[0].rstrip("/")
    return u.lower()


def stable_key(link):
    """从链接里抽稳定标识：同一活动改标题/改日期/换协议，id 都不该变。
    Timable 用 24 位 event id；豆瓣用数字 event id；本地宝用文章 id。"""
    u = norm_link(link)
    m = re.search(r"huodongxing\.com/event/(\d+)", u)
    if m:
        return "hdx:" + m.group(1)
    m = re.search(r"/event/([0-9a-f]{24})(?:/|$)", u)
    if m:
        return "timable:" + m.group(1)
    m = re.search(r"/event/(\d+)", u)
    if m:
        return "douban:" + m.group(1)
    m = re.search(r"/(\d+)\.shtm", u)
    if m:
        return "bendibao:" + m.group(1)
    # 只看 query 区分的链接（如美术馆 ?id=2356）：norm_link 已把 query 裁掉，
    # 必须先从原始链接里把 id 抠出来，否则多条会撞成同一个 id。
    m = re.search(r"[?&]id=(\d+)", link or "")
    if m:
        return "qid:" + u + ":" + m.group(1)
    return u


def event_id(ev):
    return hashlib.md5(stable_key(ev.get("link", "")).encode("utf-8")).hexdigest()[:16]


def migrate_ids(existing):
    """把历史 id 迁移到规范化规则，同时合并重复项。
    幂等：每次运行都可以跑。"""
    out, moved, dup = {}, 0, 0
    for eid, e in existing.items():
        if (e.get("source") or "").startswith("手动补录"):
            # 手动补录的 id 权威在 load_manual（man: + 标题哈希），
            # 不能按链接重算号——同一篇盘点文章里多个活动会撞回一个 id。
            out[eid] = e
            continue
        nid = event_id(e)
        if nid != eid:
            moved += 1
        if nid in out:
            dup += 1
            continue
        e["id"] = nid
        out[nid] = e
    return out, moved, dup


def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    return {"events": []}


def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


def ics_date(d):
    return d.replace("-", "")


def is_expired(ev, today):
    """活动是否已过期：有结束日看结束日（结束当天仍有效），没结束日看开始日。"""
    if ev.get("date_end"):
        try:
            return datetime.date.fromisoformat(ev["date_end"]) < today
        except ValueError:
            pass
    try:
        return datetime.date.fromisoformat(ev["date_start"]) < today
    except ValueError:
        return False


def build_ics(events):
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    today_d = datetime.date.today()
    L = [
        "BEGIN:VCALENDAR", "VERSION:2.0",
        "PRODID:-//ShenzhenEvents//ZH//", "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH", "X-WR-CALNAME:深圳及周边活动",
        "X-WR-TIMEZONE:Asia/Shanghai",
    ]
    for ev in events:
        try:
            d1 = datetime.date.fromisoformat(ev["date_start"])
        except ValueError:
            d1 = today_d
        d2 = None
        if ev.get("date_end"):
            try:
                d2 = datetime.date.fromisoformat(ev["date_end"])
            except ValueError:
                d2 = None
        # 已开始但未结束的（正在展出/演出季）：从今天起显示。
        # 否则 DTSTART 落在过去，日历里根本不显示，等于白收。
        ongoing = bool(d2 and d1 < today_d <= d2)
        # 已经开始又没结束日期的，说明只剩资讯价值（政府站新闻稿常见），
        # 日历里放过去的日子看不见，直接不进 ICS（看板仍保留）。
        if not ongoing and d1 < today_d:
            continue
        show_start = today_d if ongoing else d1
        ds = show_start.strftime("%Y%m%d")
        # 跨度超 120 天的视为常年展：只标一天，否则日历里横一条长条挤掉其他活动
        de_str = ""
        if d2 and (d2 - d1).days <= 120:
            de_str = (d2 + datetime.timedelta(days=1)).strftime("%Y%m%d")
        fee_tag = {"免费": "【免费】", "收费": "【收费】", "未知": "【待定】"}.get(ev["is_free"], "")
        summary = (fee_tag + ev["title"]).replace(",", "，").replace(";", "；").replace("\n", "")
        loc_parts = [ev["district_raw"] if ev["district_raw"] != "其他" else "",
                     ev.get("location", "")]
        location = " ".join(p for p in loc_parts if p.strip()) \
            .replace(",", "，").replace(";", "；")
        desc_lines = ["类型: " + ev["category"], "价格: " + (ev["price"] or "未知")]
        if ev.get("time_note"):
            desc_lines.append(ev["time_note"])
        if ev.get("city") and ev["city"] != "深圳":
            desc_lines.append("城市: " + ev["city"])
        desc_lines += [
            "区域: " + ev["district"],
            "来源: " + ev["source"],
            "链接: " + ev["link"],
        ]
        desc = "\\n".join(desc_lines)
        L.append("BEGIN:VEVENT")
        L.append("UID:" + ev["id"] + "@shenzhen-events")
        L.append("DTSTAMP:" + now)
        L.append("DTSTART;VALUE=DATE:" + ds)
        if de_str:
            L.append("DTEND;VALUE=DATE:" + de_str)
        L.append("SUMMARY:" + summary)
        L.append("LOCATION:" + location)
        L.append("DESCRIPTION:" + desc)
        L.append("CATEGORIES:" + ev["category"])
        L.append("URL:" + quote(ev["link"], safe=":/?&=#%"))
        L.append("END:VEVENT")
    L.append("END:VCALENDAR")
    return "\r\n".join(L)


def build_html(events):
    today_d = datetime.date.today()
    today = today_d.isoformat()
    # 看板只展示未过期的活动（数据层每天也会清理，这里再兜一道，避免当天过期残留）
    live = [e for e in events if not is_expired(e, today_d)]
    cities = sorted({(e.get("city") or "深圳") for e in live},
                    key=lambda c: (c != "深圳", c))
    cards = []
    for ev in live:
        free_badge = {"免费": "free", "收费": "paid", "未知": "unk"}.get(ev["is_free"], "unk")
        city = ev.get("city") or "深圳"
        city_tag = "" if city == "深圳" else \
            f'<span class="tag city">{html.escape(city)}</span>'
        end_attr = ev.get("date_end") or ev["date_start"]
        has_end = "1" if ev.get("date_end") else "0"
        intro = html.escape(ev.get("intro") or "", quote=True)
        src = html.escape(ev.get("source") or "", quote=True)
        cards.append(f"""
        <div class="card" data-id="{ev['id']}" data-city="{html.escape(city)}" data-district="{ev['district']}" data-category="{ev['category']}" data-fee="{ev['is_free']}" data-s="{ev['date_start']}" data-e="{end_attr}" data-hasend="{has_end}">
          <button class="heart" data-heart="{ev['id']}" title="心动">&#9825;</button>
          <div class="date">{ev['date_start']}{(' ~ '+ev['date_end']) if ev.get('date_end') else ''}</div>
          <div class="title"><a href="{html.escape(ev['link'])}" target="_blank" rel="noopener" class="title-link" data-intro="{intro}" data-src="{src}">{html.escape(ev['title'])}</a></div>
          <div class="meta">
            <span class="tag cat">{html.escape(ev['category'])}</span>
            {city_tag}<span class="tag dist">{html.escape(ev['district'])}</span>
            <span class="tag {free_badge}">{html.escape(ev['is_free'])}</span>
            <span class="price">{html.escape(ev['price'] or '未知')}</span>
          </div>
          <div class="loc">{html.escape(ev['district_raw'] + ' ' + ev['location'])}</div>
        </div>""")
    body = "\n".join(cards) if cards else '<p class="empty">暂无未来活动</p>'
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>深圳线下活动看板</title>
<style>
  :root {{ --bg:#f5f7fa; --card:#fff; --ink:#1f2329; --muted:#6b7280; --line:#e5e7eb; --blue:#2563eb; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif; background:var(--bg); color:var(--ink); }}
  header {{ position:sticky; top:0; background:#fff; border-bottom:1px solid var(--line); padding:14px 18px; display:flex; flex-wrap:wrap; gap:10px; align-items:center; }}
  h1 {{ font-size:18px; margin:0; }}
  .count {{ color:var(--muted); font-size:13px; }}
  .sub {{ background:var(--blue); color:#fff; border:none; padding:8px 14px; border-radius:8px; text-decoration:none; font-size:13px; }}
  .filters {{ display:flex; flex-wrap:wrap; gap:6px; padding:12px 18px; }}
  .chip {{ border:1px solid var(--line); background:#fff; border-radius:999px; padding:4px 12px; font-size:12px; cursor:pointer; color:var(--muted); }}
  .chip.on {{ background:var(--blue); color:#fff; border-color:var(--blue); }}
  .grid {{ display:grid; grid-template-columns:repeat(auto-fill,minmax(280px,1fr)); gap:12px; padding:0 18px 32px; }}
  .card {{ background:var(--card); border:1px solid var(--line); border-radius:12px; padding:14px; position:relative; }}
  .heart {{ position:absolute; top:8px; right:8px; border:none; background:none; font-size:18px; color:#d1d5db; cursor:pointer; line-height:1; padding:4px; }}
  .heart.on {{ color:#ef4444; }}
  .date {{ font-size:12px; color:var(--blue); font-weight:600; }}
  .title {{ font-size:15px; font-weight:600; margin:6px 0; line-height:1.4; }}
  .title a {{ color:var(--ink); text-decoration:none; cursor:pointer; }}
  .title a:hover {{ color:var(--blue); }}
  .meta {{ display:flex; flex-wrap:wrap; gap:6px; align-items:center; margin-bottom:8px; }}
  .tag {{ font-size:11px; padding:2px 8px; border-radius:6px; background:#eef2ff; color:#3730a3; }}
  .tag.dist {{ background:#ecfdf5; color:#047857; }}
  .tag.city {{ background:#fff7ed; color:#c2410c; }}
  .tag.free {{ background:#ecfdf5; color:#047857; }}
  .tag.paid {{ background:#fef2f2; color:#b91c1c; }}
  .tag.unk {{ background:#f3f4f6; color:#6b7280; }}
  .price {{ font-size:12px; color:var(--muted); }}
  .loc {{ font-size:12px; color:var(--muted); }}
  .empty {{ color:var(--muted); padding:40px; text-align:center; }}
  .modal {{ position:fixed; inset:0; background:rgba(15,23,42,.45); display:none; align-items:center; justify-content:center; z-index:50; padding:20px; }}
  .modal-box {{ background:#fff; border-radius:12px; max-width:640px; width:100%; max-height:82vh; overflow-y:auto; padding:22px 24px; position:relative; }}
  .modal-x {{ position:absolute; top:10px; right:12px; border:none; background:none; font-size:18px; color:var(--muted); cursor:pointer; }}
  .m-date {{ color:var(--blue); font-weight:600; font-size:13px; }}
  .m-title {{ margin:6px 0 10px; font-size:18px; line-height:1.4; }}
  .m-loc {{ font-size:13px; color:var(--muted); margin:8px 0; }}
  .m-intro {{ font-size:13px; line-height:1.7; white-space:pre-wrap; margin:10px 0; padding:12px; background:#f8fafc; border:1px solid var(--line); border-radius:8px; }}
  .m-src {{ font-size:12px; color:var(--muted); margin-bottom:10px; }}
  .m-link {{ display:inline-block; color:var(--blue); text-decoration:none; font-size:13px; font-weight:600; }}
</style></head>
<body>
<header>
  <h1>深圳线下活动看板</h1>
  <span class="count" id="cnt">共 {len(live)} 场 · 更新于 {today}</span>
  <a class="sub" href="events.ics">订阅日历 (webcal)</a>
</header>
<div class="filters" id="filters"></div>
<div class="grid" id="grid">{body}</div>
<div class="modal" id="modal">
  <div class="modal-box">
    <button class="modal-x">&#10005;</button>
    <div class="m-date"></div>
    <h2 class="m-title"></h2>
    <div class="m-meta meta"></div>
    <div class="m-loc"></div>
    <div class="m-intro"></div>
    <div class="m-src"></div>
    <a class="m-link" target="_blank" rel="noopener">查看原文 &#8594;</a>
  </div>
</div>
<script>
  const cats=["展览","演出","讲座","市集","亲子","其他"];
  const dists=["福田","南山","罗湖","宝安","龙华","龙岗","周边","其他"];
  const fees=["免费","收费","未知"];
  const times=[["today","今天"],["week","本周"],["month","本月"],["ongoing","进行中"]];
  const cities={json.dumps(cities, ensure_ascii=False)};
  let favs=[];
  try{{favs=JSON.parse(localStorage.getItem('szh-fav')||'[]');if(!Array.isArray(favs))favs=[];}}catch(e){{favs=[];}}
  function saveFavs(){{try{{localStorage.setItem('szh-fav',JSON.stringify(favs));}}catch(e){{}}}}
  function pad(n){{return String(n).padStart(2,'0');}}
  function iso(d){{return d.getFullYear()+'-'+pad(d.getMonth()+1)+'-'+pad(d.getDate());}}
  function todayStr(){{return iso(new Date());}}
  function weekRange(){{const d=new Date();const day=(d.getDay()+6)%7;const mon=new Date(d);mon.setDate(d.getDate()-day);const sun=new Date(mon);sun.setDate(mon.getDate()+6);return [iso(mon),iso(sun)];}}
  function monthRange(){{const d=new Date();return [iso(new Date(d.getFullYear(),d.getMonth(),1)),iso(new Date(d.getFullYear(),d.getMonth()+1,0))];}}
  const f=document.getElementById('filters');
  let active={{cat:'',dist:'',fee:'',city:'',time:'',fav:''}};
  function chip(label,kind,val){{
    const b=document.createElement('button');
    b.className='chip'+(active[kind]===val?' on':'');
    b.textContent=label;
    b.onclick=()=>{{active[kind]=active[kind]===val?'':val;render();}};
    return b;
  }}
  function timeOK(c){{
    const t=todayStr();
    if(active.time==='ongoing'){{
      return c.dataset.s<=t&&(c.dataset.hasend!=='1'||c.dataset.e>=t);
    }}
    if(active.time){{
      const w=active.time==='today'?[t,t]:(active.time==='week'?weekRange():monthRange());
      return c.dataset.s<=w[1]&&c.dataset.e>=w[0];
    }}
    return true;
  }}
  function render(){{
    f.innerHTML='';
    f.appendChild(chip('全部时间','time',''));
    times.forEach(x=>f.appendChild(chip(x[1],'time',x[0])));
    f.appendChild(chip('全部城市','city',''));
    cities.forEach(c=>f.appendChild(chip(c,'city',c)));
    f.appendChild(chip('全部类型','cat',''));
    cats.forEach(c=>f.appendChild(chip(c,'cat',c)));
    f.appendChild(chip('全部区域','dist',''));
    dists.forEach(d=>f.appendChild(chip(d,'dist',d)));
    f.appendChild(chip('全部费用','fee',''));
    fees.forEach(x=>f.appendChild(chip(x,'fee',x)));
    f.appendChild(chip('♡ 心动','fav','on'));
    let n=0;
    document.querySelectorAll('.card').forEach(c=>{{
      const ok=(!active.cat||c.dataset.category===active.cat)
              &&(!active.dist||c.dataset.district===active.dist)
              &&(!active.fee||c.dataset.fee===active.fee)
              &&(!active.city||c.dataset.city===active.city)
              &&(!active.fav||favs.includes(c.dataset.id))
              &&timeOK(c);
      c.style.display=ok?'':'none';
      if(ok)n++;
    }});
    const cnt=document.getElementById('cnt');
    if(cnt)cnt.textContent='显示 '+n+' / {len(live)} 场 · 更新于 {today}';
  }}
  const grid=document.getElementById('grid');
  grid.addEventListener('click',ev=>{{
    const h=ev.target.closest('.heart');
    if(h){{
      const id=h.getAttribute('data-heart');
      const i=favs.indexOf(id);
      if(i>=0){{favs.splice(i,1);h.classList.remove('on');}}
      else{{favs.push(id);h.classList.add('on');}}
      saveFavs();
      if(active.fav)render();
      return;
    }}
    const a=ev.target.closest('.title-link');
    if(a){{ev.preventDefault();openModal(a);}}
  }});
  document.querySelectorAll('.heart').forEach(h=>{{
    if(favs.includes(h.getAttribute('data-heart')))h.classList.add('on');
  }});
  const modal=document.getElementById('modal');
  function openModal(a){{
    const card=a.closest('.card');
    modal.querySelector('.m-date').textContent=card.querySelector('.date').textContent;
    modal.querySelector('.m-title').textContent=a.textContent;
    modal.querySelector('.m-meta').innerHTML=card.querySelector('.meta').innerHTML;
    modal.querySelector('.m-loc').textContent=card.querySelector('.loc').textContent;
    const intro=a.getAttribute('data-intro')||'';
    modal.querySelector('.m-intro').textContent=intro||'暂无介绍，点下方「查看原文」了解详情。';
    const src=a.getAttribute('data-src')||'';
    modal.querySelector('.m-src').textContent=src?('来源: '+src):'';
    modal.querySelector('.m-link').href=a.href;
    modal.style.display='flex';
  }}
  modal.addEventListener('click',ev=>{{
    if(ev.target===modal||ev.target.closest('.modal-x'))modal.style.display='none';
  }});
  document.addEventListener('keydown',ev=>{{if(ev.key==='Escape')modal.style.display='none';}});
  render();
</script>
</body></html>"""


def main():
    with open(FEEDS_FILE, encoding="utf-8") as f:
        feeds = json.load(f)
    state = load_state()
    existing = {e["id"]: e for e in state.get("events", [])}
    existing, moved, dup = migrate_ids(existing)
    if moved or dup:
        print("id 迁移: %d 条改号, 合并重复 %d 条" % (moved, dup))
    today = datetime.date.today()
    added = []
    known_links = {norm_link(e.get("link", "")) for e in existing.values()}
    for feed in feeds:
        try:
            evs = process_feed(feed, known_links)
        except Exception as e:
            print("feed failed:", feed["name"], "->", e, file=sys.stderr)
            continue
        for ev in evs:
            # 统一按“是否过期”过滤：有结束日看结束日（当天仍有效），
            # 没结束日看开始日（政府站新闻的 date_start 是发布日，同样当天有效）。
            if is_expired(ev, today):
                continue
            if ev["id"] in existing:
                old = existing[ev["id"]]
                # 源恢复后重抓到同一条：把库里缺的介绍字段补上（其他字段保持不动）
                if not old.get("intro") and ev.get("intro"):
                    old["intro"] = ev["intro"]
                continue
            existing[ev["id"]] = ev
            added.append(ev)
    # 手动补录（小红书 / 公众号等抓不到的）：manual 文件为准，每次运行覆盖合并，
    # 这样在文件里改了介绍/时间，重跑一次就能生效。
    manual = load_manual()
    # manual_events.json 是补录的唯一权威来源：先清掉库里全部旧补录条目
    # （含按旧规则链接哈希入库的），再并入当前文件，防止标题改名后残留。
    removed_old_manual = 0
    for eid in [k for k, v in existing.items()
                if (v.get("source") or "").startswith("手动补录")]:
        del existing[eid]
        removed_old_manual += 1
    for ev in manual:
        if is_expired(ev, today):
            continue
        existing[ev["id"]] = ev
    if manual:
        print("手动补录: %d 条 (清旧补录 %d 条)" % (len(manual), removed_old_manual))
    # 清理已过期事件：过了结束日、或没结束日且已过开始日的，直接从库里删掉。
    # 不做这步 events.json 会无限堆积，越跑越大。
    dropped = 0
    for eid, e in list(existing.items()):
        if is_expired(e, today):
            del existing[eid]
            dropped += 1

    merged = list(existing.values())
    for e in merged:
        e.setdefault("city", "深圳")
        enrich_district(e)
    merged.sort(key=lambda e: e["date_start"])
    state["events"] = merged
    save_state(state)
    os.makedirs(BASE, exist_ok=True)
    with open(ICS_FILE, "w", encoding="utf-8", newline="") as f:
        f.write(build_ics(merged))
    with open(HTML_FILE, "w", encoding="utf-8") as f:
        f.write(build_html(merged))
    print(f"OK 总事件={len(merged)} 本次新增={len(added)} 清理过期={dropped} -> {ICS_FILE}")


if __name__ == "__main__":
    main()
