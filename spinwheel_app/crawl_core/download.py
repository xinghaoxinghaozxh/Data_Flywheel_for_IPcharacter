# -*- coding: utf-8 -*-
"""下载图片并统一转成 JPG。

和老工具的区别：不再「先落盘原文件、再转换、再删原文件」——
那套流程在 Windows 上要跟杀毒软件抢文件句柄，还容易留下半成品。
现在改成：边下边算，内存里转好 JPG 再一次性落盘，
要么得到一个能打开的 jpg，要么什么都不留。
"""
import io
import os
import re
import time

import requests

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36")

# 图床防盗链很常见：不带上来源页的 Referer 会直接 403
REFERER = {"baidu": "https://image.baidu.com/",
           "bing": "https://www.bing.com/"}

MAX_BYTES = 15 * 1024 * 1024      # 单张上限，超过大概率是原图/伪装文件
MIN_BYTES = 2000                  # 小于 2KB 基本是占位图或错误图标
TOTAL_TIMEOUT = 120               # 单张总耗时上限（秒），防慢速图床拖死整批

try:
    from PIL import Image
except Exception:                 # pragma: no cover
    Image = None


class FetchError(RuntimeError):
    """这一张图拿不到（HTTP 错、非图片、太小、超时、解码失败）。"""


def safe_folder_name(name):
    """角色名 -> 能当文件夹名的字符串。"""
    s = re.sub(r'[<>:"/\\|?*\r\n\t]', "_", str(name or "").strip())
    s = s.strip(" .")
    return (s or "unknown")[:80]


def to_jpg_bytes(raw):
    """把任意图片字节转成 JPG 字节；本来就是 JPG 就原样返回。"""
    if Image is None:
        raise FetchError("缺少 Pillow，无法转换图片")
    try:
        im = Image.open(io.BytesIO(raw))
        fmt = (im.format or "").upper()
        if getattr(im, "is_animated", False):
            im.seek(0)
        if fmt == "JPEG" and im.mode in ("RGB", "L"):
            return raw
        if im.mode in ("RGBA", "LA", "P"):
            im = im.convert("RGBA")
            bg = Image.new("RGB", im.size, (255, 255, 255))
            bg.paste(im, mask=im.split()[-1])
            im = bg
        elif im.mode != "RGB":
            im = im.convert("RGB")
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=95)
        return buf.getvalue()
    except FetchError:
        raise
    except Exception as e:
        raise FetchError("图片解码失败：%s" % str(e)[:60])


def fetch_jpg(url, source="baidu", timeout=30, should_cancel=None):
    """下载一张图，返回可以直接写盘的 JPG 字节。失败抛 FetchError。"""
    url = str(url or "").strip()
    if not url.startswith("http"):
        raise FetchError("链接不是 http")
    headers = {"User-Agent": UA,
               "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
               "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
               "Referer": REFERER.get(source, "https://www.baidu.com/")}
    start = time.time()
    try:
        resp = requests.get(url, headers=headers, timeout=(10, timeout),
                            stream=True, allow_redirects=True)
    except requests.exceptions.Timeout:
        raise FetchError("连接超时")
    except requests.exceptions.SSLError:
        raise FetchError("SSL 错误")
    except requests.exceptions.RequestException as e:
        raise FetchError(str(e)[:80])

    try:
        if resp.status_code != 200:
            raise FetchError("HTTP %d" % resp.status_code)
        ctype = (resp.headers.get("Content-Type") or "").lower()
        if "image" not in ctype and "octet-stream" not in ctype:
            raise FetchError("不是图片：%s" % (ctype or "未知类型")[:40])
        try:
            declared = int(resp.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            declared = 0
        if 0 < declared < MIN_BYTES:
            raise FetchError("图片太小")

        buf = bytearray()
        for chunk in resp.iter_content(8192):
            if not chunk:
                continue
            if time.time() - start > TOTAL_TIMEOUT:
                raise FetchError("下载超时(>%d秒)" % TOTAL_TIMEOUT)
            buf.extend(chunk)
            if len(buf) > MAX_BYTES:
                raise FetchError("图片超过 %dMB" % (MAX_BYTES // 1048576))
            if should_cancel and should_cancel():
                raise FetchError("已取消")
        if len(buf) < MIN_BYTES:
            raise FetchError("图片太小")
        return to_jpg_bytes(bytes(buf))
    finally:
        try:
            resp.close()
        except Exception:
            pass


def save_jpg_bytes(path, data, attempts=6):
    """原子写入：先写 .tmp 再改名，避免任务中断留下半张图。"""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    last = None
    for i in range(attempts):
        try:
            os.replace(tmp, path)
            return True
        except OSError as e:      # 杀软/索引服务偶尔会短暂占住目标文件
            last = e
            time.sleep(0.25 * (i + 1))
    try:
        os.remove(tmp)
    except OSError:
        pass
    raise FetchError("写盘失败：%s" % str(last)[:60])
