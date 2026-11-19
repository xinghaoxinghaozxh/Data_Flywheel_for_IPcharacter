# -*- coding: utf-8 -*-
r"""
把 spinwheel_app 打包成 exe（版权 IP 数据飞轮，双击即可运行，不需要 Python）。

用法：
    python build_spinwheel_exe.py

产物：
    release\版权IP数据飞轮\版权IP数据飞轮.exe   （整个文件夹一起拷走）

注意：
  1. 重建时先把旧目录改名（不删除），绕开批量删除保护。
  2. 目标目录被占用（软件正开着）时，自动打到 release\_暂存_xxx 下。
"""
import os
import subprocess
import sys
import time

W = os.path.dirname(os.path.abspath(__file__))
APP = os.path.join(W, "spinwheel_app")
DIST = os.path.join(W, "release")
NAME = "版权IP数据飞轮"
TARGET = os.path.join(DIST, NAME)
BUILD = os.path.join(W, "_pyi_build_spin")
LOG = os.path.join(W, "_build_spin.log")

CANDIDATES = [
    os.path.join(os.path.dirname(sys.executable), "pyinstaller.exe"),
    os.path.join(os.path.dirname(sys.executable), "Scripts", "pyinstaller.exe"),
    r"C:\Users\EDY\.workbuddy\binaries\python\envs\default\Scripts\pyinstaller.exe",
]
PYI = next((p for p in CANDIDATES if os.path.isfile(p)), None)
if PYI is None:
    print("找不到 pyinstaller，请先执行：pip install pyinstaller")
    sys.exit(2)

if not os.path.isfile(os.path.join(APP, "app.py")):
    print("找不到 spinwheel_app/app.py")
    sys.exit(2)


def stage_old(target):
    """把上一版产物挪走（不删除）。成功返回 True；被占用挪不动返回 False。"""
    if not os.path.isdir(target):
        return True
    stamp = time.strftime("%m%d-%H%M%S")
    old = os.path.join(DIST, "_旧版本_飞轮_" + stamp)
    n = 1
    while os.path.exists(old):
        old = os.path.join(DIST, "_旧版本_飞轮_%s_%d" % (stamp, n))
        n += 1

    try:
        os.rename(target, old)
        print("旧版本已改名：%s" % os.path.basename(old))
        print("  （确认新版能用之后，这个文件夹可以直接删掉）")
        return True
    except Exception as e:
        print("整个目录改名不行（%s），改成逐个搬内容…" % str(e)[:60])

    os.makedirs(old, exist_ok=True)
    moved, stuck = [], []
    for name in sorted(os.listdir(target)):
        try:
            os.rename(os.path.join(target, name), os.path.join(old, name))
            moved.append(name)
        except Exception as e:
            stuck.append("%s(%s)" % (name, str(e)[:40]))
    print("  搬走 %d 项；搬不动：%s" % (len(moved), stuck or "无"))
    if stuck:
        for name in moved:
            try:
                os.rename(os.path.join(old, name), os.path.join(target, name))
            except Exception:
                pass
        try:
            os.rmdir(old)
        except Exception:
            pass
        return False
    try:
        os.rmdir(target)
    except Exception as e:
        print("  清不掉空目录：%s" % str(e)[:80])
        return False
    print("旧版本已挪到：%s" % os.path.basename(old))
    return True


def main():
    target = TARGET
    distpath = DIST
    if not stage_old(TARGET):
        distpath = os.path.join(DIST, "_暂存_飞轮_" + time.strftime("%m%d-%H%M%S"))
        target = os.path.join(distpath, NAME)
        print("")
        print("!" * 62)
        print("目标目录正被占用 —— 软件应该还开着，所以文件改不了名、也覆盖不了。")
        print("这次把新版打到：")
        print("   %s" % target)
        print("")
        print("→ 关掉正在运行的那个软件，再跑一次本脚本，")
        print("  它就会把新版放回标准目录：release\\%s\\" % NAME)
        print("!" * 62)
        print("")

    cmd = [
        PYI,
        "--noconfirm", "--clean",
        "--windowed",
        "--name", NAME,
        "--add-data", os.path.join(APP, "templates") + ";templates",
        "--add-data", os.path.join(APP, "static") + ";static",
        "--add-data", os.path.join(APP, "train_gpt_class_ip_verify.py") + ";.",
        "--exclude-module", "webview",
        "--exclude-module", "clr",
        "--exclude-module", "pythonnet",
        "--exclude-module", "tkinter",
        "--exclude-module", "numpy",
        "--exclude-module", "matplotlib",
        "--hidden-import", "xlrd",
        # ---- 视频截帧任务 ----
        # frame_core 是 app.py 内函数里动态 import 的，显式声明避免漏打包
        "--hidden-import", "frame_core",
        "--hidden-import", "frame_core.deps",
        "--hidden-import", "frame_core.errors",
        "--hidden-import", "frame_core.extractor",
        # yt-dlp 的站点解析器是运行时动态导入，必须整包收集
        "--collect-submodules", "yt_dlp",
        # ---- 图片搜索下载任务 ----
        # crawl_core 同样是函数内动态 import，显式声明
        "--hidden-import", "crawl_core",
        "--hidden-import", "crawl_core.keywords",
        "--hidden-import", "crawl_core.engines",
        "--hidden-import", "crawl_core.download",
        # 打包环境没有系统 CA 根证书，把 certifi 的证书一起带上
        "--collect-data", "certifi",
        "--distpath", distpath,
        "--workpath", BUILD,
        "--specpath", BUILD,
        os.path.join(APP, "app.py"),
    ]

    # 精简版 ffmpeg（只带 ffmpeg.exe，不带 ffprobe：核心代码会自动退化探测时长）
    ffmpeg_src = os.path.join(APP, "bin", "ffmpeg.exe")
    if os.path.isfile(ffmpeg_src):
        cmd[1:1] = ["--add-data", ffmpeg_src + ";bin"]
        print("随包携带 ffmpeg.exe：%.1f MB" % (os.path.getsize(ffmpeg_src) / 1048576.0))
    else:
        print("!" * 62)
        print("警告：找不到 spinwheel_app/bin/ffmpeg.exe，打出来的包跑不了视频截帧！")
        print("!" * 62)

    t0 = time.time()
    with open(LOG, "w", encoding="utf-8") as f:
        f.write("cwd = %s\n" % APP)
        f.write("cmd = %s\n\n" % " ".join(cmd))
        f.flush()
        p = subprocess.run(cmd, cwd=APP, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, text=True,
                           encoding="utf-8", errors="replace")
        f.write(p.stdout or "")
        f.write("\n\nreturncode = %s\n耗时 %.1f 秒\n"
                % (p.returncode, time.time() - t0))
        rc = p.returncode

    print("打包%s，耗时 %.1f 秒" % ("成功" if rc == 0 else "失败", time.time() - t0))
    print("完整日志：%s" % LOG)

    exe = os.path.join(target, NAME + ".exe")
    if rc == 0 and os.path.isfile(exe):
        print("产物：%s  (%.1f MB)" % (exe, os.path.getsize(exe) / 1048576.0))
    else:
        print("没有生成 exe。日志末尾：")
        for line in open(LOG, encoding="utf-8", errors="replace").read().split("\n")[-18:]:
            print("  " + line[:170])
    return rc


if __name__ == "__main__":
    sys.exit(main())
