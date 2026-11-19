# -*- coding: utf-8 -*-
"""百度 / 必应关键词搜图。

两个引擎都只做一件事：给关键词和数量，返回 [{url, source, title}]。
拿不到就返回空列表并抛出 / 记录原因，由调用方决定算不算失败。

必应说明（实测 2026-11）：
    国内访问 www.bing.com 会被 302 到 cn.bing.com，但 /images/async 的路径和
    返回结构完全一致（a.iusc 的 m 属性里带 murl），只要跟随重定向就能正常出图。
    所以这里**不校验域名**，只看有没有解析到结果。
    真正的失败形态是「200 但结果数为 0」（限流/降级），不是重定向。
"""
import json
import re
import time
from urllib.parse import quote, urlsplit

import requests

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36")

HEADERS = {
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,"
              "image/webp,image/apng,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Accept-Encoding": "gzip, deflate",
    "Connection": "keep-alive",
}
BAIDU_HEADERS = dict(HEADERS, Referer="https://image.baidu.com/")
BING_HEADERS = dict(HEADERS, Referer="https://www.bing.com/")

BAIDU_PAGE_SIZE = 30


class SearchError(RuntimeError):
    """搜索整体不可用（比如被反爬直接拦掉）。"""


def _cancel(should_cancel):
    try:
        return bool(should_cancel and should_cancel())
    except Exception:
        return False


def safe_json_parse(text):
    """容错解析百度返回的 JSON。

    百度对含英文/特殊字符的关键词会返回非法转义（如 \\x26），
    标准 json.loads 会抛 Invalid \\escape，这里清理后再试一次。
    """
    try:
        return json.loads(text)
    except (json.JSONDecodeError, ValueError):
        pass
    cleaned = re.sub(r"\\x([0-9a-fA-F]{2})", r"\\u00\1", text)
    cleaned = re.sub(r'\\(?![\\"/bfnrtu])', "", cleaned)
    return json.loads(cleaned)


def search_baidu(keyword, count=20, timeout=15, should_cancel=None):
    """百度图片搜索。先访问搜索页拿 Cookie，再调 acjson 接口，绕过反爬。

    返回 [{url, source='baidu', title}]；被拦截时抛 SearchError。
    """
    keyword = str(keyword or "").strip()
    count = max(1, int(count or 1))
    if not keyword:
        return []

    session = requests.Session()
    session.headers.update({"User-Agent": UA,
                            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"})
    page_url = ("https://image.baidu.com/search/index?tn=baiduimage&word="
                + quote(keyword))
    try:
        session.get(page_url, timeout=timeout)
    except requests.RequestException:
        pass                        # 拿不到 Cookie 也继续试，接口有时还能出结果

    out, seen = [], set()
    pn, rn = 0, BAIDU_PAGE_SIZE
    max_pages = max(1, (count // rn) + 2)   # 多取一两页，抵掉失效链接

    for page in range(max_pages):
        if len(out) >= count or _cancel(should_cancel):
            break
        try:
            resp = session.get(
                "https://image.baidu.com/search/acjson",
                params={"tn": "resultjson_com", "ipn": "rj", "ct": "201326592",
                        "fp": "result", "word": keyword, "queryWord": keyword,
                        "cl": "2", "lm": "-1", "ie": "utf-8", "oe": "utf-8",
                        "face": "0", "istype": "2", "nc": "1",
                        "pn": str(pn), "rn": str(rn), "pid": "pcweb"},
                headers={"Referer": page_url,
                         "X-Requested-With": "XMLHttpRequest",
                         "Accept": "application/json, text/javascript, */*; q=0.01"},
                timeout=timeout)
            body = (resp.text or "").strip()
            if not body or "antiFlag" in body or "Forbid spider" in body:
                if page == 0:
                    raise SearchError("百度返回验证页（被限流）")
                break
            data = safe_json_parse(body)
        except SearchError:
            raise
        except Exception as e:
            if page == 0:
                raise SearchError("百度接口异常：%s" % str(e)[:80])
            break

        got = 0
        for item in data.get("data") or []:
            if not isinstance(item, dict):
                continue
            # thumbURL 走百度自家 CDN，最稳定；objURL 经常是原站防盗链
            url = item.get("thumbURL") or item.get("middleURL") or item.get("objURL")
            if not url or not str(url).startswith("http") or url in seen:
                continue
            seen.add(url)
            out.append({"url": url, "source": "baidu",
                        "title": item.get("fromPageTitleEnc") or ""})
            got += 1
            if len(out) >= count:
                break
        pn += rn
        if not got:
            break
        time.sleep(0.3)             # 礼貌延迟，别把接口打急
    return out[:count]


def search_bing(keyword, count=20, timeout=15, should_cancel=None):
    """必应图片搜索（/images/async 接口）。

    返回 [{url, source='bing', title}]。200 但解析不到结果是软失败，返回 []。
    """
    keyword = str(keyword or "").strip()
    count = max(1, int(count or 1))
    if not keyword:
        return []

    out, seen = [], set()
    first = 1
    # 每页 35 条，最多翻到拿够为止（翻页太深必应会给重复结果）
    max_pages = max(1, (count // 35) + 2)

    for page in range(max_pages):
        if len(out) >= count or _cancel(should_cancel):
            break
        try:
            resp = requests.get(
                "https://www.bing.com/images/async",
                params={"q": keyword, "first": str(first),
                        "count": str(min(count + 10, 150)), "qft": "",
                        "form": "IRFLTR"},
                headers=BING_HEADERS, timeout=timeout, allow_redirects=True)
            resp.encoding = "utf-8"
            html = resp.text or ""
        except Exception as e:
            if page == 0:
                raise SearchError("必应请求失败：%s" % str(e)[:80])
            break

        got = 0
        for m in re.finditer(r'class="iusc"[^>]*?\bm="([^"]*)"', html):
            if len(out) >= count:
                break
            try:
                mdata = json.loads(_html_unescape(m.group(1)))
            except Exception:
                continue
            url = mdata.get("murl") or ""
            if not url.startswith("http"):
                continue
            key = urlsplit(url)._replace(query="").geturl()
            if key in seen:
                continue
            seen.add(key)
            out.append({"url": url, "source": "bing", "title": mdata.get("t") or ""})
            got += 1
        if not got:
            break
        first += 35
        time.sleep(0.3)
    return out[:count]


def _html_unescape(s):
    """Bing 把 m 属性里的 JSON 用 &quot; 转义过，先还原再说。"""
    return (s.replace("&quot;", '"').replace("&amp;", "&")
             .replace("&#39;", "'").replace("&lt;", "<").replace("&gt;", ">"))


def search(engine, keyword, count=20, fallback="", timeout=15, should_cancel=None):
    """带退化的搜索：长关键词几乎没结果时，用角色原名再搜一次。

    为什么需要：必应对「Son Goku official art」这类组合词经常只回 1 条，
    换成「Son Goku」立刻就有几十条。不退化的话这一份配额就白丢了。
    """
    fn = {"baidu": search_baidu, "bing": search_bing}.get(engine)
    if fn is None:
        raise SearchError("未知引擎：%s" % engine)
    fallback = str(fallback or "").strip()
    try:
        got = fn(keyword, count, timeout=timeout, should_cancel=should_cancel)
    except SearchError:
        if not fallback or fallback == keyword:
            raise
        got = []
    if len(got) < max(2, int(count or 1)) and fallback and fallback != keyword:
        if _cancel(should_cancel):
            return got
        try:
            more = fn(fallback, count, timeout=timeout, should_cancel=should_cancel)
        except SearchError:
            return got
        have = {str(x.get("url") or "").split("?")[0] for x in got}
        for it in more:
            key = str(it.get("url") or "").split("?")[0]
            if key and key in have:
                continue
            it["fallback"] = 1        # 标记：这条是退化词搜来的
            got.append(it)
            if len(got) >= count:
                break
    return got[:max(1, int(count or 1))]
