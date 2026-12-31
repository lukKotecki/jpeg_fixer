import tempfile
import unittest
from io import BytesIO
from pathlib import Path
import struct
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageOps

from repair import (Result, _advanced_neighbor_shift, _alignment_preserves_seams, _best_shift,
                    _boundaries, _correct, _filter_wrap_outliers,
                    _embedded_thumbnail, _thumbnail_align,
                    advanced_repair, align_ranges, align_segments, image_orientation,
                    manual_repair, repair, shift_segments)
from jpeg_dc import UnsupportedJPEG, _parse
from jpeg_header import rebuild_header


class RepairTests(unittest.TestCase):
    def test_band_detection_orientation_and_exif(self):
        pixels = np.full((96, 128, 3), 60, dtype=np.uint8)
        pixels[:, 64:] = 190
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "photo.jpg"
            for exif_orientation in range(1, 9):
                image = Image.fromarray(pixels)
                exif = image.getexif()
                exif[274] = exif_orientation
                image.save(path, quality=100, subsampling=0, exif=exif)
                display_axis = "vertical" if exif_orientation <= 4 else "horizontal"
                other_axis = "horizontal" if display_axis == "vertical" else "vertical"
                with patch("repair.correct_dc", return_value=(b"", [], 0)):
                    for mode in ("auto", display_axis, other_axis):
                        with self.subTest(exif=exif_orientation, mode=mode):
                            result = repair(path, band_orientation=mode)
                            expected_transposed = mode != other_axis
                            self.assertEqual(result.transposed, expected_transposed)
                            self.assertEqual(bool(result.boundaries), expected_transposed)
                            self.assertEqual(image_orientation(result) > 4,
                                             (display_axis if expected_transposed else other_axis) == "vertical")
                            self.assertEqual(result.original.size, result.aligned.size)
                            np.testing.assert_array_equal(
                                np.asarray(result.aligned),
                                np.asarray(manual_repair(result, result.shifts)))

    def test_auto_detects_horizontal_bands_and_rejects_invalid_mode(self):
        pixels = np.full((96, 128, 3), 60, dtype=np.uint8)
        pixels[48:] = 190
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "photo.jpg"
            Image.fromarray(pixels).save(path, quality=100, subsampling=0)
            with patch("repair.correct_dc", return_value=(b"", [], 0)):
                result = repair(path)
            self.assertFalse(result.transposed)
            self.assertIn(48, result.boundaries)
            with self.assertRaisesRegex(ValueError, "orientacja"):
                repair(path, band_orientation="diagonal")

    def test_sensitive_detection_finds_off_grid_displaced_band(self):
        rng = np.random.default_rng(42)
        row = rng.integers(30, 220, (1024, 3), dtype=np.uint8)
        pixels = np.tile(row, (96, 1, 1))
        pixels[53:] = np.roll(pixels[53:], 40, axis=1)

        self.assertNotIn(53, _boundaries(pixels))
        self.assertTrue(any(abs(boundary - 53) <= 1
                            for boundary in _boundaries(pixels, sensitive=True)))

    def test_advanced_alignment_rejects_large_regression_at_existing_seam(self):
        rng = np.random.default_rng(7)
        row = rng.integers(20, 240, (256, 3), dtype=np.uint8)
        before = Image.fromarray(np.tile(row, (64, 1, 1)))
        worsened = np.asarray(before).copy()
        worsened[32] = np.roll(worsened[32], 80, axis=0)

        self.assertTrue(_alignment_preserves_seams(before, before, 1, [32]))
        self.assertFalse(_alignment_preserves_seams(
            before, Image.fromarray(worsened), 1, [32]))

    def test_wrapped_margin_alignment_rejects_consistent_shift_outliers(self):
        ranges = [
            (0, 16, -48), (16, 32, -64), (32, 48, -80), (48, 64, -96),
            (64, 80, -112), (80, 96, -449), (96, 112, -452),
            (112, 128, -144), (128, 144, -145), (144, 160, -175),
            (160, 176, -452),
        ]

        filtered = _filter_wrap_outliers(ranges, 4608)

        self.assertEqual([item[2] for item in filtered],
                         [-48, -64, -80, -96, -112, -144, -145, -175])

    def test_vertical_band_displacement_is_corrected_and_can_be_edited(self):
        rng = np.random.default_rng(42)
        pixels = np.full((1024, 64, 3), 128, dtype=np.uint8)
        pixels[:, :, 0] = rng.integers(30, 200, (1024, 1), dtype=np.uint8)
        pixels[:, 32:] = np.roll(pixels[:, 32:], 40, axis=0)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "photo.jpg"
            path.write_bytes(b"fixture")
            for orientation in range(1, 9):
                exif = Image.Exif()
                exif[274] = orientation
                with self.subTest(exif=orientation), \
                        patch("repair._read_pixels", return_value=(pixels, exif.tobytes())), \
                        patch("repair.correct_dc", return_value=(b"", [], 0)):
                    result = repair(path)
                    self.assertTrue(result.transposed)
                    self.assertEqual(result.boundaries, [32])
                    self.assertEqual(result.shifts, [-40])
                    corrected = np.asarray(result.aligned)
                    displayed = np.asarray(result.original)
                    self.assertLess(np.abs(corrected.astype(int) - displayed.astype(int)).mean(), 50)
                    np.testing.assert_array_equal(corrected, np.asarray(manual_repair(result, [-40])))
                    aligned, _, shifts, changed, _ = align_ranges(
                        result.original, image_orientation(result), [0, 32, 64], [0, 0],
                        [(0, 64)], [32], "context", 0, whole_image=True)
                    self.assertEqual((shifts, changed), ([0, -40], 1))
                    np.testing.assert_array_equal(np.asarray(aligned), corrected)
                    edited = manual_repair(result, [0])
                    self.assertGreater(np.abs(np.asarray(edited, dtype=int) - corrected).mean(), 10)
                    self.assertEqual(advanced_repair(result).image.size, result.original.size)

    def test_whole_image_aligns_other_bands_to_manual_reference(self):
        rng = np.random.default_rng(42)
        row = rng.integers(30, 200, (1024, 1), dtype=np.uint8)
        pixels = np.tile(row, (160, 1, 3))
        pixels[64:96] = np.roll(pixels[64:96], 200, axis=1)
        image = Image.fromarray(pixels)
        aligned, _, shifts, changed, _ = align_ranges(
            image, 1, [0, 64, 96, 160], [0, 200, 0], [(0, 160)], [64, 96],
            "context", 0, whole_image=True, manual_references=((64, 96, 200),))
        self.assertEqual((shifts, changed), ([200, 200, 200], 2))
        np.testing.assert_array_equal(np.array(aligned), np.roll(np.tile(row, (160, 1, 3)), 200, axis=1))

    def test_whole_image_moves_merged_bands_together_without_losing_relative_shifts(self):
        rng = np.random.default_rng(42)
        pixels = rng.integers(0, 256, (96, 128, 3), dtype=np.uint8)
        image = Image.fromarray(pixels)
        with patch("repair._row_similarity", return_value=0), \
                patch("repair._context_shift", side_effect=[2, 0]) as shift:
            aligned, boundaries, shifts, changed, _ = align_ranges(
                image, 1, [0, 32, 64, 96], [0, 7, -3], [(0, 96)], [32, 64],
                "context", 0, whole_image=True, manual_references=((64, 96, -3),),
                merged_boundaries=(32,))
        self.assertEqual((boundaries, shifts, changed), ([0, 32, 64, 96], [2, 9, -3], 2))
        self.assertEqual(shift.call_args.args[1:3], (0, 64))
        expected = pixels.copy()
        expected[:64] = np.roll(expected[:64], 2, axis=1)
        np.testing.assert_array_equal(np.asarray(aligned), expected)

    def test_whole_image_repeats_until_cycle_and_keeps_best_state(self):
        images = [Image.new("RGB", (128, 64), (value, value, value)) for value in range(3)]
        boundaries = [0, 32, 64]

        def alignment_pass(image, orientation, points, shifts, ranges, required, method, direction, **kwargs):
            value = image.getpixel((0, 0))[0]
            next_value = 1 if value in (0, 2) else 2
            return images[next_value], points, [0, next_value], 1, 0

        with patch("repair._align_ranges_pass", side_effect=alignment_pass), \
                patch("repair._whole_image_quality", side_effect=lambda image, *_: image.getpixel((0, 0))[0]):
            aligned, points, shifts, changed, _ = align_ranges(
                images[0], 1, boundaries, [0, 0], [(0, 64)], [32], "context", 0, whole_image=True)
            self.assertIs(aligned, images[2])
            self.assertEqual((points, shifts, changed), (boundaries, [0, 2], 2))
            again, _, _, changed, _ = align_ranges(
                aligned, 1, points, shifts, [(0, 64)], [32], "context", 0, whole_image=True)
            self.assertIs(again, aligned)
            self.assertEqual(changed, 0)

    def test_whole_image_cycle_scores_boundaries_discovered_during_alignment(self):
        rng = np.random.default_rng(128)
        row = rng.integers(30, 200, (512, 1), dtype=np.uint8)
        clean = np.tile(row, (64, 1, 3))
        bad = clean.copy()
        bad[:16] = np.roll(bad[:16], 80, axis=1)
        good = clean.copy()
        noise = rng.integers(-45, 46, (512, 1))
        good[32:] = np.clip(good[32:].astype(int) + noise, 0, 255)
        images = [Image.fromarray(clean), Image.fromarray(bad), Image.fromarray(good)]
        split = [0, 16, 32, 64]

        def alignment_pass(image, orientation, points, shifts, ranges, required, method, direction, **kwargs):
            if image is images[0] or image is images[2]:
                return images[1], split, [80, 0, 0], 1, 0
            return images[2], split, [0, 0, 0], 1, 0

        with patch("repair._align_ranges_pass", side_effect=alignment_pass):
            aligned, points, shifts, _, _ = align_ranges(
                images[0], 1, [0, 32, 64], [0, 0], [(0, 64)], [32],
                "context", 0, whole_image=True)
        self.assertIs(aligned, images[2])
        self.assertEqual((points, shifts), (split, [0, 0, 0]))

        calls = 0

        def nonconverging_pass(image, orientation, points, shifts, ranges, required, method, direction, **kwargs):
            nonlocal calls
            calls += 1
            return images[1 if calls % 2 else 2], split, [calls, 0, 0], 1, 0

        with patch("repair._align_ranges_pass", side_effect=nonconverging_pass):
            aligned, points, _, _, _ = align_ranges(
                Image.new("RGB", (512, 64)), 1, [0, 32, 64], [0, 0], [(0, 64)],
                [32], "context", 0, whole_image=True)
        self.assertEqual(calls, 8)
        self.assertIs(aligned, images[2])
        self.assertEqual(points, split)

    def test_selected_alignment_respects_ten_percent_from_manual_position(self):
        rng = np.random.default_rng(42)
        row = rng.integers(30, 200, (1024, 1), dtype=np.uint8)
        for displacement, changed in ((102, 1), (103, 0)):
            with self.subTest(displacement=displacement):
                pixels = np.roll(np.tile(row, (96, 1, 3)), displacement, axis=1)
                pixels[32:64] = np.tile(row, (32, 1, 3))
                image = Image.fromarray(pixels)
                aligned, _, shifts, count, _ = align_ranges(
                    image, 1, [0, 32, 64, 96], [0, 0, 0], [(32, 64)], [32, 64],
                    "context", 0, manual_references=((32, 64, 0),))
                self.assertEqual(count, changed)
                self.assertEqual(shifts[1], displacement if changed else 0)
                if changed:
                    np.testing.assert_array_equal(np.array(aligned), np.roll(
                        np.tile(row, (96, 1, 3)), displacement, axis=1))
                else:
                    self.assertIs(aligned, image)

    def test_manual_limit_counts_previous_automatic_adjustments(self):
        rng = np.random.default_rng(42)
        row = rng.integers(30, 200, (1024, 1), dtype=np.uint8)
        pixels = np.roll(np.tile(row, (96, 1, 3)), -20, axis=1)
        pixels[32:64] = np.roll(pixels[32:64], 30, axis=1)
        image = Image.fromarray(pixels)
        aligned, _, shifts, changed, _ = align_ranges(
            image, 1, [0, 32, 64, 96], [0, 10, 0], [(32, 64)], [32, 64],
            "context", 0, manual_references=((32, 64, 100),))
        self.assertIs(aligned, image)
        self.assertEqual((shifts, changed), ([0, 10, 0], 0))

    def test_disconnected_manual_band_becomes_reference_for_later_bands(self):
        rng = np.random.default_rng(42)
        row_a = rng.integers(30, 200, (1024, 1), dtype=np.uint8)
        unrelated = rng.integers(30, 200, (1024, 1), dtype=np.uint8)
        row_b = rng.integers(30, 200, (1024, 1), dtype=np.uint8)
        pixels = np.concatenate((np.tile(row_a, (32, 1, 3)), np.tile(unrelated, (32, 1, 3)),
                                 np.roll(np.tile(row_b, (32, 1, 3)), 200, axis=1),
                                 np.tile(row_b, (32, 1, 3))))
        image = Image.fromarray(pixels)
        aligned, _, shifts, changed, _ = align_ranges(
            image, 1, [0, 32, 64, 96, 128], [0, 0, 200, 0], [(0, 128)], [32, 64, 96],
            "context", 0, whole_image=True, manual_references=((0, 32, 0), (64, 96, 200)))
        self.assertEqual((shifts, changed), ([0, 0, 200, 200], 1))
        np.testing.assert_array_equal(np.array(aligned)[96:], pixels[64:96])

    def test_context_align_uses_both_neighbors_for_large_shifts_in_all_orientations(self):
        rng = np.random.default_rng(42)
        row = rng.integers(30, 200, (2048, 1), dtype=np.uint8)
        expected = np.tile(row, (96, 1, 3))
        for orientation in range(1, 9):
            for displacement in (-700, 700):
                with self.subTest(orientation=orientation, displacement=displacement):
                    pixels = expected.copy()
                    pixels[32:64] = np.roll(pixels[32:64], displacement, axis=1)
                    image = Image.fromarray(pixels)
                    exif = image.getexif()
                    exif[274] = orientation
                    image.info["exif"] = exif.tobytes()
                    image = ImageOps.exif_transpose(image)
                    aligned, _, shifts, changed, skipped = align_ranges(
                        image, orientation, [0, 32, 64, 96], [0, 0, 0],
                        [(32, 64)], [32, 64], "context", 0)
                    self.assertEqual((shifts, changed, skipped), ([0, -displacement, 0], 1, 0))
                    target = Image.fromarray(expected)
                    target.info["exif"] = exif.tobytes()
                    np.testing.assert_array_equal(np.array(aligned), np.array(ImageOps.exif_transpose(target)))

    def test_context_align_uses_lower_neighbor_when_upper_is_unrelated(self):
        rng = np.random.default_rng(3)
        row = rng.integers(30, 200, (1024, 1), dtype=np.uint8)
        other = rng.integers(30, 200, (1024, 1), dtype=np.uint8)
        pixels = np.tile(row, (96, 1, 3))
        pixels[:32] = np.tile(other, (32, 1, 3))
        pixels[32:64] = np.roll(pixels[32:64], 40, axis=1)
        image = Image.fromarray(pixels)
        aligned, _, shifts, changed, _ = align_ranges(
            image, 1, [0, 32, 64, 96], [0, 0, 0], [(32, 64)], [32, 64], "context", 0)
        self.assertEqual((shifts, changed), ([0, -40, 0], 1))
        np.testing.assert_array_equal(np.array(aligned)[32:], np.tile(row, (64, 1, 3)))
        np.testing.assert_array_equal(np.array(aligned)[:32], pixels[:32])

    def test_context_align_does_not_break_an_already_matching_neighbor(self):
        rng = np.random.default_rng(4)
        row = rng.integers(30, 200, (1024, 1), dtype=np.uint8)
        pixels = np.tile(row, (96, 1, 3))
        pixels[32:] = np.roll(pixels[32:], 40, axis=1)
        image = Image.fromarray(pixels)
        aligned, _, shifts, changed, skipped = align_ranges(
            image, 1, [0, 32, 64, 96], [0, 0, 0], [(32, 64)], [32, 64], "context", 0)
        self.assertIs(aligned, image)
        self.assertEqual((shifts, changed, skipped), ([0, 0, 0], 0, 1))

    def test_context_align_whole_image_uses_largest_band_as_anchor(self):
        rng = np.random.default_rng(5)
        row = rng.integers(30, 200, (1024, 1), dtype=np.uint8)
        expected = np.tile(row, (128, 1, 3))
        pixels = expected.copy()
        pixels[:16] = np.roll(pixels[:16], 40, axis=1)
        pixels[80:] = np.roll(pixels[80:], -24, axis=1)
        image = Image.fromarray(pixels)
        aligned, _, shifts, changed, skipped = align_ranges(
            image, 1, [0, 16, 80, 128], [0, 0, 0], [(0, 128)], [16, 80],
            "context", 0, whole_image=True)
        self.assertEqual((shifts, changed, skipped), ([-40, 0, 24], 2, 1))
        np.testing.assert_array_equal(np.array(aligned), expected)

    def test_whole_image_aligns_wrapped_margins_and_detects_internal_change(self):
        height, width = 256, 512
        row = np.linspace(15, 235, width, dtype=np.uint8)
        expected = np.broadcast_to(row[None, :, None], (height, width, 3)).copy()
        for orientation in (1, 6):
            for direction in (-1, 1):
                with self.subTest(orientation=orientation, direction=direction):
                    pixels = expected.copy()
                    pixels[64:128] = np.roll(pixels[64:128], direction * 16, axis=1)
                    pixels[128:] = np.roll(pixels[128:], direction * 32, axis=1)
                    image = Image.fromarray(pixels)
                    exif = image.getexif()
                    exif[274] = orientation
                    image.info["exif"] = exif.tobytes()
                    image = ImageOps.exif_transpose(image)
                    aligned, boundaries, shifts, changed, _ = align_ranges(
                        image, orientation, [0, 64, 192, 256], [0, 0, 0],
                        [(0, 256)], [64, 192], "context", 0, whole_image=True)
                    self.assertEqual(boundaries, [0, 64, 128, 192, 256])
                    self.assertEqual(shifts, [0, -direction * 16, -direction * 32, -direction * 32])
                    self.assertEqual(changed, 3)
                    target = Image.fromarray(expected)
                    target.info["exif"] = exif.tobytes()
                    np.testing.assert_array_equal(np.asarray(aligned), np.asarray(ImageOps.exif_transpose(target)))
                    again, _, _, changed, _ = align_ranges(
                        aligned, orientation, boundaries, shifts, [(0, height)], [64, 192],
                        "context", 0, whole_image=True)
                    self.assertEqual(changed, 0)
                    np.testing.assert_array_equal(np.asarray(again), np.asarray(aligned))

    def test_wrapped_margin_alignment_respects_manual_limit(self):
        row = np.linspace(15, 235, 512, dtype=np.uint8)
        pixels = np.broadcast_to(row[None, :, None], (256, 512, 3)).copy()
        pixels[64:128] = np.roll(pixels[64:128], 16, axis=1)
        pixels[128:] = np.roll(pixels[128:], 32, axis=1)
        aligned, _, shifts, changed, _ = align_ranges(
            Image.fromarray(pixels), 1, [0, 64, 192, 256], [0, -45, 0],
            [(0, 256)], [64, 192], "context", 0, whole_image=True,
            manual_references=((64, 128, 0),))
        self.assertEqual((shifts, changed), ([0, -45, -77, -32], 2))
        np.testing.assert_array_equal(np.asarray(aligned)[64:128], pixels[64:128])

    def test_whole_image_does_not_treat_one_ordinary_edge_as_wrapped_margins(self):
        pixels = np.full((128, 512, 3), 80, dtype=np.uint8)
        pixels[:, 32:256] = 180
        image = Image.fromarray(pixels)
        aligned, _, shifts, changed, _ = align_ranges(
            image, 1, [0, 64, 128], [0, 0], [(0, 128)], [64],
            "context", 0, whole_image=True)
        self.assertIs(aligned, image)
        self.assertEqual((shifts, changed), ([0, 0], 0))

    def test_context_align_whole_image_follows_anchor_through_conflicting_neighbors(self):
        rng = np.random.default_rng(42)
        row = rng.integers(30, 200, (1024, 1), dtype=np.uint8)
        expected = np.tile(row, (96, 1, 3))
        pixels = expected.copy()
        pixels[32:64] = np.roll(pixels[32:64], 40, axis=1)
        pixels[64:] = np.roll(pixels[64:], -24, axis=1)
        image = Image.fromarray(pixels)
        aligned, _, shifts, changed, skipped = align_ranges(
            image, 1, [0, 32, 64, 96], [0, 0, 0], [(0, 96)], [32, 64],
            "context", 0, whole_image=True)
        self.assertEqual((shifts, changed, skipped), ([0, -40, 24], 2, 1))
        np.testing.assert_array_equal(np.array(aligned), expected)

    def test_context_align_whole_image_stops_after_an_uncertain_connection(self):
        rng = np.random.default_rng(12)
        row = rng.integers(30, 200, (1024, 1), dtype=np.uint8)
        other = rng.integers(30, 200, (1024, 1), dtype=np.uint8)
        pixels = np.tile(row, (128, 1, 3))
        pixels[64:96] = np.tile(other, (32, 1, 3))
        pixels[96:] = np.roll(pixels[64:96], 40, axis=1)
        image = Image.fromarray(pixels)
        aligned, _, shifts, changed, _ = align_ranges(
            image, 1, [0, 64, 96, 128], [0, 0, 0], [(0, 128)], [64, 96],
            "context", 0, whole_image=True)
        self.assertIs(aligned, image)
        self.assertEqual((shifts, changed), ([0, 0, 0], 0))

    def test_context_align_skips_conflicts_and_uniform_content(self):
        rng = np.random.default_rng(42)
        row = rng.integers(30, 200, (1024, 1), dtype=np.uint8)
        pixels = np.tile(row, (96, 1, 3))
        pixels[32:64] = np.roll(pixels[32:64], 40, axis=1)
        pixels[64:] = np.roll(pixels[64:], -24, axis=1)
        for data in (pixels, np.full_like(pixels, 128)):
            with self.subTest(uniform=np.all(data == 128)):
                image = Image.fromarray(data)
                aligned, _, shifts, changed, skipped = align_ranges(
                    image, 1, [0, 32, 64, 96], [0, 0, 0],
                    [(32, 64)], [32, 64], "context", 0)
                self.assertIs(aligned, image)
                self.assertEqual((shifts, changed, skipped), ([0, 0, 0], 0, 1))

    def test_context_align_selected_edge_bands_and_shift_limit(self):
        rng = np.random.default_rng(42)
        row = rng.integers(30, 200, (1024, 1), dtype=np.uint8)
        expected = np.tile(row, (96, 1, 3))
        for start, end in ((0, 32), (64, 96)):
            with self.subTest(start=start):
                pixels = expected.copy()
                pixels[start:end] = np.roll(pixels[start:end], 40, axis=1)
                image = Image.fromarray(pixels)
                aligned, _, shifts, changed, _ = align_ranges(
                    image, 1, [0, 32, 64, 96], [0, 0, 0], [(start, end)], [32, 64],
                    "context", 0)
                self.assertEqual(changed, 1)
                self.assertEqual(shifts[start // 32], -40)
                np.testing.assert_array_equal(np.array(aligned), expected)
        image = Image.fromarray(pixels)
        aligned, _, shifts, changed, skipped = align_ranges(
            image, 1, [0, 32, 64, 96], [0, 0, -1000], [(64, 96)], [32, 64], "context", 0)
        self.assertIs(aligned, image)
        self.assertEqual((shifts, changed, skipped), ([0, 0, -1000], 0, 1))

    def test_advanced_repair_reduces_error_in_compressed_large_shift_and_color_damage(self):
        rng = np.random.default_rng(42)
        row = rng.integers(40, 180, (2048, 3), dtype=np.uint8)
        original = np.tile(row, (96, 1, 1))
        damaged = original.copy()
        damaged[32:64] = np.clip(
            np.roll(original[32:64], 700, axis=1).astype(np.int16) + [15, -9, 12], 0, 255)
        damaged[64:] = np.clip(
            np.roll(original[64:], -601, axis=1).astype(np.int16) + [-12, 8, 16], 0, 255)

        def jpeg_pixels(pixels):
            stream = BytesIO()
            Image.fromarray(pixels).save(stream, format="JPEG", quality=90, subsampling=0)
            stream.seek(0)
            with Image.open(stream) as image:
                return np.array(image.convert("RGB"))

        expected = jpeg_pixels(original)
        pixels = jpeg_pixels(damaged)
        image = Image.fromarray(pixels)
        result = Result(image, image, image, [32, 64], [0, 0], False, pixels, b"")
        previous, _, _, _, _ = align_segments(
            image, 1, [0, 32, 64, 96], [0, 0, 0], 0, 96, [32, 64], "neighbor", 0)
        advanced = advanced_repair(result)

        def error(actual):
            return float(np.abs(np.asarray(actual, dtype=np.int16) - expected.astype(np.int16)).mean())

        self.assertEqual((advanced.aligned_bands, advanced.color_bands), (2, 2))
        self.assertLess(error(advanced.image), error(previous) * 0.1)
        np.testing.assert_array_equal(np.array(result.aligned), pixels)

    def test_advanced_alignment_skips_flat_and_repetitive_ambiguous_edges(self):
        flat = np.full(2048, 100.0)
        self.assertEqual(_advanced_neighbor_shift(flat, flat), 0)
        periodic = np.tile([40.0, 100.0, 170.0, 90.0, 60.0, 140.0, 190.0, 80.0], 256)
        self.assertEqual(_advanced_neighbor_shift(periodic, np.roll(periodic, 35)), 0)

    def test_advanced_alignment_preserves_linked_neighboring_bands(self):
        rng = np.random.default_rng(5)
        row = rng.integers(30, 220, (2048, 1)).astype(float)
        noise = rng.integers(30, 220, (2048, 1)).astype(float)
        first = np.repeat(row, 3, axis=1).astype(np.uint8)
        last = np.repeat(0.27 * row + 0.73 * noise, 3, axis=1).astype(np.uint8)
        expected = np.empty((96, 2048, 3), dtype=np.uint8)
        expected[:64] = first
        expected[64:] = last
        pixels = expected.copy()
        pixels[32:] = np.roll(pixels[32:], 40, axis=1)
        self.assertEqual(_advanced_neighbor_shift(first[:, 0], pixels[64, :, 0]), 0)
        image = Image.fromarray(pixels)
        result = Result(image, image, image, [32, 64], [0, 0], False, pixels, b"")
        advanced = advanced_repair(result)
        self.assertEqual(advanced.aligned_bands, 1)
        np.testing.assert_array_equal(np.array(advanced.image), np.roll(expected, 40, axis=1))

    def test_thumbnail_alignment_finds_short_bands_and_rejects_unrelated_reference(self):
        rng = np.random.default_rng(42)
        original = Image.fromarray(rng.integers(10, 245, (48, 128, 3), dtype=np.uint8))
        original = original.resize((1024, 384), Image.Resampling.BICUBIC)
        thumbnail = original.resize((128, 48), Image.Resampling.LANCZOS)
        expected = np.array(original)
        pixels = expected.copy()
        pixels[64:128] = np.roll(pixels[64:128], 40, axis=1)
        pixels[128:192] = np.roll(pixels[128:192], 80, axis=1)
        pixels[256:] = np.roll(pixels[256:], -120, axis=1)
        image = Image.fromarray(pixels)

        aligned, count = _thumbnail_align(image, 1, False, thumbnail, [])
        self.assertEqual(count, 3)
        np.testing.assert_array_equal(np.array(aligned), expected)
        repeated, count = _thumbnail_align(aligned, 1, False, thumbnail, [])
        self.assertEqual(count, 0)
        np.testing.assert_array_equal(np.array(repeated), expected)

        unrelated = Image.fromarray(rng.integers(10, 245, (48, 128, 3), dtype=np.uint8))
        unchanged, count = _thumbnail_align(image, 1, False, unrelated, [])
        self.assertEqual(count, 0)
        np.testing.assert_array_equal(np.array(unchanged), pixels)

        rotated = image.transpose(Image.Transpose.ROTATE_270)
        aligned, count = _thumbnail_align(rotated, 6, False, thumbnail, [])
        self.assertEqual(count, 3)
        np.testing.assert_array_equal(np.array(aligned),
                                      np.array(original.transpose(Image.Transpose.ROTATE_270)))

        vertical_thumbnail = thumbnail.transpose(Image.Transpose.TRANSPOSE)
        vertical_image = image.transpose(Image.Transpose.TRANSPOSE)
        aligned, count = _thumbnail_align(vertical_image, 5, True, vertical_thumbnail, [])
        self.assertEqual(count, 3)
        np.testing.assert_array_equal(np.array(aligned),
                                      np.array(original.transpose(Image.Transpose.TRANSPOSE)))

    def test_repair_preserves_embedded_thumbnail_for_experimental_reconstruction(self):
        stream = BytesIO()
        Image.new("RGB", (64, 48), (30, 80, 120)).save(stream, format="JPEG")
        thumbnail = stream.getvalue()
        tiff = (b"II" + struct.pack("<HI", 42, 8)
                + struct.pack("<HI", 0, 14)
                + struct.pack("<H", 2)
                + struct.pack("<HHII", 513, 4, 1, 44)
                + struct.pack("<HHII", 514, 4, 1, len(thumbnail))
                + struct.pack("<I", 0) + thumbnail)
        exif = b"Exif\0\0" + tiff
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "photo.jpg"
            Image.new("RGB", (128, 96), (30, 80, 120)).save(path, exif=exif)
            with patch("repair.correct_dc", return_value=(b"", [], 0)):
                result = repair(path)
        extracted = _embedded_thumbnail(result.thumbnail_exif)
        self.assertIsNotNone(extracted)
        self.assertEqual(extracted.size, (64, 48))
        self.assertIsNone(_embedded_thumbnail(b""))
        with self.assertLogs("repair", level="WARNING"):
            self.assertIsNone(_embedded_thumbnail(b"Exif\0\0II"))

    def test_advanced_repair_reduces_shift_and_color_error_in_both_orientations(self):
        rng = np.random.default_rng(42)
        row = rng.integers(40, 180, (1024, 3), dtype=np.uint8)
        expected = np.tile(row, (64, 1, 1))
        damaged = expected.copy()
        damaged[32:] = np.roll(damaged[32:], 40, axis=1)
        damaged[32:] = (damaged[32:].astype(np.int16) + [12, -7, 14]).astype(np.uint8)
        for orientation in (1, 6):
            with self.subTest(orientation=orientation):
                image = Image.fromarray(damaged)
                exif = image.getexif()
                exif[274] = orientation
                image.info["exif"] = exif.tobytes()
                image = ImageOps.exif_transpose(image)
                result = Result(image, image, image, [32], [0], False, damaged, exif.tobytes())
                advanced = advanced_repair(result)
                target = Image.fromarray(expected)
                target.info["exif"] = exif.tobytes()
                target = ImageOps.exif_transpose(target)
                self.assertEqual((advanced.aligned_bands, advanced.color_bands,
                                  advanced.reconstructed_rows), (1, 1, 0))
                np.testing.assert_array_equal(np.array(advanced.image), np.array(target))
                np.testing.assert_array_equal(np.array(result.aligned), np.array(image))

    def test_advanced_repair_interpolates_only_confident_interior_blank_rows(self):
        rng = np.random.default_rng(7)
        row = rng.integers(40, 210, (128, 3), dtype=np.uint8)
        expected = np.tile(row, (64, 1, 1))
        pixels = expected.copy()
        pixels[24:32] = 255
        image = Image.fromarray(pixels)
        result = Result(image, image, image, [], [], True, pixels, b"")
        advanced = advanced_repair(result)
        self.assertEqual(advanced.reconstructed_rows, 8)
        np.testing.assert_array_equal(np.array(advanced.image), expected)
        np.testing.assert_array_equal(np.array(result.aligned), pixels)

        corrected = pixels.copy()
        corrected[24:32] = (90, 140, 110)
        corrected_image = Image.fromarray(corrected)
        result = Result(corrected_image, corrected_image, corrected_image, [], [], True, pixels, b"")
        advanced = advanced_repair(result)
        self.assertEqual(advanced.reconstructed_rows, 8)
        np.testing.assert_array_equal(np.array(advanced.image), expected)

        rotated = Image.fromarray(pixels)
        exif = rotated.getexif()
        exif[274] = 6
        rotated.info["exif"] = exif.tobytes()
        rotated = ImageOps.exif_transpose(rotated)
        result = Result(rotated, rotated, rotated, [], [], True, pixels, exif.tobytes())
        advanced = advanced_repair(result)
        expected_rotated = Image.fromarray(expected)
        expected_rotated.info["exif"] = exif.tobytes()
        self.assertEqual(advanced.reconstructed_rows, 8)
        np.testing.assert_array_equal(np.array(advanced.image), np.array(ImageOps.exif_transpose(expected_rotated)))

        uncertain = pixels.copy()
        uncertain[32:] = np.roll(uncertain[32:], 20, axis=1)
        uncertain_image = Image.fromarray(uncertain)
        result = Result(uncertain_image, uncertain_image, uncertain_image, [], [], True, uncertain, b"")
        advanced = advanced_repair(result)
        self.assertEqual(advanced.reconstructed_rows, 0)
        np.testing.assert_array_equal(np.array(advanced.image), uncertain)

        solid = np.full((64, 128, 3), 255, dtype=np.uint8)
        solid_image = Image.fromarray(solid)
        result = Result(solid_image, solid_image, solid_image, [], [], False, solid, b"")
        self.assertEqual(advanced_repair(result).reconstructed_rows, 0)

    def test_corrects_an_additive_band_without_changing_original(self):
        pixels = np.full((64, 128, 3), (140, 128, 128), dtype=np.uint8)
        pixels[32:] = (95, 140, 118)
        before = pixels.copy()
        boundaries = _boundaries(pixels)
        self.assertEqual(boundaries, [32])
        corrected, _ = _correct(pixels, boundaries, False)
        np.testing.assert_array_equal(corrected, np.full_like(pixels, (140, 128, 128)))
        np.testing.assert_array_equal(pixels, before)

    def test_no_changes_when_no_boundaries_are_found(self):
        pixels = np.full((64, 128, 3), (110, 128, 128), dtype=np.uint8)
        self.assertEqual(_boundaries(pixels), [])
        corrected, shifts = _correct(pixels, [], True)
        np.testing.assert_array_equal(corrected, pixels)
        self.assertEqual(shifts, [])

    def test_detects_short_displaced_bands_without_color_change(self):
        rng = np.random.default_rng(42)
        row = np.full((1024, 3), 128, dtype=np.uint8)
        row[:, 0] = rng.integers(30, 200, 1024)
        pixels = np.tile(row, (64, 1, 1))
        pixels[16:24] = np.roll(pixels[16:24], 40, axis=1)
        pixels[40:48] = np.roll(pixels[40:48], -23, axis=1)
        self.assertEqual(_boundaries(pixels), [16, 24, 40, 48])
        intact = np.tile(row, (64, 1, 1))
        self.assertEqual(_boundaries(intact), [])
        unrelated = rng.integers(30, 200, (64, 1024, 3), dtype=np.uint8)
        self.assertEqual(_boundaries(unrelated), [])

    def test_detects_single_pixel_displacement_when_correlation_is_clear(self):
        rng = np.random.default_rng(7)
        row = np.full((1024, 3), 128, dtype=np.uint8)
        row[:, 0] = rng.integers(30, 200, 1024)
        pixels = np.tile(row, (48, 1, 1))
        pixels[16:24] = np.roll(pixels[16:24], 1, axis=1)
        self.assertEqual(_boundaries(pixels), [16, 24])

    def test_shift_estimation_corrects_displaced_edges(self):
        rng = np.random.default_rng(42)
        above = np.full((1024, 3), 128, dtype=np.float32)
        above[:, 0] = rng.integers(30, 200, 1024)
        below = np.roll(above, 40, axis=0)
        self.assertEqual(_best_shift(above, below), -40)

    def test_manual_shifts_are_applied_independently_to_each_band(self):
        rng = np.random.default_rng(42)
        row = np.full((128, 3), 128, dtype=np.uint8)
        row[:, 0] = rng.integers(30, 200, 128)
        pixels = np.tile(row, (48, 1, 1))
        pixels[16:32] = np.roll(pixels[16:32], 12, axis=1)
        pixels[32:] = np.roll(pixels[32:], -8, axis=1)
        corrected, shifts = _correct(pixels, [16, 32], False, [-12, 8])
        np.testing.assert_array_equal(corrected, np.tile(row, (48, 1, 1)))
        self.assertEqual(shifts, [-12, 8])

    def test_manual_repair_validates_shifts_and_preserves_orientation(self):
        pixels = np.full((32, 48, 3), (110, 128, 128), dtype=np.uint8)
        image = Image.new("RGB", (48, 32))
        exif = image.getexif()
        exif[274] = 6
        result = Result(image, image, image, [16], [0], False, pixels, exif.tobytes())
        self.assertEqual(manual_repair(result, [5]).size, (32, 48))
        with self.assertRaises(ValueError):
            manual_repair(result, [])
        with self.assertRaises(ValueError):
            manual_repair(result, [48])

    def test_pixel_selection_only_shifts_selected_rows(self):
        rng = np.random.default_rng(42)
        pixels = np.full((48, 64, 3), 128, dtype=np.uint8)
        pixels[:, :, 0] = rng.integers(30, 200, (48, 64))
        image = Image.fromarray(pixels, "YCbCr").convert("RGB")
        result = Result(image, image, image, [24], [7], False, pixels, b"")
        before = np.array(manual_repair(result, [7]))
        boundaries, shifts = shift_segments([0, 24, 48], [0, 7], 23, 25, 5, [24])
        self.assertEqual(boundaries, [0, 23, 24, 25, 48])
        self.assertEqual(shifts, [0, 5, 12, 7])
        actual = np.array(manual_repair(result, shifts, boundaries))
        expected = before.copy()
        expected[23:25] = np.roll(expected[23:25], 5, axis=1)
        np.testing.assert_array_equal(actual, expected)
        boundaries, shifts = shift_segments(boundaries, shifts, 24, 26, -3, [24])
        actual = np.array(manual_repair(result, shifts, boundaries))
        expected[24:26] = np.roll(expected[24:26], -3, axis=1)
        np.testing.assert_array_equal(actual, expected)

    def test_pixel_selection_can_include_first_and_last_rows(self):
        boundaries, shifts = shift_segments([0, 8, 16], [0, 2], 0, 16, -1, [8])
        self.assertEqual(boundaries, [0, 8, 16])
        self.assertEqual(shifts, [-1, 1])
        boundaries, shifts = shift_segments(boundaries, shifts, 0, 1, 3, [8])
        self.assertEqual(boundaries, [0, 1, 8, 16])
        self.assertEqual(shifts, [2, -1, 1])

    def test_pixel_selection_works_without_detected_bands(self):
        rng = np.random.default_rng(42)
        pixels = np.full((16, 32, 3), 128, dtype=np.uint8)
        pixels[:, :, 0] = rng.integers(30, 200, (16, 32))
        image = Image.fromarray(pixels, "YCbCr").convert("RGB")
        result = Result(image, image, image, [], [], False, pixels, b"")
        boundaries, shifts = shift_segments([0, 16], [0], 15, 16, 3, [])
        output = np.array(manual_repair(result, shifts, boundaries))
        expected = np.array(image)
        expected[15] = np.roll(expected[15], 3, axis=0)
        np.testing.assert_array_equal(output, expected)

    def test_auto_align_neighbor_respects_direction_and_band_boundaries(self):
        rng = np.random.default_rng(42)
        row = rng.integers(30, 200, (1024, 1), dtype=np.uint8)
        pixels = np.tile(row, (48, 1, 3))
        pixels[16:32] = np.roll(pixels[16:32], 40, axis=1)
        pixels[32:] = np.roll(pixels[32:], -24, axis=1)
        image = Image.fromarray(pixels)
        aligned, boundaries, shifts, changed, skipped = align_segments(
            image, 1, [0, 16, 32, 48], [0, 0, 0], 16, 48, [16, 32], "neighbor", -1)
        self.assertEqual((changed, skipped), (1, 1))
        self.assertEqual(shifts, [0, -40, 0])
        expected = pixels.copy()
        expected[16:32] = np.roll(expected[16:32], -40, axis=1)
        np.testing.assert_array_equal(np.array(aligned), expected)
        aligned, boundaries, shifts, changed, skipped = align_segments(
            aligned, 1, boundaries, shifts, 16, 48, [16, 32], "neighbor", 1)
        self.assertEqual((changed, skipped), (1, 1))
        self.assertEqual(shifts, [0, -40, 24])
        expected[32:] = np.roll(expected[32:], 24, axis=1)
        np.testing.assert_array_equal(np.array(aligned), expected)
        np.testing.assert_array_equal(np.array(image), pixels)

    def test_auto_align_neighbor_refines_to_single_pixel(self):
        rng = np.random.default_rng(42)
        row = rng.integers(30, 200, (1024, 1), dtype=np.uint8)
        for displacement in (1, 3, 7, 43, -43):
            with self.subTest(displacement=displacement):
                pixels = np.tile(row, (32, 1, 3))
                pixels[16:] = np.roll(pixels[16:], displacement, axis=1)
                direction = -1 if displacement > 0 else 1
                aligned, _, shifts, changed, skipped = align_segments(
                    Image.fromarray(pixels), 1, [0, 16, 32], [0, 0],
                    16, 32, [16], "neighbor", direction)
                self.assertEqual((changed, skipped), (1, 0))
                self.assertEqual(shifts, [0, -displacement])
                expected = pixels.copy()
                expected[16:] = np.roll(expected[16:], -displacement, axis=1)
                np.testing.assert_array_equal(np.array(aligned), expected)

    def test_auto_align_neighbor_can_choose_both_directions_in_one_pass(self):
        rng = np.random.default_rng(42)
        row = rng.integers(30, 200, (1024, 1), dtype=np.uint8)
        pixels = np.tile(row, (48, 1, 3))
        pixels[16:32] = np.roll(pixels[16:32], 40, axis=1)
        pixels[32:] = np.roll(pixels[32:], -24, axis=1)
        for orientation in (1, 6):
            with self.subTest(orientation=orientation):
                image = Image.fromarray(pixels)
                exif = image.getexif()
                exif[274] = orientation
                image.info["exif"] = exif.tobytes()
                image = ImageOps.exif_transpose(image)
                aligned, _, shifts, changed, skipped = align_segments(
                    image, orientation, [0, 16, 32, 48], [0, 0, 0],
                    0, 48, [16, 32], "neighbor", 0)
                self.assertEqual((shifts, changed, skipped), ([0, -40, 24], 2, 1))
                expected = np.tile(row, (48, 1, 3))
                expected_image = Image.fromarray(expected)
                expected_image.info["exif"] = exif.tobytes()
                np.testing.assert_array_equal(np.array(aligned),
                                              np.array(ImageOps.exif_transpose(expected_image)))

    def test_auto_align_neighbor_chooses_small_shifts_in_either_direction(self):
        rng = np.random.default_rng(42)
        row = rng.integers(30, 200, (1024, 1), dtype=np.uint8)
        for displacement in (-7, -1, 1, 7):
            with self.subTest(displacement=displacement):
                pixels = np.tile(row, (32, 1, 3))
                pixels[16:] = np.roll(pixels[16:], displacement, axis=1)
                aligned, _, shifts, changed, skipped = align_segments(
                    Image.fromarray(pixels), 1, [0, 16, 32], [0, 0],
                    0, 32, [16], "neighbor", 0)
                self.assertEqual((shifts, changed, skipped), ([0, -displacement], 1, 1))
                np.testing.assert_array_equal(np.array(aligned), np.tile(row, (32, 1, 3)))

    def test_auto_align_blank_edges_preserves_selection_and_exif_orientation(self):
        rng = np.random.default_rng(4)
        base = rng.integers(50, 220, (32, 128, 3), dtype=np.uint8)
        for orientation in range(1, 9):
            for direction in (-1, 1):
                with self.subTest(orientation=orientation, direction=direction):
                    pixels = base.copy()
                    if direction < 0:
                        pixels[8:24, :7] = 0
                    else:
                        pixels[8:24, -7:] = 0
                    image = Image.fromarray(pixels)
                    exif = image.getexif()
                    exif[274] = orientation
                    image.info["exif"] = exif.tobytes()
                    image = ImageOps.exif_transpose(image)
                    aligned, boundaries, shifts, changed, skipped = align_segments(
                        image, orientation, [0, 8, 24, 32], [0, 0, 0],
                        10, 22, [8, 24], "edge", direction)
                    self.assertEqual((changed, skipped), (1, 0))
                    self.assertEqual(boundaries, [0, 8, 10, 22, 24, 32])
                    self.assertEqual(shifts, [0, 0, 7 * direction, 0, 0])
                    expected = pixels.copy()
                    expected[10:22] = np.roll(expected[10:22], 7 * direction, axis=1)
                    expected_image = Image.fromarray(expected)
                    expected_image.info["exif"] = exif.tobytes()
                    np.testing.assert_array_equal(np.array(aligned), np.array(ImageOps.exif_transpose(expected_image)))

    def test_auto_align_skips_uncertain_margins_and_out_of_bounds_shifts(self):
        image = Image.new("RGB", (64, 16), "white")
        aligned, _, shifts, changed, skipped = align_segments(
            image, 1, [0, 16], [0], 0, 16, [], "edge", -1)
        self.assertIs(aligned, image)
        self.assertEqual((shifts, changed, skipped), ([0], 0, 1))
        pixels = np.full((16, 64, 3), 180, dtype=np.uint8)
        pixels[:, :5] = 0
        image = Image.fromarray(pixels)
        aligned, _, shifts, changed, skipped = align_segments(
            image, 1, [0, 16], [-60], 0, 16, [], "edge", -1)
        self.assertIs(aligned, image)
        self.assertEqual((shifts, changed, skipped), ([-60], 0, 1))
        _, _, _, changed, skipped = align_segments(
            image, 1, [0, 16], [0], 0, 1, [], "edge", -1)
        self.assertEqual((changed, skipped), (0, 1))

    def test_margin_alignment_skips_entire_fragment_if_any_shift_exceeds_limit(self):
        rng = np.random.default_rng(4)
        pixels = rng.integers(50, 220, (32, 128, 3), dtype=np.uint8)
        pixels[:, :5] = 0
        image = Image.fromarray(pixels)
        aligned, boundaries, shifts, changed, skipped = align_segments(
            image, 1, [0, 16, 32], [0, -126], 0, 32, [16], "edge", -1)
        self.assertIs(aligned, image)
        self.assertEqual((boundaries, shifts, changed, skipped), ([0, 16, 32], [0, -126], 0, 1))
        np.testing.assert_array_equal(np.array(aligned), pixels)

    def test_repair_does_not_change_source_and_honors_orientation(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "photo.jpg"
            image = Image.new("RGB", (48, 32), (100, 120, 140))
            exif = image.getexif()
            exif[274] = 6
            image.save(path, exif=exif)
            source = path.read_bytes()
            result = repair(path)
            self.assertEqual(path.read_bytes(), source)
            self.assertEqual(result.original.size, (32, 48))
            self.assertEqual(result.color.size, (32, 48))
            self.assertFalse(result.color.info)

    def test_rejects_non_jpeg(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "photo.png"
            Image.new("RGB", (10, 10)).save(path)
            with self.assertRaisesRegex(ValueError, "JPEG"):
                repair(path)

    def test_reference_restores_header_and_preserves_input_files_and_dimensions(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "damaged.jpg"
            reference = Path(directory) / "reference.jpg"
            image = Image.new("RGB", (48, 32), (100, 120, 140))
            image.save(path, quality=85, subsampling=2)
            Image.new("RGB", (64, 48), (50, 80, 110)).save(
                reference, quality=85, subsampling=2)
            damaged = bytearray(path.read_bytes())
            damaged[:2] = b"\x00\x00"
            path.write_bytes(damaged)
            reference_bytes = reference.read_bytes()
            result = repair(path, reference)
            self.assertFalse(result.original_available)
            self.assertEqual(result.aligned.size, (48, 32))
            self.assertIn("Wymiary odczytano", result.reference_note)
            self.assertEqual(path.read_bytes(), damaged)
            self.assertEqual(reference.read_bytes(), reference_bytes)
            self.assertFalse(result.aligned.info)

    def test_reference_dimensions_are_reported_when_source_frame_is_missing(self):
        stream = BytesIO()
        Image.new("RGB", (48, 32)).save(stream, format="JPEG")
        reference = stream.getvalue()
        scan_start, *_ = _parse(reference)
        scan_marker = reference.rfind(b"\xff\xda", 0, scan_start)
        source = b"\xff\xd8\x00" + reference[scan_marker:]
        reconstructed, note = rebuild_header(source, reference)
        with Image.open(BytesIO(reconstructed)) as image:
            image.load()
            self.assertEqual(image.size, (48, 32))
        self.assertIn("Wymiary przyjęto ze zdjęcia referencyjnego", note)

    def test_reference_does_not_replace_original_orientation_or_copy_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "photo.jpg"
            reference = Path(directory) / "reference.jpg"
            image = Image.new("RGB", (48, 32))
            exif = image.getexif()
            exif[274] = 3
            image.save(path, exif=exif)
            exif[274] = 6
            image.save(reference, exif=exif)
            result = repair(path, reference)
            self.assertTrue(result.original_available)
            self.assertEqual(result.aligned.size, (48, 32))
            self.assertFalse(result.aligned.info)
            output_exif = Image.Exif()
            output_exif.load(result.exif)
            self.assertEqual(output_exif[274], 3)

    def test_reference_rejects_incompatible_sampling_and_progressive(self):
        streams = []
        for kwargs in ({"subsampling": 0}, {"subsampling": 2}, {"progressive": True}):
            stream = BytesIO()
            Image.new("RGB", (48, 32)).save(stream, format="JPEG", **kwargs)
            streams.append(stream.getvalue())
        with self.assertRaisesRegex(UnsupportedJPEG, "próbkowanie"):
            rebuild_header(streams[0], streams[1])
        with self.assertRaises(UnsupportedJPEG):
            rebuild_header(streams[0], streams[2])
        with self.assertRaises(UnsupportedJPEG):
            rebuild_header(streams[2], streams[0])

    def test_reference_rejects_missing_or_incompatible_scan(self):
        stream = BytesIO()
        Image.new("RGB", (48, 32)).save(stream, format="JPEG")
        reference = stream.getvalue()
        scan_start, *_ = _parse(reference)
        damaged = bytearray(reference)
        damaged[scan_start - 1] = 1
        with self.assertRaisesRegex(UnsupportedJPEG, "jednoznacznego"):
            rebuild_header(bytes(damaged), reference)
        with self.assertRaisesRegex(UnsupportedJPEG, "końca"):
            rebuild_header(reference[:-2], reference)

    def test_reference_warns_when_coding_tables_differ(self):
        streams = []
        for quality in (40, 90):
            stream = BytesIO()
            Image.new("RGB", (48, 32)).save(stream, format="JPEG", quality=quality)
            streams.append(stream.getvalue())
        _, note = rebuild_header(streams[0], streams[1])
        self.assertIn("Tablice w obu plikach różnią się", note)


if __name__ == "__main__":
    unittest.main()
