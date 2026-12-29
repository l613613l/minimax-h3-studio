# MiniMax-H3 Studio 使用文档

## 1. 环境准备

1. **Windows 10/11 x64**，Python 3.10+（带 tkinter）用于源码运行；直接使用 exe 可跳过 Python。
2. **安装 tela**：按 [tela 官方仓库](https://github.com/sfumato-ai/tela) 的说明安装 `tela`（本机开发/测试版本为 `v0.5.26`）。确认 `tela doctor` 通过。
   - Studio 默认查找 `%LOCALAPPDATA%\tela\bin\tela.exe`，也会在 PATH 中查找。
   - 需要 `ffmpeg`：可放在 PATH，或通过环境变量 `TELA_FFMPEG` 指定，或由 Studio 自动在 WinGet 的 ffmpeg 目录中查找。
3. **MiniMax-H3 模型权重**：按 tela 的配方下载 INT8 量化模型（约 50GB）。本仓库不包含模型权重。模型路径、预设以 tela 官方说明为准；Studio 默认使用 `--preset ref2va-int8`。
4. 建议 NVIDIA 显卡；显存 8GB 级可使用 Studio 的「省显存 6 GB / 极省显存 4 GB」策略与分段长视频。

## 2. 启动 Studio

- 直接运行根目录 `MiniMax-H3 Studio.exe`（确保 `library`、`assets` 与 exe 在同一目录）。
- 或源码运行：
  ```powershell
  python -m pip install -r requirements.txt
  python studio.py
  ```

主界面包含：提示词、角色预设/多角色/知识库/隐性提示词、输出类型与尺寸/时长/种子/音频、显存策略、长视频分段选项、输出目录、首帧/尾帧/参考图、角色音色、生成/停止/打开目录/素材库/混音/本地服务/检查环境。

## 3. 基本生成流程

1. 在「提示词」里写场景描述（中文或英文皆可）。
2. 选择输出类型：视频 `.mp4` 或图片 `.png`；选择尺寸、时长（合法帧数 `17k+5`）、种子、音频模式。
3. 可选：在素材库中添加参考图片，主界面选择首帧/尾帧/参考图，或选择角色音色。
4. 点击「生成视频/图片」。日志区实时显示 tela 输出；完成后可在输出目录查看文件。

### 音频模式说明

- `generate`：由模型自行生成声音（环境声/人声）。
- `none`：无音轨。使用 `原生续写（--extend）` 时需选此项。
- `sing（唱词）`：使用已生成的唱词/歌声 WAV 作为强制音轨；可在「唱词音高…」或素材库中导入外部歌声 WAV。

### 图生视频

主界面的「首帧图（图生视频）」与「尾帧图（可选）」对应 tela 的 `--first-frame` / `--last-frame`；「参考图（可多选）」对应 `--ref <图片>`，用于角色外形参考。

### 角色音色与台词

- 选择角色音色 WAV 后，tela 会把它当作声音参考；台词建议使用 `<d>[Chinese] 台词</d>`（英语等用对应语言标签），也可点「插入台词…」生成标记。
- 无 `<d>` 台词且开启闭口锁时，Studio 会去掉说话语句并追加闭口约束。

## 4. 角色包：用途与添加方法

角色包不是训练模型，而是把同一角色的参考图、参考音色、隐性提示词、默认尺寸/时长集中管理，便于一键套用。

目录示例：

```
library/
  my-char/
    character.json      # 角色预设
    prompts.json        # 可选：常用提示词库 [{"name": "...", "text": "..."}]
    images/             # 参考图片
    voices/
      voice.txt         # 角色音色文件名
      my_voice.wav      # 音色参考
```

`character.json` 常用字段：

| 字段 | 说明 |
|---|---|
| `name` | 角色显示名 |
| `aliases` | 用于在提示词中识别并替换成 `<Subject N>` 的别名 |
| `description` | 外形描述 |
| `refs` | 参考图文件名列表（相对 `images/`） |
| `voice` | 角色音色文件名（相对 `voices/`） |
| `size` / `duration` / `audio` / `mode` | 默认尺寸、时长、音频模式、输出类型 |
| `hidden_prompt` | 隐性提示词模板；用 `{{scene}}` 代表主界面提示词内容 |
| `first_frame` / `last_frame` | 可选默认首/尾帧 |

添加步骤：

1. 在 `library/` 下新建文件夹并放入图片/音色。
2. 按上表创建 `character.json`（可复制本仓库不存在的空模板自行填写；`refs` 与 `voice` 只写文件名）。
3. 重新打开或点主界面「刷新」，在「角色预设」下拉中选择；或素材库窗口点「导入包文件夹…」直接导入。
4. 素材库可双击提示词填入、双击图片设首帧/尾帧、多选图片设为参考图、导入声音并设为角色音色，也可「保存主界面为角色预设」。

> 本仓库不附带任何第三方角色包；请使用原创或已获授权的素材。

## 5. 知识库（动作 / 神态 / 舞蹈 / 运镜 / 人体结构）

- 位置：`library/knowledge/`，包含 `actions.json`、`expressions.json`、`dances.json`、`camera.json`、`anatomy.json` 及 `images/`。
- 用途：**提示词检索增强**，不改变模型权重。生成时命中条目的 `detail` 会追加到提交给 tela 的提示词中（不占用主界面提示词框）。
- 命中动作库或舞蹈库时，会自动追加「全身动力链通则」等人体结构提示。
- 添加/编辑：
  1. 主界面点「知识库…」，选择类别 → 新增条目 → 填 `name`、`aliases`（逗号分隔）、`detail`、可选时长 → 保存。
  2. 可直接编辑 JSON；字段：`name` / `aliases` / `detail` / `duration_hint` / `images`。
  3. 可点「添加图片…」放入知识库 `images/`；人体结构速查图仅供参考，不建议设为角色参考图。

## 6. 长视频与续写

### 自动分段

- 勾选「长视频分段（自动合并）」，选择每段时长（5.2 / 8.0 / 10.1 秒等）。
- Studio 会按合法帧数拆段，逐段渲染并自动拼接。每段间可选：
  - **智能续写**：把上一段尾帧交给本地 Ollama VLM（建议安装 `qwen2.5vl:3b`）生成简短描述，并在下一段提示词中追加 `CONTINUITY` 规则；提示词可用 `||` 手动分拍。
  - **原生续写（--extend）**：用 tela 的原生 extend 复用上一段最后帧（需 `audio=none`）。Studio 会自动处理合法帧数、裁剪重叠与交叉淡入。
- 新机位/硬切分镜：在对应分拍开头写 `[新镜头]`（或 `[新镜头位]` / `[新机位]` / `[cut]`），该段会跳过首帧接龙与原生 extend，独立成镜。

### 主体点名册

- 默认开启。会自动识别提示词中的主体、数量与编号（如「主角」「两个主角」「主角（1）」「主角×5」），展开为 `<Subject 1>`…`<Subject N>`，并在每段追加 `SUBJECT ROSTER LOCK`。
- 角色包 `aliases` 会被替换为对应的 `<Subject>`；合理使用分镜和新镜头标记可减少重复主体/镜头跳变。
- 这是提示词级约束；不同版本模型执行程度不同，建议先短片段验证。

## 7. 低显存与常见问题

- **显存不足**：选择「省显存 6 GB」或「极省显存 4 GB」；尺寸降至 512×288 或 640×360；缩短单段时长；关闭其他占显存程序。
- **长视频首段卡顿/内存不足**：分段时可把 `--ram-budget` 调低（Studio 会在部分配置使用）；或减少单段时长。
- **原生续写不生效**：确认音频选了 `none`；原生 extend 不能与 `--ref` 音色/强制音频同时用；如使用 `[新镜头]` 则该段按新镜头生成。
- **签名警告**：exe 为本地自签名证书；可直接使用源码 `python studio.py`，或在 Windows 中导入证书/解除文件锁定。
- **tela 版本变化**：升级 tela 后先运行 `tela render --help` 和 `tela doctor` 核对参数与模型兼容性。
- **模型/素材版权**：模型权重、依赖工具及其许可证由各自项目规定；请勿将未授权角色素材用于公开发布或商业用途。

## 8. 开发与打包

```powershell
python -m pip install Pillow pyinstaller     # 可选
pyinstaller --clean --noconfirm "MiniMax-H3 Studio.spec"
```

生成的 exe 位于 `dist/`；将根目录的 `library` 与 `assets` 复制到 exe 同级目录后即可运行。
