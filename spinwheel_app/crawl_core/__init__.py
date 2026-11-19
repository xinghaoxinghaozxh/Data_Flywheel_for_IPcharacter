# -*- coding: utf-8 -*-
"""图片搜索下载核心（无 UI、无 Flask）。

从老工具 anime-image-downloader 抽出来，只保留百度 / 必应的关键词搜图：
  · 关键词与配额生成  keywords.py
  · 两个引擎的搜索      engines.py
  · 下载 + 转 JPG      download.py

刻意没搬的：360 补量、以图搜图、人脸过滤（用户第一版明确不要）。
"""

from .keywords import (ENGINE_CN, KW_EN, KW_ZH, KW_WEIGHTS, default_keywords,
                       generate_keywords, split_quotas, weighted_split)
from .engines import search, search_baidu, search_bing
from .download import (FetchError, fetch_jpg, safe_folder_name, save_jpg_bytes)

__all__ = [
    "ENGINE_CN", "KW_EN", "KW_ZH", "KW_WEIGHTS",
    "generate_keywords", "default_keywords", "weighted_split", "split_quotas",
    "search", "search_baidu", "search_bing",
    "fetch_jpg", "save_jpg_bytes", "safe_folder_name", "FetchError",
]
