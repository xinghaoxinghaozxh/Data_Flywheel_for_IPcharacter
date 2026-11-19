"""共享的异常定义。"""


class Cancelled(Exception):
    """用户在运行时中断任务时抛出。"""
    pass


class Stalled(Exception):
    """流式截帧长时间没有任何进展（拉流拉不动）时抛出。

    典型场景：网络慢 / CDN 限速 / 防盗链半连接，ffmpeg 进程活着但既不出图
    也不推进播放位置。此时应当放弃流式截帧，改走"先下载再截帧"。
    """
    pass
