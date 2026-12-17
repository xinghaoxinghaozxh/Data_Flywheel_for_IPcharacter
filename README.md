# 版权 IP 数据飞轮

一个本地跑的数据标注工具，把「IP 角色」相关的五类活儿收在一个界面里：任务排队执行，结果按任务分开存，中断了能续跑。

> 纯本地工具：图片、表格、结果都在自己电脑上，只有 AI 核验 / 标注会调用你配置的大模型接口。

## 直接下载用（Windows / macOS）

不想配环境的话，到本仓库的 [Releases 页面](../../releases/latest) 下载对应系统的安装包，每个包都已经自带视频截帧需要的 ffmpeg，解压即可用：

| 系统 | 下载文件 | 打开方式 |
|---|---|---|
| Windows 10/11 | `DataFlywheel-Windows-x64-*.zip` | 解压后双击 `版权IP数据飞轮.exe`，整个文件夹一起用，不要只拷 exe |
| macOS（Apple 芯片 M1/M2/M3） | `DataFlywheel-macOS-arm64-*.zip` | 解压后把 `版权IP数据飞轮.app` 拖进「应用程序」，首次右键→打开 |

第一次打开软件后，点左下角「设置」填模型接口地址、模型名和 API Key。

> macOS 首次打开若提示「无法打开，因为来自身份不明的开发者」，右键点图标选「打开」即可——这是系统对未签名软件的正常提示，不是文件损坏。

> 旧版的 `dist/DataFlywheel-win64-2026-12-02.zip`（不含 ffmpeg）仍留在仓库里留档，新用户请用 Releases 里的包。

## 五类任务

| 类型 | 定位 | 干什么 | 要模型 |
|---|---|---|---|
| 角色IP核验 | 白样本标注 | AI 判断图中角色与初始标签所指角色是否一致，看重「错例的准确率」，用来获取易误杀白样本 | 是 |
| 多角色标注 | 黑样本标注 | AI 标注单张图中的多个版权角色，用来获取多标签的黑样本 | 是 |
| 视频截帧 | 黑样本获取 | 用 ffmpeg 对视频链接定时截帧，用来获取原始作品里的真实黑样本 | 否 |
| 人工评测 | 标注辅助 | 完成评测过程中的数据分类、抽样、过程记录、结果计算 | 否 |
| 图片搜索下载 | 黑样本获取 | 搜索引擎关键词爬取，用来获取百度 / bing 中的真实样本 | 否 |

配套能力：

- **评测结果转 AI 任务**：人工评测结束后，把「错误 / 无标记」的数据一键转成核验任务，把「正确」的数据转成多角色标注任务。
- **人工挑图 / 纠错**：截帧和搜图任务带图片墙，勾选批量删错图；核验和多角色任务可以把人工修正写进结果表（追加「最终结果」「人工纠错」两列）。
- **断点续跑**：任务中断后重开，已完成的跳过，结果边跑边写。
- **空命中自动完成**：评测任务里某条规则命中 0 条，该组直接标记完成，不占着"待标注"。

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
build_spinwheel_exe.py           本地打包脚本（Windows，ffmpeg 需自行放到 bin/）
build_release.py                 双平台打包脚本（GitHub Actions 调用）
.github/workflows/build-release.yml  打 v* 标签自动构建 Win/Mac 包并发到 Releases
dist/                            历史 Windows 包留档
```

## 本地运行（开发）

```bash
pip install -r spinwheel_app/requirements.txt
python spinwheel_app/app.py
```

浏览器会自动打开。

## 补 ffmpeg（仅本地打包 / 源码运行时需要）

Releases 里的安装包已自带 ffmpeg，不用看这段。只有自己用 `build_spinwheel_exe.py` 打包或直接跑源码时才需要：

1. 下载 <https://www.gyan.dev/ffmpeg/builds/> 的 `ffmpeg-release-essentials.zip`
2. 解压出其中的 `bin/ffmpeg.exe`
3. 放进 `spinwheel_app/bin/ffmpeg.exe`（本地打包脚本会自动带上）

不放也能用，只是截帧任务会提示找不到 ffmpeg；其余四类任务不受影响。

## 自己打包

```bash
python build_spinwheel_exe.py
```

产物在 `release/版权IP数据飞轮/`，PyInstaller 的 onedir 模式，**整个文件夹**才能跑（`_internal` 里是运行时和 ffmpeg）。

## 配置与数据位置

- 任务结果：默认 `文档/版权IP数据飞轮/<任务名>/`，可在设置里改
- 程序配置：`%APPDATA%/版权IP数据飞轮/config.json`（API Key 不写入磁盘）
- 每个任务目录自带 `task.json`、源表副本、`输出/`，拷走这个文件夹就能在另一台机器上继续用

## 说明

- 模型接口按 OpenAI 兼容格式调用（`/v1/chat/completions`），换模型改设置里的模型名即可。
- 图片搜索依赖百度 / bing 的公开搜索结果，站点改版或限流时可能拿不到图，失败会记进清单，不影响其他角色。
- 长期不操作不会退出程序：界面心跳断了 30 分钟才做兜底退出，电脑休眠唤醒也会自动恢复。
- 请遵守图片来源站点的使用条款，下载的图片仅用于内部数据评估。

## 更新记录

- **2026-12-17**：图片框宽 / 高改为各自独立调节，可分别输入任意数值（宽 90–1000、高 70–1000），带一键还原；新增 GitHub Actions 自动打包，Releases 同时提供 Windows / macOS 双平台安装包（自带 ffmpeg）。
- **2026-12-02**：修复核验模式人工纠错不落盘（写入后计数清零、表里「人工纠错」全为否）；首页文案与布局调整；搜索框不再被浏览器自动填充。
- **2026-11-26**：评测全部完成自动转「已完成」、点完成自动跳下一组、未配 Key 弹快捷配置；前端文案大幅精简。
- **2026-11-18**：新增「图片搜索下载」任务；新增「评测结果转 AI 标注任务」。
- **2026-11-16**：新增「人工评测」任务。
