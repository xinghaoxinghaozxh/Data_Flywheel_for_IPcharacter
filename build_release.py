# -*- coding: utf-8 -*-
r"""
跨平台打包（GitHub Actions 用）：Windows / macOS 共用一份脚本。

用法：
    python build_release.py --ffmpeg <ffmpeg可执行文件路径> --platform win|mac --tag 2026-12-17

产物：
    dist/版权IP数据飞轮-<平台>-<tag>.zip
    Windows: 包内 版权IP数据飞轮/版权IP数据飞轮.exe + _internal/ + bin/ffmpeg.exe
    macOS  : 包内 版权IP数据飞轮.app/  (含 bin/ffmpeg，已做 ad-hoc 签名)

说明：
  - ffmpeg 由外部传入（CI 里用 imageio-ffmpeg 取），避免把 100MB 二进制提交进仓库。
  - ffmpeg 不通过 --add-data 塞进 bundle，而是打包后放到 exe 同级 bin/ 下，
    这样 frame_core/deps.py 的 _app_dir()/bin 一定能找到（不受 PyInstaller 资源目录差异影响）。
"""
import argparse
import os
import shutil
import subprocess
import sys
import time
import zipfile

# CI（尤其 Windows runner）的控制台默认是 cp1252，打印中文会直接抛 UnicodeEncodeError。
# 强制 UTF-8，保证脚本在 Windows / macOS 上行为一致。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except Exception:
        pass

W = os.path.dirname(os.path.abspath(__file__))
APP = os.path.join(W, "spinwheel_app")
DIST = os.path.join(W, "dist")
NAME = "版权IP数据飞轮"
BUILD = os.path.join(W, "_pyi_build_release")
SEP = os.pathsep          # Windows ';' / macOS ':'


def find_pyinstaller():
    cands = [
        os.path.join(os.path.dirname(sys.executable), "pyinstaller.exe"),
        os.path.join(os.path.dirname(sys.executable), "Scripts", "pyinstaller.exe"),
        os.path.join(os.path.dirname(sys.executable), "pyinstaller"),
    ]
    for p in cands:
        if os.path.isfile(p):
            return p
    return "pyinstaller"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ffmpeg", required=True, help="ffmpeg 可执行文件路径")
    ap.add_argument("--platform", required=True, choices=["win", "mac"])
    ap.add_argument("--tag", required=True, help="版本标记，如 2026-12-17")
    args = ap.parse_args()

    is_win = args.platform == "win"
    plat_label = "Windows-x64" if is_win else "macOS-arm64"
    if not os.path.isfile(args.ffmpeg):
        print("ffmpeg 不存在：%s" % args.ffmpeg)
        return 2

    cmd = [
        find_pyinstaller(),
        "--noconfirm", "--clean",
        "--windowed",
        "--name", NAME,
        "--add-data", os.path.join(APP, "templates") + SEP + "templates",
        "--add-data", os.path.join(APP, "static") + SEP + "static",
        "--add-data", os.path.join(APP, "train_gpt_class_ip_verify.py") + SEP + ".",
        "--exclude-module", "webview",
        "--exclude-module", "clr",
        "--exclude-module", "pythonnet",
        "--exclude-module", "tkinter",
        "--exclude-module", "numpy",
        "--exclude-module", "matplotlib",
        "--hidden-import", "xlrd",
        "--hidden-import", "frame_core",
        "--hidden-import", "frame_core.deps",
        "--hidden-import", "frame_core.errors",
        "--hidden-import", "frame_core.extractor",
        "--collect-submodules", "yt_dlp",
        "--hidden-import", "crawl_core",
        "--hidden-import", "crawl_core.keywords",
        "--hidden-import", "crawl_core.engines",
        "--hidden-import", "crawl_core.download",
        "--collect-data", "certifi",
        "--distpath", DIST,
        "--workpath", BUILD,
        "--specpath", BUILD,
        os.path.join(APP, "app.py"),
    ]

    t0 = time.time()
    log_path = os.path.join(W, "_build_release_%s.log" % args.platform)
    print("开始打包 %s ..." % plat_label, flush=True)
    with open(log_path, "w", encoding="utf-8") as f:
        f.write("cmd = %s\n\n" % " ".join(cmd))
        p = subprocess.run(cmd, cwd=APP, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, text=True,
                           encoding="utf-8", errors="replace")
        f.write(p.stdout or "")
        f.write("\nreturncode = %s\n" % p.returncode)

    if p.returncode != 0:
        print("打包失败，日志尾部：")
        for line in open(log_path, encoding="utf-8", errors="replace").read().split("\n")[-30:]:
            print("  " + line[:180])
        return p.returncode

    # 定位产物 + 放 ffmpeg
    if is_win:
        exe_dir = os.path.join(DIST, NAME)
        exe = os.path.join(exe_dir, NAME + ".exe")
        bin_dir = os.path.join(exe_dir, "bin")
        ff_dst = os.path.join(bin_dir, "ffmpeg.exe")
        pack_root = exe_dir
    else:
        app_bundle = os.path.join(DIST, NAME + ".app")
        exe_dir = os.path.join(app_bundle, "Contents", "MacOS")
        exe = os.path.join(exe_dir, NAME)
        bin_dir = os.path.join(exe_dir, "bin")
        ff_dst = os.path.join(bin_dir, "ffmpeg")
        pack_root = app_bundle

    if not os.path.exists(exe) and not os.path.exists(exe_dir):
        print("找不到打包产物：%s / %s" % (exe, exe_dir))
        return 3

    os.makedirs(bin_dir, exist_ok=True)
    shutil.copy2(args.ffmpeg, ff_dst)
    if not is_win:
        os.chmod(ff_dst, 0o755)
        if os.path.isfile(exe):
            os.chmod(exe, 0o755)
        # macOS ad-hoc 签名，减少「已损坏」提示；首次打开仍需右键→打开
        try:
            subprocess.run(["codesign", "--force", "--deep", "--sign", "-", pack_root],
                           capture_output=True, text=True)
            print("已做 ad-hoc 签名", flush=True)
        except Exception as e:
            print("签名跳过：%s" % str(e)[:100], flush=True)

    # 打 zip
    os.makedirs(DIST, exist_ok=True)
    # 文件名用纯 ASCII：GitHub Actions 的 artifact 上传/下载对中文文件名处理不稳定，
    # 之前「版权IP数据飞轮-...」被截成了「IP.-...」。平台的说明放在 Release 文案里即可。
    zip_name = "DataFlywheel-%s-%s.zip" % (plat_label, args.tag)
    zip_path = os.path.join(DIST, zip_name)
    if os.path.exists(zip_path):
        os.remove(zip_path)
    print("压缩：%s" % zip_name, flush=True)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for root, dirs, files in os.walk(pack_root):
            if "__pycache__" in dirs:
                dirs.remove("__pycache__")
            for fn in files:
                fp = os.path.join(root, fn)
                rel = os.path.relpath(fp, os.path.dirname(pack_root))
                z.write(fp, rel)

    size_mb = os.path.getsize(zip_path) / 1048576.0
    print("完成：%s (%.1f MB)，耗时 %.1f 秒" % (zip_path, size_mb, time.time() - t0), flush=True)
    # 供 CI 读取的输出
    with open(os.path.join(W, "_release_out_%s.txt" % args.platform), "w", encoding="utf-8") as f:
        f.write(zip_path + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
