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

# 香港 18 区：场馆/地标/片区 -> 区名（Timable 香港活动区域标注用）
HK_DISTRICT_HINTS = [
    ("油尖旺", ("尖沙咀", "尖东", "旺角", "油麻地", "佐敦", "西九龙", "九龙站", "柯士甸",
              "M+", "西九文化区", "香港文化中心", "香港历史博物馆", "庙街", "奥运", "南昌")),
    ("湾仔区", ("铜锣湾", "湾仔", "会展", "跑马地", "天后", "大坑")),
    ("中西区", ("中环", "上环", "金钟", "西环", "坚尼地城", "石塘咀", "香港大会堂",
              "大馆", "太平山", "山顶", "兰桂坊")),
    ("东区", ("北角", "太古", "筲箕湾", "柴湾", "鰂鱼涌", "西湾河", "炮台山")),
    ("南区", ("香港仔", "鸭脷洲", "南区", "浅水湾", "赤柱", "黄竹坑", "海洋公园", "利东")),
    ("九龙城区", ("九龙城", "红磡", "何文田", "土瓜湾", "启德", "宋皇台")),
    ("深水埗区", ("深水埗", "长沙湾", "荔枝角", "美孚", "石硖尾", "西九龙中心")),
    ("黄大仙区", ("黄大仙", "乐富", "新蒲岗", "钻石山", "慈云山")),
    ("观塘区", ("观塘", "九龙湾", "牛头角", "将军澳", "调景岭", "蓝田", "APM", "坑口")),
    ("葵青区", ("葵涌", "葵芳", "青衣", "荃湾西", "葵兴")),
    ("沙田区", ("沙田", "马鞍山", "大围", "火炭", "科学园", "文化博物馆", "乌溪沙")),
    ("大埔区", ("大埔", "白石角", "太和")),
    ("荃湾区", ("荃湾", "深井", "青龙头")),
    ("屯门区", ("屯门",)),
    ("元朗区", ("元朗", "天水围", "朗屏", "锦田", "洪水桥")),
    ("北区", ("上水", "粉岭", "北区", "打鼓岭", "沙头角")),
    ("西贡区", ("西贡", "将军澳村", "清水湾", "调景岭站")),
    ("离岛区", ("东涌", "机场", "大屿山", "愉景湾", "长洲", "梅窝", "昂坪", "大澳", "亚洲国际博览馆", "博览馆")),
]

# 深圳/香港合并后的 district 合法值集合（前端联动筛选用）
SZ_DISTRICTS = [n for n, _ in DISTRICT_HINTS] + ["其他"]
HK_DISTRICTS = [n for n, _ in HK_DISTRICT_HINTS] + ["其他"]


def enrich_district(ev):
    """按标题/地点里的场馆关键词补齐区域。深圳区域=18 区中的对应区；香港同。
    幂等：已有具体区域（非"其他"/"周边"）的不再改。"""
    city = ev.get("city") or "深圳"
    if city == "深圳" and ev.get("district") not in ("", "其他"):
        return
    if city != "深圳" and ev.get("district") not in ("", "其他", "周边"):
        return
    hints = DISTRICT_HINTS if city == "深圳" else HK_DISTRICT_HINTS
    suffix = "区" if city == "深圳" else ""
    text = (ev.get("title") or "") + " " + (ev.get("location") or "")
    for name, keys in hints:
        if any(k in text for k in keys):
            if city == "深圳":
                ev["district_raw"] = name + ("新区" if name == "大鹏" else "区")
            else:
                ev["district_raw"] = name
            ev["district"] = name
            return
    # 未命中：深圳落"其他"；香港把旧值"周边"规范为"其他"（区分度交给映射，映射不到就是其他）
    if city != "深圳" and ev.get("district") in ("", "周边"):
        ev["district"] = "其他"


# ---------- 详情页补抓（intro / 封面图，2027-01 新增） ----------
# 列表页基本不带介绍（Timable/活动行/豆瓣 RSS 都是），介绍和封面图要从详情页拿。
# detail_cache.json 记录"处理过的链接"，处理过（含确实没有介绍）就不再抓，
# 保证日常运行只增量抓新活动；网络失败单独计数，连败 3 次放弃（源挂掉时不每天白跑）。

DETAIL_CACHE_FILE = os.path.join(BASE, "detail_cache.json")
# 防盗链/反爬/无价值详情页：intro 或图不从详情页补
_DETAIL_SKIP_HOSTS = ("mp.weixin.qq.com", "xhslink.com", "xiaohongshu.com",
                      "timable.com",   # 详情页 15-20s/页极慢，og:description 只是标签串；
                                       # 封面图列表页 thumbnail 已带，无需抓详情
                      )
_HTTPS_ONLY_HOSTS = ("timable.com",)  # http 连不通的站，保持 https
_DETAIL_RETRY_LIMIT = 3


def _load_detail_cache():
    if os.path.exists(DETAIL_CACHE_FILE):
        try:
            with open(DETAIL_CACHE_FILE, encoding="utf-8") as f:
                c = json.load(f)
                c.setdefault("done", {})
                c.setdefault("fail", {})
                return c
        except Exception:
            pass
    return {"done": {}, "fail": {}}


def _save_detail_cache(c):
    with open(DETAIL_CACHE_FILE, "w", encoding="utf-8") as f:
        json.dump(c, f, ensure_ascii=False)


def _og_extract(raw):
    """从详情页 HTML 提取 og:description（或 meta description）与 og:image。"""
    desc = ""
    for pat in (r'<meta[^>]+property=["\']og:description["\'][^>]*content=["\']([^"\']+)["\']',
                r'<meta[^>]+content=["\']([^"\']+)["\'][^>]*property=["\']og:description["\']',
                r'<meta[^>]+name=["\']description["\'][^>]*content=["\']([^"\']+)["\']'):
        m = re.search(pat, raw, re.I)
        if m:
            desc = html.unescape(m.group(1)).strip()
            break
    img = ""
    for pat in (r'<meta[^>]+property=["\']og:image["\'][^>]*content=["\']([^"\']+)["\']',
                r'<meta[^>]+content=["\']([^"\']+)["\'][^>]*property=["\']og:image["\']'):
        m = re.search(pat, raw, re.I)
        if m:
            img = html.unescape(m.group(1)).strip()
            break
    return desc, img


def enrich_details(events):
    """给 intro 为空或 image 为空的活动抓详情页补内容。幂等 + 缓存。"""
    cache = _load_detail_cache()
    done, fail = cache["done"], cache["fail"]
    dirty = False
    todo = [e for e in events
            if e.get("link") and (not e.get("intro") or not e.get("image"))
            and not any(h in e["link"] for h in _DETAIL_SKIP_HOSTS)]
    todo = [e for e in todo
            if e["link"] not in done and fail.get(e["link"], 0) < _DETAIL_RETRY_LIMIT]
    if not todo:
        return 0
    print("详情页补抓: %d 条待处理" % len(todo))
    got = 0
    host_fails = {}  # 同域名熔断：连败 N 次说明该站挂了/反爬，本轮剩余全部跳过
    skipped_host = set()

    def _host(url):
        m = re.match(r"https?://([^/]+)", url or "")
        return m.group(1) if m else url

    for i, e in enumerate(todo):
        h = _host(e["link"])
        if h in skipped_host:
            continue
        if host_fails.get(h, 0) >= 5:
            print("  [%s] 连续失败 %d 次，本轮跳过该站剩余 %d 条"
                  % (h, host_fails[h], sum(1 for x in todo[i:] if _host(x["link"]) == h)),
                  file=sys.stderr)
            skipped_host.add(h)
            continue
        try:
            raw = fetch_html(e["link"], retries=1)
        except Exception:
            host_fails[h] = host_fails.get(h, 0) + 1
            fail[e["link"]] = fail.get(e["link"], 0) + 1
            if fail[e["link"]] >= _DETAIL_RETRY_LIMIT:
                done[e["link"]] = 1  # 连败放弃，防止每天重试
            dirty = True
            continue
        desc, img = _og_extract(raw)
        changed = False
        if not e.get("intro") and len(desc) >= 15:
            e["intro"] = clip(desc, 600)
            changed = True
        if not e.get("image") and img:
            e["image"] = img
            changed = True
        # 有内容 → 记 done；页面能打开但啥都没有 → 也记 done（源本来就没有）
        done[e["link"]] = 1
        fail.pop(e["link"], None)
        dirty = True
        if changed:
            got += 1
        if (i + 1) % 50 == 0:
            _save_detail_cache(cache)  # 分批落盘，中断不全丢
            print("  详情页进度 %d/%d (补到 %d 条)" % (i + 1, len(todo), got))
    if dirty:
        _save_detail_cache(cache)
    print("详情页补抓完成: 补到内容 %d 条" % got)
    return got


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
    """抓 HTML。政府站对境外/云机房 IP 时常 reset，加少量重试（降 http 试）；
    本地宝有反爬风控，重试反而会激怒它，调用时传 retries=0。
    _HTTPS_ONLY_HOSTS 里的站必须保持 https（http 会连不上/反复重定向）。
    URL 含中文（Timable permalink）时 urllib 会 ascii 编码报错，先 percent-encode。"""
    last = None
    from urllib.parse import quote as _q
    url = _q(url, safe=":/?#[]@!$&'()*+,;=%~")
    https_only = any(h in url for h in _HTTPS_ONLY_HOSTS)
    candidates = [url]
    if url.startswith("https://") and not https_only:
        candidates.append("http://" + url[8:])
    for u in candidates:
        for i in range(retries + 1):
            try:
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
        # 场地/地址/图直接从 sections + thumbnail 取（列表页 SSR 自带，不用抓详情页）
        loc_obj, addr, timg = "", "", ""
        for s in sections:
            if isinstance(s.get("location"), dict) and s["location"].get("name"):
                loc_obj = s["location"]["name"]
            addr = (s.get("address") or "").strip()
            if loc_obj or addr:
                break
        thumb = ev.get("thumbnail")
        if isinstance(thumb, dict):
            timg = (thumb.get("url") or "").strip()
        raw_desc = ev.get("description") or ""
        if not isinstance(raw_desc, str):
            raw_desc = json.dumps(raw_desc, ensure_ascii=False) if raw_desc else ""
        intro = clip(raw_desc, 600)
        # 场地兜底：标题尾部＠场地 > sections 场地名 > 地址
        location = (mv.group(1) if mv else "") or loc_obj or addr
        loc_text = " ".join([loc_obj, addr])  # 18 区匹配文本（地址里有"香港新界屯门…"）

        # 18 区匹配：地址+场地名优先（地址含"香港新界屯门…"这类明确线索），标题兜底
        dist = "其他"
        text_d = loc_text + " " + name
        for hname, keys in HK_DISTRICT_HINTS:
            if any(k in text_d for k in keys):
                dist = hname
                break

        out.append({
            "title": name,
            "date_start": d_start.isoformat(),
            "date_end": d_end.isoformat() if d_end else None,
            "city": "香港",
            "district_raw": dist,
            "district": dist,
            "location": location,
            "category": _hk_category(name),
            "price": price,
            "is_free": is_free,
            "link": "https://timable.com/hk/cn/event/%s/%s" % (ev["id"], ev.get("permalink") or ""),
            "intro": intro,
            "time_note": note,
            "image": timg,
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
            mimg = re.search(r'data-src=["\']([^"\']+\.(?:jpg|png|webp)[^"\']*)["\']', card, re.I) or \
                re.search(r'<img[^>]+src=["\']([^"\']+\.(?:jpg|png|webp)[^"\']*)["\']', card, re.I)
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
                "image": (mimg.group(1) if mimg else ""),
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
                "image": _og_extract(raw_detail)[1],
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
    # 城市对应区域集合（前端联动：选城市后区域行只显示该城市的区域）
    city_districts = {}
    for c in cities:
        city_districts[c] = sorted({(e.get("district") or "其他")
                                    for e in live if (e.get("city") or "深圳") == c},
                                   key=lambda d: (d == "其他", d))
    all_dists = sorted({d for ds in city_districts.values() for d in ds},
                       key=lambda d: (d == "其他", d))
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
        img = html.escape(ev.get("image") or "", quote=True)
        cat = html.escape(ev["category"])
        # 图文卡：图左文右；无图用分类字占位
        thumb = (f'<div class="thumb hasimg"><img src="{img}" loading="lazy" alt=""></div>'
                 if img else f'<div class="thumb"><span class="thumb-cat">{cat}</span></div>')
        date_disp = html.escape(ev["date_start"][5:].replace("-", "/")) + \
            ((' ~ ' + html.escape(ev["date_end"][5:].replace("-", "/"))) if ev.get("date_end") else '')
        loc_disp = html.escape(" ".join(p for p in [ev["district_raw"] if ev["district_raw"] != "其他" else "", ev.get("location") or ""] if p.strip()))
        cards.append(f"""
        <div class="card" data-id="{ev['id']}" data-city="{html.escape(city)}" data-district="{ev['district']}" data-category="{ev['category']}" data-fee="{ev['is_free']}" data-s="{ev['date_start']}" data-e="{end_attr}" data-hasend="{has_end}">
          <button class="heart" data-heart="{ev['id']}" title="心动">&#9825;</button>
          {thumb}
          <div class="cbody">
            <div class="title"><a href="{html.escape(ev['link'])}" target="_blank" rel="noopener" class="title-link" data-intro="{intro}" data-src="{src}" data-img="{img}">{html.escape(ev['title'])}</a></div>
            <div class="date">{date_disp}</div>
            <div class="loc">{loc_disp}</div>
            <div class="meta">
              <span class="tag cat">{cat}</span>
              {city_tag}<span class="tag dist">{html.escape(ev['district'])}</span>
              <span class="price {free_badge}">{html.escape(ev['price'] or '费用未知')}</span>
            </div>
          </div>
        </div>""")
    body = "\n".join(cards) if cards else '<p class="empty">暂无未来活动</p>'
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>深圳线下活动看板</title>
<style>
  :root {{ --bg:#f5f7fa; --card:#fff; --ink:#1f2329; --muted:#6b7280; --line:#e5e7eb; --blue:#2563eb; --green:#00b96b; --green-d:#059669; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif; background:var(--bg); color:var(--ink); }}
  header {{ position:sticky; top:0; background:#fff; border-bottom:1px solid var(--line); padding:10px 18px 6px; z-index:30; }}
  .hd-top {{ display:flex; align-items:center; gap:10px; flex-wrap:wrap; }}
  h1 {{ font-size:17px; margin:0; }}
  .count {{ color:var(--muted); font-size:13px; }}
  .sub {{ margin-left:auto; background:#f0fdf6; color:var(--green-d); border:1px solid #bbf7d0; padding:6px 12px; border-radius:8px; font-family:inherit; text-decoration:none; font-size:13px; font-weight:600; cursor:pointer; white-space:nowrap; }}
  .sub:active {{ background:#dcfce7; }}
  .searchbar {{ margin:10px 0 6px; display:flex; align-items:center; gap:8px; border:1px solid #e5e7eb; border-radius:999px; padding:4px 6px 4px 14px; background:#fff; }}
  .searchbar:focus-within {{ border-color:var(--green); box-shadow:0 0 0 3px rgba(0,185,107,.1); }}
  .s-ico {{ display:flex; color:#9ca3af; }}
  .s-ico svg {{ width:18px; height:18px; }}
  .searchbar input {{ flex:1; min-width:0; border:none; outline:none; font-size:14px; color:var(--ink); background:transparent; }}
  .s-div {{ width:1px; height:18px; background:var(--line); }}
  .s-go {{ border:none; background:transparent; color:var(--green); font-size:14px; font-weight:600; padding:6px 12px; cursor:pointer; }}
  .catrow {{ display:flex; gap:20px; overflow-x:auto; scrollbar-width:none; padding:0 2px; }}
  .catrow::-webkit-scrollbar {{ display:none; }}
  .catbtn {{ flex:none; border:none; background:none; padding:4px 2px 8px; display:flex; flex-direction:column; align-items:center; gap:4px; color:#4b5563; font-size:13px; cursor:pointer; white-space:nowrap; border-bottom:2px solid transparent; }}
  .catbtn svg {{ width:24px; height:24px; stroke:var(--green); }}
  .catbtn.on {{ color:var(--ink); font-weight:600; border-bottom-color:var(--green); }}
  .bar {{ display:flex; align-items:center; gap:6px; flex-wrap:wrap; padding:6px 0 2px; border-top:1px solid #f3f4f6; }}
  .bar-brk {{ display:none; }}
  .dd {{ position:relative; }}
  .dd-btn {{ border:none; background:none; font-size:14px; color:var(--ink); padding:6px 10px; cursor:pointer; display:inline-flex; align-items:center; gap:4px; border-radius:8px; white-space:nowrap; }}
  .dd-btn:hover {{ background:#f9fafb; }}
  .dd-btn.on {{ color:var(--green); font-weight:600; }}
  .dd-btn .caret {{ display:inline-flex; align-items:center; justify-content:center; color:#9ca3af; line-height:0; }}
  .dd-btn .caret svg {{ width:10px; height:10px; display:block; }}
  .dd-menu {{ display:none; position:absolute; top:calc(100% + 6px); left:0; z-index:40; min-width:150px; max-width:min(92vw,360px); background:#fff; border:1px solid var(--line); border-radius:10px; box-shadow:0 8px 24px rgba(15,23,42,.12); padding:6px; }}
  .dd.open .dd-menu {{ display:block; max-height:280px; overflow-y:auto; }}
  .dd:nth-last-child(-n+2) .dd-menu {{ left:auto; right:0; }}
  .opt {{ display:block; width:100%; text-align:left; border:none; background:none; padding:8px 10px; font-size:13px; border-radius:7px; cursor:pointer; color:var(--ink); }}
  .opt:hover {{ background:#f3f4f6; }}
  .opt.on {{ color:var(--green); font-weight:600; background:#f0fdf6; }}
  .grid {{ display:grid; grid-template-columns:repeat(auto-fill,minmax(330px,1fr)); gap:12px; padding:14px 18px 32px; max-width:1100px; margin:0 auto; }}
  .card {{ background:var(--card); border:1px solid var(--line); border-radius:12px; display:flex; overflow:hidden; position:relative; cursor:pointer; }}
  .card:hover {{ box-shadow:0 2px 10px rgba(37,99,235,.12); }}
  .thumb {{ width:118px; min-height:118px; flex:none; position:relative; background:linear-gradient(135deg,#dbeafe,#ede9fe); display:flex; align-items:center; justify-content:center; overflow:hidden; }}
  .thumb img {{ display:block; width:100%; height:100%; object-fit:cover; position:absolute; inset:0; }}
  .thumb-cat {{ font-size:14px; color:#6366f1; font-weight:600; }}
  .thumb.hasimg .thumb-cat {{ display:none; }}
  .cbody {{ flex:1; padding:10px 12px; display:flex; flex-direction:column; gap:4px; min-width:0; }}
  .heart {{ position:absolute; top:6px; right:6px; border:none; background:rgba(255,255,255,.85); border-radius:50%; width:28px; height:28px; font-size:15px; color:#9ca3af; cursor:pointer; line-height:1; padding:0; }}
  .heart.on {{ color:#ef4444; }}
  .title {{ font-size:14px; font-weight:600; line-height:1.4; padding-right:30px; display:-webkit-box; -webkit-line-clamp:2; -webkit-box-orient:vertical; overflow:hidden; }}
  .title a {{ color:var(--ink); text-decoration:none; cursor:pointer; }}
  .title a:hover {{ color:var(--blue); }}
  .date {{ font-size:12px; color:var(--blue); font-weight:600; }}
  .loc {{ font-size:12px; color:var(--muted); white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }}
  .meta {{ display:flex; flex-wrap:wrap; gap:6px; align-items:center; margin-top:auto; }}
  .tag {{ font-size:11px; padding:2px 8px; border-radius:6px; background:#eef2ff; color:#3730a3; }}
  .tag.dist {{ background:#ecfdf5; color:#047857; }}
  .tag.city {{ background:#fff7ed; color:#c2410c; }}
  .price {{ font-size:13px; font-weight:600; margin-left:auto; }}
  .price.free {{ color:#059669; }}
  .price.paid {{ color:#d97706; }}
  .price.unk {{ color:var(--muted); font-weight:400; }}
  .empty {{ color:var(--muted); padding:40px; text-align:center; }}
  .modal {{ position:fixed; inset:0; background:rgba(15,23,42,.45); display:none; align-items:center; justify-content:center; z-index:50; padding:20px; }}
  .modal-box {{ background:#fff; border-radius:12px; max-width:640px; width:100%; max-height:82vh; overflow-y:auto; padding:22px 24px; position:relative; }}
  .m-img {{ margin:-22px -24px 14px; max-height:240px; overflow:hidden; display:none; }}
  .m-img img {{ width:100%; object-fit:cover; }}
  .modal-x {{ position:absolute; top:10px; right:12px; border:none; background:rgba(255,255,255,.9); border-radius:50%; width:30px; height:30px; font-size:15px; color:var(--muted); cursor:pointer; z-index:2; }}
  .m-date {{ color:var(--blue); font-weight:600; font-size:13px; }}
  .m-title {{ margin:6px 0 10px; font-size:18px; line-height:1.4; }}
  .m-loc {{ font-size:13px; color:var(--muted); margin:8px 0; }}
  .m-intro {{ font-size:13px; line-height:1.7; white-space:pre-wrap; margin:10px 0; padding:12px; background:#f8fafc; border:1px solid var(--line); border-radius:8px; }}
  .m-src {{ font-size:12px; color:var(--muted); margin-bottom:10px; }}
  .m-link {{ display:inline-block; color:var(--blue); text-decoration:none; font-size:13px; font-weight:600; }}
  @media (max-width:480px) {{
    header {{ padding:8px 12px 4px; }}
    .hd-top {{ gap:4px 10px; }}
    h1 {{ order:1; font-size:16px; }}
    .sub {{ order:2; padding:5px 10px; font-size:12px; }}
    .count {{ order:3; flex:1 0 100%; font-size:12px; margin-top:2px; }}
    .searchbar {{ margin:8px 0 4px; }}
    .catrow {{ gap:12px; }}
    .catbtn {{ font-size:11px; padding-bottom:6px; }}
    .catbtn svg {{ width:20px; height:20px; }}
    .bar {{ flex-wrap:nowrap; overflow-x:auto; scrollbar-width:none; gap:0; padding:3px 0 2px; }}
    .bar::-webkit-scrollbar {{ display:none; }}
    .bar .dd {{ flex:none; }}
    .bar-brk {{ display:none; }}
    .dd-btn {{ padding:4px 2px; font-size:11px; gap:1px; }}
    .dd-btn .caret svg {{ width:8px; height:8px; }}
    .dd-menu {{ position:fixed; top:var(--bar-bottom,220px); left:0; right:0; width:100%; max-width:none; max-height:280px; border-radius:0 0 12px 12px; box-shadow:0 10px 24px rgba(15,23,42,.15); }}
    .dd-menu {{ max-width:min(92vw,300px); }}
    .grid {{ grid-template-columns:1fr; gap:10px; padding:10px 12px 28px; }}
    .card {{ min-height:96px; }}
    .thumb {{ width:96px; min-height:96px; }}
    .cbody {{ padding:8px 10px; gap:3px; }}
    .title {{ font-size:13px; padding-right:26px; }}
    .heart {{ width:24px; height:24px; font-size:13px; top:5px; right:5px; }}
    .date, .loc {{ font-size:11px; }}
    .meta {{ gap:4px; }}
    .tag {{ font-size:10px; padding:2px 6px; }}
    .price {{ font-size:12px; }}
  }}
</style></head>
<body>
<header>
  <div class="hd-top">
    <h1>深圳线下活动看板</h1>
    <span class="count" id="cnt">共 {len(live)} 场 · 更新于 {today}</span>
    <button class="sub" id="copy-ics" type="button" title="复制日历订阅链接">复制日历链接</button>
  </div>
  <div class="searchbar">
    <span class="s-ico"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="11" cy="11" r="7"/><path d="M21 21l-4-4"/></svg></span>
    <input id="kw" placeholder="搜索活动名称、地点、来源" autocomplete="off">
    <span class="s-div"></span>
    <button class="s-go" id="s-go">搜索</button>
  </div>
  <div class="catrow" id="catrow"></div>
  <div class="bar" id="bar"></div>
</header>
<div class="grid" id="grid">{body}</div>
<div class="modal" id="modal">
  <div class="modal-box">
    <div class="m-img" id="mImg"><img src="" alt=""></div>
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
  const catIcons={{
    "全部":'<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>',
    "展览":'<rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="8.5" cy="9" r="1.5"/><path d="M21 16l-5-5-4 4-2-2-7 7"/>',
    "演出":'<path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/>',
    "讲座":'<path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/>',
    "市集":'<path d="M6 2L3 6v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2V6l-3-4z"/><path d="M3 6h18"/><path d="M16 10a4 4 0 0 1-8 0"/>',
    "亲子":'<path d="M20.8 4.6a5.5 5.5 0 0 0-7.8 0L12 5.7l-1-1.1a5.5 5.5 0 0 0-7.8 7.8l1 1L12 21l7.8-7.6 1-1a5.5 5.5 0 0 0 0-7.8z"/>',
    "其他":'<circle cx="12" cy="12" r="2"/><ellipse cx="12" cy="12" rx="10" ry="4"/><ellipse cx="12" cy="12" rx="4" ry="10"/>'
  }};
  const fees=["免费","收费","未知"];
  const times=[["today","今天"],["week","本周"],["month","本月"],["ongoing","进行中"]];
  const sorts=[["","综合排序"],["free","免费优先"],["img","有图优先"]];
  const cities={json.dumps(cities, ensure_ascii=False)};
  const cityDist={json.dumps(city_districts, ensure_ascii=False)};
  const allDists={json.dumps(all_dists, ensure_ascii=False)};
  let favs=[];
  try{{favs=JSON.parse(localStorage.getItem('szh-fav')||'[]');if(!Array.isArray(favs))favs=[];}}catch(e){{favs=[];}}
  function saveFavs(){{try{{localStorage.setItem('szh-fav',JSON.stringify(favs));}}catch(e){{}}}}
  function pad(n){{return String(n).padStart(2,'0');}}
  function iso(d){{return d.getFullYear()+'-'+pad(d.getMonth()+1)+'-'+pad(d.getDate());}}
  function todayStr(){{return iso(new Date());}}
  function weekRange(){{const d=new Date();const day=(d.getDay()+6)%7;const mon=new Date(d);mon.setDate(d.getDate()-day);const sun=new Date(mon);sun.setDate(mon.getDate()+6);return [iso(mon),iso(sun)];}}
  function monthRange(){{const d=new Date();return [iso(new Date(d.getFullYear(),d.getMonth(),1)),iso(new Date(d.getFullYear(),d.getMonth()+1,0))];}}
  const catrow=document.getElementById('catrow'),bar=document.getElementById('bar');
  const kwEl=document.getElementById('kw');
  let active={{cat:'',sort:'',time:'',city:'',dist:'',fee:'',fav:''}};
  let kw='';
  function distList(){{return active.city?(cityDist[active.city]||[]):allDists;}}
  function closeDD(){{document.querySelectorAll('.dd.open').forEach(x=>x.classList.remove('open'));}}
  document.addEventListener('click',e=>{{if(!e.target.closest('.dd'))closeDD();}});
  function setFilter(k,v){{
    active[k]=v;
    if(k==='city'&&active.dist&&!distList().includes(active.dist))active.dist='';
    renderAll();
  }}
  function renderCatrow(){{
    catrow.innerHTML='';
    [['全部',''],...cats.map(c=>[c,c])].forEach(([label,val])=>{{
      const b=document.createElement('button');
      b.className='catbtn'+(active.cat===val?' on':'');
      b.innerHTML='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">'+(catIcons[label]||catIcons['其他'])+'</svg><span>'+label+'</span>';
      b.onclick=()=>setFilter('cat',val);
      catrow.appendChild(b);
    }});
  }}
  function dd(label,on,items){{
    const wrap=document.createElement('div');wrap.className='dd';
    const btn=document.createElement('button');btn.className='dd-btn'+(on?' on':'');
    btn.innerHTML=label+' <span class="caret"><svg viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M2.5 4.5L6 8l3.5-3.5"/></svg></span>';
    btn.onclick=e=>{{e.stopPropagation();const was=wrap.classList.contains('open');closeDD();if(!was){{document.documentElement.style.setProperty('--bar-bottom',(bar.getBoundingClientRect().bottom+6)+'px');wrap.classList.add('open');}}}};
    wrap.appendChild(btn);
    const menu=document.createElement('div');menu.className='dd-menu';
    items.forEach(([text,k,v])=>{{
      const o=document.createElement('button');o.className='opt'+(active[k]===v?' on':'');
      o.textContent=text;o.onclick=()=>{{setFilter(k,v);closeDD();}};menu.appendChild(o);
    }});
    wrap.appendChild(menu);
    return wrap;
  }}
  function renderBar(){{
    bar.innerHTML='';
    const sortLabel=(sorts.find(x=>x[0]===active.sort)||sorts[0])[1];
    bar.appendChild(dd(sortLabel,!!active.sort,sorts.map(([v,t])=>[t,'sort',v])));
    const timeLabel=active.time?(times.find(x=>x[0]===active.time)||[null,'全部时间'])[1]:'全部时间';
    bar.appendChild(dd(timeLabel,!!active.time,[['全部时间','time',''],...times.map(([v,t])=>[t,'time',v])]));
    bar.appendChild(dd(active.city||'全部城市',!!active.city,[['全部城市','city',''],...cities.map(c=>[c,'city',c])]));
    bar.appendChild(dd(active.dist||'全部区域',!!active.dist,[['全部区域','dist',''],...distList().map(d=>[d,'dist',d])]));
    bar.appendChild(dd(active.fee||'全部费用',!!active.fee,[['全部费用','fee',''],...fees.map(x=>[x,'fee',x])]));
    const fav=document.createElement('button');
    fav.className='dd-btn'+(active.fav?' on':'');
    fav.textContent=(active.fav?'♥':'♡')+' 心动';
    fav.onclick=()=>{{active.fav=active.fav?'':'on';renderAll();}};
    bar.appendChild(fav);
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
  function renderCards(){{
    const q=kw.trim().toLowerCase();
    let n=0;
    document.querySelectorAll('.card').forEach(c=>{{
      const ok=(!active.cat||c.dataset.category===active.cat)
              &&(!active.dist||c.dataset.district===active.dist)
              &&(!active.fee||c.dataset.fee===active.fee)
              &&(!active.city||c.dataset.city===active.city)
              &&(!active.fav||favs.includes(c.dataset.id))
              &&timeOK(c)
              &&(!q||(c.textContent+' '+(c.querySelector('.title-link').getAttribute('data-intro')||'')).toLowerCase().includes(q));
      c.style.display=ok?'':'none';
      if(ok)n++;
    }});
    const g=document.getElementById('grid');
    const shown=Array.from(g.querySelectorAll('.card')).filter(c=>c.style.display!=='none');
    if(active.sort==='free')shown.sort((a,b)=>(a.dataset.fee==='免费'?0:1)-(b.dataset.fee==='免费'?0:1));
    else if(active.sort==='img')shown.sort((a,b)=>(b.querySelector('.thumb').classList.contains('hasimg')?1:0)-(a.querySelector('.thumb').classList.contains('hasimg')?1:0));
    shown.forEach(c=>g.appendChild(c));
    const cnt=document.getElementById('cnt');
    if(cnt)cnt.textContent='显示 '+n+' / {len(live)} 场 · 更新于 {today}';
  }}
  function renderAll(){{renderCatrow();renderBar();renderCards();}}
  kwEl.addEventListener('input',()=>{{kw=kwEl.value;renderCards();}});
  document.getElementById('s-go').onclick=()=>{{kw=kwEl.value;renderCards();kwEl.blur();}};
  const ICS_URL='https://09hzdu.github.io/shenzhen-events/events.ics';
  function copyICS(){{
    if(navigator.clipboard&&navigator.clipboard.writeText)return navigator.clipboard.writeText(ICS_URL);
    return new Promise((res,rej)=>{{
      const ta=document.createElement('textarea');ta.value=ICS_URL;
      ta.style.cssText='position:fixed;left:-9999px;top:0';document.body.appendChild(ta);
      ta.select();try{{document.execCommand('copy')?res():rej(new Error('copy'));}}catch(e){{rej(e);}}
      ta.remove();
    }});
  }}
  const icsBtn=document.getElementById('copy-ics');
  icsBtn.addEventListener('click',()=>{{
    copyICS().then(()=>{{const old=icsBtn.textContent;icsBtn.textContent='✓ 已复制链接';setTimeout(()=>icsBtn.textContent=old,2000);}})
      .catch(()=>prompt('复制日历订阅链接：',ICS_URL));
  }});
  renderAll();
  document.querySelectorAll('.thumb').forEach(t=>{{
    const img=t.querySelector('img');
    if(img&&img.src)t.classList.add('hasimg');
    else img&&(img.style.display='none');
    img&&img.addEventListener('error',()=>{{img.style.display='none';t.classList.remove('hasimg');}});
    if(img&&img.complete&&img.naturalWidth===0){{img.style.display='none';t.classList.remove('hasimg');}}
  }});
  const grid=document.getElementById('grid');
  grid.addEventListener('click',ev=>{{
    const h=ev.target.closest('.heart');
    if(h){{
      const id=h.getAttribute('data-heart');
      const i=favs.indexOf(id);
      if(i>=0){{favs.splice(i,1);h.classList.remove('on');}}
      else{{favs.push(id);h.classList.add('on');}}
      saveFavs();
      if(active.fav)renderCards();
      return;
    }}
    const card=ev.target.closest('.card');
    if(card){{
      const a=card.querySelector('.title-link');
      if(a){{ev.preventDefault();openModal(a);}}
    }}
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
    const mImgBox=modal.querySelector('.m-img'),mImg=mImgBox.querySelector('img');
    const img=a.getAttribute('data-img')||'';
    if(img){{mImg.src=img;mImgBox.style.display='block';}}
    else{{mImgBox.style.display='none';}}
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
                # 源恢复后重抓到同一条：把库里缺的字段补上（其他字段保持不动）
                if not old.get("intro") and ev.get("intro"):
                    old["intro"] = ev["intro"]
                if not old.get("image") and ev.get("image"):
                    old["image"] = ev["image"]
                # 区域演进：老条目还是粗值（其他/周边/空）而新数据有具体区 → 更新
                if old.get("district") in ("", "其他", "周边") and \
                        ev.get("district") and ev["district"] != "其他":
                    old["district"] = ev["district"]
                    old["district_raw"] = ev.get("district_raw") or ev["district"]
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
    # 详情页补抓：intro / 封面图（缓存增量，日常只抓新活动）
    try:
        enrich_details(merged)
    except Exception as e:
        print("详情页补抓失败（不影响本次发布）:", e, file=sys.stderr)
    # 封面图归一化：相对路径 / 协议相对路径补全为绝对 URL（前端 img 需要可直接加载）
    from urllib.parse import urlparse
    for e in merged:
        img = (e.get("image") or "").strip()
        if img.startswith("//"):
            img = "https:" + img
        elif img.startswith("/"):
            p = urlparse(e.get("link") or "")
            img = (p.scheme + "://" + p.netloc + img) if p.scheme else ""
        e["image"] = img if img.startswith("http") else ""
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
