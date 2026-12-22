# -*- coding: utf-8 -*-
"""
版权 IP 数据飞轮

一个程序管两类任务：
  · 角色IP核验——判断图里的角色是不是标签说的那个（正确 / 错例 / 无法判定）
  · 多角色标注——列出图里全部角色，一张图打多个标签

流程：选任务类型 → 上传表格 → 排队执行（逐个跑）→ 人工纠错 → 导出结果
任务、进度、结果都按任务分开存，可随时切回历史任务查看和二次修改；
中途异常中断也不会丢已完成的结���，重开同一任务可以从断点接着跑。

支持表格：.xlsx / .xlsm / .xls / .csv / .txt
启动：python app.py
依赖：flask requests pillow openpyxl xlrd  （xlrd 仅读 .xls 时需要；pywebview 可选）
"""
import base64
import collections
import csv
import hashlib
import importlib.util
import io
import json
import os
import queue
import random
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import uuid
import webbrowser
from collections.abc import MutableMapping
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse, unquote

import requests
from flask import Flask, jsonify, request, send_file

try:
    from PIL import Image
except ImportError:
    Image = None

try:
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill
except ImportError:
    openpyxl = None

try:
    import xlrd
except ImportError:
    xlrd = None

def _upload_dir():
    """浏览器上传的表格临时放这里。

    **不能放在程序目录**——打包成 exe 后程序目录就是 exe 所在文件夹，
    把上传文件和结果往那里塞，用户根本找不到，还会把发行目录弄脏。
    """
    d = os.path.join(tempfile.gettempdir(), "版权IP数据飞轮_uploads")
    os.makedirs(d, exist_ok=True)
    return d


def _default_work_dir(sheet):
    """没指定输出目录时给它挑一个。

    正常情况放在表格旁边；但如果表格是浏览器上传的（在临时目录里），
    就放到「文档\\版权IP数据飞轮」下面，否则用户找不到结果。
    """
    base = os.path.splitext(os.path.basename(sheet))[0] + "_标注输出"
    try:
        if (os.path.abspath(os.path.dirname(sheet)).lower()
                == os.path.abspath(_upload_dir()).lower()):
            doc = os.path.join(os.path.expanduser("~"), "Documents")
            if not os.path.isdir(doc):
                doc = os.path.expanduser("~")
            return os.path.join(doc, "版权IP数据飞轮", base)
    except Exception:
        pass
    return os.path.join(os.path.dirname(sheet), base)


def _app_home():
    """用户可见的程序目录：打包成 exe 后是 exe 所在目录，未打包时是脚本目录。"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


APP_DIR = os.path.dirname(os.path.abspath(__file__))
# PyInstaller 打包后，资源会被解包到临时目录，路径要跟着换
if getattr(sys, "frozen", False):
    APP_DIR = getattr(sys, "_MEIPASS", APP_DIR)
PORT = int(os.environ.get("APP_PORT", "8765"))

app = Flask(__name__, template_folder=os.path.join(APP_DIR, "templates"),
            static_folder=os.path.join(APP_DIR, "static"))
app.config["MAX_CONTENT_LENGTH"] = 200 * 1024 * 1024


# ============================================================
# 复用原脚本的纯函数（解析标签 / 判定 / prompt / 解析返回）
# ============================================================

def _find_engine():
    for p in (os.path.join(APP_DIR, "train_gpt_class_ip_verify.py"),
              os.path.join(os.path.dirname(APP_DIR), "train_gpt_class_ip_verify.py")):
        if os.path.isfile(p):
            return p
    return None


_ENGINE_PATH = _find_engine()
engine = None
if _ENGINE_PATH:
    _spec = importlib.util.spec_from_file_location("engine", _ENGINE_PATH)
    engine = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(engine)


# ============================================================
# 任务上下文
# ============================================================
# 每个任务有自己的一套 STATE / LAST / REVIEW / RENAMES / CANCEL。
# 下面这几个名字是「按线程指向当前任务」的代理：
#   · 后台任务线程跑某个任务时，指向那个任务
#   · Flask 请求线程按请求带的 task 编号指向对应任务
# 这样原来的三千行代码一行都不用改，多任务之间也不会串数据。

_LOCAL = threading.local()


def _blank_state():
    return {
        "stage": "idle",          # idle/parsing/annotating/exporting/done/error/cancelled
        "message": "等待开始",
        "total": 0,
        "done": 0,
        "ok": 0,
        "err": 0,
        "logs": [],
        "sheet_path": "",
        "work_dir": "",
        "result_path": "",
        "summary": {},
        "elapsed": 0,
        "finalized": False,       # 人工纠错是否已写入表格
        "label_stats": {},
        "labels_done": 0,
        "labels_total": 0,
        "resumed": 0,             # 从上次备份里恢复了多少行
        "backup_path": "",
        "mode": "verify",
    }


def _blank_eval():
    """第四类任务（人工评测）的专属状态，不塞进 STATE，避免轮询把它整个吐出来。"""
    return {
        "pairs": [],          # [{rule, label}]
        "target": 100,        # 每组抽样张数
        "stage": "idle",      # idle / parsing / ready / error / cancelled
        "groups": [],         # [{gi, rule, label, hit, items:[{row,url,anno}], done, remark, result, pool, probe_fail}]
        "probe_done": 0,
        "probe_total": 0,
        "probe_fail": 0,
        "loaded": False,
        "error": "",
    }


def _blank_last():
    return {
        "sheet": None,            # 读进来的表格（含 all_rows，重新导出要用）
        "results": None,          # 逐行的 AI 结果
        "src": "",
        "out_path": "",
        "log_path": "",           # 人工纠错记录文件
        "keep_src_fmt": True,
        "row_url": {},
        "token": "",
        "finalized": False,
        "applied_sig": "",
        "mode": "verify",
    }


class Task:
    """一个标注任务的全部运行期状态。"""

    def __init__(self, tid, mode="verify", root=""):
        self.id = tid
        self.mode = mode
        self.root = root
        self.meta = {}
        self.state = _blank_state()
        self.last = _blank_last()
        self.review = {}
        self.renames = {}
        self.eval = _blank_eval()
        # event 给视频截帧用：ffmpeg 子进程靠它及时停；核验 / 标注仍用 flag
        self.cancel = {"flag": False, "event": threading.Event()}
        self.state["mode"] = mode
        self.last["mode"] = mode

    def bind(self):
        _LOCAL.task = self
        _LOCAL.state = self.state
        _LOCAL.last = self.last
        _LOCAL.review = self.review
        _LOCAL.renames = self.renames
        _LOCAL.cancel = self.cancel
        _LOCAL.eval = self.eval


class _Ctx(MutableMapping):
    """字典代理：读写当前线程绑定的那个任务的字典。"""

    __slots__ = ("_k",)

    def __init__(self, k):
        self._k = k

    def _d(self):
        if hasattr(_LOCAL, self._k):
            return getattr(_LOCAL, self._k)
        # 这一层是给「任务内部又开的工作线程」用的：threading.local 不继承，
        # 它们第一次访问时没有绑定，就回退到当前正在跑的那个任务，
        # 否则进度、日志会被写到空任务上（曾经真踩过）。
        t = TASKS.get(ACTIVE_ID) if ACTIVE_ID else None
        if t is None:
            t = IDLE
        t.bind()
        return getattr(_LOCAL, self._k)

    def __getitem__(self, k):
        return self._d()[k]

    def __setitem__(self, k, v):
        self._d()[k] = v

    def __delitem__(self, k):
        del self._d()[k]

    def __iter__(self):
        return iter(self._d())

    def __len__(self):
        return len(self._d())

    def __repr__(self):
        return repr(self._d())


STATE = _Ctx("state")
LAST = _Ctx("last")
REVIEW = _Ctx("review")
RENAMES = _Ctx("renames")
CANCEL = _Ctx("cancel")
EVAL = _Ctx("eval")

LOCK = threading.Lock()

# 只跟「整个程序」有关的状态，不随任务变
UISTATE = {"last_seen": 0, "bye_at": 0}

IDLE = Task("_idle")
IDLE.bind()
CONFIG = {
    "api_url": "https://o.api.jisuancloud.cn/v1/chat/completions",
    "api_key": "",
    "model": "gpt-4.1",
    "threads": 4,
    # 模型请求超时（秒）。gpt-4.1 视觉平均 4.5 秒返回，60 秒已经很宽松；
    # 原来 120 秒会让卡住的请求白占线程太久。
    "timeout": 60,
    # 图片长边上限：模型侧本来也只用到 2048，超过的部分会被丢弃。
    # 传原图只会白白吃内存和上传时间，所以默认先缩到 2048。填 0 = 不缩放。
    "max_edge": 2048,
    # 是否把下载的图片留到磁盘上（默认 False：只在内存里过一遍）
    "keep_images": False,
    # 是否复用历史结果（重跑时按「URL + 标签」跳过，省下 API 调用）
    "use_cache": True,
    # 任务和结果的默认根目录：每个任务在下面一个文件夹
    "out_root": os.path.join(os.path.expanduser("~"), "Documents", "版权IP数据飞轮"),
    # 视频截帧任务：默认截帧间隔（秒 / 帧）、可选的 cookies.txt 路径
    "frame_interval": 10,
    "frame_cookies": "",
    # 图片搜索下载：哪几个引擎参与。默认都开，必应实测国内可用
    "crawl_engines": {"baidu": True, "bing": True},
}

# ---------- 配置持久化 ----------
# 界面上改的配置（线程数、图片长边、模型名…）存到磁盘，下次打开还是这个值。
# API Key 故意不落盘：明文躺在硬盘上不合适，每次启动自己填。
CFG_DIR = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"),
                       "版权IP数据飞轮")
CFG_FILE = os.path.join(CFG_DIR, "config.json")
PERSIST_KEYS = ("threads", "max_edge", "model", "api_url", "keep_images",
                "use_cache", "out_root", "frame_interval", "frame_cookies",
                "crawl_engines")


def load_saved_config():
    """启动时读回上次存的配置。文件不存在或损坏就用默认值，不报错。"""
    try:
        with open(CFG_FILE, "r", encoding="utf-8") as f:
            d = json.load(f)
    except Exception:
        return
    if not isinstance(d, dict):
        return
    for k in PERSIST_KEYS:
        v = d.get(k)
        if v is None:
            continue
        try:
            if k == "threads":
                CONFIG[k] = max(1, min(32, int(v)))
            elif k == "max_edge":
                CONFIG[k] = max(0, int(v))
            elif k == "frame_interval":
                CONFIG[k] = max(1, min(3600, int(v)))
            elif k in ("keep_images", "use_cache"):
                CONFIG[k] = bool(v)
            elif k == "crawl_engines":
                if isinstance(v, dict):
                    CONFIG[k] = {"baidu": bool(v.get("baidu", True)),
                                 "bing": bool(v.get("bing", True))}
            else:
                CONFIG[k] = str(v)
        except (TypeError, ValueError):
            continue


def save_config():
    """把当前配置写盘。写失败只打印，绝不打断正在跑的任务。"""
    try:
        os.makedirs(CFG_DIR, exist_ok=True)
        with open(CFG_FILE, "w", encoding="utf-8") as f:
            json.dump({k: CONFIG.get(k) for k in PERSIST_KEYS}, f,
                      ensure_ascii=False, indent=2)
    except Exception as e:
        print("配置保存失败：%s" % str(e)[:100])


load_saved_config()
LOG_MAX = 400

CACHE_NAME = "识别缓存.jsonl"

# 行级结果备份：每标完一行就追加一条。异常中断也不丢，重跑同一张表还能直接续上。
BACKUP_NAME = "结果备份.jsonl"

# 活结果表：内存里留着输出工作簿，后台按这个节奏落盘（秒）。
# 实际间隔会自适应——上一次写了多久，下次就按它的几倍来，大表不会越写越慢。
LIVE_SAVE_MIN = 8
LIVE_SAVE_MAX = 60

# LAST / REVIEW / RENAMES 已在上面按任务上下文定义：
#   LAST   —— 结果表格与逐行结果
#   REVIEW —— 行号 → {"del": [...], "add": [...]}
#   RENAMES—— (初始标签, AI标的原名) -> 新名字，作用域是该初始标签下的所有图


def _clear_image_caches():
    """清空复核用的图片缓存。每次核验开始时都要清。

    注意：这些缓存**必须按图片 URL 存，不能按行号存**——
    换了表格之后"第 3 行"往往指向完全不同的图片，
    按行号存就会把上一次的图当成这一次的图，缩略图和大图还会各对一半。
    """
    with THUMB_LOCK:
        THUMB_CACHE.clear()
    with PREVIEW_LOCK:
        PREVIEW_CACHE.clear()


def log(msg, level="info"):
    line = "[{}] {}".format(time.strftime("%H:%M:%S"), msg)
    with LOCK:
        STATE["logs"].append({"t": line, "lv": level})
        if len(STATE["logs"]) > LOG_MAX:
            STATE["logs"] = STATE["logs"][-LOG_MAX:]


def set_state(**kw):
    with LOCK:
        STATE.update(kw)


def bump(key, n=1):
    with LOCK:
        STATE[key] = STATE.get(key, 0) + n


def cancelled():
    return CANCEL["flag"]


# ============================================================
# 表格读写（支持 xlsx / xlsm / xls / csv / txt）
# ============================================================

EXCEL_EXTS = (".xlsx", ".xlsm")
CSV_EXTS = (".csv", ".txt")
ALL_EXTS = EXCEL_EXTS + (".xls",) + CSV_EXTS

# 读 CSV 时依次尝试的编码。中文环境里 Excel 导出的 CSV 常见 GBK / GB18030。
CSV_ENCODINGS = ("utf-8-sig", "utf-8", "gb18030", "gbk", "big5", "latin-1")

RESULT_COLS = ["角色匹配", "IP归属匹配", "结论", "置信度", "判定理由", "备注"]

# 点了「纠错完成」之后再在原表后面追加这两列
FINAL_COLS = ["最终结果", "人工纠错"]

# 人工判定允许的取值（和 AI 的三态一致）
VERDICTS = ("正确", "错例", "无法判定")

# ============================================================
# 多角色打标模式（第二个模式）
#   一批图里往往有多个角色，让模型把图中全部角色列举出来，一张图打多个标签。
#   初始标签只提供 IP 先验（和命名参照），不判对错；新角色一律继承初始 IP。
# ============================================================

MODES = ("verify", "multi", "frame", "acc", "crawl")

# 多角色模式的输出列（点过「纠错完成」后再追加「最终结果列」）
MULTI_COLS = ["识别角色", "角色详情", "备注"]
MULTI_FINAL_COLS = ["最终结果列"]

# 收录门槛（prompt 里也写了，这里代码侧再兜底一次）
ROLE_CONF_MIN = 60        # 置信度低于这个值的角色直接丢掉
ROLE_MAX = 10             # 单张图最多保留几个角色

PROMPT_MULTI = """你是专业的动漫、动画、影视、游戏角色识别审核员。
你的任务是：列举图片中出现的全部可辨认角色，并给出每个角色的结构化判定信息。
图片中的角色在画风、配色等视觉元素上可能高度近似，容易混淆；差异集中在细节特征（发型细节、配饰、服装款式、专属标记），你需要更多地关注图片中角色的美术细节。

## 背景信息（仅作参考先验，不得据此编造）
初始标签IP：{ip}
说明：该IP可以是单部作品、系列或阵营（如"复仇者联盟""X战警"），其世界观下的成员角色均视为属于该IP。这批图片大多来自该IP，图中多数角色属于该IP，但也可能混入其他IP的角色——请只以画面视觉内容为准如实列举，不得因为该先验而强行收录或排除任何角色。
{roster}
## 收录规则【强制，必须遵守】
1. 只收录识别到【至少2项专属标志性特征】的角色：发型样式/发色细节、独有的配饰、服装固定设计、特殊符号标记、专属五官特征。仅配色相近、脸型相似、画风接近，但缺少专属特征的，一律不收录。
2. 不收录：真实路人、群众、服装统一且无个体差异的群体（如士兵群、观众席）、剪影、无专属特征的背影或局部、非角色物体、普通动物。
3. 同人、二创、周边、手办图中的角色，只要能确定角色身份，照样收录，不因属于二创而排除。
4. 每个角色必须给出置信度（0~100整数）。你自评置信度低于60的角色，不要输出。
5. 单张图最多收录10个角色；超过时优先保留主体角色和高置信度角色。

## 角色命名规则【强制】
1. 角色名使用中文官方常用名，与中文标注体系保持一致，只写角色名，不要带IP前缀，不要写版权方。
2. 若同一角色有多个版本且画面可以区分（如真人版/动画版），名称中体现版本，例："真人古一"。
3. 名称按画面角色原样输出，可含字母、连字符、间隔号，例："C-3PO""卢克·天行者"。
4. 角色名可能包含IP名（例："冰雪奇缘安娜"），属正常；IP名与角色名也可能同名（例："死侍"），以角色识别为准，不要因此困惑。

## 每个角色需输出的字段
- 角色名：按上面命名规则输出。
- 主次位置：「主体」（画面中心、占比最大）或「次要」（可辨认但非主体）。
- 置信度：0~100整数，表示对该角色身份判定的确信程度。
- 识别依据：列出实际核对到的标志性细节，说明为什么是这个角色；禁止笼统描述画风。
- 属于初始IP：该角色是否属于上面给出的初始标签IP，取值「是」/「否」/「无法判定」。系列/阵营IP下的成员角色算「是」。

## 特殊场景规则
1. 图片模糊、遮挡严重、五官崩坏：能看清的角色正常收录，并在识别依据中注明；关键特征被遮挡导致无法确认身份的，不收录。
2. AI崩坏图：五官错乱、核心特征随机丢失、无法对应到任何已知角色的，不收录。
3. 图片中没有任何人物或角色（纯背景、物品、风景）：输出空数组。
4. 同一角色的多个形态（如换装、幼年形态）算同一个角色，只收录一次，以画面主形态为准。

## 输出格式要求【强制】
**只输出严格JSON，禁止多余文字、Markdown代码块标记、前言后语。**
输出一个JSON数组；图中无可收录角色时输出空数组 []。
每个数组元素是一个角色对象，结构如下：
[
  {
    "角色名": "钢铁侠",
    "主次位置": "主体",
    "置信度": 93,
    "识别依据": "红金配色战甲、胸口方舟反应堆、战盔面部造型，三项专属特征匹配",
    "属于初始IP": "是"
  }
]

## 示例1：同IP多角色（初始IP=龙珠）
图中：孙悟空（主体）、贝吉塔（次要）
[
  {"角色名": "孙悟空", "主次位置": "主体", "置信度": 94, "识别依据": "刺猬头黑发、橘色武道服、尾巴，三项专属特征匹配", "属于初始IP": "是"},
  {"角色名": "贝吉塔", "主次位置": "次要", "置信度": 89, "识别依据": "火焰状发型、蓝白战斗服、紫色手套", "属于初始IP": "是"}
]

## 示例2：系列/阵营IP（初始IP=复仇者联盟）
图中：钢铁侠（主体）、雷神（次要）
[
  {"角色名": "钢铁侠", "主次位置": "主体", "置信度": 93, "识别依据": "红金战甲、胸口反应堆、战盔造型", "属于初始IP": "是"},
  {"角色名": "雷神", "主次位置": "次要", "置信度": 86, "识别依据": "雷神之锤、红披风、金色长发与头箍", "属于初始IP": "是"}
]

## 示例3：混入其他IP角色（初始IP=龙珠）
图中：孙悟空（主体）、蝙蝠侠（次要）
[
  {"角色名": "孙悟空", "主次位置": "主体", "置信度": 94, "识别依据": "刺猬头黑发、橘色武道服、尾巴", "属于初始IP": "是"},
  {"角色名": "蝙蝠侠", "主次位置": "次要", "置信度": 82, "识别依据": "黑色披风、蝙蝠耳头盔、胸口蝙蝠标志", "属于初始IP": "否"}
]

## 示例4：无可收录角色（初始IP=塞尔达传说）
图中：普通草原风景，无角色
[]

## 禁止行为
1. 禁止仅凭画风、配色、脸型相似就收录角色；相似不等于同一个角色。
2. 禁止编造图片中不存在的角色或特征。
3. 禁止因初始IP先验而强行收录属于该IP的角色，或排除不属于该IP的角色；一切以画面为准。
4. 禁止把同一个角色重复收录。
5. 禁止因为"已知角色名"名单中存在某角色就收录它；该名单只用于统一命名。
6. 禁止输出JSON数组以外的任何内容。
"""


def build_multi_prompt(ip, roster):
    """拼多角色模式的 prompt。

    roster = 该 IP 在本批数据里的已知角色名（命名参照）。
    注意：只传 IP、不传初始角色名——传了模型会倾向于把那个角色硬列进结果（锚定效应）。
    """
    p = PROMPT_MULTI.replace("{ip}", ip or "（未知）")
    block = ""
    if roster:
        block = ("该IP在你们标注体系中的已知角色名（仅供命名参照；图中没有的角色，"
                 "即使出现在名单中也禁止收录）：\n" + roster)
    return p.replace("{roster}", block)


def parse_rule_label(raw):
    """四级标签「类目：版权方：IP：角色」按位切分。

    真实数据 100% 是四级，但别处拿来的表可能不是——段数不符时降级取后两级，
    并让调用方知道这条不是标准四级（exact4=False）。
    """
    parts = [p.strip() for p in re.split(r"[:：]", str(raw or "")) if p.strip()]
    if len(parts) >= 4:
        return {"category": parts[0], "copyright": parts[1], "ip": parts[-2],
                "character": parts[-1], "exact4": True}
    if len(parts) == 3:
        return {"category": parts[0], "copyright": "", "ip": parts[-2],
                "character": parts[-1], "exact4": False}
    if len(parts) == 2:
        return {"category": "", "copyright": "", "ip": parts[0],
                "character": parts[1], "exact4": False}
    if len(parts) == 1:
        return {"category": "", "copyright": "", "ip": "",
                "character": parts[0], "exact4": False}
    return {"category": "", "copyright": "", "ip": "", "character": "", "exact4": False}


def parse_roles(content):
    """把模型返回解析成角色数组。容错顺序和 parse_review_result 一致：
    整体 json → 截取 [ ] → 截取 { }。返回 (roles, 备注)。"""
    if not content:
        return [], "模型返回为空"
    text = content.strip()
    text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    text = text.strip()

    cands = [text]
    if "[" in text and "]" in text:
        cands.append(text[text.find("["): text.rfind("]") + 1])
    if "{" in text and "}" in text:
        cands.append(text[text.find("{"): text.rfind("}") + 1])

    for c in cands:
        if not c:
            continue
        try:
            parsed = json.loads(c)
        except Exception:
            continue
        roles = _coerce_roles(parsed)
        if roles is not None:
            note = "" if isinstance(parsed, list) else "返回不是数组，已按对象解析"
            return roles, note
    return [], "JSON 解析失败"


def _coerce_roles(parsed):
    """把各种形状的返回归一成角色 dict 列表；认不出返回 None。"""
    if isinstance(parsed, dict):
        for k in ("roles", "角色列表", "角色", "characters", "list"):
            if isinstance(parsed.get(k), list):
                parsed = parsed[k]
                break
        else:
            parsed = [parsed]
    if not isinstance(parsed, list):
        return None
    out = []
    for x in parsed:
        if isinstance(x, str):
            x = x.strip()
            if x:
                out.append({"name": x, "pos": "次要", "conf": "",
                            "basis": "", "in_ip": "无法判定"})
            continue
        if not isinstance(x, dict):
            continue
        name = str(x.get("角色名") or x.get("name") or x.get("角色") or "").strip()
        if not name:
            continue
        out.append({
            "name": name,
            "pos": str(x.get("主次位置") or x.get("pos") or "次要").strip() or "次要",
            "conf": x.get("置信度", x.get("conf", "")),
            "basis": str(x.get("识别依据") or x.get("basis") or "").strip()[:200],
            "in_ip": str(x.get("属于初始IP") or x.get("in_ip") or "无法判定").strip()
                     or "无法判定",
        })
    return out


def filter_roles(roles):
    """代码侧兜底过滤：去重、置信度门槛、数量上限。"""
    seen, out = set(), []
    for r in roles:
        nm = (r.get("name") or "").strip()
        if not nm or nm in seen:
            continue
        try:
            conf = int(r.get("conf"))
        except (TypeError, ValueError):
            conf = None          # 模型没给置信度的不拦
        if conf is not None and conf < ROLE_CONF_MIN:
            continue
        seen.add(nm)
        out.append(r)
        if len(out) >= ROLE_MAX:
            break
    return out


def role_name(r):
    """角色名 + 跨 IP 星号标记"""
    return (r.get("name") or "") + ("*" if r.get("in_ip") == "否" else "")


def roles_text(roles):
    """「识别角色」列：顿号分隔，跨 IP 的带星号"""
    return "、".join(role_name(r) for r in (roles or []) if r.get("name"))


def roles_detail(roles):
    """「角色详情」列：一个角色一行"""
    lines = []
    for r in roles or []:
        if not r.get("name"):
            continue
        s = "{}｜{}｜置信度 {}".format(r["name"], r.get("pos") or "次要",
                                        r.get("conf", ""))
        if r.get("basis"):
            s += "｜" + r["basis"]
        if r.get("in_ip") == "否":
            s += "｜疑似不属于初始IP"
        lines.append(s)
    return "\n".join(lines)


def cols_for(mode):
    return MULTI_COLS if mode == "multi" else RESULT_COLS


def final_cols_for(mode):
    return MULTI_FINAL_COLS if mode == "multi" else FINAL_COLS


def row_values(res, include_final=False):
    """一行结果 → 要写进表格的单元格列表（按模式分发）"""
    if res.get("mode") == "multi":
        vals = [roles_text(res.get("roles")), roles_detail(res.get("roles")),
                res.get("note", "")]
        if include_final:
            vals += [res.get("final_roles", "")]
        return vals
    vals = [res.get("cm", ""), res.get("im", ""), res.get("verdict", ""),
            res.get("conf", ""), res.get("reason", ""), res.get("note", "")]
    if include_final:
        vals += [res.get("final", ""), res.get("human_fix", "")]
    return vals

# 人工纠错记录（追加写，关掉程序也不怕丢）
REVIEW_LOG_NAME = "人工纠错.jsonl"
# 缩略图缓存：只放内存，不落盘
THUMB_MAX = 300
THUMB_CACHE = collections.OrderedDict()
THUMB_LOCK = threading.Lock()
THUMB_SEMA = threading.Semaphore(6)

# 放大预览（鼠标悬停时看的那张）：同样只放内存
PREVIEW_MAX = 60                 # 太多了占内存，60 张 × 约 200KB ≈ 12MB
PREVIEW_EDGE = 1400              # 预览图长边；再大屏幕上也看不出差别，白费流量
PREVIEW_CACHE = collections.OrderedDict()
PREVIEW_LOCK = threading.Lock()
PREVIEW_SEMA = threading.Semaphore(4)


def detect_columns(header):
    """在表头里找 URL 列和标签列的索引（找不到就用前两列）"""
    url_i, label_i = None, None
    for i, h in enumerate(header):
        t = str(h or "").strip().lower()
        if url_i is None and ("url" in t or "链接" in t or "地址" in t):
            url_i = i
        if label_i is None and ("标签" in t or "label" in t or "标注" in t or "名称" in t):
            label_i = i
    if url_i is None:
        url_i = 0
    if label_i is None:
        label_i = 1 if len(header) > 1 else 0
    return url_i, label_i


def _cell_str(v):
    """单元格值转字符串。Excel 里的数字会被读成 float，整数要还原成 int 形态。"""
    if v is None:
        return ""
    if isinstance(v, float):
        if v.is_integer():
            return str(int(v))
        return ("%g" % v)
    return str(v).strip()


def _decode_text(raw):
    for enc in CSV_ENCODINGS:
        try:
            return raw.decode(enc), enc
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", errors="replace"), "utf-8(replace)"


def _sniff_delim(sample):
    """猜 CSV 的分隔符（逗号 / Tab / 分号 / 竖线）"""
    try:
        return csv.Sniffer().sniff(sample, delimiters=",\t;|").delimiter
    except Exception:
        lines = [l for l in sample.splitlines() if l.strip()]
        if not lines:
            return ","
        first = lines[0]
        best, cnt = ",", first.count(",")
        for d in ("\t", ";", "|"):
            n = first.count(d)
            if n > cnt:
                best, cnt = d, n
        return best


def _trim_trailing_empty(rows):
    while rows and all((c is None or str(c).strip() == "") for c in rows[-1]):
        rows.pop()
    return rows


def read_csv_sheet(path):
    with open(path, "rb") as f:
        raw = f.read()
    text, enc = _decode_text(raw)
    if text.startswith("\ufeff"):
        text = text[1:]
    delim = _sniff_delim(text[:8192])
    all_rows = list(csv.reader(io.StringIO(text), delimiter=delim))
    return all_rows, "%s / 分隔符 %r" % (enc, delim)


def read_excel_sheet(path):
    """xlsx / xlsm 用 openpyxl；.xls 用 xlrd"""
    if path.lower().endswith(".xls"):
        if xlrd is None:
            raise RuntimeError("读取 .xls 需要 xlrd：pip install xlrd")
        book = xlrd.open_workbook(path)
        sh = book.sheet_by_index(0)
        rows = [[sh.cell_value(r, c) for c in range(sh.ncols)] for r in range(sh.nrows)]
        return rows, "xlrd（旧版 Excel）"

    if openpyxl is None:
        raise RuntimeError("读取 Excel 需要 openpyxl：pip install openpyxl")
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    ws = wb.active
    rows = [list(r) for r in ws.iter_rows(values_only=True)]
    wb.close()
    return rows, "openpyxl"


def read_sheet(path):
    """统一读取，返回 dict。all_rows 保留原始单元格值（写回时要用）。"""
    ext = os.path.splitext(path)[1].lower()
    if ext in CSV_EXTS:
        all_rows, how = read_csv_sheet(path)
        fmt = "csv"
    elif ext in EXCEL_EXTS or ext == ".xls":
        all_rows, how = read_excel_sheet(path)
        fmt = "excel"
    else:
        raise ValueError("不支持的文件类型：{}（仅支持 {}）".format(
            ext, " / ".join(ALL_EXTS)))

    all_rows = _trim_trailing_empty(all_rows)
    if not all_rows:
        raise ValueError("表格是空的")

    # 统一列数：以最宽的一行为准；某一行异常宽（脏数据）时回退到表头宽度
    header = [_cell_str(c) for c in all_rows[0]]
    width = max(len(r) for r in all_rows)
    if width > len(header) + 5:
        width = len(header)
    width = max(width, len(header))

    header = (header + [""] * width)[:width]
    for r in all_rows:
        while len(r) < width:
            r.append(None)

    url_i, label_i = detect_columns(header)
    rows = []
    for idx, r in enumerate(all_rows[1:], start=2):     # 2 = 表格行号（含表头）
        url = _cell_str(r[url_i])
        label = _cell_str(r[label_i])
        if not url and not label:
            continue
        rows.append({"row": idx, "url": url, "label": label})

    return {"header": header, "rows": rows, "all_rows": all_rows,
            "url_i": url_i, "label_i": label_i, "fmt": fmt, "reader": how}


def write_excel_result(src_path, out_path, sheet, results, keep_src_fmt,
                       include_final=False, mode="verify"):
    """Excel 输出。xlsx/xlsm 直接在原工作簿上追加，保留原有格式；xls / csv 另建新表。

    include_final=True 时再追加最终两列（点了纠错完成之后）。
    """
    if openpyxl is None:
        raise RuntimeError("导出 Excel 需要 openpyxl：pip install openpyxl")

    header = sheet["header"]
    all_rows = sheet["all_rows"]
    names = cols_for(mode) + (final_cols_for(mode) if include_final else [])
    start = len(header) + 1

    if keep_src_fmt:
        wb = openpyxl.load_workbook(src_path)
        ws = wb.active
    else:
        wb = openpyxl.Workbook()
        ws = wb.active
        for r, row in enumerate(all_rows, start=1):
            for c, v in enumerate(row[:len(header)], start=1):
                ws.cell(row=r, column=c, value=v)

    fill = PatternFill("solid", fgColor="DDEBF7")
    for k, name in enumerate(names):
        c = ws.cell(row=1, column=start + k, value=name)
        c.font = Font(bold=True)
        c.fill = fill
        c.alignment = Alignment(horizontal="center", vertical="center")

    verdict_fill = {
        "正确": PatternFill("solid", fgColor="E2EFDA"),
        "错例": PatternFill("solid", fgColor="FCE4E4"),
        "无法判定": PatternFill("solid", fgColor="FFF2CC"),
    }

    for r in sheet["rows"]:
        res = results.get(r["row"])
        if not res:
            continue
        for k, v in enumerate(row_values(res, include_final)):
            ws.cell(row=r["row"], column=start + k, value=v)
        if mode != "multi":
            f = verdict_fill.get(res.get("verdict"))
            if f:
                ws.cell(row=r["row"], column=start + 3).fill = f
            # 人工纠错改过的行，最终结果也给个底色，方便一眼看出
            if include_final:
                f2 = verdict_fill.get(res.get("final"))
                if f2:
                    ws.cell(row=r["row"], column=start + 6).fill = f2

    if mode == "multi":
        widths = [42, 80, 30] + ([42, 10] if include_final else [])
    else:
        widths = [10, 12, 10, 9, 60, 26] + ([10, 10] if include_final else [])
    for k, w in enumerate(widths):
        ws.column_dimensions[openpyxl.utils.get_column_letter(start + k)].width = w

    wb.save(out_path)
    wb.close()


def write_csv_result(out_path, sheet, results, include_final=False, mode="verify"):
    """CSV 输出：原样重写全部列，再追加结果列。用 utf-8-sig，Excel 打开不乱码。"""
    header = sheet["header"]
    width = len(header)
    names = cols_for(mode) + (final_cols_for(mode) if include_final else [])
    res_of = {r["row"]: results.get(r["row"]) for r in sheet["rows"]}

    with open(out_path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(header + names)
        for idx, raw in enumerate(sheet["all_rows"][1:], start=2):
            row = [_cell_str(raw[i]) if i < len(raw) else "" for i in range(width)]
            res = res_of.get(idx)
            if res:
                row += row_values(res, include_final)
            else:
                row += [""] * len(names)
            w.writerow(row)


# ============================================================
# 活结果表 + 行级备份（边跑边存，中断不丢）
# ============================================================

class LiveWriter:
    """边跑边把结果写进结果表格。

    以前是全部标完才导出一次，中途一崩就一张结果都没有。现在改成：
      - 一开始就把输出工作簿（或 CSV 数据）建好放在内存里
      - 谁标完一行，就把这一行标成"待写入"
      - 后台线程每隔几秒落一次盘；**某个标签全部标完时立刻落一次**
      - 落盘间隔自适应：上一次写了多久，下次按它的几倍来，大表不会越写越慢

    另外还有一份行级备份 jsonl（见 _append_backup），那个才是防"进程被杀"的底线。
    """

    def __init__(self, sheet, results, out_path, src_path, keep_src_fmt, mode="verify"):
        self.sheet = sheet
        self.results = results
        self.out_path = out_path
        self.fmt = sheet["fmt"]
        self.mode = mode
        self.error = ""
        self.saves = 0
        self.last_save = 0.0

        self._lock = threading.Lock()
        self._dirty = set()          # 自上次落盘后有变化的行号
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._interval = LIVE_SAVE_MIN
        self._thread = None

        self._start = len(sheet["header"]) + 1
        self._names = cols_for(mode)
        self._widths = ([42, 80, 30] if mode == "multi" else [10, 12, 10, 9, 60, 26])
        self._wb = None
        self._ws = None
        self._csv_rows = None
        self._build(src_path, keep_src_fmt)

    # ---------- 初始化输出容器 ----------
    def _build(self, src_path, keep_src_fmt):
        header = self.sheet["header"]
        if self.fmt == "csv":
            self._csv_rows = list(self.sheet["all_rows"])
            return
        if openpyxl is None:
            self.error = "缺少 openpyxl，没法边跑边写"
            return
        try:
            if keep_src_fmt:
                self._wb = openpyxl.load_workbook(src_path)
                self._ws = self._wb.active
            else:
                self._wb = openpyxl.Workbook()
                self._ws = self._wb.active
                for r, row in enumerate(self.sheet["all_rows"], start=1):
                    for c, v in enumerate(row[:len(header)], start=1):
                        self._ws.cell(row=r, column=c, value=v)
            fill = PatternFill("solid", fgColor="DDEBF7")
            for k, name in enumerate(self._names):
                c = self._ws.cell(row=1, column=self._start + k, value=name)
                c.font = Font(bold=True)
                c.fill = fill
                c.alignment = Alignment(horizontal="center", vertical="center")
            for k, w_ in enumerate(self._widths):
                self._ws.column_dimensions[
                    openpyxl.utils.get_column_letter(self._start + k)].width = w_
        except Exception as e:
            self.error = "建输出表格失败：" + str(e)[:150]
            self._wb = None
            self._ws = None

    # ---------- 谁标完一行就调它 ----------
    def mark(self, rows):
        with self._lock:
            self._dirty.update(rows)
        self._wake.set()

    def wake(self):
        """让后台线程立刻评估一次（比如某个标签刚标完）"""
        self._wake.set()

    # ---------- 落盘 ----------
    def flush(self):
        """把有变化的行写进文件。返回是否真的写了。"""
        with self._lock:
            if not self._dirty:
                return False
            pending = self._dirty
            self._dirty = set()
        if self.error and self._wb is None and self.fmt != "csv":
            return False
        t0 = time.time()
        try:
            if self.fmt == "csv":
                self._save_csv()
            else:
                self._save_xlsx(pending)
        except Exception as e:
            self.error = "写结果表格失败：" + str(e)[:150]
            log("写结果表格失败：" + str(e)[:150], "err")
            return False
        self.saves += 1
        self.last_save = time.time()
        # 自适应节奏
        self._interval = min(LIVE_SAVE_MAX,
                             max(LIVE_SAVE_MIN, (time.time() - t0) * 3))
        return True

    def _save_xlsx(self, pending):
        verdict_fill = {
            "正确": PatternFill("solid", fgColor="E2EFDA"),
            "错例": PatternFill("solid", fgColor="FCE4E4"),
            "无法判定": PatternFill("solid", fgColor="FFF2CC"),
        }
        for row_no in sorted(pending):
            res = self.results.get(row_no)
            if not res:
                continue
            for k, v in enumerate(row_values(res)):
                self._ws.cell(row=row_no, column=self._start + k, value=v)
            if self.mode != "multi":
                f = verdict_fill.get(res.get("verdict"))
                if f:
                    self._ws.cell(row=row_no, column=self._start + 3).fill = f
        self._wb.save(self.out_path)

    def _save_csv(self):
        res_of = {r["row"]: self.results.get(r["row"]) for r in self.sheet["rows"]}
        width = len(self.sheet["header"])
        with open(self.out_path, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(self.sheet["header"] + self._names)
            for idx, raw in enumerate(self._csv_rows[1:], start=2):
                row = [_cell_str(raw[i]) if i < len(raw) else "" for i in range(width)]
                res = res_of.get(idx)
                if res:
                    row += row_values(res)
                else:
                    row += [""] * len(self._names)
                w.writerow(row)

    # ---------- 后台线程 ----------
    def start(self):
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def _loop(self):
        while not self._stop.is_set():
            self._wake.wait(self._interval)
            self._wake.clear()
            if self._stop.is_set():
                break
            if time.time() - self.last_save < self._interval:
                continue
            self.flush()

    def stop(self):
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=60)
            self._thread = None
        self.flush()          # 收尾一定再落一次


# ---------- 行级备份（追加写，崩了也不丢；重跑同一张表可续上） ----------

def _backup_meta(sheet_path, rows):
    """备份文件头的"指纹"：表没变过才认这份备份。"""
    try:
        st = os.stat(sheet_path)
        sig = "{}|{}|{}".format(os.path.abspath(sheet_path), st.st_mtime, st.st_size)
    except Exception:
        sig = os.path.abspath(sheet_path)
    return {"ver": 1, "sig": sig, "t": time.strftime("%Y-%m-%d %H:%M:%S"),
            "rows": len(rows)}


def _backup_header(sheet_path, rows):
    return json.dumps({"_meta": _backup_meta(sheet_path, rows)}, ensure_ascii=False)


def _load_backup(path, sheet_path, rows, mode="verify"):
    """读上一轮的行级备份。表没变过就整份续上。

    返回 (恢复的行数, {行号: 备份行})。
    """
    if not os.path.isfile(path):
        return 0, {}
    try:
        meta, items = {}, []
        with open(path, "r", encoding="utf-8") as f:
            first = f.readline().strip()
            if first:
                meta = json.loads(first).get("_meta") or {}
            for line in f:
                line = line.strip()
                if not line:
                    continue
                items.append(json.loads(line))
        if meta.get("sig") != _backup_meta(sheet_path, rows)["sig"]:
            return 0, {}
    except Exception:
        return 0, {}

    valid = {r["row"] for r in rows}
    got = {}
    for d in items:
        rw = d.get("row")
        if not (isinstance(rw, int) and rw in valid):
            continue
        if mode == "multi":
            ok = isinstance(d.get("roles"), list)
        else:
            ok = bool(d.get("verdict"))
        if ok:
            got[rw] = d
    return len(got), got


def _append_backup(path, row_no, task, item, note=""):
    """追加一条备份。一次调用把这一行涉及的所有字段都写全。"""
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as f:
            d = {
                "row": row_no, "url": task["url"],
                # 用这一行自己的标签（兄弟行可能各不相同）
                "label": item.get("label") or task["raw_label"],
                "ip": task.get("ip", ""), "character": task.get("character", ""),
                "cm": item.get("cm", ""), "im": item.get("im", ""),
                "verdict": item.get("verdict", ""),
                "conf": item.get("conf", ""), "reason": item.get("reason", ""),
                "note": note or "",
            }
            if isinstance(item.get("roles"), list):
                d["roles"] = item["roles"]
            f.write(json.dumps(d, ensure_ascii=False) + "\n")
    except Exception as e:
        print("结果备份写不进去：%s" % str(e)[:100])


# ============================================================
# 图片获取（默认只在内存中过一遍）
# ============================================================

def guess_referer(url):
    host = urlparse(url).netloc.lower()
    table = [
        (("xhscdn", "xiaohongshu"), "https://www.xiaohongshu.com/"),
        (("dhresource", "dhgate"), "https://www.dhgate.com/"),
        (("kugou", "myqcloud"), "https://www.kugou.com/"),
        (("tripo3d",), "https://www.tripo3d.ai/"),
        (("vidu",), "https://www.vidu.studio/"),
        (("aliyuncs",), "https://www.talkie-ai.com/"),
        (("tapimg",), "https://www.taptap.cn/"),
        (("hdslb", "bilibili"), "https://www.bilibili.com/"),
    ]
    for keys, ref in table:
        if any(k in host for k in keys):
            return ref
    return None


SESSION = requests.Session()
SESSION.headers.update({
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"),
})

MAX_DOWNLOAD_BYTES = 30 * 1024 * 1024      # 单张图 30MB 上限，防异常大文件


def fetch_image_bytes(url, timeout=30):
    """只负责下载，返回 (原始字节, 错误信息)。带防盗链兜底。"""
    ref = guess_referer(url)
    plans = []
    if url.startswith("http://"):
        plans.append(("https://" + url[7:], ref))
    plans.append((url, ref))
    plans.append((url, None))

    last = ""
    for u, r in plans:
        try:
            got = SESSION.get(u, timeout=timeout, headers={"Referer": r} if r else {})
            if got.status_code == 200 and got.content:
                if len(got.content) > MAX_DOWNLOAD_BYTES:
                    return None, "图片过大（{:.1f}MB）".format(len(got.content) / 1048576.0)
                return got.content, ""
            # 403（不给看）和 404（根本没这张图）换协议、换 Referer 都救不回来，
            # 继续试剩下两种方式只是白等，直接判失败。
            if got.status_code in (403, 404):
                return None, "HTTP {}".format(got.status_code)
            last = "HTTP {}".format(got.status_code)
        except Exception as e:
            last = str(e)[:100]
    return None, last or "下载失败"


def to_jpeg(raw, max_edge=2048):
    """把任意格式图片转成 JPEG 字节。动图只取第一帧。纯内存操作。"""
    if Image is None:
        raise RuntimeError("需要 Pillow 才能处理图片：pip install pillow")
    with Image.open(io.BytesIO(raw)) as im:
        if getattr(im, "is_animated", False):
            im.seek(0)
        if im.mode not in ("RGB", "L"):
            im = im.convert("RGB")
        # 长边超过上限时等比缩小。模型侧最大也只用到 2048，缩到这里不损失信息，
        # 但能明显省内存、省上传时间。
        if max_edge and max(im.size) > max_edge:
            im.thumbnail((max_edge, max_edge), Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=92)
    return buf.getvalue()


def fetch_image_jpeg(url, timeout=30, max_edge=2048):
    """下载 + 在内存中转 JPEG。返回 (jpeg_bytes or None, 错误信息)。不写任何文件。"""
    raw, err = fetch_image_bytes(url, timeout=timeout)
    if raw is None:
        return None, err
    try:
        data = to_jpeg(raw, max_edge)
    except Exception as e:
        return None, "不是有效图片({})".format(str(e)[:60])
    finally:
        del raw
    return data, ""


def fetch_image_sized(url, timeout=30, max_edge=2048, quality=92):
    """和上面一样，但顺便把**原图尺寸**带出来。

    复核界面悬停时要显示「原图 1920×1080」这种信息，而预览图是被缩过的，
    所以要在缩放之前把尺寸记下来（Image.open 是懒加载，取 size 不会解码整张图）。
    返回 (jpeg_bytes or None, (宽, 高) or None, 错误信息)
    """
    if Image is None:
        return None, None, "需要 Pillow 才能处理图片"
    raw, err = fetch_image_bytes(url, timeout=timeout)
    if raw is None:
        return None, None, err
    try:
        with Image.open(io.BytesIO(raw)) as im:
            size = im.size
            if getattr(im, "is_animated", False):
                im.seek(0)
            if im.mode not in ("RGB", "L"):
                im = im.convert("RGB")
            if max_edge and max(im.size) > max_edge:
                im.thumbnail((max_edge, max_edge), Image.LANCZOS)
            buf = io.BytesIO()
            im.save(buf, format="JPEG", quality=quality)
        return buf.getvalue(), size, ""
    except Exception as e:
        return None, None, "不是有效图片({})".format(str(e)[:60])
    finally:
        del raw


def call_vision(jpeg_bytes, prompt, url, headers, model, retries=3):
    """把 prompt 和图片 base64 放在同一条 user 消息里发送。

    重试只针对网络层错误（连不上、超时、连接被掐断）。
    接口明确回了错误码（401/429/400…）说明请求本身有问题，重试不会变好，
    直接判失败——这样限流/鉴权问题能立刻在日志里暴露，不用白等三轮。
    """
    b64 = base64.b64encode(jpeg_bytes).decode("utf-8")
    payload = {
        "model": model,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url",
                 "image_url": {"url": "data:image/jpeg;base64," + b64}},
            ],
        }],
        "temperature": 0.1,
    }
    last = "请求失败"
    for attempt in range(max(1, retries)):
        if cancelled():
            raise InterruptedError("用户已取消")
        try:
            r = requests.post(url, headers=headers, json=payload,
                              timeout=CONFIG["timeout"])
        except requests.exceptions.RequestException as e:
            last = str(e)[:200]
            if attempt + 1 < max(1, retries):
                time.sleep(min(8.0, 1.5 * (attempt + 1)))
                continue
            break
        if r.status_code != 200:
            raise RuntimeError("status={} body={}".format(r.status_code, r.text[:200]))
        try:
            choices = (r.json() or {}).get("choices") or []
        except Exception:
            raise RuntimeError("返回不是合法 JSON：%s" % r.text[:150])
        if not choices:
            raise RuntimeError("返回里没有 choices")
        return (choices[0].get("message") or {}).get("content", "").strip()
    raise RuntimeError(last)


# ============================================================
# 结果缓存（断点续跑用，只存判定结果，不存图片）
# ============================================================

def cache_version(mode="verify"):
    """prompt 或模型变了，旧缓存就不该再复用。

    两个模式的 prompt 完全不同，所以版本号里带 mode——缓存自动隔离，
    不会把核验模式的结论端给多角色模式（反之亦然）。
    """
    base = PROMPT_MULTI if mode == "multi" else getattr(engine, "PROMPT_TEMPLATE", "")
    s = base + "|" + str(CONFIG.get("model", "")) + "|" + mode
    return hashlib.sha1(s.encode("utf-8")).hexdigest()[:12]


def label_key(task):
    """归一化后的标签键。
    核验模式：IP+角色（四级标签和两级标签因此共用一次调用）；
    多角色模式：IP+命名参照指纹（一张图只调一次，与角色名无关）。
    """
    if task.get("mode") == "multi":
        return (task.get("ip") or "") + "||" + (task.get("roster_key") or "")
    return (task.get("ip") or "") + "||" + (task.get("character") or "")


def task_key(task):
    """「URL + 归一化标签」：缓存与批内合并都用它。"""
    return task["url"] + "||" + label_key(task)


def load_cache(path, mode="verify"):
    """返回 (cache_dict, 是否可用)。版本不符或文件损坏 → 当作空缓存并清空文件。"""
    cache = {}
    if not os.path.isfile(path):
        return cache, False
    try:
        with open(path, "r", encoding="utf-8") as f:
            first = f.readline().strip()
            if not first:
                return cache, False
            meta = json.loads(first)
            if (meta.get("_meta") or {}).get("ver") != cache_version(mode):
                return cache, False
            for line in f:
                line = line.strip()
                if not line:
                    continue
                d = json.loads(line)
                item = {
                    "cm": d.get("c", ""), "im": d.get("i", ""), "verdict": d.get("v", ""),
                    "conf": d.get("f", ""), "reason": d.get("r", ""), "note": "",
                }
                if mode == "multi":
                    item["roles"] = d.get("roles") or []
                cache[d["k"]] = item
        return cache, True
    except Exception:
        return {}, False


def make_cache_writer(path, mode="verify"):
    """返回一个线程安全的追加写函数（首行写版本标记）。崩了也不会毁掉已写入的行。"""
    state = {"ready": False}
    wlock = threading.Lock()

    def write(key, info):
        with wlock:
            with open(path, "a", encoding="utf-8") as f:
                if not state["ready"]:
                    f.write(json.dumps({"_meta": {"ver": cache_version(mode)}},
                                       ensure_ascii=False) + "\n")
                    state["ready"] = True
                d = {
                    "k": key,
                    "c": info.get("cm", ""), "i": info.get("im", ""),
                    "v": info.get("verdict", ""), "f": info.get("conf", ""),
                    "r": info.get("reason", ""),
                }
                if mode == "multi":
                    d["roles"] = info.get("roles") or []
                f.write(json.dumps(d, ensure_ascii=False) + "\n")

    return write


# ============================================================
# 人工复核（AI 全部核验完之后，用户可以逐张纠错）
# ============================================================

def _multi_edit(row_no):
    """某一行的人工增删（拿不到返回空壳）"""
    ed = REVIEW.get(row_no)
    if not isinstance(ed, dict):
        return {"del": [], "add": []}
    return {"del": list(ed.get("del") or []), "add": list(ed.get("add") or [])}


def _renamed(label, orig):
    """查改名映射：某个初始标签下，AI 标的原名是否被人工改成了别的名字"""
    return RENAMES.get((label or "", orig or ""), orig)


def _effective_roles(row_no, res):
    """这一行「当前应显示/应输出」的角色列表。

    顺序：AI 识别结果 → 按初始标签应用改名 → 去掉被删的 → 追加补录的。
    改名是按初始标签全局生效的，所以同一初始标签下的所有行都会跟着变。
    """
    label = res.get("label") or ""
    ed = _multi_edit(row_no)
    deleted = set(ed["del"])
    out, seen = [], set()
    for r in (res.get("roles") or []):
        orig = r.get("name")
        if not orig:
            continue
        if orig in deleted:
            continue
        disp = _renamed(label, orig)
        if disp in seen:          # 改名后可能与另一个角色撞名，只留一个
            continue
        seen.add(disp)
        rr = dict(r)
        rr["name"] = disp
        rr["orig"] = orig
        out.append(rr)
    for nm in ed["add"]:
        nm = (nm or "").strip()
        if nm and nm not in seen:
            seen.add(nm)
            out.append({"name": nm, "orig": nm, "pos": "人工补录", "conf": "",
                        "basis": "", "in_ip": "是"})
    return out


def _multi_changed(row_no, res):
    """这一行有没有被人工改过（增删，或其中某个角色被改名）"""
    ed = _multi_edit(row_no)
    if ed["del"] or ed["add"]:
        return True
    label = res.get("label") or ""
    for r in (res.get("roles") or []):
        orig = r.get("name")
        if orig and _renamed(label, orig) != orig:
            return True
    return False


def _review_stats():
    """返回 (参与复核的行数, 人工改过的行数)"""
    results = LAST.get("results") or {}
    multi = LAST.get("mode") == "multi"
    total = fixed = 0
    for row_no, res in results.items():
        if multi:
            if not res.get("roles"):
                continue
            total += 1
            if _multi_changed(row_no, res):
                fixed += 1
        else:
            ai = res.get("verdict") or ""
            if not ai:
                continue
            total += 1
            if REVIEW.get(row_no, ai) != ai:
                fixed += 1
    return total, fixed


def _review_sig():
    """人工纠错状态的指纹（增删 + 改名），用来判断结果表格是否已经是最新的"""
    src = json.dumps({
        "review": sorted(
            (str(k), v if isinstance(v, (str, int)) else json.dumps(v, sort_keys=True))
            for k, v in REVIEW.items()),
        "renames": sorted("%s|%s|%s" % (k[0], k[1], v) for k, v in RENAMES.items()),
    }, ensure_ascii=False)
    return hashlib.md5(src.encode("utf-8")).hexdigest()


def _reset_review(log_path, results=None, mode="verify"):
    """开新任务时整理人工纠错。

    两个作用：
    1. 把上一轮存在磁盘上的纠错记录读回来——行号还在这次结果里才认。
       （以前只清不读，程序重启后纠错记录就丢了；现在刷新、重启都不丢。）
    2. 把文件重写一遍，只留这次还认的记录，顺便瘦身。
    """
    with LOCK:
        REVIEW.clear()
        RENAMES.clear()
    LAST["applied_sig"] = ""      # 新一轮任务，结果表要重新写
    multi = (mode == "multi")
    labels = set()
    if results:
        for res in results.values():
            if res.get("label"):
                labels.add(res["label"])

    if log_path and os.path.isfile(log_path):
        try:
            with open(log_path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        d = json.loads(line)
                    except Exception:
                        continue
                    rw = d.get("row")
                    if not isinstance(rw, int):
                        continue
                    if multi and d.get("op") == "rename":
                        lb, nm, to = d.get("label"), d.get("name"), d.get("to")
                        if not (lb and nm and to):
                            continue
                        if labels and lb not in labels:
                            continue
                        RENAMES[(lb, nm)] = to
                        continue
                    if results is not None and rw not in results:
                        continue
                    if multi:
                        op, nm = d.get("op"), d.get("name")
                        if op not in ("remove", "restore", "add") or not nm:
                            continue
                        e = REVIEW.setdefault(rw, {"del": [], "add": []})
                        if op == "remove":
                            if nm not in e["del"]:
                                e["del"].append(nm)
                            if nm in e["add"]:
                                e["add"].remove(nm)
                        elif op == "restore":
                            if nm in e["del"]:
                                e["del"].remove(nm)
                        else:
                            if nm not in e["add"]:
                                e["add"].append(nm)
                    else:
                        v = d.get("v")
                        if v in VERDICTS:
                            REVIEW[rw] = v
        except Exception as e:
            print("纠错记录读不回来：%s" % str(e)[:100])

    if log_path:
        try:
            with open(log_path, "w", encoding="utf-8") as f:
                for (lb, nm), to in RENAMES.items():
                    f.write(json.dumps({"row": 0, "op": "rename", "label": lb,
                                        "name": nm, "to": to},
                                       ensure_ascii=False) + "\n")
                for rw, v in REVIEW.items():
                    if multi:
                        for nm in v.get("del", []):
                            f.write(json.dumps({"row": rw, "op": "remove", "name": nm},
                                               ensure_ascii=False) + "\n")
                        for nm in v.get("add", []):
                            f.write(json.dumps({"row": rw, "op": "add", "name": nm},
                                               ensure_ascii=False) + "\n")
                    else:
                        f.write(json.dumps({"row": rw, "v": v}, ensure_ascii=False) + "\n")
        except Exception as e:
            print("纠错记录文件建不了：%s" % str(e)[:100])
            return ""
    return log_path


def _save_mark(row, data):
    """把一次人工纠错追加写到磁盘（很小，关掉程序也不怕丢）

    data：核验模式是判定字符串；多角色模式是 {"op": ..., "name": ...}。
    """
    p = LAST.get("log_path")
    if not p:
        return
    try:
        with open(p, "a", encoding="utf-8") as f:
            if isinstance(data, dict):
                f.write(json.dumps(dict(data, row=row), ensure_ascii=False) + "\n")
            else:
                f.write(json.dumps({"row": row, "v": data}, ensure_ascii=False) + "\n")
    except Exception as e:
        print("纠错记录写不进去：%s" % str(e)[:100])


def _apply_review():
    """把人工纠错写进结果表格，并追加最终两列。

    核验模式：人工和 AI 不一致 → 最终结果取人工的，「人工纠错」= 是；
              一致 → 最终结果取 AI 的，「人工纠错」= 否。
    多角色模式：按人工增删后的角色列表写「最终角色列表」，改过 = 是，没改 = 否。
    返回 (ok, stats, err)
    """
    if not LAST.get("results"):
        return False, {}, "还没有识别结果"

    results = LAST["results"]
    multi = LAST.get("mode") == "multi"
    total = fixed = 0
    for row_no, res in results.items():
        if multi:
            roles = res.get("roles")
            if roles is None:
                continue
            kept = _effective_roles(row_no, res)
            res["final_roles"] = roles_text(kept)
            if _multi_changed(row_no, res):
                fixed += 1
            total += 1
        else:
            ai = res.get("verdict") or ""
            if not ai:
                continue
            human = REVIEW.get(row_no, ai)
            if human != ai:
                res["final"] = human
                res["human_fix"] = "是"
                fixed += 1
            else:
                res["final"] = ai
                res["human_fix"] = "否"
            total += 1

    stats = {"total": total, "fixed": fixed, "keep": total - fixed}

    # 没变化就不用重复写文件
    sig = _review_sig()
    if sig == LAST.get("applied_sig"):
        stats["skipped"] = True
        return True, stats, ""

    sheet = LAST["sheet"]
    out = LAST["out_path"]
    try:
        if sheet["fmt"] == "csv":
            write_csv_result(out, sheet, results, include_final=True,
                             mode="multi" if multi else "verify")
        else:
            write_excel_result(LAST.get("src"), out, sheet, results,
                               LAST.get("keep_src_fmt", True), include_final=True,
                               mode="multi" if multi else "verify")
    except PermissionError:
        return False, stats, "结果表格正被占用（可能你在 Excel 里开着它），请先关掉再点一次"
    except Exception as e:
        return False, stats, "写回结果表格失败：" + str(e)[:150]

    LAST["applied_sig"] = sig
    return True, stats, ""


def _finalize_before_exit():
    """退出前把每个任务里还没写入表格的人工纠错落盘，免得用户白改一场。"""
    prev = getattr(_LOCAL, "task", None)
    try:
        for t in list(TASKS.values()):
            if t.id == ACTIVE_ID or t.mode == "frame":
                continue
            try:
                t.bind()
                if t.last.get("results") is None and not ensure_results(t):
                    continue
                t.bind()               # ensure_results 结束时可能已切回原绑定
                _total, fixed = _review_stats()
                if fixed <= 0:
                    continue
                ok, stats, err = _apply_review()
                if ok and not stats.get("skipped"):
                    print("退出前已把「{}」的人工纠错写入结果表格（{} 行）".format(
                        t.id, stats.get("fixed", 0)))
                    t.meta["finalized"] = True
                    _sync_meta(t)
                    _save_meta(t)
            except Exception as e:
                print("退出前写入「{}」失败：{}".format(t.id, str(e)[:100]))
    finally:
        if prev is not None:
            prev.bind()


def _review_available():
    """现在能不能看复核界面。

    跑的过程中也放行——某个标签标完就能先看、先改，
    没标完的标签在后台继续标，互不影响。
    """
    if LAST.get("results") is None:
        return False, "还没有识别结果"
    return True, ""


def _job_busy():
    return STATE["stage"] in ("parsing", "annotating", "exporting")


# ============================================================
# 任务管理：目录、元数据、排队
# ============================================================

MODE_CN = {"verify": "角色IP核验", "multi": "多角色标注", "frame": "视频截帧",
           "acc": "人工评测", "crawl": "图片搜索下载"}

TASKS = {}                  # 任务名 -> Task
TASK_LOCK = threading.Lock()
QUEUE = queue.Queue()
WORKER = {"thread": None}
ACTIVE_ID = ""              # 正在跑的任务名（同一时间只跑一个）


def _task_root():
    root = CONFIG.get("out_root") or os.path.join(
        os.path.expanduser("~"), "Documents", "版权IP数据飞轮")
    try:
        os.makedirs(root, exist_ok=True)
    except Exception:
        pass
    return root


def _task_dir(tid):
    return os.path.join(_task_root(), tid)


def _next_task_name(mode):
    """任务名 = 日期 + 任务类型。同一天同类型再来一个就加序号。"""
    base = "%s %s" % (time.strftime("%Y-%m-%d"), MODE_CN.get(mode, mode))
    name, n = base, 2
    while os.path.exists(os.path.join(_task_root(), name)) or name in TASKS:
        name = "%s (%d)" % (base, n)
        n += 1
    return name


def _save_meta(t):
    try:
        with open(os.path.join(t.root, "task.json"), "w", encoding="utf-8") as f:
            json.dump(t.meta, f, ensure_ascii=False, indent=1)
    except Exception as e:
        print("任务信息写不进去：%s" % str(e)[:100])


def _sync_meta(t):
    """把运行期状态同步进元数据，历史列表和任务页都读它。"""
    st = t.state
    t.meta.update({
        "stage": st.get("stage", ""),
        "message": st.get("message", ""),
        "total": st.get("total", 0),
        "done": st.get("done", 0),
        "ok": st.get("ok", 0),
        "err": st.get("err", 0),
        "elapsed": st.get("elapsed", 0),
        "summary": st.get("summary") or {},
        "finalized": bool(t.last.get("finalized")),
    })
    if st.get("result_path"):
        t.meta["result_path"] = st["result_path"]


def task_brief(t):
    m = t.meta
    out = {
        "id": t.id,
        "name": m.get("name") or t.id,
        "mode": t.mode,
        "mode_cn": MODE_CN.get(t.mode, t.mode),
        "status": m.get("status") or "queued",
        "stage": t.state.get("stage") or m.get("stage") or "idle",
        "message": t.state.get("message") or m.get("message") or "",
        "total": t.state.get("total") or m.get("total") or 0,
        "done": t.state.get("done") or m.get("done") or 0,
        "ok": t.state.get("ok") or m.get("ok") or 0,
        "err": t.state.get("err") or m.get("err") or 0,
        "summary": t.state.get("summary") or m.get("summary") or {},
        "created_at": m.get("created_at", ""),
        "started_at": m.get("started_at", ""),
        "finished_at": m.get("finished_at", ""),
        "elapsed": t.state.get("elapsed") or m.get("elapsed") or 0,
        "finalized": bool(t.last.get("finalized")),
        "result_path": t.state.get("result_path") or m.get("result_path", ""),
        "source_name": m.get("source_name", ""),
        "interrupted": m.get("interrupted", False),
    }
    if t.mode == "acc":
        ev = t.eval or {}
        groups = ev.get("groups") or []
        sampled = sum(len(g.get("items") or []) for g in groups)
        marked = sum(1 for g in groups for it in (g.get("items") or []) if it.get("anno"))
        done_groups = sum(1 for g in groups if g.get("done"))
        out["total"] = sampled
        out["done"] = marked
        out["stage"] = ev.get("stage") or "idle"
        # 所有子任务都点过「评测完成」就是整体完成；重启后没加载清单时退回 meta 里的状态
        all_done = bool(groups) and done_groups == len(groups)
        if all_done:
            out["status"] = "done"
        elif groups:
            out["status"] = "ready" if ev.get("stage") == "ready" else (m.get("status") or "preparing")
        else:
            out["status"] = m.get("status") or "ready"
        out["summary"] = {"组数": len(groups), "完成组": done_groups,
                          "图片失败": ev.get("probe_fail") or 0}
        out["probe_done"] = ev.get("probe_done") or 0
        out["probe_total"] = ev.get("probe_total") or 0
    return out


def _clean_task_name(name):
    """用户填的任务名：去掉路径非法字符和首尾空白。"""
    s = str(name or "").strip()
    s = re.sub(r'[\\/:*?"<>|]', "_", s).strip(" .")
    return s[:80]


def create_task(mode, src_path, extra=None, name=None):
    """建一个新任务：开目录、复制一份源表、写元数据、进队列。"""
    raw_name = _clean_task_name(name)
    if raw_name:
        if os.path.exists(os.path.join(_task_root(), raw_name)) or raw_name in TASKS:
            raise ValueError("任务名称已存在：%s，换一个或留空自动命名" % raw_name)
        name = raw_name
    else:
        name = _next_task_name(mode)
    d = os.path.join(_task_root(), name)
    os.makedirs(d, exist_ok=True)
    ext = os.path.splitext(src_path)[1].lower()
    src_copy = os.path.join(d, ("输入清单" if mode in ("frame", "crawl") else "源表") + ext)
    shutil.copy2(src_path, src_copy)
    out_dir = os.path.join(d, "输出")
    os.makedirs(out_dir, exist_ok=True)

    t = Task(name, mode, d)
    t.meta = {
        "id": name, "name": name, "mode": mode,
        "mode_cn": MODE_CN.get(mode, mode),
        "status": "queued", "stage": "queued",
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "started_at": "", "finished_at": "",
        "source": src_copy,
        "source_name": os.path.basename(src_path),
        "out_dir": out_dir,
        "result_path": "",
        "total": 0, "done": 0, "ok": 0, "err": 0,
        "summary": {}, "message": "排队中", "elapsed": 0,
        "finalized": False, "interrupted": False,
    }
    if extra:
        t.meta.update(extra)
    t.state.update({"stage": "queued", "message": "排队中", "mode": mode})
    if mode == "acc":
        t.eval.update({
            "pairs": (extra or {}).get("acc_pairs") or [],
            "target": (extra or {}).get("acc_target") or 100,
            "ks_first": bool((extra or {}).get("acc_ks_first")),
            "stage": "parsing",
        })
        t.state.update({"stage": "parsing", "message": "准备中"})
        t.meta.update({"status": "preparing", "stage": "parsing", "message": "准备中"})
    t.last.update({"src": src_copy, "out_path": "", "mode": mode,
                   "token": uuid.uuid4().hex[:8],
                   "log_path": os.path.join(out_dir, REVIEW_LOG_NAME)})
    _save_meta(t)
    with TASK_LOCK:
        TASKS[name] = t
    if mode == "acc":
        # 人工评测没有模型阶段，后台只做解析 / 抽样 / 探图，不进模型队列
        threading.Thread(target=_acc_prepare, args=(t,), daemon=True).start()
    else:
        QUEUE.put(name)
        _ensure_worker()
    return t


def _ensure_worker():
    with TASK_LOCK:
        th = WORKER.get("thread")
        if th is not None and th.is_alive():
            return
        th = threading.Thread(target=_worker_loop, daemon=True)
        WORKER["thread"] = th
        th.start()


def _worker_loop():
    """排队执行：同一时间只跑一个任务，跑完自动接下一个。"""
    while True:
        try:
            tid = QUEUE.get(timeout=2)
        except queue.Empty:
            continue
        try:
            t = TASKS.get(tid)
            if t is not None:
                _run_task(t)
        except Exception:
            traceback.print_exc()
        finally:
            QUEUE.task_done()


def _run_task(t):
    global ACTIVE_ID
    ACTIVE_ID = t.id
    t.bind()
    t.cancel["flag"] = False
    t.meta["status"] = "running"
    t.meta["interrupted"] = False
    if not t.meta.get("started_at"):
        t.meta["started_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    t.state.update({"stage": "parsing", "message": "开始处理…",
                    "logs": [], "summary": {}, "result_path": "",
                    "done": 0, "ok": 0, "err": 0, "elapsed": 0})
    _save_meta(t)
    status = "error"
    try:
        if t.mode == "acc":
            _acc_prepare(t)
        elif t.mode == "frame":
            run_frame_job(t)
        elif t.mode == "crawl":
            run_crawl_job(t)
        else:
            run_job(t.meta["source"], t.meta["out_dir"], CONFIG["threads"], t.mode)
        st = t.state.get("stage")
        if t.mode == "acc":
            status = ("ready" if t.eval.get("stage") == "ready"
                      else ("cancelled" if st == "cancelled" else "error"))
        else:
            status = "done" if st == "done" else ("cancelled" if st == "cancelled" else "error")
    except InterruptedError:
        status = "cancelled"
        t.state.update({"stage": "cancelled", "message": "已取消"})
    except Exception as e:
        status = "error"
        t.state.update({"stage": "error", "message": str(e)[:200]})
        try:
            log("任务异常结束：%s" % str(e)[:200], "err")
        except Exception:
            pass
        traceback.print_exc()
    finally:
        t.meta["status"] = status
        t.meta["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        _sync_meta(t)
        _save_meta(t)
        ACTIVE_ID = ""
        IDLE.bind()


def load_all_tasks():
    """启动时把磁盘上的历史任务读回来。"""
    with TASK_LOCK:
        TASKS.clear()
    root = _task_root()
    try:
        names = sorted(os.listdir(root), reverse=True)
    except Exception:
        return
    for name in names:
        d = os.path.join(root, name)
        mp = os.path.join(d, "task.json")
        if not os.path.isfile(mp):
            continue
        try:
            with open(mp, "r", encoding="utf-8") as f:
                meta = json.load(f)
        except Exception:
            continue
        if not isinstance(meta, dict):
            continue
        mode = meta.get("mode") or "verify"
        t = Task(meta.get("id") or name, mode, d)
        t.meta = meta
        # 上次没正常结束（进程被杀、断电）→ 标成「中断」，结果还在，可以续跑
        if meta.get("status") in ("running", "queued"):
            meta["status"] = "interrupted"
            meta["interrupted"] = True
            meta["message"] = "上次没有正常结束，可从断点继续"
            _save_meta(t)
        t.state.update({
            "stage": meta.get("stage") or "idle",
            "message": meta.get("message") or "",
            "total": meta.get("total") or 0,
            "done": meta.get("done") or 0,
            "ok": meta.get("ok") or 0,
            "err": meta.get("err") or 0,
            "summary": meta.get("summary") or {},
            "result_path": meta.get("result_path") or "",
            "finalized": bool(meta.get("finalized")),
            "elapsed": meta.get("elapsed") or 0,
            "mode": mode,
        })
        out_dir = meta.get("out_dir") or os.path.join(d, "输出")
        t.last.update({
            "src": meta.get("source", ""),
            "out_path": meta.get("result_path") or "",
            "log_path": os.path.join(out_dir, REVIEW_LOG_NAME),
            "keep_src_fmt": str(meta.get("source", "")).lower().endswith(EXCEL_EXTS),
            "finalized": bool(meta.get("finalized")),
            "mode": mode,
            "token": uuid.uuid4().hex[:8],
        })
        if mode == "acc":
            _acc_load(t)
        TASKS[t.id] = t


def _read_rows_any(path):
    """读结果表/源表的全部行（按列名定位，不依赖列顺序）。"""
    ext = os.path.splitext(path)[1].lower()
    if ext in CSV_EXTS:
        import csv as _csv
        with open(path, "r", encoding="utf-8-sig", newline="") as f:
            rows = list(_csv.reader(f))
        return rows
    if openpyxl is None:
        raise RuntimeError("需要 openpyxl 才能读 Excel")
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    ws = wb.active
    rows = [list(r) for r in ws.iter_rows(values_only=True)]
    wb.close()
    return rows


def ensure_results(t):
    """把任务的结果从磁盘读回内存，供查看和二次修改。

    返回 True 表示内存里已经有可用的结果。
    """
    if t.mode in ("frame", "crawl"):
        return False          # 这两类的产物是图片文件夹，不是结果表
    if t.last.get("results") is not None:
        return True
    prev = _LOCAL.task if hasattr(_LOCAL, "task") else None
    t.bind()                      # 这里读的是这个任务的结果，不能串
    try:
        out = t.meta.get("result_path") or t.state.get("result_path") or ""
        src = t.meta.get("source") or ""
        if not src or not os.path.isfile(src):
            return False
        sheet = read_sheet(src)
        by_row = {r["row"]: r for r in sheet["rows"]}

        results = {}
        row_url = {}

        # 1) 结果表（可能已经被杀掉进程时还没生成，所以不是必须的）
        if out and os.path.isfile(out):
            res_rows = _read_rows_any(out)
            if res_rows:
                head = [str(c or "").strip() for c in res_rows[0]]

                def col(name):
                    return head.index(name) if name in head else -1

                i_roles, i_detail, i_note = col("识别角色"), col("角色详情"), col("备注")
                i_cm, i_im, i_v = col("角色匹配"), col("IP归属匹配"), col("结论")
                i_conf, i_reason = col("置信度"), col("判定理由")

                for i, raw in enumerate(res_rows[1:], start=2):
                    if not any(raw):
                        continue
                    src_row = by_row.get(i)
                    label = (src_row or {}).get("label") or ""
                    url = (src_row or {}).get("url") or ""
                    if url:
                        row_url[i] = url

                    def cell(idx):
                        if idx < 0 or idx >= len(raw):
                            return ""
                        v = raw[idx]
                        return "" if v is None else str(v).strip()

                    if t.mode == "multi":
                        names = [x.strip() for x in cell(i_roles).replace("\n", "、").split("、")
                                 if x.strip()]
                        details = {}
                        for line in cell(i_detail).split("\n"):
                            line = line.strip()
                            if not line:
                                continue
                            p = [x.strip() for x in line.split("｜")]
                            if not p[0]:
                                continue
                            details[p[0].rstrip("*")] = {
                                "pos": p[1] if len(p) > 1 else "",
                                "conf": p[2].replace("置信度", "").strip() if len(p) > 2 else "",
                                "basis": p[3] if len(p) > 3 else "",
                                "in_ip": "否" if len(p) > 4 and "不属于" in p[4] else "是",
                            }
                        roles = []
                        for nm in names:
                            base = nm.rstrip("*")
                            d = details.get(base) or {}
                            roles.append({
                                "name": base,
                                "pos": d.get("pos", ""),
                                "conf": d.get("conf", ""),
                                "basis": d.get("basis", ""),
                                "in_ip": "否" if nm.endswith("*") else d.get("in_ip", "是"),
                            })
                        results[i] = {"roles": roles, "note": cell(i_note),
                                      "label": label, "mode": "multi"}
                    else:
                        results[i] = {
                            "cm": cell(i_cm), "im": cell(i_im), "verdict": cell(i_v),
                            "conf": cell(i_conf), "reason": cell(i_reason),
                            "note": cell(i_note), "label": label, "mode": "verify",
                        }

        # 2) 行级备份：中断时结果表可能没写全，用备份补齐（这是「异常中断也能看结果」的兜底）
        bak = os.path.join(t.meta.get("out_dir") or "", BACKUP_NAME)
        if os.path.isfile(bak):
            try:
                with open(bak, "r", encoding="utf-8") as f:
                    f.readline()
                    for line in f:
                        line = line.strip()
                        if not line:
                            continue
                        d = json.loads(line)
                        rw = d.get("row")
                        if not isinstance(rw, int) or rw in results:
                            continue
                        src_row = by_row.get(rw)
                        label = (src_row or {}).get("label") or d.get("label") or ""
                        url = (src_row or {}).get("url") or d.get("url") or ""
                        if url:
                            row_url[rw] = url
                        if t.mode == "multi":
                            results[rw] = {"roles": d.get("roles") or [],
                                           "note": d.get("note") or "",
                                           "label": label, "mode": "multi"}
                        else:
                            results[rw] = {
                                "cm": d.get("cm", ""), "im": d.get("im", ""),
                                "verdict": d.get("verdict", ""), "conf": d.get("conf", ""),
                                "reason": d.get("reason", ""), "note": d.get("note") or "",
                                "label": label, "mode": "verify",
                            }
            except Exception as e:
                print("备份补读失败：%s" % str(e)[:100])

        if not results:
            return False
        t.last.update({
            "sheet": sheet,
            "results": results,
            "src": src,
            "out_path": out,
            "row_url": row_url,
            "keep_src_fmt": str(src).lower().endswith(EXCEL_EXTS),
            "finalized": bool(t.meta.get("finalized")),
            "log_path": t.last.get("log_path") or os.path.join(
                t.meta.get("out_dir") or "", REVIEW_LOG_NAME),
            "applied_sig": "",
            "mode": t.mode,
        })
        # 把之前存的人工纠错记录读回来（复核界面要接着上次的状态）
        if os.path.isfile(t.last["log_path"]):
            _reset_review(t.last["log_path"], results=t.last["results"], mode=t.mode)
        return True
    except Exception as e:
        print("结果读回失败：%s" % str(e)[:150])
        traceback.print_exc()
        return False
    finally:
        if prev is not None:
            prev.bind()


# ============================================================
# 任务编排
# ============================================================

def _new_label_stat(multi, total=0):
    """一个标签的进度账本（两个模式的计数维度不一样）"""
    if multi:
        return {"total": total, "done": 0, "roles": 0, "cross": 0, "fail": 0,
                "done_all": False}
    return {"total": total, "done": 0, "正确": 0, "错例": 0, "无法判定": 0,
            "fail": 0, "done_all": False}


def run_job(sheet_path, work_dir, threads, mode="verify"):
    """完整流程：解析 → 读备份续跑 → 下载并标注（边跑边写）→ 导出

    mode=verify：核验对错。一个任务 = URL+标签，输出三态结论，结果表行数不变。
    mode=multi ：多角色打标。一个任务 = URL+IP，输出图中全部角色，结果表追加角色列。
    """
    t0 = time.time()
    writer = None
    multi = (mode == "multi")
    set_state(mode=mode)
    try:
        os.makedirs(work_dir, exist_ok=True)

        # ---------- 1. 解析表格 ----------
        set_state(stage="parsing", message="正在解析表格…")
        log("读取表格：" + os.path.basename(sheet_path))
        sheet = read_sheet(sheet_path)
        header = sheet["header"]
        rows = sheet["rows"]
        log("格式：{}；共 {} 行数据；URL 列 = 第 {} 列，标签列 = 第 {} 列".format(
            sheet["reader"], len(rows), sheet["url_i"] + 1, sheet["label_i"] + 1))
        if not rows:
            raise ValueError("表格里没有有效数据行")

        # ---------- 2. 组装任务 ----------
        no_url_rows, no_label_rows = [], []
        raw = []
        label_total_counter = collections.Counter()
        not4_labels = 0
        for r in rows:
            if not r["url"]:
                no_url_rows.append(r["row"])
                continue
            labels = engine.parse_ip_labels(r["label"])
            if not labels:
                no_label_rows.append(r["row"])
                continue
            for lb in labels:
                if multi:
                    # 四级标签按位切分：类目 / 版权方 / IP / 角色
                    pl = parse_rule_label(lb["raw"])
                    if not pl["exact4"]:
                        not4_labels += 1
                    raw.append({"row": r["row"], "url": r["url"], "raw_label": lb["raw"],
                                "ip": pl["ip"], "character": pl["character"],
                                "category": pl["category"], "copyright": pl["copyright"],
                                "exact4": pl["exact4"], "mode": "multi"})
                else:
                    raw.append({"row": r["row"], "url": r["url"], "raw_label": lb["raw"],
                                "ip": lb["ip"], "character": lb["character"],
                                "mode": "verify"})
                label_total_counter[lb["raw"]] += 1
        if multi and not4_labels:
            log("有 {} 条标签不是四级结构（类目：版权方：IP：角色），已按后两级解析".format(
                not4_labels), "warn")

        # 多角色模式：每个 IP 一份「已知角色名」清单，给模型统一命名用。
        # 只收名字、不收结论，且 prompt 里明确「图中没有的禁止收录」。
        roster_map = {}
        if multi:
            per_ip = collections.OrderedDict()
            for x in raw:
                lst = per_ip.setdefault(x["ip"], [])
                if x["character"] and x["character"] not in lst:
                    lst.append(x["character"])
            roster_map = {ip: "、".join(chs) for ip, chs in per_ip.items()}
            for x in raw:
                x["roster"] = roster_map.get(x["ip"], "")
                x["roster_key"] = hashlib.md5(
                    x["roster"].encode("utf-8")).hexdigest()[:8]
            log("命名参照：{} 个 IP 的已知角色名会带进 prompt"
                "（仅统一命名，不强迫收录）".format(len(roster_map)))

        # 被跳过 / 被恢复的行都要在结果表里留个痕迹，所以先把 results 建起来
        results = {}
        for rw in no_url_rows:
            results[rw] = ({"roles": [], "note": "未标注：该行没有 URL", "mode": mode}
                           if multi else
                           {"cm": "", "im": "", "verdict": "", "conf": "", "reason": "",
                            "note": "未标注：该行没有 URL", "mode": mode})
        for rw in no_label_rows:
            results[rw] = ({"roles": [], "note": "未标注：标签为空", "mode": mode}
                           if multi else
                           {"cm": "", "im": "", "verdict": "", "conf": "", "reason": "",
                            "note": "未标注：标签为空", "mode": mode})

        # 合并完全一样的行（结果共用，只写一次日志）。
        # 核验模式键 = URL + IP + 角色（prompt 相同就不重复调用）；
        # 多角色模式键 = URL + IP + 命名参照（一张图只调一次，全部角色一次出来）。
        groups = collections.OrderedDict()
        for x in raw:
            groups.setdefault(task_key(x), []).append(x)
        tasks = []
        for mem in groups.values():
            rep = mem[0]
            rep["siblings"] = mem[1:]
            tasks.append(rep)

        if no_url_rows:
            log("跳过 {} 行：没有 URL".format(len(no_url_rows)), "warn")
        if no_label_rows:
            log("跳过 {} 行：标签为空".format(len(no_label_rows)), "warn")

        # ---------- 3. 行级备份 / 断点续跑 ----------
        # 上一轮异常中断了，这里能把结果整份读回来，不重复调模型
        backup_path = os.path.join(work_dir, BACKUP_NAME)
        resumed_n, resumed = _load_backup(backup_path, sheet_path, rows, mode)
        if resumed_n:
            log("从上次的结果备份恢复了 {} 行，这些行不再重复调模型".format(resumed_n), "ok")
        # 重建备份文件（表头换成这次的），并把恢复的内容原样写回去，
        # 这样接着崩也不会丢
        try:
            with open(backup_path, "w", encoding="utf-8") as f:
                f.write(_backup_header(sheet_path, rows) + "\n")
            if resumed:
                with open(backup_path, "a", encoding="utf-8") as f:
                    for d in resumed.values():
                        f.write(json.dumps(d, ensure_ascii=False) + "\n")
        except Exception as e:
            print("结果备份建不了：%s" % str(e)[:100])
            backup_path = ""

        # 备份里已有的行，任务直接跳过
        if resumed:
            keep, skipped = [], 0
            for t in tasks:
                if all(x["row"] in resumed for x in [t] + t["siblings"]):
                    skipped += 1
                    continue
                keep.append(t)
            tasks = keep
            if skipped:
                log("跳过 {} 条任务（备份里已有结果）".format(skipped), "ok")

        # ---------- 4. 每个标签的进度账本 ----------
        label_stats = {}
        for lb_name in label_total_counter:
            label_stats[lb_name] = _new_label_stat(multi, label_total_counter[lb_name])
        for row_no, d in resumed.items():
            lb = d.get("label") or ""
            if lb not in label_stats:
                label_stats[lb] = _new_label_stat(multi)
            v = label_stats[lb]
            v["done"] += 1
            if multi:
                v["roles"] += len(d.get("roles") or [])
                v["cross"] += len([r for r in (d.get("roles") or [])
                                   if r.get("in_ip") == "否"])
            elif d.get("verdict") in ("正确", "错例", "无法判定"):
                v[d["verdict"]] += 1
        for v in label_stats.values():
            v["done_all"] = v["total"] > 0 and v["done"] >= v["total"]
        set_state(label_stats=label_stats,
                  labels_total=len([v for v in label_stats.values() if v["total"] > 0]),
                  labels_done=sum(1 for v in label_stats.values() if v["done_all"]),
                  resumed=resumed_n, backup_path=backup_path)

        # ---------- 5. 活结果表 ----------
        base = os.path.splitext(os.path.basename(sheet_path))[0]
        if sheet["fmt"] == "csv":
            out_sheet = os.path.join(work_dir, base + "_标注结果.csv")
        else:
            out_sheet = os.path.join(work_dir, base + "_标注结果.xlsx")
            if not sheet_path.lower().endswith(EXCEL_EXTS):
                log("源文件是 .xls，结果按 .xlsx 输出（.xls 的写入格式已停止维护）", "warn")
        writer = LiveWriter(sheet, results, out_sheet, sheet_path,
                            sheet_path.lower().endswith(EXCEL_EXTS), mode=mode)
        if writer.error:
            log("边跑边写没启用：{}（仍会在全部标完后导出一次）".format(writer.error), "warn")
        else:
            log("结果表格会边跑边写，某个标签全部标完会立刻写一次：{}".format(out_sheet))
            writer.start()
            # 让「下载结果表格」在跑的过程中也能用（拿到的是当前进度）
            set_state(result_path=out_sheet)

        # 从备份恢复的行直接填进 results，结果表一上来就是完整的
        if resumed:
            for row_no, d in resumed.items():
                if multi:
                    results[row_no] = {
                        "roles": d.get("roles") or [],
                        "note": d.get("note", "") or "从上次备份恢复",
                        "label": d.get("label", ""), "mode": mode,
                    }
                else:
                    results[row_no] = {
                        "cm": d.get("cm", ""), "im": d.get("im", ""),
                        "verdict": d.get("verdict", ""), "conf": d.get("conf", ""),
                        "reason": d.get("reason", ""),
                        "note": d.get("note", "") or "从上次备份恢复",
                        "label": d.get("label", ""), "mode": mode,
                    }
            writer.mark(list(resumed.keys()))
            writer.wake()

        # 复核在开跑那一刻就能用上（跑的过程中就能看、能改已完成的标签）
        LAST.update({
            "sheet": sheet,
            "results": results,
            "src": sheet_path,
            "out_path": out_sheet,
            "log_path": "",
            "keep_src_fmt": sheet_path.lower().endswith(EXCEL_EXTS),
            "row_url": {r["row"]: r["url"] for r in rows},
            # 每次核验换一个编号：界面上的图片地址会带上它，
            # 换了表格地址就变了，浏览器不会再拿上一次的图
            "token": uuid.uuid4().hex[:8],
            "finalized": False,
            "mode": mode,
        })

        # ---------- 6. 图片目录（仅在「保留图片」时创建）----------
        img_dir = None
        if CONFIG["keep_images"]:
            img_dir = os.path.join(work_dir, "images")
            os.makedirs(img_dir, exist_ok=True)
            log("已开启「保留下载的图片」，图片会存到：" + img_dir, "warn")
        else:
            log("图片只在内存中中转，不产生任何图片文件")

        # ---------- 7. 结果缓存 ----------
        cache_path = os.path.join(work_dir, CACHE_NAME)
        cache_writer = None
        cache = {}
        if CONFIG["use_cache"]:
            cache, ok = load_cache(cache_path, mode)
            if not ok:
                try:
                    open(cache_path, "w", encoding="utf-8").close()   # 版本不符 → 清空重来
                except Exception:
                    cache_path = ""
            if cache_path:
                cache_writer = make_cache_writer(cache_path, mode)
            log("历史结果缓存：可用 {} 条{}".format(
                len(cache), "" if ok else "（首次使用，或无有效缓存）"))
            if multi:
                log("多角色模式按「URL + IP」认缓存：同一张图不管挂在哪个角色规则下，只调一次")

        # ---------- 8. 核验 ----------
        set_state(stage="annotating", message="正在读取图片并识别角色…",
                  total=len(tasks), done=0, ok=0, err=0)

        api_url = CONFIG["api_url"]
        headers = {"Content-Type": "application/json",
                   "Authorization": "Bearer " + CONFIG["api_key"]}
        model = CONFIG["model"]
        # 图片下载单独给 30 秒：实测最慢的一张也就 3.4 秒，30 秒足够；
        # 不跟着模型超时一起被砍（模型超时降到 60 后，按 1/3 算会只剩 20 秒）
        img_timeout = max(30, min(60, int(CONFIG["timeout"]) // 2))
        max_edge = int(CONFIG["max_edge"] or 0)

        content_map = {}                      # 内容 md5+标签 → 结果槽（跨 URL 的内容级去重）
        cm_lock = threading.Lock()
        stat = {"cached": 0, "dedup": 0, "img_fail": 0, "called": 0}

        def record(task, info, note=""):
            """把结论写回该任务关联的所有行；同时落缓存、行级备份、活结果表。"""
            mine = [task] + task["siblings"]
            with LOCK:
                for t in mine:
                    if info is not None:
                        item = dict(info)
                        item["note"] = note
                        # 每个兄弟行用**自己的**标签（多角色模式下同图的多条规则
                        # 会共用一次调用，但复核要按各自的标签分组）
                        item["label"] = t["raw_label"]
                        item["mode"] = mode
                        results[t["row"]] = item
                    elif multi:
                        results[t["row"]] = {"roles": [], "note": note, "mode": mode}
                    else:
                        results[t["row"]] = {"cm": "", "im": "", "verdict": "",
                                             "conf": "", "reason": "", "note": note,
                                             "mode": mode}
            if info is not None and cache_writer is not None:
                cache_writer(task_key(task), info)
            # 行级备份：这一行涉及的所有字段一次性写全，崩了也能原样恢复
            if backup_path:
                for t in mine:
                    src = results.get(t["row"])
                    if src is not None:
                        _append_backup(backup_path, t["row"], task, src, note)
            # 活结果表：这些行有变化了
            if not writer.error:
                writer.mark([t["row"] for t in mine])

            # 标签进度：这一标签全部标完时，立刻把结果表落一次盘。
            # 每个兄弟行按自己的标签计数（多角色模式下同图的多条规则共用一次调用）。
            just_done = []
            with LOCK:
                for t in mine:
                    v = label_stats.get(t["raw_label"])
                    if v is None:
                        continue
                    v["done"] += 1
                    if info is None:
                        v["fail"] += 1
                    elif multi:
                        # 角色数按任务算一次，不乘行数（兄弟行共用同一结论）
                        v["roles"] += len(info.get("roles") or [])
                        v["cross"] += len([r for r in (info.get("roles") or [])
                                           if r.get("in_ip") == "否"])
                    elif info.get("verdict") in ("正确", "错例", "无法判定"):
                        v[info["verdict"]] += 1
                    if not v["done_all"] and v["total"] > 0 and v["done"] >= v["total"]:
                        v["done_all"] = True
                        just_done.append(t["raw_label"])
                STATE["labels_done"] = sum(1 for x in label_stats.values()
                                           if x["done_all"])
            for lb in just_done:
                log("标签「{}」全部标完（{} 张），结果已写入表格".format(
                    lb, label_stats[lb]["total"]), "ok")
            if just_done and not writer.error:
                writer.wake()

        def handle(task):
            """返回 (info, note, 是否命中缓存)"""
            ckey = task_key(task)

            # a) 命中历史缓存 → 连图片都不用下
            hit = cache.get(ckey)
            if hit:
                with LOCK:
                    stat["cached"] += 1
                if multi:
                    return {"roles": hit.get("roles") or []}, "复用历史结果", True
                return hit, "复用历史结果", True

            # b) 取图（内存中转；开启保留时才落盘）
            if img_dir:
                p = os.path.join(img_dir, "{:06d}.jpg".format(task["row"]))
                if os.path.isfile(p) and os.path.getsize(p) > 0:
                    with open(p, "rb") as f:
                        jpeg = f.read()
                else:
                    jpeg, err = fetch_image_jpeg(task["url"], img_timeout, max_edge)
                    if jpeg is None:
                        raise RuntimeError(err or "图片获取失败")
                    with open(p, "wb") as f:
                        f.write(jpeg)
            else:
                jpeg, err = fetch_image_jpeg(task["url"], img_timeout, max_edge)
                if jpeg is None:
                    raise RuntimeError(err or "图片获取失败")

            # c) 内容级去重：不同 URL 指向同一张图时，只调一次模型
            md5 = hashlib.md5(jpeg).hexdigest()
            gkey = md5 + "||" + label_key(task)
            with cm_lock:
                slot = content_map.get(gkey)
                if slot is None:
                    slot = {"ev": threading.Event(), "res": None, "err": ""}
                    content_map[gkey] = slot
                    owner = True
                else:
                    owner = False

            if not owner:
                del jpeg                    # 先把自己手里的图放掉，别占内存
                slot["ev"].wait()
                if slot["res"] is None:
                    raise RuntimeError(slot["err"] or "同图识别失败")
                with LOCK:
                    stat["dedup"] += 1
                return slot["res"], "同内容图片已识别，结果复用", False

            try:
                with LOCK:
                    stat["called"] += 1
                if multi:
                    # 列举题：一张图调一次，返回图中全部角色
                    prompt = build_multi_prompt(task.get("ip", ""), task.get("roster", ""))
                    content = call_vision(jpeg, prompt, api_url, headers, model)
                    roles, pnote = parse_roles(content)
                    kept = filter_roles(roles)
                    bits = []
                    if pnote:
                        bits.append(pnote)
                    if len(kept) != len(roles):
                        bits.append("模型返回 {} 个角色，过滤后保留 {} 个"
                                    "（置信度不足/重复/超上限）".format(len(roles), len(kept)))
                    if not kept:
                        bits.append("未识别到可收录角色")
                    info = {"roles": kept}
                    slot["res"] = info
                    return info, "；".join(bits), False

                prompt = engine.PROMPT_TEMPLATE.replace("{ip}", task["ip"] or "（未知）")
                prompt = prompt.replace("{character}", task["character"] or task["raw_label"])
                content = call_vision(jpeg, prompt, api_url, headers, model)
                parsed, note = engine.parse_review_result(content)
                cm = engine.normalize_verdict(parsed.get("角色匹配"))
                im = engine.normalize_verdict(parsed.get("IP归属匹配"))
                if cm == engine.YES and im != engine.YES:
                    im = engine.YES
                    note = (note + " | " if note else "") + "按规则修正：角色匹配为是，IP归属固定为是"
                info = {
                    "cm": cm, "im": im, "verdict": engine.decide(cm, im),
                    "conf": parsed.get("角色匹配置信度", ""),
                    "reason": parsed.get("角色匹配理由", ""),
                }
                slot["res"] = info
                return info, note, False
            except Exception as e:
                slot["err"] = str(e)[:160]
                raise
            finally:
                del jpeg
                slot["ev"].set()

        q = queue.Queue()
        for t in tasks:
            q.put(t)
        counter = {"n": 0}

        def worker():
            while not cancelled():
                try:
                    task = q.get(block=False)
                except queue.Empty:
                    return
                try:
                    info, note, _ = handle(task)
                    record(task, info, note)
                    bump("ok")
                    if multi:
                        rl = results[task["row"]].get("roles") or []
                        log("第 {} 行[{}] 识别到 {} 个角色：{}".format(
                            task["row"], task["raw_label"], len(rl),
                            roles_text(rl) or "（无）"))
                    else:
                        log("第 {} 行[{}] 完成：{}".format(
                            task["row"], task["raw_label"],
                            results[task["row"]]["verdict"]))
                except InterruptedError:
                    pass
                except Exception as e:
                    msg = str(e)[:160]
                    record(task, None, msg)
                    bump("err")
                    with LOCK:
                        if "图片" in msg or "下载" in msg or "HTTP" in msg or "有效" in msg:
                            stat["img_fail"] += 1
                    log("第 {} 行 失败：{}".format(task["row"], msg), "err")
                finally:
                    with LOCK:
                        counter["n"] += 1
                        STATE["done"] = counter["n"]
                        STATE["message"] = "正在读取图片并识别角色… {}/{}".format(
                            counter["n"], len(tasks))
                    q.task_done()

        ths = [threading.Thread(target=worker, daemon=True) for _ in range(max(1, threads))]
        for t in ths:
            t.start()
        for t in ths:
            t.join()
        if cancelled():
            raise InterruptedError("用户已取消")

        log("模型调用 {} 次；复用历史结果 {} 次；同内容复用 {} 次；图片获取失败 {} 条".format(
            stat["called"], stat["cached"], stat["dedup"], stat["img_fail"]))

        # ---------- 9. 收尾导出 ----------
        # 结果表一直在边跑边写，这里只是最后再落一次盘，把没写进去的行补齐。
        # 万一活结果表没启用（比如缺 openpyxl），才退回原来的整表导出。
        set_state(stage="exporting", message="正在把结果写回表格…")
        if writer.error:
            base = os.path.splitext(os.path.basename(sheet_path))[0]
            if sheet["fmt"] == "csv":
                out_sheet = os.path.join(work_dir, base + "_标注结果.csv")
                write_csv_result(out_sheet, sheet, results, mode=mode)
            else:
                out_sheet = os.path.join(work_dir, base + "_标注结果.xlsx")
                write_excel_result(sheet_path, out_sheet, sheet, results,
                                   sheet_path.lower().endswith(EXCEL_EXTS), mode=mode)
        else:
            out_sheet = writer.out_path
            writer.stop()
            log("结果表格已更新（共落盘 {} 次）：{}".format(
                writer.saves, os.path.basename(out_sheet)))

        # 把结果留在内存里，供「人工复核」用；同时整理上一轮的人工纠错和图片缓存
        review_log = _reset_review(os.path.join(work_dir, REVIEW_LOG_NAME), results, mode)
        _clear_image_caches()
        LAST.update({
            "sheet": sheet,
            "results": results,
            "src": sheet_path,
            "out_path": out_sheet,
            "log_path": review_log,
            "keep_src_fmt": sheet_path.lower().endswith(EXCEL_EXTS),
            "row_url": {r["row"]: r["url"] for r in rows},
            # 每次核验换一个编号：界面上的图片地址会带上它，
            # 换了表格地址就变了，浏览器不会再拿上一次的图
            "token": uuid.uuid4().hex[:8],
            "finalized": False,
            "mode": mode,
        })
        _wait, _fixed = _review_stats()
        if multi:
            log("可以在下面的「人工复核」里逐张增删角色（点角色名删除、漏识别的可补录），"
                "改完点「纠错完成」写入表格")
        else:
            log("可以在下面的「人工复核」里逐张检查、纠错，改完点「纠错完成」写入表格")

        if multi:
            all_roles = [r for v in results.values() for r in (v.get("roles") or [])]
            summary = {
                "总行数": len(rows),
                "处理完成": len([v for v in results.values()
                                if v.get("roles") is not None]),
                "识别角色总数": len(all_roles),
                "疑似跨IP角色": len([r for r in all_roles if r.get("in_ip") == "否"]),
                "图片失败": stat["img_fail"],
            }
        else:
            cnt = collections.Counter(v["verdict"] for v in results.values()
                                      if v.get("verdict"))
            summary = {
                "总行数": len(rows),
                "实际标注": len([v for v in results.values() if v.get("verdict")]),
                "去重省下": stat["cached"] + stat["dedup"],
                "图片失败": stat["img_fail"],
                "正确": cnt.get("正确", 0),
                "错例": cnt.get("错例", 0),
                "无法判定": cnt.get("无法判定", 0),
            }
        set_state(stage="done", message="全部完成", result_path=out_sheet,
                  summary=summary, finalized=False, elapsed=round(time.time() - t0, 1))

    except InterruptedError as e:
        if writer is not None and not writer.error:
            writer.stop()          # 取消前也把已经标完的落盘
        set_state(stage="cancelled", message=str(e), elapsed=round(time.time() - t0, 1))
        log("任务已取消", "warn")
        log("已标完的结果都在表格和备份里，重新跑同一张表会自动续上", "warn")
    except Exception as e:
        if writer is not None and not writer.error:
            try:
                writer.stop()
            except Exception:
                pass
        set_state(stage="error", message=str(e), elapsed=round(time.time() - t0, 1))
        log("出错：" + traceback.format_exc()[:1500], "err")
        log("已标完的结果都在表格和备份里，重新跑同一张表会自动续上", "warn")


# ============================================================
# 路由
# ============================================================

@app.before_request
def _bind_request():
    """每个请求按它带的任务编号绑定上下文，多任务之间不会串数据。

    任务名是中文 + 空格，放进 HTTP 头必须编码（header 只允许 ASCII）。
    """
    tid = request.headers.get("X-Task-Id") or request.args.get("task")
    if tid:
        try:
            tid = unquote(tid)
        except Exception:
            pass
    t = TASKS.get(tid) if tid else None
    if t is None and ACTIVE_ID:
        t = TASKS.get(ACTIVE_ID)
    if t is not None:
        t.bind()
    else:
        IDLE.bind()


@app.route("/api/tasks")
def api_tasks():
    """历史任务列表（新的在上面）。"""
    with TASK_LOCK:
        items = [task_brief(t) for t in TASKS.values()]
    items.sort(key=lambda x: (x.get("created_at") or "", x["id"]), reverse=True)
    queued = sum(1 for x in items if x["status"] == "queued")
    return jsonify({"ok": True, "tasks": items, "active": ACTIVE_ID,
                    "queued": queued, "root": _task_root(),
                    "busy": bool(ACTIVE_ID)})


@app.route("/api/task/<path:tid>")
def api_task(tid):
    """单个任务的详细状态：进度、标签进度、日志。"""
    t = TASKS.get(tid)
    if t is None:
        return jsonify({"ok": False, "msg": "任务不存在：%s" % tid})
    t.bind()
    out = task_brief(t)
    out["ok"] = True
    out["logs"] = (t.state.get("logs") or [])[-150:]
    out["label_stats"] = t.state.get("label_stats") or {}
    out["labels_done"] = t.state.get("labels_done") or 0
    out["labels_total"] = t.state.get("labels_total") or 0
    out["resumed"] = t.state.get("resumed") or 0
    out["out_dir"] = t.meta.get("out_dir") or ""
    out["source"] = t.meta.get("source") or ""
    out["keep_src_fmt"] = t.meta.get("keep_src_fmt", True)
    # 有没有可看的已完成结果：内存里、结果表里、或者行级备份里（中断时结果表可能还没生成）
    bak = os.path.join(t.meta.get("out_dir") or "", BACKUP_NAME)
    if t.mode == "acc":
        has = bool(out.get("done"))
    elif t.mode == "frame":
        has = bool(frame_wall_groups(t)[1]) or bool(
            out.get("result_path") and os.path.isfile(out["result_path"]))
    elif t.mode == "crawl":
        has = bool(crawl_wall_groups(t)[1])
    else:
        has = (bool(t.last.get("results"))
               or bool(out.get("result_path") and os.path.isfile(out["result_path"]))
               or (os.path.isfile(bak) and os.path.getsize(bak) > 60))
    out["has_results"] = has
    if t.mode == "acc":
        out["resumable"] = (t.eval or {}).get("stage") in ("error", "cancelled")
    else:
        out["resumable"] = (t.state.get("stage") in ("error", "cancelled", "interrupted", "idle")
                            or t.meta.get("status") in ("interrupted", "cancelled", "error"))
    return jsonify(out)


@app.route("/api/task/<path:tid>/delete", methods=["POST"])
def api_task_delete(tid):
    """删掉一个历史任务（连任务目录一起）。正在跑的不让删。"""
    t = TASKS.get(tid)
    if t is None:
        return jsonify({"ok": False, "msg": "任务不存在"})
    if t.id == ACTIVE_ID:
        return jsonify({"ok": False, "msg": "任务正在跑，先取消再删"})
    d = request.get_json(silent=True) or {}
    if not d.get("confirm"):
        return jsonify({"ok": False, "msg": "需要确认"})
    with TASK_LOCK:
        TASKS.pop(tid, None)
    try:
        shutil.rmtree(t.root, ignore_errors=True)
    except Exception as e:
        return jsonify({"ok": False, "msg": "删目录失败：" + str(e)[:100]})
    return jsonify({"ok": True})


@app.route("/api/resume", methods=["POST"])
def api_resume():
    """从断点继续：同一任务目录、同一份源表，备份里的行会自动跳过。"""
    d = request.get_json(force=True) or {}
    tid = d.get("task") or request.args.get("task") or ACTIVE_ID
    t = TASKS.get(tid) if tid else None
    if t is None:
        return jsonify({"ok": False, "msg": "任务不存在"})
    if t.id == ACTIVE_ID:
        return jsonify({"ok": False, "msg": "这个任务正在跑"})
    if t.mode not in ("frame", "acc", "crawl") and not CONFIG.get("api_key"):
        return jsonify({"ok": False, "msg": "请先在设置里填 API Key"})
    t.bind()
    t.meta["status"] = "queued"
    t.meta["message"] = "排队等待续跑"
    t.meta["interrupted"] = False
    t.state.update({"stage": "queued", "message": "排队等待续跑"})
    _save_meta(t)
    if t.mode == "acc":
        # 重新准备：已有抽样清单会直接复用，不会重新抽
        threading.Thread(target=_acc_prepare, args=(t,), daemon=True).start()
    else:
        QUEUE.put(t.id)
        _ensure_worker()
    return jsonify({"ok": True, "task": task_brief(t)})


@app.route("/")
def index():
    return send_file(os.path.join(APP_DIR, "templates", "index.html"))


@app.route("/api/status")
def api_status():
    """当前任务的简要状态（老接口，新界面用 /api/task/<id>）。"""
    UISTATE["last_seen"] = time.time()      # 界面心跳
    return jsonify(dict(STATE))


@app.route("/api/bye", methods=["POST"])
def api_bye():
    """界面要关掉时前端发的告别信号（关窗口、关标签都会发）。
    留 6 秒宽限：如果只是刷新页面，新页面马上会重新心跳，就不退出。"""
    UISTATE["bye_at"] = time.time()
    return jsonify({"ok": True})


@app.route("/api/config", methods=["GET", "POST"])
def api_config():
    if request.method == "POST":
        d = request.get_json(force=True) or {}
        for k in ("api_url", "api_key", "model"):
            if k in d and d[k] not in (None, ""):
                CONFIG[k] = str(d[k])
        if "threads" in d and d["threads"] not in (None, ""):
            CONFIG["threads"] = max(1, min(32, int(d["threads"])))
        if "timeout" in d and d["timeout"] not in (None, ""):
            CONFIG["timeout"] = max(10, int(d["timeout"]))
        if "max_edge" in d and d["max_edge"] not in (None, ""):
            CONFIG["max_edge"] = max(0, int(d["max_edge"]))
        for k in ("keep_images", "use_cache"):
            if k in d:
                CONFIG[k] = bool(d[k])
        # 结果根目录也要能改，否则设置页里填了等于没填
        if "out_root" in d and str(d["out_root"] or "").strip():
            CONFIG["out_root"] = str(d["out_root"]).strip()
        if "frame_interval" in d and d["frame_interval"] not in (None, ""):
            CONFIG["frame_interval"] = max(1, min(3600, int(d["frame_interval"])))
        if "frame_cookies" in d:
            CONFIG["frame_cookies"] = str(d["frame_cookies"] or "").strip()
        if isinstance(d.get("crawl_engines"), dict):
            ce = d["crawl_engines"]
            CONFIG["crawl_engines"] = {"baidu": bool(ce.get("baidu", True)),
                                       "bing": bool(ce.get("bing", True))}
        # 改了就存盘，下次打开软件还是这个值（API Key 不存）
        save_config()
        log("配置已更新（模型 {}，线程 {}，长边上限 {}，{}）".format(
            CONFIG["model"], CONFIG["threads"],
            CONFIG["max_edge"] or "不限",
            "保留图片" if CONFIG["keep_images"] else "不落盘"))
    safe = dict(CONFIG)
    if safe.get("api_key"):
        safe["api_key_masked"] = safe["api_key"][:12] + "…" + safe["api_key"][-6:]
    safe.pop("api_key", None)
    try:
        from frame_core import deps as _fdeps
        _ff = _fdeps.find_ffmpeg()
        safe["ffmpeg"] = bool(_ff)
        safe["ffmpeg_path"] = _ff or ""
        safe["ytdlp"] = _fdeps.ytdlp_available()
    except Exception:
        safe["ffmpeg"] = False
        safe["ffmpeg_path"] = ""
        safe["ytdlp"] = False
    safe["engine_found"] = engine is not None
    safe["pillow"] = Image is not None
    safe["openpyxl"] = openpyxl is not None
    safe["xlrd"] = xlrd is not None
    return jsonify(safe)


@app.route("/api/pick", methods=["POST"])
def api_pick():
    """弹出文件选择框（有 pywebview 时用原生对话框，否则前端退回上传）"""
    try:
        import webview
        w = webview.windows[0] if webview.windows else None
        if not w:
            return jsonify({"ok": False, "msg": "窗口未就绪"})
        r = w.create_file_dialog(
            webview.OPEN_DIALOG, allow_multiple=False,
            file_types=("表格文件 (*.xlsx;*.xlsm;*.xls;*.csv;*.txt)",
                        "Excel (*.xlsx;*.xlsm;*.xls)", "CSV (*.csv;*.txt)", "所有文件 (*.*)"))
        if r:
            return jsonify({"ok": True, "path": r[0]})
        return jsonify({"ok": False, "msg": "未选择文件"})
    except Exception as e:
        return jsonify({"ok": False, "msg": str(e)})


@app.route("/api/inspect", methods=["POST"])
def api_inspect():
    """解析表格并返回预览信息"""
    d = request.get_json(force=True) or {}
    path = (d.get("path") or "").strip().strip('"')
    if not path or not os.path.isfile(path):
        return jsonify({"ok": False, "msg": "文件不存在：" + path})
    try:
        sheet = read_sheet(path)
        cols = collections.Counter(r["label"] for r in sheet["rows"] if r["label"])
        return jsonify({
            "ok": True,
            "path": path,
            "name": os.path.basename(path),
            "size": os.path.getsize(path),
            "fmt": sheet["fmt"],
            "reader": sheet["reader"],
            "total": len(sheet["rows"]),
            "columns": sheet["header"],
            "url_col": sheet["header"][sheet["url_i"]] or ("第 %d 列" % (sheet["url_i"] + 1)),
            "label_col": sheet["header"][sheet["label_i"]] or ("第 %d 列" % (sheet["label_i"] + 1)),
            "labels": [{"label": k, "n": v} for k, v in cols.most_common(20)],
            "no_url": sum(1 for r in sheet["rows"] if not r["url"]),
            "no_label": sum(1 for r in sheet["rows"] if not r["label"]),
        })
    except Exception as e:
        return jsonify({"ok": False, "msg": str(e)})


@app.route("/api/upload", methods=["POST"])
def api_upload():
    """浏览器上传表格（无 pywebview 时的备用方式）"""
    f = request.files.get("file")
    if not f:
        return jsonify({"ok": False, "msg": "没有收到文件"})
    ext = os.path.splitext(f.filename or "")[1].lower()
    if ext not in ALL_EXTS:
        return jsonify({"ok": False, "msg": "不支持的格式：{}".format(ext or "(无扩展名)")})
    save_dir = _upload_dir()
    os.makedirs(save_dir, exist_ok=True)
    path = os.path.join(save_dir, os.path.basename(f.filename))
    f.save(path)
    return jsonify({"ok": True, "path": path})


@app.route("/api/start", methods=["POST"])
def api_start():
    """新建任务：建目录、复制源表、进队列，马上返回任务编号。"""
    d = request.get_json(force=True) or {}
    mode = str(d.get("mode") or "verify")
    if mode not in MODE_CN:
        return jsonify({"ok": False, "msg": "任务类型不对：%s" % mode})

    # 人工评测：不调模型，输入是表格 + 规则清单；建好后台准备，准备完直接待标注
    if mode == "acc":
        name = (d.get("name") or "").strip()
        pairs = d.get("pairs") or []
        if not isinstance(pairs, list) or not pairs:
            return jsonify({"ok": False, "msg": "规则清单是空的，每行要填「规则号 Tab 标签名称」"})
        clean = []
        for p in pairs[:200]:
            if not isinstance(p, dict):
                continue
            rule = str(p.get("rule") or "").strip()
            label = str(p.get("label") or "").strip()
            if rule and label:
                clean.append({"rule": rule, "label": label})
        if not clean:
            return jsonify({"ok": False, "msg": "规则清单格式不对：规则号和标签名称都要填"})
        if len(clean) > ACC_MAX_PAIRS:
            return jsonify({"ok": False, "msg": "一次最多 %d 组规则，当前 %d 组，请删减后重试"
                            % (ACC_MAX_PAIRS, len(clean))})
        try:
            target = int(d.get("target") or 100)
        except (TypeError, ValueError):
            target = 100
        target = max(ACC_TARGET_MIN, min(ACC_TARGET_MAX, target))
        sheet = (d.get("path") or "").strip().strip('"')
        if not sheet or not os.path.isfile(sheet):
            return jsonify({"ok": False, "msg": "表格文件不存在"})
        try:
            t = create_task("acc", sheet, name=name,
                            extra={"acc_pairs": clean, "acc_target": target,
                                   "acc_ks_first": bool(d.get("ks_first"))})
        except ValueError as e:
            return jsonify({"ok": False, "msg": str(e)})
        except PermissionError:
            return jsonify({"ok": False, "msg": "文件被占用，关掉再试"})
        except Exception as e:
            return jsonify({"ok": False, "msg": "建任务失败：" + str(e)[:150]})
        return jsonify({"ok": True, "id": t.id, "task": task_brief(t)})

    # 图片搜索下载：输入是角色清单 + 每个角色的关键词 / 引擎 / 配额
    if mode == "crawl":
        roles = crawl_norm_roles(d.get("roles") or [])
        if not roles:
            return jsonify({"ok": False, "msg": "角色清单是空的，每行一个「角色名 | 作品名 | 原名」"})
        if len(roles) > CRAWL_MAX_ROLES:
            return jsonify({"ok": False, "msg": "一次最多 %d 个角色，当前 %d 个，请分两批"
                            % (CRAWL_MAX_ROLES, len(roles))})
        for r in roles:
            if not r["kws"]:
                return jsonify({"ok": False, "msg": "角色「%s」没有可用的关键词" % r["name"]})
        eng = d.get("engines") if isinstance(d.get("engines"), dict) else CONFIG["crawl_engines"]
        engines = {"baidu": bool(eng.get("baidu", True)),
                   "bing": bool(eng.get("bing", True))}
        if not engines["baidu"] and not engines["bing"]:
            return jsonify({"ok": False, "msg": "至少选一个搜索引擎"})
        try:
            tmp = os.path.join(_upload_dir(), "角色清单_%s.txt" % uuid.uuid4().hex[:8])
            with open(tmp, "w", encoding="utf-8") as f:
                for r in roles:
                    f.write("%s | %s | %s | %d\n" % (r["name"], r["work"], r["native"], r["target"]))
            t = create_task("crawl", tmp, name=(d.get("name") or "").strip(),
                            extra={"crawl_roles": roles, "crawl_engines": engines})
            with open(os.path.join(t.root, CRAWL_SPEC_NAME), "w", encoding="utf-8") as f:
                json.dump({"roles": roles, "engines": engines}, f,
                          ensure_ascii=False, indent=1)
        except PermissionError:
            return jsonify({"ok": False, "msg": "文件被占用，关掉再试"})
        except Exception as e:
            return jsonify({"ok": False, "msg": "建任务失败：" + str(e)[:150]})
        return jsonify({"ok": True, "id": t.id, "task": task_brief(t)})

    # 视频截帧：不调模型、不读结果表，输入是一段「标签名 Tab 链接」文本
    if mode == "frame":
        rows, bad = frame_parse_text(d.get("text") or "")
        if not rows:
            return jsonify({"ok": False, "msg": "清单是空的，每行要填「标签名称 Tab 视频链接」"})
        if bad:
            return jsonify({"ok": False, "msg": "第 %s 行格式不对：一行必须正好两段，中间用 Tab 分隔"
                            % "、".join(str(x) for x in bad[:8])})
        if len(rows) > FRAME_MAX_ROWS:
            return jsonify({"ok": False, "msg": "一次最多 %d 个子任务，当前 %d 行，请拆成两个任务"
                            % (FRAME_MAX_ROWS, len(rows))})
        try:
            interval = max(1, min(3600, int(d.get("interval") or CONFIG["frame_interval"])))
        except (TypeError, ValueError):
            interval = 10
        try:
            tmp = os.path.join(_upload_dir(),
                               "视频截帧清单_%s.txt" % uuid.uuid4().hex[:8])
            with open(tmp, "w", encoding="utf-8") as f:
                f.write("\n".join("%s\t%s" % r for r in rows) + "\n")
            t = create_task("frame", tmp, name=(d.get("name") or "").strip(),
                            extra={"frame_interval": interval, "frame_rows": len(rows)})
        except PermissionError:
            return jsonify({"ok": False, "msg": "文件被占用，关掉再试"})
        except Exception as e:
            return jsonify({"ok": False, "msg": "建任务失败：" + str(e)[:150]})
        return jsonify({"ok": True, "id": t.id, "task": task_brief(t)})

    if engine is None:
        return jsonify({"ok": False, "msg": "找不到 train_gpt_class_ip_verify.py，请把它放在同一目录"})
    if Image is None:
        return jsonify({"ok": False, "msg": "缺少 Pillow：pip install pillow"})
    if not CONFIG.get("api_key"):
        return jsonify({"ok": False, "msg": "请先在「设置」里填写 API Key"})

    sheet = (d.get("path") or "").strip().strip('"')
    if not sheet or not os.path.isfile(sheet):
        return jsonify({"ok": False, "msg": "表格文件不存在"})
    ext = os.path.splitext(sheet)[1].lower()
    if ext not in ALL_EXTS:
        return jsonify({"ok": False, "msg": "不支持的格式：{}（支持 {}）".format(
            ext, " / ".join(ALL_EXTS))})
    if ext == ".xls" and xlrd is None:
        return jsonify({"ok": False, "msg": "读取 .xls 需要 xlrd：pip install xlrd"})
    if ext not in CSV_EXTS and openpyxl is None:
        return jsonify({"ok": False, "msg": "读写 Excel 需要 openpyxl：pip install openpyxl"})

    try:
        t = create_task(mode, sheet, name=(d.get("name") or "").strip())
    except ValueError as e:
        return jsonify({"ok": False, "msg": str(e)})
    except PermissionError:
        return jsonify({"ok": False, "msg": "源表正被占用（可能你在 Excel 里开着它），关掉再试"})
    except Exception as e:
        return jsonify({"ok": False, "msg": "建任务失败：" + str(e)[:150]})
    return jsonify({"ok": True, "id": t.id, "task": task_brief(t)})


@app.route("/api/cancel", methods=["POST"])
def api_cancel():
    d = request.get_json(silent=True) or {}
    tid = d.get("task") or request.args.get("task") or ACTIVE_ID
    t = TASKS.get(tid) if tid else None
    if t is None:
        return jsonify({"ok": False, "msg": "任务不存在"})
    t.cancel["flag"] = True
    if t.mode == "acc":
        t.cancel["event"].set()
    if t.mode == "frame":
        t.cancel["event"].set()
    if t.mode == "crawl":
        t.cancel["event"].set()
        try:
            from frame_core import extractor as _fex
            n = _fex.kill_active_processes()
            if n:
                t.bind()
                log("已终止 %d 个 ffmpeg 进程" % n, "warn")
        except Exception:
            pass
    if t.meta.get("status") == "queued":
        # 还没轮到它，直接标记取消，worker 取到时会跳过
        t.meta["status"] = "cancelled"
        t.meta["message"] = "已取消（未开始）"
        t.state.update({"stage": "cancelled", "message": "已取消（未开始）"})
        _save_meta(t)
    else:
        t.bind()
        log("收到取消请求，正在停止…", "warn")
    return jsonify({"ok": True})


@app.route("/api/open_dir", methods=["POST"])
def api_open_dir():
    d = request.get_json(force=True) or {}
    tid = d.get("task") or request.args.get("task")
    p = d.get("path") or ""
    if not p and tid and tid in TASKS:
        p = TASKS[tid].meta.get("out_dir") or TASKS[tid].root
    if not p:
        p = STATE.get("work_dir") or ""
    if p and os.path.isdir(p):
        try:
            if sys.platform.startswith("win"):
                os.startfile(p)          # noqa
            elif sys.platform == "darwin":
                os.system('open "{}"'.format(p))
            else:
                os.system('xdg-open "{}"'.format(p))
            return jsonify({"ok": True})
        except Exception as e:
            return jsonify({"ok": False, "msg": str(e)})
    return jsonify({"ok": False, "msg": "目录不存在"})


@app.route("/api/download")
def api_download():
    tid = request.args.get("task")
    t = TASKS.get(tid) if tid else None
    p = ""
    if t is not None:
        t.bind()
        p = t.state.get("result_path") or t.meta.get("result_path") or ""
    if not p:
        p = STATE.get("result_path")
    if p and os.path.isfile(p):
        return send_file(p, as_attachment=True)
    return jsonify({"ok": False, "msg": "还没有结果文件"}), 404


@app.route("/api/quit", methods=["POST"])
def api_quit():
    """界面上的「退出程序」。浏览器模式下没有窗口可关，靠它结束进程。"""
    log("收到退出请求，程序即将关闭", "warn")
    _finalize_before_exit()
    threading.Timer(0.4, lambda: os._exit(0)).start()
    return jsonify({"ok": True})


# ---------------- 人工复核 ----------------

@app.route("/api/review")
def api_review():
    """按标签分组的复核清单。

    scope=error（只看需要复核的：核验模式=错例/无法判定/改过的；
                多角色模式=有疑似跨IP角色的/改过的）
    scope=all  （全部，前端按需展开渲染）
    """
    tid = request.args.get("task")
    t = TASKS.get(tid) if tid else None
    if t is not None and not ensure_results(t):
        return jsonify({"ok": False, "msg": "这个任务还没有可看的结果"})
    ok, msg = _review_available()
    if not ok:
        return jsonify({"ok": False, "msg": msg})

    scope = request.args.get("scope") or "all"
    results = LAST["results"]
    row_url = LAST.get("row_url") or {}
    multi = LAST.get("mode") == "multi"

    groups = collections.OrderedDict()
    total = fixed = 0
    for row_no, res in results.items():
        if multi:
            roles = res.get("roles")
            if not roles:
                continue
            label = res.get("label") or "（无标签）"
            ed = _multi_edit(row_no)
            deleted = set(ed["del"])
            items_roles = []
            seen = set()
            for r in roles:
                orig = r.get("name")
                if not orig:
                    continue
                disp = _renamed(label, orig)
                if disp in seen:      # 改名后撞名的只留一个
                    continue
                seen.add(disp)
                items_roles.append({
                    "name": disp, "orig": orig,
                    "pos": r.get("pos", ""), "conf": r.get("conf", ""),
                    "basis": r.get("basis", ""), "in_ip": r.get("in_ip", ""),
                    "removed": orig in deleted,
                    "renamed": disp != orig,
                })
            for nm in ed["add"]:
                nm = (nm or "").strip()
                if nm and nm not in seen:
                    seen.add(nm)
                    items_roles.append({"name": nm, "orig": nm, "pos": "人工补录",
                                        "conf": "", "basis": "", "in_ip": "是",
                                        "removed": False, "added": True})
            changed = _multi_changed(row_no, res)
            has_cross = any(r.get("in_ip") == "否" and not r.get("removed")
                            for r in items_roles)
            total += 1
            if changed:
                fixed += 1
            if scope == "error" and not changed and not has_cross:
                continue
            g = groups.get(label)
            if g is None:
                g = {"label": label, "total": 0, "roles": 0, "cross": 0,
                     "fixed": 0, "items": []}
                groups[label] = g
            g["total"] += 1
            g["roles"] += len([r for r in items_roles if not r.get("removed")])
            g["cross"] += len([r for r in items_roles
                               if r.get("in_ip") == "否" and not r.get("removed")])
            if changed:
                g["fixed"] += 1
            g["items"].append({
                "row": row_no,
                "roles": items_roles,
                "changed": changed,
                "note": res.get("note") or "",
            })
        else:
            ai = res.get("verdict") or ""
            if not ai:
                continue
            human = REVIEW.get(row_no, ai)
            changed = human != ai
            total += 1
            if changed:
                fixed += 1
            if scope == "error" and not changed and ai == "正确":
                continue
            label = res.get("label") or "（无标签）"
            g = groups.get(label)
            if g is None:
                g = {"label": label, "total": 0, "正确": 0, "错例": 0, "无法判定": 0,
                     "fixed": 0, "items": []}
                groups[label] = g
            g["total"] += 1
            g[ai] = g.get(ai, 0) + 1
            if changed:
                g["fixed"] += 1
            g["items"].append({
                "row": row_no,
                "ai": ai,
                "human": human,
                "changed": changed,
                "conf": res.get("conf", ""),
                # 理由只给需要复核的行（占体积最大）
                "reason": ("正确" if ai == "正确" else (res.get("reason") or ""))[:200],
                "note": res.get("note") or "",
            })

    out = list(groups.values())
    if multi:
        out.sort(key=lambda g: (-g["cross"], -g["fixed"], -g["total"]))
    else:
        out.sort(key=lambda g: (-g["错例"], -g["无法判定"], -g["total"]))
    for g in out:
        g["items"].sort(key=lambda it: it["row"])

    return jsonify({
        "ok": True,
        "total": total,
        "fixed": fixed,
        "scope": scope,
        "finalized": bool(LAST.get("finalized")),
        "verdicts": list(VERDICTS),
        "groups": out,
        "has_url": len(row_url),
        "mode": "multi" if multi else "verify",
        # 界面拿这个编号拼图片地址，保证换表之后不会命中上一次的浏览器缓存
        "token": LAST.get("token", ""),
    })


@app.route("/api/review_mark", methods=["POST"])
def api_review_mark():
    """记下一次人工纠错（本工具只有多角色打标这一种形态）。

    {row, op, name[, to]}
      op=remove   删掉某个 AI 标的角色（name 传 AI 原名）
      op=restore  恢复被删的角色（name 传 AI 原名）
      op=add      补录一个角色（name 传新名字）
      op=rename   改某个 AI 标的名字（name 传 AI 原名，to 传新名字）
                  —— 作用于该行「初始标签」下的所有图，不只是这一行
    """
    d = request.get_json(force=True) or {}
    tid = d.get("task")
    t = TASKS.get(tid) if tid else None
    if t is not None and not ensure_results(t):
        return jsonify({"ok": False, "msg": "这个任务还没有可看的结果"})
    ok, msg = _review_available()
    if not ok:
        return jsonify({"ok": False, "msg": msg})
    try:
        row = int(d.get("row"))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "msg": "行号不对"})
    results = LAST.get("results") or {}
    if row not in results:
        return jsonify({"ok": False, "msg": "这一行不在本次结果里"})

    res = results[row]

    # 核验模式的「人工纠错」：直接记一个判定。
    # 之前这里只写了多角色的增删/改名，判定请求被当成非法操作退回，
    # 前端只在本地改了颜色，一刷新/写入就全变回 AI 判定（用户踩到的就是这个）。
    v = str(d.get("verdict") or "").strip()
    if v:
        if v not in VERDICTS:
            return jsonify({"ok": False, "msg": "判定只能是 正确 / 错例 / 无法判定"})
        if LAST.get("mode") == "multi":
            return jsonify({"ok": False, "msg": "多角色任务用增删 / 改名纠错，没有判定选项"})
        with LOCK:
            REVIEW[row] = v
        _save_mark(row, v)
        _t, fixed = _review_stats()
        return jsonify({"ok": True, "fixed": fixed})

    roles = res.get("roles") or []
    if not roles:
        return jsonify({"ok": False, "msg": "这一行没有识别结果"})
    label = res.get("label") or ""
    op = str(d.get("op") or "")
    nm = str(d.get("name") or "").strip()
    if op not in ("remove", "restore", "add", "rename") or not nm:
        return jsonify({"ok": False, "msg": "参数不对"})

    ai_names = [r.get("name") for r in roles]
    ed = _multi_edit(row)

    if op == "rename":
        to = str(d.get("to") or "").strip()
        if not to:
            return jsonify({"ok": False, "msg": "新名字不能为空"})
        if nm not in ai_names:
            return jsonify({"ok": False, "msg": "这个角色不在 AI 的识别结果里"})
        cur_disp = _renamed(label, nm)
        if to == cur_disp:
            return jsonify({"ok": True, "fixed": _review_stats()[1], "affected": 0})
        # 改完不能和这一行里其它角色撞名
        others = {_renamed(label, x) for x in ai_names if x != nm}
        others |= set(ed["add"]) - {nm}
        if to in others:
            return jsonify({"ok": False, "msg": "「%s」在这一行里已经有了" % to})
        with LOCK:
            if to == nm:
                RENAMES.pop((label, nm), None)      # 改回原名 = 撤销改名
            else:
                RENAMES[(label, nm)] = to
        _save_mark(row, {"op": "rename", "label": label, "name": nm, "to": to})
        # 影响面：同一初始标签下有多少张图带这个角色
        affected = sum(1 for r_ in results.values()
                       if (r_.get("label") or "") == label
                       and any(x.get("name") == nm for x in (r_.get("roles") or [])))
        _t, fixed = _review_stats()
        return jsonify({"ok": True, "fixed": fixed, "affected": affected})

    if op in ("remove", "restore"):
        if nm not in ai_names:
            return jsonify({"ok": False, "msg": "这个角色不在 AI 的识别结果里"})
    else:   # add
        cur = [r.get("name") for r in _effective_roles(row, res)]
        if nm in cur:
            return jsonify({"ok": False, "msg": "这个角色已经在列表里了"})

    if op == "remove":
        if nm not in ed["del"]:
            ed["del"].append(nm)
        if nm in ed["add"]:
            ed["add"].remove(nm)
    elif op == "restore":
        if nm in ed["del"]:
            ed["del"].remove(nm)
    else:
        if nm not in ed["add"]:
            ed["add"].append(nm)
    with LOCK:
        REVIEW[row] = ed
    _save_mark(row, {"op": op, "name": nm})
    _t, fixed = _review_stats()
    return jsonify({"ok": True, "fixed": fixed})


def _serve_image_cached(row, cache, lock, sema, cache_max, edge, timeout):
    """复核界面取图用：先查内存缓存，没有就现下。返回 (响应, 状态码, 原图尺寸)

    缓存键用**图片 URL**（不是行号），这样同一张图在任何行上都复用，
    换了表格也不会把上一次的图端出来。
    """
    url = (LAST.get("row_url") or {}).get(row)
    if not url:
        return jsonify({"ok": False, "msg": "这一行没有图片 URL"}), 404, None

    key = hashlib.md5(url.encode("utf-8")).hexdigest()
    with lock:
        hit = cache.get(key)
        if hit is not None:
            cache.move_to_end(key)
    if hit is not None:
        data, size = hit
    else:
        with sema:
            with lock:
                hit = cache.get(key)
            if hit is not None:
                data, size = hit
            else:
                data, size, err = fetch_image_sized(url, timeout=timeout, max_edge=edge)
                if data is None:
                    return jsonify({"ok": False, "msg": err or "图片取不到"}), 404, None
                with lock:
                    cache[key] = (data, size)
                    while len(cache) > cache_max:
                        cache.popitem(last=False)

    resp = send_file(io.BytesIO(data), mimetype="image/jpeg")
    resp.headers["Cache-Control"] = "public, max-age=3600"
    if size:
        resp.headers["X-Image-Size"] = "%dx%d" % size
    return resp, 200, size


@app.route("/api/thumb")
def api_thumb():
    """复核界面用的缩略图（360px）。

    图片本来是不落盘的，所以这里按需重新下载一次、在内存里缩成小图返回。
    只缓存最近 THUMB_MAX 张，不写任何文件。
    """
    try:
        row = int(request.args.get("row") or 0)
    except (TypeError, ValueError):
        row = 0
    resp, code, _size = _serve_image_cached(
        row, THUMB_CACHE, THUMB_LOCK, THUMB_SEMA, THUMB_MAX, 360, 30)
    if code != 200:
        return resp, code
    return resp


@app.route("/api/preview")
def api_preview():
    """鼠标悬停在缩略图上时显示的放大图（长边 1400px）。

    用来核对细节：缩略图是 cover 裁剪过的，看不清；这张是 contain 完整的。
    """
    try:
        row = int(request.args.get("row") or 0)
    except (TypeError, ValueError):
        row = 0
    resp, code, _size = _serve_image_cached(
        row, PREVIEW_CACHE, PREVIEW_LOCK, PREVIEW_SEMA,
        PREVIEW_MAX, PREVIEW_EDGE, 30)
    if code != 200:
        return resp, code
    return resp


@app.route("/api/full")
def api_full():
    """真正的原始尺寸（不缩放），点缩略图时在新窗口打开用。"""
    try:
        row = int(request.args.get("row") or 0)
    except (TypeError, ValueError):
        row = 0
    # 不走缓存：原图可能几 MB，缓存它没意义
    url = (LAST.get("row_url") or {}).get(row)
    if not url:
        return jsonify({"ok": False, "msg": "这一行没有图片 URL"}), 404
    data, size, err = fetch_image_sized(url, timeout=60, max_edge=0)
    if data is None:
        return jsonify({"ok": False, "msg": err or "图片取不到"}), 404
    resp = send_file(io.BytesIO(data), mimetype="image/jpeg")
    resp.headers["Cache-Control"] = "private, max-age=600"
    if size:
        resp.headers["X-Image-Size"] = "%dx%d" % size
    return resp


@app.route("/api/finalize", methods=["POST"])
def api_finalize():
    """纠错完成：把人工纠错写进结果表格，并追加「最终结果」「人工纠错」两列"""
    d = request.get_json(silent=True) or {}
    tid = d.get("task") or request.args.get("task")
    t = TASKS.get(tid) if tid else None
    if t is not None and not ensure_results(t):
        return jsonify({"ok": False, "msg": "这个任务还没有可看的结果"})
    ok, msg = _review_available()
    if not ok:
        return jsonify({"ok": False, "msg": msg})
    if _job_busy():
        return jsonify({"ok": False,
                        "msg": "任务还在跑，等它跑完（或先取消）再点纠错完成"})
    ok, stats, err = _apply_review()
    if not ok:
        return jsonify({"ok": False, "msg": err})
    LAST["finalized"] = True
    with LOCK:
        STATE["finalized"] = True
        STATE["result_path"] = LAST["out_path"]
    t = TASKS.get(ACTIVE_ID) or (TASKS.get(tid) if tid else None)
    if t is None:
        t = getattr(_LOCAL, "task", None)
    if t is not None:
        t.meta["finalized"] = True
        _sync_meta(t)
        _save_meta(t)
    if LAST.get("mode") == "multi":
        log("人工纠错已写入结果表格：保留 AI 识别角色 {} 行，采用人工增删/改名 {} 行".format(
            stats.get("keep", 0), stats.get("fixed", 0)))
    else:
        log("人工纠错已写入结果表格：保留 AI 结果 {} 行，采用人工纠错 {} 行".format(
            stats.get("keep", 0), stats.get("fixed", 0)))
    return jsonify({"ok": True, "stats": stats, "path": LAST["out_path"]})


# ============================================================
# 启动（打包成 exe 后双击运行，这一节负责在没有控制台的情况下也能用）
# ============================================================

LOG_FILE = None


def _ensure_stdio():
    """PyInstaller --windowed 打包后 sys.stdout/stderr 是 None，
    任何 print 都会抛 AttributeError 把程序搞崩。这里重定向到日志文件。"""
    global LOG_FILE
    if sys.stdout is not None and sys.stderr is not None:
        return
    for d in (_app_home(), tempfile.gettempdir()):
        try:
            p = os.path.join(d, "版权IP数据飞轮-启动日志.txt")
            f = open(p, "a", encoding="utf-8", buffering=1)
        except Exception:
            continue
        LOG_FILE = p
        sys.stdout = f
        sys.stderr = f
        return


def _alert(title, msg):
    """无控制台时用系统弹窗报错，不然用户什么都看不到。"""
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, str(msg), str(title), 0x10)
    except Exception:
        pass


def _find_free_port(start):
    """8765 被占用时往后找一个能用的端口，避免启动即失败。"""
    for p in range(start, start + 30):
        s = socket.socket()
        try:
            s.bind(("127.0.0.1", p))
            return p
        except OSError:
            continue
        finally:
            s.close()
    return start


def _find_edge():
    """找 Edge 可执行文件，用它的 --app 模式开一个没有地址栏的窗口
    （外观和独立桌面程序几乎一样，且不依赖 pywebview / WebView2）。"""
    cands = []
    for env in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        base = os.environ.get(env)
        if base:
            cands.append(os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe"))
    cands.append(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
    cands.append(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe")
    for p in cands:
        if os.path.isfile(p):
            return p
    return None


def _open_ui(url):
    """打开界面。返回：
        'closed' —— pywebview 原生窗口，窗口关掉就已经返回了，可以直接退出
        'opened' —— 已经打开了一个界面（Edge 应用窗口 或 系统浏览器）
        'failed' —— 没能打开界面
    """
    # 1) 有 pywebview 就开原生窗口（只有开发环境会走到，打包时已排除）
    try:
        import webview
        webview.create_window("版权 IP 数据飞轮", url, width=1380, height=900,
                              min_size=(900, 700))
        webview.start()
        return "closed"
    except Exception as e:
        print("pywebview 不可用（{}），改用应用窗口模式".format(str(e)[:100]))

    # 2) Edge 的 --app 模式：无地址栏、无标签页，看起来就是个独立软件。
    #
    #    注意：Edge 已经开着的时候，这个 msedge.exe 会把命令转交给已有进程，
    #    然后自己 0.2 秒就退出了。所以**绝不能**拿这个进程的死活当程序的生命周期
    #    （之前就是这么写的，导致窗口一弹出来程序就自杀了）。
    edge = _find_edge()
    if edge:
        try:
            subprocess.Popen([edge, "--app=" + url,
                              "--window-size=1180,880",
                              "--window-position=90,60"])
            print("已用 Edge 应用窗口打开：" + url)
            return "opened"
        except Exception as e:
            print("Edge 应用模式启动失败：{}".format(str(e)[:100]))

    # 3) 最后退回系统默认浏览器
    try:
        webbrowser.open(url)
        print("已用系统默认浏览器打开：" + url)
        return "opened"
    except Exception as e:
        print("打开浏览器失败：{}".format(str(e)[:100]))
        return "failed"


# 界面开着时前端会不停请求 /api/status 当心跳。超过这个秒数没动静就认为界面没了。
# 正常关窗口是靠前端的告别信号（几秒内就退），这个超时只是兜底（比如页面崩了、
# 进程被强杀）。所以留得很宽——浏览器会把后台/最小化窗口的定时器限流到大约每分钟一次。
# 界面多久没心跳才认定"人走了、界面也没了"。
# 这个值只做兜底（浏览器崩溃没发出关闭信号的情况）——正常关窗口会发 bye，
# 6 秒后就退出，不靠它。原来设 180 秒，用户切去别的软件三分钟回来软件就没了。
UI_IDLE_LIMIT = 1800
# 界面一直连不上时的两级兜底：先用默认浏览器再开一次，再不行就弹窗报地址
UI_RETRY_OPEN = 30          # 第几秒换默认浏览器再试一次
UI_GIVE_UP = 90             # 第几秒弹窗把地址告诉用户
UI_ABANDON = 300            # 弹窗之后再等这么久还没人连上来，就放弃退出


def _serve_until_idle(url):
    """服务常驻，直到界面被关掉。

    不能等 Edge 进程退出（它会立刻把活儿转交给已有进程然后自己退掉），
    所以改成看前端心跳：没心跳 = 界面关了 = 程序退出。
    """
    t_start = time.time()
    retried = False
    warned = False
    prev_tick = time.time()
    while True:
        time.sleep(2)
        now_tick = time.time()
        gap = now_tick - prev_tick
        prev_tick = now_tick
        # 这一跳远超 2 秒，说明整台机器睡过 / 进程被挂起过。
        # 醒来时 last_seen 还停在睡前，不能当成"用户关了界面"，否则一唤醒就自杀。
        if gap > 120:
            UISTATE["last_seen"] = now_tick
            print("检测到系统休眠/挂起约 %d 秒，已重置心跳，程序继续运行。" % int(gap))
            continue
        seen = UISTATE.get("last_seen") or 0
        bye = UISTATE.get("bye_at") or 0
        # 正在跑、或还有排在队里的任务 → 绝不退出
        busy = bool(ACTIVE_ID) or not QUEUE.empty()
        now = time.time()

        # 有任务在跑就绝不退出，免得跑到一半被关了
        if busy:
            continue

        # 有还没写进表格的人工纠错时，多给一点时间再退
        # （不然用户刚改完就关窗口，纠错白改了）；真退出前会自动写入
        _t, fixed = _review_stats()
        pending = fixed > 0 and not LAST.get("finalized")
        idle_limit = 900 if pending else UI_IDLE_LIMIT
        bye_limit = 25 if pending else 6

        # 界面明确说了"我关了"，且之后没有新心跳（刷新页面会重新心跳，就撤销）
        if bye and seen <= bye and now - bye > bye_limit:
            print("界面已关闭，程序退出。")
            _finalize_before_exit()
            return

        if seen <= 0:
            # 第一级兜底：界面迟迟没连上，换系统默认浏览器再开一次
            if not retried and now - t_start > UI_RETRY_OPEN:
                retried = True
                print("界面 {} 秒没连上，改用系统默认浏览器再打开一次。".format(UI_RETRY_OPEN))
                try:
                    webbrowser.open(url)
                except Exception as e:
                    print("调默认浏览器也失败了：{}".format(str(e)[:100]))

            # 第二级兜底：还是连不上，弹窗直接把地址给用户，
            # 否则用户只看到"双击了没反应"，完全不知道发生了什么
            if not warned and now - t_start > UI_GIVE_UP:
                warned = True
                _alert("界面没能自动打开",
                       "程序已经在运行，但界面一直没连上来。\n\n"
                       "请手动复制下面这个地址，用浏览器打开：\n\n" + url +
                       "\n\n（界面一打开就会自动接管；关掉浏览器约 3 分钟后程序自动退出）")

            if now - t_start > UI_GIVE_UP + UI_ABANDON:
                print("界面一直没连上来，程序退出。")
                _finalize_before_exit()
                return
        elif now - seen > idle_limit:
            print("界面 {} 秒没有心跳，程序退出。".format(int(now - seen)))
            _finalize_before_exit()
            return


def _main():
    port = _find_free_port(PORT)
    url = "http://127.0.0.1:{}".format(port)

    # 把磁盘上的历史任务读回来（上次没跑完的标成「中断」，结果仍然可看）
    load_all_tasks()
    _ensure_worker()

    print("=" * 62)
    print("版权 IP 数据飞轮")
    print("  引擎脚本 :", _ENGINE_PATH or "【未找到 train_gpt_class_ip_verify.py】")
    print("  Pillow   :", "OK" if Image else "缺失（无法处理图片）")
    print("  openpyxl :", "OK" if openpyxl else "缺失（无法读写 xlsx）")
    print("  xlrd     :", "OK" if xlrd else "缺失（无法读 .xls）")
    print("  支持格式 : .xlsx / .xlsm / .xls / .csv / .txt")
    print("  历史任务 :", len(TASKS), "个")
    print("  结果根目录:", _task_root())
    print("  地址     :", url)
    print("=" * 62)

    threading.Thread(
        target=lambda: app.run(host="127.0.0.1", port=port, debug=False,
                               use_reloader=False, threaded=True),
        daemon=True).start()
    time.sleep(1.2)

    # 设了 APP_NO_UI=1 就只起服务、不开界面（排查问题 / 当本地服务用时）
    if os.environ.get("APP_NO_UI") == "1":
        print("APP_NO_UI=1，只启动服务、不打开界面。")
        while True:
            time.sleep(3600)

    state = _open_ui(url)
    if state == "closed":
        return                                   # pywebview 原生窗口被关掉 → 退出
    if state == "failed":
        _alert("没能打开界面",
               "程序已经在运行，但没有打开窗口。\n\n"
               "你可以自己用浏览器访问这个地址：\n" + url +
               "\n\n（关掉浏览器后程序会在约 1 分半后自动退出）")

    # Edge 应用窗口 / 浏览器：靠前端心跳判断界面是否还开着
    _serve_until_idle(url)


def main():
    _ensure_stdio()
    try:
        _main()
    except Exception:
        tb = traceback.format_exc()
        print(tb)
        _alert("版权 IP 数据飞轮 · 启动失败",
               tb[-1500:] + (("\n\n完整日志：" + LOG_FILE) if LOG_FILE else ""))
        sys.exit(1)


# ============================================================
# 第三类任务：视频截帧（mode = "frame"）
#
# 与核验 / 标注共用：新建入口、串行队列、任务目录、历史列表、取消。
# 另走一条独立链路：输入是「标签名 Tab 视频链接」的纯文本清单，
# 执行靠 yt-dlp + ffmpeg 长时间跑，产物是一堆 jpg + 一张产出清单表。
#   · 相同标签名全局归为一组，图片进以标签名命名的同一个文件夹
#   · 并发固定 1，一个链接跑完再下一个
#   · 每个链接记一条断点；已完成 / 截到一半的续跑时跳过，不补跑
# ============================================================

FRAME_STATE_NAME = "截帧状态.jsonl"
FRAME_MANIFEST_NAME = "产出清单表.xlsx"
FRAME_MAX_ROWS = 50
FRAME_INVALID = re.compile(r'[\\/:*?"<>|]')
FRAME_STATUS_CN = {
    "done": "已完成", "partial": "截到一半", "failed": "失败",
    "running": "进行中", "pending": "未开始", "cancelled": "已取消",
}


def frame_sanitize(name):
    """标签名做文件夹名：半角非法字符换掉，全角「：」保留。"""
    s = FRAME_INVALID.sub("_", str(name or "").strip()).rstrip(". ")
    return s or "未命名"


def frame_parse_text(text):
    """文本框内容 -> ([(标签, 链接)], 格式不对的行号)。一行必须正好两段。"""
    rows, bad = [], []
    for i, raw in enumerate(str(text or "").split("\n"), 1):
        line = raw.rstrip("\r")
        if not line.strip():
            continue
        parts = line.split("\t")
        label = (parts[0] or "").strip() if parts else ""
        url = (parts[1] or "").strip() if len(parts) > 1 else ""
        if len(parts) != 2 or not label or not url:
            bad.append(i)
            continue
        rows.append((label, url))
    return rows, bad


def frame_groups(rows):
    g = collections.OrderedDict()
    for label, url in rows:
        g.setdefault(label, []).append(url)
    return g


def frame_key(label, idx, url):
    return hashlib.md5(("%s\t%d\t%s" % (label, idx, url)).encode("utf-8")).hexdigest()


def frame_state_load(out_dir):
    """断点文件是 jsonl，后写的覆盖先写的，所以每条都是该链接的最新状态。"""
    st, p = {}, os.path.join(out_dir, FRAME_STATE_NAME)
    if not os.path.isfile(p):
        return st
    try:
        with open(p, "r", encoding="utf-8") as f:
            for line in f:
                try:
                    d = json.loads(line)
                    if d.get("key"):
                        st[d["key"]] = d
                except Exception:
                    continue
    except Exception:
        pass
    return st


def frame_state_append(out_dir, rec):
    try:
        with open(os.path.join(out_dir, FRAME_STATE_NAME), "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception as e:
        log("截帧状态写不进去：%s" % str(e)[:100], "err")


def frame_count_files(folder, prefix):
    try:
        return sum(1 for n in os.listdir(folder)
                   if n.startswith(prefix + "_") and n.lower().endswith(".jpg"))
    except Exception:
        return 0


def frame_clean_files(folder, prefix):
    """重跑一个链接前，清掉它上次留下的半套图，避免新旧帧混在一起。"""
    try:
        for n in os.listdir(folder):
            if n.startswith(prefix + "_") and n.lower().endswith(".jpg"):
                try:
                    os.remove(os.path.join(folder, n))
                except Exception:
                    pass
    except Exception:
        pass


def frame_fmt_time(sec):
    sec = max(0, int(sec or 0))
    return "%02d:%02d:%02d" % (sec // 3600, (sec % 3600) // 60, sec % 60)


def frame_interval_of(t):
    try:
        return max(1.0, min(3600.0, float(t.meta.get("frame_interval")
                                           or CONFIG.get("frame_interval") or 10)))
    except (TypeError, ValueError):
        return 10.0


def frame_task_rows(t):
    p = t.meta.get("source") or ""
    if not os.path.isfile(p):
        return []
    try:
        with open(p, "r", encoding="utf-8-sig") as f:
            text = f.read()
    except Exception:
        return []
    rows, _bad = frame_parse_text(text)
    return rows


def frame_manifest_rows(out_dir, rows):
    """按磁盘上真实存在的 jpg 统计帧数，人工纠错删图后会自动同步。"""
    st = frame_state_load(out_dir)
    out = []
    for label, urls in frame_groups(rows).items():
        folder = frame_sanitize(label)
        for idx, url in enumerate(urls, 1):
            rec = st.get(frame_key(label, idx, url)) or {}
            sk = rec.get("status") or "pending"
            out.append({
                "label": label, "url": url,
                "frames": frame_count_files(os.path.join(out_dir, folder), "v%d" % idx),
                "status": FRAME_STATUS_CN.get(sk, sk),
                "status_key": sk,
                "folder": folder + "/",
                "index": idx,
            })
    return out


def frame_write_manifest(out_dir, rows, task=None):
    """清单表随任务自动生成在输出文件夹里，不需要额外点下载。"""
    data = frame_manifest_rows(out_dir, rows)
    p = os.path.join(out_dir, FRAME_MANIFEST_NAME)
    try:
        if openpyxl is None:
            p = os.path.splitext(p)[0] + ".csv"
            with open(p, "w", encoding="utf-8-sig", newline="") as f:
                w = csv.writer(f)
                w.writerow(["标签名称", "视频链接", "帧数", "状态", "输出文件夹"])
                for d in data:
                    w.writerow([d["label"], d["url"], d["frames"], d["status"], d["folder"]])
        else:
            from openpyxl.utils import get_column_letter
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = "产出清单"
            ws.append(["标签名称", "视频链接", "帧数", "状态", "输出文件夹"])
            for d in data:
                ws.append([d["label"], d["url"], d["frames"], d["status"], d["folder"]])
            for i, w in enumerate([42, 62, 10, 14, 34], 1):
                ws.column_dimensions[get_column_letter(i)].width = w
            for c in ws[1]:
                c.font = Font(bold=True)
            wb.save(p)
        if task is not None:
            task.meta["result_path"] = p
            task.state["result_path"] = p
    except Exception as e:
        log("产出清单表写入失败：%s" % str(e)[:120], "err")
        return ""
    return p


def run_frame_job(t):
    """串行截帧主循环。在队列 worker 线程里跑，STATE 已绑定到本任务。"""
    from pathlib import Path
    from frame_core import deps, extractor
    from frame_core.errors import Cancelled

    out_dir = t.meta["out_dir"]
    rows = frame_task_rows(t)
    interval = frame_interval_of(t)
    groups = frame_groups(rows)
    ev = t.cancel["event"]
    ev.clear()
    t.cancel["flag"] = False

    set_state(stage="annotating", message="准备截帧…", total=len(rows),
              done=0, ok=0, err=0, resumed=0, labels_total=len(groups),
              labels_done=0, label_stats={},
              summary={"产出帧数": 0, "失败链接": 0, "标签组": len(groups)})
    if not rows:
        set_state(stage="done", message="清单是空的，没有要截的链接")
        frame_write_manifest(out_dir, rows, t)
        return

    ffmpeg = deps.find_ffmpeg()
    if not ffmpeg:
        set_state(stage="error", message="找不到 ffmpeg.exe，截帧任务无法运行")
        log("找不到 ffmpeg.exe，请把 ffmpeg.exe 放到程序目录（或设置 ffmpeg 路径）", "err")
        frame_write_manifest(out_dir, rows, t)
        return
    ffprobe = deps.find_ffprobe()
    deps.init_ssl_certs()

    cookies = str(CONFIG.get("frame_cookies") or t.meta.get("frame_cookies") or "").strip()
    if cookies and not os.path.isfile(cookies):
        log("cookies 文件不存在，已忽略：%s" % cookies, "warn")
        cookies = ""
    extractor.set_cookies_path(cookies or None)

    state = frame_state_load(out_dir)
    label_stats = {}
    skipped = done = ok = err = frames_total = 0

    def _sync(cur_msg=None):
        kw = {"done": done, "ok": ok, "err": err, "resumed": skipped,
              "label_stats": dict(label_stats),
              "summary": {"产出帧数": frames_total, "失败链接": err,
                          "标签组": len(groups)}}
        if cur_msg:
            kw["message"] = cur_msg
        set_state(**kw)

    try:
        for label, urls in groups.items():
            folder = os.path.join(out_dir, frame_sanitize(label))
            try:
                os.makedirs(folder, exist_ok=True)
            except Exception as e:
                log("建文件夹失败 %s：%s" % (label, str(e)[:100]), "err")
            ls = {"total": len(urls), "done": 0, "frames": 0, "st": "进行中"}
            label_stats[label] = ls

            for idx, url in enumerate(urls, 1):
                if ev.is_set() or cancelled():
                    set_state(stage="cancelled", message="已取消，已产出的图片都保留",
                              label_stats=dict(label_stats))
                    return
                key = frame_key(label, idx, url)
                prefix = "v%d" % idx
                prev = state.get(key) or {}
                n_before = frame_count_files(folder, prefix)
                if prev.get("status") in ("done", "partial"):
                    skipped += 1
                    done += 1
                    ls["done"] += 1
                    ls["frames"] += n_before
                    frames_total += n_before
                    if n_before:
                        ok += 1
                    log("跳过已处理链接：%s · 第 %d 个（%s，%d 帧）"
                        % (label, idx, FRAME_STATUS_CN.get(prev.get("status"), ""), n_before))
                    _sync()
                    continue

                frame_clean_files(folder, prefix)
                frame_state_append(out_dir, {
                    "key": key, "label": label, "url": url, "idx": idx,
                    "status": "running", "frames": 0,
                    "ts": time.strftime("%Y-%m-%d %H:%M:%S")})
                set_state(message="正在截帧：%s · 第 %d 个链接" % (label, idx),
                          label_stats=dict(label_stats))
                log("开始：%s · %s" % (label, url[:110]))
                n, status = 0, "failed"
                try:
                    stream = extractor.resolve_stream(url, cookies_path=cookies or None)
                    duration = stream.duration
                    if not duration:
                        duration = extractor.probe_duration(
                            ffprobe, stream, ffmpeg_path=ffmpeg)

                    def _fprog(_count, _out_time):
                        pass                # 帧数以最终落盘文件数为准

                    def _fstat(msg):
                        log("[%s · v%d] %s" % (label[:24], idx, msg))

                    extractor.extract_frames_smart(
                        stream=stream, original_url=url, out_dir=Path(folder),
                        prefix=prefix, interval=interval, ffmpeg_path=ffmpeg,
                        duration=duration, cancel_event=ev,
                        frame_progress_cb=_fprog, status_cb=_fstat)
                    n = frame_count_files(folder, prefix)
                    status = "done" if n else "failed"
                    if n:
                        ok += 1
                        log("完成：%s · 第 %d 个链接，%d 帧" % (label, idx, n), "ok")
                    else:
                        err += 1
                        log("失败：没有产出图片 %s · 第 %d 个链接" % (label, idx), "err")
                except Cancelled:
                    n = frame_count_files(folder, prefix)
                    status = "partial" if n else "failed"
                    frame_state_append(out_dir, {
                        "key": key, "label": label, "url": url, "idx": idx,
                        "status": status, "frames": n,
                        "ts": time.strftime("%Y-%m-%d %H:%M:%S")})
                    set_state(stage="cancelled", message="已取消，已产出的图片都保留")
                    raise InterruptedError()
                except Exception as e:
                    n = frame_count_files(folder, prefix)
                    status = "partial" if n else "failed"
                    err += 1
                    log("失败：%s · 第 %d 个链接：%s" % (label, idx, str(e)[:160]), "err")
                    if n:
                        log("保留 %d 张半套图片，续跑会跳过这个链接" % n, "warn")
                finally:
                    frame_state_append(out_dir, {
                        "key": key, "label": label, "url": url, "idx": idx,
                        "status": status, "frames": n,
                        "ts": time.strftime("%Y-%m-%d %H:%M:%S")})
                    done += 1
                    ls["done"] += 1
                    ls["frames"] += n
                    frames_total += n
                    _sync()

            ls["st"] = "已完成"
            set_state(labels_done=sum(1 for v in label_stats.values()
                                      if v.get("st") == "已完成"),
                      label_stats=dict(label_stats))

        set_state(stage="done", message="截帧完成：共 %d 张图片" % frames_total)
        log("全部完成：%d 个链接、%d 张图片，跳过 %d 个已处理链接"
            % (done, frames_total, skipped), "ok")
    finally:
        frame_write_manifest(out_dir, rows, t)


# ---------------- 视频截帧：表格导入 / 图片墙 / 纠错 / 导出 ----------------

def _frame_task():
    tid = (request.args.get("task") or request.headers.get("X-Task-Id")
           or request.form.get("task") or "")
    if not tid and request.is_json:
        # 批量删除是 POST JSON，任务编号放在 body 里
        try:
            tid = (request.get_json(silent=True) or {}).get("task") or ""
        except Exception:
            pass
    if tid:
        try:
            tid = unquote(tid)
        except Exception:
            pass
    return TASKS.get(tid)


def frame_read_table(path):
    """把表格读成 ['标签名\\t链接', ...]，只认「标签名称」「视频链接」两列。"""
    ext = os.path.splitext(path)[1].lower()
    table = []
    if ext in (".csv", ".txt"):
        delim = "\t" if ext == ".txt" else ","
        last = None
        for enc in CSV_ENCODINGS:
            try:
                with open(path, "r", encoding=enc, newline="") as f:
                    table = [list(r) for r in csv.reader(f, delimiter=delim)]
                break
            except UnicodeDecodeError as e:
                last = e
        if not table and last:
            raise RuntimeError("表格编码认不出来：%s" % last)
    elif ext in (".xlsx", ".xlsm"):
        if openpyxl is None:
            raise RuntimeError("读 Excel 需要 openpyxl")
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        table = [list(r) for r in wb.active.iter_rows(values_only=True)]
        wb.close()
    elif ext == ".xls":
        if xlrd is None:
            raise RuntimeError("读 .xls 需要 xlrd")
        bk = xlrd.open_workbook(path)
        sh = bk.sheet_by_index(0)
        table = [[sh.cell_value(r, c) for c in range(sh.ncols)]
                 for r in range(sh.nrows)]
    else:
        raise RuntimeError("不支持的格式：%s" % (ext or "(无扩展名)"))

    head = [str(c or "").strip() for c in (table[0] if table else [])]
    has_head = ("标签名称" in head or "视频链接" in head)
    li = head.index("标签名称") if "标签名称" in head else 0
    ui = head.index("视频链接") if "视频链接" in head else 1
    lines = []
    for r in table[1 if has_head else 0:]:
        label = str(r[li] if li < len(r) and r[li] is not None else "").strip()
        url = str(r[ui] if ui < len(r) and r[ui] is not None else "").strip()
        if label or url:
            lines.append(label + "\t" + url)
    return lines


@app.route("/api/frame/inspect", methods=["POST"])
def api_frame_inspect():
    d = request.get_json(force=True) or {}
    path = (d.get("path") or "").strip().strip('"')
    if not path or not os.path.isfile(path):
        return jsonify({"ok": False, "msg": "文件不存在：" + path})
    try:
        lines = frame_read_table(path)
    except Exception as e:
        return jsonify({"ok": False, "msg": str(e)})
    return jsonify({"ok": True, "name": os.path.basename(path),
                    "lines": lines, "total": len(lines)})


def frame_safe_file(t, rel):
    """只允许读 / 删本任务输出目录里的 jpg，挡住 ../ 之类的越界路径。"""
    if t is None:
        return None
    root = os.path.realpath(t.meta.get("out_dir") or "")
    rel = str(rel or "").replace("\\", "/").lstrip("/")
    p = os.path.realpath(os.path.join(root, rel))
    if not root or not (p.startswith(root + os.sep)):
        return None
    if not p.lower().endswith(".jpg") or not os.path.isfile(p):
        return None
    return p


def frame_wall_groups(t):
    out_dir = t.meta.get("out_dir") or ""
    if not os.path.isdir(out_dir):
        return [], 0
    rows = frame_task_rows(t)
    groups = frame_groups(rows)
    folder_label = {frame_sanitize(k): k for k in groups}
    interval = frame_interval_of(t)
    out = []
    try:
        names = sorted(os.listdir(out_dir))
    except Exception:
        return [], 0
    for dname in names:
        dpath = os.path.join(out_dir, dname)
        if not os.path.isdir(dpath):
            continue
        label = folder_label.get(dname, dname)
        urls = groups.get(label, [])
        items = []
        try:
            files = sorted(n for n in os.listdir(dpath) if n.lower().endswith(".jpg"))
        except Exception:
            files = []
        for fn in files:
            m = re.match(r"v(\d+)_(\d+)\.jpg$", fn, re.I)
            idx = int(m.group(1)) if m else 1
            seq = int(m.group(2)) if m else 1
            rel = dname + "/" + fn
            try:
                size = os.path.getsize(os.path.join(dpath, fn))
            except Exception:
                size = 0
            items.append({
                "id": rel, "name": fn, "path": rel,
                "t": frame_fmt_time((seq - 1) * interval),
                "url": urls[idx - 1] if 0 < idx <= len(urls) else "",
                "folder": dname + "/", "label": label, "size": size,
            })
        if items:
            out.append({"label": label, "folder": dname + "/", "items": items})
    return out, sum(len(g["items"]) for g in out)


@app.route("/api/frame/wall")
def api_frame_wall():
    t = _frame_task()
    if t is None:
        return jsonify({"ok": False, "msg": "任务不存在"})
    if t.mode != "frame":
        return jsonify({"ok": False, "msg": "这不是视频截帧任务"})
    groups, total = frame_wall_groups(t)
    return jsonify({"ok": True, "groups": groups, "total": total,
                    "interval": frame_interval_of(t),
                    "out_dir": t.meta.get("out_dir") or ""})


@app.route("/api/frame/thumb")
def api_frame_thumb():
    t = _frame_task()
    p = frame_safe_file(t, request.args.get("file"))
    if not p:
        return "", 404
    if Image is not None:
        try:
            # 同 crawl：with 打开 + copy，避免 PIL 握着句柄导致文件删不掉
            with Image.open(p) as im:
                im.thumbnail((420, 300))
                if im.mode not in ("RGB", "L"):
                    im = im.convert("RGB")
                im = im.copy()
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=78)
            buf.seek(0)
            return send_file(buf, mimetype="image/jpeg")
        except Exception:
            pass
    return send_file(p)


@app.route("/api/frame/full")
def api_frame_full():
    t = _frame_task()
    p = frame_safe_file(t, request.args.get("file"))
    if not p:
        return "", 404
    return send_file(p)


@app.route("/api/frame/delete", methods=["POST"])
def api_frame_delete():
    t = _frame_task()
    if t is None or t.mode != "frame":
        return jsonify({"ok": False, "msg": "任务不存在或类型不对"})
    d = request.get_json(force=True) or {}
    files = d.get("files") or []
    deleted = 0
    for rel in files[:3000]:
        p = frame_safe_file(t, rel)
        if not p:
            continue
        try:
            os.remove(p)
            deleted += 1
        except Exception:
            pass
    frame_write_manifest(t.meta["out_dir"], frame_task_rows(t), t)
    log("人工纠错删除了 %d 张图片，清单表已同步" % deleted, "warn")
    return jsonify({"ok": True, "deleted": deleted,
                    "total": frame_wall_groups(t)[1]})


@app.route("/api/frame/manifest")
def api_frame_manifest():
    t = _frame_task()
    if t is None or t.mode != "frame":
        return jsonify({"ok": False, "msg": "任务不存在或类型不对"})
    rows = frame_task_rows(t)
    data = frame_manifest_rows(t.meta.get("out_dir") or "", rows)
    return jsonify({"ok": True, "rows": data, "total": len(data),
                    "out_dir": t.meta.get("out_dir") or "",
                    "manifest": t.meta.get("result_path") or ""})




# ============================================================
# 第四类任务：人工评测（acc）
# 纯人工，不调模型；建任务后后台只做「解析 → 抽样 → 探图」，
# 准备好就是 ready，不进模型队列。
# ============================================================

ACC_SAMPLE_NAME = "抽样清单.json"
ACC_MARK_NAME = "标注.jsonl"
ACC_STATE_NAME = "评测状态.json"
ACC_MAX_PAIRS = 10
ACC_TARGET_MIN = 100
ACC_TARGET_MAX = 600
ACC_PROBE_WORKERS = 8
ACC_PROBE_TIMEOUT = 5
# 表格里的空值写法（统一当没有值）
ACC_NULLS = {"", "null", "none", "nan", "nil", "n/a", "na", "-", "--",
            "undefined", "空"}

_ACC_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                         "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36"}


def _acc_clean(v):
    """CSV 里的空值常被写成字面量 NULL / null / NaN，不能当 URL 用（真踩过：
    图片URL=NULL 时 url 会变成字符串 "NULL"，把视频截帧URL 整列吃掉）。"""
    s = (v or "").strip()
    return "" if s.lower() in ACC_NULLS else s


def read_eval_sheet(path):
    """人工评测专用读取：按列名精确找三列，不能复用 detect_columns。

    现有 detect_columns 会把「视频截帧URL」当标签列（因为只有图片URL含 url，
    而「实验室命中规则集」不含 标签/名称）。
    """
    ext = os.path.splitext(path)[1].lower()
    if ext in CSV_EXTS:
        all_rows, _how = read_csv_sheet(path)
    elif ext in EXCEL_EXTS or ext == ".xls":
        all_rows, _how = read_excel_sheet(path)
    else:
        raise ValueError("不支持的文件类型：%s" % ext)
    all_rows = _trim_trailing_empty(all_rows)
    if not all_rows:
        raise ValueError("表格是空的")
    header = [_cell_str(c) for c in all_rows[0]]

    def pick(exact, fuzzy):
        norm = [re.sub(r"\s+", "", str(h or "")).lower() for h in header]
        for i, t in enumerate(norm):
            if t in exact:
                return i
        for i, t in enumerate(norm):
            if any(k in t for k in fuzzy):
                return i
        return -1

    i_img = pick({"图片url", "图片链接", "图片地址", "img", "image"},
                 ("图片", "截图"))
    i_vid = pick({"视频截帧url", "视频截帧链接", "视频url"},
                 ("截帧", "视频"))
    i_rule = pick({"实验室命中规则集", "命中规则集", "实验室命中规则"},
                  ("命中规则", "规则集"))
    i_cos = pick({"cosurl", "cos链接", "cos地址", "cos"}, ("cos",))
    i_comp = pick({"公司名称", "公司", "公司名", "客户名称"}, ("公司名称", "公司"))
    if i_img < 0 and i_vid < 0:
        raise ValueError("找不到图片列：表里要有「图片URL」或「视频截帧URL」")
    if i_rule < 0:
        raise ValueError("找不到「实验室命中规则集」列，无法按规则号匹配")

    rows = []
    for idx, r in enumerate(all_rows[1:], start=2):
        def cell(i):
            return _cell_str(r[i]) if 0 <= i < len(r) else ""
        img, vid = _acc_clean(cell(i_img)), _acc_clean(cell(i_vid))
        cos = _acc_clean(cell(i_cos))
        comp = _acc_clean(cell(i_comp))
        # 快手的图片URL 是带签名的临时地址（很快失效），直接改用 cosUrl；
        # 其他公司仍按原逻辑：图片URL → 视频截帧URL，不碰 cosUrl。
        ks = "快手" in comp
        if ks and cos:
            url, from_cos = cos, True
        else:
            url, from_cos = (img or vid), False
        rule_set = cell(i_rule)
        if not url and not rule_set:
            continue
        rows.append({"row": idx, "url": url, "rule_set": rule_set,
                     "company": comp, "ks": ks, "cos": from_cos})
    if not rows:
        raise ValueError("表格里没有数据行")
    return rows


def _acc_rule_match(rule_set, rule):
    """先按分隔符拆开精确比，匹配不到再退回子串（老工具直接用子串，短号会误命中）。"""
    if not rule:
        return False
    parts = [p.strip() for p in re.split(r"[;；,，、|\s]+", rule_set or "") if p.strip()]
    if rule in parts:
        return True
    return rule in (rule_set or "")


def _acc_probe(url):
    """只探图片能不能拿到，不下载整张图：GET 流式读第一块就关。"""
    try:
        r = requests.get(url, timeout=(ACC_PROBE_TIMEOUT, ACC_PROBE_TIMEOUT),
                         stream=True, headers=_ACC_UA)
        ct = (r.headers.get("Content-Type") or "").lower()
        ok = r.status_code == 200 and (ct.startswith("image/") or not ct)
        try:
            next(r.iter_content(1024), None)
        except Exception:
            pass
        r.close()
        return ok
    except Exception:
        return False


def _acc_probe_row(r):
    """快手行已经直接取了 cosUrl，不再探图（按需求：不验证 cosUrl 有效性）；
    其余行照旧探一遍图片能不能拿到。"""
    if r.get("cos"):
        return True
    return _acc_probe(r["url"])


def _acc_sample_path(t):
    return os.path.join(t.root, ACC_SAMPLE_NAME)


def _acc_mark_path(t):
    return os.path.join(t.root, ACC_MARK_NAME)


def _acc_state_path(t):
    return os.path.join(t.root, ACC_STATE_NAME)


def _acc_save_sample(t):
    ev = t.eval
    data = {
        "pairs": ev.get("pairs") or [],
        "target": ev.get("target") or 100,
        "groups": ev.get("groups") or [],
        "probe_fail": ev.get("probe_fail") or 0,
        "ks_cos": ev.get("ks_cos") or 0,
        "ks_first": bool(ev.get("ks_first")),
    }
    tmp = _acc_sample_path(t) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, _acc_sample_path(t))


def _acc_save_state(t):
    ev = t.eval
    data = {
        "done": [g["gi"] for g in (ev.get("groups") or []) if g.get("done")],
        "remarks": {str(g["gi"]): (g.get("remark") or "") for g in (ev.get("groups") or [])
                    if g.get("remark")},
    }
    try:
        with open(_acc_state_path(t), "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
    except Exception:
        pass


def _acc_reload_row_url(t):
    ev = t.eval
    m = {}
    for g in ev.get("groups") or []:
        for it in g.get("items") or []:
            m[it["row"]] = it["url"]
    t.last["row_url"] = m


def _acc_load(t):
    """启动时把磁盘上的抽样清单、标注记录、完成状态读回内存。"""
    t.bind()
    ev = t.eval
    p = _acc_sample_path(t)
    if not os.path.isfile(p):
        ev["stage"] = "error"
        ev["error"] = "抽样清单不存在，需要重新准备"
        return False
    try:
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        ev["stage"] = "error"
        ev["error"] = "抽样清单损坏，需要重新准备"
        return False
    ev["pairs"] = data.get("pairs") or []
    ev["target"] = data.get("target") or 100
    ev["probe_fail"] = data.get("probe_fail") or 0
    ev["ks_cos"] = data.get("ks_cos") or 0
    if data.get("ks_first"):
        ev["ks_first"] = True
    groups = data.get("groups") or []
    for g in groups:
        g.setdefault("items", [])
        g.setdefault("done", False)
        g.setdefault("remark", "")
        g.setdefault("result", None)
        for it in g["items"]:
            it["anno"] = None

    sp = _acc_state_path(t)
    if os.path.isfile(sp):
        try:
            st = json.load(open(sp, "r", encoding="utf-8"))
            for gi in st.get("done") or []:
                if 0 <= gi < len(groups):
                    groups[gi]["done"] = True
            for k, v in (st.get("remarks") or {}).items():
                gi = int(k)
                if 0 <= gi < len(groups):
                    groups[gi]["remark"] = v
        except Exception:
            pass

    mp = _acc_mark_path(t)
    if os.path.isfile(mp):
        by_key = {(g["gi"], it["row"]): it for g in groups for it in g["items"]}
        try:
            with open(mp, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        d = json.loads(line)
                    except Exception:
                        continue
                    it = by_key.get((d.get("gi"), d.get("row")))
                    if it is not None and d.get("v") in ("correct", "error"):
                        it["anno"] = d["v"]
        except Exception:
            pass

    # 先挂到 eval 上再落盘：_acc_save_sample 读的是 ev["groups"]，
    # 顺序反了会把清单写成空数组（真踩过，等于清空用户的抽样数据）
    ev["groups"] = groups

    # 老任务里命中 0 条的组，打开时补齐成「已完成」（否则永远卡在待标注）
    fixed = False
    for g in groups:
        if not g.get("items") and not g.get("done"):
            g["done"] = True
            g["result"] = _acc_result(g)
            g["empty"] = True
            fixed = True
        elif g.get("done") and not g.get("result"):
            g["result"] = _acc_result(g)
            fixed = True
    if fixed:
        try:
            _acc_save_sample(t)
        except Exception:
            pass

    ev["stage"] = "ready"
    ev["loaded"] = True
    _acc_reload_row_url(t)
    t.state.update({
        "stage": "ready",
        "message": "可以开始标注",
        "total": sum(len(g["items"]) for g in groups),
        "done": sum(1 for g in groups for it in g["items"] if it.get("anno")),
        "summary": {"组数": len(groups),
                    "完成组": sum(1 for g in groups if g.get("done")),
                    "图片失败": ev.get("probe_fail") or 0,
                    "快手cosUrl": ev.get("ks_cos") or 0},
    })
    return True


def _acc_prepare(t):
    """解析表格 → 按规则抽样 → 并发探图补抽。有抽样清单就直接复用（续跑不重抽）。"""
    t.bind()
    ev = t.eval
    try:
        if _acc_load(t):
            t.meta.update({"status": "ready", "stage": "ready", "message": "可以开始标注"})
            _save_meta(t)
            return

        # 首次准备时清单还不存在，_acc_load 会留一个 error；进入抽样前要清掉，
        # 否则前端会以为准备失败，不再轮询重试。
        ev["stage"] = "parsing"
        ev["error"] = ""

        if not os.path.isfile(t.meta.get("source") or ""):
            raise RuntimeError("源表不存在")
        t.state.update({"stage": "parsing", "message": "读取表格…"})
        rows = read_eval_sheet(t.meta["source"])
        pairs = ev.get("pairs") or []
        target = int(ev.get("target") or 100)
        if not pairs:
            raise RuntimeError("规则清单是空的")

        groups = []
        probe_done = probe_total = probe_fail = 0
        ks_cos = 0
        ks_first = bool(ev.get("ks_first") or t.meta.get("acc_ks_first"))

        for gi, p in enumerate(pairs):
            if t.cancel["flag"] or t.cancel["event"].is_set():
                raise InterruptedError()
            matched = [r for r in rows if r["url"] and _acc_rule_match(r["rule_set"], p["rule"])]
            hit = len(matched)
            t.state.update({"message": "第 %d/%d 组：命中 %d 行，正在抽样…" % (gi + 1, len(pairs), hit)})

            want = min(target, hit)
            picked, pool = [], []
            sampled_rows = set()
            rest = list(matched)
            if ks_first:
                # 快手优先：先把快手的行抽完，不够再抽其他公司（两段各自打乱）
                ks_rows = [r for r in rest if r.get("ks")]
                ot_rows = [r for r in rest if not r.get("ks")]
                random.shuffle(ks_rows)
                random.shuffle(ot_rows)
                rest = ks_rows + ot_rows
            else:
                random.shuffle(rest)
            while len(picked) < want and rest:
                batch = rest[:16]
                rest = rest[16:]
                probe_total += sum(1 for b in batch if not b.get("cos"))
                with ThreadPoolExecutor(max_workers=ACC_PROBE_WORKERS) as ex:
                    oks = list(ex.map(_acc_probe_row, batch))
                for b, ok in zip(batch, oks):
                    if not b.get("cos"):
                        probe_done += 1
                    if ok and len(picked) < want:
                        picked.append({"row": b["row"], "url": b["url"], "anno": None})
                        sampled_rows.add(b["row"])
                        if b.get("cos"):
                            ks_cos += 1
                    elif not ok:
                        probe_fail += 1
                ev["probe_done"] = probe_done
                ev["probe_total"] = probe_total
                ev["probe_fail"] = probe_fail
                t.state.update({
                    "message": "第 %d/%d 组：已探 %d 张，成功 %d 张%s"
                               % (gi + 1, len(pairs), probe_done, len(picked),
                                  "（快手优先）" if ks_first else ""),
                    "total": probe_done,
                })

            pool = [{"row": r["row"], "url": r["url"]} for r in matched
                    if r["row"] not in sampled_rows]
            # 命中 0 条（或探图后一张可用图都没有）的组没有可标的东西，
            # 直接当已完成的空组，别让用户对着空网格点「评测完成」
            empty = not picked
            groups.append({
                "gi": gi, "rule": p["rule"], "label": p["label"], "hit": hit,
                "items": picked, "pool": pool,
                "done": empty, "remark": "",
                "result": _acc_result({"items": []}) if empty else None,
                "probe_fail": 0, "empty": empty,
            })
            # 每做完一组就落盘，中途取消也能保留已抽好的组
            ev["groups"] = groups
            _acc_save_sample(t)

        ev["groups"] = groups
        ev["probe_fail"] = probe_fail
        ev["ks_cos"] = ks_cos
        ev["stage"] = "ready"
        ev["error"] = ""          # 首次 _acc_load 失败时留下的提示要清掉
        _acc_save_sample(t)
        _acc_save_state(t)
        _acc_reload_row_url(t)

        sampled = sum(len(g["items"]) for g in groups)
        done_groups = sum(1 for g in groups if g.get("done"))
        all_done = bool(groups) and done_groups == len(groups)
        t.state.update({
            "stage": "ready",
            "message": ("全部子任务都没有命中数据，评测已自动完成" if all_done
                        else "抽样完成，可以开始标注"),
            "total": sampled,
            "done": 0,
            "summary": {"组数": len(groups), "完成组": done_groups, "图片失败": probe_fail,
                        "快手cosUrl": ks_cos},
        })
        t.meta.update({"status": "done" if all_done else "ready",
                       "stage": "ready",
                       "message": ("全部子任务都没有命中数据，评测已自动完成" if all_done
                                   else "抽样完成，可以开始标注")})
        if all_done:
            t.meta["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        _save_meta(t)
        try:
            log("抽样完成：%d 组 / %d 张，探图失败 %d 张（已自动补抽）%s"
                % (len(groups), sampled, probe_fail,
                   "；快手 cosUrl 直取 %d 张%s" % (ks_cos, "（快手优先）" if ks_first else "")
                   if ks_cos else ""), "ok")
        except Exception:
            pass
    except InterruptedError:
        t.eval["stage"] = "cancelled"
        t.meta.update({"status": "cancelled", "stage": "cancelled", "message": "已取消准备"})
        t.state.update({"stage": "cancelled", "message": "已取消准备"})
        _save_meta(t)
    except Exception as e:
        t.eval["stage"] = "error"
        t.eval["error"] = str(e)[:200]
        t.meta.update({"status": "error", "stage": "error", "message": str(e)[:200]})
        t.state.update({"stage": "error", "message": str(e)[:200]})
        _save_meta(t)
        traceback.print_exc()


def _acc_result(g):
    ok = sum(1 for it in g.get("items") or [] if it.get("anno") == "correct")
    er = sum(1 for it in g.get("items") or [] if it.get("anno") == "error")
    ev = ok + er
    return {"correct": ok, "error": er, "evaluated": ev,
            "accuracy": ("%.2f%%" % (ok * 100.0 / ev)) if ev else "—"}


def _acc_task(d=None):
    d = d or {}
    tid = d.get("task") or request.args.get("task") or request.headers.get("X-Task-Id") or ""
    try:
        tid = unquote(str(tid))
    except Exception:
        pass
    t = TASKS.get(tid)
    if t is None or t.mode != "acc":
        return None
    t.bind()
    return t


def _acc_group_view(g):
    return {
        "gi": g["gi"], "rule": g["rule"], "label": g["label"], "hit": g.get("hit", 0),
        "done": bool(g.get("done")), "remark": g.get("remark") or "",
        "result": g.get("result"), "probe_fail": g.get("probe_fail") or 0,
        "empty": bool(g.get("empty")) or not (g.get("items") or []),
        "items": [{"row": it["row"], "anno": it.get("anno")} for it in g.get("items") or []],
    }


@app.route("/api/eval/state")
def api_eval_state():
    t = _acc_task()
    if t is None:
        return jsonify({"ok": False, "msg": "任务不存在"})
    if not t.eval.get("groups") and t.eval.get("stage") in ("idle",):
        _acc_load(t)
    ev = t.eval
    groups = ev.get("groups") or []
    return jsonify({
        "ok": True,
        "stage": ev.get("stage") or "idle",
        "error": ev.get("error") or "",
        "target": ev.get("target") or 100,
        "pairs": ev.get("pairs") or [],
        "probe": {"done": ev.get("probe_done") or 0,
                  "total": ev.get("probe_total") or 0,
                  "fail": ev.get("probe_fail") or 0},
        "groups": [_acc_group_view(g) for g in groups],
        "totals": {
            "groups": len(groups),
            "sampled": sum(len(g.get("items") or []) for g in groups),
            "marked": sum(1 for g in groups for it in (g.get("items") or []) if it.get("anno")),
            "done_groups": sum(1 for g in groups if g.get("done")),
        },
    })


@app.route("/api/eval/mark", methods=["POST"])
def api_eval_mark():
    d = request.get_json(silent=True) or {}
    t = _acc_task(d)
    if t is None:
        return jsonify({"ok": False, "msg": "任务不存在"})
    try:
        gi = int(d.get("gi"))
        row = int(d.get("row"))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "msg": "参数不对"})
    v = d.get("v")
    if v not in ("correct", "error", "none"):
        return jsonify({"ok": False, "msg": "判定值只能是 correct / error / none"})
    groups = t.eval.get("groups") or []
    if not (0 <= gi < len(groups)):
        return jsonify({"ok": False, "msg": "组不存在"})
    it = next((x for x in groups[gi]["items"] if x["row"] == row), None)
    if it is None:
        return jsonify({"ok": False, "msg": "这一行不在抽样里"})
    it["anno"] = None if v == "none" else v
    try:
        with open(_acc_mark_path(t), "a", encoding="utf-8") as f:
            f.write(json.dumps({"gi": gi, "row": row, "v": it["anno"] or "none",
                                "t": time.strftime("%Y-%m-%d %H:%M:%S")},
                               ensure_ascii=False) + "\n")
    except Exception as e:
        return jsonify({"ok": False, "msg": "标注写不进去：" + str(e)[:100]})
    g = groups[gi]
    marked = sum(1 for x in g["items"] if x.get("anno"))
    t.state.update({"done": sum(1 for gg in groups for x in gg["items"] if x.get("anno")),
                    "total": sum(len(gg["items"]) for gg in groups)})
    return jsonify({"ok": True, "anno": it["anno"], "group_marked": marked,
                    "group_total": len(g["items"])})


@app.route("/api/eval/batch", methods=["POST"])
def api_eval_batch():
    d = request.get_json(silent=True) or {}
    t = _acc_task(d)
    if t is None:
        return jsonify({"ok": False, "msg": "任务不存在"})
    gi = d.get("gi")
    v = d.get("v")
    if v not in ("correct", "error"):
        return jsonify({"ok": False, "msg": "只能批量标正确或错误"})
    groups = t.eval.get("groups") or []
    try:
        gi = int(gi)
    except (TypeError, ValueError):
        return jsonify({"ok": False, "msg": "组不存在"})
    if not (0 <= gi < len(groups)):
        return jsonify({"ok": False, "msg": "组不存在"})
    g = groups[gi]
    n = 0
    try:
        with open(_acc_mark_path(t), "a", encoding="utf-8") as f:
            for it in g["items"]:
                if it.get("anno"):
                    continue
                it["anno"] = v
                n += 1
                f.write(json.dumps({"gi": gi, "row": it["row"], "v": v,
                                    "t": time.strftime("%Y-%m-%d %H:%M:%S")},
                                   ensure_ascii=False) + "\n")
    except Exception as e:
        return jsonify({"ok": False, "msg": "标注写不进去：" + str(e)[:100]})
    t.state.update({"done": sum(1 for gg in groups for x in gg["items"] if x.get("anno")),
                    "total": sum(len(gg["items"]) for gg in groups)})
    return jsonify({"ok": True, "count": n, "group": _acc_group_view(g)})


@app.route("/api/eval/remark", methods=["POST"])
def api_eval_remark():
    d = request.get_json(silent=True) or {}
    t = _acc_task(d)
    if t is None:
        return jsonify({"ok": False, "msg": "任务不存在"})
    try:
        gi = int(d.get("gi"))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "msg": "组不存在"})
    groups = t.eval.get("groups") or []
    if not (0 <= gi < len(groups)):
        return jsonify({"ok": False, "msg": "组不存在"})
    groups[gi]["remark"] = str(d.get("text") or "").strip()[:500]
    _acc_save_state(t)
    return jsonify({"ok": True})


@app.route("/api/eval/complete", methods=["POST"])
def api_eval_complete():
    d = request.get_json(silent=True) or {}
    t = _acc_task(d)
    if t is None:
        return jsonify({"ok": False, "msg": "任务不存在"})
    try:
        gi = int(d.get("gi"))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "msg": "组不存在"})
    groups = t.eval.get("groups") or []
    if not (0 <= gi < len(groups)):
        return jsonify({"ok": False, "msg": "组不存在"})
    g = groups[gi]
    left = sum(1 for it in g["items"] if not it.get("anno"))
    if left:
        return jsonify({"ok": False, "msg": "还有 %d 张没标完，不能完成" % left})
    g["done"] = True
    g["result"] = _acc_result(g)
    _acc_save_state(t)
    done_groups = sum(1 for x in groups if x.get("done"))
    t.state.update({"summary": {"组数": len(groups), "完成组": done_groups,
                                "图片失败": t.eval.get("probe_fail") or 0}})
    _sync_meta(t)
    # 全部完成 → 任务状态落成「已完成」，列表和重启后都一致
    if done_groups == len(groups):
        t.meta["status"] = "done"
        t.meta["message"] = "评测完成"
        if not t.meta.get("finished_at"):
            t.meta["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    else:
        t.meta["status"] = "ready"
        t.meta["message"] = "待标注"
    _save_meta(t)
    return jsonify({"ok": True, "group": _acc_group_view(g),
                    "totals": {"done_groups": sum(1 for x in groups if x.get("done")),
                               "groups": len(groups)}})


@app.route("/api/eval/export", methods=["POST"])
def api_eval_export():
    """按需生成明细 / 泛化包；汇总不生成文件，由前端展示。"""
    d = request.get_json(silent=True) or {}
    t = _acc_task(d)
    if t is None:
        return jsonify({"ok": False, "msg": "任务不存在"})
    kind = d.get("kind")
    if kind not in ("detail", "generalize"):
        return jsonify({"ok": False, "msg": "导出类型不对"})
    ev = t.eval
    groups = ev.get("groups") or []
    if not any(it.get("anno") for g in groups for it in g.get("items") or []):
        return jsonify({"ok": False, "msg": "还没有标注数据"})
    out_dir = t.meta.get("out_dir") or t.root
    os.makedirs(out_dir, exist_ok=True)
    try:
        if kind == "detail":
            if openpyxl is None:
                return jsonify({"ok": False, "msg": "导出 Excel 需要 openpyxl"})
            path = os.path.join(out_dir, "标注明细.xlsx")
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = "标注明细"
            ws.append(["规则标识", "规则名称", "数据行ID", "URL", "标注结果"])
            for g in groups:
                for it in g["items"]:
                    if not it.get("anno"):
                        continue
                    ws.append([g["rule"], g["label"], it["row"], it["url"],
                               "正确" if it["anno"] == "correct" else "错误"])
            widths = [18, 34, 10, 62, 10]
            for i, w in enumerate(widths, start=1):
                ws.column_dimensions[openpyxl.utils.get_column_letter(i)].width = w
            wb.save(path)
        else:
            path = os.path.join(out_dir, "泛化数据包.csv")
            with open(path, "w", encoding="utf-8-sig", newline="") as f:
                w = csv.writer(f)
                w.writerow(["规则标识", "规则名称", "数据行ID", "URL", "数据类型", "标注结果"])
                for g in groups:
                    for it in g["items"]:
                        if it.get("anno"):
                            w.writerow([g["rule"], g["label"], it["row"], it["url"], "已标注",
                                        "正确" if it["anno"] == "correct" else "错误"])
                    for it in g.get("pool") or []:
                        w.writerow([g["rule"], g["label"], it["row"], it["url"], "未抽样", ""])
        return jsonify({"ok": True, "name": os.path.basename(path), "path": path})
    except Exception as e:
        return jsonify({"ok": False, "msg": "生成失败：" + str(e)[:150]})


@app.route("/api/eval/download")
def api_eval_download():
    t = _acc_task()
    if t is None:
        return jsonify({"ok": False, "msg": "任务不存在"})
    kind = request.args.get("kind") or ""
    name = "标注明细.xlsx" if kind == "detail" else "泛化数据包.csv"
    p = os.path.join(t.meta.get("out_dir") or t.root, name)
    if not os.path.isfile(p):
        return jsonify({"ok": False, "msg": "文件还没生成"}), 404
    return send_file(p, as_attachment=True)


# ============================================================
# 第五类任务：图片搜索下载（crawl）
# 输入：角色清单 + 每个角色的关键词/引擎/配额
# 产出：输出/角色名/角色名_0001.jpg，按「角色 + URL」记断点
# 不调模型、不生成清单表（结果页直接看汇总）
# ============================================================

CRAWL_STATE_NAME = "下载状态.jsonl"
CRAWL_SPEC_NAME = "角色清单.json"
CRAWL_MAX_ROLES = 50
CRAWL_TARGET_MIN = 10
CRAWL_TARGET_MAX = 600
CRAWL_MAX_KW = 40
CRAWL_STATUS_CN = {"idle": "待开始", "run": "进行中", "ok": "已完成",
                   "fail": "失败", "skip": "已跳过"}


def crawl_norm_kw(raw):
    """一条关键词：文字 + 引擎 + 配额。配额 <= 0 的直接丢掉。"""
    if not isinstance(raw, dict):
        return None
    text = str(raw.get("text") or raw.get("kw") or "").strip()
    if not text:
        return None
    eng = str(raw.get("eng") or "baidu").strip().lower()
    if eng not in ("baidu", "bing"):
        eng = "baidu"
    try:
        quota = int(raw.get("quota") or 0)
    except (TypeError, ValueError):
        quota = 0
    if quota <= 0:
        return None
    return {"text": text[:200], "eng": eng, "quota": min(quota, CRAWL_TARGET_MAX)}


def crawl_norm_roles(raw):
    """把界面传来的角色清单规整成任务用的结构，顺带兜住各种脏数据。"""
    roles, seen = [], set()
    for item in (raw or []):
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        # 同名角色只留第一个，否则两个角色写进同一个文件夹会互相覆盖
        if name in seen:
            continue
        seen.add(name)
        try:
            target = int(item.get("target") or 20)
        except (TypeError, ValueError):
            target = 20
        target = max(CRAWL_TARGET_MIN, min(CRAWL_TARGET_MAX, target))
        kws = [k for k in (crawl_norm_kw(x) for x in (item.get("kws") or [])[:CRAWL_MAX_KW]) if k]
        role = {"name": name[:80],
                "work": str(item.get("work") or "").strip()[:80],
                "native": str(item.get("native") or "").strip()[:80],
                "target": target}
        if not kws:
            from crawl_core import default_keywords
            kws = default_keywords(role, target)
        role["kws"] = kws
        roles.append(role)
    return roles


def crawl_task_roles(t):
    """任务里存下来的角色清单；老任务没有就返回空表。"""
    roles = t.meta.get("crawl_roles") or []
    if roles:
        return roles
    p = os.path.join(t.root or "", CRAWL_SPEC_NAME)
    if os.path.isfile(p):
        try:
            with open(p, "r", encoding="utf-8") as f:
                d = json.load(f)
            return d.get("roles") or []
        except Exception:
            return []
    return []


def crawl_url_key(url):
    """URL 去掉查询串再比，避免同一张图因参数不同被当成两张。"""
    return str(url or "").split("?")[0].strip()


def crawl_state_load(out_dir):
    """下载状态：{(角色, url_key): 记录}。断点续跑靠它跳过已下载的。"""
    p = os.path.join(out_dir, CRAWL_STATE_NAME)
    out = {}
    if not os.path.isfile(p):
        return out
    try:
        with open(p, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                if not isinstance(rec, dict):
                    continue
                k = (rec.get("role") or "", rec.get("url_key") or "")
                if k[0] and k[1]:
                    out[k] = rec
    except Exception:
        pass
    return out


def crawl_state_append(out_dir, rec):
    try:
        os.makedirs(out_dir, exist_ok=True)
        with open(os.path.join(out_dir, CRAWL_STATE_NAME), "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


def crawl_jpg_names(folder):
    try:
        return sorted(n for n in os.listdir(folder) if n.lower().endswith(".jpg"))
    except Exception:
        return []


def crawl_next_index(folder, role_name):
    """接着已有编号往下排，续跑不会覆盖之前的图。"""
    n = 0
    prefix = role_name + "_"
    for fn in crawl_jpg_names(folder):
        if not fn.startswith(prefix):
            continue
        m = re.match(re.escape(prefix) + r"(\d+)\.jpg$", fn, re.I)
        if m:
            n = max(n, int(m.group(1)))
    return n + 1


def run_crawl_job(t):
    """串行搜图下载主循环。在队列 worker 线程里跑，STATE 已绑定本任务。"""
    from crawl_core import download as cdl
    from crawl_core import engines as ceng

    out_dir = t.meta["out_dir"]
    roles = crawl_task_roles(t)
    enabled = t.meta.get("crawl_engines") or CONFIG.get("crawl_engines") or {}
    ev = t.cancel["event"]
    ev.clear()
    t.cancel["flag"] = False

    stats = {}
    for r in roles:
        stats[r["name"]] = {"name": r["name"], "work": r.get("work") or "",
                            "target": r["target"], "done": 0, "failed": 0,
                            "searched": 0, "st": "待开始", "note": "",
                            "engines": {"baidu": 0, "bing": 0}}
    total_target = sum(r["target"] for r in roles)
    set_state(stage="searching", message="准备搜索…", total=total_target,
              done=0, ok=0, err=0, resumed=0, role_stats=stats,
              summary={"角色数": len(roles), "目标": total_target, "已下载": 0})

    if not roles:
        set_state(stage="done", message="角色清单是空的，没有要下载的内容")
        return

    # 已存在的图算作已完成（续跑 / 二次打开同一个任务）
    state = crawl_state_load(out_dir)
    done_total = 0
    for r in roles:
        folder = os.path.join(out_dir, cdl.safe_folder_name(r["name"]))
        n = len(crawl_jpg_names(folder))
        stats[r["name"]]["done"] = n
        stats[r["name"]]["st"] = "已完成" if n >= r["target"] else ("进行中" if n else "待开始")
        done_total += n
    set_state(done=done_total, ok=done_total, role_stats=dict(stats))

    ok_total = done_total
    err_total = 0
    skipped = 0

    def _sync(msg=None, **kw):
        payload = {"done": done_total, "ok": ok_total, "err": err_total,
                   "resumed": skipped, "role_stats": dict(stats),
                   "summary": {"角色数": len(roles), "目标": total_target,
                               "已下载": done_total}}
        payload.update(kw)
        if msg:
            payload["message"] = msg
        set_state(**payload)

    try:
        for r in roles:
            name, target = r["name"], r["target"]
            folder = os.path.join(out_dir, cdl.safe_folder_name(name))
            try:
                os.makedirs(folder, exist_ok=True)
            except Exception as e:
                stats[name]["st"] = "失败"
                stats[name]["note"] = "建文件夹失败：%s" % str(e)[:60]
                log("建文件夹失败 %s：%s" % (name, str(e)[:100]), "err")
                continue

            base = r.get("native") or name
            remaining = target - stats[name]["done"]
            if remaining <= 0:
                stats[name]["st"] = "已完成"
                _sync()
                log("跳过已完成角色：%s（已有 %d 张）" % (name, target), "ok")
                continue

            stats[name]["st"] = "进行中"
            _sync("正在搜索：%s" % name)
            log("开始：%s（还差 %d 张）" % (name, remaining))

            for kw in (r.get("kws") or []):
                if remaining <= 0:
                    break
                if ev.is_set() or cancelled():
                    set_state(stage="cancelled", message="已取消，已下载的图片都保留",
                              role_stats=dict(stats))
                    raise InterruptedError()
                eng = kw.get("eng") or "baidu"
                if enabled and eng in enabled and not enabled.get(eng):
                    continue
                want = min(int(kw.get("quota") or 0), remaining)
                if want <= 0:
                    continue
                set_state(message="正在搜索：%s · %s"
                          % (name, (kw.get("text") or "")[:40]))
                try:
                    # 多搜一些候选：下载会失败一部分，按 2 倍取能把配额填满
                    cand = ceng.search(eng, kw.get("text") or "", count=min(80, max(want * 2, 6)),
                                       fallback=base, timeout=20,
                                       should_cancel=lambda: ev.is_set() or cancelled())
                except Exception as e:
                    err_total += 1
                    log("搜索失败：%s · %s（%s）"
                        % (name, (kw.get("text") or "")[:30], str(e)[:80]), "warn")
                    continue

                stats[name]["searched"] += len(cand)
                got = 0
                for item in cand:
                    if remaining <= 0 or got >= want:
                        break
                    if ev.is_set() or cancelled():
                        set_state(stage="cancelled", message="已取消，已下载的图片都保留",
                                  role_stats=dict(stats))
                        raise InterruptedError()
                    url = item.get("url") or ""
                    ukey = crawl_url_key(url)
                    if not ukey:
                        continue
                    prev = state.get((name, ukey))
                    if prev and prev.get("status") == "ok":
                        skipped += 1
                        continue
                    idx = crawl_next_index(folder, cdl.safe_folder_name(name))
                    fname = "%s_%04d.jpg" % (cdl.safe_folder_name(name), idx)
                    fpath = os.path.join(folder, fname)
                    rel = cdl.safe_folder_name(name) + "/" + fname
                    try:
                        data = cdl.fetch_jpg(url, item.get("source") or eng,
                                             timeout=30,
                                             should_cancel=lambda: ev.is_set() or cancelled())
                        cdl.save_jpg_bytes(fpath, data)
                    except cdl.FetchError as e:
                        err_total += 1
                        stats[name]["failed"] += 1
                        crawl_state_append(out_dir, {
                            "role": name, "url": url, "url_key": ukey,
                            "status": "failed", "err": str(e)[:80], "file": "",
                            "source": item.get("source") or eng,
                            "ts": time.strftime("%Y-%m-%d %H:%M:%S")})
                        continue
                    except Exception as e:
                        err_total += 1
                        stats[name]["failed"] += 1
                        log("下载异常：%s（%s）" % (name, str(e)[:80]), "warn")
                        continue

                    got += 1
                    ok_total += 1
                    done_total += 1
                    remaining -= 1
                    stats[name]["done"] += 1
                    stats[name]["engines"][eng] = stats[name]["engines"].get(eng, 0) + 1
                    crawl_state_append(out_dir, {
                        "role": name, "url": url, "url_key": ukey, "status": "ok",
                        "file": rel, "source": item.get("source") or eng,
                        "fallback": item.get("fallback") or 0,
                        "ts": time.strftime("%Y-%m-%d %H:%M:%S")})
                    _sync("正在下载：%s · %d / %d" % (name, stats[name]["done"], target))

                log("%s：%s 出 %d 张（要 %d 张）"
                    % (name, "%s" % kw.get("text")[:30], got, want))

            if stats[name]["done"] >= target:
                stats[name]["st"] = "已完成"
            elif stats[name]["done"] > 0:
                stats[name]["st"] = "未达标"
                stats[name]["note"] = "差 %d 张：候选图不够或下载失败" % remaining
            else:
                stats[name]["st"] = "失败"
                stats[name]["note"] = stats[name]["note"] or "两个引擎都没拿到可用图片"
                log("失败：%s 一张都没下到" % name, "err")
            _sync()

        set_state(stage="done",
                  message="搜索下载完成：共 %d 张图片" % done_total)
        log("全部完成：%d 个角色、%d 张图片，跳过 %d 个已下载链接"
            % (len(roles), done_total, skipped), "ok")
    finally:
        set_state(role_stats=dict(stats))


# ---------------- 图片搜索下载：表格导入 / 图片墙 / 删除 ----------------

def _crawl_task():
    tid = (request.args.get("task") or request.headers.get("X-Task-Id")
           or request.form.get("task") or "")
    if not tid and request.is_json:
        try:
            tid = (request.get_json(silent=True) or {}).get("task") or ""
        except Exception:
            pass
    if tid:
        try:
            tid = unquote(tid)
        except Exception:
            pass
    return TASKS.get(tid)


def crawl_read_table(path):
    """把表格读成 ['角色名 | 作品名 | 原名', ...]，只认这三列 + 可选数量列。"""
    ext = os.path.splitext(path)[1].lower()
    table = []
    if ext in (".csv", ".txt"):
        delim = "\t" if ext == ".txt" else ","
        last = None
        for enc in CSV_ENCODINGS:
            try:
                with open(path, "r", encoding=enc, newline="") as f:
                    table = [list(r) for r in csv.reader(f, delimiter=delim)]
                break
            except UnicodeDecodeError as e:
                last = e
        if not table and last:
            raise RuntimeError("表格编码认不出来：%s" % last)
    elif ext in (".xlsx", ".xlsm"):
        if openpyxl is None:
            raise RuntimeError("读 Excel 需要 openpyxl")
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        table = [list(r) for r in wb.active.iter_rows(values_only=True)]
        wb.close()
    elif ext == ".xls":
        if xlrd is None:
            raise RuntimeError("读 .xls 需要 xlrd：pip install xlrd")
        bk = xlrd.open_workbook(path)
        sh = bk.sheet_by_index(0)
        table = [[sh.cell_value(r, c) for c in range(sh.ncols)] for r in range(sh.nrows)]
    else:
        raise RuntimeError("不支持的文件类型：%s" % ext)

    table = [r for r in table if any(str(c).strip() for c in r if c is not None)]
    if not table:
        raise RuntimeError("表格是空的")

    header = [re.sub(r"\s+", "", str(c or "")).lower() for c in table[0]]

    def pick(exact, fuzzy):
        for i, h in enumerate(header):
            if h in exact:
                return i
        for i, h in enumerate(header):
            if any(k in h for k in fuzzy):
                return i
        return -1

    i_name = pick({"角色名称", "角色名", "角色", "name", "character"}, ("角色",))
    i_work = pick({"作品名称", "作品名", "作品", "work"}, ("作品",))
    i_native = pick({"角色原名", "原名", "英文名", "日文名", "native"}, ("原名", "英文"))
    i_cnt = pick({"数量", "目标数量", "张数", "count"}, ("数量", "张数"))

    # 没有表头（第一行就是角色名）时按位置认
    has_header = i_name >= 0
    if not has_header:
        i_name, i_work, i_native, i_cnt = 0, 1, 2, 3

    out = []
    for r in (table[1:] if has_header else table):
        def cell(i):
            if i < 0 or i >= len(r):
                return ""
            v = r[i]
            return "" if v is None else str(v).strip()

        name = cell(i_name)
        if not name:
            continue
        parts = [name]
        work, native = cell(i_work), cell(i_native)
        if work or native:
            parts.append(work)
        if native:
            parts.append(native)
        line = " | ".join(parts)
        cnt = cell(i_cnt)
        if cnt:
            try:
                line += " | " + str(int(float(cnt)))
            except (TypeError, ValueError):
                pass
        out.append(line)
    if not out:
        raise RuntimeError("表格里没有角色行（需要「角色名称」列）")
    return out


def crawl_safe_file(t, rel):
    """只允许读 / 删本任务输出目录里的 jpg。"""
    if t is None:
        return None
    root = os.path.realpath(t.meta.get("out_dir") or "")
    rel = str(rel or "").replace("\\", "/").lstrip("/")
    p = os.path.realpath(os.path.join(root, rel))
    if not root or not (p.startswith(root + os.sep)):
        return None
    if not p.lower().endswith(".jpg") or not os.path.isfile(p):
        return None
    return p


def crawl_wall_groups(t):
    """按角色分组的图片墙。每张图带上来源引擎和原始链接。"""
    out_dir = t.meta.get("out_dir") or ""
    if not os.path.isdir(out_dir):
        return [], 0
    roles = crawl_task_roles(t)
    by_folder = {crawl_core_safe(r.get("name")): r for r in roles}
    file_meta = {}
    try:
        with open(os.path.join(out_dir, CRAWL_STATE_NAME), "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                if rec.get("file"):
                    file_meta[rec["file"]] = rec
    except Exception:
        pass

    out = []
    try:
        names = sorted(os.listdir(out_dir))
    except Exception:
        return [], 0
    for dname in names:
        dpath = os.path.join(out_dir, dname)
        if not os.path.isdir(dpath):
            continue
        role = by_folder.get(dname) or {"name": dname, "work": "", "target": 0}
        items = []
        for fn in crawl_jpg_names(dpath):
            rel = dname + "/" + fn
            try:
                size = os.path.getsize(os.path.join(dpath, fn))
            except Exception:
                size = 0
            meta = file_meta.get(rel) or {}
            items.append({
                "id": rel, "name": fn, "path": rel, "size": size,
                "url": meta.get("url") or "",
                "source": meta.get("source") or "",
                "folder": dname + "/",
                "role": role.get("name") or dname,
                "work": role.get("work") or "",
            })
        if items:
            out.append({"role": role.get("name") or dname, "work": role.get("work") or "",
                        "folder": dname + "/", "items": items})
    return out, sum(len(g["items"]) for g in out)


def crawl_core_safe(name):
    from crawl_core import safe_folder_name
    return safe_folder_name(name)


@app.route("/api/crawl/table", methods=["POST"])
def api_crawl_table():
    """导入表格：读成「角色名 | 作品名 | 原名」行，回填到文本框。"""
    d = request.get_json(force=True) or {}
    path = (d.get("path") or "").strip().strip('"')
    if not path or not os.path.isfile(path):
        return jsonify({"ok": False, "msg": "文件不存在：" + path})
    try:
        lines = crawl_read_table(path)
    except Exception as e:
        return jsonify({"ok": False, "msg": str(e)})
    return jsonify({"ok": True, "name": os.path.basename(path),
                    "lines": lines, "total": len(lines)})


def crawl_role_rows(t):
    """每个角色一行统计：目标、已下载、失败、各引擎产出、状态。"""
    out_dir = t.meta.get("out_dir") or ""
    roles = crawl_task_roles(t)
    state = crawl_state_load(out_dir)
    live = t.state.get("role_stats") or {}
    rows = []
    for r in roles:
        name = r.get("name") or ""
        folder = os.path.join(out_dir, crawl_core_safe(name))
        done = len(crawl_jpg_names(folder))
        eng = {"baidu": 0, "bing": 0}
        failed = 0
        for rec in state.values():
            if rec.get("role") != name:
                continue
            if rec.get("status") == "ok":
                src = rec.get("source") or "baidu"
                eng[src] = eng.get(src, 0) + 1
            elif rec.get("status") == "failed":
                failed += 1
        target = r.get("target") or 0
        st = (live.get(name) or {}).get("st") or ""
        if not st:
            if done >= target and target:
                st = "已完成"
            elif done:
                st = "未达标" if t.meta.get("status") in ("done", "error", "cancelled") else "进行中"
            else:
                st = "待开始"
            if t.meta.get("status") in ("done", "error", "cancelled") and done == 0:
                st = "失败"
        rows.append({
            "name": name, "work": r.get("work") or "", "native": r.get("native") or "",
            "target": target, "done": done, "failed": failed,
            "engines": eng, "st": st,
            "note": (live.get(name) or {}).get("note") or "",
        })
    return rows


@app.route("/api/crawl/state")
def api_crawl_state():
    t = _crawl_task()
    if t is None:
        return jsonify({"ok": False, "msg": "任务不存在"})
    if t.mode != "crawl":
        return jsonify({"ok": False, "msg": "这不是图片搜索下载任务"})
    rows = crawl_role_rows(t)
    total = sum(r["target"] for r in rows)
    done = sum(r["done"] for r in rows)
    return jsonify({
        "ok": True, "roles": rows, "total": total, "done": done,
        "failed": sum(r["failed"] for r in rows),
        "stage": t.state.get("stage") or t.meta.get("stage") or "",
        "status": t.meta.get("status") or "",
        "message": t.state.get("message") or t.meta.get("message") or "",
        "out_dir": t.meta.get("out_dir") or "",
        "engines": t.meta.get("crawl_engines") or {},
        "logs": (t.state.get("logs") or [])[-80:],
    })


@app.route("/api/crawl/wall")
def api_crawl_wall():
    t = _crawl_task()
    if t is None:
        return jsonify({"ok": False, "msg": "任务不存在"})
    if t.mode != "crawl":
        return jsonify({"ok": False, "msg": "这不是图片搜索下载任务"})
    groups, total = crawl_wall_groups(t)
    return jsonify({"ok": True, "groups": groups, "total": total,
                    "out_dir": t.meta.get("out_dir") or ""})


@app.route("/api/crawl/thumb")
def api_crawl_thumb():
    t = _crawl_task()
    p = crawl_safe_file(t, request.args.get("file"))
    if not p:
        return "", 404
    try:
        # 必须 with 打开并且 copy 一份：PIL 不关句柄的话，Windows 上
        # 这张图会被锁住，紧接着的「批量删除」会删不掉（实测踩过）
        with Image.open(p) as im:
            im.thumbnail((420, 300))
            if im.mode not in ("RGB", "L"):
                im = im.convert("RGB")
            im = im.copy()
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=78)
        buf.seek(0)
        return send_file(buf, mimetype="image/jpeg")
    except Exception:
        return "", 404


@app.route("/api/crawl/full")
def api_crawl_full():
    t = _crawl_task()
    p = crawl_safe_file(t, request.args.get("file"))
    if not p:
        return "", 404
    return send_file(p)


def _remove_retry(path, attempts=5, delay=0.2):
    """删文件带几次重试：刚看完的大图可能还被响应句柄占着。"""
    for i in range(attempts):
        try:
            os.remove(path)
            return True
        except FileNotFoundError:
            return True
        except OSError:
            time.sleep(delay * (i + 1))
    return False


@app.route("/api/crawl/delete", methods=["POST"])
def api_crawl_delete():
    """人工挑图：删掉勾选的图片。只删本任务输出目录里的文件。"""
    t = _crawl_task()
    if t is None or t.mode != "crawl":
        return jsonify({"ok": False, "msg": "任务不存在或类型不对"})
    d = request.get_json(force=True) or {}
    files = d.get("files") or []
    deleted = 0
    for rel in files[:3000]:
        p = crawl_safe_file(t, rel)
        if not p:
            continue
        if _remove_retry(p):
            deleted += 1
    log("人工挑图删除了 %d 张图片" % deleted, "warn")
    return jsonify({"ok": True, "deleted": deleted,
                    "total": crawl_wall_groups(t)[1]})



# ============================================================
# 从人工评测结果创建 AI 标注任务（verify / multi）
#
# 数据来源：本任务内存里的抽样清单（items 带 anno，pool 是没抽到的命中行）
#   · 角色IP核验：优先「错误」，不足再用「无标记」随机补
#   · 多角色标注：只取「正确」，按 URL + IP 去重（跨 IP 不去重，否则会丢先验）
# 产物：<评测任务>/转AI任务/<任务名>.xlsx，再走 create_task 正常入队
# ============================================================

CONV_DIR = "转AI任务"
CONV_PER_LABEL = 800
CONV_PER_LABEL_MAX = 2000
CONV_MAX_ROWS = 50000
CONV_MAX_LABELS = 50


def _acc_unmarked_rows(g):
    """「无标记」数据：抽样里没标的 + 命中但没抽到的 pool。"""
    out = []
    for it in g.get("items") or []:
        if not it.get("anno") and it.get("url"):
            out.append({"row": it.get("row"), "url": it["url"]})
    for it in g.get("pool") or []:
        if it.get("url"):
            out.append({"row": it.get("row"), "url": it["url"]})
    return out


def _acc_ip_of(label):
    """从四级标签里取 IP（第 3 段）。取不到就用整串，宁可不错并。"""
    parts = [p for p in str(label or "").split("：") if p]
    return parts[2] if len(parts) >= 3 else str(label or "")


@app.route("/api/eval/convert", methods=["POST"])
def api_eval_convert():
    d = request.get_json(silent=True) or {}
    t = _acc_task(d)
    if t is None:
        return jsonify({"ok": False, "msg": "任务不存在"})
    if t.mode != "acc":
        return jsonify({"ok": False, "msg": "这不是人工评测任务"})
    mode = str(d.get("mode") or "").strip()
    if mode not in ("verify", "multi"):
        return jsonify({"ok": False, "msg": "任务类型只能是角色IP核验或多角色标注"})
    if not CONFIG.get("api_key"):
        return jsonify({"ok": False, "need_key": True,
                        "msg": "还没配置模型接口，先填一下 API Key"})
    if not t.eval.get("groups"):
        _acc_load(t)
    groups = t.eval.get("groups") or []
    if not groups:
        return jsonify({"ok": False, "msg": "还没有抽样清单，先完成抽样再创建"})

    picks = d.get("picks") or []
    if not isinstance(picks, list) or not picks:
        return jsonify({"ok": False, "msg": "没有勾选任何标签"})

    rows, seen, stats = [], set(), []
    for p in picks[:CONV_MAX_LABELS]:
        if not isinstance(p, dict):
            continue
        try:
            gi = int(p.get("gi"))
        except (TypeError, ValueError):
            continue
        if gi < 0 or gi >= len(groups):
            continue
        g = groups[gi]
        label = g.get("label") or ""
        rule = g.get("rule") or ""
        if mode == "verify":
            try:
                want = int(p.get("count") or CONV_PER_LABEL)
            except (TypeError, ValueError):
                want = CONV_PER_LABEL
            want = max(0, min(CONV_PER_LABEL_MAX, want))
            errs = [it for it in (g.get("items") or [])
                    if it.get("anno") == "error" and it.get("url")]
            rest = _acc_unmarked_rows(g)
            random.shuffle(rest)
            cand = (errs + rest)[:want]
            ip = ""
        else:
            cand = [it for it in (g.get("items") or [])
                    if it.get("anno") == "correct" and it.get("url")]
            ip = _acc_ip_of(label)

        got = 0
        for it in cand:
            key = (it["url"], label) if mode == "verify" else (it["url"], ip)
            if key in seen:
                continue
            seen.add(key)
            rows.append([it["url"], label, rule, it.get("row")])
            got += 1
            if len(rows) >= CONV_MAX_ROWS:
                break
        stats.append({"gi": gi, "label": label, "actual": got,
                      "wanted": (want if mode == "verify" else len(cand))})
        if len(rows) >= CONV_MAX_ROWS:
            break

    if not rows:
        return jsonify({"ok": False, "msg": "勾选的标签没有可用数据"})

    name = _clean_task_name(d.get("name")) or _next_task_name(mode)
    if os.path.exists(os.path.join(_task_root(), name)) or name in TASKS:
        return jsonify({"ok": False, "msg": "任务名称已存在：%s，换一个或留空自动命名" % name})

    conv_dir = os.path.join(t.meta.get("out_dir") or t.root, CONV_DIR)
    path = os.path.join(conv_dir, name + ".xlsx")
    try:
        os.makedirs(conv_dir, exist_ok=True)
        wb = openpyxl.Workbook(write_only=True)
        ws = wb.create_sheet("待标注数据")
        # 列名要绕开关键词：只有「图片URL」「初始标签」能命中 detect_columns，
        # 后两列不能带「标签 / 名称」，否则会抢到标签列
        ws.append(["图片URL", "初始标签", "来源规则号", "来源数据行ID"])
        for r in rows:
            ws.append(r)
        wb.save(path)
    except PermissionError:
        return jsonify({"ok": False, "msg": "表格正被占用（可能你在 Excel 里开着），关掉再试"})
    except Exception as e:
        return jsonify({"ok": False, "msg": "生成表格失败：" + str(e)[:150]})

    try:
        nt = create_task(mode, path, name=name)
    except ValueError as e:
        return jsonify({"ok": False, "msg": str(e)})
    except PermissionError:
        return jsonify({"ok": False, "msg": "文件被占用，关掉再试"})
    except Exception as e:
        return jsonify({"ok": False, "msg": "建任务失败：" + str(e)[:150]})

    t.bind()
    log("已创建%s任务「%s」：%d 个标签、%d 条数据"
        % (MODE_CN.get(mode, mode), name, len(stats), len(rows)), "ok")
    return jsonify({"ok": True, "id": nt.id, "task": task_brief(nt),
                    "total": len(rows), "stats": stats, "path": path})


if __name__ == "__main__":
    main()
