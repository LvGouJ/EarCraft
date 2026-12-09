# EarCraft 1.0 · 从零到高阶英语精听训练引擎

EarCraft 1.0 是一套练习英语精听与真实迁移能力的训练工具，提供 Windows 本机工作台、局域网浏览器访问和移动端离线独立 App。训练覆盖 L0 动作入门、核心连读弱读和多人议题讨论。

## 核心特点

- **Windows 本机架构（默认绑定 `127.0.0.1`，可显式开启局域网，零外部强依赖）**
  - 优先探测本机 `starlette` / `uvicorn`；若缺失或指定 `--engine stdlib`，无缝回落到 Python 标准库 `ThreadingHTTPServer`。
  - 双引擎共用同一套 RFC 字节范围流式逻辑，完整支持 `HTTP 206 Partial Content`、`Accept-Ranges: bytes`、`Content-Range` 与 `416 Range Not Satisfiable`。
  - 数据层使用标准库 `sqlite3`（WAL 模式 + 外键约束）；前端为零外部 CDN / 字体 URL 的原生 HTML/CSS/JS，配备自定义 `favicon.svg` 与 `@media (prefers-reduced-motion: reduce)` 无障碍支持。
- **统一 4 对象 SQLite 数据模型（贯穿 L0 → 高阶）**
  1. `Clip`：`id, asset_ref, start_ms, end_ms, source_rights, turns[]`（每条话轮包含 `speaker_id, start_ms, end_ms, text, text_status`，原生支持重叠抢话与毫秒级统一坐标）。
  2. `ListeningPoint`：`id, skill_line`（`语流识别` / `连续理解` / `跨口音与声场适应` / `语用与互动修复`）、`target`、`examples[]`（关联 `clip_id` 与局部或跨话轮 `evidence_spans[]`）。
  3. `Task`：`id, version, clip_id, point_ids[], prompt, response_type, items[], rubric, playback_policy, hints[]`。
  4. `ReviewAttempt`：`id, task_id, task_version, mode`（`first_practice` / `same_clip_recovery` / `next_day_transfer`）、作答与逐题得分、`playback`（播放次数、倍速记录、跳转与字幕/提示曝光记录）、`outcome`。
- **北极星指标：严格迁移率**
  - 仅在同时满足以下 5 项条件时计入对应能力线分子/分母（如 `语流识别 3/4`）：
    1. `next_day_transfer` 模式，或留出新说话人盲测首练（`first_practice` 且 `is_holdout_speaker=True`）；
    2. 全程 `1.0×` 原速；
    3. 无字幕曝光；
    4. 无提示曝光；
    5. 完整首播后提交。
  - **原句听回来（`same_clip_recovery`）** 与普通首练（`first_practice`）**严格拆开统计**，防止“反复听同一句背熟文本”掩盖真实迁移能力。
- **每天 20 分钟 4 段训练闭环**
  1. **开场 3 分钟换人复测**：锁 `1.0×`、单次播放、隐藏字幕与提示，实时亮显严格迁移 4 项准入条件状态。
  2. **5 分钟完整材料盲听**：全程隐藏原文，按 `M` 键不暂停随手记录卡点。
  3. **7 分钟只修 1–2 个卡点**：从全部卡点中自选最多 2 个聚焦精修，按 `R` 重播上下文（支持 A/B 循环开关），按 `H` 逐级揭晓最小语义/声学/关键片段（`<mark>` 核心片段），最后**关字并 `1.0×` 回听整句**完成回收。
  4. **5 分钟换人验收**：使用留出说话人或新声场素材进行盲测，实时刷新严格迁移率与待迁移验收队列。
  - 原生 `<audio>` 播放器默认开启 `preservesPitch = true` 支持保音高调速，支持快捷键：`Space`（播放/暂停）、`M`（标卡点）、`R`（重播上下文）、`H`（揭晓最小提示）。
  - 侧边栏提供 20 分钟真实节奏倒计时（超时仅温和提醒不打断作答），话轮列表支持按说话人分色并随播放实时高亮（在重叠抢话区间同时亮起双方）。
- **看板与导入闭环**
  - **严格迁移看板**：展示「待迁移验收队列」（已听回原句或盲听未过时可一键直达第 4 阶段换人验收）、最薄弱能力线提示、按模式筛选记录、逐题详情展开与本地 JSON 报告导出。
  - **本地导入与清理**：支持一键导出校准后的 `.srt` 字幕，以及在题库中安全级联删除用户本地导入素材（内置三套演示素材受保护不可删）。

## 快速启动

默认端口 `8765` 被占用时，启动器和 `server.py` 会自动向上寻找空闲端口（最多 50 次，再由系统分配），并打印实际访问地址。需要固定端口时用 `python server.py --strict-port`；端口被占用会明确报错退出。直接用 Python 启动时，可加 `--open-browser` 在服务就绪后自动打开浏览器。

```powershell
# 一键启动（自动打开 http://127.0.0.1:8765/）
.\start.ps1

# 或仅启动后台服务不自动开浏览器
.\start.ps1 -NoBrowser

# 也可以直接用 Python 启动（默认优先 Starlette + Uvicorn）
python server.py

# 强制使用零第三方依赖的标准库 ThreadingHTTPServer
python server.py --engine stdlib
```

默认只绑定 `127.0.0.1:8765`；加 `--lan` 或 `-Lan` 后才允许局域网设备连接。首次启动会自动初始化 `data/earcraft.sqlite3` 并加载三套内置示例包。

### Windows 免装 Python 便携桌面版 (`EarCraft.exe`)

在 GitHub Actions 的 **Build EarCraft Windows EXE** 工作流中下载 `EarCraft-1.0.0-windows-x64`，解压 ZIP 后双击 `EarCraft/EarCraft.exe`。无需安装 Python，程序使用标准库引擎，就绪后自动打开默认浏览器；端口被占会自动换空闲端口。保持控制台窗口开启，关闭此窗口即可安全退出并释放端口。命令行加 `--no-browser` 可关闭自动打开浏览器。

双击同目录的 `启动局域网扫码版.bat`，在页面的「跨端连接」让同一 Wi-Fi 的手机或平板扫码；Windows 防火墙提示时允许 EarCraft 在专用网络上通信。

解压目录可写时，素材与成绩直接保存在程序旁的 `media/`、`data/`，整个目录可便携移动。目录只读时，程序会把初始素材和数据库复制到 `%LOCALAPPDATA%\EarCraft`（无此变量时用用户主目录下的 `EarCraft`），保留该目录中已有的成绩和文件。分发包包含素材、听力点和题目，个人作答记录不随包导出。

本地构建需安装 PyInstaller，然后运行 `python -B scripts/build_windows_exe.py`，生成 `dist/windows/EarCraft-1.0.0-windows-x64.zip`。仅验收资源可运行 `python -B scripts/build_windows_exe.py --stage-only dist/windows-stage`（输出目录须为空且位于项目内），无需安装 PyInstaller。云端构建会实际运行 EXE，检查首页、素材包、音频 Range 响应和端口占用回落。

## 纯离线独立 App（纯血鸿蒙 NEXT `.hap` 与安卓 `.apk`）

安装后，手机或平板可在飞行模式完成四段训练、逐句复盘和本地导入。内置素材随安装包分发，导入的音频、字幕和成绩保存在当前设备的 IndexedDB 中。支持 SRT/VTT 导入、手动新增话轮及校准后的 SRT 导出。桌面版可配置 whisper.cpp 生成转写草稿。跨端连接弹窗会显示离线状态，训练记录可在看板导出 JSON 备份。

- **纯血鸿蒙 NEXT（API 12+）**通过 DevEco Studio 配置调试签名并安装 `.hap`。 [鸿蒙构建与真机安装](apps/harmonyos/BUILD_HARMONYOS.md)
- **安卓（API 26+）**可从 GitHub Actions 下载调试 APK，或用 JDK 17 和 Android SDK 34 本地构建。 [安卓构建与安装](apps/android/BUILD_ANDROID.md)

桌面语料更新后，在项目根目录运行 `python -B scripts/build_mobile_bundle.py`，即可同时刷新双端的资源包。脚本也支持 `--target harmonyos`、`--target android` 或 `--output <dir>`。资源包包含素材、听力点、题目和对应音频，个人作答记录保留在原数据库中。用于分发的构建请使用获准随安装包分发的素材库。

App 在素材库为空时载入随包语料。覆盖安装会继续使用设备上已有的素材索引和成绩，验收更新后的语料请使用全新安装。清除 App 数据会同时移除设备上的导入与训练记录，看板可先导出成绩 JSON。

## 安卓手机与鸿蒙平板使用指南

电脑运行 EarCraft，安卓手机与鸿蒙平板连接同一 Wi-Fi，即可用浏览器训练和复盘，所有设备共用电脑上的语料和成绩。

### Wi-Fi 扫码连接

在项目目录运行：

```powershell
.\start.ps1 -Lan
# 不打开电脑浏览器
.\start.ps1 -Lan -NoBrowser
# 标准库引擎，无需第三方 Python 包
python server.py --lan --engine stdlib
# 可指定局域网网卡和端口
python server.py --lan --host 192.168.1.5 --port 9000 --engine stdlib
```

开启 LAN 时默认监听 `0.0.0.0`。启动器会打印局域网链接；在电脑页面点击「跨端连接」，用手机或平板相机扫描离线二维码，或复制局域网链接到设备浏览器。默认出口 IP 排在首位，多网卡时可尝试弹窗中的其他地址。

Windows 防火墙提示出现时，允许 Python 在**专用网络**上通信，确认所用 TCP 端口（默认 `8765`）可入站。如果仍打不开，检查两台设备是否连在同一 Wi-Fi、路由器是否开启访客隔离，以及 VPN 是否改变了默认出口。没有检测到局域网地址时，弹窗会提示重新连接 Wi-Fi 或使用 USB。

LAN 模式供可信局域网使用，同一网络内的访问者可以操作这份素材库和成绩；使用完毕停止服务，或去掉 `-Lan` 重新启动。本机与 LAN 两种模式均校验浏览器写入请求的 Origin；LAN 页面仅允许匹配请求主机的私有地址。

### USB：adb reverse

安卓设备开启开发者选项与 USB 调试，连接电脑并授权。电脑安装好 Android 平台工具后运行：

```powershell
.\start.ps1
# 在另一个终端运行，服务保持开启
adb reverse tcp:8765 tcp:8765
```

手机浏览器打开 `http://127.0.0.1:8765/`。若改了端口，将命令中的两个端口与访问地址一起修改。结束后可运行 `adb reverse --remove tcp:8765`。此方式无需 LAN 模式；鸿蒙设备是否支持 adb 取决于设备系统与开发工具，Wi-Fi 浏览器连接可独立使用。

### PWA 安装与离线范围

支持 PWA 的安卓浏览器可在菜单中选择「安装应用」或「添加到主屏幕」，支持的鸿蒙浏览器可添加桌面入口。页面声明独立窗口、任意方向与安全区适配，实际菜单和安装行为由浏览器决定。

Service Worker 只在浏览器认定的安全上下文中注册，例如 USB 转发后的本机地址或 Termux 本机访问。普通 Wi-Fi 私有 IP 的明文页面仍可训练、扫码和添加快捷方式，但通常不能启用 Service Worker 或完整 PWA 安装。缓存仅包含页面外壳；API、媒体、任何带 Range 请求头的请求以及 `206` 响应都不缓存。训练、读取成绩和播放音频需要连接运行中的 EarCraft 服务。

### 安卓 Termux 独立离线运行

先在 Termux 安装 Python，再将完整项目（包含 `earcraft/`、`static/`、`data/` 与 `media/`）复制到 Termux 主目录下的 `EarCraft/`：

```sh
pkg install python
cd ~/EarCraft
python -B server.py --engine stdlib
```

用手机浏览器打开 `http://127.0.0.1:8765/`。首次准备 Python 和项目后，已有演示与真实语料可独立离线使用，无需 pip 包。保持 Termux 服务运行；可在安卓电池设置中允许 Termux 后台运行，减少系统休眠中断播放。电脑成绩与手机本地副本各自保存，不会自动同步。

### 手机触控与平板横屏 / 分屏

安卓手机显示固定底部导航、紧凑顶栏和大尺寸播放 / 标记按钮，输入控件和时间轴适配触控。自由练习提供 `-3s` / `+3s`，严格盲测与聚焦单句模式继续遵守原有播放限制；浏览器拦截播放时会提示点击「播放」继续。

鸿蒙平板宽度达到 `921px` 时，训练步骤吸顶；题库点击「显示话轮与字幕」后，左侧播放器与答题、右侧吸顶可滚动话轮支持对照复盘。竖屏与分屏宽度为 `641–920px` 时，训练区改为单列，四阶段横排展示；更窄窗口使用手机布局。仅触屏设备隐藏桌面快捷键提示，连接键盘并使用精细指针时继续显示。媒体格式支持范围由设备浏览器决定，导入器同时接受音频和视频文件。

## 内置三套多声线演示包说明

`media/demo/` 下的音频通过 Windows 离线 `System.Speech`（`Microsoft Zira Desktop`）结合纯 Python OLA 音高/共振峰/声场滤波器生成（无 `System.Speech` 时自动回退到纯 Python 共振峰合成器），**明确标注为内置可运行演示音频**，方便开箱体验完整流程：

1. **L0 入门包 (`l0_actions`)**：高频动作指令（*Sit down, please / Stand up quickly / Open the window / Close the door*）+ 内联清晰 SVG 动作图 + Ben 男声留出换人复测。
2. **核心连读弱读包 (`core_connected`)**：覆盖 `could / couldn't`、`gonna / going to`、`did you`，完整走通盲听标点、最小声学/语义提示揭晓与咖啡馆新声线换人迁移。
3. **高阶多人讨论包 (`adv_meeting`)**：约 165 秒三人上线决策会议（含真实音频与时间窗重叠抢话 `650ms`、立场反转、委婉反对与澄清行动承诺），提交结构化四项作答后，可点击每题的证据条目直接跳播对应时间窗，并配 David 电话声场留出验收。

## 真实开源真人音频拉取工具

在项目目录运行以下命令，将首批 LibriSpeech 与 AMI 真人语料写入本机素材库：

```powershell
python -B scripts/fetch_real_corpus.py --preset starter

# 先联网下载并解析音频、预览统计，不写媒体文件和数据库
python -B scripts/fetch_real_corpus.py --preset starter --dry-run

# 按语料扩展；query 用于检索 LibriSpeech 主材料或 Tatoeba 英文短句
python -B scripts/fetch_real_corpus.py --corpus librispeech --query "home" --limit 3
python -B scripts/fetch_real_corpus.py --corpus ami --meeting EN2002a --limit 22
python -B scripts/fetch_real_corpus.py --corpus tatoeba --query "hello" --limit 4
python -B scripts/fetch_real_corpus.py --corpus tatoeba --query "hello" --license-csv data/sentences_with_audio.csv

# 使用工作目录内的另一套数据库与媒体目录
python -B scripts/fetch_real_corpus.py --preset starter --db data/real.sqlite3 --media-dir media
```

工具仅使用 Python 标准库，需要联网访问语料 API 和音频下载地址；默认数据库为 `data/earcraft.sqlite3`，媒体目录为 `media`。数据库和媒体输出路径须位于本项目内。重新运行使用确定性 ID 与 `upsert_*`，更新相同记录并保留既有作答记录，不改动三套内置演示包。摘要列出各包素材数、真实说话人数、毫秒级总时长、授权与本次 upsert 记录数；`review_attempts=0` 表示拉取工具不虚构学习记录。刷新页面即可选择新增的真人包。

- **LibriSpeech（`real_librispeech_core`）**：从 `openslr/librispeech_asr` 的 `all/test.clean` 选取 2–4 条短句，每句建立可播放的盲听任务；从 `test.other` 选取两条不同于主材料说话人的录音，分别用于热身和留出验收。原生 FLAC 存入 `media/real/librispeech/`，由 STREAMINFO 计算时长。四段训练覆盖语流识别、跨口音与声场适应；填空、提示与证据跳播均来自实际文本。热身和留出任务标记 `is_holdout_speaker=True`。
- **AMI（`real_ami_meeting`）**：默认会议 `EN2002a`。在 `ihm/test` 中分页检索同一会议，滑动选择约 10–22 条、3–4 位说话人的密集时间窗，优先 35–140 秒及真实重叠发言；只对超过 4 秒的无人发言空白压缩至 900ms，保留重叠负间隔。纯 Python 重采样、单声道叠加和峰值归一化生成 `media/real/ami/<meeting>_ihm.wav`。同会议的真实 `sdm/test` 另选约 4–8 条、15–35 秒远场素材，优先另一时间段，生成 `<meeting>_sdm_holdout.wav` 与热身前缀 `<meeting>_sdm_warmup.wav`；验收窗口排除热身已曝光的话轮。三类任务覆盖连续理解、跨声场适应、语用与互动修复。热身与验收标记 `is_holdout_speaker=True`，这里代表**真实远场声场留出**，可能复用主材料说话人。窗口长度与人数取决于指定会议及 API 返回的可用话轮；不足最低话轮数会报告错误。
- **Tatoeba（`real_tatoeba`）**：调用英文带音频搜索，只依据**音频条目**的明确授权放行 `CC-BY` / `CC BY` / `CC0`，拒绝 `NC`、`ND`、空值及未标注授权；句子文本的授权不代替录音授权。可提供官方 `sentences_with_audio.csv`（制表符分隔，列为 sentence id、audio id、username、license、attribution URL），按句子 ID 与音频 ID 联合查表。未通过授权检查不会下载 MP3；全部被拒绝时输出中文说明，不入库。合规短句存入 `media/real/tatoeba/`，生成逐句填空任务；不把未知说话人短句当作已核实的换人闭环。starter 默认只包含 AMI 与 LibriSpeech。

AMI 与 LibriSpeech 的 `source_rights` 均完整保存 `is_demo=False`、`corpus`、`license="CC-BY-4.0"`、`attribution` 和来源地址；Tatoeba 保存逐条核验的许可与署名。请随分发保留这些署名、许可及 AMI 混音/空白压缩的处理说明。前端以纯文本展示来源与授权，并显示绿色「真人语料」徽章；题库可删除真实语料和本地导入素材，内置演示包受保护。

来源与接口参考：[AMI 数据集](https://huggingface.co/datasets/edinburghcstr/ami)、[LibriSpeech 数据集](https://huggingface.co/datasets/openslr/librispeech_asr)、[Hugging Face 过滤分页接口](https://huggingface.co/docs/dataset-viewer/filter)、[Tatoeba 音频导出](https://tatoeba.org/en/downloads)。新增 `tests/test_real_corpus.py` 完全离线，通过注入 `fetch_json` / `fetch_bytes` 验证解析、混音、授权、入库和幂等性。

## 真实语料导入与授权核对流程

演示音频仅用于验证流程；真实进阶训练建议导入以下开源/研究语料，并在导入时于 `source_rights` 中如实登记来源与授权条款：

| 语料库 | 常见适用阶段 | 授权与核对要点 | 导入建议 |
|---|---|---|---|
| **Tatoeba** | L0 / 核心单句 | 单句文本多为 CC-BY 2.0 FR，**音频逐条授权可能不同**；下载时务必核对每条录音作者与 CC 署名要求，保留署名到 `source_rights`。 | 整理单句音频 + 自动生成的 `.srt`/`.vtt` 或 JSON 导入 `local_imports`。 |
| **Open Yap 1K** | 核心连读 / 日常口语 | 下载官方发布包前核对仓库 `LICENSE` 与允许用途（教学/研究/非商用限制等），记录版本号与出处 URL。 | 将切片音频与对应时间轴字幕拖入「本地导入器」，用全局偏移校准。 |
| **AMI Meeting Corpus** | 高阶多人会议 / 重叠发言 | 多为 CC-BY-4.0（需核对具体子集说明与署名要求）；多人麦位混音与人工转写可直接映射 `Clip.turns[]` 的重叠毫秒区间。 | 导出会议混合音频（如 `Mix-Headset.wav`）与分说话人 `.vtt`/`.srt`，保留 `<v Speaker>` 标签直接导入，时间轴天然支持重叠抢话。 |

## 本地媒体与 SRT/VTT 导入器说明

1. 打开顶栏 **「本地导入器」**，拖放或选择本地音视频（`WAV / MP3 / M4A / OGG / FLAC / WEBM / MP4`）及 `.srt` / `.vtt` 字幕（也支持直接粘贴字幕文本）。
2. 使用 **全局偏移（毫秒）** 一键校准音画/音字偏差，并在表格里逐条微调 `start_ms`、`end_ms`、`speaker_name`、文本及状态（`verified / draft / missing`），支持逐条试听。
3. **可选外部工具探测**：
   - `ffmpeg`：若本机 PATH 中存在，可用于扩展媒体检查/转码；未安装时可直接使用浏览器原生支持的音频格式，不影响核心使用。
   - `whisper.cpp`：若本机存在 `whisper-cli` / `whisper-cpp` 且设置环境变量 `EARCRAFT_WHISPER_MODEL` 指向本地 GGML 模型文件，点击「尝试生成转写草稿」会自动输出带时间戳的 `draft` 话轮；未安装时会明确提示原因并优雅降级到 SRT/VTT 导入或手动录入。

## 自动化验证

```powershell
# 运行全部后端与端到端单元测试
python -m unittest discover -s tests -v

# 校验前端 JS 语法
node --check static/l0_svgs.js
node --check static/app.js
```
