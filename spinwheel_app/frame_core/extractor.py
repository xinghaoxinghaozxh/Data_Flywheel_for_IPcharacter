"""视频解析与截帧核心逻辑。

流程：
1. yt-dlp 解析链接 -> 得到可被 ffmpeg 直接读取的视频流地址、时长、标题、必要的 HTTP 头。
2. ffmpeg 以 fps=1/interval 流式截帧输出 jpg，不整段下载视频。
3. 通过 -progress 管道解析实时进度（已截帧数 / 当前时间点）。
4. 支持通过 cancel_event 中断（终止 ffmpeg 进程）。
"""
from __future__ import annotations

import re
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from .deps import creation_flags
from .errors import Cancelled, Stalled

# ---- 飞轮集成 ----
# 设置页可以指定 cookies.txt 路径；为空时仍按原逻辑在程序目录自动找。
# _ACTIVE_PROCS 记录正在运行的 ffmpeg 进程，供「取消任务」立即终止，
# 不必等 ffmpeg 自己吐下一行 -progress（拉流卡住时能少等很久）。
_COOKIES_OVERRIDE = None
_ACTIVE_PROCS = set()
_PROC_LOCK = threading.Lock()


def set_cookies_path(path):
    global _COOKIES_OVERRIDE
    p = str(path).strip() if path else ""
    _COOKIES_OVERRIDE = p or None


def kill_active_processes():
    with _PROC_LOCK:
        procs = list(_ACTIVE_PROCS)
    for p in procs:
        _kill(p)
    return len(procs)

# 流式截帧「无进展」判定阈值（秒）。
# 超过这个时间既没有新图片落盘、播放位置也没有推进，就认为拉流拉不动，
# 自动放弃流式模式改走「先下载再截帧」。
STALL_TIMEOUT = 100.0


# B 站（bilibili）直链/解析普遍需要带 Referer 与浏览器 UA，否则会被防盗链拦截
_BILIBILI_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)


def _app_root() -> Path:
    """程序根目录。

    打包成 exe 后 __file__ 指向 _internal 内部，用户把 cookies.txt 放在
    exe 旁边就会找不到，所以这里必须按 exe 所在目录来判断。
    """
    import sys
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def _find_cookies() -> str | None:
    """自动在程序目录寻找 cookies 文件（Netscape 格式）。

    很多 B 站视频（会员/番剧/仅粉丝可见/地区限制）需要登录态才能解析，
    把浏览器导出的 cookies.txt 放到本程序目录即可自动生效。
    """
    if _COOKIES_OVERRIDE:
        return _COOKIES_OVERRIDE
    for name in ("cookies.txt", "cookies_bilibili.txt"):
        p = _app_root() / name
        if p.is_file():
            return str(p)
    return None


def _is_bilibili(url: str) -> bool:
    u = (url or "").lower()
    return "bilibili.com" in u or "b23.tv" in u


def _translate_error(url: str, err: Exception) -> RuntimeError:
    """把 yt-dlp 的报错翻译成中文，并给出可操作的提示。"""
    msg = str(err)
    low = msg.lower()
    has_cookies = _find_cookies() is not None

    if any(k in low for k in ("sign in", "login", "logged in", "members only")) \
            or "登录" in msg or "仅" in msg or "member" in low:
        hint = "该视频需要登录后才能解析（常见于：会员专享 / 番剧 / 仅粉丝可见 / 地区限制）。"
        hint += "请将浏览器中的 cookies.txt 导出到本程序目录后重试。" if not has_cookies \
            else "已检测到 cookies.txt 但仍失败，可能已失效，请重新导出。"
        return RuntimeError(hint)

    if "unsupported url" in low or "no suitable format" in low or "is not a valid url" in low \
            or "requested format is not available" in low:
        return RuntimeError(
            "yt-dlp 无法识别该链接。请确认是「视频播放页」地址"
            "（如 https://www.bilibili.com/video/BVxxxx），不是首页/动态/直播间/收藏夹。"
        )

    if "http error 403" in low or "forbidden" in low:
        return RuntimeError(
            "服务器拒绝访问（403）。多为防盗链或地区限制，尝试导出 cookies.txt 后重试。"
        )

    if "timed out" in low or "connection" in low or "could not be downloaded" in low:
        return RuntimeError("网络请求失败或超时。请确认电脑能正常访问该视频网站。")

    return RuntimeError("解析失败：" + msg[:400])


@dataclass
class ResolvedStream:
    url: str
    duration: Optional[float]
    title: str
    http_headers: dict = field(default_factory=dict)


def resolve_stream(url: str, cookies_path: str | None = None) -> ResolvedStream:
    """用 yt-dlp 解析链接，返回可供 ffmpeg 读取的流信息。

    平台网页（B站/YouTube 等）和直链（.mp4/.m3u8）都走同一路径。
    cookies_path 为 None 时，会自动查找程序目录下的 cookies.txt。
    """
    import yt_dlp
    from yt_dlp.utils import DownloadError

    from .deps import init_ssl_certs
    init_ssl_certs()   # 确保 https 证书校验可用（打包环境必需）

    cookies_path = cookies_path or _find_cookies()
    is_bili = _is_bilibili(url)

    http_headers: dict = {}
    if is_bili:
        http_headers["Referer"] = "https://www.bilibili.com"
        http_headers["User-Agent"] = _BILIBILI_UA

    # 格式选择：B站用 DASH 兼容选择器（B站视频/音频分离流），其它站点用通用选择器
    if is_bili:
        # B 站 DASH：优先取最高画质视频流（不需要音频，截帧只用视频）
        fmt = "bestvideo[vcodec!=none]/best[vcodec!=none]"
    else:
        fmt = "best[protocol^=http][vcodec!=none]/best[vcodec!=none]/best"

    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
        "format": fmt,
        "http_headers": http_headers or None,
        # 解析失败时多给一点信息（但对外仍走 _translate_error 翻译成中文）
        "verbose": False,
    }
    if cookies_path:
        ydl_opts["cookiefile"] = cookies_path

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except DownloadError as e:
        raise _translate_error(url, e) from e
    except Exception as e:  # 其它意外（如网络层）
        raise _translate_error(url, e) from e

    # 播放列表则取第一个条目
    if info.get("entries"):
        entries = [e for e in info["entries"] if e]
        if not entries:
            raise RuntimeError("链接解析结果为空（可能是空播放列表）")
        info = entries[0]

    duration = info.get("duration")
    title = info.get("title") or "video"

    stream_url = None
    headers: dict = {}

    # 情况 1：需要合并的多路流，取其中的视频流
    if info.get("requested_formats"):
        for fmt in info["requested_formats"]:
            if fmt.get("vcodec") and fmt.get("vcodec") != "none" and fmt.get("url"):
                stream_url = fmt["url"]
                headers = fmt.get("http_headers") or {}
                break

    # 情况 2：已选定单一流
    if not stream_url and info.get("url"):
        stream_url = info["url"]
        headers = info.get("http_headers") or {}

    # 情况 3：从 formats 列表里手动挑一个带视频的
    if not stream_url and info.get("formats"):
        candidates = [
            f for f in info["formats"]
            if f.get("url") and f.get("vcodec") and f.get("vcodec") != "none"
        ]
        # 优先 http/https，其次 m3u8
        def _rank(f):
            proto = (f.get("protocol") or "")
            if proto.startswith("http") and "m3u8" not in proto:
                return 0
            if "m3u8" in proto:
                return 1
            return 2
        candidates.sort(key=lambda f: (_rank(f), -(f.get("height") or 0)))
        if candidates:
            stream_url = candidates[0]["url"]
            headers = candidates[0].get("http_headers") or {}

    if not stream_url:
        raise RuntimeError("未能从链接中解析出可用的视频流地址")

    return ResolvedStream(url=stream_url, duration=duration, title=title, http_headers=headers or {})


def _build_header_args(headers: dict) -> list[str]:
    """把 HTTP 头转换成 ffmpeg 的输入参数（放在 -i 之前）。"""
    args: list[str] = []
    headers = dict(headers or {})
    ua = None
    for k in list(headers.keys()):
        if k.lower() == "user-agent":
            ua = headers.pop(k)
            break
    if ua:
        args += ["-user_agent", ua]
    if headers:
        blob = "".join(f"{k}: {v}\r\n" for k, v in headers.items())
        args += ["-headers", blob]
    return args


def _parse_out_time(rec: dict) -> float | None:
    """从一条 -progress 记录里解析当前输出时间点（秒）。

    优先用 out_time 字符串（HH:MM:SS.us，最不容易歧义）；
    退化到 out_time_us / out_time_ms —— 注意 ffmpeg 里 out_time_ms 实际存的是
    微秒（历史遗留 bug），因此两者都按微秒处理。
    """
    ts = rec.get("out_time")
    if ts and ts != "N/A":
        try:
            h, m, s = ts.split(":")
            return int(h) * 3600 + int(m) * 60 + float(s)
        except Exception:
            pass
    for key in ("out_time_us", "out_time_ms"):
        v = rec.get(key)
        if v and v not in ("N/A",):
            try:
                return float(v) / 1_000_000.0
            except ValueError:
                pass
    return None


_DUR_RE = re.compile(r"Duration:\s*(\d+):(\d{2}):(\d{2}(?:\.\d+)?)")


def probe_duration(
    ffprobe_path: str,
    stream: ResolvedStream,
    ffmpeg_path: str | None = None,
) -> Optional[float]:
    """当 yt-dlp 没给出时长时，探测视频流时长。

    优先用 ffprobe；没有 ffprobe（发布包为了控制体积可以不带它）时，
    退化为用 ffmpeg 读取头部信息并解析 "Duration:" 行。
    """
    if ffprobe_path:
        args = [ffprobe_path, "-v", "error"]
        args += _build_header_args(stream.http_headers)
        args += [
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            stream.url,
        ]
        try:
            out = subprocess.run(
                args, capture_output=True, text=True, timeout=60,
                creationflags=creation_flags(),
            )
            val = out.stdout.strip()
            if val:
                return float(val)
        except Exception:
            pass

    # 退化路径：ffmpeg -i <url> 会把时长打印到 stderr（无输出文件时以非 0 退出，属正常）
    if ffmpeg_path:
        args = [ffmpeg_path, "-hide_banner", "-nostdin"]
        args += _build_header_args(stream.http_headers)
        args += ["-i", stream.url]
        try:
            out = subprocess.run(
                args, capture_output=True, text=True, timeout=60,
                encoding="utf-8", errors="replace",
                creationflags=creation_flags(),
            )
            m = _DUR_RE.search((out.stderr or "") + (out.stdout or ""))
            if m:
                h, mnt, sec = m.group(1), m.group(2), m.group(3)
                return int(h) * 3600 + int(mnt) * 60 + float(sec)
        except Exception:
            pass
    return None


def extract_frames(
    stream: ResolvedStream,
    out_dir: Path,
    prefix: str,
    interval: float,
    ffmpeg_path: str,
    duration: Optional[float],
    cancel_event: threading.Event,
    progress_cb: Callable[[int, float], None],
    stall_timeout: Optional[float] = None,
) -> int:
    """按 interval 秒截一帧，输出 jpg 到 out_dir。

    返回实际产出的帧数。progress_cb(frames_done, out_time_sec) 会被周期性调用。
    interval 支持小于 1（例如 0.5 = 每秒 2 帧）。

    stall_timeout：若在该秒数内既没有新图片落盘、播放位置也没有推进，
    则判定为拉流卡死，抛出 Stalled（由上层回退到下载模式）。None 表示不检测。
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    out_pattern = str(out_dir / f"{prefix}_%06d.jpg")

    fps_expr = f"fps=1/{interval}" if interval >= 1 else f"fps={1.0/interval:g}"

    is_remote = "://" in stream.url
    is_hls = ".m3u8" in stream.url.lower()

    args = [ffmpeg_path, "-hide_banner", "-loglevel", "error", "-nostdin"]

    # 远程流：允许断线重连，避免长视频中途网络抖动直接失败
    if is_remote:
        args += [
            "-reconnect", "1",
            "-reconnect_streamed", "1",
            "-reconnect_delay_max", "5",
            "-multiple_requests", "1",      # 复用 TCP 连接，HLS 分片下载更稳
            "-rw_timeout", "60000000",      # 60s 单次读写超时（微秒）
        ]
    # HLS：放开协议白名单，否则部分 m3u8（含跨协议分片）会读取失败
    if is_hls:
        args += [
            "-protocol_whitelist",
            "file,http,https,tcp,tls,crypto,httpproxy,data",
        ]

    args += _build_header_args(stream.http_headers)
    args += [
        "-i", stream.url,
        "-map", "0:v:0",
        "-vf", fps_expr,
        "-q:v", "2",
        "-f", "image2",
        "-progress", "pipe:1",
        "-nostats",
        "-y",
        out_pattern,
    ]

    proc = subprocess.Popen(
        args,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        creationflags=creation_flags(),
    )
    with _PROC_LOCK:
        _ACTIVE_PROCS.add(proc)

    # 关键：必须用独立线程持续读取 stderr。
    # 否则 ffmpeg 输出较多错误时会把 64KB 管道缓冲区填满并永久阻塞（死锁）。
    stderr_chunks: list[str] = []

    def _drain_stderr():
        try:
            if proc.stderr is not None:
                for ln in proc.stderr:
                    stderr_chunks.append(ln)
                    if len(stderr_chunks) > 400:      # 只保留最近若干行
                        del stderr_chunks[:200]
        except Exception:
            pass

    err_thread = threading.Thread(target=_drain_stderr, daemon=True)
    err_thread.start()

    frames_done = 0
    out_time = 0.0
    rec: dict = {}

    # ---- 卡死看门狗 ----
    # ffmpeg 拉远程流时可能"进程活着但永远拉不动"（慢速网络 / CDN 限速 /
    # 半连接），表现就是用户看到任务在跑却一张图都没有。这里独立监控
    # "落盘图片数"和"播放位置"，一旦长时间毫无进展就杀掉进程并上报。
    watchdog_state = {"stalled": False}
    watch_stop = threading.Event()

    def _watchdog():
        last_mark = (0, 0.0)          # (磁盘图片数, 播放位置秒)
        last_change = time.monotonic()
        while not watch_stop.wait(3.0):
            if proc.poll() is not None:
                return
            try:
                disk_n = len(list(out_dir.glob(f"{prefix}_*.jpg")))
            except Exception:
                disk_n = 0
            mark = (disk_n, out_time)
            if mark != last_mark:
                last_mark = mark
                last_change = time.monotonic()
                continue
            if time.monotonic() - last_change > float(stall_timeout):
                watchdog_state["stalled"] = True
                _kill(proc)
                return

    watch_thread = None
    if stall_timeout and stall_timeout > 0:
        watch_thread = threading.Thread(target=_watchdog, daemon=True)
        watch_thread.start()

    try:
        assert proc.stdout is not None
        # -progress 每条记录是若干 key=value 行，以 progress=continue|end 结尾
        for line in proc.stdout:
            if cancel_event.is_set():
                _kill(proc)
                raise Cancelled()

            line = line.strip()
            if not line or "=" not in line:
                continue
            key, _, value = line.partition("=")
            rec[key] = value

            if key == "frame":
                try:
                    frames_done = int(value)
                except ValueError:
                    pass
            elif key == "progress":
                ot = _parse_out_time(rec)
                if ot is not None:
                    out_time = ot
                progress_cb(frames_done, out_time)
                if value == "end":
                    break
                rec = {}

        proc.wait()
    finally:
        with _PROC_LOCK:
            _ACTIVE_PROCS.discard(proc)
        watch_stop.set()
        if watch_thread is not None:
            watch_thread.join(timeout=3)
        if proc.poll() is None:
            _kill(proc)

    if cancel_event.is_set():
        raise Cancelled()

    # 收集 stderr（由后台线程持续读取，此处等它收尾）
    err_thread.join(timeout=5)
    stderr_text = "".join(stderr_chunks).strip()

    if watchdog_state["stalled"]:
        raise Stalled(
            f"直接读取视频流超过 {int(stall_timeout)} 秒没有任何进展"
            "（多为网速不足或该站点限制直接拉流）"
        )

    if proc.returncode not in (0, None):
        raise RuntimeError(
            f"ffmpeg 退出码 {proc.returncode}.\n{stderr_text[:800]}"
        )

    # 以实际落盘文件数为准（ffmpeg 可能退出码为 0 却什么都没写出来）
    actual = len(list(out_dir.glob(f"{prefix}_*.jpg")))

    # P0：退出码 0 但产出 0 帧 —— 必须报错，绝不能静默当成成功
    if actual == 0:
        raise RuntimeError(
            "ffmpeg 未产出任何图片（0 帧）。\n"
            f"ffmpeg stderr:\n{stderr_text[:800] or '(无输出)'}"
        )

    return actual


def _kill(proc: subprocess.Popen) -> None:
    try:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
    except Exception:
        pass


def expected_frame_count(duration: Optional[float], interval: float) -> Optional[int]:
    if not duration or duration <= 0:
        return None
    return int(duration // interval) + 1


# ---------------------------------------------------------------------------
# "先下载再截帧"路径 —— 用于 B 站等 ffmpeg 无法直接流式读取的场景
# ---------------------------------------------------------------------------

def _download_video(
    url: str,
    output_path: Path,
    ffmpeg_path: str,
    cancel_event: threading.Event,
    progress_cb: Callable[[str], None],   # 传入下载进度文本，如 "[download] 50.0%"
) -> None:
    """用 yt-dlp 把视频下载到本地文件（带进度回调 + 取消支持）。"""
    import yt_dlp

    from .deps import init_ssl_certs
    init_ssl_certs()

    cookies = _find_cookies()
    is_bili = _is_bilibili(url)

    http_headers = {}
    if is_bili:
        http_headers["Referer"] = "https://www.bilibili.com"
        http_headers["User-Agent"] = _BILIBILI_UA

    def _hook(d):
        if cancel_event.is_set():
            raise Cancelled()
        status = d.get("status")
        if status == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            got = d.get("downloaded_bytes") or 0
            if total:
                pct = got * 100.0 / total
                progress_cb(f"[下载] {pct:.1f}%  {got/1048576:.1f}/{total/1048576:.1f} MB")
            else:
                progress_cb(f"[下载] 已下载 {got/1048576:.1f} MB")
        elif status == "finished":
            progress_cb("[下载] 完成，准备截帧…")

    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        # 注意：必须是 outtmpl（曾误写成 out，导致文件下载到别处而找不到）
        "outtmpl": str(output_path) + ".%(ext)s",
        "format": "bestvideo[vcodec!=none]/best[vcodec!=none]/best",
        "http_headers": http_headers or None,
        "progress_hooks": [_hook],
        "retries": 3,
        "fragment_retries": 5,
        "noplaylist": True,
        # 用自带的 ffmpeg 处理 HLS 分片合并等
        "ffmpeg_location": ffmpeg_path,
    }
    if cookies:
        ydl_opts["cookiefile"] = cookies

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            err = ydl.download([url])
    except Cancelled:
        raise
    except Exception as e:
        if cancel_event.is_set():
            raise Cancelled()
        # 统一翻译成中文提示，避免把 yt-dlp 的英文堆栈直接甩给用户
        raise _translate_error(url, e) from e
    if err != 0 and not cancel_event.is_set():
        raise RuntimeError(f"视频下载失败（yt-dlp 退出码 {err}）")


def _find_downloaded_file(output_path: Path) -> Path | None:
    """yt-dlp 下载后文件扩展名可能不同，找到实际落盘的文件。"""
    parent = output_path.parent
    stem = output_path.name
    # 精确匹配
    for ext in ("mp4", "mkv", "webm", "flv", "ts", "m4s"):
        p = parent / f"{stem}.{ext}"
        if p.is_file():
            return p
    # 模糊匹配（yt-dlp 可能加了额外后缀）
    import glob
    for p in parent.glob(f"{stem}*"):
        if p.is_file() and p.suffix:
            return p
    return None


def extract_frames_fallback(
    stream: ResolvedStream,
    original_url: str,
    out_dir: Path,
    prefix: str,
    interval: float,
    ffmpeg_path: str,
    duration: Optional[float],
    cancel_event: threading.Event,
    frame_progress_cb: Callable[[int, float], None],
    download_progress_cb: Callable[[str], None],
) -> int:
    """先下载到临时文件、再用 ffmpeg 截帧的可靠路径。

    用于 B 等平台 CDN 直链无法被 ffmpeg 直接流式读取的情况。
    返回实际产出的帧数。
    """
    import tempfile

    # 1) 下载到临时目录
    tmp_dir = Path(tempfile.mkdtemp(prefix="vfe_"))
    tmp_video = tmp_dir / "video"

    try:
        _download_video(
            url=original_url,
            output_path=tmp_video,
            ffmpeg_path=ffmpeg_path,
            cancel_event=cancel_event,
            progress_cb=download_progress_cb,
        )
        if cancel_event.is_set():
            raise Cancelled()

        # 2) 找到实际下载的文件
        actual_video = _find_downloaded_file(tmp_video)
        if not actual_video or not actual_video.exists():
            raise RuntimeError("下载完成但未找到视频文件")

        download_progress_cb(f"[截帧] 文件已下载：{actual_video.stat().st_size / 1024 / 1024:.1f} MB")

        # 3) 用本地文件做截帧（复用 extract_frames 的逻辑）
        local_stream = ResolvedStream(
            url=str(actual_video),
            duration=duration,
            title=stream.title,
            http_headers={},  # 本地文件不需要 headers
        )
        return extract_frames(
            stream=local_stream,
            out_dir=out_dir,
            prefix=prefix,
            interval=interval,
            ffmpeg_path=ffmpeg_path,
            duration=duration,
            cancel_event=cancel_event,
            progress_cb=frame_progress_cb,
        )
    finally:
        # 清理临时文件
        try:
            import shutil
            shutil.rmtree(tmp_dir, ignore_errors=True)
        except Exception:
            pass


def extract_frames_smart(
    stream: ResolvedStream,
    original_url: str,
    out_dir: Path,
    prefix: str,
    interval: float,
    ffmpeg_path: str,
    duration: Optional[float],
    cancel_event: threading.Event,
    frame_progress_cb: Callable[[int, float], None],
    status_cb: Callable[[str], None],
) -> int:
    """截帧统一入口：优先流式，失败或 0 帧时自动回退到「先下载再截帧」。

    这是保证"一定能出图"的核心：
      1. 先尝试直接对远程流截帧（快，不占磁盘）；
      2. 若产出 0 帧 / ffmpeg 报错（常见于 B站 CDN、部分 m3u8、防盗链），
         自动改为把视频下载到临时文件再截帧；
      3. 两条路都失败才向上抛错。
    """
    # 本地文件：无需回退，直接截帧
    if "://" not in stream.url:
        return extract_frames(
            stream=stream, out_dir=out_dir, prefix=prefix, interval=interval,
            ffmpeg_path=ffmpeg_path, duration=duration,
            cancel_event=cancel_event, progress_cb=frame_progress_cb,
        )

    # B 站已知无法流式读取，直接走下载路径，省去一次必然失败的尝试
    if not _is_bilibili(original_url):
        try:
            status_cb("[截帧] 尝试直接读取视频流…")
            return extract_frames(
                stream=stream, out_dir=out_dir, prefix=prefix, interval=interval,
                ffmpeg_path=ffmpeg_path, duration=duration,
                cancel_event=cancel_event, progress_cb=frame_progress_cb,
                stall_timeout=STALL_TIMEOUT,      # 拉不动就及时止损
            )
        except Cancelled:
            raise
        except Stalled as e:
            if cancel_event.is_set():
                raise Cancelled()
            status_cb(f"[截帧] {e}")
            for f in out_dir.glob(f"{prefix}_*.jpg"):
                try:
                    f.unlink()
                except Exception:
                    pass
        except Exception as e:
            if cancel_event.is_set():
                raise Cancelled()
            status_cb(f"[截帧] 直接读取失败（{str(e).splitlines()[0][:120]}）")
            # 清掉可能残留的半成品，避免影响回退后的计数
            for f in out_dir.glob(f"{prefix}_*.jpg"):
                try:
                    f.unlink()
                except Exception:
                    pass

    status_cb("[截帧] 改用「先下载再截帧」模式…")
    return extract_frames_fallback(
        stream=stream,
        original_url=original_url,
        out_dir=out_dir,
        prefix=prefix,
        interval=interval,
        ffmpeg_path=ffmpeg_path,
        duration=duration,
        cancel_event=cancel_event,
        frame_progress_cb=frame_progress_cb,
        download_progress_cb=status_cb,
    )
