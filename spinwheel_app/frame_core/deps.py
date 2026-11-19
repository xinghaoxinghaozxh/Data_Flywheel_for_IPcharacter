"""依赖检测：定位 ffmpeg / ffprobe 可执行文件，检查 yt-dlp 是否可用。

查找顺序：
1. 程序目录下的 bin/ 子目录（便于随程序打包分发）
2. 系统 PATH
3. Windows 上一些常见安装位置
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path


def _app_dir() -> Path:
    """返回程序所在目录（兼容 PyInstaller 打包后的情形）。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def _candidate_dirs() -> list[Path]:
    dirs = [
        _app_dir(),
        _app_dir() / "bin",
        _app_dir() / "runtime" / "bin",
        # PyInstaller onedir 打包后，随包分发的 ffmpeg 放在 _internal/bin 下，
        # 这样发布目录顶层只留一个 exe，对普通用户更友好
        _app_dir() / "_internal" / "bin",
    ]
    if os.name == "nt":
        dirs += [
            Path(r"C:\ffmpeg\bin"),
            Path(r"C:\Program Files\ffmpeg\bin"),
        ]
    return dirs


def _find_binary(name: str) -> str | None:
    exe = name + (".exe" if os.name == "nt" else "")
    # 1 & 3. 候选目录
    for d in _candidate_dirs():
        p = d / exe
        if p.is_file():
            return str(p)
    # 2. 系统 PATH
    found = shutil.which(name) or shutil.which(exe)
    if found:
        return found
    return None


def find_ffmpeg() -> str | None:
    return _find_binary("ffmpeg")


def find_ffprobe() -> str | None:
    return _find_binary("ffprobe")


def ytdlp_available() -> bool:
    try:
        import yt_dlp  # noqa: F401
        return True
    except Exception:
        return False


def ytdlp_version() -> str | None:
    try:
        import yt_dlp
        return getattr(getattr(yt_dlp, "version", None), "__version__", "unknown")
    except Exception:
        return None


def creation_flags() -> int:
    """Windows 下隐藏子进程控制台窗口。"""
    if os.name == "nt":
        return getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return 0


def init_ssl_certs() -> str | None:
    """确保 HTTPS 请求能通过证书校验。

    自带 runtime / PyInstaller 打包后往往没有系统 CA 根证书，
    会导致 yt-dlp 解析 https 链接时报 CERTIFICATE_VERIFY_FAILED。
    这里把 certifi 的根证书显式设置到环境变量里，供 ssl 模块使用。

    返回实际使用的证书文件路径（找不到则返回 None）。
    """
    ca = None

    # 1) certifi（首选，随程序打包）
    try:
        import certifi
        p = Path(certifi.where())
        if p.is_file():
            ca = str(p)
    except Exception:
        pass

    # 2) 程序目录下随包分发的 cacert.pem（PyInstaller 场景兜底）
    if not ca:
        for d in (_app_dir(), _app_dir() / "certs", _app_dir() / "_internal"):
            p = d / "cacert.pem"
            if p.is_file():
                ca = str(p)
                break

    if ca:
        # ssl 模块与 requests/urllib3 都会读取这些环境变量
        os.environ.setdefault("SSL_CERT_FILE", ca)
        os.environ.setdefault("REQUESTS_CA_BUNDLE", ca)
        os.environ.setdefault("CURL_CA_BUNDLE", ca)
    return ca


def check_all() -> dict:
    """返回依赖检测结果字典。"""
    ffmpeg = find_ffmpeg()
    ffprobe = find_ffprobe()          # 可选：没有时用 ffmpeg 探测时长
    ytdlp = ytdlp_available()
    missing = []
    if not ffmpeg:
        missing.append("ffmpeg")
    if not ytdlp:
        missing.append("yt-dlp")
    return {
        "ffmpeg": ffmpeg,
        "ffprobe": ffprobe,
        "ytdlp": ytdlp,
        "ytdlp_version": ytdlp_version(),
        "missing": missing,
        "ok": len(missing) == 0,
    }
