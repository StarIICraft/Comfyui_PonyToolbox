from __future__ import annotations

import hashlib
import json
import math
import os
import random
import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import numpy as np
import torch
from numpy.lib.stride_tricks import sliding_window_view
from PIL import Image, ImageFilter, ImageOps

import folder_paths
from comfy_api.latest import io

try:
    import cv2
except ImportError:
    cv2 = None


IMAGE_EXTENSIONS = ("jpg", "jpeg", "png", "webp", "bmp", "tif", "tiff")
AUTO_SCREEN_LUMA_THRESHOLD = 0.22
OUTPUT_FORMATS = {
    "PNG": "PNG",
    "JPEG": "JPEG",
    "WEBP": "WEBP",
    "TIFF": "TIFF",
}
FORMAT_ALIASES = {"JPG": "JPEG", "MPO": "JPEG", "TIF": "TIFF"}
PHOTOSHOP_JPEG_QUALITY = (0, 10, 20, 30, 40, 50, 60, 70, 80, 85, 90, 95, 100)
PIL_RESAMPLE = {
    "Lanczos": Image.Resampling.LANCZOS,
    "Bicubic": Image.Resampling.BICUBIC,
    "Nearest": Image.Resampling.NEAREST,
}
SINGLE_POSITIONS = (
    "左上",
    "右上",
    "左下",
    "右下",
    "上左/上右随机",
    "下左/下右随机",
    "四角随机",
    "任意边随机",
    "任意位置随机",
)
ARRAY_PATTERNS = ("网格化", "网格偏移阵列", "随机阵列")
SINGLE_LAYER_MODES = (
    "自动（暗底滤色/亮底正常）",
    "正常",
    "正片叠底",
    "滤色",
    "叠加",
    "柔光",
    "强光",
    "变暗",
    "变亮",
    "颜色减淡",
    "颜色加深",
    "差值",
    "排除",
    "线性减淡（添加）",
)
ARRAY_LAYER_MODES = SINGLE_LAYER_MODES[1:]


@dataclass
class SourceMetadata:
    dpi: tuple[float, float] | None = None
    exif: bytes | None = None
    icc_profile: bytes | None = None
    xmp: bytes | None = None


@dataclass
class ImageRecord:
    name: str
    path: Path | None = None
    image: Image.Image | None = None
    source_format: str | None = None
    metadata: SourceMetadata = field(default_factory=SourceMetadata)

    def load(self) -> Image.Image:
        if self.image is not None:
            return self.image
        return _load_image_file(self.path)[0]


@dataclass(frozen=True)
class WatermarkSettings:
    seed: int
    resize_mode: str
    target_width: int
    target_height: int
    megapixels: float
    crop_mode: str
    canvas_color: str
    interpolation: str
    watermark_size_percent: float
    edge_distance_percent: float
    placement_mode: str
    single_position: str
    avoid_subject: bool
    array_pattern: str
    array_gap_percent: float
    array_subject_opacity: float
    position_jitter: bool
    jitter_percent: float
    single_layer_mode: str
    array_layer_mode: str
    shadow: bool
    shadow_range: int
    shadow_feather: float
    shadow_opacity: float
    watermark_opacity: float


@dataclass
class WatermarkTask:
    source: ImageRecord
    logo: Image.Image
    settings: WatermarkSettings
    previous: WatermarkTask | None = None


@dataclass
class ImageBatch:
    items: list[ImageRecord | WatermarkTask]
    kind: str = "source"


@dataclass
class WatermarkChain:
    kind: str
    inherited: WatermarkSettings
    quality: int
    images: list[Image.Image] | None = None
    batch: ImageBatch | None = None


PONY_IMAGE_BATCH = io.Custom("PONY_IMAGE_BATCH")
PONY_IMAGE_BATCH.Type = ImageBatch
PONY_WATERMARK_CHAIN = io.Custom("PONY_WATERMARK_CHAIN")
PONY_WATERMARK_CHAIN.Type = WatermarkChain


def _parse_dpi(info: dict[str, Any]) -> tuple[float, float] | None:
    dpi = info.get("dpi")
    if dpi is None:
        return None
    if isinstance(dpi, (int, float)):
        dpi = (dpi, dpi)
    if len(dpi) < 2 or not all(math.isfinite(float(value)) and float(value) > 0 for value in dpi[:2]):
        return None
    return float(dpi[0]), float(dpi[1])


def _clean_exif(image: Image.Image) -> bytes | None:
    exif = image.getexif()
    if not exif:
        return None
    exif.pop(0x0112, None)
    return exif.tobytes()


def _read_image_file(path: Path) -> tuple[Image.Image, SourceMetadata, str]:
    with Image.open(path) as opened:
        opened.seek(0)
        opened.load()
        source_format = (opened.format or path.suffix.lstrip(".")).upper()
        metadata = SourceMetadata(
            dpi=_parse_dpi(opened.info),
            exif=_clean_exif(opened),
            icc_profile=opened.info.get("icc_profile"),
            xmp=_xmp_bytes(opened.info.get("xmp") or opened.info.get("XML:com.adobe.xmp")),
        )
        transposed = ImageOps.exif_transpose(opened)
        if transposed.mode in ("RGBA", "LA") or "transparency" in transposed.info:
            rgba = transposed.convert("RGBA")
            background = Image.new("RGBA", rgba.size, (0, 0, 0, 255))
            image = Image.alpha_composite(background, rgba).convert("RGB")
        else:
            image = transposed.convert("RGB")
    return image, metadata, source_format


def _load_image_file(path: Path | None) -> tuple[Image.Image, SourceMetadata, str]:
    if path is None:
        raise ValueError("批次中的图像没有文件路径，也没有内存图像。")
    try:
        return _read_image_file(path)
    except (OSError, ValueError) as error:
        raise ValueError(f"无法读取图像：{path}（{error}）") from error


def _inspect_image_file(path: Path) -> tuple[SourceMetadata, str]:
    try:
        with Image.open(path) as opened:
            source_format = (opened.format or path.suffix.lstrip(".")).upper()
            metadata = SourceMetadata(
                dpi=_parse_dpi(opened.info),
                exif=_clean_exif(opened),
                icc_profile=opened.info.get("icc_profile"),
                xmp=_xmp_bytes(opened.info.get("xmp") or opened.info.get("XML:com.adobe.xmp")),
            )
        return metadata, source_format
    except (OSError, ValueError) as error:
        raise ValueError(f"无法读取图像：{path}（{error}）") from error


def _tensor_to_images(tensor: torch.Tensor, label: str) -> list[Image.Image]:
    if not isinstance(tensor, torch.Tensor) or tensor.ndim not in (3, 4):
        raise ValueError(f"{label}必须是 ComfyUI IMAGE 张量。")
    frames = tensor.detach().cpu().float().numpy()
    if frames.ndim == 3:
        frames = frames[None, ...]
    if frames.shape[-1] == 1:
        frames = np.repeat(frames, 3, axis=-1)
    if frames.shape[-1] < 3:
        raise ValueError(f"{label}至少需要 3 个颜色通道。")
    pixels = np.clip(frames[..., :3] * 255.0, 0, 255).round().astype(np.uint8)
    return [Image.fromarray(frame, "RGB").copy() for frame in pixels]


def _images_to_tensor(images: list[Image.Image]) -> torch.Tensor:
    arrays = [np.asarray(image.convert("RGB"), dtype=np.float32) / 255.0 for image in images]
    return torch.from_numpy(np.stack(arrays, axis=0))


def _prepare_logo(image: Image.Image, mask: torch.Tensor | None) -> Image.Image:
    logo = image.convert("RGB")
    if mask is not None:
        if not isinstance(mask, torch.Tensor) or mask.ndim not in (2, 3):
            raise ValueError("贴图透明区蒙版必须是 ComfyUI MASK 张量。")
        masks = mask.detach().cpu().float().numpy()
        if masks.ndim == 2:
            masks = masks[None, ...]
        if masks.shape[1:] != (logo.height, logo.width):
            resized = []
            for item in masks:
                channel = Image.fromarray(np.clip(item * 255.0, 0, 255).astype(np.uint8))
                resized.append(
                    np.asarray(
                        channel.resize(logo.size, Image.Resampling.BILINEAR),
                        dtype=np.float32,
                    )
                    / 255.0
                )
            masks = np.stack(resized, axis=0)
        # ComfyUI LoadImage returns 1 - alpha, so the MASK is the transparent area.
        opacity = np.clip((1.0 - masks[0]) * 255.0, 0, 255).round().astype(np.uint8)
        logo.putalpha(Image.fromarray(opacity, "L"))
    else:
        logo.putalpha(Image.new("L", logo.size, 255))
    bbox = logo.getchannel("A").getbbox()
    if bbox is None:
        raise ValueError("贴图完全透明；请检查贴图图像及透明区蒙版连接。")
    return logo.crop(bbox)


def _canvas_rgb(value: str) -> tuple[int, int, int]:
    text = (value or "").strip().lstrip("#")
    if not re.fullmatch(r"[0-9a-fA-F]{6}", text):
        raise ValueError("补边颜色必须是 6 位十六进制颜色，例如 #000000。")
    return int(text[:2], 16), int(text[2:4], 16), int(text[4:6], 16)


def _resize_background(
    image: Image.Image,
    settings: WatermarkSettings,
) -> Image.Image:
    source = image.convert("RGB")
    width, height = source.size
    method = PIL_RESAMPLE[settings.interpolation]

    if settings.resize_mode == "百万像素":
        if settings.megapixels <= 0:
            raise ValueError("百万像素必须大于 0。")
        total = settings.megapixels * 1_000_000.0
        target_w = max(1, round(math.sqrt(total * width / height)))
        target_h = max(1, round(total / target_w))
        if settings.crop_mode == "裁剪":
            return ImageOps.fit(source, (target_w, target_h), method=method)
        if settings.crop_mode == "拉伸":
            return source.resize((target_w, target_h), method)
        return _contain_on_canvas(source, (target_w, target_h), method, settings.canvas_color)

    target_w, target_h = settings.target_width, settings.target_height
    if target_w <= 0 or target_h <= 0:
        raise ValueError("目标宽度和高度必须大于 0。")
    # Keep the source orientation when one manual size serves a mixed-orientation batch.
    source_is_portrait = height > width
    target_is_portrait = target_h > target_w
    if width != height and target_w != target_h and source_is_portrait != target_is_portrait:
        target_w, target_h = target_h, target_w
    if settings.crop_mode == "裁剪":
        return ImageOps.fit(source, (target_w, target_h), method=method)
    if settings.crop_mode == "拉伸":
        return source.resize((target_w, target_h), method)
    return _contain_on_canvas(source, (target_w, target_h), method, settings.canvas_color)


def _contain_on_canvas(
    source: Image.Image,
    target: tuple[int, int],
    method: Image.Resampling,
    color: str,
) -> Image.Image:
    target_w, target_h = target
    scale = min(target_w / source.width, target_h / source.height)
    fitted_size = (max(1, round(source.width * scale)), max(1, round(source.height * scale)))
    fitted = source.resize(fitted_size, method)
    canvas = Image.new("RGB", target, _canvas_rgb(color))
    canvas.paste(fitted, ((target_w - fitted.width) // 2, (target_h - fitted.height) // 2))
    return canvas


def _size_logo(
    logo: Image.Image,
    canvas_size: tuple[int, int],
    size_percent: float,
    edge_percent: float,
) -> Image.Image:
    if not 0 < size_percent <= 100:
        raise ValueError("贴图占画面百分比必须大于 0 且不超过 100。")
    if edge_percent < 0 or edge_percent >= 50:
        raise ValueError("贴图距边百分比必须在 0（含）到 50（不含）之间。")
    width, height = canvas_size
    short_edge = min(width, height)
    margin = min(round(short_edge * edge_percent / 100.0), (width - 1) // 2, (height - 1) // 2)
    wanted_w = max(1, round(short_edge * size_percent / 100.0))
    scale = wanted_w / logo.width
    scale = min(scale, max(1, width - 2 * margin) / logo.width, max(1, height - 2 * margin) / logo.height)
    target = (max(1, round(logo.width * scale)), max(1, round(logo.height * scale)))
    return logo.resize(target, Image.Resampling.LANCZOS)


def _margin(canvas_size: tuple[int, int], edge_percent: float) -> int:
    width, height = canvas_size
    return min(
        round(min(width, height) * edge_percent / 100.0),
        (width - 1) // 2,
        (height - 1) // 2,
    )


def _edge_subject_map(background: Image.Image) -> Image.Image:
    small = background.convert("L").resize((128, 128), Image.Resampling.BILINEAR)
    gray = np.asarray(small, dtype=np.float32) / 255.0
    dx = np.diff(gray, axis=1, prepend=gray[:, :1])
    dy = np.diff(gray, axis=0, prepend=gray[:1, :])
    energy = np.hypot(dx, dy)
    high = float(np.percentile(energy, 95))
    if high <= 1e-5:
        return Image.new("L", background.size, 0)
    energy = np.clip(energy / high, 0.0, 1.0)
    density = Image.fromarray((energy * 255.0).round().astype(np.uint8), "L")
    # Local density fills the neighborhood of strong outlines into a soft subject-area estimate.
    density = density.filter(ImageFilter.GaussianBlur(radius=4.0))
    density_values = np.asarray(density, dtype=np.float32) / 255.0
    low = float(np.percentile(density_values, 35))
    high = float(np.percentile(density_values, 97))
    if high - low <= 1e-5:
        return Image.new("L", background.size, 0)
    importance = np.clip((density_values - low) / (high - low), 0.0, 1.0)
    importance = (importance * 255.0).round().astype(np.uint8)
    return Image.fromarray(importance, "L").resize(background.size, Image.Resampling.BILINEAR)


def _fine_grained_saliency(background: Image.Image) -> Image.Image | None:
    if cv2 is None or min(background.size) < 16 or not hasattr(cv2, "saliency"):
        return None
    width, height = background.size
    work_width = min(256, width)
    work_height = max(16, round(height * work_width / width))
    rgb = np.asarray(background.convert("RGB"))
    small = cv2.resize(rgb[..., ::-1], (work_width, work_height), interpolation=cv2.INTER_AREA)
    saliency = cv2.saliency.StaticSaliencyFineGrained_create()
    success, values = saliency.computeSaliency(small)
    if not success or values is None or float(values.max()) <= 0:
        return None
    values = values.astype(np.float32).reshape(work_height, work_width)
    low, high = np.percentile(values, (25, 98))
    if high - low <= 1e-5:
        return Image.new("L", background.size, 0)
    normalized = np.clip((values - low) / (high - low), 0.0, 1.0)
    image = Image.fromarray((normalized * 255.0).round().astype(np.uint8), "L")
    return image.resize(background.size, Image.Resampling.BILINEAR)


def _subject_map(background: Image.Image) -> Image.Image:
    edge = _edge_subject_map(background)
    saliency = _fine_grained_saliency(background)
    if saliency is None:
        return edge
    combined = np.asarray(saliency, dtype=np.float32) * 0.8 + np.asarray(edge, dtype=np.float32) * 0.2
    return Image.fromarray(np.clip(combined, 0, 255).round().astype(np.uint8), "L")


def _subject_energy(background: Image.Image, subject_map: Image.Image | None = None) -> np.ndarray:
    importance = (subject_map or _subject_map(background)).resize((128, 128), Image.Resampling.BILINEAR)
    values = np.asarray(importance, dtype=np.float32) / 255.0
    return np.pad(values, ((1, 0), (1, 0))).cumsum(axis=0).cumsum(axis=1)


def _subject_center(subject_map: Image.Image) -> tuple[float, float] | None:
    small = np.asarray(subject_map.resize((128, 128), Image.Resampling.BILINEAR), dtype=np.float32) / 255.0
    threshold = float(np.percentile(small, 70))
    weights = np.maximum(small - threshold, 0.0)
    total = float(weights.sum())
    if total <= 1e-6:
        return None
    yy, xx = np.indices(weights.shape, dtype=np.float32)
    return float((weights * xx).sum() / total / 127.0), float((weights * yy).sum() / total / 127.0)


def _subject_coverage(subject_map: Image.Image) -> float:
    small = np.asarray(subject_map.resize((128, 128), Image.Resampling.BILINEAR), dtype=np.float32) / 255.0
    return float(np.mean(small >= 0.45))


def _footprint_score(
    integral: np.ndarray,
    position: tuple[int, int],
    size: tuple[int, int],
    canvas_size: tuple[int, int],
) -> float:
    width, height = canvas_size
    grid_h, grid_w = integral.shape[0] - 1, integral.shape[1] - 1
    x0 = max(0, min(grid_w - 1, math.floor(position[0] * grid_w / width)))
    y0 = max(0, min(grid_h - 1, math.floor(position[1] * grid_h / height)))
    x1 = max(x0 + 1, min(grid_w, math.ceil((position[0] + size[0]) * grid_w / width)))
    y1 = max(y0 + 1, min(grid_h, math.ceil((position[1] + size[1]) * grid_h / height)))
    total = integral[y1, x1] - integral[y0, x1] - integral[y1, x0] + integral[y0, x0]
    return float(total / ((x1 - x0) * (y1 - y0)))


def _single_candidates(
    kind: str,
    bounds: tuple[int, int, int, int],
    rng: random.Random,
    thorough: bool,
) -> list[tuple[int, int]]:
    left, top, right, bottom = bounds

    corners = {"左上": (left, top), "右上": (right, top), "左下": (left, bottom), "右下": (right, bottom)}
    if kind in corners:
        return [corners[kind]]
    if kind == "上左/上右随机":
        return [(left, top), (right, top)]
    if kind == "下左/下右随机":
        return [(left, bottom), (right, bottom)]
    if kind == "四角随机":
        return list(corners.values())

    candidates: list[tuple[int, int]] = []
    if kind == "任意边随机":
        samples = 32 if thorough else 4
        for index in range(samples):
            fraction = (index + rng.random()) / samples
            x = round(left + (right - left) * fraction)
            y = round(top + (bottom - top) * fraction)
            candidates.extend(((x, top), (x, bottom), (left, y), (right, y)))
        return candidates
    if kind == "任意位置随机":
        if thorough:
            grid_x = min(17, right - left + 1)
            grid_y = min(13, bottom - top + 1)
            xs = {round(left + (right - left) * index / max(1, grid_x - 1)) for index in range(grid_x)}
            ys = {round(top + (bottom - top) * index / max(1, grid_y - 1)) for index in range(grid_y)}
            candidates.extend((x, y) for y in sorted(ys) for x in sorted(xs))
        for _index in range(96 if thorough else 1):
            candidates.append((rng.randint(left, right), rng.randint(top, bottom)))
        return candidates
    raise ValueError(f"未知的单贴图位置：{kind}")


def _jitter(
    positions: list[tuple[int, int]],
    tile_size: tuple[int, int],
    canvas_size: tuple[int, int],
    edge_percent: float,
    amount: int,
    rng: random.Random,
) -> list[tuple[int, int]]:
    if amount <= 0:
        return positions
    margin = _margin(canvas_size, edge_percent)
    tile_w, tile_h = tile_size
    width, height = canvas_size
    left, top = margin, margin
    right, bottom = max(left, width - margin - tile_w), max(top, height - margin - tile_h)
    return [
        (
            max(left, min(right, x + rng.randint(-amount, amount))),
            max(top, min(bottom, y + rng.randint(-amount, amount))),
        )
        for x, y in positions
    ]


def _jitter_amount(tile_size: tuple[int, int], percent: float) -> int:
    return max(0, round(min(tile_size) * percent / 100.0))


def _single_positions(
    background: Image.Image,
    tile_size: tuple[int, int],
    settings: WatermarkSettings,
    rng: random.Random,
) -> list[tuple[int, int]]:
    width, height = background.size
    tile_w, tile_h = tile_size
    margin = _margin(background.size, settings.edge_distance_percent)
    bounds = (margin, margin, max(margin, width - margin - tile_w), max(margin, height - margin - tile_h))
    candidates = _single_candidates(settings.single_position, bounds, rng, settings.avoid_subject)
    if settings.avoid_subject and len(candidates) > 1:
        subject_map = _subject_map(background)
        integral = _subject_energy(background, subject_map)
        center = _subject_center(subject_map)
        coverage = _subject_coverage(subject_map)
        if coverage >= 0.55:
            distance_weight = 0.0
        elif coverage > 0.30:
            distance_weight = 0.6 * (0.55 - coverage) / 0.25
        else:
            distance_weight = 0.6

        def score(item: tuple[int, int]) -> float:
            score_value = _footprint_score(integral, item, tile_size, background.size)
            if center is not None and distance_weight > 0:
                item_x = (item[0] + tile_w / 2) / width
                item_y = (item[1] + tile_h / 2) / height
                distance = math.hypot(item_x - center[0], item_y - center[1])
                # Prefer a distant side as well as a low-overlap footprint.
                score_value -= distance * distance_weight
            return score_value + rng.random() * 1e-6

        position = min(
            candidates,
            key=score,
        )
    else:
        position = rng.choice(candidates)
    if settings.position_jitter:
        amount = _jitter_amount(tile_size, settings.jitter_percent)
        return _jitter([position], tile_size, background.size, settings.edge_distance_percent, amount, rng)
    return [position]


def _fit_count(available: int, tile: int, gap: int) -> int:
    return max(1, (available + gap) // (tile + gap))


def _array_positions(
    background: Image.Image,
    tile_size: tuple[int, int],
    settings: WatermarkSettings,
    rng: random.Random,
) -> list[tuple[int, int]]:
    width, height = background.size
    tile_w, tile_h = tile_size
    margin = _margin(background.size, settings.edge_distance_percent)
    available_w, available_h = width - 2 * margin, height - 2 * margin
    if settings.array_gap_percent < 0:
        raise ValueError("阵列间距百分比不能小于 0。")
    gap = round(max(tile_size) * settings.array_gap_percent / 100.0)
    jitter_amount = _jitter_amount(tile_size, settings.jitter_percent) if settings.position_jitter else 0
    cols = _fit_count(available_w, tile_w, gap)
    rows = _fit_count(available_h, tile_h, gap)
    pitch_x, pitch_y = tile_w + gap, tile_h + gap
    positions: list[tuple[int, int]] = []

    if settings.array_pattern == "随机阵列":
        capacity = max(1, cols * rows)
        target_count = max(1, math.ceil(capacity * 0.8))
        left, top = margin, margin
        right, bottom = max(left, width - margin - tile_w), max(top, height - margin - tile_h)
        for _ in range(target_count):
            for _attempt in range(600):
                x, y = rng.randint(left, right), rng.randint(top, bottom)
                if all(
                    x + tile_w + gap <= old_x
                    or old_x + tile_w + gap <= x
                    or y + tile_h + gap <= old_y
                    or old_y + tile_h + gap <= y
                    for old_x, old_y in positions
                ):
                    positions.append((x, y))
                    break
    else:
        if settings.array_pattern == "网格偏移阵列" and cols > 1:
            while cols > 1:
                longest_extent = (cols - 1) * pitch_x + pitch_x // 2 + tile_w
                if longest_extent <= available_w:
                    break
                cols -= 1
        longest_w = (cols - 1) * pitch_x + tile_w
        if settings.array_pattern == "网格偏移阵列" and cols > 1 and rows > 1:
            longest_extent = (cols - 1) * pitch_x + pitch_x // 2 + tile_w
        else:
            longest_extent = longest_w
        total_h = (rows - 1) * pitch_y + tile_h
        start_x = margin + (available_w - longest_extent) // 2
        start_y = margin + (available_h - total_h) // 2
        for row in range(rows):
            y = start_y + row * pitch_y
            for col in range(cols):
                shift = pitch_x // 2 if settings.array_pattern == "网格偏移阵列" and row % 2 else 0
                x = start_x + col * pitch_x + shift
                if settings.position_jitter:
                    jitter = min(jitter_amount, gap // 2)
                    x += rng.randint(-jitter, jitter)
                    y_jittered = y + rng.randint(-jitter, jitter)
                    positions.append((max(margin, min(width - margin - tile_w, x)), max(margin, min(height - margin - tile_h, y_jittered))))
                else:
                    positions.append((x, y))
        return positions

    if settings.position_jitter:
        positions = _jitter(
            positions,
            tile_size,
            background.size,
            settings.edge_distance_percent,
            min(jitter_amount, gap // 2),
            rng,
        )
    return positions


def _tile_alpha(
    tile: Image.Image,
    opacity: float,
    subject_map: Image.Image | None = None,
    position: tuple[int, int] | None = None,
    subject_opacity: float = 1.0,
) -> np.ndarray:
    base_alpha = np.asarray(tile.getchannel("A"), dtype=np.float32)
    if subject_map is None:
        return np.clip(base_alpha * opacity, 0, 255).round().astype(np.uint8)
    if position is None:
        raise ValueError("主体透明度调制需要贴图位置。")
    subject_opacity = max(0.0, min(1.0, subject_opacity))
    subject_region = subject_map.crop((position[0], position[1], position[0] + tile.width, position[1] + tile.height))
    importance = np.asarray(subject_region, dtype=np.float32) / 255.0
    factor = opacity * (1.0 - (1.0 - subject_opacity) * importance)
    return np.clip(base_alpha * factor, 0, 255).round().astype(np.uint8)


def _render_layer(
    canvas_size: tuple[int, int],
    tile: Image.Image,
    positions: list[tuple[int, int]],
    opacity: float,
    subject_map: Image.Image | None = None,
    subject_opacity: float = 1.0,
) -> Image.Image:
    layer = Image.new("RGBA", canvas_size, (0, 0, 0, 0))
    if subject_map is None:
        adjusted = tile.copy()
        adjusted.putalpha(Image.fromarray(_tile_alpha(tile, opacity), "L"))
        for position in positions:
            layer.alpha_composite(adjusted, dest=position)
        return layer
    for position in positions:
        adjusted = tile.copy()
        adjusted.putalpha(
            Image.fromarray(
                _tile_alpha(tile, opacity, subject_map, position, subject_opacity),
                "L",
            )
        )
        layer.alpha_composite(adjusted, dest=position)
    return layer


def _square_dilate_alpha(alpha: np.ndarray, radius: int) -> np.ndarray:
    if radius <= 0:
        return alpha
    window = radius * 2 + 1
    horizontal = np.pad(alpha, ((0, 0), (radius * 2, radius * 2)))
    horizontal = sliding_window_view(horizontal, window, axis=1).max(axis=-1)
    vertical = np.pad(horizontal, ((radius * 2, radius * 2), (0, 0)))
    return sliding_window_view(vertical, window, axis=0).max(axis=-1)


def _render_shadow_silhouette(
    canvas_size: tuple[int, int],
    tile: Image.Image,
    positions: list[tuple[int, int]],
    opacity: float,
    subject_map: Image.Image | None,
    subject_opacity: float,
    radius: int,
) -> Image.Image:
    width, height = canvas_size
    silhouette = np.zeros((height, width), dtype=np.uint8)
    for position in positions:
        alpha = _tile_alpha(tile, opacity, subject_map, position, subject_opacity)
        expanded = _square_dilate_alpha(alpha, radius)
        left, top = position[0] - radius, position[1] - radius
        right, bottom = left + expanded.shape[1], top + expanded.shape[0]
        source_left, source_top = max(0, -left), max(0, -top)
        target_left, target_top = max(0, left), max(0, top)
        target_right, target_bottom = min(width, right), min(height, bottom)
        if target_left >= target_right or target_top >= target_bottom:
            continue
        part = expanded[
            source_top : source_top + target_bottom - target_top,
            source_left : source_left + target_right - target_left,
        ]
        silhouette[target_top:target_bottom, target_left:target_right] = np.maximum(
            silhouette[target_top:target_bottom, target_left:target_right],
            part,
        )
    return Image.fromarray(silhouette, "L")


def _blend(background: np.ndarray, source: np.ndarray, mode: str) -> np.ndarray:
    if mode == "正常":
        return source
    if mode == "正片叠底":
        return background * source
    if mode == "滤色":
        return 1.0 - (1.0 - background) * (1.0 - source)
    if mode == "叠加":
        return np.where(background <= 0.5, 2.0 * background * source, 1.0 - 2.0 * (1.0 - background) * (1.0 - source))
    if mode == "强光":
        return np.where(source <= 0.5, 2.0 * background * source, 1.0 - 2.0 * (1.0 - background) * (1.0 - source))
    if mode == "柔光":
        curve = np.where(
            background <= 0.25,
            ((16.0 * background - 12.0) * background + 4.0) * background,
            np.sqrt(np.maximum(background, 0.0)),
        )
        return np.where(
            source <= 0.5,
            background - (1.0 - 2.0 * source) * background * (1.0 - background),
            background + (2.0 * source - 1.0) * (curve - background),
        )
    if mode == "变暗":
        return np.minimum(background, source)
    if mode == "变亮":
        return np.maximum(background, source)
    if mode == "颜色减淡":
        return np.where(source >= 1.0, 1.0, np.minimum(1.0, background / np.maximum(1.0 - source, 1e-6)))
    if mode == "颜色加深":
        return np.where(source <= 0.0, 0.0, 1.0 - np.minimum(1.0, (1.0 - background) / np.maximum(source, 1e-6)))
    if mode == "差值":
        return np.abs(background - source)
    if mode == "排除":
        return background + source - 2.0 * background * source
    if mode == "线性减淡（添加）":
        return np.minimum(1.0, background + source)
    raise ValueError(f"未知的图层模式：{mode}")


def _composite_layer(
    background: Image.Image,
    layer: Image.Image,
    settings: WatermarkSettings,
    subject_reference_size: int | None = None,
    shadow_silhouette: Image.Image | None = None,
) -> Image.Image:
    pixels = np.asarray(background.convert("RGB"), dtype=np.float32) / 255.0
    rgba = np.asarray(layer, dtype=np.float32) / 255.0
    source = rgba[..., :3]
    alpha = rgba[..., 3]
    original_alpha = alpha.copy()

    mode = settings.single_layer_mode if settings.placement_mode == "单贴图" else settings.array_layer_mode
    if mode.startswith("自动"):
        visible = original_alpha > 0.05
        luminance = pixels @ np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)
        average_luma = float(luminance[visible].mean()) if np.any(visible) else 0.5
        # Decide from the untouched background, not from pixels darkened by the watermark shadow.
        mode = "滤色" if average_luma < AUTO_SCREEN_LUMA_THRESHOLD else "正常"

    if settings.shadow:
        if subject_reference_size is None:
            bbox = layer.getchannel("A").getbbox()
            if bbox is not None:
                subject_reference_size = min(bbox[2] - bbox[0], bbox[3] - bbox[1])
        subject_reference_size = max(1, subject_reference_size or 1)
        shadow_range = max(0, round(subject_reference_size * settings.shadow_range / 100.0))
        shadow_feather = max(0.0, subject_reference_size * settings.shadow_feather / 100.0)
        if shadow_silhouette is None:
            silhouette = Image.fromarray(np.clip(alpha * 255.0, 0, 255).round().astype(np.uint8))
            if shadow_range > 0:
                silhouette = silhouette.filter(ImageFilter.MaxFilter(shadow_range * 2 + 1))
        else:
            silhouette = shadow_silhouette
        if shadow_feather > 0:
            silhouette = silhouette.filter(ImageFilter.GaussianBlur(shadow_feather))
        shadow_alpha = np.asarray(silhouette, dtype=np.float32) / 255.0 * settings.shadow_opacity
        # Gray multiply: only darken toward 25% gray, never add an opaque gray block.
        pixels *= (1.0 - shadow_alpha[..., None] * 0.75)

    blended = np.clip(_blend(pixels, source, mode), 0.0, 1.0)
    result = pixels * (1.0 - alpha[..., None]) + blended * alpha[..., None]
    return Image.fromarray(np.clip(result * 255.0, 0, 255).round().astype(np.uint8), "RGB")


def watermark_image(
    source: Image.Image,
    logo: Image.Image,
    settings: WatermarkSettings,
    rng: random.Random,
) -> Image.Image:
    background = _resize_background(source, settings)
    return watermark_processed_background(background, logo, settings, rng)


def watermark_processed_background(
    background: Image.Image,
    logo: Image.Image,
    settings: WatermarkSettings,
    rng: random.Random,
) -> Image.Image:
    tile = _size_logo(
        logo,
        background.size,
        settings.watermark_size_percent,
        settings.edge_distance_percent,
    )
    if settings.placement_mode == "单贴图":
        positions = _single_positions(background, tile.size, settings, rng)
    elif settings.placement_mode == "阵列贴图":
        positions = _array_positions(background, tile.size, settings, rng)
    else:
        raise ValueError(f"未知的贴图模式：{settings.placement_mode}")
    subject_map = None
    if settings.placement_mode == "阵列贴图" and settings.array_subject_opacity < 1.0:
        subject_map = _subject_map(background)
    layer = _render_layer(
        background.size,
        tile,
        positions,
        settings.watermark_opacity,
        subject_map=subject_map,
        subject_opacity=settings.array_subject_opacity,
    )
    shadow_silhouette = None
    if settings.shadow:
        shadow_radius = max(0, round(min(tile.size) * settings.shadow_range / 100.0))
        shadow_silhouette = _render_shadow_silhouette(
            background.size,
            tile,
            positions,
            settings.watermark_opacity,
            subject_map,
            settings.array_subject_opacity,
            shadow_radius,
        )
    return _composite_layer(
        background,
        layer,
        settings,
        subject_reference_size=min(tile.size),
        shadow_silhouette=shadow_silhouette,
    )


def _xmp_bytes(value: Any) -> bytes | None:
    if value is None or isinstance(value, bytes):
        return value
    return str(value).encode("utf-8")


def _natural_key(text: str) -> list[tuple[int, Any]]:
    return [
        (1, int(part)) if part.isdigit() else (0, part.casefold())
        for part in re.split(r"(\d+)", text)
        if part
    ]


def _resolve_input_folder(value: str) -> Path:
    text = os.path.expandvars(os.path.expanduser((value or "").strip()))
    if not text:
        raise ValueError("请填写输入文件夹。")
    path = Path(text)
    if not path.is_absolute():
        path = Path(folder_paths.get_input_directory()) / path
    return path.resolve()


def _parse_extensions(value: str) -> set[str]:
    parts = [part.strip().lower().lstrip(".") for part in re.split(r"[,;\s]+", value) if part.strip()]
    extensions = {part for part in parts}
    if not extensions or any(not re.fullmatch(r"[a-z0-9]{2,8}", item) for item in extensions):
        raise ValueError("图像扩展名格式无效，例如：jpg,png,webp。")
    return extensions


def _folder_files(folder: Path, recursive: bool, extensions: set[str], sort_order: str) -> list[Path]:
    if not folder.is_dir():
        raise ValueError(f"输入文件夹不存在：{folder}")
    iterator = folder.rglob("*") if recursive else folder.glob("*")
    files = [path for path in iterator if path.is_file() and path.suffix.lower().lstrip(".") in extensions]
    if sort_order == "修改时间":
        files.sort(key=lambda path: (path.stat().st_mtime_ns, _natural_key(str(path))))
    elif sort_order == "文件大小":
        files.sort(key=lambda path: (path.stat().st_size, _natural_key(str(path))))
    else:
        files.sort(key=lambda path: _natural_key(str(path.relative_to(folder))))
    if not files:
        raise ValueError(f"输入文件夹中没有符合条件的图像：{folder}")
    return files


def _settings_from_inputs(**values: Any) -> WatermarkSettings:
    keys = WatermarkSettings.__dataclass_fields__.keys()
    return WatermarkSettings(**{key: values[key] for key in keys})


def _per_image_seed(seed: int, index: int) -> int:
    return (int(seed) + index * 0x9E3779B97F4A7C15) & 0xFFFFFFFFFFFFFFFF


def _output_directory(value: str) -> Path:
    base = Path(folder_paths.get_output_directory()).resolve()
    text = (value or "").strip()
    if not text:
        target = base / "output" / "Pony Batch watermark logo"
    else:
        expanded = os.path.expandvars(os.path.expanduser(text))
        path = Path(expanded)
        target = path.resolve() if path.is_absolute() else (base / path).resolve()
    target.mkdir(parents=True, exist_ok=True)
    return target


def _safe_stem(value: str, fallback: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", value).strip(" .")
    return cleaned[:160] or fallback


def _source_format(record: ImageRecord) -> str:
    source = FORMAT_ALIASES.get(record.source_format or "", record.source_format)
    return source if source in OUTPUT_FORMATS else "PNG"


def _destination(
    folder: Path,
    record: ImageRecord,
    index: int,
    filename_mode: str,
    prefix: str,
    output_format: str,
    used: set[str],
) -> tuple[Path, str]:
    selected = output_format
    if selected == "跟随原图":
        selected = _source_format(record)
    suffix = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp", "TIFF": ".tif"}[selected]
    if filename_mode == "自定义前缀":
        stem = _safe_stem(prefix, "watermark")
        serial = 1
        while True:
            candidate = f"{stem}_{serial:05d}{suffix}"
            if candidate.casefold() not in used and not (folder / candidate).exists():
                break
            serial += 1
    else:
        original = Path(record.name).stem
        stem = _safe_stem(original, "image")
        candidate = stem + suffix
        serial = 2
        while candidate.casefold() in used or (folder / candidate).exists():
            candidate = f"{stem}_{serial}{suffix}"
            serial += 1
    used.add(candidate.casefold())
    return folder / candidate, selected


def _save_image(
    image: Image.Image,
    path: Path,
    output_format: str,
    quality: int,
    dpi_text: str,
    clear_metadata: bool,
    metadata: SourceMetadata,
) -> None:
    quality = max(0, min(12, int(quality)))
    jpeg_quality = PHOTOSHOP_JPEG_QUALITY[quality]
    params: dict[str, Any] = {}
    if dpi_text.strip():
        try:
            dpi = float(dpi_text.strip())
        except ValueError as error:
            raise ValueError("DPI 必须是正数，或留空以沿用原图。") from error
        if not math.isfinite(dpi) or dpi <= 0:
            raise ValueError("DPI 必须是正数，或留空以沿用原图。")
        params["dpi"] = (dpi, dpi)
    elif metadata.dpi is not None:
        params["dpi"] = metadata.dpi

    if output_format == "JPEG":
        params.update(quality=jpeg_quality, optimize=False, progressive=False)
    elif output_format == "WEBP":
        params.update(quality=jpeg_quality, method=6)
    elif output_format == "TIFF":
        params.update(compression="tiff_lzw")
    if not clear_metadata:
        if metadata.exif:
            params["exif"] = metadata.exif
        if metadata.icc_profile:
            params["icc_profile"] = metadata.icc_profile
        if metadata.xmp:
            params["xmp"] = metadata.xmp
    image.convert("RGB").save(path, format=output_format, **params)


def _resolve_task(task: WatermarkTask) -> ImageRecord:
    if task.previous is not None:
        previous = _resolve_task(task.previous)
        output = watermark_processed_background(
            previous.image.convert("RGB"),
            task.logo,
            task.settings,
            random.Random(task.settings.seed),
        )
        return replace(previous, image=output)
    source_image, metadata, source_format = (
        (task.source.image.convert("RGB"), task.source.metadata, task.source.source_format)
        if task.source.image is not None
        else _load_image_file(task.source.path)
    )
    rng = random.Random(task.settings.seed)
    output = watermark_image(source_image, task.logo, task.settings, rng)
    return replace(task.source, image=output, metadata=metadata, source_format=source_format or task.source.source_format)


class PonyBatchWatermark(io.ComfyNode):
    @classmethod
    def define_schema(cls) -> io.Schema:
        return io.Schema(
            node_id="PonyBatchWatermark",
            display_name="Pony 批量 Logo／水印",
            category="PonyToolbox/批处理",
            description="单图或文件夹批量缩放图像并叠加 Logo；阵列批次可一次执行，保存时逐张处理以控制内存。",
            search_aliases=["watermark", "logo", "batch logo", "水印", "自动打标", "Pony"],
            inputs=[
                io.Image.Input("watermark", display_name="Logo／水印图像"),
                io.Mask.Input(
                    "watermark_mask",
                    display_name="透明区蒙版（连接 LoadImage 的 MASK）",
                    optional=True,
                    tooltip="白色代表透明区域，与 ComfyUI LoadImage 的 RGBA MASK 一致；接入后会裁掉透明留白。",
                ),
                io.Combo.Input("input_mode", display_name="输入模式", options=["输入文件夹批处理", "接入单图"], default="输入文件夹批处理"),
                io.Combo.Input("placement_mode", display_name="贴图模式", options=["单贴图", "阵列贴图"], default="单贴图"),
                io.Image.Input("single_image", display_name="单图", optional=True),
                PONY_IMAGE_BATCH.Input("image_batch", display_name="图像批次", optional=True),
                PONY_WATERMARK_CHAIN.Input(
                    "chain_input",
                    display_name="继续贴图输入（上一节点输出）",
                    optional=True,
                    tooltip="接入上一节点“继续贴图输出”后直接在其内存结果上叠加，不再缩放、裁剪或重采样，并继承链首的输出质量。",
                ),
                io.Int.Input("seed", display_name="随机种子", default=0, min=0, max=0xFFFFFFFFFFFFFFFF, control_after_generate=True),
                io.Combo.Input("resize_mode", display_name="图像缩放模式", options=["手动宽高", "百万像素"], default="手动宽高"),
                io.Int.Input("target_width", display_name="目标宽度", default=1500, min=1, max=16384),
                io.Int.Input("target_height", display_name="目标高度", default=2250, min=1, max=16384),
                io.Float.Input("megapixels", display_name="百万像素", default=2.0, min=0.01, max=256.0, step=0.1),
                io.Combo.Input("crop_mode", display_name="裁剪模式", options=["裁剪", "适应（补边）", "拉伸"], default="裁剪"),
                io.String.Input("canvas_color", display_name="补边颜色", default="#000000"),
                io.Combo.Input("interpolation", display_name="缩放插值", options=["Lanczos", "Bicubic", "Nearest"], default="Lanczos"),
                io.Int.Input("output_quality", display_name="输出质量（Photoshop 0–12）", default=10, min=0, max=12),
                io.Float.Input("watermark_size_percent", display_name="贴图占画面百分比", default=12.0, min=0.1, max=100.0, step=0.5, tooltip="按输出图像短边的百分比确定 Logo 宽度；参考图的城堡标记约为短边的 12%。"),
                io.Float.Input("edge_distance_percent", display_name="贴图距画面边缘（短边百分比）", default=2.0, min=0.0, max=49.0, step=0.25, tooltip="参考图的横向留边约为短边的 1%–2%。"),
                io.Boolean.Input("position_jitter", display_name="开启位置抖动", default=False),
                io.Float.Input(
                    "jitter_pixels",
                    display_name="位置抖动（贴图短边百分比）",
                    default=8.0,
                    min=0.0,
                    max=100.0,
                    step=0.5,
                    tooltip="按贴图可见短边的百分比计算最大横向和纵向抖动；贴图及输出分辨率越大，像素位移越大。默认 8% 对应原设置约 14 像素、170 像素短边的效果。",
                ),
                io.Boolean.Input("shadow", display_name="开启贴图投影", default=False),
                io.Float.Input("shadow_range", display_name="投影范围（贴图短边百分比）", default=80.0, min=0.0, max=300.0, step=5.0),
                io.Float.Input("shadow_feather", display_name="投影羽化（贴图短边百分比）", default=60.0, min=0.0, max=300.0, step=5.0),
                io.Float.Input("shadow_opacity", display_name="投影透明度", default=0.45, min=0.0, max=1.0, step=0.05),
                io.Float.Input("watermark_opacity", display_name="贴图透明度", default=1.0, min=0.0, max=1.0, step=0.05),
                io.Combo.Input("single_position", display_name="单贴图位置", options=SINGLE_POSITIONS, default="四角随机"),
                io.Boolean.Input("avoid_subject", display_name="避开主体（快速显著性）", default=True, tooltip="结合快速视觉显著性与轮廓密度，从多个候选位置中优先选择低重叠、远离主体的一侧；不下载模型。固定到单一位置时不会移动。"),
                io.Combo.Input("single_layer_mode", display_name="单贴图图层模式", options=SINGLE_LAYER_MODES, default=SINGLE_LAYER_MODES[0], tooltip="自动模式只在贴图区域平均亮度低于 22% 时使用滤色，其余情况使用正常模式，避免中等亮度背景偏色。"),
                io.Combo.Input("array_pattern", display_name="阵列分布", options=ARRAY_PATTERNS, default="网格化"),
                io.Float.Input("array_gap_percent", display_name="阵列间距（贴图长边百分比）", default=20.0, min=0.0, max=500.0, step=1.0),
                io.Float.Input(
                    "array_subject_opacity",
                    display_name="阵列主体部分贴图透明度",
                    default=0.25,
                    min=0.0,
                    max=1.0,
                    step=0.05,
                    tooltip="相对正常贴图透明度；快速显著性估计为纹理/轮廓密集的主体区域按此倍率淡化，背景区域不变。0 为完全隐藏，1 为不降低。",
                ),
                io.Combo.Input("array_layer_mode", display_name="阵列图层模式", options=ARRAY_LAYER_MODES, default="正常"),
            ],
            outputs=[
                io.Image.Output("image", display_name="单图结果"),
                PONY_IMAGE_BATCH.Output("batch", display_name="批处理任务"),
                io.Int.Output("quality", display_name="输出质量"),
                PONY_WATERMARK_CHAIN.Output(
                    "continue_chain",
                    display_name="继续贴图输出",
                    tooltip="接到另一个 Pony 批量 Logo／水印的“继续贴图输入”。",
                ),
            ],
        )

    @classmethod
    def execute(
        cls,
        watermark: torch.Tensor,
        watermark_mask: torch.Tensor | None = None,
        input_mode: str = "输入文件夹批处理",
        single_image: torch.Tensor | None = None,
        image_batch: ImageBatch | None = None,
        chain_input: WatermarkChain | None = None,
        **values: Any,
    ) -> io.NodeOutput:
        output_quality = int(values["output_quality"])
        logo = _prepare_logo(_tensor_to_images(watermark, "Logo／水印图像")[0], watermark_mask)
        settings_values = {}
        for key in WatermarkSettings.__dataclass_fields__:
            if key == "seed":
                continue
            input_key = "jitter_pixels" if key == "jitter_percent" else key
            settings_values[key] = values[input_key]
        settings = _settings_from_inputs(seed=values["seed"], **settings_values)

        if chain_input is not None:
            if not isinstance(chain_input, WatermarkChain):
                raise ValueError("继续贴图输入必须连接 Pony 批量 Logo／水印的“继续贴图输出”。")
            inherited_quality = chain_input.quality
            if chain_input.kind == "single":
                outputs = []
                for index, source in enumerate(chain_input.images or []):
                    task_settings = replace(settings, seed=_per_image_seed(settings.seed, index))
                    outputs.append(
                        watermark_processed_background(
                            source,
                            logo,
                            task_settings,
                            random.Random(task_settings.seed),
                        )
                    )
                next_chain = WatermarkChain(
                    kind="single",
                    inherited=chain_input.inherited,
                    quality=inherited_quality,
                    images=outputs,
                )
                return io.NodeOutput(_images_to_tensor(outputs), None, inherited_quality, next_chain)

            if chain_input.kind != "batch" or chain_input.batch is None:
                raise ValueError("继续贴图输入不包含可处理的任务。")
            chained_tasks: list[WatermarkTask] = []
            for index, item in enumerate(chain_input.batch.items):
                if not isinstance(item, WatermarkTask):
                    raise ValueError("继续贴图批次缺少上一节点的处理任务。")
                task_settings = replace(settings, seed=_per_image_seed(settings.seed, index))
                chained_tasks.append(
                    WatermarkTask(
                        source=item.source,
                        logo=logo,
                        settings=task_settings,
                        previous=item,
                    )
                )
            next_batch = ImageBatch(chained_tasks, kind="watermarked")
            next_chain = WatermarkChain(
                kind="batch",
                inherited=chain_input.inherited,
                quality=inherited_quality,
                batch=next_batch,
            )
            return io.NodeOutput(None, next_batch, inherited_quality, next_chain)

        if input_mode == "接入单图":
            if single_image is None:
                raise ValueError("输入模式为“接入单图”时，请连接单图输入。")
            outputs = []
            for index, source in enumerate(_tensor_to_images(single_image, "单图")):
                task_settings = replace(settings, seed=_per_image_seed(settings.seed, index))
                outputs.append(watermark_image(source, logo, task_settings, random.Random(task_settings.seed)))
            chain = WatermarkChain(
                kind="single",
                inherited=settings,
                quality=output_quality,
                images=outputs,
            )
            return io.NodeOutput(_images_to_tensor(outputs), None, output_quality, chain)

        if image_batch is None:
            raise ValueError("输入模式为“输入文件夹批处理”时，请连接 Pony 图像文件夹批次输出。")
        tasks: list[WatermarkTask] = []
        for index, item in enumerate(image_batch.items):
            if isinstance(item, WatermarkTask):
                source = item.source
            elif isinstance(item, ImageRecord):
                source = item
            else:
                raise ValueError("图像批次包含未知项目，请重新连接文件夹批次节点。")
            task_settings = replace(settings, seed=_per_image_seed(settings.seed, index))
            tasks.append(WatermarkTask(source=source, logo=logo, settings=task_settings))
        batch = ImageBatch(tasks, kind="watermarked")
        chain = WatermarkChain(
            kind="batch",
            inherited=settings,
            quality=output_quality,
            batch=batch,
        )
        return io.NodeOutput(None, batch, output_quality, chain)


class PonyBatchWatermarkLoadFolder(io.ComfyNode):
    @classmethod
    def define_schema(cls) -> io.Schema:
        return io.Schema(
            node_id="PonyBatchWatermarkLoadFolder",
            display_name="Pony 图像文件夹批量输入",
            category="PonyToolbox/批处理",
            description="扫描图像并保留各自原图名、尺寸与属性；不要求横竖图尺寸一致。",
            search_aliases=["batch image folder", "load folder", "批量输入", "文件夹"],
            inputs=[
                io.String.Input("folder_path", display_name="输入文件夹", default="", placeholder=r"绝对路径，或相对 ComfyUI\input 的路径"),
                io.Boolean.Input("recursive", display_name="包含子文件夹", default=True),
                io.String.Input("extensions", display_name="图像扩展名", default=",".join(IMAGE_EXTENSIONS)),
                io.Combo.Input("sort_order", display_name="读取顺序", options=["文件名（自然顺序）", "修改时间", "文件大小"], default="文件名（自然顺序）"),
            ],
            outputs=[PONY_IMAGE_BATCH.Output("batch", display_name="图像批次")],
        )

    @classmethod
    def execute(cls, folder_path: str, recursive: bool, extensions: str, sort_order: str) -> io.NodeOutput:
        folder = _resolve_input_folder(folder_path)
        files = _folder_files(folder, recursive, _parse_extensions(extensions), sort_order)
        records = []
        for path in files:
            metadata, source_format = _inspect_image_file(path)
            records.append(
                ImageRecord(
                    name=str(path.relative_to(folder)),
                    path=path,
                    source_format=source_format,
                    metadata=metadata,
                )
            )
        return io.NodeOutput(ImageBatch(records, kind="source"))

    @classmethod
    def fingerprint_inputs(cls, folder_path: str, recursive: bool, extensions: str, sort_order: str) -> str:
        folder = _resolve_input_folder(folder_path)
        files = _folder_files(folder, recursive, _parse_extensions(extensions), sort_order)
        digest = hashlib.sha256()
        for path in files:
            stat = path.stat()
            digest.update(str(path).encode("utf-8"))
            digest.update(f"\0{stat.st_size}\0{stat.st_mtime_ns}\0".encode("ascii"))
        return digest.hexdigest()


class PonyBatchWatermarkSave(io.ComfyNode):
    @classmethod
    def define_schema(cls) -> io.Schema:
        default_folder = str(Path(folder_paths.get_output_directory()) / "output" / "Pony Batch watermark logo")
        return io.Schema(
            node_id="PonyBatchWatermarkSave",
            display_name="Pony 批量水印保存图像",
            category="PonyToolbox/批处理",
            description="逐张保存单图或水印批次；默认输出到 ComfyUI/output/output/Pony Batch watermark logo。",
            search_aliases=["save batch image", "save watermark", "批量保存", "保存图像"],
            is_output_node=True,
            not_idempotent=True,
            inputs=[
                io.Image.Input("image", display_name="单图结果", optional=True),
                PONY_IMAGE_BATCH.Input("batch", display_name="批处理任务", optional=True),
                io.Int.Input("quality", display_name="质量（连接主节点 quality）", default=10, min=0, max=12),
                io.Combo.Input("filename_mode", display_name="文件名来源", options=["自定义前缀", "原图名称"], default="自定义前缀"),
                io.String.Input("filename_prefix", display_name="自定义文件名前缀", default="watermark"),
                io.String.Input("output_folder", display_name="输出文件夹", default="", placeholder=default_folder),
                io.Combo.Input("output_format", display_name="输出格式", options=["跟随原图", "JPEG", "PNG", "WEBP", "TIFF"], default="JPEG"),
                io.String.Input("dpi", display_name="DPI（留空沿用原图）", default=""),
                io.Boolean.Input("clear_metadata", display_name="清除图像属性信息", default=True),
            ],
            outputs=[io.String.Output("saved_files", display_name="已保存文件")],
        )

    @classmethod
    def execute(
        cls,
        image: torch.Tensor | None = None,
        batch: ImageBatch | None = None,
        quality: int = 10,
        filename_mode: str = "自定义前缀",
        filename_prefix: str = "watermark",
        output_folder: str = "",
        output_format: str = "JPEG",
        dpi: str = "",
        clear_metadata: bool = True,
    ) -> io.NodeOutput:
        if image is not None and batch is not None:
            raise ValueError("单图结果和批处理任务同时接入；请只连接当前输入模式对应的输出。")
        if image is None and batch is None:
            raise ValueError("请连接单图结果或批处理任务。")
        if not 0 <= int(quality) <= 12:
            raise ValueError("输出质量必须在 0–12 之间。")
        folder = _output_directory(output_folder)
        items: list[ImageRecord | WatermarkTask]
        if batch is not None:
            items = batch.items
            kind = batch.kind
        else:
            kind = "single"
            frames = _tensor_to_images(image, "单图结果")
            items = [ImageRecord(name=f"image_{index:04d}", image=frame) for index, frame in enumerate(frames, 1)]
        if not items:
            raise ValueError("没有可保存的图像。")

        paths: list[str] = []
        used: set[str] = set()
        for index, item in enumerate(items, 1):
            if isinstance(item, WatermarkTask):
                record = _resolve_task(item)
            elif isinstance(item, ImageRecord):
                record = item
            else:
                raise ValueError("批处理任务包含未知项目。")
            rendered = record.load()
            destination, selected_format = _destination(
                folder, record, index, filename_mode, filename_prefix, output_format, used
            )
            _save_image(
                rendered,
                destination,
                selected_format,
                quality,
                dpi,
                clear_metadata,
                record.metadata,
            )
            paths.append(str(destination))
        return io.NodeOutput("\n".join(paths))


NODE_CLASS_MAPPINGS = {
    "PonyBatchWatermark": PonyBatchWatermark,
    "PonyBatchWatermarkLoadFolder": PonyBatchWatermarkLoadFolder,
    "PonyBatchWatermarkSave": PonyBatchWatermarkSave,
}
NODE_DISPLAY_NAME_MAPPINGS = {
    "PonyBatchWatermark": "Pony 批量 Logo／水印",
    "PonyBatchWatermarkLoadFolder": "Pony 图像文件夹批量输入",
    "PonyBatchWatermarkSave": "Pony 批量水印保存图像",
}
