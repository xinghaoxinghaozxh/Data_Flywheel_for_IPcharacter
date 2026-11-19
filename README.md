# 版权 IP 数据飞轮

一个本地跑的数据标注工具，把「IP 角色」相关的五类活儿收在一个界面里：任务排队执行，结果按任务分开存，中断了能续跑。

> 纯本地工具：图片、表格、结果都在自己电脑上，只有 AI 核验 / 标注会调用你配置的大模型接口。

## 五类任务

| 类型 | 干什么 | 要不要模型 |
|---|---|---|
| 角色IP核验 | 判断图里的角色是不是初始标签说的那个，输出 正确 / 错例 / 存疑 | 要 |
| 多角色标注 | 列出图里全部可收录角色，一张图打多个标签（只做增量） | 要 |
| 视频截帧 | 按「标签 + 视频链接」批量截帧，同标签的图进同一个文件夹 | 不要 |
| 人工评测 | 按规则号抽样，人工逐张判对错，直接算准确率 | 不要 |
| 图片搜索下载 | 按角色名从百度 / 必应收图下载，按角色分文件夹 | 不要 |

另外两个配套能力：

- **评测结果转 AI 任务**：人工评测结束后，可以直接把「错误 / 无标记」的数据转成核验任务，把「正确」的数据转成多角色标注任务。
- **人工挑图**：截帧和搜图任务都带图片墙，勾选即可批量删除错图。

## 目录结构

```
spinwheel_app/
├── app.py                       后端（Flask，单文件）
├── templates/index.html         页面骨架 + 全部样式
├── static/app.js                前端逻辑
├── train_gpt_class_ip_verify.py 核验引擎（prompt、标签解析、模型调用）
├── frame_core/                  视频截帧（yt-dlp + ffmpeg 封装）
├── crawl_core/                  图片搜索下载（关键词 / 搜索引擎 / 下载转 JPG）
├── requirements.txt
└── README.md                    使用手册（给使用者看的）
build_spinwheel_exe.py           PyInstaller 打包脚本
```

## 本地运行

```bash
pip install -r spinwheel_app/requirements.txt
python spinwheel_app/app.py
```

浏览器会自动打开。第一次用先点左下角「设置」，填模型接口地址、模型名和 API Key（Key 不落盘）。

### 视频截帧需要 ffmpeg

仓库里**不带** `ffmpeg.exe`（100MB，超过仓库该放的东西）。用截帧功能前自己放一份：

1. 下载 <https://www.gyan.dev/ffmpeg/builds/> 的 `ffmpeg-release-essentials.zip`
2. 解压出其中的 `bin/ffmpeg.exe`
3. 放到 `spinwheel_app/bin/ffmpeg.exe`

不放也能用，只是截帧任务会提示找不到 ffmpeg；其余四类任务不受影响。

## 打包成 exe

```bash
python build_spinwheel_exe.py
```

产物在 `release/版权IP数据飞轮/`，整个文件夹一起拷走才能用（页面文件和 ffmpeg 都在里面）。

## 配置与数据位置

- 任务结果：默认 `文档/版权IP数据飞轮/<任务名>/`，可在设置里改
- 程序配置：`%APPDATA%/版权IP数据飞轮/config.json`（API Key 不写入）

## 说明

- 模型接口按 OpenAI 兼容格式调用（`/v1/chat/completions`），换模型改设置里的模型名即可。
- 图片搜索下载依赖百度 / 必应的公开搜索结果，站点改版或限流时可能拿不到图，失败会记进清单，不影响其他角色。
- 请遵守图片来源站点的使用条款，下载的图片仅用于内部数据评估。
