import random
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import numpy as np
import torch
from PIL import Image, ImageDraw, ImageFilter, PngImagePlugin

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parent.parent)]

import pony_batch_watermark as watermark


def settings(**changes):
    values = dict(
        seed=7,
        resize_mode="手动宽高",
        target_width=400,
        target_height=300,
        megapixels=1.0,
        crop_mode="裁剪",
        canvas_color="#000000",
        interpolation="Lanczos",
        watermark_size_percent=10.0,
        edge_distance_percent=2.0,
        placement_mode="单贴图",
        single_position="左上",
        avoid_subject=False,
        array_pattern="网格化",
        array_gap_percent=20.0,
        array_subject_opacity=1.0,
        position_jitter=False,
        jitter_percent=8.0,
        single_layer_mode="正常",
        array_layer_mode="正常",
        shadow=False,
        shadow_range=4,
        shadow_feather=4.0,
        shadow_opacity=0.45,
        watermark_opacity=1.0,
    )
    values.update(changes)
    return watermark.WatermarkSettings(**values)


def logo(size=(80, 40)):
    image = Image.new("RGBA", size, (0, 0, 0, 0))
    ImageDraw.Draw(image).rectangle((0, 0, size[0] - 1, size[1] - 1), fill=(255, 30, 30, 255))
    return image


def main_defaults(**changes):
    schema = watermark.PonyBatchWatermark.define_schema()
    values = {
        item.id: item.default
        for item in schema.inputs
        if item.id not in {"watermark", "watermark_mask", "single_image", "image_batch", "chain_input", "output_quality"}
    }
    values.update(changes)
    return values


def changed_bbox(before, after, threshold=20):
    difference = np.max(
        np.abs(np.asarray(before.convert("RGB"), dtype=np.int16) - np.asarray(after.convert("RGB"), dtype=np.int16)),
        axis=2,
    )
    ys, xs = np.where(difference > threshold)
    return int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1


class WatermarkCoreTests(unittest.TestCase):
    def test_manual_size_swaps_dimensions_for_mixed_orientations(self):
        config = settings(target_width=800, target_height=1200)
        landscape = watermark._resize_background(Image.new("RGB", (1600, 900), "red"), config)
        portrait = watermark._resize_background(Image.new("RGB", (900, 1600), "red"), config)
        self.assertEqual(landscape.size, (1200, 800))
        self.assertEqual(portrait.size, (800, 1200))

    def test_megapixel_mode_preserves_aspect_and_pixel_budget(self):
        config = settings(resize_mode="百万像素", megapixels=0.48)
        result = watermark._resize_background(Image.new("RGB", (1600, 900), "red"), config)
        self.assertAlmostEqual(result.width / result.height, 16 / 9, places=2)
        self.assertAlmostEqual(result.width * result.height / 1_000_000, 0.48, delta=0.015)

    def test_fixed_corner_respects_percentage_margin(self):
        background = Image.new("RGB", (400, 300), (20, 40, 80))
        result = watermark.watermark_image(background, logo(), settings(), random.Random(1))
        box = changed_bbox(background, result)
        self.assertGreaterEqual(box[0], 6)
        self.assertGreaterEqual(box[1], 6)
        self.assertLess(box[0], 10)
        self.assertLess(box[1], 10)

    def test_subject_avoidance_prefers_low_detail_side(self):
        background = Image.new("RGB", (800, 500), (70, 110, 130))
        draw = ImageDraw.Draw(background)
        for x in range(0, 300, 12):
            draw.line((x, 0, 700 - x, 499), fill=(250, 220, 120), width=6)
        config = settings(
            target_width=800,
            target_height=500,
            single_position="任意位置随机",
            avoid_subject=True,
            watermark_size_percent=8,
        )
        result = watermark.watermark_image(background, logo(), config, random.Random(42))
        box = changed_bbox(background, result, threshold=30)
        self.assertGreater(box[0], 400)

    def test_grid_and_offset_arrays_remain_inside_margins_and_do_not_overlap(self):
        background = Image.new("RGB", (1000, 600), (20, 30, 40))
        for pattern in ("网格化", "网格偏移阵列"):
            config = settings(
                target_width=1000,
                target_height=600,
                placement_mode="阵列贴图",
                array_pattern=pattern,
            )
            resized_logo = watermark._size_logo(logo(), background.size, 10, 2)
            positions = watermark._array_positions(background, resized_logo.size, config, random.Random(3))
            self.assertGreater(len(positions), 10)
            margin = watermark._margin(background.size, 2)
            for x, y in positions:
                self.assertGreaterEqual(x, margin)
                self.assertGreaterEqual(y, margin)
                self.assertLessEqual(x + resized_logo.width, background.width - margin)
                self.assertLessEqual(y + resized_logo.height, background.height - margin)
            for index, first in enumerate(positions):
                for second in positions[index + 1 :]:
                    separated = (
                        first[0] + resized_logo.width <= second[0]
                        or second[0] + resized_logo.width <= first[0]
                        or first[1] + resized_logo.height <= second[1]
                        or second[1] + resized_logo.height <= first[1]
                    )
                    self.assertTrue(separated, (pattern, first, second))

    def test_random_array_is_staggered_and_bounded(self):
        background = Image.new("RGB", (900, 700), (30, 30, 30))
        config = settings(
            target_width=900,
            target_height=700,
            placement_mode="阵列贴图",
            array_pattern="随机阵列",
            array_gap_percent=30,
        )
        tile = watermark._size_logo(logo(), background.size, 10, 2)
        positions = watermark._array_positions(background, tile.size, config, random.Random(11))
        self.assertGreater(len(positions), 4)
        self.assertEqual(len(positions), len(set(positions)))
        self.assertNotEqual([y for _, y in positions], sorted(y for _, y in positions))

    def test_drop_shadow_darkens_beyond_logo_geometry(self):
        background = Image.new("RGB", (300, 200), (180, 180, 180))
        layer = Image.new("RGBA", background.size, (0, 0, 0, 0))
        layer.alpha_composite(logo((40, 20)), dest=(130, 90))
        plain = watermark._composite_layer(background, layer, settings())
        config = settings(shadow=True, shadow_range=30, shadow_feather=10, shadow_opacity=0.8)
        shadowed = watermark._composite_layer(background, layer, config)
        self.assertEqual(np.asarray(plain, dtype=np.int16)[85, 125].tolist(), [180, 180, 180])
        self.assertLess(int(np.asarray(shadowed)[85, 125, 0]), 160)

    def test_tile_shadow_dilation_matches_reference_max_filter(self):
        canvas = (80, 70)
        tile = logo((12, 10))
        positions = [(24, 18), (2, 3), (65, 58)]
        layer = watermark._render_layer(canvas, tile, positions, 0.6)
        reference = layer.getchannel("A").filter(ImageFilter.MaxFilter(11))
        optimized = watermark._render_shadow_silhouette(
            canvas,
            tile,
            positions,
            0.6,
            None,
            1.0,
            radius=5,
        )
        np.testing.assert_array_equal(np.asarray(optimized), np.asarray(reference))

    def test_single_auto_mode_uses_screen_on_dark_and_normal_on_light(self):
        source_logo = logo((40, 20))
        layer = watermark._render_layer((80, 50), source_logo, [(20, 15)], 1.0)
        dark = watermark._composite_layer(Image.new("RGB", (80, 50), (20, 20, 20)), layer, settings(single_layer_mode="自动（暗底滤色/亮底正常）"))
        light = watermark._composite_layer(Image.new("RGB", (80, 50), (220, 220, 220)), layer, settings(single_layer_mode="自动（暗底滤色/亮底正常）"))
        medium = watermark._composite_layer(Image.new("RGB", (80, 50), (120, 95, 80)), layer, settings(single_layer_mode="自动（暗底滤色/亮底正常）"))
        medium_shadowed = watermark._composite_layer(
            Image.new("RGB", (80, 50), (105, 92, 80)),
            layer,
            settings(
                single_layer_mode="自动（暗底滤色/亮底正常）",
                shadow=True,
                shadow_range=0,
                shadow_feather=0,
                shadow_opacity=1.0,
            ),
        )
        # Screen adds source to dark backdrop; normal simply replaces it.
        self.assertGreater(int(np.asarray(dark)[25, 30, 1]), 20)
        self.assertEqual(np.asarray(light)[25, 30].tolist(), [255, 30, 30])
        self.assertEqual(np.asarray(medium)[25, 30].tolist(), [255, 30, 30])
        self.assertEqual(np.asarray(medium_shadowed)[25, 30].tolist(), [255, 30, 30])

    def test_subject_avoidance_moves_to_opposite_side_of_textured_person(self):
        if watermark.cv2 is None:
            self.skipTest("OpenCV 显著性后端不可用")
        width, height = 900, 520
        yy, xx = np.indices((height, width))
        base = np.full((height, width, 3), (175, 135, 115), dtype=np.float32)
        base += (10 * np.sin(xx * 1.4) * np.sin(yy * 1.4))[..., None]
        background = Image.fromarray(np.clip(base, 0, 255).astype(np.uint8), "RGB")
        draw = ImageDraw.Draw(background)
        draw.ellipse((170, 150, 410, 520), fill=(45, 28, 25))
        draw.ellipse((215, 235, 375, 480), fill=(120, 70, 55))
        draw.ellipse((132, 110, 448, 290), fill=(60, 35, 28))
        for index in range(10):
            x = 170 + index * 25
            y = 150 + int(35 * np.sin(index * 0.85))
            draw.ellipse((x, y, x + 24, y + 32), fill=(225, 175, 70))
            draw.ellipse((x + 7, y + 6, x + 14, y + 16), fill=(35, 25, 20))
        draw.ellipse((245, 330, 280, 350), fill=(235, 230, 220))
        draw.ellipse((315, 330, 350, 350), fill=(235, 230, 220))
        config = settings(
            target_width=width,
            target_height=height,
            single_position="上左/上右随机",
            avoid_subject=True,
            watermark_size_percent=10,
        )
        tile = watermark._size_logo(logo((100, 50)), background.size, 10, 2)
        position = watermark._single_positions(background, tile.size, config, random.Random(3))[0]
        self.assertGreater(position[0], width // 2)

    def test_full_frame_subject_uses_cleanest_open_region(self):
        background = Image.new("RGB", (800, 500), (80, 80, 80))
        subject_map = Image.new("L", background.size, 180)
        ImageDraw.Draw(subject_map).rectangle((620, 40, 680, 100), fill=0)
        config = settings(
            target_width=800,
            target_height=500,
            single_position="任意位置随机",
            avoid_subject=True,
            watermark_size_percent=5,
        )
        tile = watermark._size_logo(logo((100, 50)), background.size, 5, 2)
        with patch.object(watermark, "_subject_map", return_value=subject_map):
            position = watermark._single_positions(background, tile.size, config, random.Random(5))[0]
        self.assertGreaterEqual(position[0], 620)
        self.assertLessEqual(position[0] + tile.width, 680)
        self.assertGreaterEqual(position[1], 40)
        self.assertLessEqual(position[1] + tile.height, 100)

    def test_opacity_scales_logo_alpha(self):
        background = Image.new("RGB", (100, 80), (0, 0, 0))
        result = watermark.watermark_image(background, logo(), settings(target_width=100, target_height=80, watermark_opacity=0.25), random.Random(1))
        red = int(np.asarray(result)[5, 5, 0])
        self.assertGreater(red, 45)
        self.assertLess(red, 80)

    def test_array_subject_opacity_fades_only_subject_footprints(self):
        subject_map = Image.new("L", (200, 100), 0)
        ImageDraw.Draw(subject_map).rectangle((120, 0, 199, 99), fill=255)
        layer = watermark._render_layer(
            (200, 100),
            logo((30, 20)),
            [(10, 10), (150, 10)],
            1.0,
            subject_map=subject_map,
            subject_opacity=0.2,
        )
        alpha = np.asarray(layer.getchannel("A"))
        self.assertEqual(int(alpha[15, 15]), 255)
        self.assertAlmostEqual(int(alpha[15, 155]), 51, delta=1)

    def test_generated_subject_map_is_lower_on_plain_background(self):
        background = Image.new("RGB", (400, 300), (70, 100, 120))
        draw = ImageDraw.Draw(background)
        for x in range(180, 330, 8):
            draw.rectangle((x, 70, x + 3, 230), fill=(240, 210, 130))
        importance = watermark._subject_map(background)
        self.assertEqual(importance.size, background.size)
        self.assertGreater(
            float(np.asarray(importance)[150, 250]),
            float(np.asarray(importance)[30, 30]) + 50,
        )


class BatchAndSaveTests(unittest.TestCase):
    def make_folder(self, root):
        source = root / "source"
        source.mkdir()
        exif = Image.Exif()
        exif[0x010F] = "PonyTestCamera"
        exif[0x0112] = 6
        landscape = Image.new("RGB", (900, 600), (10, 80, 110))
        landscape.save(source / "B_landscape.jpg", quality=95, exif=exif)
        pnginfo = PngImagePlugin.PngInfo()
        pnginfo.add_text("Author", "PonyTest")
        portrait = Image.new("RGB", (500, 850), (50, 30, 90))
        portrait.save(source / "A_portrait.png", pnginfo=pnginfo, dpi=(240, 240))
        nested = source / "nested"
        nested.mkdir()
        Image.new("RGB", (480, 320), (80, 90, 20)).save(nested / "C_nested.jpg")
        return source

    def test_folder_scan_natural_order_and_recursive(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = self.make_folder(Path(tmp))
            output = watermark.PonyBatchWatermarkLoadFolder.execute(str(source), True, "jpg,png", "文件名（自然顺序）").args[0]
            self.assertEqual([Path(item.name).name for item in output.items], ["A_portrait.png", "B_landscape.jpg", "C_nested.jpg"])
            self.assertTrue(all(item.image is None and item.path for item in output.items))
            self.assertAlmostEqual(output.items[0].metadata.dpi[0], 240.0, delta=0.1)
            # exif_transpose does not mutate the saved file; cached EXIF must not keep orientation 6.
            saved_exif = Image.Exif()
            saved_exif.load(output.items[1].metadata.exif)
            self.assertNotIn(0x0112, saved_exif)

    def test_lazy_batch_processes_each_original_dimension_and_saves(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = self.make_folder(root)
            batch = watermark.PonyBatchWatermarkLoadFolder.execute(str(source), True, "jpg,png", "文件名（自然顺序）").args[0]
            config = settings(
                target_width=400,
                target_height=600,
                watermark_size_percent=8,
                single_position="四角随机",
                avoid_subject=False,
            )
            params = {
                item.id: item.default
                for item in watermark.PonyBatchWatermark.define_schema().inputs
                if item.id not in {"watermark", "watermark_mask", "input_mode", "single_image", "image_batch", "chain_input", "seed", "output_quality"}
            }
            params.update(target_width=400, target_height=600, watermark_size_percent=8, single_position="四角随机", avoid_subject=False)
            results = watermark.PonyBatchWatermark.execute(
                watermark=torch.zeros((1, 32, 64, 3)),
                watermark_mask=None,
                input_mode="输入文件夹批处理",
                single_image=None,
                image_batch=batch,
                seed=19,
                **params,
                output_quality=10,
            ).args
            self.assertIsNone(results[0])
            self.assertEqual(results[2], 10)
            self.assertTrue(all(isinstance(item, watermark.WatermarkTask) for item in results[1].items))
            destination = root / "out"
            saved = watermark.PonyBatchWatermarkSave.execute(
                batch=results[1],
                quality=results[2],
                filename_mode="原图名称",
                filename_prefix="unused",
                output_folder=str(destination),
                output_format="PNG",
                dpi="",
                clear_metadata=False,
            ).args[0].splitlines()
            self.assertEqual(len(saved), 3)
            with Image.open(saved[0]) as first, Image.open(saved[1]) as second, Image.open(saved[2]) as third:
                self.assertEqual(first.size, (400, 600))
                self.assertEqual(second.size, (600, 400))
                self.assertEqual(third.size, (600, 400))
                self.assertAlmostEqual(first.info["dpi"][0], 240, delta=1)

    def test_save_honors_default_folder_format_prefix_dpi_and_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = self.make_folder(root)
            with Image.open(source / "B_landscape.jpg") as exif_source:
                record = watermark.ImageRecord(
                    name="original.jpg",
                    image=Image.new("RGB", (64, 48), "red"),
                    source_format="JPEG",
                    metadata=watermark.SourceMetadata(exif=exif_source.info.get("exif"), dpi=(300, 300)),
                )
            batch = watermark.ImageBatch([record])
            saved_clean = watermark.PonyBatchWatermarkSave.execute(
                batch=batch,
                quality=10,
                filename_mode="自定义前缀",
                filename_prefix="brand:test",
                output_folder=str(root / "clean"),
                output_format="JPEG",
                dpi="150",
                clear_metadata=True,
            ).args[0].splitlines()[0]
            saved_keep = watermark.PonyBatchWatermarkSave.execute(
                batch=batch,
                quality=12,
                filename_mode="自定义前缀",
                filename_prefix="brand",
                output_folder=str(root / "keep"),
                output_format="JPEG",
                dpi="",
                clear_metadata=False,
            ).args[0].splitlines()[0]
            with Image.open(saved_clean) as clean, Image.open(saved_keep) as keep:
                self.assertEqual(Path(saved_clean).name, "brand_test_00001.jpg")
                self.assertAlmostEqual(clean.info["dpi"][0], 150, delta=1)
                self.assertAlmostEqual(keep.info["dpi"][0], 300, delta=1)
                self.assertNotIn("exif", clean.info)
                self.assertIn("exif", keep.info)

    def test_default_output_folder_uses_requested_nested_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            output_root = Path(tmp) / "output"
            with patch.object(watermark.folder_paths, "get_output_directory", return_value=str(output_root)):
                folder = watermark._output_directory("")
            self.assertEqual(folder, output_root / "output" / "Pony Batch watermark logo")
            self.assertTrue(folder.is_dir())

    def test_single_chain_inherits_size_interpolation_and_quality(self):
        background = torch.full((1, 300, 400, 3), 0.15)
        red_logo = torch.zeros((1, 40, 80, 3))
        red_logo[..., 0] = 1.0
        blue_logo = torch.zeros((1, 40, 80, 3))
        blue_logo[..., 2] = 1.0
        first_params = main_defaults(
            input_mode="接入单图",
            seed=5,
            target_width=120,
            target_height=90,
            interpolation="Lanczos",
            output_quality=10,
            watermark_size_percent=15.0,
            single_position="左上",
            avoid_subject=False,
            single_layer_mode="正常",
            shadow=False,
        )
        first = watermark.PonyBatchWatermark.execute(
            watermark=red_logo,
            single_image=background,
            **first_params,
        ).args
        self.assertEqual(tuple(first[0].shape), (1, 90, 120, 3))
        self.assertEqual(first[2], 10)
        self.assertIsInstance(first[3], watermark.WatermarkChain)

        # The second node has deliberately different resize/interpolation/quality widgets.
        second_params = main_defaults(
            input_mode="输入文件夹批处理",
            seed=11,
            resize_mode="百万像素",
            target_width=60,
            target_height=45,
            megapixels=0.01,
            crop_mode="拉伸",
            interpolation="Nearest",
            output_quality=1,
            watermark_size_percent=15.0,
            single_position="右下",
            avoid_subject=False,
            single_layer_mode="正常",
            shadow=False,
        )
        second = watermark.PonyBatchWatermark.execute(
            watermark=blue_logo,
            chain_input=first[3],
            **second_params,
        ).args
        self.assertEqual(tuple(second[0].shape), (1, 90, 120, 3))
        self.assertEqual(second[2], 10)
        self.assertIsNone(second[1])
        pixels = second[0][0].numpy()
        self.assertGreater(float(pixels[5, 5, 0]), 0.9)
        self.assertGreater(float(pixels[84, 114, 2]), 0.9)

    def test_batch_chain_is_lazy_and_inherits_first_quality(self):
        source = watermark.ImageRecord(name="photo.png", image=Image.new("RGB", (400, 300), (30, 30, 30)), source_format="PNG")
        batch = watermark.ImageBatch([source])
        red_logo = torch.zeros((1, 40, 80, 3))
        red_logo[..., 0] = 1.0
        blue_logo = torch.zeros((1, 40, 80, 3))
        blue_logo[..., 2] = 1.0
        common = dict(
            input_mode="输入文件夹批处理",
            target_width=120,
            target_height=90,
            watermark_size_percent=15.0,
            avoid_subject=False,
            single_layer_mode="正常",
            shadow=False,
        )
        first = watermark.PonyBatchWatermark.execute(
            watermark=red_logo,
            image_batch=batch,
            **main_defaults(seed=3, output_quality=11, single_position="左上", **common),
        ).args
        self.assertIsNone(first[0])
        second = watermark.PonyBatchWatermark.execute(
            watermark=blue_logo,
            chain_input=first[3],
            **main_defaults(
                seed=9,
                resize_mode="百万像素",
                megapixels=0.01,
                crop_mode="拉伸",
                interpolation="Nearest",
                output_quality=0,
                single_position="右下",
                **common,
            ),
        ).args
        self.assertEqual(second[2], 11)
        self.assertIsNone(second[0])
        task = second[1].items[0]
        self.assertIsInstance(task, watermark.WatermarkTask)
        self.assertIsNotNone(task.previous)
        resolved = watermark._resolve_task(task)
        self.assertEqual(resolved.image.size, (120, 90))
        pixels = np.asarray(resolved.image)
        self.assertGreater(int(pixels[5, 5, 0]), 230)
        self.assertGreater(int(pixels[84, 114, 2]), 230)


class SchemaTests(unittest.TestCase):
    def test_schema_and_array_modes(self):
        schema = watermark.PonyBatchWatermark.define_schema()
        schema.validate()
        self.assertEqual(
            [output.io_type for output in schema.outputs],
            ["IMAGE", "PONY_IMAGE_BATCH", "INT", "PONY_WATERMARK_CHAIN"],
        )
        self.assertNotIn("自动（暗底滤色/亮底正常）", watermark.ARRAY_LAYER_MODES)
        self.assertEqual(watermark.ARRAY_PATTERNS, ("网格化", "网格偏移阵列", "随机阵列"))
        values = {item.id: item for item in schema.inputs}
        self.assertEqual(values["shadow_range"].default, 80.0)
        self.assertEqual(values["shadow_feather"].default, 60.0)
        self.assertEqual(values["array_subject_opacity"].default, 0.25)
        self.assertEqual(values["jitter_pixels"].default, 8.0)
        self.assertTrue(any(item.id == "chain_input" for item in schema.inputs))
        input_ids = [item.id for item in schema.inputs]
        main_switches = ["input_mode", "placement_mode"]
        shared = [
            "seed",
            "resize_mode",
            "target_width",
            "target_height",
            "megapixels",
            "crop_mode",
            "canvas_color",
            "interpolation",
            "output_quality",
            "watermark_size_percent",
            "edge_distance_percent",
            "position_jitter",
            "jitter_pixels",
            "shadow",
            "shadow_range",
            "shadow_feather",
            "shadow_opacity",
            "watermark_opacity",
        ]
        single = ["single_position", "avoid_subject", "single_layer_mode"]
        array = ["array_pattern", "array_gap_percent", "array_subject_opacity", "array_layer_mode"]
        positions = [input_ids.index(name) for name in main_switches + shared + single + array]
        self.assertEqual(positions, sorted(positions))

    def test_jitter_percentage_scales_with_watermark_size(self):
        self.assertEqual(watermark._jitter_amount((170, 170), 8.0), 14)
        self.assertEqual(watermark._jitter_amount((340, 340), 8.0), 27)


if __name__ == "__main__":
    unittest.main()
