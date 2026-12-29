# MiniMax-H3 Studio · 本地视频 / 图片生成工作室

> Windows 图形化工作台，通过 [tela](https://github.com/sfumato-ai/tela) 本地运行 **MiniMax-H3**：图生视频、多角色、角色音色/唱词、低显存策略、长视频分段与续写、知识库（动作/神态/舞蹈/运镜/人体结构）、主体点名册、本地混音。

![MiniMax-H3 Studio 横幅](assets/banner_raw.png)

> 本仓库不附带任何第三方角色包、角色参考图或音色素材；角色包的使用与添加方法见下文「角色包」章节。请使用原创或已获授权的素材。

## 核心亮点：长视频自动拆分 + 低显存也能跑

- **长视频拆分渲染**：把 20～60 秒的长视频自动拆成 5.2 / 8.0 / 10.1 秒短片段，逐段生成后自动拼成一条完整成片。支持 `||` 分拍提示词、上一段尾帧自动进入下一段、原生 `--extend` 续写、`[新镜头]` 新机位标记、尾帧 VLM 描述与智能续写、交叉淡入拼接。
- **低显存优先设计**：内置「自动 / 省显存 6 GB / 极省显存 4 GB / 高显存」策略，配合 512×288 / 640×360 小尺寸、窗口化分段与逐段释放，**让 8GB 级显存也能跑长视频**，不必为了长时长一次塞进整段。
- **低显存分段 + 延长生成**：长视频会在段间复用已有画面延展，而不是从零重新抽卡；分段失败成本也更低，只需重跑出错段。
- **诚实说明**：长视频拆分/续写目前仍属实验性功能，复杂动作或跨机位切换时片段间连接仍可能不够顺滑（详见下方「已知局限」）；推荐先以单段 5～10 秒验证效果，再逐步增加分段时长。

## 作者与贡献说明（人类作者 / AI 辅助）

**本项目由 [l613613l](https://github.com/l613613l) 发起、主导并负责验收。** 创意、需求与取舍均来自作者本人：

- 提出在 Windows 上本地部署 tela + MiniMax-H3 并制作桌面工作台的整体目标；
- 决定并逐项推动功能：角色预设与隐性提示词、图生视频、角色音色/唱词与 UtaiSynthesizer 歌声路线、闭口锁、低显存策略、长视频分段与尾帧/原生续写、`[新镜头]` 新机位、主体点名册、本地混音、知识库（动作/神态/舞蹈/运镜/人体结构）等；
- 提供创作方向与分镜/提示词，自行收集与筛选合规的参考图、音色等素材；
- 实际运行并审看成片，指出重复主体、人物翻转、动作不连贯、镜头未按分镜执行等问题，决定最终方案与发布内容。

**AI 辅助说明：** 本仓库的源代码、打包配置与文档主要由 AI 编程助手（DeepSeek Harness 中的 AI 助手）在作者逐步指示、审阅和反馈下编写、修改、调试与整理。AI 负责具体实现、环境排障、自动化测试、知识库整理和发布流程；作者负责提出需求、提供素材、判断效果、确定取舍并承担最终决策责任。

> **方向、创意、测试验收和最终作品归作者 l613613l；AI 承担了大量代码实现与文档整理工作。**

## 对 [tela](https://github.com/sfumato-ai/tela) 项目的运用与说明

本项目的全部推理能力建立在开源项目 **[tela](https://github.com/sfumato-ai/tela)**（作者 sfumato-ai）之上。**本仓库不修改、不打包、不再分发 tela 的程序和模型权重**；Studio 是 Windows 图形工作台与自动化编排层，负责拼装命令、组织素材/知识库/角色预设、分段续写和后期合成，实际视频/图片/音频生成由本机安装的 `tela` 完成。

Studio 使用 `tela`（测试版本 `v0.5.26`）的以下能力（上游更新后参数可能变化，以 `tela render --help` 为准）：

- **核心渲染**：调用 `tela render --preset ref2va-int8 ...`，配合 INT8 量化参数运行 MiniMax-H3 Ref2VA 预设；模型文件需用户自行下载（参见 tela 官方文档；本仓库不包含模型）。
- **文生视频 / 图生视频**：组合 `--prompt`、`--size`、`--frames`、`--seed`、`--first-frame`、`--last-frame`、`-o`；单帧图片用 `--frames 1 -o xxx.png`。
- **参考条件**：`--ref <图片>` 做角色外形参考；`--ref <音频>` 做角色音色参考；台词使用 `<d>[Language] ...</d>` 等语法。
- **强制音轨 / 对口型**：`--audio <guide.wav>` 指定成片音轨（音色与音高由 WAV 决定）；支持 `--audio generate` / `none`，以及 `--dub <视频> --ref <音色>` 的角色音色朗读路线。
- **长视频窗口化**：对较长片段自动追加 `--window-frames` / `--window-overlap` / `--window-blend`，降低窗口峰值显存。
- **原生续写**：`tela render --extend <尾帧片段>:<帧数>`，复用上一段最后若干帧继续生成（Studio 兼容其 `17k+5` 帧合法网格、裁剪重叠帧并做交叉淡入；新机位/硬切可通过段首 `[新镜头]` 跳过该机制）。
- **本地服务**：界面“启动本地服务”通过 `tela` 的本地 OpenAI 兼容服务提供图像接口（如 `/v1/images/generations`）。
- **环境检查**：`tela doctor` 诊断 GPU/CUDA/ffmpeg/模型状态。

Studio 额外实现的部分：角色包/隐性提示词、知识库、主体点名册、`[新镜头]` 分段、VLM 尾帧描述、闭口锁、混音、PyInstaller 打包与界面层等。使用 tela 及其模型请遵守上游项目的许可证与模型许可。再次感谢 **sfumato-ai/tela** 与 **MiniMax-H3** 团队的工作。

## 功能亮点

- **图形界面**：深色界面、自适应字号、提示词/尺寸/时长/种子/音频控制；输出 `mp4` 或单帧 `png`。
- **角色包与隐性提示词**：可自行添加/导入角色包（参考图、角色音色、隐性提示词模板），支持多角色同框与别名绑定为 `<Subject N>`。
- **主体点名册**：自动解析整段提示词中的主体数量与编号（`角色A`、`两个角色A`、`角色A（1）`、`角色A×5` 等），逐段添加锁定，降低重复生成概率；`[新镜头]` / `[新镜头位]` / `[cut]` 标记声明独立机位或硬切分镜。
- **长视频**：自动分段、`智能续写（提示词用 || 分段 + 尾帧识别）`、`原生续写（--extend）`、首/尾帧接龙、平滑交叉淡入与自动拼接；可选本地 Ollama VLM 描述上一段尾帧并补充下一段提示词（建议 `qwen2.5vl:3b`）；**首帧冻结**可在每段续接开头先重复上一段尾帧若干帧（关 / 4 / 8 / 12 / 17 / 22 帧，默认 8 帧）再让提示词驱动的变化开始，减少刚接上就被提示词拉偏的跳变（保持总时长不变）。
- **显存策略**：自动 / 省显存 6 GB / 极省显存 4 GB / 高显存模式；按需启用窗口化参数。
- **时长换算**：24fps 合法帧数为 `17k+5`；界面已提供 0.9～60.4 秒常用档位。
- **知识库**：动作 82 条、神态 45 条、舞蹈 13 条（含舞蹈连贯性通则）、运镜 11 条、人体结构 9 条；命中关键词自动追加细化提示词，并附带人体动力链速查图；配图可按需自行添加。
- **角色音色 / 唱词**：角色参考音频（`--ref`）、台词标记 `<d>...</d>`（可选 `(S1)`）；支持 Windows TTS 逐字音高或导入 UtaiSynthesizer 等工具生成的歌声 WAV 作为强制音轨，对口型同步。
- **闭口锁**：没有 `<d>` 台词时自动去除说话语句并追加闭口约束；`sing（唱词）` 模式不受影响。
- **混音**：成片音轨保留 + 最多 3 条 BGM/环境声/音效叠加，ffmpeg 混音导出。
- **本地服务**：可启动 OpenAI 兼容的本地图像接口（`127.0.0.1:8765`）。

## 角色包：用途与添加方法

**用途**：角色包用于把同一个角色的参考图、参考音色、隐性提示词、默认尺寸/时长等集中管理，在主界面「角色预设」下拉中一键套用；素材库窗口也能切换角色包、导入图片/音色、保存当前设置到角色预设。角色包不会改变模型权重，只是每次生成时按需提供的参考条件与提示词模板。

**添加方法**：

1. 在仓库根目录的 `library/` 下新建一个文件夹（名称任意，例如 `library/my-char/`）。
2. 把参考图片放进 `library/my-char/images/`；如果希望绑定角色音色，把音频（`wav/mp3/m4a/ogg/flac/aac`）放进 `library/my-char/voices/`，并在 `voice.txt` 中写入要作为角色音色的文件名。
3. 新建 `library/my-char/character.json`，至少填写：
   ```json
   {
     "name": "我的角色",
     "aliases": ["我的角色", "别名"],
     "description": "用于让模型理解的简短外形描述",
     "refs": ["face_ref.jpg"],
     "voice": "",
     "size": "736x416",
     "duration": "5.2 秒",
     "audio": "generate",
     "mode": "视频 (.mp4)",
     "hidden_prompt": "subject_definitions:\n<Subject 1>: The character from <Picture 1>; now in the scene: {{scene}}\n\nretention_analysis:\n<Subject 1> (throughout [Shot 1]): face and identity fully_preserved from <Picture 1>; everything else newly_generated.\n\nsummary:\n[reference generation] {{scene}}\n\ndetailed_description:\n[Shot 1] <Subject 1>, {{scene}}\n\noverall_soundscape: Natural ambient sound of the scene.\n\nnon_diegetic_music: N/A"
   }
   ```
   - `refs` / `voice` 填文件名（相对 `images/`、`voices/`），支持多张参考图。
   - `hidden_prompt` 中写 `{{scene}}` 占位符，生成时替换为主界面提示词框内容；不写占位符则直接拼在前面。
   - `aliases` 会被自动替换成 `<Subject N>`，便于多角色/点名册。
4. （可选）在同目录新建 `prompts.json`：`[{"name": "常用场景", "text": "提示词正文"}]`，素材库中可直接双击填入。
5. 回到 Studio 主界面，点「角色预设」旁的「刷新」即可看到新角色；或在素材库窗口点「导入包文件夹…」直接导入整个角色包。

> 请仅使用原创或已获授权的角色/图片/音色素材；本仓库不附带任何第三方角色素材。

## 快速开始

本仓库**不包含**模型权重、`tela` 二进制与 `ffmpeg`；首次使用请按 [使用文档](docs/USAGE.md) 安装并确认 `tela doctor` 正常。

### 懒人安装包（推荐）

1. 打开 [Releases](https://github.com/l613613l/minimax-h3-studio/releases/latest) 下载 **`MiniMaxH3Studio-Setup-1.0.0.exe`**。
2. 双击安装，按向导下一步即可：自动安装到当前用户目录（无需管理员权限），创建开始菜单与桌面快捷方式，并附带知识库、图标、文档和一键卸载。
3. 首次使用前仍需按向导/使用文档装好 `tela` 与 MiniMax-H3 模型（模型约 50GB，无法塞进安装包），然后点 Studio 的「检查环境」确认就绪。
4. 启动后建议先试 `5.2 秒` 小段，再在「长视频分段」里把时长拉长到 20～60 秒，体验低显存分段渲染。

### 直接运行（便携版）

1. 下载或克隆本仓库到本机（如 `C:\MinimaxH3`），保留根目录的 `library` 与 `assets`。
2. 安装 `tela v0.5.26+` 与 MiniMax-H3 INT8 模型，确保 `tela.exe` 可用（默认查找 `%LOCALAPPDATA%\tela\bin\tela.exe` 或 PATH）。
3. 双击 **`MiniMax-H3 Studio.exe`**；若提示未知发布者，可右键属性→解除锁定，或直接从源码运行。

### 从源码运行

```powershell
python -m pip install -r requirements.txt   # Pillow 可选
python studio.py
```

### 重新打包 exe（可选）

```powershell
python -m pip install pyinstaller
pyinstaller --clean --noconfirm "MiniMax-H3 Studio.spec"
```

## 示例

- [枫叶水面演示](samples/maple_leaf_demo.mp4) — 通用自然场景演示，用于展示基础渲染流程；不包含任何受版权保护的角色素材。

## 目录结构

```
.
├─ MiniMax-H3 Studio.exe          # 已构建的 Windows 可执行文件
├─ studio.py                      # 主程序（tkinter GUI + 全部功能）
├─ MiniMax-H3 Studio.spec         # PyInstaller 配置（相对路径）
├─ requirements.txt
├─ assets/                        # 横幅、图标、签名证书（不含桌面截图）
├─ library/
│  └─ knowledge/                  # 动作 / 神态 / 舞蹈 / 运镜 / 人体结构 + 示例图
├─ samples/                       # 通用示例成片
└─ docs/USAGE.md                  # 安装与使用文档
```

## 关键提示

- **已知局限（长视频）**：**长视频分段与续写功能目前还不是很成熟**。把多个片段连接起来时，片段之间的衔接仍可能不够自然——人物姿态/朝向/动作连续性与机位、场景稳定性容易发生跳变，也可能出现重复主体、动作不连贯或镜头未按分镜执行的情况。`原生续写（--extend）`、`[新镜头]`、主体点名册和尾帧描述只能一定程度上缓解，不能保证消除。现阶段建议优先使用单段 5～10 秒成片；长视频请视为实验性功能，并对每段与接缝处进行人工检查和剪辑。
- **时长**：MiniMax-H3 固定 24fps，合法帧数为 `17k+5`；长视频会按每段 5.2/8.0/10.1 秒拆段并自动拼接；实际总时长因取整可能略有偏差。
- **低显存**：显存紧张时可选「省显存 6 GB / 极省显存 4 GB」并降低尺寸（512×288 / 640×360），或缩短单段时长。
- **长视频续写**：智能续写会在分段间加 `CONTINUITY` 规则并可选调用本地 VLM 描述上一段尾帧；原生续写用 `--extend` 复用上一段最后若干帧（需 `audio=none`）。新机位/硬切可在段首加 `[新镜头]` 标记。续接段开头的**首帧冻结**（默认 8 帧≈0.33 秒）会在拼接时先重复上一段尾帧若干帧，再切入提示词生成的新动作；可在长视频选项行选择 0/4/8/12/17/22 帧。
- **主体点名册**：提示词级约束，能降低重复主体概率但非绝对硬约束；建议配合清晰分镜、参考图与新镜头标记使用。
- **H3 的局限**：视频扩散模型没有精确的数值控制器；部分大幅度运镜或严格机位描述可能被弱化。分段、首尾帧、原生 extend、结构化提示词与知识库能提升稳定性。
- **签名**：exe 使用 `CN=MiniMax-H3 Studio (Local)` 自签名证书（EKU=代码签名），仅用于减少本机提示；新机器默认不信任该证书，因此可能出现“未知发布者”或 SmartScreen 提示。若信任本项目，可在解压/安装目录运行 `assets\trust-studio-cert.cmd`（仅把该证书加入**当前用户**的 Root 与 TrustedPublisher，不需管理员权限），或运行 `certutil -user -addstore Root assets\studio-signing.cer` 与 `certutil -user -addstore TrustedPublisher assets\studio-signing.cer`。这只是本机临时信任方案；**公开可信签名**（让所有用户免警告）需要受信任 CA 签发的代码签名证书，本项目尚未配置。

## 致谢与来源

- [tela](https://github.com/sfumato-ai/tela) — MiniMax-H3 本地推理与音视频生成。
- MiniMax-H3 模型权重 — 参见 tela 官方文档与 HuggingFace / ModelScope 发布页（本仓库不分发模型权重）。
- [UtaiSynthesizer](https://github.com/yasoukyoku/Utai) — 本地歌声合成 / RVC 角色音色（可选安装，本仓库不包含其程序与运行环境）。

## 更多文档

安装步骤、tela 命令、音视频参数、知识库编辑方式、长视频/角色音色/混音等说明见 [docs/USAGE.md](docs/USAGE.md)。
