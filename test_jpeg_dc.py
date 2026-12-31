import csv
import tempfile
import threading
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageOps

from batch import batch_repair, existing_batch_outputs
from jpeg_dc import (BitReader, UnsupportedJPEG, _decode, _encode_dc, _huffman, _parse,
                     _rewrite_scan, _scan_data, _split_delta, correct_dc)
from repair import Result, repair, save_jpeg


class JpegDCTests(unittest.TestCase):
    def test_corrects_clipped_dc_damage_before_decoding(self):
        stream = BytesIO()
        Image.new("RGB", (128, 128), (100, 110, 120)).save(
            stream, format="JPEG", quality=100, subsampling=2)
        original = stream.getvalue()
        start, width, height, components, _, tables = _parse(original)
        scan, suffix = _scan_data(original, start)
        _, positions, _, end_bit, _ = _decode(scan, width, height, components, tables)
        first, last, diff = positions[(4, components[0].identifier)][0]
        replacement = _encode_dc(diff - 1200, tables[(0, components[0].dc_table)][1])
        damaged = _rewrite_scan(original, scan, start, suffix, [(first, last, replacement)], end_bit)
        with Image.open(BytesIO(original)) as image:
            expected = np.array(image)
        with Image.open(BytesIO(damaged)) as image:
            broken = np.array(image)
        self.assertLess(float(broken[80:, :, :].mean()), float(expected[80:, :, :].mean()) - 80)
        fixed, rows, invalid_codes = correct_dc(damaged)
        self.assertIn(64, rows)
        self.assertEqual(invalid_codes, 0)
        with Image.open(BytesIO(fixed)) as image:
            np.testing.assert_array_equal(np.array(image), expected)

    def test_intact_jpeg_is_not_rewritten(self):
        stream = BytesIO()
        Image.new("RGB", (64, 64), (100, 110, 120)).save(stream, format="JPEG")
        original = stream.getvalue()
        fixed, rows, invalid_codes = correct_dc(original)
        self.assertEqual(rows, [])
        self.assertEqual(invalid_codes, 0)
        self.assertEqual(fixed, original)

    def test_repairs_localized_clipped_dc_without_changing_later_rows(self):
        pixels = np.full((96, 1024, 3), 160, dtype=np.uint8)
        pixels[:, 600:] = 80
        stream = BytesIO()
        Image.fromarray(pixels).save(stream, format="JPEG", quality=100, subsampling=2)
        original = stream.getvalue()
        start, width, height, components, _, tables = _parse(original)
        scan, suffix = _scan_data(original, start)
        _, positions, _, end_bit, _ = _decode(
            scan, width, height, components, tables, all_positions=True)
        component = components[0]
        codes = tables[(0, component.dc_table)][1]
        first, last, diff = positions[(3, component.identifier)][37 * 4 + 1]
        next_first, next_last, next_diff = positions[(4, component.identifier)][0]
        damaged = _rewrite_scan(original, scan, start, suffix, [
            (first, last, _encode_dc(diff + 2048, codes)),
            (next_first, next_last, _encode_dc(next_diff - 2048, codes)),
        ], end_bit)
        with Image.open(BytesIO(damaged)) as image:
            self.assertGreater(np.asarray(image)[48:64, 600:].mean(), 240)
        default_result, default_rows, default_invalid_codes = correct_dc(damaged)
        self.assertEqual(default_result, damaged)
        self.assertEqual(default_rows, [])
        self.assertEqual(default_invalid_codes, 0)
        fixed, rows, invalid_codes = correct_dc(damaged, allow_localized=True)
        self.assertIn(48, rows)
        self.assertEqual(invalid_codes, 0)
        with Image.open(BytesIO(original)) as expected, Image.open(BytesIO(fixed)) as actual:
            np.testing.assert_array_equal(np.asarray(actual), np.asarray(expected))
        untouched, rows, _ = correct_dc(original)
        self.assertEqual((untouched, rows), (original, []))

    def test_bad_huffman_code_consumes_17_bits_and_is_reported(self):
        table, _ = _huffman(bytes([1] + [0] * 15), b"\x00")
        reader = BitReader(b"\xff\xff\xff")
        self.assertEqual(reader.symbol(table), 0)
        self.assertEqual(reader.tell(), 17)
        self.assertEqual(reader.invalid_codes, 1)

    def test_large_dc_change_can_span_multiple_blocks(self):
        codes = {size: (0, 1) for size in range(12)}
        changes = _split_delta([(0, 1, 2000), (1, 2, 0)], 2000, codes)
        self.assertEqual(len(changes), 2)

    def test_progressive_jpeg_reports_pixel_only_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "progressive.jpg"
            Image.new("RGB", (64, 64)).save(path, progressive=True)
            with self.assertRaises(UnsupportedJPEG):
                correct_dc(path.read_bytes())
            self.assertTrue(repair(path).dc_error)

    def test_batch_copies_intact_skips_existing_and_reports_errors(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source"
            output = Path(directory) / "output"
            source.mkdir()
            output.mkdir()
            pixels = np.full((64, 64, 3), 110, dtype=np.uint8)
            pixels[32:] = 190
            Image.fromarray(pixels).save(source / "damaged.jpeg")
            Image.fromarray(pixels).save(source / "existing.jpg")
            Image.new("RGB", (64, 64), (100, 110, 120)).save(source / "intact.jpg")
            (source / "invalid.jpg").write_bytes(b"not a jpeg")
            (output / "existing_auto.jpg").write_bytes(b"do not overwrite")
            inputs = sorted(source.iterdir())
            before = {p.name: p.read_bytes() for p in inputs}
            updates = []
            report, saved, skipped, errors = batch_repair(
                inputs, output, lambda *args: updates.append(args))
            self.assertEqual((saved, skipped, errors), (2, 1, 1))
            self.assertEqual(len(updates), 4)
            self.assertEqual((output / "existing_auto.jpg").read_bytes(), b"do not overwrite")
            self.assertEqual((output / "intact.jpg").read_bytes(), before["intact.jpg"])
            self.assertEqual({p.name: p.read_bytes() for p in inputs}, before)
            with Image.open(output / "damaged_auto.jpeg") as image:
                self.assertEqual(image.format, "JPEG")
            with report.open(encoding="utf-8-sig", newline="") as stream:
                rows = {row["plik"]: row for row in csv.DictReader(stream)}
            self.assertEqual(len(rows), 4)
            self.assertEqual((rows["intact.jpg"]["status"], rows["intact.jpg"]["wynik"]),
                             ("przeniesiono", "intact.jpg"))

    def test_batch_detects_and_overwrites_existing_output_when_selected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / "source", root / "output"
            source.mkdir()
            output.mkdir()
            photo = source / "photo.jpg"
            photo.write_bytes(b"original input")
            existing = output / "photo_auto.jpg"
            existing.write_bytes(b"old output")
            image = Image.new("RGB", (64, 64), (90, 100, 110))
            result = Result(image, image, image, [32], [0], False,
                            np.asarray(image), b"")
            self.assertEqual(existing_batch_outputs([photo], output), [existing])
            with patch("batch.repair", return_value=result) as process:
                report, saved, skipped, errors = batch_repair(
                    [photo], output, lambda *_: None, overwrite_existing=True)
            self.assertEqual((saved, skipped, errors), (1, 0, 0))
            process.assert_called_once_with(photo)
            self.assertEqual(photo.read_bytes(), b"original input")
            with Image.open(existing) as overwritten:
                self.assertEqual(overwritten.size, image.size)
            with report.open(encoding="utf-8-sig", newline="") as stream:
                row = next(csv.DictReader(stream))
            self.assertEqual((row["status"], row["wynik"]), ("zapisano", "photo_auto.jpg"))

    def test_batch_keeps_existing_reconstructions_and_numbers_new_results(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / "source", root / "output"
            source.mkdir()
            output.mkdir()
            photo = source / "photo.jpg"
            photo.write_bytes(b"input")
            for name in ("photo_auto.jpg", "photo_auto (1).jpg"):
                (output / name).write_bytes(name.encode())
            image = Image.new("RGB", (64, 64), (90, 100, 110))
            result = Result(image, image, image, [32], [0], False, np.asarray(image), b"")
            with patch("batch.repair", return_value=result):
                for number in (2, 3):
                    report, saved, skipped, errors = batch_repair(
                        [photo], output, lambda *_: None, keep_existing=True)
                    self.assertEqual((saved, skipped, errors), (1, 0, 0))
                    with report.open(encoding="utf-8-sig", newline="") as stream:
                        self.assertEqual(next(csv.DictReader(stream))["wynik"], f"photo_auto ({number}).jpg")
                    with Image.open(output / f"photo_auto ({number}).jpg") as saved_image:
                        self.assertEqual(saved_image.size, image.size)
            self.assertEqual((output / "photo_auto.jpg").read_bytes(), b"photo_auto.jpg")
            self.assertEqual((output / "photo_auto (1).jpg").read_bytes(), b"photo_auto (1).jpg")
            self.assertEqual(photo.read_bytes(), b"input")

    def test_batch_keep_numbers_unchanged_copy_and_protects_inputs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            original = root / "photo.jpg"
            Image.new("RGB", (64, 64), "red").save(original)
            original_bytes = original.read_bytes()
            report, saved, skipped, errors = batch_repair(
                [original], root, lambda *_: None, keep_existing=True)
            self.assertEqual((saved, skipped, errors), (1, 0, 0))
            self.assertEqual((root / "photo (1).jpg").read_bytes(), original_bytes)
            self.assertEqual(original.read_bytes(), original_bytes)
            with report.open(encoding="utf-8-sig", newline="") as stream:
                self.assertEqual(next(csv.DictReader(stream))["wynik"], "photo (1).jpg")

            other = root / "photo_auto.jpg"
            other.write_bytes(b"another input")
            image = Image.new("RGB", (64, 64), "blue")
            result = Result(image, image, image, [32], [0], False, np.asarray(image), b"")
            with patch("batch.repair", return_value=result):
                report, saved, skipped, errors = batch_repair(
                    [original, other], root, lambda *_: None, overwrite_existing=True)
            self.assertEqual((saved, skipped, errors), (1, 1, 0))
            self.assertEqual(other.read_bytes(), b"another input")
            self.assertEqual(original.read_bytes(), original_bytes)
            with report.open(encoding="utf-8-sig", newline="") as stream:
                self.assertEqual(next(csv.DictReader(stream))["szczegoly"],
                                 "Plik źródłowy nie został nadpisany.")

    def test_batch_does_not_overwrite_existing_copy_and_reports_warning(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / "source", root / "output"
            source.mkdir()
            output.mkdir()
            photo = source / "photo.jpg"
            Image.new("RGB", (64, 64)).save(photo, progressive=True)
            original = photo.read_bytes()
            report, saved, skipped, errors = batch_repair([photo], output, lambda *_: None)
            self.assertEqual((saved, skipped, errors), (1, 0, 0))
            self.assertEqual((output / "photo.jpg").read_bytes(), original)
            with report.open(encoding="utf-8-sig", newline="") as stream:
                entry = next(csv.DictReader(stream))
            self.assertEqual(entry["status"], "przeniesiono z ostrzeżeniem")
            self.assertIn("naprawa współczynników niedostępna", entry["szczegoly"])

            (output / "photo.jpg").write_bytes(b"existing content")
            report, saved, skipped, errors = batch_repair([photo], output, lambda *_: None)
            self.assertEqual((saved, skipped, errors), (0, 1, 0))
            self.assertEqual((output / "photo.jpg").read_bytes(), b"existing content")
            self.assertEqual(photo.read_bytes(), original)
            with report.open(encoding="utf-8-sig", newline="") as stream:
                entry = next(csv.DictReader(stream))
            self.assertEqual((entry["status"], entry["wynik"]), ("pominięto", "photo.jpg"))

    def test_batch_copy_error_is_reported(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "output"
            output.mkdir()
            source = root / "photo.jpg"
            Image.new("RGB", (64, 64)).save(source)
            original = source.read_bytes()
            with patch("batch.shutil.copyfileobj", side_effect=OSError("copy failed")):
                report, saved, skipped, errors = batch_repair([source], output, lambda *_: None)
            self.assertEqual((saved, skipped, errors), (0, 0, 1))
            self.assertEqual(source.read_bytes(), original)
            with report.open(encoding="utf-8-sig", newline="") as stream:
                entry = next(csv.DictReader(stream))
            self.assertEqual(entry["status"], "błąd")
            self.assertIn("copy failed", entry["szczegoly"])

    def test_batch_stop_finishes_current_file_and_reports_unprocessed_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / "source", root / "output"
            source.mkdir()
            output.mkdir()
            files = [source / "first.jpg", source / "second.jpg"]
            for path in files:
                Image.new("RGB", (32, 32)).save(path)
            original = {path: path.read_bytes() for path in files}
            stopped = threading.Event()
            updates, starts, entries = [], [], []
            pixels = np.full((32, 32, 3), 128, dtype=np.uint8)
            image = Image.new("RGB", (32, 32), "red")
            result = Result(image, image, image, [16], [0], False, pixels, b"")

            def finish_then_stop(_path):
                stopped.set()
                return result

            with patch("batch.repair", side_effect=finish_then_stop) as process:
                report, saved, skipped, errors = batch_repair(
                    files, output, lambda *args: updates.append(args),
                    stopped.is_set, lambda *args: starts.append(args), entries.append)
            self.assertEqual((saved, skipped, errors), (1, 0, 0))
            self.assertEqual(process.call_count, 1)
            self.assertEqual(starts, [(1, 2, "first.jpg")])
            self.assertEqual(updates, [(1, 2, "first.jpg")])
            self.assertTrue((output / "first_auto.jpg").is_file())
            self.assertFalse((output / "second_auto.jpg").exists())
            self.assertEqual({path: path.read_bytes() for path in files}, original)
            with report.open(encoding="utf-8-sig", newline="") as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual([row["status"] for row in rows],
                             ["zapisano", "nie przetworzono", "przerwano"])
            self.assertEqual(rows[1]["plik"], "second.jpg")
            self.assertEqual(entries[1][:2], ("second.jpg", "nie przetworzono"))
            self.assertIn("oceny wizualnej", entries[0][3])
            self.assertIn("1 z 2", rows[-1]["szczegoly"])

    def test_batch_stop_before_first_file_does_not_start_processing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "photo.jpg"
            source.write_bytes(b"untouched")
            with patch("batch.repair") as process:
                report, saved, skipped, errors = batch_repair(
                    [source], root, lambda *_: self.fail("Unexpected progress"),
                    lambda: True, lambda *_: self.fail("Unexpected start"))
            process.assert_not_called()
            self.assertEqual((saved, skipped, errors), (0, 0, 0))
            self.assertEqual(source.read_bytes(), b"untouched")
            with report.open(encoding="utf-8-sig", newline="") as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual(rows[0]["status"], "nie przetworzono")
            self.assertEqual(rows[0]["plik"], "photo.jpg")
            self.assertEqual(rows[1]["status"], "przerwano")
            self.assertIn("0 z 1", rows[1]["szczegoly"])

    def test_batch_report_callback_preserves_csv_escaped_names(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "=photo.jpg"
            Image.new("RGB", (32, 32)).save(source)
            entries = []
            report, _, _, _ = batch_repair(
                [source], root, lambda *_: None, report_entry=entries.append)
            self.assertEqual(entries[0][0], "=photo.jpg")
            with report.open(encoding="utf-8-sig", newline="") as stream:
                self.assertEqual(next(csv.DictReader(stream))["plik"], "'=photo.jpg")

    def test_batch_report_marks_each_detected_limitation_as_warning(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            files = [root / f"{index}.jpg" for index in range(3)]
            image = Image.new("RGB", (32, 32))
            pixels = np.zeros((32, 32, 3), dtype=np.uint8)
            results = [Result(image, image, image, [16], [0], False, pixels, b"")
                       for _ in files]
            results[0].dc_error = "Dekoder niedostępny"
            results[1].dc_invalid_codes = 3
            results[2].clipped = True
            entries = []
            with patch("batch.repair", side_effect=results):
                report, saved, skipped, errors = batch_repair(
                    files, root, lambda *_: None, report_entry=entries.append)
            self.assertEqual((saved, skipped, errors), (3, 0, 0))
            self.assertEqual([entry[1] for entry in entries], ["zapisano z ostrzeżeniem"] * 3)
            for entry, detail in zip(entries, ("Dekoder niedostępny", "Huffmana: 3",
                                                "nieodwracalnie utracona")):
                self.assertIn(detail, entry[3])
            with report.open(encoding="utf-8-sig", newline="") as stream:
                self.assertEqual([row["status"] for row in csv.DictReader(stream)],
                                 ["zapisano z ostrzeżeniem"] * 3)

    def test_batch_english_report_translates_warning_and_error_details(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            image = Image.new("RGB", (32, 32))
            result = Result(image, image, image, [16], [0], False,
                            np.zeros((32, 32, 3), dtype=np.uint8), b"",
                            dc_error="Nieprawidłowa tablica Huffmana.")
            files = [root / "warning.jpg", root / "error.jpg"]
            entries = []
            with patch("batch.repair", side_effect=[result, ValueError("Nieprawidłowy zakres pasów.")]):
                report, saved, skipped, errors = batch_repair(
                    files, root, lambda *_: None, report_entry=entries.append, language="en")
            self.assertEqual((saved, skipped, errors), (1, 0, 1))
            self.assertEqual([entry[1] for entry in entries], ["saved with warning", "error"])
            self.assertIn("Invalid Huffman table.", entries[0][3])
            self.assertIn("Invalid band range.", entries[1][3])
            with report.open(encoding="utf-8-sig", newline="") as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual([row["status"] for row in rows], ["saved with warning", "error"])
            self.assertIn("Invalid band range.", rows[1]["details"])

    def test_batch_optional_alignment_changes_saved_image_and_reports_result(self):
        rng = np.random.default_rng(42)
        row = rng.integers(30, 200, (1024, 1), dtype=np.uint8)
        expected_pixels = np.tile(row, (64, 1, 3))
        pixels = expected_pixels.copy()
        pixels[32:] = np.roll(pixels[32:], 40, axis=1)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "photo.jpg"
            source.write_bytes(b"untouched")
            for orientation in (1, 6):
                with self.subTest(orientation=orientation):
                    image = Image.fromarray(pixels)
                    exif = image.getexif()
                    exif[274] = orientation
                    image.info["exif"] = exif.tobytes()
                    image = ImageOps.exif_transpose(image)
                    result = Result(image, image, image, [32], [0], False, pixels, exif.tobytes())
                    expected = Image.fromarray(expected_pixels)
                    expected.info["exif"] = exif.tobytes()
                    expected = ImageOps.exif_transpose(expected)
                    for enabled in (False, True):
                        output = root / f"{orientation}-{enabled}"
                        output.mkdir()
                        entries = []
                        with patch("batch.repair", return_value=result):
                            report, saved, skipped, errors = batch_repair(
                                [source], output, lambda *_: None, report_entry=entries.append,
                                auto_align=enabled)
                        self.assertEqual((saved, skipped, errors), (1, 0, 0))
                        encoded = BytesIO()
                        save_jpeg(expected if enabled else image, encoded)
                        self.assertEqual((output / "photo_auto.jpg").read_bytes(), encoded.getvalue())
                        with report.open(encoding="utf-8-sig", newline="") as stream:
                            detail = next(csv.DictReader(stream))["szczegoly"]
                        self.assertEqual("dodatkowe wyrównanie" in detail, enabled)
                        if enabled:
                            self.assertIn("zmieniono 1, pominięto 1", detail)
                            self.assertEqual(entries[0][3], detail)
            self.assertEqual(source.read_bytes(), b"untouched")

    def test_batch_optional_alignment_uses_seam_quality_for_fallback(self):
        image = Image.new("RGB", (96, 64), (80, 90, 100))
        candidate = Image.new("RGB", (96, 64), (120, 130, 140))
        result = Result(image, image, image, [32], [0], False,
                        np.asarray(image), b"")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for quality, expected_image, rejected in (
                    (0.5, image, True), (0.9, candidate, False)):
                output = root / str(quality)
                output.mkdir()
                with self.subTest(baseline_quality=quality), \
                        patch("batch.repair", return_value=result), \
                        patch("batch.align_ranges", return_value=(
                            candidate, [0, 32, 64], [0, 12], 1, 0)), \
                        patch("batch._alignment_preserves_seams", return_value=False), \
                        patch("batch._whole_image_quality", return_value=quality):
                    report, saved, skipped, errors = batch_repair(
                        [root / "photo.jpg"], output, lambda *_: None, auto_align=True)
                self.assertEqual((saved, skipped, errors), (1, 0, 0))
                expected = BytesIO()
                save_jpeg(expected_image, expected)
                self.assertEqual((output / "photo_auto.jpg").read_bytes(), expected.getvalue())
                with report.open(encoding="utf-8-sig", newline="") as stream:
                    details = next(csv.DictReader(stream))["szczegoly"]
                self.assertEqual("odrzucono pogarszające wyrównanie" in details, rejected)
                if rejected:
                    self.assertIn("zmieniono 0", details)

    def test_batch_passes_vertical_detection_and_reports_orientation(self):
        pixels = np.full((96, 128, 3), 60, dtype=np.uint8)
        pixels[:, 64:] = 190
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "photo.jpg"
            output = root / "output"
            output.mkdir()
            Image.fromarray(pixels).save(source, quality=100, subsampling=0)
            with patch("repair.correct_dc", return_value=(b"", [], 0)):
                report, saved, skipped, errors = batch_repair(
                    [source], output, lambda *_: None, band_orientation="vertical", auto_align=True)
            self.assertEqual((saved, skipped, errors), (1, 0, 0))
            self.assertTrue((output / "photo_auto.jpg").exists())
            with report.open(encoding="utf-8-sig", newline="") as stream:
                details = next(csv.DictReader(stream))["szczegoly"]
            self.assertIn("orientacja pasów: Pionowe", details)

    def test_batch_alignment_failure_is_reported_without_creating_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            image = Image.new("RGB", (32, 32))
            result = Result(image, image, image, [16], [0], False,
                            np.zeros((32, 32, 3), dtype=np.uint8), b"")
            with patch("batch.repair", return_value=result), \
                    patch("batch.align_ranges", side_effect=ValueError("Błąd wyrównania")):
                report, saved, skipped, errors = batch_repair(
                    [root / "photo.jpg"], root, lambda *_: None, auto_align=True)
            self.assertEqual((saved, skipped, errors), (0, 0, 1))
            self.assertFalse((root / "photo_auto.jpg").exists())
            with report.open(encoding="utf-8-sig", newline="") as stream:
                entry = next(csv.DictReader(stream))
            self.assertEqual(entry["status"], "błąd")
            self.assertIn("Błąd wyrównania", entry["szczegoly"])

    def test_batch_alignment_copies_images_without_detected_bands(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "output"
            output.mkdir()
            source = root / "photo.jpg"
            source.write_bytes(b"original")
            image = Image.new("RGB", (32, 32))
            result = Result(image, image, image, [], [], False,
                            np.zeros((32, 32, 3), dtype=np.uint8), b"")
            with patch("batch.repair", return_value=result), patch("batch.align_ranges") as align:
                report, saved, skipped, errors = batch_repair(
                    [source], output, lambda *_: None, auto_align=True)
            align.assert_not_called()
            self.assertEqual((saved, skipped, errors), (1, 0, 0))
            self.assertEqual((output / "photo.jpg").read_bytes(), b"original")
            self.assertFalse((output / "photo_auto.jpg").exists())
            with report.open(encoding="utf-8-sig", newline="") as stream:
                entry = next(csv.DictReader(stream))
            self.assertEqual(entry["status"], "przeniesiono")
            self.assertIn("nie wykryto granic pasów", entry["szczegoly"])

    def test_batch_saves_dc_corrected_image_without_detected_band_boundaries(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            image = Image.new("RGB", (32, 32), "red")
            result = Result(image, image, image, [], [], False,
                            np.zeros((32, 32, 3), dtype=np.uint8), b"", dc_rows=[16])
            with patch("batch.repair", return_value=result):
                report, saved, skipped, errors = batch_repair(
                    [root / "photo.jpg"], root, lambda *_: None, auto_align=True)
            self.assertEqual((saved, skipped, errors), (1, 0, 0))
            self.assertTrue((root / "photo_auto.jpg").exists())
            with report.open(encoding="utf-8-sig", newline="") as stream:
                self.assertEqual(next(csv.DictReader(stream))["status"], "zapisano")

    def test_batch_advanced_saves_reconstructed_rows_and_warns_in_report(self):
        rng = np.random.default_rng(7)
        row = rng.integers(40, 210, (128, 3), dtype=np.uint8)
        expected = np.tile(row, (64, 1, 1))
        pixels = expected.copy()
        pixels[24:32] = 255
        image = Image.fromarray(pixels)
        result = Result(image, image, image, [], [], False, pixels, b"")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "photo.jpg"
            source.write_bytes(b"untouched")
            entries = []
            with patch("batch.repair", return_value=result):
                report, saved, skipped, errors = batch_repair(
                    [source], root, lambda *_: None, report_entry=entries.append, advanced=True)
            self.assertEqual((saved, skipped, errors), (1, 0, 0))
            encoded = BytesIO()
            save_jpeg(Image.fromarray(expected), encoded)
            self.assertEqual((root / "photo_auto.jpg").read_bytes(), encoded.getvalue())
            self.assertEqual(source.read_bytes(), b"untouched")
            with report.open(encoding="utf-8-sig", newline="") as stream:
                entry = next(csv.DictReader(stream))
            self.assertEqual(entry["status"], "zapisano z ostrzeżeniem")
            self.assertIn("interpolowane wiersze 8", entry["szczegoly"])
            self.assertIn("nie odzyskanymi danymi", entry["szczegoly"])
            self.assertEqual(entries[0][3], entry["szczegoly"])

    def test_batch_advanced_includes_alignment_without_running_it_twice(self):
        rng = np.random.default_rng(42)
        row = rng.integers(30, 200, (2048, 1), dtype=np.uint8)
        pixels = np.tile(row, (64, 1, 3))
        pixels[32:] = np.roll(pixels[32:], 700, axis=1)
        image = Image.fromarray(pixels)
        result = Result(image, image, image, [32], [0], False, pixels, b"")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch("batch.repair", return_value=result), patch("batch.align_ranges") as align:
                report, saved, skipped, errors = batch_repair(
                    [root / "photo.jpg"], root, lambda *_: None, auto_align=True, advanced=True)
            align.assert_not_called()
            self.assertEqual((saved, skipped, errors), (1, 0, 0))
            encoded = BytesIO()
            save_jpeg(Image.fromarray(np.tile(row, (64, 1, 3))), encoded)
            self.assertEqual((root / "photo_auto.jpg").read_bytes(), encoded.getvalue())
            with report.open(encoding="utf-8-sig", newline="") as stream:
                detail = next(csv.DictReader(stream))["szczegoly"]
            self.assertIn("wyrównane pasy 1", detail)
            self.assertIn("wyrównanie kontekstowe wykonano przed", detail)

    def test_batch_thumbnail_refinement_runs_only_for_experimental_option(self):
        image = Image.new("RGB", (128, 64), (40, 50, 60))
        refined = Image.new("RGB", (128, 64), (90, 100, 110))
        result = Result(image, image, image, [32], [0], False,
                        np.array(image), b"")
        thumbnail = Image.new("RGB", (64, 32))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for enabled in (False, True):
                output = root / str(enabled)
                output.mkdir()
                with self.subTest(experimental=enabled), \
                        patch("batch.repair", return_value=result), \
                        patch("repair._embedded_thumbnail", return_value=thumbnail), \
                        patch("repair._thumbnail_align", return_value=(refined, 1)) as refine:
                    report, saved, skipped, errors = batch_repair(
                        [root / "photo.jpg"], output, lambda *_: None,
                        auto_align=True, advanced=enabled)
                    self.assertEqual((saved, skipped, errors), (1, 0, 0))
                    self.assertEqual(refine.call_count, int(enabled))
                    encoded = BytesIO()
                    save_jpeg(refined if enabled else image, encoded)
                    self.assertEqual((output / "photo_auto.jpg").read_bytes(), encoded.getvalue())

    def test_batch_saves_thumbnail_alignment_without_detected_boundaries(self):
        image = Image.new("RGB", (128, 64), (40, 50, 60))
        result = Result(image, image, image, [], [], False, np.array(image), b"")
        with tempfile.TemporaryDirectory() as directory, \
                patch("batch.repair", return_value=result), \
                patch("repair._embedded_thumbnail", return_value=Image.new("RGB", (64, 32))), \
                patch("repair._thumbnail_align", return_value=(image, 1)):
            report, saved, skipped, errors = batch_repair(
                [Path(directory) / "photo.jpg"], Path(directory), lambda *_: None, advanced=True)
            self.assertEqual((saved, skipped, errors), (1, 0, 0))

    def test_batch_advanced_failure_is_reported_without_creating_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            image = Image.new("RGB", (32, 32))
            result = Result(image, image, image, [16], [0], False,
                            np.zeros((32, 32, 3), dtype=np.uint8), b"")
            with patch("batch.repair", return_value=result), \
                    patch("batch.advanced_repair", side_effect=ValueError("test")):
                report, saved, skipped, errors = batch_repair(
                    [root / "photo.jpg"], root, lambda *_: None, advanced=True)
            self.assertEqual((saved, skipped, errors), (0, 0, 1))
            self.assertFalse((root / "photo_auto.jpg").exists())
            with report.open(encoding="utf-8-sig", newline="") as stream:
                self.assertEqual(next(csv.DictReader(stream))["status"], "błąd")


if __name__ == "__main__":
    unittest.main()
