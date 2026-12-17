# ComfyUI Pony Toolbox

[English](README.md) | [简体中文](README.zh-CN.md)

ComfyUI Pony Toolbox is a growing utility collection for ComfyUI workflows, covering text preset selection, prompt processing, generic branch switching, single-image and folder-batch logo/watermarking, and unified INSPYRENET/FeyNoBg/BEN3 matting.

![Overview](docs/images/00_overview.png)

## Nodes

| Node ID | Display Name | Function |
|---|---|---|
| `PonyToolboxTextPresetSelector` | Text Preset-Pony | Select a TXT or Markdown preset and output its full content. |
| `PonyToolboxEnhancedTextPresetSelector` | Enhanced Text Preset-Pony | Load a preset into an editable multiline field without changing the source file. |
| `PonyToolboxSimpleTextSelector` | TXT Preset-Pony | Read a titled section from a TXT file in text_library. |
| `PonyToolboxEditableTextSelector` | Editable Text Preset-Pony | Edit a titled TXT preset and create or save changes back to disk. |
| `PonyToolboxAdvancedTextConcat` | Advanced Text Concat-Pony | Join 1-32 dynamic text rows with an optional delimiter and escape decoding. |
| `PonyToolboxAdvancedPromptStyler` | Prompt Styler-Pony | Apply style templates to positive and negative prompts. |
| `PonyToolboxAbsoluteAnySwitch` | Absolute Any Switch-Pony | Select the first valid branch while skipping muted, bypassed, and empty inputs. |
| `PonyToolboxMatting` | Matting-Pony | Unified INSPYRENET, FeyNoBg, and BEN3 matting with RGBA, mask, and mask preview output. |
| `PonyBatchWatermarkLoadFolder` | Pony Image Folder Batch Input | Recursively scans images while retaining original names, dimensions, orientation, and metadata; mixed sizes are allowed. |
| `PonyBatchWatermark` | Pony Batch Logo/Watermark | Resizes and overlays a single logo or an array on one image or a folder batch, with subject avoidance, blend modes, shadows, and chaining. |
| `PonyBatchWatermarkSave` | Pony Batch Watermark Image Saver | Saves results one at a time with filename prefix, output directory, format, DPI, and metadata controls. |

Existing features continue to use the current `PonyToolbox` node IDs. Legacy aliases are not registered; re-add replaced nodes after upgrading.

Display-name and label updates do not change node IDs, connections, or widget keys. Existing workflows that use the current `PonyToolbox` IDs remain compatible.

## Batch logo and watermark

The three batch nodes are under **PonyToolbox → Batch**. Folder batches may mix portrait and landscape images without padding them into a common tensor. The default destination is `ComfyUI/output/output/Pony Batch watermark logo`.

- The main node groups controls as **Main switches → Shared settings → Single watermark → Array watermark**. It supports manual dimensions or megapixels, Lanczos resampling, Photoshop-style quality levels 0–12, position jitter proportional to the watermark's short edge, common blend modes, percentage-based shadows, reduced array opacity over the subject, and fast subject avoidance.
- Connect `Continue watermark output` to another main node's `Continue watermark input` to add more marks. The next node overlays the previous in-memory result, inherits and locks resize, crop, interpolation, and output quality from the chain root, and encodes only once at the final save.
- The saver decodes, processes, and writes folder images one at a time. Shadow dilation operates only on the reduced logo's alpha outline instead of scanning a large kernel across the full 4K canvas.

Connect the `MASK` from `LoadImage` to the main node's **Transparent area mask** for a logo with alpha, and connect the main node's **Output quality** socket to the saver's **Quality** input. See the [detailed Chinese batch watermark guide](BATCH_WATERMARK_README.zh-CN.md) for every control and connection.

## Examples

- [Text Preset-Pony](example_workflows/01_text_preset_selector.json)
- [Enhanced Text Preset-Pony](example_workflows/02_enhanced_text_preset_selector.json)
- [TXT Preset-Pony](example_workflows/03_simple_text_selector.json)
- [Editable Text Preset-Pony](example_workflows/04_editable_text_selector.json)
- [Advanced Text Concat-Pony](example_workflows/05_advanced_text_concat.json)
- [Prompt Styler-Pony](example_workflows/06_advanced_prompt_styler.json)
- [Absolute Any Switch-Pony](example_workflows/07_absolute_any_switch.json)
- [Matting-Pony](example_workflows/08_matting.json)

### Text preset

![Text preset](docs/images/01_text_preset_selector.png)

### Enhanced text preset

![Enhanced text preset](docs/images/02_enhanced_text_preset_selector.png)

### TXT preset selector

![TXT preset selector](docs/images/03_simple_text_selector.png)

### Editable TXT preset

![Editable TXT preset](docs/images/04_editable_text_selector.png)

### Advanced text concatenation

![Advanced text concatenation](docs/images/05_advanced_text_concat.png)

Edit the visible multiline text rows directly, or convert a row to an input and connect a string output. The node starts with two rows; use the inline **Text row actions** menu before the delimiter to add or remove rows from the bottom. A connected row cannot be removed. **Decode Escapes** converts `\n`, `\r`, `\t`, and `\\`.

### Prompt styler

![Prompt styler](docs/images/06_advanced_prompt_styler.png)

### Absolute any switch

![Absolute any switch](docs/images/07_absolute_any_switch.png)

The `Allow upstream transfer` option keeps the internal key `allow_muted_upstream`, so existing saved values remain valid.

### Matting

![Matting-Pony](docs/images/08_matting.png)

## Matting models

Place the model files in:

```text
ComfyUI/models/RMBG/INSPYRENET/inspyrenet.pth
ComfyUI/models/RMBG/FeyNoBg/FeyNobg.safetensors
ComfyUI/models/RMBG/FeyNoBg/config.json
ComfyUI/models/RMBG/FeyNoBg/preprocessor_config.json
ComfyUI/models/ben3/ben3_fp16.safetensors
ComfyUI/models/ben3/ben3.safetensors
```

`Matting-Pony` reads local checkpoints without calling the original RMBG node.
FeyNoBg uses only the three local files listed above and the model code bundled
with this plugin. It does not import or require the separate `nobg` package.
The compatibility code is bundled under Apache-2.0 attribution.

BEN3 model code is bundled under MIT attribution. The `BEN3 Weights` control
stays visible and is disabled with a `***` marker outside BEN3 mode. FP16 is the
default because it uses less VRAM. In comparison tests the FP16 and FP32 masks
had a mean absolute error of roughly `0.000003-0.000021` on the 0-1 scale and
binary IoU above `0.99993`, so FP32 is only useful for numerical troubleshooting.

`Input Image Pixel Size` is shared by BEN3 and INSPYRENET. Its range is
`768-2048` with step `256`, defaulting to `1280`. BEN3's official weights are
trained around 1024; 1280 or higher can improve some hair and thin-line edges at
a higher VRAM and runtime cost. FeyNoBg always uses 1024 and ignores this control.
The output mask is still restored to the original image resolution.

Memory options:

- **Keep model loaded**: faster consecutive runs.
- **Unload after each run**: releases VRAM after execution.

The model is registered with ComfyUI model management and can be released by other cleanup nodes or ComfyUI cleanup actions.

### Matting controls

| Control | Description |
|---|---|
| Matting model | Choose `INSPYRENET 抠图`, `FeyNoBg 抠图`, or `BEN3 抠图`. |
| BEN3 weights | Always visible; editable only in BEN3 mode. `FP16 快速` is recommended. |
| Input image pixel size | Shared by BEN3 and INSPYRENET, range `768-2048`, step `256`, default `1280`. FeyNoBg always uses `1024`. |
| Sensitivity | Adjusts mask contrast. |
| Mask offset percent | Positive values grow the mask; negative values shrink it. Range `-0.1%` to `0.1%`, step `0.01%`, default `0`. |
| Mask feather percent | Softens the mask after offset. Range `0` to `0.1%`, step `0.01%`, default `0`. |
| Invert output | Inverts the final mask. |
| Refine foreground | Estimates cleaner foreground colors for hair and translucent edges. |
| Background mode | Output RGBA transparency or composite over a solid color. |
| Background color | Hex color used by solid-background mode. |
| Memory policy | Keep the model loaded or unload it after each run. |

Mask percentages use `sqrt(width * height)` as their reference length and are
capped at 64 effective pixels for both offset and feather.
Nonzero offsets retain subpixel precision instead of being rounded up to one
pixel, and feathering accepts fractional Gaussian radii.

The `BEN3 Weights` and `Input Image Pixel Size` controls are optional widgets
appended after the existing controls. Old workflows keep their original widget
values and use defaults when these controls are absent.

### SC-Sdppp panel compatibility

- Node IDs, connection types, and existing widget keys remain unchanged.
- BEN3-only controls stay visible in other backend modes, disabled with an
  unsupported placeholder instead of disappearing.
- The SC-Sdppp panel shows `***（不支持）` and prevents edits that do not apply
  to the current backend.
- PrimitiveNode controls inherit the target widget's original minimum, maximum,
  and step. Previously cached incorrect ranges are corrected automatically.
- BEN3 and INSPYRENET share the input image pixel size. FeyNoBg always uses 1024.

## Installation

Clone the repository into:

```text
ComfyUI/custom_nodes/Comfyui_PonyToolbox
```

Install dependencies with the Python interpreter used by ComfyUI:

```bash
python -m pip install -r requirements.txt
```

Restart ComfyUI. The matting node uses local INSPYRENET, FeyNoBg, and BEN3 model files and does not require the ComfyUI-RMBG custom node.
