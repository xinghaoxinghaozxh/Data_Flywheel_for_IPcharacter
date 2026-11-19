# -*- coding: utf-8 -*-
"""
角色 IP 核验脚本（用于错例挖掘）

用途
    输入一批带初始标签的图片（标签形如「冰雪奇缘：艾莎公主」），
    用大模型做视觉比对，对每条标签输出两个结论：
        1. 角色匹配     —— 图片中的角色是否就是标签所指的那个角色
        2. IP归属匹配   —— 图片中的角色是否来自标签所指的那个 IP
    汇总三态：
        两个都「是」        → 正确
        任一「否」          → 错例（可作训练反例）
        任一「无法判定」    → 丢弃（不产出样本），宁缺毋滥
    prompt 约定：角色匹配=是 时 IP归属匹配 固定为是，脚本侧有兜底修正

改造自
    D:\\train_gpt_class_gambling.py（赌博多标签枚举脚本）
    保留：图片编码、请求重试、多线程、断点续跑、落盘、输入发现、图片查找兜底
    删除：多标签枚举那一整套（TAG_DESCRIPTIONS / TAG_ALIASES / load_tag_config /
          pending_fine_tags / finalize_multi_label / TAG_VALUE_REMAP / dubologo_tag.json 依赖）
    新增：parse_ip_labels（拆「IP：角色」）、视觉比对 prompt、两字段判定与矛盾校验

用法
    python train_gpt_class_ip_verify.py <img_list.txt|image_dir> [thread_num] [output_dir] [image_root]

输入
    支持 1~4 列的 Tab 分隔行，第 1 列是图片路径，标签放在第 2~4 列（见 parse_label_line）
    标签内容形如：海王：亚瑟库瑞   或   动漫角色：华纳兄弟：海王：亚瑟库瑞
    标签是多级结构时，**只取最后两级**作为 IP 和角色传给模型（见 parse_ip_labels）
    一条图片标签若有多条，会自动展开成多条记录，各自独立核验
"""

import base64
import collections
import hashlib
import io
import json
import os
import queue
import re
import sys
import threading
import time

import requests

try:
    from PIL import Image
except ImportError:
    # 堡垒机等环境可能装不上 Pillow。
    # 此时脚本仍可正常运行，但只能处理 .jpg / .jpeg（直接读原字节，不经过 PIL）；
    # 遇到 png/webp/gif/bmp 等格式会明确报错提示安装 Pillow。
    Image = None

# ============================================================
# 配置（尽量精简，改这里就够了）
# ============================================================

# 模型渠道：URL、API Key、模型名
# 密钥不写进代码：跑这个脚本前先设置环境变量 IP_VERIFY_API_KEY。
# （数据飞轮走的是设置页里填的 Key，不读这里）
maintenance_data = {
    "gpt-4.1": (
        "https://o.api.jisuancloud.cn/v1/chat/completions",
        os.environ.get("IP_VERIFY_API_KEY", ""),
        "gpt-4.1",
    ),
}
maintenance_data_name = "gpt-4.1"

# 扫描文件夹模式拼输出路径时用的数据集根（与图片实际存放位置对应）
DATASET_ROOT = "/data/project/xing/bad_scene_dataset"

# 输出文件名（放在 output 目录下）
RESULT_NAME = "ip_verify_result.txt"
REASONING_NAME = "ip_verify_reasoning.txt"
FAIL_NAME = "ip_verify_fail.txt"

# 文件夹输入时，这些 txt 不当作标签文件（含旧赌博脚本的输出名，防止同目录混跑时误读）
SKIP_TXT_NAMES = {
    RESULT_NAME,
    REASONING_NAME,
    FAIL_NAME,
    "img_hei_fine.txt",
    "gambling_reasoning.txt",
    "gambling_fail.txt",
}

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".tif", ".tiff"}

# 三态取值（与 prompt 中的用词保持一致）
YES = "是"
NO = "否"
UNKNOWN = "无法判定"

# 汇总结论
VERDICT_OK = "正确"
VERDICT_ERROR = "错例"
VERDICT_SKIP = "无法判定"

# 请求参数
REQUEST_RETRIES = 3
REQUEST_TIMEOUT = 120
TEMPERATURE = 0.1

# ============================================================
# Prompt（这是提升判断准确率的核心，尽量写细）
# 占位符 {ip} {character} 用 replace 替换，不要用 format / f-string
# ============================================================

PROMPT_TEMPLATE = """你是专业的动漫、动画、影视、游戏角色识别审核员。
你的任务是基于图片视觉内容严格核对图片中的角色与给定标签是否一致，按固定顺序完成判断。
你需要判断的图片与标签所指代的角色在画风、配色等视觉元素上可能高度近似，容易混淆；差异集中在细节特征（发型细节、配饰、服装款式、专属标记），你需要更多地关注图片中角色的美术细节。
## 待核对标签
IP：{ip}
角色：{character}
## 判断执行顺序【强制，必须遵守】
1. 第一步：判断画面主体人物是否是标签指定角色
- 若【角色匹配】=是：则【IP归属匹配】固定为是，不再单独评估IP，理由里写明“角色判定为目标角色，默认归属该IP”
- 若【角色匹配】=否 / 无法判定：才执行第二步，独立判断画面主体人物是否属于标签指定IP
> 定义规则
> - 标签角色：该IP下该角色官方基准形象。同人、二创、周边、衍生插画，只要保留角色核心标志性特征，可确定是该角色 → 角色匹配=是。
> - 标签IP：该IP世界观内全部官方角色；同人/二创属于本IP的衍生创作，归属本IP。
> - 主体人物：画面中心、占比最大的角色；多人物图仅评估主体角色，次要人物忽略。
> - 判定【是】的必要条件：识别到该角色至少2项专属标志性特征（发型样式/发色细节、独有的配饰、服装固定设计、特殊符号标记、专属五官特征）。
> 仅配色相近、脸型相似、画风接近，但缺少专属特征 → 判定【否】。
## 特殊场景规则
1. 同人、二创、周边、手办图：只要能确定是目标角色/目标IP，判定【是】，不因属于二创而否定。
2. 撞脸角色（其他IP角色长得很像）：外观相似不算，必须核对专属特征。角色不是目标角色时，再评估IP归属。
3. 图片模糊、遮挡严重、五官崩坏：无法看清关键特征，标记【无法判定】，理由写明遮挡/模糊。
4. 图片无人物（纯背景、物品）：角色匹配=否，继续判断IP归属=否。
5. AI崩坏图：五官错乱、核心特征随机丢失，无法识别出目标角色专属特征 → 角色匹配=否。
## 输出格式要求
**只输出严格JSON，禁止多余文字、Markdown、前言后语。**
字段说明：
"角色匹配": "是"/"否"/"无法判定",
"角色匹配置信度": 0~100整数,
"角色匹配理由": "列出核对到的标志性细节，说明匹配/不匹配原因，禁止笼统描述画风",
"IP归属匹配": "是"/"否"/"无法判定",
"IP归属置信度": 0~100整数,
"IP归属匹配理由": "当角色匹配=是时，固定填写：角色判定为标签指定角色，默认归属对应IP；角色匹配=否/无法判定时，填写IP归属判断理由",
"备注": "填写特殊类型：同人/二创/周边/模糊/多人图等；无特殊情况填空字符串"
## 示例1（角色匹配=是）
{
"角色匹配": "是",
"角色匹配置信度": 91,
"角色匹配理由": "识别到标志性短发与专属发饰，服装为角色经典套装，两项核心特征匹配",
"IP归属匹配": "是",
"IP归属置信度": 91,
"IP归属匹配理由": "角色判定为标签指定角色，默认归属对应IP",
"备注": "同人二创，保留角色核心特征"
}
## 示例2（角色匹配=否，继续判断IP）
{
"角色匹配": "否",
"角色匹配置信度": 87,
"角色匹配理由": "脸型配色近似，但缺少角色专属项圈与瞳色特征，发型细节不一致",
"IP归属匹配": "是",
"IP归属置信度": 82,
"IP归属匹配理由": "人物形象为该IP下另外一名角色，美术设定符合目标IP",
"备注": ""
}
## 示例3（角色匹配=否，IP也否）
{
"角色匹配": "否",
"角色匹配置信度": 90,
"角色匹配理由": "整体画风相似，但不存在目标角色的专属标识，发型配饰全部不同",
"IP归属匹配": "否",
"IP归属置信度": 86,
"IP归属匹配理由": "属于外部IP撞脸角色，并非目标IP内角色",
"备注": ""
}
## 禁止行为
1. 禁止仅凭画风、配色、脸型相似就判定角色匹配为是；相似不等于同一个角色。
2. 角色判定为【是】时，不得单独评估IP，IP必须固定为是，不能输出其他结果。
3. 禁止编造图片不存在的特征。
4. 禁止输出JSON以外任何内容。"""


# ============================================================
# 全局状态
# ============================================================

label_file = sys.argv[1] if len(sys.argv) > 1 else ""
thread_num = int(sys.argv[2]) if len(sys.argv) > 2 else 4
output_dir = sys.argv[3] if len(sys.argv) > 3 else ""
image_root = sys.argv[4] if len(sys.argv) > 4 else ""

result_file = ""
reasoning_file = ""
fail_file = ""

processed_count = 0
total_count = 0
lock = threading.Lock()


# ============================================================
# 图片与文件工具
# ============================================================

def encode_image(image_path):
    """把图片统一转成 JPEG base64。返回 (base64 字符串, mime type)。动图只取第一帧。"""
    ext = os.path.splitext(image_path)[1].lower()
    if ext in (".jpg", ".jpeg"):
        with open(image_path, "rb") as img:
            return base64.b64encode(img.read()).decode("utf-8"), "image/jpeg"

    if Image is None:
        raise RuntimeError(
            "该图片不是 jpg/jpeg，处理它需要 Pillow。请先执行：pip3 install --user pillow")

    with Image.open(image_path) as img:
        if getattr(img, "is_animated", False):
            img.seek(0)
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
        buffer = io.BytesIO()
        img.save(buffer, format="JPEG", quality=90)
        return base64.b64encode(buffer.getvalue()).decode("utf-8"), "image/jpeg"


def file_md5(path):
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            h.update(chunk)
    return h.hexdigest()


# ============================================================
# 标签解析
# ============================================================

COLON_RE = re.compile(r"[:：]")
LABEL_SEP_RE = re.compile(r"[,，;；]")


def parse_ip_labels(label_str):
    """
    把初始标签串解析成 [{"raw": 原串, "ip": IP, "character": 角色}, ...]

    **多级标签只取最后两级** —— 倒数第二级是 IP，最后一级是角色。
    这样无论标签有几级，传给模型的信息都统一是「IP：角色」。

    支持：
        动漫角色：华纳兄弟：海王：亚瑟库瑞   → IP=海王     角色=亚瑟库瑞   （四级，取后两级）
        迪士尼：冰雪奇缘：艾莎公主           → IP=冰雪奇缘 角色=艾莎公主   （三级，取后两级）
        海王：亚瑟库瑞                       → IP=海王     角色=亚瑟库瑞
        Frozen: Elsa                         → IP=Frozen   角色=Elsa
        冰雪奇缘：艾莎公主,冰雪奇缘：安娜公主 → 两条
        艾莎公主                             → IP 为空     角色=艾莎公主
    """
    out = []
    if not label_str:
        return out
    for raw in LABEL_SEP_RE.split(str(label_str)):
        raw = raw.strip()
        if not raw:
            continue
        parts = [p.strip() for p in COLON_RE.split(raw) if p.strip()]
        if len(parts) >= 2:
            character = parts[-1]
            ip = parts[-2]
        else:
            character = parts[0] if parts else raw
            ip = ""
        out.append({"raw": raw, "ip": ip, "character": character})
    return out


def parse_label_line(line):
    """
    解析输入清单的一行，用 Tab 分隔，支持 1~4 列：
        1) 图片路径
        2) 图片路径 + 标签
        3) 图片路径 + sig_label + 标签
        4) 图片路径 + sig_label + 标签 + md5
    注意：只有 2 列时，第 2 列是标签，不是 sig_label。
    """
    cols = [c.strip() for c in line.strip().split("\t")]
    if not cols or not cols[0]:
        return None
    rec = {"src_path": cols[0], "sig_label": "", "multi_label": "", "md5": ""}
    if len(cols) >= 4:
        rec["sig_label"] = cols[1]
        rec["multi_label"] = cols[2]
        rec["md5"] = cols[3]
    elif len(cols) == 3:
        rec["sig_label"] = cols[1]
        rec["multi_label"] = cols[2]
    elif len(cols) == 2:
        rec["multi_label"] = cols[1]
    return rec


# ============================================================
# 模型输出解析与判定
# ============================================================

YES_WORDS = {"是", "yes", "y", "true", "1", "match", "一致", "相同", "符合"}
NO_WORDS = {"否", "no", "n", "false", "0", "mismatch", "不一致", "不同", "不符合", "错"}
UNKNOWN_WORDS = {
    "无法判定", "无法判断", "无法确定", "不确定", "未知", "不知道", "看不清",
    "unknown", "uncertain", "n/a", "na", "",
}


def normalize_verdict(raw):
    """把模型给的各种写法归一到 是 / 否 / 无法判定。解析不了的一律按无法判定处理。"""
    if raw is None:
        return UNKNOWN
    text = str(raw).strip().strip('"').strip("'").lower()
    if text in YES_WORDS:
        return YES
    if text in NO_WORDS:
        return NO
    if text in UNKNOWN_WORDS:
        return UNKNOWN
    # 宽松兜底：按关键词包含关系判断
    if "无法" in text or "不确定" in text or "unknown" in text or "uncertain" in text:
        return UNKNOWN
    if "不符" in text or "不一致" in text or "不是" in text:
        return NO
    if "符合" in text or "一致" in text:
        return YES
    return UNKNOWN


def parse_review_result(content):
    """
    从模型返回内容里解析 JSON。容错顺序：
        1) 去掉 ``` 代码块包裹后整体 json.loads
        2) 截取第一个 { 到最后一个 } 再 json.loads
        3) 正则抠出两个结论字段
    返回 (结果 dict, 程序侧备注)。备注用于排查，正常解析时为空。
    """
    if not content:
        return {}, "模型返回为空"

    text = content.strip()
    text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    text = text.strip()

    candidates = [text]
    if "{" in text and "}" in text:
        candidates.append(text[text.find("{"): text.rfind("}") + 1])

    for candidate in candidates:
        if not candidate:
            continue
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return parsed, ""
        except Exception:
            continue

    cm = re.search(r'"角色匹配"\s*:\s*"([^"]*)"', text)
    im = re.search(r'"IP归属匹配"\s*:\s*"([^"]*)"', text)
    if cm or im:
        return {
            "角色匹配": cm.group(1) if cm else "",
            "IP归属匹配": im.group(1) if im else "",
        }, "JSON 解析失败，已用正则兜底"

    return {}, "JSON 解析失败"


def decide(character_match, ip_match):
    """
    两个结论汇总成最终判定。

    划分依据：**只有两个都为「否」才算错例**。
        - 任一「无法判定」                  → 无法判定（丢弃）
        - 两个都为「否」                    → 错例（可作训练反例）
        - 其余（含「角色不符但 IP 相符」）  → 正确

    为什么这样划分：本脚本的产出要当**负样本**用。如果一张图确实属于目标 IP、
    只是角色不是标签指的那个，把它当成"不是该 IP"的反例会教坏模型。
    只有 IP 也不符的，才是干净的负样本。
    """
    if character_match == UNKNOWN or ip_match == UNKNOWN:
        return VERDICT_SKIP
    if character_match == NO and ip_match == NO:
        return VERDICT_ERROR
    return VERDICT_OK


# ============================================================
# 请求
# ============================================================

def call_gpt(image_path, prompt_text, url, headers, data_model, retries=REQUEST_RETRIES):
    """把 prompt 和图片放在同一条 user 消息里发送，失败重试。"""
    encoded_image, mime_type = encode_image(image_path)
    payload = {
        "model": data_model,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt_text},
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": "data:{};base64,{}".format(mime_type, encoded_image)
                        },
                    },
                ],
            }
        ],
        "temperature": TEMPERATURE,
    }

    last_err = None
    for attempt in range(retries):
        try:
            response = requests.post(url, headers=headers, json=payload, timeout=REQUEST_TIMEOUT)
            if response.status_code != 200:
                last_err = "status={} body={}".format(response.status_code, response.text[:300])
                time.sleep(1.5 * (attempt + 1))
                continue
            return response.json().get("choices")[0].get("message").get("content", "").strip()
        except Exception as e:
            last_err = str(e)
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(last_err or "gpt request failed")


# ============================================================
# 落盘
# ============================================================

def save_result(src_path, raw_label, character_match, ip_match, verdict):
    line = "{}\t{}\t{}\t{}\t{}\n".format(src_path, raw_label, character_match, ip_match, verdict)
    with lock:
        with open(result_file, "a", encoding="utf-8") as f:
            f.write(line)


def save_reasoning(image_path, raw_label, character_match, ip_match, verdict, result, note):
    with lock:
        with open(reasoning_file, "a", encoding="utf-8") as f:
            f.write("=== 图片: {} | 标签: {} ===\n".format(os.path.basename(image_path), raw_label))
            f.write("时间: {}\n".format(time.strftime("%Y-%m-%d %H:%M:%S")))
            f.write("判定: 角色匹配={} | IP归属匹配={} | 结论={}\n".format(
                character_match, ip_match, verdict))
            f.write("角色匹配置信度: {}\n".format(result.get("角色匹配置信度", "-")))
            f.write("角色匹配理由: {}\n".format(result.get("角色匹配理由", "-")))
            f.write("IP归属置信度: {}\n".format(result.get("IP归属置信度", "-")))
            f.write("IP归属匹配理由: {}\n".format(result.get("IP归属匹配理由", "-")))
            f.write("备注: {}\n".format(result.get("备注", "-")))
            if note:
                f.write("程序备注: {}\n".format(note))
            f.write("模型原始输出:\n{}\n".format(json.dumps(result, ensure_ascii=False, indent=2)))
            f.write("=" * 50 + "\n\n")


def save_fail(src_path, raw_label, reason):
    with lock:
        with open(fail_file, "a", encoding="utf-8") as f:
            f.write("{}\t{}\t{}\n".format(src_path, raw_label, reason))


# ============================================================
# 图片查找（四级兜底，沿用原脚本）
# ============================================================

def resolve_image_path(src_path, local_hint=""):
    if local_hint and os.path.isfile(local_hint):
        return local_hint
    if src_path and os.path.isfile(src_path):
        return src_path
    basename = os.path.basename(src_path) if src_path else ""
    candidates = []
    if image_root and basename:
        candidates.append(os.path.join(image_root, basename))
        candidates.append(os.path.join(image_root, src_path.lstrip("/\\")))
    if label_file:
        label_dir = os.path.dirname(os.path.abspath(label_file))
        if os.path.isdir(label_file):
            label_dir = os.path.abspath(label_file)
        if basename:
            candidates.append(os.path.join(label_dir, basename))
            candidates.append(os.path.join(os.path.dirname(label_dir), basename))
    for cand in candidates:
        if cand and os.path.isfile(cand):
            return cand
    return None


# ============================================================
# 单条处理
# ============================================================

def process_record(rec, url, headers, data_model):
    """核验一条「图片 + 标签」。同图同标签的兄弟记录共用同一结论。
    返回 (结论, character_match, ip_match)，失败返回 None。"""
    src_path = rec["src_path"]
    raw_label = rec["raw_label"]
    siblings = rec.get("siblings") or []

    local_path = rec.get("local_path") or resolve_image_path(src_path, "")
    if not local_path:
        save_fail(src_path, raw_label, "image_not_found")
        for s in siblings:
            save_fail(s["src_path"], s["raw_label"], "image_not_found")
        return None

    prompt_text = PROMPT_TEMPLATE.replace("{ip}", rec["ip"] or "（未知）")
    prompt_text = prompt_text.replace("{character}", rec["character"] or raw_label)

    content = call_gpt(local_path, prompt_text, url, headers, data_model)
    result, note = parse_review_result(content)

    character_match = normalize_verdict(result.get("角色匹配"))
    ip_match = normalize_verdict(result.get("IP归属匹配"))

    # 强制规则：角色匹配=是 → IP归属固定为是
    # （prompt 已明确要求，这里对模型的不一致输出做兜底修正，保证与规则一致）
    if character_match == YES and ip_match != YES:
        ip_match = YES
        note = (note + " | " if note else "") + "按规则修正：角色匹配为是，IP归属固定为是"

    verdict = decide(character_match, ip_match)

    save_reasoning(local_path, raw_label, character_match, ip_match, verdict, result, note)
    save_result(src_path, raw_label, character_match, ip_match, verdict)
    # 同图同标签的重复记录：文件字节完全相同，直接回填同一结论，不再调用模型
    for s in siblings:
        save_result(s["src_path"], s["raw_label"], character_match, ip_match, verdict)
    return verdict, character_match, ip_match


def worker(q, url, headers, data_model):
    global processed_count
    while True:
        try:
            rec = q.get(block=False)
        except queue.Empty:
            break
        try:
            print("线程 {} 处理: {} [{}]".format(
                threading.current_thread().name, os.path.basename(rec["src_path"]), rec["raw_label"]))
            ret = process_record(rec, url, headers, data_model)
            with lock:
                processed_count += 1
                progress = "[{}/{}]".format(processed_count, total_count)
            if ret is None:
                print("{} 失败: {} [{}]".format(
                    progress, os.path.basename(rec["src_path"]), rec["raw_label"]))
            else:
                verdict, cm, im = ret
                print("{} {} | {} | {} [{}]".format(
                    progress, verdict, cm, im, os.path.basename(rec["src_path"])))
        except Exception as e:
            save_fail(rec.get("src_path", ""), rec.get("raw_label", ""), str(e))
            print("异常 {} [{}]: {}".format(rec.get("src_path"), rec.get("raw_label"), e))
        finally:
            q.task_done()


# ============================================================
# 断点续跑
# ============================================================

def done_key(src_path, raw_label):
    return "{}\t{}".format(src_path, raw_label)


def load_done_keys(path):
    """结果文件前两列（图片路径 + 初始标签）作为已完成的键。"""
    done = set()
    if not os.path.exists(path):
        return done
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            cols = line.rstrip("\n").split("\t")
            if len(cols) >= 2 and cols[0]:
                done.add(done_key(cols[0], cols[1]))
    return done


# ============================================================
# 输入发现
# ============================================================

def is_label_txt(path):
    """判断一个 txt 是不是标签清单（首行看起来像图片路径）。"""
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                rec = parse_label_line(line)
                if not rec:
                    return False
                src = rec["src_path"]
                ext = os.path.splitext(src)[1].lower()
                return ext in IMAGE_EXTS or src.startswith(DATASET_ROOT) or "\t" in line
    except Exception:
        return False
    return False


def find_label_txt(folder):
    txts = []
    for name in sorted(os.listdir(folder)):
        if not name.lower().endswith(".txt"):
            continue
        if name in SKIP_TXT_NAMES:
            continue
        path = os.path.join(folder, name)
        if os.path.isfile(path) and os.path.getsize(path) > 0 and is_label_txt(path):
            txts.append(path)
    return txts


def expand_labels(rec, done_keys):
    """把一条清单行里的多条标签展开成多条待核验记录。"""
    out = []
    for lb in parse_ip_labels(rec["multi_label"]):
        if done_key(rec["src_path"], lb["raw"]) in done_keys:
            continue
        out.append({
            "src_path": rec["src_path"],
            "local_path": rec.get("local_path", ""),
            "md5": rec.get("md5", ""),
            "raw_label": lb["raw"],
            "ip": lb["ip"],
            "character": lb["character"],
        })
    return out


def load_records(path, done_keys):
    """
    载入待核验记录，并按「图片 MD5 + 标签」去重后再送模型。

    同一张图（文件字节完全相同）配同一个标签的记录，核验结论必然相同，
    因此只保留一条进队列（称为代表记录），其余挂在它的 siblings 上；
    核验完成后把同一结论回填给所有 siblings。
    → API 调用次数 = 去重后的条数，但结果表仍保留全部原始记录行。

    注意：同一张图配「不同标签」不能合并（结论可能不同），所以去重键包含标签。
    返回 (代表记录列表, 去重前的原始条数)。
    """
    raw = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            rec = parse_label_line(line)
            if not rec:
                continue
            raw.extend(expand_labels(rec, done_keys))

    groups = collections.OrderedDict()
    for r in raw:
        local = resolve_image_path(r["src_path"], r.get("local_path") or "")
        r["local_path"] = local or ""
        md5 = r.get("md5") or (file_md5(local) if local else "")
        r["md5"] = md5
        # 找不到本地文件时按路径区分，避免误并
        key = (md5 if md5 else "PATH::" + r["src_path"]) + "||" + r["raw_label"]
        groups.setdefault(key, []).append(r)

    queue_records = []
    for members in groups.values():
        rep = members[0]
        rep["siblings"] = members[1:]
        queue_records.append(rep)

    return queue_records, len(raw)


# ============================================================
# 输出路径
# ============================================================

def init_output_paths(src, out_dir):
    global output_dir, result_file, reasoning_file, fail_file
    if out_dir:
        output_dir = out_dir
    elif os.path.isdir(src):
        output_dir = os.path.join(os.path.abspath(src), "output")
    else:
        output_dir = os.path.join(os.path.dirname(os.path.abspath(src)) or ".", "output")
    os.makedirs(output_dir, exist_ok=True)
    result_file = os.path.join(output_dir, RESULT_NAME)
    reasoning_file = os.path.join(output_dir, REASONING_NAME)
    fail_file = os.path.join(output_dir, FAIL_NAME)


# ============================================================
# 主流程
# ============================================================

def main():
    global image_root, label_file, total_count
    src = label_file
    if not src or (not os.path.isfile(src) and not os.path.isdir(src)):
        print("找不到输入路径: {}".format(src))
        return

    init_output_paths(src, output_dir)

    data_url, data_sk, data_model = maintenance_data[maintenance_data_name]
    url = data_url
    headers = {
        "Content-Type": "application/json",
        "Authorization": "Bearer " + data_sk,
    }

    done_keys = load_done_keys(result_file)

    if os.path.isdir(src):
        image_root = image_root or os.path.abspath(src)
        txts = find_label_txt(src)
        if not txts:
            print("文件夹内没有找到标签清单: {}".format(os.path.abspath(src)))
            print("本脚本需要初始标签才能核验，请把标签 txt 放进该文件夹，或直接指定 txt 路径。")
            return
        label_file = txts[0]
        records, raw_total = load_records(label_file, done_keys)
        input_desc = label_file
        print("使用文件夹内标签清单: {}".format(label_file))
    else:
        records, raw_total = load_records(src, done_keys)
        input_desc = src

    total_count = len(records)
    if total_count == 0:
        print("没有待核验记录（可能已全部完成）。")
        print("已有结果: {}".format(result_file))
        return

    q = queue.Queue()
    for rec in records:
        q.put(rec)

    print("开始核验：图片中的角色是否与初始标签一致")
    print("输入: {}".format(input_desc))
    if raw_total > total_count:
        print("待核验: {} 条原始记录 → 按 MD5+标签去重后 {} 条，实际调用模型 {} 次（已跳过 {} 条）"
              .format(raw_total, total_count, total_count, len(done_keys)))
        print("        去重省下 {} 次调用；重复记录的结论会自动回填，结果表仍是 {} 行"
              .format(raw_total - total_count, raw_total))
    else:
        print("待核验: {} 条（已跳过 {} 条）".format(total_count, len(done_keys)))
    print("线程数: {}".format(thread_num))
    print("图片根目录: {}".format(image_root or "(使用标签中的路径)"))
    print("输出: {}".format(result_file))
    print("=" * 60)

    start_time = time.time()
    threads = []
    for i in range(thread_num):
        t = threading.Thread(
            target=worker,
            args=(q, url, headers, data_model),
            name="Worker-{}".format(i + 1),
        )
        t.daemon = True
        t.start()
        threads.append(t)

    q.join()
    total_time = time.time() - start_time

    print("=" * 60)
    print("处理完成！")
    print("总耗时: {:.2f} 秒".format(total_time))
    print("已核验: {}/{}".format(processed_count, total_count))
    if total_time > 0:
        print("平均速度: {:.2f} 条/秒".format(processed_count / total_time))
    print("结果文件: {}".format(result_file))
    print("思考过程: {}".format(reasoning_file))
    if os.path.exists(fail_file):
        print("失败记录: {}".format(fail_file))


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("[usage]: {} <img_list.txt|image_dir> [thread_num] [output_dir] [image_root]".format(sys.argv[0]))
        print("输入支持:")
        print("  1) 标签清单 txt: 每行 Tab 分隔，第 1 列图片路径，标签放在第 2~4 列")
        print("     标签形如: 冰雪奇缘：艾莎公主  或  冰雪奇缘：艾莎公主,冰雪奇缘：安娜公主")
        print("  2) 图片文件夹: 自动取文件夹内第一个标签 txt（需先放入标签文件）")
        print("输出: 图片路径\\t初始标签\\t角色匹配\\tIP归属匹配\\t结论")
        print("     结论: 两个都「是」→ 正确；任一「否」→ 错例；任一「无法判定」→ 无法判定")
        print("示例: {} ./img_list.txt 4 ./output".format(sys.argv[0]))
        sys.exit(1)
    main()
