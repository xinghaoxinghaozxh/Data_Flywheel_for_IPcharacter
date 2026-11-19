# -*- coding: utf-8 -*-
"""关键词与配额。

规则跟老工具完全一致：
  · 百度走中文词，前 5 组：官方 角色 / AI生成 / 恶搞 / 单人 / 立绘
  · 必应走角色原名，前 5 组：official art / AI generated / meme / solo / portrait
  · 每个引擎拿目标数的一半，再按 30% / 20% / 20% / 15% / 15% 往下分

配额分配照抄旧版 weighted_split，保证「各组合计 == 目标数」：
整数截断后的余数全补给第一组（精准词），因为它出图质量最高。
"""

ENGINE_CN = {"baidu": "百度", "bing": "必应"}

# 有作品名时插在角色名和修饰词之间，例如「孙悟空 龙珠 官方 角色」
KW_ZH = ("官方 角色", "AI生成", "恶搞", "单人", "立绘")
KW_EN = ("official art", "AI generated", "meme", "solo", "portrait")
KW_WEIGHTS = (0.30, 0.20, 0.20, 0.15, 0.15)


def weighted_split(total, weights=KW_WEIGHTS):
    """按权重切分 total，保证和等于 total。"""
    try:
        total = max(0, int(total))
    except (TypeError, ValueError):
        total = 0
    ws = list(weights) or list(KW_WEIGHTS)
    n = len(ws)
    if total <= n:
        base, rem = total // n, total % n
        return [base + (1 if i < rem else 0) for i in range(n)]
    counts = [int(total * w) for w in ws]
    counts[0] += total - sum(counts)
    return counts


def split_quotas(target, engines=("baidu", "bing")):
    """把一个角色的目标数拆给启用的引擎，再各自按权重拆给关键词。

    返回 {engine: [q1..q5]}；只启用一个引擎时，它拿走全部目标。
    """
    try:
        target = max(0, int(target))
    except (TypeError, ValueError):
        target = 0
    use = [e for e in ("baidu", "bing") if e in engines]
    if not use:
        return {}
    if len(use) == 1:
        return {use[0]: weighted_split(target)}
    half = target // 2
    return {"baidu": weighted_split(half),
            "bing": weighted_split(target - half)}


def generate_keywords(name, work="", native=""):
    """老工具的同名函数，返回 {'zh': [...8], 'en': [...7]}。

    界面默认只用前 5 组；保留完整 8 / 7 组是为了以后加「展开全部词」。
    """
    name = str(name or "").strip()
    work = str(work or "").strip()
    native = str(native or "").strip()
    pre = name + " " + work if work else name
    zh = [pre + " " + s for s in KW_ZH] + [
        pre + " 动漫 插画", pre + " 头像", pre + " 海报"]
    base = native or name
    en = [base + " " + s for s in KW_EN] + [base + " anime illustration"]
    return {"zh": zh, "en": en}


def default_keywords(role, target=20, engines=("baidu", "bing")):
    """给一个角色生成「界面上那 10 行」：{text, eng, quota}。

    role 可以是 dict，也可以是名字字符串。
    """
    if isinstance(role, dict):
        name, work = role.get("name") or "", role.get("work") or ""
        native = role.get("native") or ""
        if role.get("target") not in (None, ""):
            target = role.get("target")
    else:
        name, work, native = str(role or ""), "", ""
    name = str(name).strip()
    work = str(work).strip()
    native = str(native).strip()
    pre = name + " " + work if work else name
    base = native or name

    quotas = split_quotas(target, engines)
    out = []
    for eng, words in (("baidu", [pre + " " + s for s in KW_ZH]),
                       ("bing", [base + " " + s for s in KW_EN])):
        if eng not in quotas:
            continue
        for text, q in zip(words, quotas[eng]):
            out.append({"text": text, "eng": eng, "quota": q})
    return out
