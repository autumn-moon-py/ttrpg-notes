# 跑团语音转写

本地语音转写工具：回放或实时转写跑团录音，在线声纹区分说话人，网页上可人工修正与命名说话人。目前收尾范围是转写与说话人归属，自动会议笔记与 LLM 整理功能暂时搁置（代码保留，不启用）。

## 能力

- 转写：Qwen3-ASR-1.7B + Qwen3-ForcedAligner，中文标点与字级时间戳准确；当前词表的专名会作为 system context 传给模型。
- 说话人：CAM++ 在线声纹 + 基频性别分析（男 <160Hz、女 >185Hz），按性别分组聚类，避免男女声被合并；回放用轮廓系数自动估计人数，也可用 `SPEAKER_COUNT` / `--speakers` 指定已知人数。自动标注性别，网页点击说话人或转写标签即可命名，名字会带进后续笔记。
- 句子连续性：turn 感知切句，标点断句 + 停顿门控换人 + 同说话人短间隔续句合并；实时输出通过 SSE 更新已合并的句子。
- 实时模式：麦克风与系统声混成一路，按静音切句，逐句转写入库，每 120 秒生成一次笔记；长时间静音时补写当前窗口。
- 回放模式：从录像抽音轨、整段转写并附说话人，按虚拟时钟推进生成笔记，支持断点续跑。
- 笔记：固定六章（剧情进展 / 线索 / 人物 / 地点 / 物品 / 待办）。每个窗口只提取新增条目，程序负责合并去重；累计超过上限时按章节规范重写整章。上限随本场时长动态计算。
- 人工修正：任意章节编辑后即锁定，模型与终稿整理都会跳过；单句转写可直接改，说话人标记保持不变。
- 词表：通用、规则包、模组包、会话四级作用域。加词后自动回刷历史转写与已生成笔记，并只重算受影响的窗口。
- 当前状态：转写链路已收尾；历史转写结果、实验会话与开发痕迹已清理，不保留。`start_live.bat` 默认设置 `LLM_DISABLED=1`，不调用笔记模型。

## 环境准备

Windows，Python 3.10，需要 NVIDIA 显卡（Qwen3-ASR 使用 CUDA，Turing 显卡用 fp16）。

```powershell
pwsh -NoProfile -File .\install.ps1 -Cuda -Diar
```

- `data/llm.env`：填 `LLM_API_KEY`，可配 `LLM_MODEL`、`LLM_SUMMARY_MODEL`、`LLM_BASE_URL`。
- `data/hf.env`：可配 `HF_ENDPOINT`、`HF_HOME`，也可写 `SPEAKER_THRESHOLD` 等配置（启动时自动加载）。
- Qwen3-ASR 模型（约 4.7G）与对齐模型（约 1.8G）从 ModelScope 下载：
  ```powershell
  .venv\Scripts\python.exe -c "from modelscope import snapshot_download; snapshot_download('Qwen/Qwen3-ASR-1.7B', local_dir='data/models/Qwen3-ASR-1.7B')"
  .venv\Scripts\python.exe -c "from modelscope import snapshot_download; snapshot_download('Qwen/Qwen3-ForcedAligner-0.6B', local_dir='data/models/Qwen3-ForcedAligner-0.6B')"
  ```
- 说话人声纹模型（CAM++，约 27MB）：`.\download-diar.ps1`，落在 `data/models/diar/`。
- Qwen3-ASR 依赖 `qwen-asr` 与 `torch>=2.6`。
- 自检：`.\doctor.ps1`，检查 torch/CUDA、qwen-asr、sherpa-onnx、Qwen 与声纹模型、密钥、端口。

## 运行

实时：

```powershell
pwsh -NoProfile -File .\run_live.ps1 -Module module_tinda -Profile 失乐园-第一车
# 狩魂者团：规则包传 shouhunzhe
pwsh -NoProfile -File .\run_live.ps1 -Rulebook shouhunzhe -Profile 失乐园-第一车
```

实时链路传入命名声纹档案后，会直接用档案做人声纹识别（不再在线聚类），并在每句转写后再用整段音频声纹复核；1 秒内且声纹无结果的短句会先拼接相邻语音再分类，仍不可靠则跟随前一句说话人。字幕里直接显示姓名；未传 `-Profile` 时退回在线聚类，可在网页手动标名。

未传 `-Rulebook` 时，`run_live.ps1` 会列出 `data/terms` 里的规则包供交互选择（直接回车默认 `coc7`）；由脚本调用等非交互环境自动使用 `coc7`。

可选：直接消费 Cueboard 按说话人分流的音频（不运行声纹分离模型，说话人身份由 Cueboard 提供；原麦克风+声纹分离链路仍可通过默认 `--input mic` 使用）：

```powershell
pwsh -NoProfile -File .\run_live.ps1 -Input cueboard -CueboardAddr 127.0.0.1:8767
```

双击 `start_live.bat` 可一键启动：只询问规则包、音频来源（麦克风 + 系统声 / Cueboard）和可选模组词表；端口、虚拟环境、UTF-8 与禁用 LLM 均使用固定默认值。需要 `-Profile`、`-Wav`、`-Port` 等完整参数时仍通过 `run_live.ps1` 传递。

无采集设备时可用 wav 按倍速模拟（参数换成实际 wav 路径）：

```powershell
pwsh -NoProfile -File .\run_live.ps1 -Module module_tinda -Wav .\path\to\audio.wav -Speed 8
```

回放：

```powershell
pwsh -NoProfile -File .\run.ps1 -Video "E:\...\录屏.mp4" -Speed 4 -Rulebook coc7 -Module module_tinda
# 已知人数时可直接指定，例如 5 人：
pwsh -NoProfile -File .\run.ps1 -Video "E:\...\录屏.mp4" -Start 0 -Duration 0 -Speakers 5 -TranscribeOnly
```

`run.ps1` 未传 `-Rulebook` 时同样会列出规则包供交互选择；非交互环境默认 `coc7`。

只转写不启动服务：

```powershell
pwsh -NoProfile -File .\run.ps1 -Video "E:\...\录屏.mp4" -Start 600 -Duration 600 -TranscribeOnly
```

其他：

```powershell
pwsh -NoProfile -File .\stop.ps1         # 停止占用 8765 端口的服务
pwsh -NoProfile -File .\diar.ps1 -Session 24   # 对已有会话重跑声纹聚类并挂说话人
pwsh -NoProfile -File .\diar.ps1 -Session 24 -Speakers 5  # 指定本场人数
pwsh -NoProfile -File .\gender.ps1 -Session 24 # 估计每个说话人性别，辅助命名
```

开发期的一次性工具与评估脚本（`finalize.py`、`scan.*`、`fix.ps1`、`probe*`、LLM 调试脚本等）已清理，不保留；根目录只保留运行入口。

网页：启动后自动打开 `http://127.0.0.1:8765`。三栏布局：左侧目录、说话人与工具；中间笔记与输入框；右侧转写。点击左侧「说话人」或转写中的说话人标签即可输入姓名；实时出现新说话人时列表会自动刷新。

## 转写与说话人

- 回放：Qwen3-ASR 整段转写并返回标点与字级时间戳，CAM++ 滑窗声纹给出说话人时间线；文本按“停顿门控换人 + 句末标点 + 120 字上限”切句，并合并同说话人短间隔续句。
- 实时：启动时先加载转写模型（约 10 秒）；能量 VAD 静音 1.4 秒或 25 秒上限切段，Qwen3-ASR 逐段转写；同说话人、间隔不超过 1.6 秒且合并后不超过 120 字的片段并入上一句，SSE 推送更新事件让网页原地刷新。
- 300 秒测试录屏实测（RTX 2080 Ti 22GB）：Qwen3-ASR 整段 RTF 0.051；10 秒分块 RTF 0.096，平均延迟 0.96 秒、p95 1.33 秒；5 秒分块平均 0.54 秒、p95 0.79 秒；加载约 10–12 秒，显存约 6GB。
- 在线声纹：300 秒音频约 7 秒（RTF 0.024），单窗口约 12–20ms。回放时会额外提取每窗基频（约 1.6ms/窗）做性别分组，再用轮廓系数自动估计人数；已知本场人数时建议用 `SPEAKER_COUNT` 或 `--speakers` 指定（例如 5），结果比自动估计稳定；并自动把性别写入说话人列表。说话人编号由聚类生成，重叠/短插话仍可能偏差，用网页手动命名即可固定。
- 回放的 `clip_key` 会带模型名（`Qwen3-ASR-1.7B_p1`），旧会话想补说话人可运行 `.\diar.ps1 -Session <id>`。
- 手动命名后会保存到 `data/speaker_profiles.json`（按录像所在文件夹名归档，该文件为本地私有数据，不纳入版本库）；之后同一文件夹的回放会按声纹自动匹配姓名，可用 `--profile` 指定档案名。当前本地保留了 `失乐园-第一车` 的声纹档案：王刚、秋月、杜若、怒月、小玉。

## 配置项

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `ASR_USE_TERMS` | `1` | 是否把词表专名作为上下文传给 Qwen3-ASR |
| `QWEN3_ASR_DIR` | `data/models/Qwen3-ASR-1.7B` | Qwen3-ASR 模型目录 |
| `QWEN3_ALIGNER_DIR` | `data/models/Qwen3-ForcedAligner-0.6B` | 时间戳对齐模型目录 |
| `QWEN3_DEVICE` / `QWEN3_DTYPE` | `cuda:0` / `float16` | Turing 显卡不支持 bf16 |
| `SPEAKER_THRESHOLD` | `0.25` | 在线声纹聚类余弦阈值，越大越容易分成新说话人 |
| `SPEAKER_MAX` | `8` | 最多说话人数 |
| `SPEAKER_THREADS` | `4` | 声纹模型 CPU 线程数 |
| `SPEAKER_COUNT` | `0` | 已知本场人数（如 `5`），`0` 为自动估计；也可用 `--speakers` 覆盖 |
| `SPEAKER_PROFILE` | 空 | 实时链路默认使用的命名声纹档案名，也可用 `run_live.ps1 -Profile` 指定 |
| `LLM_PROVIDER` | `deepseek` | 也支持 `ollama` |
| `LLM_MODEL` | `deepseek-flash` | 窗口提取用 |
| `LLM_SUMMARY_MODEL` | `deepseek-chat` | 章节重写与待办整理用 |
| `LLM_MAX_TOKENS` | `3000` | |
| `LIVE_IDLE_FLUSH` | `120` | 实时静音多少秒后补写未满窗口 |

## 结构

```
app/
  config.py        路径、Qwen 与声纹配置、CUDA 运行库
  asr.py           Qwen3-ASR 封装：文本/时间戳对齐、turn 感知切句、短句声纹复核
  diarize.py       在线 CAM++ 声纹追踪与说话人聚类
  capture.py       麦克风 + 系统声回环混音
  live.py          实时切句、声纹追踪、转写队列、续句合并（笔记窗口暂搁置）
  replay.py        录像抽音轨
  vocab.py         词表加载、作用域、替换
  session_terms.py 会话词表、回刷、笔记回刷
  notes_engine.py  六章笔记：提取、合并、重写、窗口回溯（暂搁置）
  llm.py           DeepSeek / Ollama 调用（暂搁置）
  server.py        FastAPI、SSE（含续句更新）、笔记/词表/说话人接口
  store.py         SQLite 表与读写
  web/index.html   三栏前端
data/
  terms/           通用、规则包、模组包、会话词表
  models/          Qwen3-ASR、ForcedAligner、CAM++ 声纹模型
  chunks/          抽取出的中间音频（当前已清空，运行时自动生成）
  db/ttrpg.db      SQLite（结构保留，当前为空库）
  speaker_profiles.json  命名声纹档案
```

## 笔记规则（当前搁置）

以下规则与实现保留，当前不启用。

- 章节：`plot` 剧情进展、`clue` 线索、`npc` 人物、`place` 地点、`item` 物品、`todo` 待办。
- 每个 120 秒窗口提取新增条目，写进文档前做相似度去重。
- 条目标准：一句话一个事实链，只写事实，不写外貌、情绪、氛围与过程动作；线索只收可复用情报，优先机制、动机、手段、代价、受害者与结局。
- 上限随时长变化：`base = clamp(round(2.1 * sqrt(分钟)), 12, 60)`，剧情与线索取 `base`，人物与地点取一半，物品与待办按三成并封顶。
- 超过上限即重写该章：实时过程中按两倍上限触发，终稿整理按上限触发；整章压不下来就按时间切半分别重写，保证后段内容不丢。
- 用户编辑过的章节 `locked=1`，模型与终稿整理都会跳过。

## 词表

- `data/terms/ttrpg_common.json`：通用。
- `data/terms/coc7.json`：克苏鲁的呼唤 7 版规则包。
- `data/terms/shouhunzhe.json`：狩魂者 TRPG 规则包，收录核心规则术语（身份、属性、派生资源、检定、标签、战斗）；具体武技、术法、凭术、阵法、专长、道具，以及战斗分级、主持工具和扩展专名未收录。跑狩魂者团时传 `-Rulebook shouhunzhe`。
- `data/terms/module_*.json`：模组包，放专名、别名与常见误听写法。
- `data/terms/session_<id>.json`：会话内临时词。

网页输入框用 `/词` 加词，或用 `POST /api/terms`。加词会回刷转写、同步纠正笔记文本，并在后台只重算受影响的窗口。

## 数据表

`session`、`utterance`、`speaker`、`doc_section`、`processed_window`、`note`。窗口起点统一按 120 秒整数倍对齐。

## 已知边界

- 需要 NVIDIA 显卡跑 Qwen3-ASR；Turing 显卡使用 fp16。
- 无命名档案时，在线声纹编号只在本场会话内有效，不跨场识别人名；有命名档案（如 `失乐园-第一车`）时可直接闭集匹配姓名。重叠抢话时仍可能归属到其中一人，可在网页人工改名。
- 人数自动估计依赖轮廓系数；短片段里若有人未开口，只会识别出实际发声的人。已知人数时建议设 `SPEAKER_COUNT` 或 `--speakers`。角色扮演中同一人模仿不同性别声线时，基频性别会被计入聚类特征。
- 多人同时重叠说话尚未做语音分离，重叠段落的文字仍可能混在一起。
- 实时按静音切段，极短片段可能损失上下文；可适当增大静音阈值或句子合并间隔。
- 实时模式处理单路混音；采集使用系统默认扬声器与麦克风。
