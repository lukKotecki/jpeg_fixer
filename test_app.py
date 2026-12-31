import gc
import csv
import time
import tempfile
import threading
import tkinter as tk
import unittest
from math import ceil, floor
from pathlib import Path
from tkinter import ttk
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageOps

from app import (App, drag_direction, image_orientation, row_at_point, rows_box, shift_image,
                 update_manual_references)
from batch import batch_repair
from repair import Result, advanced_repair, manual_repair, repair, shift_segments


class BandGeometryTests(unittest.TestCase):
    def test_manual_references_update_only_manually_edited_rows(self):
        updated = update_manual_references(
            [(0, 10, 5), (20, 30, -4)], [(5, 25)],
            [0, 5, 10, 15, 20, 25, 30], [5, 7, 9, 9, 8, -4])
        self.assertEqual(updated, [(0, 5, 5), (5, 10, 7), (10, 20, 9),
                                   (20, 25, 8), (25, 30, -4)])

    def test_row_selection_respects_all_exif_orientations(self):
        pixels = np.zeros((40, 60, 3), dtype=np.uint8)
        image = Image.new("RGB", (60, 40))
        for orientation in range(1, 9):
            with self.subTest(orientation=orientation):
                exif = image.getexif()
                exif[274] = orientation
                result = Result(image, image, image, [10, 25], [0, 0], False,
                                pixels, exif.tobytes())
                self.assertEqual(image_orientation(result), orientation)
                for start, end in ((0, 1), (10, 25), (39, 40)):
                    mask = Image.new("L", (60, 40))
                    mask.paste(255, (0, start, 60, end))
                    mask.info["exif"] = exif.tobytes()
                    box = ImageOps.exif_transpose(mask).getbbox()
                    self.assertEqual(rows_box(result, start, end, orientation), box)
                    for row in (start, end - 1):
                        single = Image.new("L", (60, 40))
                        single.putpixel((10, row), 255)
                        single.info["exif"] = exif.tobytes()
                        x, y = ImageOps.exif_transpose(single).getbbox()[:2]
                        self.assertEqual(row_at_point(result, x + 0.5, y + 0.5, orientation), row)
                self.assertIsNone(row_at_point(result, -1, 0, orientation))

    def test_drag_direction_follows_exif_transform(self):
        for orientation in range(1, 9):
            with self.subTest(orientation=orientation):
                points = []
                for x in (10, 11):
                    marker = Image.new("L", (60, 40))
                    marker.putpixel((x, 20), 255)
                    exif = marker.getexif()
                    exif[274] = orientation
                    marker.info["exif"] = exif.tobytes()
                    points.append(ImageOps.exif_transpose(marker).getbbox()[:2])
                dx = points[1][0] - points[0][0]
                dy = points[1][1] - points[0][1]
                axis, direction = drag_direction(orientation)
                self.assertEqual((dx, dy), (direction, 0) if axis == "x" else (0, direction))

    def test_incremental_shifts_match_full_recalculation_in_all_orientations(self):
        rng = np.random.default_rng(42)
        pixels = rng.integers(0, 256, (48, 64, 3), dtype=np.uint8)
        image = Image.fromarray(pixels, "YCbCr").convert("RGB")
        for orientation in range(1, 9):
            with self.subTest(orientation=orientation):
                exif = image.getexif()
                exif[274] = orientation
                result = Result(image, image, image, [16, 32], [3, -2],
                                False, pixels, exif.tobytes())
                boundaries, shifts = [0, 16, 32, 48], [0, 3, -2]
                incremental = manual_repair(result, shifts, boundaries)
                for start, end, delta in ((5, 26, 4), (20, 45, -3),
                                          (0, 48, 1), (47, 48, -2)):
                    box = rows_box(result, start, end, orientation)
                    axis, direction = drag_direction(orientation)
                    incremental = shift_image(incremental, box, axis, delta * direction)
                    boundaries, shifts = shift_segments(
                        boundaries, shifts, start, end, delta, result.boundaries)
                    expected = manual_repair(result, shifts, boundaries)
                    np.testing.assert_array_equal(np.array(incremental), np.array(expected))


class BandInteractionTests(unittest.TestCase):
    def setUp(self):
        gc.collect()

    def make_app(self, orientation=1):
        try:
            app = App(language="pl")
        except tk.TclError as error:
            self.skipTest(f"Interfejs graficzny niedostępny: {error}")
        self.addCleanup(app.destroy)
        app.auto_whole_manual.set(False)
        app.update()
        rng = np.random.default_rng(42)
        pixels = np.full((96, 128, 3), 128, dtype=np.uint8)
        pixels[:, :, 0] = rng.integers(30, 200, (96, 128))
        image = Image.fromarray(pixels, "YCbCr").convert("RGB")
        exif = image.getexif()
        exif[274] = orientation
        image.info["exif"] = exif.tobytes()
        image = ImageOps.exif_transpose(image)
        result = Result(image, image, image, [32, 64], [7, -3], False, pixels, exif.tobytes())
        result.aligned = manual_repair(result, result.shifts)
        app.result = result
        app.manual_image = result.aligned
        app.manual_boundaries = [0, 32, 64, 96]
        app.manual_shifts = [0, 7, -3]
        app.orientation = orientation
        app.refresh_bands()
        app.band.current(1)
        app.select_band()
        app.set_busy(False)
        app.update()
        return app

    def double_right_click(self, app, canvas, x, y, choice=None):
        with patch.object(tk.Menu, "tk_popup") as popup:
            canvas.event_generate("<ButtonPress-3>", x=x, y=y, time=1000)
            canvas.event_generate("<ButtonRelease-3>", x=x, y=y, time=1010)
            canvas.event_generate("<ButtonPress-3>", x=x, y=y, time=1100)
            canvas.event_generate("<ButtonRelease-3>", x=x, y=y, time=1110)
            app.update_idletasks()
        popup.assert_called_once_with(canvas.winfo_rootx() + x, canvas.winfo_rooty() + y)
        if choice is not None:
            app.split_menu.invoke(choice)
        return app.split_menu

    def test_orientation_selector_confirms_reset_and_localizes(self):
        app = self.make_app()
        app.files = [Path("photo.jpg")]
        app.undo_stack.append(([], [], [], set(), set()))
        app.orientation_selector.current(2)
        with patch("app.messagebox.askyesno", return_value=False), patch.object(app, "load") as load:
            app.change_band_orientation()
            load.assert_not_called()
        self.assertEqual(app.band_orientation, "auto")
        self.assertEqual(app.orientation_selector.current(), 0)
        app.undo_stack.clear()
        app.manual_shifts[0] += 1
        app.orientation_selector.current(2)
        with patch("app.messagebox.askyesno", return_value=False) as confirm, patch.object(app, "load"):
            app.change_band_orientation()
            confirm.assert_called_once()
        app.orientation_selector.current(2)
        with patch("app.messagebox.askyesno", return_value=True), patch.object(app, "load") as load:
            app.change_band_orientation()
            load.assert_called_once()
        self.assertEqual(app.band_orientation, "vertical")
        app.language_choice.set("English")
        app.change_language()
        self.assertEqual(app.orientation_selector.get(), "Vertical")

    def test_batch_orientation_selection_is_preserved_and_locked(self):
        app = self.make_app()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "output"
            output.mkdir()
            Image.new("RGB", (32, 32)).save(root / "photo.jpg")
            app.run_batch()
            app.batch_source.set(str(root))
            app.batch_destination.set(str(output))
            app.batch_orientation_selector.current(2)
            app.batch_orientation_selector.event_generate("<<ComboboxSelected>>")
            app.update()
            app.language_choice.set("English")
            app.change_language()
            self.assertEqual(app.batch_orientation_selector.get(), "Vertical")
            with patch("batch.repair", wraps=repair) as process:
                app.start_batch()
                self.assertEqual(str(app.batch_orientation_selector["state"]), "disabled")
                self.wait_for(app, lambda: not app.busy)
            process.assert_called_once_with(root / "photo.jpg", band_orientation="vertical")
            self.assertEqual(str(app.batch_orientation_selector["state"]), "readonly")
            app.close_batch()

    def test_language_defaults_to_polish_and_switching_preserves_edit_state(self):
        try:
            app = App()
        except tk.TclError as error:
            self.skipTest(f"Interfejs graficzny niedostępny: {error}")
        self.addCleanup(app.destroy)
        app.geometry("800x550")
        app.update()
        self.assertEqual(app.language_choice.get(), "Polski")
        self.assertEqual(app.open_button.cget("text"), "Otwórz zdjęcie")
        self.assertEqual(app.segment_button.cget("text"), "Pasy: wykryte")
        self.assertIn("Wybierz zdjęcie", app.name.get())
        self.assertTrue(app.auto_whole_manual.get())
        self.assertLessEqual(app.language_selector.winfo_rootx() + app.language_selector.winfo_width(),
                             app.winfo_rootx() + app.winfo_width())
        self.assertGreaterEqual(app.align_selection_button.winfo_rootx(),
                                app.manual_variant.winfo_rootx() + app.manual_variant.winfo_width())
        self.assertLessEqual(app.align_all_button.winfo_rootx() + app.align_all_button.winfo_width(),
                             app.winfo_rootx() + app.winfo_width())
        pixels = np.full((96, 128, 3), 128, dtype=np.uint8)
        image = Image.fromarray(pixels)
        app.result = Result(image, image, image, [32, 64], [0, 0], False, pixels, b"")
        app.manual_image = image
        app.manual_boundaries, app.manual_shifts = [0, 32, 64, 96], [0, 0, 0]
        app.manual_references = [(32, 64, 0)]
        app.set_selection_ranges([(32, 64)], 32)
        app.refresh_bands()
        app.sync_selection()
        app.set_busy(False)
        app.variant.set("manual")
        app.zoom = 2
        app.offset.set("12")
        app.set_status(("Wyrównano fragmenty: {changed}; pominięto: {skipped}. "
                        "Wynik jest przybliżony; sprawdź przed zapisaniem.",
                        {"changed": 2, "skipped": 1}))
        app.language_choice.set("Polski")
        app.language_selector.event_generate("<<ComboboxSelected>>")
        app.update()
        self.assertEqual(app.open_button.cget("text"), "Otwórz zdjęcie")
        self.assertEqual(app.segment_button.cget("text"), "Pasy: wykryte")
        self.assertIn("Wyrównano fragmenty: 2", app.status.get())
        self.assertIn("Wiersze 32–63", app.selection_text.get())
        self.assertEqual(app.offset.get(), "12")
        self.assertEqual(app.zoom, 2)
        self.assertEqual(app.manual_references, [(32, 64, 0)])
        self.assertIs(app.manual_image, image)
        app.language_choice.set("English")
        app.language_selector.event_generate("<<ComboboxSelected>>")
        app.update()
        self.assertIn("Aligned fragments: 2", app.status.get())
        self.assertIn("Rows 32–63", app.selection_text.get())
        self.assertEqual(app.band.get(), "Band 2: rows 32–63")
        self.assertEqual(app.offset.get(), "12")
        self.assertEqual(app.selected_ranges(), [(32, 64)])

    def test_language_controls_validation_messages(self):
        app = self.make_app()
        app.language_choice.set("English")
        app.language_selector.event_generate("<<ComboboxSelected>>")
        app.offset.set("invalid")
        with patch("app.messagebox.showerror") as error:
            app.apply_shift()
            error.assert_called_once_with("Invalid shift", "Enter a whole number of pixels.")
        app.language_choice.set("Polski")
        app.language_selector.event_generate("<<ComboboxSelected>>")
        with patch("app.messagebox.showerror") as error:
            app.apply_shift()
            error.assert_called_once_with("Nieprawidłowe przesunięcie",
                                          "Wpisz liczbę całkowitą w pikselach.")

    def test_language_selector_fits_between_undo_and_save_in_both_languages(self):
        app = self.make_app()
        app.geometry("800x550")
        for language in ("Polski", "English"):
            for counter in ("0 / 0", "10000 / 99999"):
                with self.subTest(language=language, counter=counter):
                    app.language_choice.set(language)
                    app.language_selector.event_generate("<<ComboboxSelected>>")
                    app.navigation_text.set(counter)
                    app.update()
                    widgets = (app.open_button, app.folder_button, app.previous_button, app.next_button,
                               app.batch_button, app.undo_button, app.language_selector, app.save_button)
                    for widget in widgets:
                        self.assertTrue(widget.winfo_ismapped())
                        self.assertGreaterEqual(widget.winfo_width(), widget.winfo_reqwidth())
                        self.assertLess(widget.winfo_rooty(),
                                        app.language_selector.winfo_rooty() + app.language_selector.winfo_height())
                        self.assertGreater(widget.winfo_rooty() + widget.winfo_height(),
                                           app.language_selector.winfo_rooty())
                    for left, right in zip(widgets, widgets[1:]):
                        self.assertLessEqual(left.winfo_rootx() + left.winfo_width(), right.winfo_rootx())

    def test_english_save_dialog_uses_english_filename(self):
        app = self.make_app()
        app.language_choice.set("English")
        app.language_selector.event_generate("<<ComboboxSelected>>")
        app.files = [Path("photo.jpeg")]
        with patch("app.filedialog.asksaveasfilename", return_value="") as dialog:
            app.save()
        self.assertEqual(dialog.call_args.kwargs["initialfile"], "photo_reconstruction.jpeg")
        self.assertEqual(dialog.call_args.kwargs["filetypes"][0][0], "JPEG image")

    def test_language_switch_updates_decoder_status_and_reference_note(self):
        app = self.make_app()
        app.language_choice.set("English")
        app.language_selector.event_generate("<<ComboboxSelected>>")
        pixels = np.full((96, 128, 3), 128, dtype=np.uint8)
        image = Image.fromarray(pixels)
        result = Result(image, image, image, [32], [0], False, pixels, b"",
                        dc_error="Nieprawidłowa tablica Huffmana.",
                        reference_note="Użyto tablic z referencji. Zgodność nie jest gwarantowana.")
        app.reference = Path("reference.jpg")
        app.messages.put((result, None))
        app.check_worker()
        self.assertIn("Invalid Huffman table.", app.status.get())
        self.assertIn("Reference tables were used.", app.reference_info.get())
        app.language_choice.set("Polski")
        app.language_selector.event_generate("<<ComboboxSelected>>")
        self.assertIn("Nieprawidłowa tablica Huffmana.", app.status.get())
        self.assertIn("Użyto tablic z referencji.", app.reference_info.get())

    def test_empty_previews_explain_next_step_and_loading(self):
        try:
            app = App(language="pl")
        except tk.TclError as error:
            self.skipTest(f"Interfejs graficzny niedostępny: {error}")
        self.addCleanup(app.destroy)
        app.update()
        app.show_result()
        for canvas in (app.left, app.right):
            texts = [canvas.itemcget(item, "text") for item in canvas.find_all()]
            self.assertIn("Otwórz zdjęcie lub folder, aby rozpocząć.", texts)
        app.set_busy(True)
        app.show_result()
        self.assertIn("Analizowanie zdjęcia",
                      [app.left.itemcget(item, "text") for item in app.left.find_all()])

    def test_controls_fit_minimum_window_and_status_wraps(self):
        app = self.make_app()
        app.geometry("800x550")
        app.zoom_text.set("12800%")
        app.status.set("Informacja o naprawie")
        app.update()
        for widget in (app.align_selection_button, app.align_all_button, app.zoom_label,
                       app.open_button, app.save_button, app.segment_button, app.previous_button,
                       app.next_button, app.auto_variant, app.manual_variant, app.color_variant,
                       app.advanced_variant, app.help_button):
            self.assertTrue(widget.winfo_ismapped())
            self.assertGreaterEqual(widget.winfo_width(), widget.winfo_reqwidth())
        self.assertLessEqual(int(app.status_label.cget("wraplength")), app.winfo_width() - 36)
        self.assertGreater(app.left.winfo_height(), 1)
        self.assertGreater(app.right.winfo_height(), 1)
        self.assertGreaterEqual(app.align_selection_button.winfo_rootx(),
                                app.manual_variant.winfo_rootx() + app.manual_variant.winfo_width())
        self.assertLessEqual(app.align_all_button.winfo_rootx() + app.align_all_button.winfo_width(),
                             app.winfo_rootx() + app.winfo_width())
        self.assertLess(app.align_selection_button.winfo_rooty(), app.left.winfo_rooty())

    def test_comparison_and_alignment_controls_are_horizontal_and_compact(self):
        app = self.make_app()
        for language in ("Polski", "English"):
            app.language_choice.set(language)
            app.language_selector.event_generate("<<ComboboxSelected>>")
            for geometry in ("800x550", "1280x820"):
                with self.subTest(language=language, geometry=geometry):
                    app.geometry(geometry)
                    app.update()
                    variants = (app.auto_variant, app.manual_variant, app.color_variant, app.advanced_variant)
                    alignment = (app.align_selection_button, app.align_all_button, app.auto_whole_checkbox)
                    row = app.auto_variant.master.master.master
                    self.assertLessEqual(row.winfo_height(), 70)
                    for group in (variants, alignment):
                        self.assertEqual(len({widget.winfo_rooty() for widget in group}), 1)
                        for widget in group:
                            self.assertTrue(widget.winfo_ismapped())
                            self.assertGreaterEqual(widget.winfo_width(), widget.winfo_reqwidth())
                        for left, right in zip(group, group[1:]):
                            self.assertLessEqual(left.winfo_rootx() + left.winfo_width(), right.winfo_rootx())
                    self.assertLessEqual(variants[-1].winfo_rootx() + variants[-1].winfo_width(),
                                         alignment[0].winfo_rootx())
                    self.assertLessEqual(alignment[-1].winfo_rootx() + alignment[-1].winfo_width(),
                                         app.winfo_rootx() + app.winfo_width())

    def test_selection_and_zoom_share_a_row_without_clipping(self):
        app = self.make_app()
        app.set_selection_ranges([(0, 16), (32, 64)], 32)
        app.sync_selection()
        for language in ("Polski", "English"):
            app.language_choice.set(language)
            app.language_selector.event_generate("<<ComboboxSelected>>")
            for geometry, below in (("800x550", True), ("1280x820", False)):
                app.geometry(geometry)
                for small in (False, True):
                    with self.subTest(language=language, geometry=geometry, small=small):
                        if app.small_segments != small:
                            app.segment_button.invoke()
                        app.zoom_text.set("12800%")
                        app.update()
                        self.assertEqual(app.selection_info_below, below)
                        self.assertEqual(app.selection_controls.winfo_rooty(), app.zoom_controls.winfo_rooty())
                        self.assertLessEqual(app.selection_controls.winfo_rootx()
                                             + app.selection_controls.winfo_width(),
                                             app.zoom_controls.winfo_rootx())
                        self.assertLessEqual(app.zoom_controls.winfo_rootx() + app.zoom_controls.winfo_width(),
                                             app.winfo_rootx() + app.winfo_width())
                        for widget in (app.top_add, app.top_remove, app.bottom_add, app.bottom_remove,
                                       app.segment_button, app.selection_info_label, app.zoom_out_button,
                                       app.zoom_in_button, app.zoom_fit_button, app.zoom_label):
                            self.assertTrue(widget.winfo_ismapped())
                            self.assertGreaterEqual(widget.winfo_width(), widget.winfo_reqwidth())
                        self.assertIn("2", app.selection_text.get())

    def test_zoom_buttons_remain_functional_in_shared_row(self):
        app = self.make_app()
        app.zoom_in_button.invoke()
        self.assertEqual(app.zoom, 1.25)
        app.zoom_out_button.invoke()
        self.assertEqual(app.zoom, 1.0)
        app.zoom_in_button.invoke()
        app.zoom_fit_button.invoke()
        self.assertEqual(app.zoom, 1.0)

    def test_selection_details_reflow_when_text_length_changes(self):
        app = self.make_app()
        app.language_choice.set("English")
        app.language_selector.event_generate("<<ComboboxSelected>>")
        app.geometry("860x600")
        app.update()
        self.assertFalse(app.selection_info_below)
        app.set_selection_ranges([(0, 16), (32, 64)], 32)
        app.sync_selection()
        app.update()
        self.assertTrue(app.selection_info_below)
        self.assertGreaterEqual(app.selection_info_label.winfo_width(), app.selection_info_label.winfo_reqwidth())
        app.set_selection_ranges([(32, 64)], 32)
        app.sync_selection()
        app.update()
        self.assertFalse(app.selection_info_below)

    def test_help_window_and_status_visibility(self):
        app = self.make_app()
        self.assertFalse(app.status_label.winfo_ismapped())
        app.help_button.event_generate("<Enter>")
        app.update()
        self.assertIsNone(app.help_window)
        app.help_button.invoke()
        app.update()
        self.assertIsNotNone(app.help_window)
        self.assertTrue(app.help_window.winfo_ismapped())
        text = app.help_window.winfo_children()[0].cget("text")
        for shortcut in ("Ctrl + A", "Ctrl + Z", "Ctrl + Shift", "Środkowy klik",
                         "Podwójny prawy klik", "czerwoną ramkę"):
            self.assertIn(shortcut, text)
        app.help_button.event_generate("<Leave>")
        app.update()
        self.assertIsNotNone(app.help_window)
        app.help_window.winfo_children()[1].invoke()
        self.assertIsNone(app.help_window)
        app.status.set("Ostrzeżenie o naprawie")
        app.update()
        self.assertTrue(app.status_label.winfo_ismapped())
        self.assertEqual(app.status_label.cget("textvariable"), str(app.status))
        app.status.set("")
        app.update()
        self.assertFalse(app.status_label.winfo_ismapped())
        self.assertGreater(app.save_button.winfo_rootx(), app.undo_button.winfo_rootx())

    def test_help_button_visible_in_minimum_window_in_both_languages(self):
        app = self.make_app()
        app.geometry("800x550")
        for language, label in (("Polski", "Nawigacja - skróty"),
                                ("English", "Navigation - shortcuts")):
            with self.subTest(language=language):
                app.language_choice.set(language)
                app.change_language()
                app.update()
                self.assertEqual(app.help_button.cget("text"), label)
                self.assertGreaterEqual(app.help_button.winfo_width(), app.help_button.winfo_reqwidth())
                self.assertLessEqual(app.help_button.winfo_rootx() + app.help_button.winfo_width(),
                                     app.winfo_rootx() + app.winfo_width())
                app.help_button.invoke()
                app.update()
                self.assertTrue(app.help_window.winfo_ismapped())
                self.assertEqual(app.help_window.title(), label)
                app.hide_help()

    def test_folder_navigation_shows_position_and_loads_each_image(self):
        app = self.make_app()
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            Image.new("RGB", (64, 64), "red").save(folder / "b.jpg")
            Image.new("RGB", (64, 64), "blue").save(folder / "a.jpg")
            with patch("app.filedialog.askdirectory", return_value=str(folder)):
                with patch("app.messagebox.showerror") as error:
                    app.folder_button.invoke()
                    self.wait_for(app, lambda: not app.busy)
                    error.assert_not_called()
                    self.assertIsNotNone(app.result)
                    self.assertEqual(app.navigation_text.get(), "1 / 2")
                    self.assertEqual(str(app.previous_button["state"]), "disabled")
                    app.next_button.invoke()
                    self.wait_for(app, lambda: not app.busy)
                    error.assert_not_called()
                    self.assertIsNotNone(app.result)
                    self.assertEqual(app.navigation_text.get(), "2 / 2")
                    self.assertEqual(str(app.next_button["state"]), "disabled")
                    app.previous_button.invoke()
                    self.wait_for(app, lambda: not app.busy)
                    error.assert_not_called()
                    self.assertEqual(app.navigation_text.get(), "1 / 2")

    def test_variant_options_switch_preview(self):
        app = self.make_app()
        for button, value in ((app.color_variant, "color"), (app.auto_variant, "aligned"),
                              (app.manual_variant, "manual")):
            button.invoke()
            self.assertEqual(app.variant.get(), value)
            self.assertIs(app.preview_cache[app.right][0],
                          app.manual_image if value == "manual" else getattr(app.result, value))

    def test_advanced_variant_runs_once_saves_result_and_resets_on_load(self):
        app = self.make_app()
        rng = np.random.default_rng(7)
        row = rng.integers(40, 210, (128, 3), dtype=np.uint8)
        expected = np.tile(row, (64, 1, 1))
        pixels = expected.copy()
        pixels[24:32] = 255
        image = Image.fromarray(pixels)
        app.result = Result(image, image, image, [], [], False, pixels, b"")
        app.set_busy(False)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / "photo.jpg", root / "advanced.png"
            image.save(source)
            app.files = [source]
            with patch("app.advanced_repair", wraps=advanced_repair) as process:
                app.advanced_variant.invoke()
                self.assertTrue(app.busy)
                self.assertEqual(str(app.advanced_variant["state"]), "disabled")
                self.wait_for(app, lambda: not app.busy)
                self.assertEqual(app.variant.get(), "advanced")
                self.assertIn("interpolowane wiersze: 8", app.status.get())
                np.testing.assert_array_equal(np.array(app.preview_by_canvas[app.right]), expected)
                app.auto_variant.invoke()
                app.advanced_variant.invoke()
                self.assertEqual(process.call_count, 1)
            with patch("app.filedialog.asksaveasfilename", return_value=str(output)):
                app.save_button.invoke()
            with Image.open(output) as saved:
                np.testing.assert_array_equal(np.array(saved), expected)
            app.manual_references = [(0, 5, 7)]
            app.load()
            self.assertIsNone(app.advanced_result)
            self.assertEqual(app.manual_references, [])
            self.wait_for(app, lambda: not app.busy)
            self.assertEqual(app.variant.get(), "aligned")

    def test_advanced_variant_failure_is_visible_and_can_be_retried(self):
        app = self.make_app()
        with patch("app.advanced_repair", side_effect=[ValueError("test"), RuntimeError("test")]) as process:
            with patch("app.messagebox.showerror") as error:
                app.advanced_variant.invoke()
                self.wait_for(app, lambda: not app.busy)
                error.assert_called_once()
                self.assertEqual(app.variant.get(), "aligned")
                self.assertIsNone(app.advanced_result)
                self.assertEqual(str(app.advanced_variant["state"]), "normal")
                app.advanced_variant.invoke()
                self.wait_for(app, lambda: not app.busy)
                self.assertEqual(process.call_count, 2)
                self.assertIn("RuntimeError", error.call_args.args[1])

    def test_advanced_variant_corrects_large_shifts_in_both_directions(self):
        app = self.make_app()
        rng = np.random.default_rng(42)
        row = rng.integers(30, 200, (2048, 1), dtype=np.uint8)
        expected = np.tile(row, (96, 1, 3))
        pixels = expected.copy()
        pixels[32:64] = np.roll(pixels[32:64], 700, axis=1)
        pixels[64:] = np.roll(pixels[64:], -601, axis=1)
        image = Image.fromarray(pixels)
        app.result = Result(image, image, image, [32, 64], [0, 0], False, pixels, b"")
        app.set_busy(False)
        app.advanced_variant.invoke()
        self.wait_for(app, lambda: not app.busy)
        self.assertIn("wyrównane pasy: 2", app.status.get())
        np.testing.assert_array_equal(np.array(app.advanced_result.image), expected)

    def test_buttons_resize_exactly_one_row_and_shift_only_selection(self):
        for orientation in (1, 6):
            with self.subTest(orientation=orientation):
                app = self.make_app(orientation)
                before = np.array(app.manual_image)
                app.top_add.invoke()
                self.assertEqual((app.selection_start, app.selection_end), (31, 64))
                app.bottom_add.invoke()
                self.assertEqual((app.selection_start, app.selection_end), (31, 65))
                app.top_remove.invoke()
                self.assertEqual((app.selection_start, app.selection_end), (32, 65))
                app.bottom_remove.invoke()
                self.assertEqual((app.selection_start, app.selection_end), (32, 64))
                app.top_add.invoke()
                app.bottom_add.invoke()
                self.assertIn("34 px", app.selection_text.get())
                app.offset.set("12")
                app.apply_shift()
                self.wait_for(app, lambda: app.manual_boundaries == [0, 31, 32, 64, 65, 96])
                self.assertEqual(app.manual_shifts, [0, 5, 12, 2, -3])
                expected = before.copy()
                x1, y1, x2, y2 = rows_box(app.result, 31, 65, orientation)
                axis = 1 if orientation == 1 else 0
                expected[y1:y2, x1:x2] = np.roll(expected[y1:y2, x1:x2], 5, axis=axis)
                np.testing.assert_array_equal(np.array(app.manual_image), expected)

    def test_selection_reuses_cached_previews(self):
        app = self.make_app()
        before = app.left.coords("selection")
        with patch.object(Image.Image, "resize", side_effect=AssertionError("unexpected resize")):
            with patch("app.ImageTk.PhotoImage", side_effect=AssertionError("unexpected photo creation")):
                app.top_add.invoke()
        self.assertNotEqual(app.left.coords("selection"), before)
        self.assertEqual((app.selection_start, app.selection_end), (31, 64))

    def test_preview_refreshes_after_edit_and_zoom(self):
        app = self.make_app()
        app.offset.set("12")
        app.apply_shift()
        self.wait_for(app, lambda: app.manual_shifts == [0, 12, -3])
        np.testing.assert_array_equal(np.array(app.preview_by_canvas[app.right]),
                                      np.array(app.manual_image))
        app.change_zoom(1.25)
        preview = app.preview_by_canvas[app.right]
        self.assertNotEqual(preview.size, app.manual_image.size)
        expected = app.manual_image.resize(preview.size, Image.Resampling.LANCZOS)
        np.testing.assert_array_equal(np.array(preview), np.array(expected))

    def test_selected_alignment_reports_when_no_reliable_match_exists(self):
        app = self.make_app()
        app.manual_image = Image.new("RGB", (128, 96), "white")
        with patch("app.messagebox.showinfo") as info:
            app.align_selection_button.invoke()
            self.wait_for(app, lambda: not app.busy)
            info.assert_called_once()
        self.assertIn("Nie znaleziono pewnego dopasowania", app.status.get())
        self.assertEqual(app.undo_stack, [])

    def test_alignment_failure_is_reported_and_controls_are_reenabled(self):
        app = self.make_app()
        with patch("app.align_ranges", side_effect=RuntimeError("test błędu")), \
                patch("app.messagebox.showerror") as error:
            app.align_selection_button.invoke()
            self.wait_for(app, lambda: not app.busy)
        error.assert_called_once_with("Błąd wyrównania", "RuntimeError: test błędu")
        self.assertEqual(str(app.align_selection_button.cget("state")), "normal")
        self.assertEqual(str(app.align_all_button.cget("state")), "normal")
        self.assertEqual(app.undo_stack, [])

    def test_alignment_controls_respect_selection_and_busy_state(self):
        app = self.make_app()
        app.selection_start = app.selection_end = 0
        app.set_busy(False)
        self.assertEqual(str(app.align_selection_button.cget("state")), "disabled")
        self.assertEqual(str(app.align_all_button.cget("state")), "normal")
        app.set_busy(True)
        self.assertEqual(str(app.align_selection_button.cget("state")), "disabled")
        self.assertEqual(str(app.align_all_button.cget("state")), "disabled")
        self.assertEqual(str(app.auto_whole_checkbox.cget("state")), "disabled")
        app.set_busy(False)
        self.assertEqual(str(app.align_all_button.cget("state")), "normal")
        self.assertEqual(str(app.auto_whole_checkbox.cget("state")), "normal")

    def test_auto_whole_manual_matches_button_and_undo(self):
        for orientation in (1, 6):
            with self.subTest(orientation=orientation):
                apps = []
                rng = np.random.default_rng(42)
                row = rng.integers(30, 200, (1024, 1), dtype=np.uint8)
                pixels = np.tile(row, (96, 1, 3))
                raw = Image.fromarray(pixels)
                exif = raw.getexif()
                exif[274] = orientation
                raw.info["exif"] = exif.tobytes()
                image = ImageOps.exif_transpose(raw)
                for enabled in (True, False):
                    app = self.make_app(orientation)
                    app.auto_whole_manual.set(enabled)
                    app.result = Result(image, image, image, [32, 64], [0, 0],
                                        False, pixels, exif.tobytes())
                    app.manual_image = image
                    app.manual_grid = [16, 48, 80]
                    app.manual_boundaries = [0, 16, 32, 48, 64, 80, 96]
                    app.manual_shifts = [0] * 6
                    app.small_segments = True
                    app.set_selection_ranges([(32, 64)], 32)
                    app.refresh_bands()
                    app.sync_selection()
                    app.set_busy(False)
                    app.offset.set("40")
                    app.apply_shift()
                    self.wait_for(app, lambda: not app.busy)
                    if not enabled:
                        self.assertEqual(app.manual_shifts, [0, 0, 40, 40, 0, 0])
                        app.align_all_button.invoke()
                        self.wait_for(app, lambda: not app.busy)
                    else:
                        self.assertIn("Auto: wyrównano", app.status.get())
                    apps.append(app)
                auto, button = apps
                self.assertEqual(auto.manual_shifts, [40] * 6)
                self.assertEqual(auto.manual_boundaries, button.manual_boundaries)
                self.assertEqual(auto.manual_shifts, button.manual_shifts)
                self.assertEqual(auto.manual_references, button.manual_references)
                np.testing.assert_array_equal(np.array(auto.manual_image), np.array(button.manual_image))
                for app in apps:
                    app.offset.set("55")
                    app.apply_shift()
                    self.wait_for(app, lambda: not app.busy)
                    if app is button:
                        app.align_all_button.invoke()
                        self.wait_for(app, lambda: not app.busy)
                self.assertEqual(auto.manual_shifts, [55] * 6)
                self.assertEqual(auto.manual_boundaries, button.manual_boundaries)
                self.assertEqual(auto.manual_shifts, button.manual_shifts)
                self.assertEqual(auto.manual_references, button.manual_references)
                np.testing.assert_array_equal(np.array(auto.manual_image), np.array(button.manual_image))
                auto.undo()
                self.wait_for(auto, lambda: not auto.busy)
                self.assertEqual(auto.manual_shifts, [40] * 6)
                auto.undo()
                self.wait_for(auto, lambda: not auto.busy)
                np.testing.assert_array_equal(np.array(auto.manual_image), np.array(image))
                self.assertEqual(auto.manual_references, [])
                self.assertEqual(auto.manual_shifts, [0] * 6)

    def test_auto_whole_manual_failure_is_visible_and_transactional(self):
        app = self.make_app()
        app.auto_whole_manual.set(True)
        original = np.array(app.manual_image)
        app.offset.set("12")
        with patch("app.align_ranges", side_effect=RuntimeError("test błędu")), \
                patch("app.messagebox.showerror") as error:
            app.apply_shift()
            self.wait_for(app, lambda: not app.busy)
        error.assert_called_once_with("Błąd rekonstrukcji", "RuntimeError: test błędu")
        self.assertEqual(app.undo_stack, [])
        self.assertEqual(app.manual_references, [])
        self.assertEqual(str(app.auto_whole_checkbox.cget("state")), "normal")
        np.testing.assert_array_equal(np.array(app.manual_image), original)

    def test_selected_alignment_button_uses_neighbor_pixels(self):
        app = self.make_app()
        rng = np.random.default_rng(42)
        row = rng.integers(30, 200, (1024, 1), dtype=np.uint8)
        pixels = np.tile(row, (96, 1, 3))
        pixels[32:64] = np.roll(pixels[32:64], 40, axis=1)
        image = Image.fromarray(pixels)
        app.result = Result(image, image, image, [32, 64], [0, 0], False, pixels, b"")
        app.manual_image = image
        app.manual_boundaries, app.manual_shifts = [0, 32, 64, 96], [0, 0, 0]
        app.orientation = 1
        app.selection_start, app.selection_end, app.anchor_row = 32, 64, 32
        app.refresh_bands()
        app.sync_selection()
        app.show_result()
        app.align_selection_button.invoke()
        self.wait_for(app, lambda: not app.busy)
        self.assertEqual(app.manual_shifts, [0, -40, 0])
        expected = pixels.copy()
        expected[32:64] = np.roll(expected[32:64], -40, axis=1)
        np.testing.assert_array_equal(np.array(app.manual_image), expected)

    def test_selected_alignment_moves_a_range_as_one_fragment(self):
        app = self.make_app()
        rng = np.random.default_rng(42)
        row = rng.integers(30, 200, (1024, 1), dtype=np.uint8)
        pixels = np.tile(row, (96, 1, 3))
        pixels[20:76] = np.roll(pixels[20:76], 6, axis=1)
        image = Image.fromarray(pixels)
        app.result = Result(image, image, image, [32, 64], [0, 0], False, pixels, b"")
        app.manual_image = image
        app.set_selection_ranges([(20, 76)], 20)
        app.sync_selection()
        app.align_selection_button.invoke()
        self.wait_for(app, lambda: not app.busy)
        self.assertEqual(app.manual_boundaries, [0, 20, 32, 64, 76, 96])
        self.assertEqual(app.manual_shifts, [0, -6, 1, -9, -3])
        expected = pixels.copy()
        expected[20:76] = np.roll(expected[20:76], -6, axis=1)
        np.testing.assert_array_equal(np.array(app.manual_image), expected)
        self.assertIn("Wyrównano fragmenty: 1", app.status.get())
        app.undo_button.invoke()
        self.wait_for(app, lambda: not app.busy)
        np.testing.assert_array_equal(np.array(app.manual_image), pixels)
        self.assertEqual(app.manual_shifts, [0, 7, -3])

    def test_align_whole_image_ignores_selection_and_can_be_undone(self):
        app = self.make_app()
        rng = np.random.default_rng(42)
        row = rng.integers(30, 200, (1024, 1), dtype=np.uint8)
        pixels = np.tile(row, (96, 1, 3))
        pixels[32:64] = np.roll(pixels[32:64], 40, axis=1)
        pixels[64:] = np.roll(pixels[64:], -24, axis=1)
        image = Image.fromarray(pixels)
        app.result = Result(image, image, image, [32, 64], [0, 0], False, pixels, b"")
        app.manual_image = image
        app.manual_grid = [16, 48, 80]
        app.manual_boundaries = [0, 16, 32, 48, 64, 80, 96]
        app.manual_shifts = [0] * 6
        app.set_selection_ranges([], -1)
        app.set_busy(False)
        self.assertEqual(str(app.align_all_button["state"]), "normal")
        app.align_all_button.invoke()
        self.assertEqual(str(app.align_all_button["state"]), "disabled")
        self.wait_for(app, lambda: not app.busy)
        self.assertEqual(app.manual_shifts, [0, 0, -40, -40, 24, 24])
        self.assertEqual(app.selected_ranges(), [])
        self.assertEqual(app.variant.get(), "manual")
        self.assertIn("Wyrównano fragmenty: 2", app.status.get())
        np.testing.assert_array_equal(np.array(app.manual_image), np.tile(row, (96, 1, 3)))
        app.undo_button.invoke()
        self.wait_for(app, lambda: not app.busy)
        np.testing.assert_array_equal(np.array(app.manual_image), pixels)
        self.assertEqual(app.manual_shifts, [0] * 6)

    def test_automatic_alignment_preserves_manual_reference_and_undo_restores_it(self):
        app = self.make_app()
        rng = np.random.default_rng(42)
        row = rng.integers(30, 200, (1024, 1), dtype=np.uint8)
        pixels = np.tile(row, (96, 1, 3))
        image = Image.fromarray(pixels)
        app.result = Result(image, image, image, [32, 64], [0, 0], False, pixels, b"")
        app.manual_image = image
        app.manual_grid = []
        app.manual_boundaries, app.manual_shifts = [0, 32, 64, 96], [0, 0, 0]
        app.set_selection_ranges([(32, 64)], 32)
        app.sync_selection()
        app.offset.set("200")
        app.apply_shift()
        self.wait_for(app, lambda: not app.busy)
        self.assertEqual(app.manual_references, [(32, 64, 200)])
        self.assertEqual(app.manual_shifts, [0, 200, 0])

        with patch("app.messagebox.showinfo") as info:
            app.align_selection_button.invoke()
            self.wait_for(app, lambda: not app.busy)
            info.assert_called_once()
        self.assertEqual(app.manual_shifts, [0, 200, 0])
        self.assertIn("limit ręcznych zmian", app.status.get())

        app.align_all_button.invoke()
        self.wait_for(app, lambda: not app.busy)
        self.assertEqual(app.manual_shifts, [200, 200, 200])
        self.assertEqual(app.manual_references, [(32, 64, 200)])
        np.testing.assert_array_equal(np.array(app.manual_image), np.roll(pixels, 200, axis=1))
        app.undo_button.invoke()
        self.wait_for(app, lambda: not app.busy)
        self.assertEqual(app.manual_shifts, [0, 200, 0])
        self.assertEqual(app.manual_references, [(32, 64, 200)])
        app.undo_button.invoke()
        self.wait_for(app, lambda: not app.busy)
        self.assertEqual(app.manual_shifts, [0, 0, 0])
        self.assertEqual(app.manual_references, [])
        np.testing.assert_array_equal(np.array(app.manual_image), pixels)

    def test_align_whole_image_reports_when_nothing_can_be_aligned(self):
        app = self.make_app()
        app.manual_image = Image.new("RGB", (128, 96), "white")
        with patch("app.messagebox.showinfo") as info:
            app.align_all_button.invoke()
            self.wait_for(app, lambda: not app.busy)
            info.assert_called_once()
        self.assertIn("Nie znaleziono pewnych przesunięć", app.status.get())
        self.assertEqual(app.undo_stack, [])

    def test_one_row_minimum_and_group_shift_limits(self):
        app = self.make_app()
        app.manual_shifts = [0, 127, -127]
        app.selection_start, app.selection_end, app.anchor_row = 63, 65, 63
        app.sync_selection()
        self.assertEqual(app.shift_limits(app.band.current()), (127, 127))
        app.offset.set("126")
        with patch("app.messagebox.showerror") as error:
            app.apply_shift()
        self.assertTrue(error.called)
        self.assertEqual(app.manual_shifts, [0, 127, -127])
        app.top_remove.invoke()
        self.assertEqual((app.selection_start, app.selection_end), (64, 65))
        self.assertEqual(str(app.top_remove["state"]), "disabled")
        self.assertEqual(str(app.bottom_remove["state"]), "disabled")

    def test_single_row_edit_preserves_every_other_row(self):
        app = self.make_app()
        before = np.array(app.manual_image)
        app.selection_start, app.selection_end, app.anchor_row = 32, 34, 32
        app.sync_selection()
        app.bottom_remove.invoke()
        self.assertEqual((app.selection_start, app.selection_end), (32, 33))
        self.assertEqual(str(app.top_remove["state"]), "disabled")
        self.assertEqual(str(app.bottom_remove["state"]), "disabled")
        app.offset.set("12")
        app.apply_shift()
        self.wait_for(app, lambda: app.manual_boundaries == [0, 32, 33, 64, 96])
        self.assertEqual(app.manual_shifts, [0, 12, 7, -3])
        expected = before.copy()
        expected[32:33] = np.roll(expected[32:33], 5, axis=1)
        np.testing.assert_array_equal(np.array(app.manual_image), expected)

        canvas = app.right
        left, top, sx, sy = app.geometry_by_canvas[canvas]
        x1, y1, x2, y2 = rows_box(app.result, 0, 32, app.orientation)
        x = round(left + (x1 + x2) / 2 * sx - canvas.canvasx(0))
        y = round(top + (y1 + y2) / 2 * sy - canvas.canvasy(0))
        canvas.event_generate("<ButtonPress-1>", x=x, y=y)
        canvas.event_generate("<ButtonRelease-1>", x=x, y=y)
        app.update()
        self.assertEqual((app.selection_start, app.selection_end), (0, 32))
        self.assertEqual(str(app.top_add["state"]), "disabled")

    def test_one_row_slider_preview_works_when_zoomed_out(self):
        app = self.make_app()
        app.zoom = 0.25
        app.show_result()
        app.selection_start, app.selection_end, app.anchor_row = 33, 34, 33
        app.sync_selection()
        app.start_slider(None)
        self.assertIsNotNone(app.drag)
        app.shift_slider.set(12)
        app.update()
        app.apply_slider(None)
        self.wait_for(app, lambda: app.manual_boundaries == [0, 32, 33, 34, 64, 96])
        self.assertEqual(app.manual_shifts, [0, 7, 12, 7, -3])

    def test_drag_slider_and_wheel_on_rotated_and_unrotated_images(self):
        for orientation in (1, 6):
            with self.subTest(orientation=orientation):
                app = self.make_app(orientation)
                canvas = app.right
                left, top, sx, sy = app.geometry_by_canvas[canvas]
                x1, y1, x2, y2 = rows_box(app.result, 32, 64, orientation)
                x = round(left + (x1 + x2) / 2 * sx - canvas.canvasx(0))
                y = round(top + (y1 + y2) / 2 * sy - canvas.canvasy(0))
                dx, dy = (10, 0) if orientation == 1 else (0, 10)
                canvas.event_generate("<ButtonPress-1>", x=x, y=y)
                app.update()
                self.assertIsNotNone(app.drag)
                canvas.event_generate("<B1-Motion>", x=x + dx, y=y + dy, state=256)
                canvas.event_generate("<ButtonRelease-1>", x=x + dx, y=y + dy)
                self.wait_for(app, lambda: app.manual_shifts == [0, 17, -3])
                canvas.event_generate("<MouseWheel>", x=x, y=y, delta=120)
                app.update()
                self.assertGreater(app.zoom, 1)
                canvas.event_generate("<MouseWheel>", x=x, y=y, delta=-120)
                app.update()
                self.assertAlmostEqual(app.zoom, 1)
                app.start_slider(None)
                self.assertIsNotNone(app.drag)
                original_coords = canvas.coords(app.drag["item"])
                app.shift_slider.set(20)
                app.update()
                self.assertNotEqual(canvas.coords(app.drag["item"]), original_coords)
                app.apply_slider(None)
                self.wait_for(app, lambda: app.manual_shifts == [0, 20, -3])

    def test_right_drag_selects_rows_and_left_drag_shifts_only_selection(self):
        for orientation in (1, 6):
            with self.subTest(orientation=orientation):
                app = self.make_app(orientation)
                canvas = app.right
                before = np.array(app.manual_image)

                def point(row):
                    left, top, sx, sy = app.geometry_by_canvas[canvas]
                    x1, y1, x2, y2 = rows_box(app.result, row, row + 1, orientation)
                    # Keep integer events inside a one-pixel row rather than rounding onto its edge.
                    return (int(left + (x1 + x2) / 2 * sx - canvas.canvasx(0)),
                            int(top + (y1 + y2) / 2 * sy - canvas.canvasy(0)))

                x, y = point(70)
                end_x, end_y = point(20)
                canvas.event_generate("<ButtonPress-3>", x=x, y=y)
                canvas.event_generate("<B3-Motion>", x=end_x, y=end_y, state=1024)
                app.update()
                self.assertEqual((app.selection_start, app.selection_end), (20, 71))
                self.assertEqual(app.anchor_row, 70)
                self.assertTrue(app.left.find_withtag("selection"))
                self.assertTrue(app.right.find_withtag("selection"))
                canvas.event_generate("<ButtonRelease-3>", x=end_x, y=end_y)
                app.update()
                self.assertEqual((app.selection_start, app.selection_end), (20, 71))
                x, y = point(45)
                dx, dy = (5, 0) if orientation == 1 else (0, 5)
                canvas.event_generate("<ButtonPress-1>", x=x, y=y)
                canvas.event_generate("<B1-Motion>", x=x + dx, y=y + dy, state=256)
                canvas.event_generate("<ButtonRelease-1>", x=x + dx, y=y + dy)
                self.wait_for(app, lambda: app.manual_shifts == [0, 5, 12, 2, -3])
                expected = before.copy()
                x1, y1, x2, y2 = rows_box(app.result, 20, 71, orientation)
                expected[y1:y2, x1:x2] = np.roll(
                    expected[y1:y2, x1:x2], 5, axis=1 if orientation == 1 else 0)
                np.testing.assert_array_equal(np.array(app.manual_image), expected)

    def test_shift_left_click_and_drag_select_exact_rows(self):
        for orientation in (1, 6):
            for side in ("left", "right"):
                with self.subTest(orientation=orientation, side=side):
                    app = self.make_app(orientation)
                    canvas = getattr(app, side)
                    before = np.array(app.manual_image)

                    def point(row):
                        left, top, sx, sy = app.geometry_by_canvas[canvas]
                        x1, y1, x2, y2 = rows_box(app.result, row, row + 1, orientation)
                        return (int(left + (x1 + x2) / 2 * sx - canvas.canvasx(0)),
                                int(top + (y1 + y2) / 2 * sy - canvas.canvasy(0)))

                    def click(row, state):
                        x, y = point(row)
                        canvas.event_generate("<ButtonPress-1>", x=x, y=y, state=state)
                        canvas.event_generate("<ButtonRelease-1>", x=x, y=y, state=state)
                        app.update()

                    click(10, 0)
                    click(70, 1)
                    self.assertEqual(app.selected_ranges(), [(10, 71)])
                    click(20, 1)
                    self.assertEqual(app.selected_ranges(), [(10, 21)])
                    self.assertEqual(app.anchor_row, 10)

                    x, y = point(75)
                    end_x, end_y = point(25)
                    canvas.event_generate("<ButtonPress-1>", x=x, y=y, state=1)
                    canvas.event_generate("<B1-Motion>", x=end_x, y=end_y, state=257)
                    app.update()
                    self.assertEqual(app.selected_ranges(), [(25, 76)])
                    canvas.event_generate("<ButtonRelease-1>", x=end_x, y=end_y, state=0)
                    app.update()
                    self.assertEqual(app.selected_ranges(), [(25, 76)])
                    self.assertEqual(app.anchor_row, 75)
                    self.assertIsNone(app.selection_drag)
                    self.assertEqual(app.undo_stack, [])
                    np.testing.assert_array_equal(np.array(app.manual_image), before)

    def test_shift_left_selection_works_without_anchor_and_with_ctrl(self):
        app = self.make_app()
        canvas = app.right
        app.set_selection_ranges([], -1)
        app.sync_selection()
        left, top, sx, sy = app.geometry_by_canvas[canvas]
        x = int(left + 60 * sx - canvas.canvasx(0))

        def y(row):
            return int(top + (row + 0.5) * sy - canvas.canvasy(0))

        canvas.event_generate("<ButtonPress-1>", x=x, y=y(10), state=1)
        canvas.event_generate("<ButtonRelease-1>", x=x, y=y(10), state=1)
        app.update()
        self.assertEqual(app.selected_ranges(), [(10, 11)])
        canvas.event_generate("<ButtonPress-1>", x=x, y=y(30), state=5)
        canvas.event_generate("<B1-Motion>", x=x, y=y(40), state=261)
        canvas.event_generate("<ButtonRelease-1>", x=x, y=y(40), state=5)
        app.update()
        self.assertEqual(app.selected_ranges(), [(10, 11), (30, 41)])

    def test_right_selection_clamps_outside_image_and_can_select_one_row(self):
        app = self.make_app(6)
        canvas = app.left
        left, top, sx, sy = app.geometry_by_canvas[canvas]
        x1, y1, x2, y2 = rows_box(app.result, 15, 16, app.orientation)
        x = round(left + (x1 + x2) / 2 * sx - canvas.canvasx(0))
        y = round(top + (y1 + y2) / 2 * sy - canvas.canvasy(0))
        canvas.event_generate("<ButtonPress-3>", x=x, y=y, time=1000)
        canvas.event_generate("<ButtonRelease-3>", x=x, y=y, time=1010)
        app.update()
        self.assertEqual((app.selection_start, app.selection_end), (15, 16))
        canvas.event_generate("<ButtonPress-3>", x=x, y=y, time=2000)
        outside = round(left - 30 - canvas.canvasx(0))
        canvas.event_generate("<B3-Motion>", x=outside, y=y, state=1024)
        canvas.event_generate("<ButtonRelease-3>", x=outside, y=y)
        app.update()
        self.assertEqual((app.selection_start, app.selection_end), (15, 96))

    def test_double_right_click_splits_band_and_undoes_in_display_directions(self):
        for orientation, choice in ((orientation, choice) for orientation in range(1, 9)
                                    for choice in ("first", "second")):
            with self.subTest(orientation=orientation, choice=choice):
                app = self.make_app(orientation)
                canvas = app.right
                before = np.array(app.manual_image)
                reversed_axis = orientation in (3, 4, 6, 7)
                cut = 45 if (choice == "first") == reversed_axis else 46
                selected = (45, 64) if cut == 45 else (32, 46)
                left, top, sx, sy = app.geometry_by_canvas[canvas]
                x1, y1, x2, y2 = rows_box(app.result, 45, 46, orientation)
                x = int(left + (x1 + x2) / 2 * sx - canvas.canvasx(0))
                y = int(top + (y1 + y2) / 2 * sy - canvas.canvasy(0))
                self.double_right_click(app, canvas, x, y, 0 if choice == "first" else 1)
                app.update()
                self.assertEqual(app.manual_boundaries, [0, 32, cut, 64, 96])
                self.assertEqual(app.manual_shifts, [0, 7, 7, -3])
                self.assertEqual(app.selected_ranges(), [selected])
                np.testing.assert_array_equal(np.array(app.manual_image), before)
                app.undo()
                self.wait_for(app, lambda: not app.undo_stack and not app.busy)
                self.assertEqual(app.manual_boundaries, [0, 32, 64, 96])
                self.assertEqual(app.manual_shifts, [0, 7, -3])
                np.testing.assert_array_equal(np.array(app.manual_image), before)

    def test_split_at_grid_line_survives_edit_and_undo(self):
        app = self.make_app()
        app.manual_grid = [40]
        app.manual_boundaries = [0, 32, 40, 64, 96]
        app.manual_shifts = [0, 7, 7, -3]
        canvas = app.right
        left, top, sx, sy = app.geometry_by_canvas[canvas]
        x = round(left + 60 * sx - canvas.canvasx(0))
        y = int(top + 39.5 * sy - canvas.canvasy(0))
        self.double_right_click(app, canvas, x, y, 0)
        self.assertEqual(app.manual_splits, {40})
        self.assertEqual(app.selectable_boundaries(), [0, 32, 40, 64, 96])
        self.assertEqual(app.selected_ranges(), [(32, 40)])
        app.toggle_segments()
        app.toggle_segments()
        self.assertIn(40, app.selectable_boundaries())
        app.offset.set("8")
        app.apply_shift()
        self.wait_for(app, lambda: not app.busy)
        self.assertEqual(app.manual_splits, {40})
        self.assertIn(40, app.manual_boundaries)
        app.auto_whole_manual.set(True)
        app.offset.set("9")

        def fake_align(image, orientation, boundaries, shifts, ranges, required, *args, **kwargs):
            return image, boundaries, shifts, 1, 0

        with patch("app.align_ranges", side_effect=fake_align) as align:
            app.apply_shift()
            self.wait_for(app, lambda: not app.busy)
        self.assertIn(40, align.call_args.args[2])
        self.assertIn(40, align.call_args.args[5])
        self.assertEqual(app.manual_splits, {40})
        app.undo()
        self.wait_for(app, lambda: len(app.undo_stack) == 2 and not app.busy)
        app.undo()
        self.wait_for(app, lambda: len(app.undo_stack) == 1 and not app.busy)
        self.assertEqual(app.manual_splits, {40})
        self.assertEqual(app.selectable_boundaries(), [0, 32, 40, 64, 96])
        app.undo()
        self.wait_for(app, lambda: not app.undo_stack and not app.busy)
        self.assertEqual(app.manual_splits, set())
        self.assertEqual(app.selectable_boundaries(), [0, 32, 64, 96])

    def test_middle_click_merges_adjacent_selected_bands_without_moving_pixels(self):
        for orientation in (1, 6):
            with self.subTest(orientation=orientation):
                app = self.make_app(orientation)
                canvas = app.right
                before = np.array(app.manual_image)
                left, top, sx, sy = app.geometry_by_canvas[canvas]
                for row, state in ((10, 0), (45, 0x4)):
                    x1, y1, x2, y2 = rows_box(app.result, row, row + 1, orientation)
                    x = int(left + (x1 + x2) / 2 * sx - canvas.canvasx(0))
                    y = int(top + (y1 + y2) / 2 * sy - canvas.canvasy(0))
                    canvas.event_generate("<ButtonPress-1>", x=x, y=y, state=state)
                    canvas.event_generate("<ButtonRelease-1>", x=x, y=y, state=state)
                self.assertEqual(app.selected_ranges(), [(0, 64)])
                x1, y1, x2, y2 = rows_box(app.result, 10, 11, orientation)
                x = int(left + (x1 + x2) / 2 * sx - canvas.canvasx(0))
                y = int(top + (y1 + y2) / 2 * sy - canvas.canvasy(0))
                canvas.event_generate("<ButtonPress-2>", x=x, y=y)
                canvas.event_generate("<ButtonRelease-2>", x=x, y=y)
                app.update()
                self.assertEqual(app.manual_merges, {32})
                self.assertEqual(app.selectable_boundaries(), [0, 64, 96])
                self.assertEqual(app.manual_shifts, [0, 7, -3])
                self.assertEqual(app.selected_ranges(), [(0, 64)])
                np.testing.assert_array_equal(np.array(app.manual_image), before)
                app.offset.set("9")
                app.apply_shift()
                self.wait_for(app, lambda: not app.busy)
                self.assertEqual(app.manual_shifts, [2, 9, -3])
                app.undo()
                self.wait_for(app, lambda: len(app.undo_stack) == 1 and not app.busy)
                app.undo()
                self.wait_for(app, lambda: not app.undo_stack and not app.busy)
                self.assertEqual(app.selectable_boundaries(), [0, 32, 64, 96])
                self.assertEqual(app.manual_shifts, [0, 7, -3])
                np.testing.assert_array_equal(np.array(app.manual_image), before)

    def test_middle_click_does_not_merge_disjoint_bands(self):
        app = self.make_app()
        app.set_selection_ranges([(0, 32), (64, 96)], 10)
        canvas = app.right
        left, top, sx, sy = app.geometry_by_canvas[canvas]
        x = int(left + 60 * sx - canvas.canvasx(0))
        y = int(top + 10.5 * sy - canvas.canvasy(0))
        canvas.event_generate("<ButtonPress-2>", x=x, y=y)
        canvas.event_generate("<ButtonRelease-2>", x=x, y=y)
        self.assertEqual(app.manual_merges, set())
        self.assertEqual(app.undo_stack, [])
        self.assertIn("dwa sąsiadujące pasy", app.status.get())

    def test_middle_drag_pans_without_merging_selected_bands(self):
        app = self.make_app()
        app.change_zoom(16)
        app.right.xview_moveto(0.5)
        app.right.yview_moveto(0.5)
        app.update()
        app.set_selection_ranges([(0, 64)], 10)
        canvas = app.right
        before = canvas.xview()
        x, y = canvas.winfo_width() // 2, canvas.winfo_height() // 2
        canvas.event_generate("<ButtonPress-2>", x=x, y=y)
        canvas.event_generate("<B2-Motion>", x=x - 40, y=y)
        canvas.event_generate("<ButtonRelease-2>", x=x - 40, y=y)
        self.assertNotEqual(canvas.xview(), before)
        self.assertEqual(app.manual_merges, set())
        self.assertEqual(app.undo_stack, [])

    def test_split_restores_merged_boundary_and_undo(self):
        app = self.make_app()
        app.manual_merges.add(32)
        app.refresh_bands()
        canvas = app.right
        left, top, sx, sy = app.geometry_by_canvas[canvas]
        x = int(left + 60 * sx - canvas.canvasx(0))
        y = int(top + 31.5 * sy - canvas.canvasy(0))
        before = np.array(app.manual_image)
        self.double_right_click(app, canvas, x, y, 0)
        self.assertEqual(app.manual_merges, set())
        self.assertEqual(app.manual_splits, {32})
        self.assertEqual(app.manual_shifts, [0, 7, -3])
        np.testing.assert_array_equal(np.array(app.manual_image), before)
        app.undo()
        self.wait_for(app, lambda: not app.undo_stack and not app.busy)
        self.assertEqual(app.manual_merges, {32})
        self.assertEqual(app.manual_splits, set())

    def test_split_cancel_and_edge_options_do_not_change_image(self):
        for row, enabled in ((32, (True, False)), (63, (False, True)), (45, (True, True))):
            with self.subTest(row=row):
                app = self.make_app()
                before = np.array(app.manual_image)
                canvas = app.right
                left, top, sx, sy = app.geometry_by_canvas[canvas]
                x = round(left + 60 * sx - canvas.canvasx(0))
                y = int(top + (row + 0.5) * sy - canvas.canvasy(0))
                menu = self.double_right_click(app, canvas, x, y)
                self.assertEqual(tuple(menu.entrycget(i, "state") == "normal" for i in (0, 1)), enabled)
                menu.invoke(3)
                self.assertEqual(app.selected_ranges(), [(row, row + 1)])
                self.assertEqual(app.manual_boundaries, [0, 32, 64, 96])
                self.assertEqual(app.manual_splits, set())
                self.assertEqual(app.undo_stack, [])
                np.testing.assert_array_equal(np.array(app.manual_image), before)

    def test_split_at_large_zoom_uses_scrolled_image_coordinates(self):
        app = self.make_app()
        for canvas in (app.right, app.left):
            with self.subTest(canvas=canvas):
                app.fit_zoom()
                canvas.event_generate("<MouseWheel>", x=canvas.winfo_width() // 2,
                                      y=canvas.winfo_height() // 2, delta=120)
                app.change_zoom(128)
                canvas.xview_moveto(0.4)
                canvas.yview_moveto(0.4)
                app.update()
                left, top, sx, sy = app.geometry_by_canvas[canvas]
                x, y = canvas.winfo_width() // 2, canvas.winfo_height() // 2
                row = row_at_point(app.result, (canvas.canvasx(x) - left) / sx,
                                   (canvas.canvasy(y) - top) / sy, app.orientation)
                self.assertIsNotNone(row)
                boundaries = app.selectable_boundaries(use_small_segments=False)
                first = max(value for value in boundaries if value <= row)
                last = min(value for value in boundaries if value > row)
                self.assertLess(row + 1, last)
                self.double_right_click(app, canvas, x, y, 0)
                self.assertIn(row + 1, app.manual_splits)
                self.assertEqual(app.selected_ranges(), [(first, row + 1)])
                app.undo()
                self.wait_for(app, lambda: not app.undo_stack and not app.busy)

    def test_split_menu_localizes_directions_and_supports_cancel(self):
        for orientation, language, expected in (
            (1, "Polski", ("Scal do góry", "Scal do dołu", "Anuluj")),
            (6, "English", ("Merge left", "Merge right", "Cancel")),
        ):
            with self.subTest(orientation=orientation, language=language):
                app = self.make_app(orientation)
                app.language_choice.set(language)
                app.change_language()
                canvas = app.right
                left, top, sx, sy = app.geometry_by_canvas[canvas]
                x1, y1, x2, y2 = rows_box(app.result, 45, 46, orientation)
                x = int(left + (x1 + x2) / 2 * sx - canvas.canvasx(0))
                y = int(top + (y1 + y2) / 2 * sy - canvas.canvasy(0))
                menu = self.double_right_click(app, canvas, x, y)
                self.assertEqual(tuple(menu.entrycget(i, "label") for i in (0, 1, 3)), expected)
                menu.invoke(3)
                self.assertEqual(app.manual_splits, set())

    def test_split_menu_does_not_apply_to_a_changed_selection(self):
        app = self.make_app(6)
        canvas = app.right
        left, top, sx, sy = app.geometry_by_canvas[canvas]
        x1, y1, x2, y2 = rows_box(app.result, 45, 46, app.orientation)
        x = int(left + (x1 + x2) / 2 * sx - canvas.canvasx(0))
        y = int(top + (y1 + y2) / 2 * sy - canvas.canvasy(0))
        menu = self.double_right_click(app, canvas, x, y)
        app.set_selection_ranges([(50, 51)], 50)
        menu.invoke(1)
        self.assertEqual(app.manual_splits, set())
        self.assertEqual(app.undo_stack, [])
        self.assertIn("zaznaczenie uległy zmianie", app.status.get())

    def test_single_pixel_band_cannot_be_split(self):
        app = self.make_app()
        app.manual_boundaries = [0, 32, 33, 64, 96]
        app.manual_shifts = [0, 7, 7, -3]
        app.manual_splits = {33}
        canvas = app.right
        left, top, sx, sy = app.geometry_by_canvas[canvas]
        x = round(left + 60 * sx - canvas.canvasx(0))
        y = int(top + 32.5 * sy - canvas.canvasy(0))
        with patch("app.messagebox.showinfo") as info, patch.object(app, "choose_split_side") as dialog:
            canvas.event_generate("<ButtonPress-3>", x=x, y=y, time=1000)
            canvas.event_generate("<ButtonRelease-3>", x=x, y=y, time=1010)
            canvas.event_generate("<ButtonPress-3>", x=x, y=y, time=1100)
            canvas.event_generate("<ButtonRelease-3>", x=x, y=y, time=1110)
        info.assert_called_once()
        dialog.assert_not_called()
        self.assertEqual(app.manual_splits, {33})
        self.assertEqual(app.undo_stack, [])

    def test_click_outside_image_selects_nearest_row_or_clears(self):
        for orientation in (1, 6):
            app = self.make_app(orientation)
            for side in ("left", "right"):
                canvas = getattr(app, side)
                for button in (1, 3):
                    with self.subTest(orientation=orientation, side=side, button=button):
                        left, top, sx, sy = app.geometry_by_canvas[canvas]
                        width, height = app.result.original.size
                        x = round(left + width * sx / 2 - canvas.canvasx(0))
                        edge = top + height * sy - canvas.canvasy(0)
                        for distance in (1, 9):
                            y = round(edge + distance)
                            canvas.event_generate(f"<ButtonPress-{button}>", x=x, y=y)
                            canvas.event_generate(f"<ButtonRelease-{button}>", x=x, y=y)
                            app.update()
                            row = row_at_point(app.result, width / 2, height - 1e-9, orientation)
                            self.assertEqual(app.selected_ranges(), [(row, row + 1)])
                        y = ceil(edge + 10)
                        canvas.event_generate(f"<ButtonPress-{button}>", x=x, y=y)
                        canvas.event_generate(f"<ButtonRelease-{button}>", x=x, y=y)
                        app.update()
                        self.assertEqual(app.selected_ranges(), [])
                        self.assertFalse(app.left.find_withtag("selection"))
                        self.assertFalse(app.right.find_withtag("selection"))
                        self.assertEqual(str(app.align_selection_button["state"]), "disabled")

    def test_ctrl_a_selects_image_but_does_not_override_text_fields(self):
        app = self.make_app(6)
        app.focus_force()
        app.update()
        app.event_generate("<Control-KeyPress-a>")
        app.update()
        self.assertEqual(app.selected_ranges(), [(0, app.result.pixels.shape[0])])
        self.assertEqual(app.variant.get(), "manual")
        self.assertTrue(app.left.find_withtag("selection"))
        self.assertTrue(app.right.find_withtag("selection"))
        app.set_selection_ranges([(10, 11)], 10)
        app.sync_selection()
        app.offset_input.focus_force()
        app.update()
        app.offset_input.event_generate("<Control-KeyPress-a>")
        app.update()
        self.assertEqual(app.selected_ranges(), [(10, 11)])
        app.focus_force()
        app.update()
        app.set_busy(True)
        app.event_generate("<Control-KeyPress-a>")
        app.update()
        self.assertEqual(app.selected_ranges(), [(10, 11)])

    def test_outside_clicks_cover_edges_corners_and_zoom_levels(self):
        for orientation in (1, 6):
            app = self.make_app(orientation)
            canvas = app.right
            for zoom in (0.5, 2):
                app.zoom = zoom
                app.show_result()
                app.update()
                left, top, sx, sy = app.geometry_by_canvas[canvas]
                width, height = app.result.original.size
                x0, y0 = left - canvas.canvasx(0), top - canvas.canvasy(0)
                x1, y1 = x0 + width * sx, y0 + height * sy
                for x, y in (
                    (floor(x0 - 1), ceil((y0 + y1) / 2)),
                    (ceil(x1 + 1), ceil((y0 + y1) / 2)),
                    (ceil((x0 + x1) / 2), floor(y0 - 1)),
                    (ceil((x0 + x1) / 2), ceil(y1 + 1)),
                    (floor(x0 - 1), floor(y0 - 1)),
                    (ceil(x1 + 1), ceil(y1 + 1)),
                ):
                    with self.subTest(orientation=orientation, zoom=zoom, x=x, y=y):
                        canvas.event_generate("<ButtonPress-3>", x=x, y=y)
                        canvas.event_generate("<ButtonRelease-3>", x=x, y=y)
                        app.update()
                        image_x = max(0, min(width - 1e-9, (x - x0) / sx))
                        image_y = max(0, min(height - 1e-9, (y - y0) / sy))
                        row = row_at_point(app.result, image_x, image_y, orientation)
                        self.assertEqual(app.selected_ranges(), [(row, row + 1)])

    def test_right_selection_uses_scrolled_zoom_coordinates(self):
        app = self.make_app()
        app.zoom = 6
        app.show_result()
        canvas = app.right
        canvas.xview_moveto(0.2)
        canvas.yview_moveto(0.2)
        app.update()
        left, top, sx, sy = app.geometry_by_canvas[canvas]
        x = round(left + 60 * sx - canvas.canvasx(0))
        start = round(top + 30.5 * sy - canvas.canvasy(0))
        end = round(top + 50.5 * sy - canvas.canvasy(0))
        canvas.event_generate("<ButtonPress-3>", x=x, y=start)
        canvas.event_generate("<B3-Motion>", x=x, y=end, state=1024)
        canvas.event_generate("<ButtonRelease-3>", x=x, y=end)
        app.update()
        self.assertEqual((app.selection_start, app.selection_end), (30, 51))
        canvas.event_generate("<ButtonPress-1>", x=x, y=end, state=1)
        canvas.event_generate("<B1-Motion>", x=x, y=start, state=257)
        canvas.event_generate("<ButtonRelease-1>", x=x, y=start, state=1)
        app.update()
        self.assertEqual((app.selection_start, app.selection_end), (30, 51))

    def test_ctrl_click_toggles_disjoint_bands_and_drag_shifts_them(self):
        for orientation in (1, 6):
            with self.subTest(orientation=orientation):
                app = self.make_app(orientation)
                app.result.boundaries = [24, 48, 72]
                app.manual_boundaries, app.manual_shifts = [0, 24, 48, 72, 96], [0, 7, -3, 2]
                app.set_selection_ranges([(24, 48)], 24)
                app.refresh_bands()
                app.sync_selection()
                app.show_result()
                canvas = app.right
                before = np.array(app.manual_image)

                def point(row):
                    left, top, sx, sy = app.geometry_by_canvas[canvas]
                    x1, y1, x2, y2 = rows_box(app.result, row, row + 1, orientation)
                    return (round(left + (x1 + x2) / 2 * sx - canvas.canvasx(0)),
                            round(top + (y1 + y2) / 2 * sy - canvas.canvasy(0)))

                x, y = point(80)
                for expected in ([(24, 48), (72, 96)], [(24, 48)], [(24, 48), (72, 96)]):
                    canvas.event_generate("<ButtonPress-1>", x=x, y=y, state=4)
                    canvas.event_generate("<ButtonRelease-1>", x=x, y=y, state=4)
                    app.update()
                    self.assertEqual(app.selected_ranges(), expected)
                self.assertEqual(len(canvas.find_withtag("selection")), 2)
                x, y = point(35)
                dx, dy = (5, 0) if orientation == 1 else (0, 5)
                canvas.event_generate("<ButtonPress-1>", x=x, y=y)
                self.assertEqual(len(app.drag["items"]), 2)
                canvas.event_generate("<B1-Motion>", x=x + dx, y=y + dy, state=256)
                canvas.event_generate("<ButtonRelease-1>", x=x + dx, y=y + dy)
                self.wait_for(app, lambda: app.manual_shifts == [0, 12, -3, 7])
                expected_image = before.copy()
                for start, end in ((24, 48), (72, 96)):
                    x1, y1, x2, y2 = rows_box(app.result, start, end, orientation)
                    expected_image[y1:y2, x1:x2] = np.roll(
                        expected_image[y1:y2, x1:x2], 5, axis=1 if orientation == 1 else 0)
                np.testing.assert_array_equal(np.array(app.manual_image), expected_image)

    def test_ctrl_right_drag_toggles_ranges_and_can_clear_selection(self):
        app = self.make_app()
        canvas = app.right
        left, top, sx, sy = app.geometry_by_canvas[canvas]
        x = round(left + 60 * sx - canvas.canvasx(0))

        def y(row):
            return round(top + (row + 0.1) * sy - canvas.canvasy(0))

        def toggle(first, last):
            canvas.event_generate("<ButtonPress-3>", x=x, y=y(first), state=4)
            canvas.event_generate("<B3-Motion>", x=x, y=y(last), state=1028)
            canvas.event_generate("<ButtonRelease-3>", x=x, y=y(last), state=4)
            app.update()

        toggle(10, 20)
        self.assertEqual(app.selected_ranges(), [(10, 21), (32, 64)])
        toggle(40, 50)
        self.assertEqual(app.selected_ranges(), [(10, 21), (32, 40), (51, 64)])
        self.assertEqual(len(canvas.find_withtag("selection")), 3)
        toggle(10, 20)
        toggle(32, 39)
        toggle(51, 63)
        self.assertEqual(app.selected_ranges(), [])
        self.assertEqual(str(app.apply_button["state"]), "disabled")
        toggle(5, 6)
        self.assertEqual(app.selected_ranges(), [(5, 7)])
        self.assertEqual(str(app.apply_button["state"]), "normal")

    def test_auto_align_only_selected_disjoint_ranges(self):
        app = self.make_app()
        rng = np.random.default_rng(42)
        row = rng.integers(30, 200, (1024, 1), dtype=np.uint8)
        pixels = np.tile(row, (96, 1, 3))
        pixels[:32] = np.roll(pixels[:32], 5, axis=1)
        pixels[64:] = np.roll(pixels[64:], -7, axis=1)
        image = Image.fromarray(pixels)
        app.result = Result(image, image, image, [32, 64], [0, 0], False, pixels, b"")
        app.manual_image = image
        app.manual_shifts = [0, 0, 0]
        app.set_selection_ranges([(0, 32), (64, 96)], 64)
        app.sync_selection()
        app.show_result()
        app.align_selection_button.invoke()
        self.wait_for(app, lambda: not app.busy)
        self.assertEqual(app.manual_shifts, [-5, 0, 7])
        expected = pixels.copy()
        expected[:32] = np.roll(expected[:32], -5, axis=1)
        expected[64:] = np.roll(expected[64:], 7, axis=1)
        np.testing.assert_array_equal(np.array(app.manual_image), expected)
        self.assertIn("Wyrównano fragmenty: 2", app.status.get())

    def test_disjoint_selection_checks_limits_across_all_ranges(self):
        app = self.make_app()
        app.manual_shifts = [126, 0, -10]
        app.set_selection_ranges([(0, 32), (64, 96)], 64)
        app.sync_selection()
        self.assertEqual(app.shift_limits(app.band.current()), (-127, -9))
        app.offset.set("-8")
        with patch("app.messagebox.showerror") as error:
            app.apply_shift()
            self.assertTrue(error.called)
        self.assertEqual(app.manual_shifts, [126, 0, -10])

    def test_loaded_photo_selects_detected_bands_without_changing_auto_shifts(self):
        app = self.make_app()
        rng = np.random.default_rng(42)
        pixels = rng.integers(30, 200, (200, 128, 3), dtype=np.uint8)
        image = Image.fromarray(pixels, "YCbCr").convert("RGB")
        result = Result(image, image, image, [80], [5], False, pixels, b"")
        app.messages.put((result, None))
        app.check_worker()
        self.assertEqual(app.manual_boundaries, [0, 32, 64, 80, 96, 128, 160, 192, 200])
        self.assertEqual(app.manual_shifts, [0, 0, 0, 5, 5, 5, 5, 5])
        self.assertEqual(app.selectable_boundaries(), [0, 80, 200])
        self.assertEqual((app.selection_start, app.selection_end), (80, 200))
        self.assertEqual(app.segment_button.cget("text"), "Pasy: wykryte")
        style = ttk.Style(app)
        self.assertNotEqual(style.lookup(app.segment_button.cget("style"), "background"),
                            style.lookup("TButton", "background"))
        before = np.array(app.manual_image)
        app.offset.set("9")
        app.apply_shift()
        self.wait_for(app, lambda: app.manual_shifts[3] == 9)
        self.assertEqual(app.manual_boundaries, [0, 32, 64, 80, 96, 128, 160, 192, 200])
        self.assertEqual(app.manual_shifts, [0, 0, 0, 9, 9, 9, 9, 9])
        expected = before.copy()
        expected[80:] = np.roll(expected[80:], 4, axis=1)
        np.testing.assert_array_equal(np.array(app.manual_image), expected)

    def test_detected_mode_without_boundaries_selects_the_whole_image(self):
        app = self.make_app()
        pixels = np.full((200, 128, 3), 128, dtype=np.uint8)
        image = Image.fromarray(pixels)
        app.messages.put((Result(image, image, image, [], [], False, pixels, b""), None))
        app.check_worker()
        self.assertEqual(app.selectable_boundaries(), [0, 200])
        self.assertEqual(app.selected_ranges(), [(0, 200)])
        app.segment_button.invoke()
        self.assertEqual(app.selected_ranges(), [(0, 200)])
        self.assertEqual(app.selectable_boundaries(), [0, 32, 64, 96, 128, 160, 192, 200])

    def test_ctrl_z_undoes_disjoint_and_overlapping_edits_in_both_orientations(self):
        for orientation in (1, 6):
            with self.subTest(orientation=orientation):
                app = self.make_app(orientation)
                original = np.array(app.manual_image)
                original_boundaries = app.manual_boundaries.copy()
                original_shifts = app.manual_shifts.copy()
                app.set_selection_ranges([(0, 16), (64, 96)], 64)
                app.sync_selection()
                app.offset.set("2")
                app.apply_shift()
                self.wait_for(app, lambda: not app.busy)
                first = np.array(app.manual_image)
                first_boundaries = app.manual_boundaries.copy()
                first_shifts = app.manual_shifts.copy()
                app.set_selection_ranges([(12, 30)], 12)
                app.sync_selection()
                app.offset.set("3")
                app.apply_shift()
                self.wait_for(app, lambda: not app.busy)
                self.assertEqual(len(app.undo_stack), 2)
                self.assertEqual(str(app.undo_button["state"]), "normal")
                app.focus_force()
                app.update()
                app.event_generate("<Control-KeyPress-z>")
                self.wait_for(app, lambda: len(app.undo_stack) == 1 and not app.busy)
                np.testing.assert_array_equal(np.array(app.manual_image), first)
                self.assertEqual(app.manual_boundaries, first_boundaries)
                self.assertEqual(app.manual_shifts, first_shifts)
                app.undo_button.invoke()
                self.wait_for(app, lambda: not app.undo_stack and not app.busy)
                np.testing.assert_array_equal(np.array(app.manual_image), original)
                self.assertEqual(app.manual_boundaries, original_boundaries)
                self.assertEqual(app.manual_shifts, original_shifts)
                self.assertEqual(str(app.undo_button["state"]), "disabled")

    def test_undo_restores_automatic_alignment_without_changing_selection(self):
        app = self.make_app()
        rng = np.random.default_rng(42)
        row = rng.integers(30, 200, (1024, 1), dtype=np.uint8)
        pixels = np.tile(row, (96, 1, 3))
        pixels[:32] = np.roll(pixels[:32], 5, axis=1)
        pixels[64:] = np.roll(pixels[64:], -7, axis=1)
        image = Image.fromarray(pixels)
        app.result = Result(image, image, image, [32, 64], [0, 0], False, pixels, b"")
        app.manual_image = image
        app.manual_shifts = [0, 0, 0]
        app.set_selection_ranges([(0, 32), (64, 96)], 64)
        app.sync_selection()
        app.show_result()
        app.align_selection_button.invoke()
        self.wait_for(app, lambda: not app.busy)
        self.assertEqual(app.manual_shifts, [-5, 0, 7])
        app.undo()
        self.wait_for(app, lambda: not app.undo_stack and not app.busy)
        np.testing.assert_array_equal(np.array(app.manual_image), pixels)
        self.assertEqual(app.manual_shifts, [0, 0, 0])
        self.assertEqual(app.selected_ranges(), [(0, 32), (64, 96)])

    def test_failed_undo_keeps_image_and_history_for_retry(self):
        app = self.make_app()
        original = np.array(app.manual_image)
        app.offset.set("12")
        app.apply_shift()
        self.wait_for(app, lambda: not app.busy)
        edited = np.array(app.manual_image)
        with patch("app.shift_image_regions", side_effect=ValueError("test")):
            with patch("app.messagebox.showerror") as error:
                app.undo()
                self.wait_for(app, lambda: not app.busy)
                self.assertTrue(error.called)
        self.assertEqual(len(app.undo_stack), 1)
        np.testing.assert_array_equal(np.array(app.manual_image), edited)
        app.undo()
        self.wait_for(app, lambda: not app.undo_stack and not app.busy)
        np.testing.assert_array_equal(np.array(app.manual_image), original)

    def test_segment_mode_switch_selects_detected_or_small_bands(self):
        app = self.make_app()
        pixels = np.full((200, 128, 3), 128, dtype=np.uint8)
        image = Image.fromarray(pixels, "YCbCr").convert("RGB")
        result = Result(image, image, image, [80], [5], False, pixels, b"")
        app.messages.put((result, None))
        app.check_worker()
        self.assertEqual(app.selectable_boundaries(), [0, 80, 200])
        self.assertEqual(app.selected_ranges(), [(80, 200)])
        app.segment_button.invoke()
        self.assertEqual(app.segment_button.cget("text"), "Pasy: małe (32 px)")
        self.assertEqual(app.selectable_boundaries(), [0, 32, 64, 80, 96, 128, 160, 192, 200])
        self.assertEqual(app.selected_ranges(), [(80, 200)])
        app.segment_button.invoke()
        self.assertEqual(app.selectable_boundaries(), [0, 80, 200])
        self.assertEqual(app.selected_ranges(), [(80, 200)])
        app.band.current(1)
        app.select_band()
        self.assertEqual(app.selected_ranges(), [(80, 200)])
        app.offset.set("8")
        app.apply_shift()
        self.wait_for(app, lambda: not app.busy)
        self.assertEqual(app.manual_shifts, [0, 0, 0, 8, 8, 8, 8, 8])
        self.assertEqual(app.selectable_boundaries(), [0, 80, 200])
        app.undo()
        self.wait_for(app, lambda: not app.undo_stack and not app.busy)
        self.assertEqual(app.manual_shifts, [0, 0, 0, 5, 5, 5, 5, 5])
        app.segment_button.invoke()
        app.band.current(4)
        app.select_band()
        self.assertEqual(app.selected_ranges(), [(96, 128)])
        app.offset.set("9")
        app.apply_shift()
        self.wait_for(app, lambda: not app.busy)
        app.segment_button.invoke()
        self.assertEqual(app.selectable_boundaries(), [0, 80, 96, 128, 200])
        self.assertEqual(app.selected_ranges(), [(96, 128)])

    def test_ctrl_click_respects_selected_segment_mode(self):
        app = self.make_app()
        pixels = np.full((200, 128, 3), 128, dtype=np.uint8)
        image = Image.fromarray(pixels, "YCbCr").convert("RGB")
        app.messages.put((Result(image, image, image, [80], [0], False, pixels, b""), None))
        app.check_worker()
        canvas = app.right

        def click(row, state=0):
            left, top, sx, sy = app.geometry_by_canvas[canvas]
            x = round(left + 60 * sx - canvas.canvasx(0))
            y = round(top + (row + 0.1) * sy - canvas.canvasy(0))
            canvas.event_generate("<ButtonPress-1>", x=x, y=y, state=state)
            canvas.event_generate("<ButtonRelease-1>", x=x, y=y, state=state)
            app.update()

        click(20)
        self.assertEqual(app.selected_ranges(), [(0, 80)])
        click(120, 4)
        self.assertEqual(app.selected_ranges(), [(0, 200)])
        click(120, 4)
        self.assertEqual(app.selected_ranges(), [(0, 80)])
        app.segment_button.invoke()
        click(100, 4)
        self.assertEqual(app.selected_ranges(), [(0, 80), (96, 128)])

    def test_auto_align_in_detected_mode_treats_large_band_as_one(self):
        app = self.make_app()
        rng = np.random.default_rng(42)
        row = rng.integers(30, 200, (1024, 1), dtype=np.uint8)
        pixels = np.tile(row, (200, 1, 3))
        pixels[80:] = np.roll(pixels[80:], 5, axis=1)
        image = Image.fromarray(pixels)
        app.messages.put((Result(image, image, image, [80], [0], False, pixels, b""), None))
        app.check_worker()
        app.band.current(1)
        app.select_band()
        app.align_selection_button.invoke()
        self.wait_for(app, lambda: not app.busy)
        self.assertIn("Wyrównano fragmenty: 1", app.status.get())
        self.assertEqual(app.manual_shifts, [0, 0, 0, -5, -5, -5, -5, -5])
        expected = pixels.copy()
        expected[80:] = np.roll(expected[80:], -5, axis=1)
        np.testing.assert_array_equal(np.array(app.manual_image), expected)
        app.undo()
        self.wait_for(app, lambda: not app.undo_stack and not app.busy)
        np.testing.assert_array_equal(np.array(app.manual_image), pixels)

    def test_zoom_can_exceed_previous_eightfold_limit(self):
        app = self.make_app()
        app.change_zoom(16)
        self.assertGreater(app.zoom, 8)
        self.assertEqual(app.zoom, 16)
        self.assertEqual(app.preview_by_canvas[app.right].size, (2048, 1536))

    def test_large_zoom_renders_visible_region_and_tracks_navigation(self):
        app = self.make_app()
        canvas = app.right
        app.change_zoom(128)
        app.update()
        self.assertEqual(app.zoom, 128)
        self.assertEqual(app.zoom_text.get(), "12800%")
        self.assertLessEqual(app.preview_by_canvas[canvas].width, canvas.winfo_width() + 512)
        self.assertLessEqual(app.preview_by_canvas[canvas].height, canvas.winfo_height() + 512)
        before = app.preview_origin_by_canvas[canvas]
        canvas.xview_moveto(1)
        canvas.yview_moveto(1)
        app.update()
        self.assertGreater(app.preview_origin_by_canvas[canvas][0], before[0])
        self.assertGreater(app.preview_origin_by_canvas[canvas][1], before[1])
        left, top, sx, sy = app.geometry_by_canvas[canvas]
        x = round(left + 126 * sx - canvas.canvasx(0))
        y = round(top + 94 * sy - canvas.canvasy(0))
        canvas.event_generate("<ButtonPress-3>", x=x, y=y)
        canvas.event_generate("<ButtonRelease-3>", x=x, y=y)
        app.update()
        self.assertEqual(app.selected_ranges(), [(94, 95)])
        self.assertTrue(app.left.find_withtag("navigation"))
        canvas.event_generate("<ButtonPress-1>", x=x, y=y)
        self.assertIsNotNone(app.drag)
        canvas.event_generate("<B1-Motion>", x=x + 128, y=y, state=256)
        canvas.event_generate("<ButtonRelease-1>", x=x + 128, y=y)
        self.wait_for(app, lambda: app.manual_boundaries == [0, 32, 64, 94, 95, 96])
        self.assertEqual(app.manual_shifts[-2], -2)
        app.fit_zoom()
        self.assertEqual(app.preview_origin_by_canvas[canvas], (0, 0))

    def test_large_photo_zoom_stays_bounded_at_both_sides_and_updates_pixels(self):
        app = self.make_app()
        width, height = 3000, 2000
        pixels = np.zeros((height, width, 3), dtype=np.uint8)
        pixels[:, :width // 2] = (230, 20, 10)
        pixels[:, width // 2:] = (10, 30, 220)
        image = Image.fromarray(pixels)
        app.result = Result(image, image, image, [1000], [0], False, pixels, b"")
        app.manual_image = image
        app.manual_boundaries, app.manual_shifts = [0, 1000, 2000], [0, 0]
        app.manual_grid = []
        app.orientation = 1
        app.set_selection_ranges([(0, 1000)], 0)
        app.refresh_bands()
        app.sync_selection()
        app.show_result()
        for zoomed, overview in ((app.right, app.left), (app.left, app.right)):
            with self.subTest(zoomed=zoomed):
                app.fit_zoom()
                zoomed.event_generate("<MouseWheel>", x=zoomed.winfo_width() // 2,
                                      y=zoomed.winfo_height() // 2, delta=120)
                app.change_zoom(128)
                app.update()
                self.assertEqual(app.zoom, 128)
                for position, expected in ((0, (230, 20, 10)), (1, (10, 30, 220))):
                    zoomed.xview_moveto(position)
                    zoomed.yview_moveto(position)
                    app.update()
                    preview = app.preview_by_canvas[zoomed]
                    self.assertLessEqual(preview.width, zoomed.winfo_width() + 512)
                    self.assertLessEqual(preview.height, zoomed.winfo_height() + 512)
                    self.assertEqual(preview.getpixel((preview.width // 2, preview.height // 2)), expected)
                    self.assertTrue(overview.find_withtag("navigation"))
                before = app.preview_origin_by_canvas[zoomed]
                x1, y1, x2, y2 = overview.coords("navigation")
                x = round((x1 + x2) / 2 - overview.canvasx(0))
                y = round((y1 + y2) / 2 - overview.canvasy(0))
                overview.event_generate("<ButtonPress-1>", x=x, y=y)
                self.assertIsNotNone(app.navigation_drag)
                overview.event_generate("<B1-Motion>", x=x - 20, y=y - 20, state=256)
                overview.event_generate("<ButtonRelease-1>", x=x - 20, y=y - 20)
                app.update()
                self.assertLess(app.preview_origin_by_canvas[zoomed][0], before[0])
                self.assertLess(app.preview_origin_by_canvas[zoomed][1], before[1])
                app.change_zoom(2)
                self.assertEqual(app.zoom, 128)

    def test_zoom_navigation_tracks_scroll_and_drag_on_both_sides(self):
        app = self.make_app()
        for zoomed, overview in ((app.right, app.left), (app.left, app.right)):
            with self.subTest(zoomed=zoomed):
                zoomed.event_generate("<MouseWheel>", x=zoomed.winfo_width() // 2,
                                      y=zoomed.winfo_height() // 2, delta=120)
                app.change_zoom(8)
                app.update()
                self.assertIs(app.zoom_canvas, zoomed)
                self.assertEqual(app.preview_by_canvas[overview].size, app.result.original.size)
                self.assertGreater(app.preview_by_canvas[zoomed].width, overview.winfo_width())
                self.assertFalse(zoomed.find_withtag("navigation"))
                self.assertEqual(len(overview.find_withtag("navigation")), 1)

                zoomed.xview_moveto(0.1)
                zoomed.yview_moveto(0.1)
                app.update()
                left, top, sx, sy = app.geometry_by_canvas[zoomed]
                ox, oy, osx, osy = app.geometry_by_canvas[overview]
                x1, y1, x2, y2 = overview.coords("navigation")
                self.assertAlmostEqual(x1, ox + max(0, (zoomed.canvasx(0) - left) / sx) * osx,
                                       delta=1)
                self.assertAlmostEqual(y1, oy + max(0, (zoomed.canvasy(0) - top) / sy) * osy,
                                       delta=1)
                self.assertAlmostEqual(x2, ox + min(app.result.original.width,
                                       (zoomed.canvasx(zoomed.winfo_width()) - left) / sx) * osx,
                                       delta=1)
                self.assertAlmostEqual(y2, oy + min(app.result.original.height,
                                       (zoomed.canvasy(zoomed.winfo_height()) - top) / sy) * osy,
                                       delta=1)
                before_x, before_y = zoomed.canvasx(0), zoomed.canvasy(0)
                x, y = round((x1 + x2) / 2), round(y1)
                overview.event_generate("<ButtonPress-1>", x=x, y=y)
                self.assertIsNotNone(app.navigation_drag)
                overview.event_generate("<B1-Motion>", x=x + 15, y=y + 12, state=256)
                overview.event_generate("<ButtonRelease-1>", x=x + 15, y=y + 12)
                app.update()
                self.assertIsNone(app.navigation_drag)
                self.assertGreater(zoomed.canvasx(0), before_x)
                self.assertGreater(zoomed.canvasy(0), before_y)
                self.assertNotEqual(overview.coords("navigation"), [x1, y1, x2, y2])
                app.fit_zoom()
                app.update()
                self.assertFalse(overview.find_withtag("navigation"))

    def test_wheel_switches_zoomed_preview_and_preserves_editing(self):
        app = self.make_app(orientation=6)
        app.change_zoom(8)
        app.update()
        self.assertTrue(app.left.find_withtag("navigation"))
        app.left.event_generate("<MouseWheel>", x=app.left.winfo_width() // 2,
                                y=app.left.winfo_height() // 2, delta=120)
        app.update()
        self.assertIs(app.zoom_canvas, app.left)
        self.assertFalse(app.left.find_withtag("navigation"))
        self.assertTrue(app.right.find_withtag("navigation"))
        self.assertEqual(app.preview_by_canvas[app.right].size, app.result.original.size)
        app.right.xview_moveto(1)
        app.update()
        self.assertEqual(app.right.xview(), (0.0, 1.0))

    def test_drag_inside_navigation_frame_moves_zoom_without_editing(self):
        app = self.make_app()
        for zoomed, overview in ((app.right, app.left), (app.left, app.right)):
            with self.subTest(zoomed=zoomed):
                app.fit_zoom()
                zoomed.event_generate("<MouseWheel>", x=zoomed.winfo_width() // 2,
                                      y=zoomed.winfo_height() // 2, delta=120)
                app.change_zoom(8)
                zoomed.xview_moveto(0.1)
                zoomed.yview_moveto(0.1)
                app.update()
                x1, y1, x2, y2 = overview.coords("navigation")
                x = round((x1 + x2) / 2 - overview.canvasx(0))
                y = round((y1 + y2) / 2 - overview.canvasy(0))
                before_view = (zoomed.canvasx(0), zoomed.canvasy(0))
                before_selection = app.selected_ranges()
                before_shifts = app.manual_shifts.copy()
                overview.event_generate("<ButtonPress-1>", x=x, y=y)
                self.assertIsNotNone(app.navigation_drag)
                self.assertIsNone(app.drag)
                overview.event_generate("<B1-Motion>", x=x + 15, y=y + 12, state=256)
                overview.event_generate("<ButtonRelease-1>", x=x + 15, y=y + 12)
                app.update()
                self.assertIsNone(app.navigation_drag)
                self.assertGreater(zoomed.canvasx(0), before_view[0])
                self.assertGreater(zoomed.canvasy(0), before_view[1])
                self.assertEqual(app.selected_ranges(), before_selection)
                self.assertEqual(app.manual_shifts, before_shifts)

    def test_selection_gestures_still_work_inside_navigation_frame(self):
        app = self.make_app()
        app.change_zoom(10)
        app.right.xview_moveto(0.1)
        app.right.yview_moveto(0.1)
        app.update()
        x1, y1, x2, y2 = app.left.coords("navigation")
        x = round((x1 + x2) / 2 - app.left.canvasx(0))
        y = round((y1 + y2) / 2 - app.left.canvasy(0))

        app.left.event_generate("<ButtonPress-1>", x=x, y=y, state=1)
        self.assertIsNone(app.navigation_drag)
        self.assertIsNotNone(app.selection_drag)
        app.left.event_generate("<ButtonRelease-1>", x=x, y=y, state=1)
        app.left.event_generate("<ButtonPress-3>", x=x, y=y)
        self.assertIsNone(app.navigation_drag)
        self.assertIsNotNone(app.selection_drag)
        app.left.event_generate("<ButtonRelease-3>", x=x, y=y)
        app.left.event_generate("<ButtonPress-1>", x=x, y=y, state=4)
        self.assertIsNone(app.navigation_drag)
        app.left.event_generate("<ButtonRelease-1>", x=x, y=y, state=4)

    def test_reference_can_be_selected_after_opening_an_unreadable_image(self):
        try:
            app = App(language="pl")
        except tk.TclError as error:
            self.skipTest(f"Interfejs graficzny niedostępny: {error}")
        self.addCleanup(app.destroy)
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "damaged.jpg"
            reference = Path(directory) / "reference.jpg"
            Image.new("RGB", (48, 32), (100, 120, 140)).save(source)
            Image.new("RGB", (48, 32)).save(reference)
            data = bytearray(source.read_bytes())
            data[:2] = b"\x00\x00"
            source.write_bytes(data)
            with patch("app.filedialog.askopenfilename", side_effect=[str(source), str(reference)]):
                with patch("app.messagebox.showerror") as error:
                    app.open_file()
                    self.wait_for(app, lambda: not app.busy)
                    self.assertTrue(error.called)
                    app.choose_reference()
                    self.wait_for(app, lambda: not app.busy)
                    self.assertIsNotNone(app.result)
                    self.assertFalse(app.result.original_available)
                    self.assertIn("niedostępny", app.original_title.get())
                    self.assertIn(reference.name, app.reference_info.get())
                    app.clear_reference()
                    self.wait_for(app, lambda: not app.busy)
                    self.assertIsNone(app.reference)
                    self.assertIsNone(app.result)

    def test_save_defaults_to_source_jpeg_and_preserves_existing_files(self):
        app = self.make_app()
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "photo.jpeg"
            source.write_bytes(b"original")
            output = Path(directory) / "photo_rekonstrukcja.jpeg"
            app.files = [source]
            with patch("app.filedialog.asksaveasfilename", return_value=str(output)) as dialog:
                app.save()
            self.assertEqual(dialog.call_args.kwargs["initialfile"], output.name)
            self.assertEqual(dialog.call_args.kwargs["defaultextension"], ".jpeg")
            with Image.open(output) as image:
                self.assertEqual(image.format, "JPEG")
                self.assertEqual(image.size, app.manual_image.size)
            before = output.read_bytes()
            with patch("app.filedialog.asksaveasfilename", return_value=str(output)):
                with patch("app.messagebox.showerror") as error:
                    app.save()
                    self.assertTrue(error.called)
            self.assertEqual(output.read_bytes(), before)
            self.assertEqual(source.read_bytes(), b"original")
            png = Path(directory) / "photo.png"
            with patch("app.filedialog.asksaveasfilename", return_value=str(png)):
                app.save()
            with Image.open(png) as image:
                self.assertEqual(image.format, "PNG")

    def test_batch_form_validates_folders_and_processes_a_jpeg(self):
        app = self.make_app()
        app.run_batch()
        self.assertTrue(app.batch_auto_align.get())
        self.assertFalse(app.batch_advanced.get())
        self.assertFalse(app.batch_sensitive_detection.get())
        self.assertEqual(app.batch_align_check.cget("text"), "Wyrównaj automatycznie wykryte pasy")
        self.assertEqual(app.batch_advanced_check.cget("text"), "Rekonstrukcja eksperymentalna")
        self.assertEqual(app.batch_sensitive_detection_check.cget("text"),
                         "Czułe wykrywanie pasów (eksperymentalne)")
        self.assertIn("istniejące pliki wynikowe są domyślnie pomijane",
                      app.batch_output_note.cget("text"))
        app.language_choice.set("English")
        app.change_language()
        self.assertEqual(app.batch_align_check.cget("text"), "Align automatically detected bands")
        self.assertEqual(app.batch_advanced_check.cget("text"), "Experimental reconstruction")
        self.assertEqual(app.batch_sensitive_detection_check.cget("text"),
                         "More sensitive band detection (experimental)")
        self.assertEqual(
            app.batch_output_note.cget("text"),
            "Images without detected bands are copied unchanged; existing output files are skipped by default.")
        app.language_choice.set("Polski")
        app.change_language()
        with patch("app.messagebox.showerror") as error:
            app.start_batch()
            self.assertTrue(error.called)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / "source", root / "output"
            source.mkdir()
            output.mkdir()
            app.batch_source.set(str(root / "missing"))
            app.batch_destination.set(str(output))
            with patch("app.messagebox.showerror") as error:
                app.start_batch()
                self.assertTrue(error.called)
            pixels = np.zeros((64, 64, 3), dtype=np.uint8)
            pixels[:32] = (220, 20, 20)
            pixels[32:] = (20, 20, 220)
            photo = source / "photo.jpg"
            Image.fromarray(pixels).save(photo)
            original = photo.read_bytes()
            app.batch_source.set(str(source))
            app.batch_start_button.invoke()
            self.wait_for(app, lambda: not app.busy)
            self.assertEqual(float(app.batch_progress["value"]), 1)
            self.assertEqual(float(app.batch_progress["maximum"]), 1)
            self.assertIn("zapisano lub przeniesiono: 1", app.batch_progress_text.get())
            with Image.open(output / "photo_auto.jpg") as image:
                self.assertEqual(image.format, "JPEG")
            self.assertEqual(photo.read_bytes(), original)
            self.assertEqual(len(list(output.glob("*.csv"))), 1)
            app.close_batch()
            app.run_batch()
            self.assertEqual(app.batch_source.get(), str(source))
            self.assertEqual(app.batch_destination.get(), str(output))
            existing_output = (output / "photo_auto.jpg").read_bytes()
            with patch.object(app, "choose_batch_conflict", return_value=None) as confirm, \
                    patch("app.batch_repair") as process:
                app.batch_start_button.invoke()
            confirm.assert_called_once_with(1)
            process.assert_not_called()
            with patch.object(app, "choose_batch_conflict", return_value="skip") as confirm, \
                    patch("batch.repair") as skipped_repair:
                app.batch_start_button.invoke()
                self.wait_for(app, lambda: not app.busy)
            confirm.assert_called_once_with(1)
            skipped_repair.assert_not_called()
            self.assertIn("pominięto: 1", app.batch_progress_text.get())
            self.assertEqual((output / "photo_auto.jpg").read_bytes(), existing_output)
            with patch.object(app, "choose_batch_conflict", return_value="keep") as confirm, \
                    patch("app.batch_repair", wraps=batch_repair) as process:
                app.batch_start_button.invoke()
                self.wait_for(app, lambda: not app.busy)
            confirm.assert_called_once_with(1)
            self.assertTrue(process.call_args.kwargs["keep_existing"])
            self.assertEqual((output / "photo_auto.jpg").read_bytes(), existing_output)
            self.assertTrue((output / "photo_auto (1).jpg").is_file())
            with patch.object(app, "choose_batch_conflict", return_value="replace") as confirm, \
                    patch("app.batch_repair", wraps=batch_repair) as process:
                app.batch_start_button.invoke()
                self.wait_for(app, lambda: not app.busy)
            confirm.assert_called_once_with(1)
            process.assert_called_once()
            self.assertTrue(process.call_args.kwargs["overwrite_existing"])
            self.assertIn("zapisano lub przeniesiono: 1", app.batch_progress_text.get())
            app.close_batch()

    def test_batch_conflict_dialog_offers_localized_choices(self):
        app = self.make_app()
        app.run_batch()
        for language, labels in (("pl", ["Zamień", "Pomiń", "Zachowaj", "Anuluj"]),
                                 ("en", ["Replace", "Skip", "Keep both", "Cancel"])):
            app.language = language
            observed = []

            def choose_keep():
                dialog = next(widget for widget in app.batch_window.winfo_children()
                              if isinstance(widget, tk.Toplevel))
                buttons = dialog.winfo_children()[0].winfo_children()[-1].winfo_children()
                observed.extend(button.cget("text") for button in buttons)
                buttons[2].invoke()

            app.after(10, choose_keep)
            self.assertEqual(app.choose_batch_conflict(1), "keep")
            self.assertEqual(observed, labels)
            self.assertEqual(app.grab_current(), app.batch_window)
        app.close_batch()

    def test_batch_form_optional_alignment_applies_and_locks_option(self):
        app = self.make_app()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / "source", root / "output"
            source.mkdir()
            output.mkdir()
            Image.new("RGB", (32, 32)).save(source / "photo.jpg")
            rng = np.random.default_rng(42)
            row = rng.integers(30, 200, (1024, 1), dtype=np.uint8)
            pixels = np.tile(row, (64, 1, 3))
            pixels[32:] = np.roll(pixels[32:], 40, axis=1)
            image = Image.fromarray(pixels)
            result = Result(image, image, image, [32], [0], False, pixels, b"")
            app.run_batch()
            app.batch_source.set(str(source))
            app.batch_destination.set(str(output))
            app.batch_align_check.invoke()
            self.assertFalse(app.batch_auto_align.get())
            app.batch_align_check.invoke()
            self.assertTrue(app.batch_auto_align.get())
            with patch("batch.repair", return_value=result):
                app.batch_start_button.invoke()
                self.assertEqual(str(app.batch_align_check["state"]), "disabled")
                self.assertEqual(str(app.batch_advanced_check["state"]), "disabled")
                self.wait_for(app, lambda: not app.busy)
            self.assertEqual(str(app.batch_align_check["state"]), "normal")
            self.assertEqual(str(app.batch_advanced_check["state"]), "normal")
            self.assertIn("dodatkowe wyrównanie: zmieniono 1",
                          app.batch_report_entries[0][3])
            with Image.open(output / "photo_auto.jpg") as saved:
                self.assertLess(float(np.abs(np.asarray(saved, dtype=np.int16)
                                             - np.tile(row, (64, 1, 3))).mean()), 10)
            app.close_batch()

    def test_batch_form_advanced_option_is_applied_and_locked(self):
        app = self.make_app()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / "source", root / "output"
            source.mkdir()
            output.mkdir()
            Image.new("RGB", (32, 32)).save(source / "photo.jpg")
            rng = np.random.default_rng(7)
            row = rng.integers(40, 210, (128, 3), dtype=np.uint8)
            pixels = np.tile(row, (64, 1, 1))
            pixels[24:32] = 255
            image = Image.fromarray(pixels)
            result = Result(image, image, image, [], [], False, pixels, b"")
            app.run_batch()
            self.assertFalse(app.batch_advanced.get())
            self.assertFalse(app.batch_sensitive_detection.get())
            app.batch_source.set(str(source))
            app.batch_destination.set(str(output))
            app.batch_advanced_check.invoke()
            app.batch_sensitive_detection_check.invoke()
            with patch("batch.repair", return_value=result) as process:
                app.batch_start_button.invoke()
                self.assertEqual(str(app.batch_advanced_check["state"]), "disabled")
                self.assertEqual(str(app.batch_sensitive_detection_check["state"]), "disabled")
                self.wait_for(app, lambda: not app.busy)
            self.assertEqual(str(app.batch_advanced_check["state"]), "normal")
            self.assertEqual(str(app.batch_sensitive_detection_check["state"]), "normal")
            process.assert_called_once_with(
                source / "photo.jpg", band_orientation="auto", sensitive_detection=True)
            self.assertEqual(app.batch_report_entries[0][1], "zapisano z ostrzeżeniem")
            self.assertIn("interpolowane wiersze 8", app.batch_report_entries[0][3])
            self.assertTrue((output / "photo_auto.jpg").is_file())
            app.close_batch()

    def test_batch_stop_waits_for_current_file_and_restores_controls(self):
        app = self.make_app()
        started, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / "source", root / "output"
            source.mkdir()
            output.mkdir()
            for name in ("first.jpg", "second.jpg"):
                Image.new("RGB", (32, 32)).save(source / name)
            image = Image.new("RGB", (32, 32), "red")
            result = Result(image, image, image, [16], [0], False,
                            np.zeros((32, 32, 3), dtype=np.uint8), b"")

            def slow_repair(_path):
                started.set()
                if not release.wait(10):
                    raise TimeoutError("Test did not release the repair")
                return result

            app.run_batch()
            app.batch_source.set(str(source))
            app.batch_destination.set(str(output))
            app.batch_align_check.invoke()
            app.batch_advanced_check.invoke()
            with patch("batch.repair", side_effect=slow_repair) as process, \
                    patch.object(app, "destroy") as destroy:
                try:
                    app.batch_start_button.invoke()
                    self.wait_for(app, started.is_set)
                    self.assertEqual(str(app.batch_align_check["state"]), "disabled")
                    self.assertEqual(str(app.batch_advanced_check["state"]), "disabled")
                    app.close_batch()
                    self.assertTrue(app.batch_window.winfo_exists())
                    self.assertTrue(app.batch_stop_event.is_set())
                    self.assertIn("Zatrzymywanie", app.batch_progress_text.get())
                    app.close_app()
                    destroy.assert_not_called()
                finally:
                    release.set()
                self.wait_for(app, lambda: not app.busy)
                self.assertEqual(process.call_count, 1)
                destroy.assert_called_once()
            self.assertIn("Naprawa zatrzymana", app.batch_progress_text.get())
            self.assertEqual(float(app.batch_progress["value"]), 1)
            self.assertEqual(str(app.batch_start_button["state"]), "normal")
            self.assertEqual(str(app.batch_align_check["state"]), "normal")
            self.assertEqual(str(app.batch_advanced_check["state"]), "normal")
            self.assertTrue((output / "first_auto.jpg").is_file())
            self.assertFalse((output / "second_auto.jpg").exists())
            with next(output.glob("*.csv")).open(encoding="utf-8-sig", newline="") as stream:
                self.assertEqual([row["status"] for row in csv.DictReader(stream)],
                                 ["zapisano", "nie przetworzono", "przerwano"])
            self.assertIn(("second.jpg", "nie przetworzono"),
                          [entry[:2] for entry in app.batch_report_entries])
            app.close_batch()

    def test_batch_report_displays_per_file_status_details_and_filter(self):
        app = self.make_app()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / "source", root / "output"
            source.mkdir()
            output.mkdir()
            pixels = np.zeros((64, 64, 3), dtype=np.uint8)
            pixels[:32] = (220, 20, 20)
            pixels[32:] = (20, 20, 220)
            Image.fromarray(pixels).save(source / "=saved.jpg")
            Image.fromarray(pixels).save(source / "warning.jpg")
            Image.new("RGB", (64, 64)).save(source / "intact.jpg")
            Image.new("RGB", (64, 64)).save(source / "intact_warning.jpg")
            (source / "broken.jpg").write_bytes(b"not a JPEG")
            app.run_batch()
            app.batch_source.set(str(source))
            app.batch_destination.set(str(output))
            def repair_with_warning(path):
                result = repair(path)
                if path.name in ("warning.jpg", "intact_warning.jpg"):
                    result.dc_error = "Ograniczenie dekodowania"
                return result

            with patch("batch.repair", side_effect=repair_with_warning):
                app.batch_start_button.invoke()
                self.wait_for(app, lambda: not app.busy)
            self.assertEqual(str(app.batch_report_button["state"]), "normal")
            app.batch_report_button.invoke()
            app.update()
            report_window = next(widget for widget in app.batch_window.winfo_children()
                                 if isinstance(widget, tk.Toplevel))

            def descendants(widget):
                for child in widget.winfo_children():
                    yield child
                    yield from descendants(child)

            widgets = list(descendants(report_window))
            table = next(widget for widget in widgets if isinstance(widget, ttk.Treeview))
            details = next(widget for widget in widgets if isinstance(widget, tk.Text))
            filter_button = next(widget for widget in widgets if isinstance(widget, ttk.Checkbutton))
            rows = {table.item(item, "values")[0]: (item, table.item(item, "values"))
                    for item in table.get_children()}
            self.assertEqual(rows["=saved.jpg"][1][1], "zapisano")
            self.assertEqual(rows["intact.jpg"][1][1], "przeniesiono")
            self.assertEqual(rows["intact_warning.jpg"][1][1], "przeniesiono z ostrzeżeniem")
            self.assertEqual(rows["broken.jpg"][1][1], "błąd")
            self.assertEqual(rows["warning.jpg"][1][1], "zapisano z ostrzeżeniem")
            self.assertIn("Ograniczenie dekodowania", rows["warning.jpg"][1][3])
            table.selection_set(rows["broken.jpg"][0])
            app.update()
            self.assertIn("broken.jpg", details.get("1.0", "end"))
            self.assertIn(rows["broken.jpg"][1][3], details.get("1.0", "end"))
            filter_button.invoke()
            remaining = [table.item(item, "values")[0] for item in table.get_children()]
            self.assertEqual(set(remaining), {"broken.jpg", "warning.jpg", "intact_warning.jpg"})
            app.close_batch()
            app.run_batch()
            self.assertEqual(str(app.batch_report_button["state"]), "normal")
            app.close_batch()

    def test_english_batch_report_and_problem_filter(self):
        app = self.make_app()
        app.language_choice.set("English")
        app.language_selector.event_generate("<<ComboboxSelected>>")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / "source", root / "output"
            source.mkdir()
            output.mkdir()
            for name in ("saved.jpg", "skipped.jpg"):
                Image.new("RGB", (32, 32)).save(source / name)
            pixels = np.zeros((32, 32, 3), dtype=np.uint8)
            image = Image.fromarray(pixels)
            results = [Result(image, image, image, [16], [0], False, pixels, b""),
                       Result(image, image, image, [], [], False, pixels, b"")]
            app.run_batch()
            self.assertEqual(app.batch_window.title(), "Automatic folder repair")
            self.assertEqual(app.batch_start_button.cget("text"), "Start")
            app.batch_source.set(str(source))
            app.batch_destination.set(str(output))
            with patch("batch.repair", side_effect=results):
                app.batch_start_button.invoke()
                self.wait_for(app, lambda: not app.busy)
            self.assertEqual([entry[1] for entry in app.batch_report_entries], ["saved", "copied"])
            with app.batch_report_path.open(encoding="utf-8-sig", newline="") as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual(rows[1]["status"], "copied")
            self.assertIn("no band boundaries detected", rows[1]["details"])
            app.batch_report_button.invoke()
            app.update()
            report_window = next(widget for widget in app.batch_window.winfo_children()
                                 if isinstance(widget, tk.Toplevel))

            def descendants(widget):
                for child in widget.winfo_children():
                    yield child
                    yield from descendants(child)

            widgets = list(descendants(report_window))
            table = next(widget for widget in widgets if isinstance(widget, ttk.Treeview))
            filter_button = next(widget for widget in widgets if isinstance(widget, ttk.Checkbutton))
            self.assertEqual(table.heading("file")["text"], "File")
            filter_button.invoke()
            self.assertEqual([table.item(item, "values")[0] for item in table.get_children()], [])
            app.close_batch()
            app.language_choice.set("Polski")
            app.language_selector.event_generate("<<ComboboxSelected>>")
            self.assertIn("Naprawa zakończona", app.status.get())
            app.language_choice.set("English")
            app.language_selector.event_generate("<<ComboboxSelected>>")
            self.assertIn("Repair complete", app.status.get())

    def test_batch_unexpected_error_is_visible_and_controls_reenabled(self):
        app = self.make_app()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / "source", root / "output"
            source.mkdir()
            output.mkdir()
            Image.new("RGB", (32, 32)).save(source / "photo.jpg")
            app.run_batch()
            app.batch_source.set(str(source))
            app.batch_destination.set(str(output))
            with patch("batch.repair", side_effect=RuntimeError("test error")):
                with patch("app.messagebox.showerror") as error:
                    app.batch_start_button.invoke()
                    self.wait_for(app, lambda: not app.busy)
                    error.assert_called_once()
            self.assertIn("RuntimeError: test error", app.batch_progress_text.get())
            self.assertEqual(str(app.batch_start_button["state"]), "normal")
            self.assertEqual(str(app.batch_align_check["state"]), "normal")
            self.assertEqual(str(app.batch_advanced_check["state"]), "normal")
            app.close_batch()

    def test_batch_unexpected_error_keeps_completed_report_entries(self):
        app = self.make_app()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / "source", root / "output"
            source.mkdir()
            output.mkdir()
            for name in ("first.jpg", "second.jpg"):
                Image.new("RGB", (32, 32)).save(source / name)
            image = Image.new("RGB", (32, 32), "red")
            result = Result(image, image, image, [16], [0], False,
                            np.zeros((32, 32, 3), dtype=np.uint8), b"")
            app.run_batch()
            app.batch_source.set(str(source))
            app.batch_destination.set(str(output))
            with patch("batch.repair", side_effect=[result, RuntimeError("test error")]):
                with patch("app.messagebox.showerror") as error:
                    app.batch_start_button.invoke()
                    self.wait_for(app, lambda: not app.busy)
                    error.assert_called_once()
            self.assertEqual(str(app.batch_report_button["state"]), "normal")
            self.assertEqual(app.batch_report_entries[0][:2], ("first.jpg", "zapisano"))
            app.batch_report_button.invoke()
            app.update()
            self.assertTrue(any(isinstance(widget, tk.Toplevel)
                                for widget in app.batch_window.winfo_children()))
            app.close_batch()

    def wait_for(self, app, predicate):
        deadline = time.monotonic() + 10
        while not predicate() and time.monotonic() < deadline:
            app.update()
            time.sleep(0.01)
        self.assertTrue(predicate(), "Operacja interfejsu nie została ukończona.")


if __name__ == "__main__":
    unittest.main()
