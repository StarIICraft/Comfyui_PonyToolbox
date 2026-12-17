# ComfyUI 小马工具箱

[English](README.md) | [简体中文](README.zh-CN.md)

ComfyUI 小马工具箱是一套持续扩展的 ComfyUI 工作流工具，目前包含文本预设、文本编辑、提示词处理、绝对任意切换、单图与文件夹批量 Logo／水印，以及支持 INSPYRENET、FeyNoBg 与 BEN3 的抠图节点。

![总览](docs/images/00_overview.png)

## 节点

| 节点 ID | 显示名称 | 功能 |
|---|---|---|
| `PonyToolboxTextPresetSelector` | 文本预设-小马 | 从 presets 目录选择 TXT 或 Markdown，并输出完整内容。 |
| `PonyToolboxEnhancedTextPresetSelector` | 增强文本预设-小马 | 读取预设后允许多行临时编辑，不写回原文件。 |
| `PonyToolboxSimpleTextSelector` | TXT 文本预设-小马 | 从 text_library 的 TXT 文件中按标题读取正文。 |
| `PonyToolboxEditableTextSelector` | 文本预设编辑器-小马 | 选择标题后编辑正文，可新建或保存预设。 |
| `PonyToolboxAdvancedTextConcat` | 高级文本拼接-小马 | 拼接 1～32 行动态文本，支持自定义分隔符和转义字符解析。 |
| `PonyToolboxAdvancedPromptStyler` | 提示词风格器-小马 | 将样式模板应用到正负提示词，并支持自定义样式名称。 |
| `PonyToolboxAbsoluteAnySwitch` | 绝对任意切换-小马 | 按编号选择首个非空有效分支，兼容静音和旁路上游。 |
| `PonyToolboxMatting` | 抠图-小马 | 统一支持 INSPYRENET、FeyNoBg 与 BEN3，输出 RGBA、遮罩和遮罩图。 |
| `PonyBatchWatermarkLoadFolder` | Pony 图像文件夹批量输入 | 递归扫描图像并保留原图名、尺寸、方向与属性，不要求批次内尺寸一致。 |
| `PonyBatchWatermark` | Pony 批量 Logo／水印 | 对单图或文件夹批次缩放并叠加单贴图／阵列贴图，支持主体避让、混合、投影及连续叠加。 |
| `PonyBatchWatermarkSave` | Pony 批量水印保存图像 | 逐张保存结果，可设置前缀、目录、格式、DPI 和属性清理。 |

既有功能继续使用当前的 `PonyToolbox` 节点 ID，不提供旧节点别名；升级后请重新添加被替换的节点。

本次只调整显示名称和标签，不改变节点 ID、连线或内部控件键。继续使用当前 `PonyToolbox` ID 的已有工作流保持兼容。

## 批量 Logo／水印

三个批处理节点位于 **PonyToolbox → 批处理**。文件夹批次支持混合横竖图，不会为了拼接张量而补边；默认输出到 `ComfyUI/output/output/Pony Batch watermark logo`。

- 主节点按“主要切换 → 共用设置 → 单贴图模式 → 阵列贴图模式”显示控件，支持手动宽高或百万像素、Lanczos、Photoshop 0–12 质量、按贴图短边百分比缩放的位置抖动、常用混合模式、百分比投影、阵列主体淡化及快速主体避让。
- `继续贴图输出` 可连接另一个主节点的 `继续贴图输入`；后续节点直接在前一节点的内存结果上叠加，缩放、裁剪、插值和输出质量由链首继承并锁定，最终只编码一次。
- 文件夹图像由保存节点逐张解码、处理和保存；投影扩张只处理缩小后的 Logo 轮廓，避免 4K 批量任务在整张画布上扫描大滤波核。

Logo 透明通道请把 `LoadImage` 的 `MASK` 接到主节点的“透明区蒙版”，并将主节点的“输出质量”接到保存节点的“质量”。完整参数、连线和性能说明见[批量 Logo／水印中文指南](BATCH_WATERMARK_README.zh-CN.md)。

## 示例工作流

- [文本预设-小马](example_workflows/01_text_preset_selector.json)
- [增强文本预设-小马](example_workflows/02_enhanced_text_preset_selector.json)
- [TXT 文本预设-小马](example_workflows/03_simple_text_selector.json)
- [文本预设编辑器-小马](example_workflows/04_editable_text_selector.json)
- [高级文本拼接-小马](example_workflows/05_advanced_text_concat.json)
- [提示词风格器-小马](example_workflows/06_advanced_prompt_styler.json)
- [绝对任意切换-小马](example_workflows/07_absolute_any_switch.json)
- [抠图-小马](example_workflows/08_matting.json)

### 文本预设

![文本预设](docs/images/01_text_preset_selector.png)

### 增强文本预设

![增强文本预设](docs/images/02_enhanced_text_preset_selector.png)

### TXT 文本预设

![TXT 文本预设](docs/images/03_simple_text_selector.png)

### 文本预设编辑器

![文本预设编辑器](docs/images/04_editable_text_selector.png)

### 高级文本拼接

![高级文本拼接](docs/images/05_advanced_text_concat.png)

可直接编辑可见的多行文本框，也可将文本行转换为输入后连接字符串输出。节点默认显示两行；通过分隔符上方的“文本行操作”下拉菜单可从底部倒序增加或删除一行，已连接的文本行不能删除。“解析转义字符”会把 `\n`、`\r`、`\t` 和 `\\` 转换为对应字符。

### 提示词风格器

![提示词风格器](docs/images/06_advanced_prompt_styler.png)

### 绝对任意切换

![绝对任意切换](docs/images/07_absolute_any_switch.png)

“允许上游传递”选项的内部键仍为 `allow_muted_upstream`，已有工作流保存的值不会失效。

### 抠图

![抠图](docs/images/08_matting.png)

## 抠图模型

模型文件放在：

```text
ComfyUI/models/RMBG/INSPYRENET/inspyrenet.pth
ComfyUI/models/RMBG/FeyNoBg/FeyNobg.safetensors
ComfyUI/models/RMBG/FeyNoBg/config.json
ComfyUI/models/RMBG/FeyNoBg/preprocessor_config.json
ComfyUI/models/ben3/ben3_fp16.safetensors
ComfyUI/models/ben3/ben3.safetensors
```

`抠图-小马` 直接读取本地模型，不调用原 RMBG 节点。FeyNoBg 只使用上面列出的
3 个本地文件和插件内置模型代码，不导入、也不要求单独安装 `nobg` 包。
兼容代码按 Apache-2.0 声明内嵌在插件中。

BEN3 的模型代码按 MIT 声明内嵌在插件中。`BEN3 权重` 控件会保持可见；
未选择 `BEN3 抠图` 时该控件会被禁用并标记为 `***`。默认使用显存更低的 FP16。
实测 FP16 与 FP32 的遮罩平均差约为 `0.000003～0.000021`（0～1 范围），
二值遮罩 IoU 均高于 `0.99993`，常规抠图无需使用 FP32。

`输入图像像素值` 用于 BEN3 与 INSPYRENET，范围 `768–2048`、步进 `256`、
默认 `1280`。BEN3 官方权重按 1024 训练；使用 1280 或更高值可改善部分
发丝和细线边缘，但显存与耗时也会增加。
FeyNoBg 固定按 1024 推理，并忽略该控件的当前值。推理后遮罩仍恢复到原图分辨率。

显存策略：

- **保持模型加载**：连续执行时更快。
- **每次运行后卸载**：执行后释放显存。

模型会注册到 ComfyUI 模型管理器，可被其它清理节点或 ComfyUI 自身的释放模型功能清理。

### 抠图参数

| 控件 | 说明 |
|---|---|
| 抠图模型 | 选择 `INSPYRENET 抠图`、`FeyNoBg 抠图` 或 `BEN3 抠图`。 |
| BEN3 权重 | 控件始终可见；仅 BEN3 模式可编辑，建议使用 `FP16 快速`。 |
| 输入图像像素值 | BEN3 与 INSPYRENET 共用；范围 `768–2048`，步进 `256`，默认 `1280`。FeyNoBg 固定使用 `1024`。 |
| 灵敏度 | 调整遮罩对比度。 |
| 遮罩偏移百分比 | 正数扩张遮罩，负数收缩遮罩；范围 `-0.1%–0.1%`，步进 `0.01%`，默认 `0`。 |
| 遮罩羽化百分比 | 在偏移后柔化遮罩边缘；范围 `0–0.1%`，步进 `0.01%`，默认 `0`。 |
| 反转输出 | 反转最终遮罩。 |
| 细化前景边缘 | 估计更干净的前景颜色，改善发丝和半透明边缘。 |
| 背景模式 | 输出透明 RGBA 或合成到纯色背景。 |
| 背景颜色 | 纯色背景模式使用的十六进制颜色。 |
| 显存策略 | 保持模型加载，或每次运行后卸载。 |

遮罩百分比以 `sqrt(宽 × 高)` 为参考边长，偏移与羽化的有效像素半径均限制在
64 px 以内。非零偏移保留亚像素精度，不再强制放大为至少 1 px；羽化直接使用
小数像素半径。

新增的 `BEN3 权重` 和 `输入图像像素值` 是追加在节点末尾的可选控件，
原有控件顺序和内部键不变；旧工作流会使用默认值。

### SC-Sdppp 面板兼容

- 节点 ID、连线类型和原有控件键保持不变。
- BEN3 专属控件不会在其他抠图模式下隐藏，而是禁用并显示不支持占位。
- SC-Sdppp 面板会显示 `***（不支持）`，并阻止编辑不适用于当前后端的控件。
- PrimitiveNode 会继承目标控件的原始最小、最大和步进范围；已有错误范围缓存会自动纠正。
- 输入图像像素值变更时，BEN3 与 INSPYRENET 使用同一个值，FeyNoBg 始终使用 1024。

## 安装

将仓库放入：

```text
ComfyUI/custom_nodes/Comfyui_PonyToolbox
```

使用 ComfyUI 对应 Python 环境安装依赖：

```bash
python -m pip install -r requirements.txt
```

重启 ComfyUI。抠图节点使用本地 INSPYRENET、FeyNoBg 与 BEN3 模型文件，不依赖 ComfyUI-RMBG 自定义节点。
