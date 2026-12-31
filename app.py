import queue
import threading
import tkinter as tk
from bisect import bisect_right
from concurrent.futures import ThreadPoolExecutor
from math import ceil
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageChops, ImageTk

from batch import batch_repair, existing_batch_outputs
from repair import (AdvancedResult, Result, advanced_repair, align_ranges, image_orientation,
                    repair, save_jpeg, shift_segments)
from translations import EN, translate, translate_detail


def rows_box(result: Result, start: int, end: int, orientation: int) -> tuple[int, int, int, int]:
    height, width = result.pixels.shape[:2]
    def transform(x, y):
        return {
            1: (x, y), 2: (width - x, y), 3: (width - x, height - y),
            4: (x, height - y), 5: (y, x), 6: (height - y, x),
            7: (height - y, width - x), 8: (y, width - x),
        }[orientation]

    points = [transform(x, y) for x in (0, width) for y in (start, end)]
    return (min(x for x, _ in points), min(y for _, y in points),
            max(x for x, _ in points), max(y for _, y in points))


def row_at_point(result: Result, x: float, y: float, orientation: int) -> int | None:
    height, width = result.pixels.shape[:2]
    display_width, display_height = (width, height) if orientation <= 4 else (height, width)
    if not (0 <= x < display_width and 0 <= y < display_height):
        return None
    coordinate = int(y if orientation <= 4 else x)
    return height - 1 - coordinate if orientation in (3, 4, 6, 7) else coordinate


def drag_direction(orientation: int) -> tuple[str, int]:
    return {
        1: ("x", 1), 2: ("x", -1), 3: ("x", -1), 4: ("x", 1),
        5: ("y", 1), 6: ("y", 1), 7: ("y", -1), 8: ("y", -1),
    }[orientation]


def shift_image(image: Image.Image, box: tuple[int, int, int, int],
                axis: str, shift: int) -> Image.Image:
    return shift_images(image, [box], axis, shift)


def shift_images(image: Image.Image, boxes: list[tuple[int, int, int, int]],
                 axis: str, shift: int) -> Image.Image:
    return shift_image_regions(image, [(box, shift) for box in boxes], axis)


def shift_image_regions(image: Image.Image, regions: list[tuple[tuple[int, int, int, int], int]],
                        axis: str) -> Image.Image:
    result = image.copy()
    for box, shift in regions:
        band = image.crop(box)
        result.paste(ImageChops.offset(band, shift if axis == "x" else 0,
                                       shift if axis == "y" else 0), box)
    return result


def merge_ranges(ranges: list[tuple[int, int]]) -> list[tuple[int, int]]:
    merged = []
    for start, end in sorted(ranges):
        if start >= end:
            continue
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return merged


def toggle_range(ranges: list[tuple[int, int]], start: int, end: int) -> list[tuple[int, int]]:
    points = sorted({start, end, *(value for interval in ranges for value in interval)})
    return merge_ranges([(a, b) for a, b in zip(points, points[1:])
                         if any(first <= a < last for first, last in ranges) != (start <= a < end)])


def update_manual_references(references: list[tuple[int, int, int]],
                             ranges: list[tuple[int, int]], boundaries: list[int],
                             shifts: list[int]) -> list[tuple[int, int, int]]:
    points = sorted(set(boundaries) | {point for start, end in ranges for point in (start, end)}
                    | {point for start, end, _ in references for point in (start, end)})
    range_starts = [start for start, _ in ranges]
    reference_starts = [start for start, _, _ in references]
    updated = []
    for first, last in zip(points, points[1:]):
        index = bisect_right(range_starts, first) - 1
        if index >= 0 and first < ranges[index][1]:
            reference = shifts[bisect_right(boundaries, first) - 1]
        else:
            index = bisect_right(reference_starts, first) - 1
            if index < 0 or first >= references[index][1]:
                continue
            reference = references[index][2]
        if updated and updated[-1][1] == first and updated[-1][2] == reference:
            updated[-1] = (updated[-1][0], last, reference)
        else:
            updated.append((first, last, reference))
    return updated


def detected_boundaries(boundaries: list[int], shifts: list[int],
                        detected: list[int], grid: list[int]) -> list[int]:
    grid_points, detected_points = set(grid), set(detected)
    return [row for i, row in enumerate(boundaries)
            if i == 0 or i == len(boundaries) - 1 or row not in grid_points
            or row in detected_points or shifts[i - 1] != shifts[i]]


def align_whole_image(image: Image.Image, orientation: int, boundaries: list[int],
                      shifts: list[int], detected: list[int], grid: list[int],
                      references: tuple[tuple[int, int, int], ...],
                      merged: tuple[int, ...] = ()
                      ) -> tuple[Image.Image, list[int], list[int], int, int]:
    points = detected_boundaries(boundaries, shifts, detected, grid)
    point_shifts = [shifts[bisect_right(boundaries, start) - 1] for start in points[:-1]]
    output_image, output_boundaries, output_shifts, changed, skipped = align_ranges(
        image, orientation, points, point_shifts, [(0, points[-1])], points[1:-1],
        "context", 0, whole_image=True, manual_references=references, merged_boundaries=merged)
    expanded = sorted(set(output_boundaries) | set(grid))
    expanded_shifts = [output_shifts[bisect_right(output_boundaries, start) - 1]
                       for start in expanded[:-1]]
    return output_image, expanded, expanded_shifts, changed, skipped


class App(tk.Tk):
    def __init__(self, language="pl"):
        super().__init__()
        if language not in ("en", "pl"):
            raise ValueError("Unsupported language")
        self.language = language
        self._status_parts = ()
        self.title("JPEG Fixer - eksperymentalna rekonstrukcja")
        self.geometry("1280x820")
        self.minsize(800, 550)
        self.protocol("WM_DELETE_WINDOW", self.close_app)
        self.configure(background="#eef2f7")
        self.configure_styles()
        self.files: list[Path] = []
        self.reference: Path | None = None
        self.index = 0
        self.result: Result | None = None
        self.manual_image: Image.Image | None = None
        self.advanced_result: AdvancedResult | None = None
        self.advanced_executor: ThreadPoolExecutor | None = None
        self.advanced_job = None
        self.align_executor: ThreadPoolExecutor | None = None
        self.align_job = None
        self.manual_shifts: list[int] = []
        self.manual_boundaries: list[int] = []
        self.manual_grid: list[int] = []
        self.manual_splits: set[int] = set()
        self.manual_merges: set[int] = set()
        self.manual_references: list[tuple[int, int, int]] = []
        self.small_segments = False
        self.undo_stack: list[tuple[list[int], list[int], list[tuple[int, int, int]], set[int], set[int]]] = []
        self.selection_start = -1
        self.selection_end = -1
        self.extra_ranges: list[tuple[int, int]] = []
        self.anchor_row = -1
        self.messages: queue.Queue = queue.Queue()
        self.busy = False
        self.zoom = 1.0
        self.zoom_canvas = None
        self.navigation_drag = None
        self.pan_drag = None
        self.orientation = 1
        self.geometry_by_canvas = {}
        self.preview_by_canvas = {}
        self.preview_origin_by_canvas = {}
        self.preview_source_by_canvas = {}
        self.preview_scroll_jobs = {}
        self.preview_cache = {}
        self.drag = None
        self.drag_photo = None
        self.selection_drag = None
        self.split_menu: tk.Menu | None = None
        self.pending_split_popup = None
        self.batch_source = tk.StringVar(value="")
        self.batch_destination = tk.StringVar(value="")
        self.batch_auto_align = tk.BooleanVar(value=True)
        self.batch_advanced = tk.BooleanVar(value=False)
        self.batch_sensitive_detection = tk.BooleanVar(value=False)
        self.band_orientation = "auto"
        self.batch_band_orientation = "auto"
        self.auto_whole_manual = tk.BooleanVar(value=True)
        self.batch_window: tk.Toplevel | None = None
        self.batch_exit_requested = False
        self.batch_report_entries: list[tuple[str, str, str, str]] = []
        self.batch_report_path: Path | None = None

        toolbar = ttk.Frame(self, padding=(8, 8))
        toolbar.pack(fill="x")
        self.open_button = ttk.Button(toolbar, text="Otwórz zdjęcie", style="Primary.TButton", command=self.open_file)
        self.open_button.pack(side="left", padx=(0, 3))
        self.folder_button = ttk.Button(toolbar, text="Otwórz folder", command=self.open_folder)
        self.folder_button.pack(side="left", padx=3)
        navigation = ttk.Frame(toolbar, style="Navigation.TFrame", padding=(2, 2))
        navigation.pack(side="left", padx=(2, 4))
        self.previous_button = ttk.Button(navigation, text="◀", width=2, command=lambda: self.navigate(-1))
        self.previous_button.pack(side="left")
        self.navigation_text = tk.StringVar(value="0 / 0")
        ttk.Label(navigation, textvariable=self.navigation_text, style="Navigation.TLabel",
                  anchor="center").pack(side="left", padx=2)
        self.next_button = ttk.Button(navigation, text="▶", width=2, command=lambda: self.navigate(1))
        self.next_button.pack(side="left")
        self.batch_button = ttk.Button(toolbar, text="Napraw folder", command=self.run_batch)
        self.batch_button.pack(side="left", padx=3)
        self.save_button = ttk.Button(toolbar, text="Zapisz wynik", style="Accent.TButton", command=self.save)
        self.save_button.pack(side="right")
        self.language_choice = tk.StringVar(value="English" if language == "en" else "Polski")
        self.language_selector = ttk.Combobox(toolbar, textvariable=self.language_choice,
                                               values=("English", "Polski"), state="readonly", width=9)
        self.language_selector.pack(side="right", padx=3)
        self.language_selector.bind("<<ComboboxSelected>>", self.change_language)
        self.undo_button = ttk.Button(toolbar, text="Cofnij (Ctrl+Z)", command=self.undo)
        self.undo_button.pack(side="right", padx=3)

        self.name = tk.StringVar(value="Wybierz zdjęcie lub folder ze zdjęciami.")
        reference_bar = ttk.Frame(self, padding=(18, 0, 18, 7))
        reference_bar.pack(fill="x")
        self.reference_info = tk.StringVar(value="")
        self.clear_reference_button = ttk.Button(reference_bar, text="Usuń referencję", command=self.clear_reference)
        self.clear_reference_button.pack(side="right", padx=(5, 0))
        self.reference_button = ttk.Button(reference_bar, text="Wybierz referencję", command=self.choose_reference)
        self.reference_button.pack(side="right", padx=5)
        ttk.Label(reference_bar, textvariable=self.name, style="File.TLabel",
                  wraplength=300).pack(side="left", padx=(0, 12))
        ttk.Label(reference_bar, textvariable=self.reference_info, style="Muted.TLabel",
                  wraplength=400).pack(side="left", fill="x", expand=True)

        workspace = ttk.Frame(self, padding=(14, 0, 14, 0))
        workspace.pack(fill="both", expand=True)
        variants = ttk.Frame(workspace, style="Surface.TFrame", padding=(4, 4))
        variants.pack(fill="x", pady=(0, 8))
        self.variant = tk.StringVar(value="aligned")
        comparison = ttk.Frame(variants, style="Surface.TFrame")
        comparison.pack(side="left", anchor="n")
        ttk.Label(comparison, text="PORÓWNAJ WYNIK", style="SurfaceSection.TLabel").pack(anchor="w")
        variant_options = ttk.Frame(comparison, style="Surface.TFrame")
        variant_options.pack(anchor="w", pady=(2, 0))
        self.auto_variant = ttk.Radiobutton(variant_options, text="Automatyczna naprawa", value="aligned",
                                            variable=self.variant, command=self.show_result,
                                            style="Surface.TRadiobutton")
        self.auto_variant.grid(row=0, column=0, sticky="w", padx=(0, 2))
        self.manual_variant = ttk.Radiobutton(variant_options, text="Ręczne przesunięcia", value="manual",
                                              variable=self.variant, command=self.show_result,
                                              style="Surface.TRadiobutton")
        self.manual_variant.grid(row=0, column=1, sticky="w", padx=(0, 2))
        self.color_variant = ttk.Radiobutton(variant_options, text="Jasność i kolory", value="color",
                                             variable=self.variant, command=self.show_result,
                                             style="Surface.TRadiobutton")
        self.color_variant.grid(row=0, column=2, sticky="w", padx=(0, 2))
        self.advanced_variant = ttk.Radiobutton(variant_options, text="Eksperymentalna", value="advanced",
                                                variable=self.variant, command=self.select_advanced,
                                                style="Surface.TRadiobutton")
        self.advanced_variant.grid(row=0, column=3, sticky="w")

        alignment = ttk.Frame(variants, style="Surface.TFrame")
        alignment.pack(side="right", anchor="n", padx=(6, 0))
        ttk.Label(alignment, text="Wyrównanie — orientacja pasów", style="SurfaceSection.TLabel").grid(
            row=0, column=0, columnspan=2, sticky="w")
        self.orientation_selector = ttk.Combobox(alignment, state="readonly", width=13)
        self.orientation_selector.grid(row=0, column=2, sticky="e")
        self.orientation_selector.bind("<<ComboboxSelected>>", self.change_band_orientation)
        self.align_selection_button = ttk.Button(alignment, text="Wyrównaj zaznaczenie",
                                                  style="Alignment.TButton", command=self.auto_align)
        self.align_selection_button.grid(row=1, column=0, sticky="ew", padx=(0, 2), pady=(3, 0))
        self.align_all_button = ttk.Button(alignment, text="Wyrównaj całe zdjęcie",
                                           style="Alignment.Primary.TButton",
                                           command=lambda: self.auto_align(whole_image=True))
        self.align_all_button.grid(row=1, column=1, sticky="ew", pady=(3, 0))
        self.auto_whole_checkbox = ttk.Checkbutton(alignment, text="Auto", variable=self.auto_whole_manual,
                                                    style="Surface.TCheckbutton")
        self.auto_whole_checkbox.grid(row=1, column=2, sticky="nsw", padx=(2, 0), pady=(3, 0))

        previews = ttk.Frame(workspace)
        previews.pack(fill="both", expand=True)
        previews.columnconfigure((0, 1), weight=1, uniform="preview")
        previews.rowconfigure(1, weight=1)
        self.original_title = tk.StringVar(value="Oryginał — granice wykrytych pasów")
        ttk.Label(previews, textvariable=self.original_title, style="PreviewTitle.TLabel",
                  padding=(10, 6)).grid(row=0, column=0, sticky="ew", padx=(0, 3))
        ttk.Label(previews, text="Próba rekonstrukcji", style="PreviewTitle.TLabel",
                  padding=(10, 6)).grid(row=0, column=1, sticky="ew", padx=(3, 0))
        self.left = self.make_canvas(previews, 0)
        self.right = self.make_canvas(previews, 1)
        self.zoom_canvas = self.right
        previews.bind("<Configure>", self.schedule_preview)

        editor = ttk.Frame(self, padding=(18, 8, 18, 5))
        editor.pack(side="bottom", fill="x", before=workspace)
        manual = ttk.Frame(editor)
        manual.pack(fill="x")
        ttk.Label(manual, text="EDYCJA PASA", style="Section.TLabel").pack(side="left", padx=(0, 10))
        self.band = ttk.Combobox(manual, state="disabled", width=26)
        self.band.pack(side="left", padx=(0, 5))
        self.band.bind("<<ComboboxSelected>>", self.select_band)
        ttk.Label(manual, text="Przesunięcie (px)").pack(side="left", padx=(8, 0))
        self.offset = tk.StringVar(value="0")
        self.offset_input = ttk.Spinbox(manual, textvariable=self.offset, width=8)
        self.offset_input.pack(side="left", padx=5)
        self.apply_button = ttk.Button(manual, text="Zastosuj", command=self.apply_shift)
        self.apply_button.pack(side="left", padx=5)
        self.help_window = None
        self.help_button = ttk.Button(manual, text="Nawigacja - skróty", command=self.toggle_help)
        self.help_button.pack(side="right", padx=(8, 0))
        self.shift_slider = ttk.Scale(manual, from_=-1, to=1, command=self.slider_changed)
        self.shift_slider.pack(side="left", fill="x", expand=True, padx=(8, 0))

        self.bottom_bar = ttk.Frame(editor, padding=(0, 5, 0, 0))
        self.bottom_bar.pack(fill="x")
        self.bottom_bar.columnconfigure(1, weight=1)
        selection = ttk.Frame(self.bottom_bar)
        selection.grid(row=0, column=0, sticky="w")
        self.selection_controls = selection
        ttk.Label(selection, text="Zaznaczenie ±1 px", style="Strong.TLabel").pack(side="left", padx=(0, 5))
        self.top_add = ttk.Button(selection, text="Góra +", width=0, style="Compact.TButton",
                                  command=lambda: self.resize_selection("top", 1))
        self.top_remove = ttk.Button(selection, text="Góra −", width=0, style="Compact.TButton",
                                     command=lambda: self.resize_selection("top", -1))
        self.bottom_add = ttk.Button(selection, text="Dół +", width=0, style="Compact.TButton",
                                     command=lambda: self.resize_selection("bottom", 1))
        self.bottom_remove = ttk.Button(selection, text="Dół −", width=0, style="Compact.TButton",
                                        command=lambda: self.resize_selection("bottom", -1))
        for button in (self.top_add, self.top_remove, self.bottom_add, self.bottom_remove):
            button.pack(side="left", padx=2)
        self.segment_button = ttk.Button(selection, text="Pasy: wykryte",
                                         style="Primary.TButton", command=self.toggle_segments)
        self.segment_button.pack(side="left", padx=3)
        self.selection_text = tk.StringVar(value="Nie wybrano pasa.")
        self.selection_info_label = ttk.Label(self.bottom_bar, textvariable=self.selection_text, style="Muted.TLabel")
        self.selection_info_label.grid(row=0, column=1, sticky="w", padx=8)

        zoom_bar = ttk.Frame(self.bottom_bar)
        zoom_bar.grid(row=0, column=2, sticky="e")
        self.zoom_controls = zoom_bar
        ttk.Label(zoom_bar, text="Powiększenie", style="Strong.TLabel").pack(side="left", padx=(0, 5))
        self.zoom_out_button = ttk.Button(zoom_bar, text="−", width=2, style="Compact.TButton",
                                          command=lambda: self.change_zoom(1 / 1.25))
        self.zoom_out_button.pack(side="left", padx=2)
        self.zoom_in_button = ttk.Button(zoom_bar, text="+", width=2, style="Compact.TButton",
                                         command=lambda: self.change_zoom(1.25))
        self.zoom_in_button.pack(side="left", padx=2)
        self.zoom_fit_button = ttk.Button(zoom_bar, text="Dopasuj", width=0, style="Compact.TButton",
                                          command=self.fit_zoom)
        self.zoom_fit_button.pack(side="left", padx=2)
        self.zoom_text = tk.StringVar(value="100%")
        self.zoom_label = ttk.Label(zoom_bar, textvariable=self.zoom_text, style="Muted.TLabel")
        self.zoom_label.pack(side="left", padx=5)
        self.bottom_layout_job = None
        self.selection_info_below = False
        for widget in (self.bottom_bar, self.selection_controls, self.zoom_controls):
            widget.bind("<Configure>", self.schedule_bottom_layout, add="+")
        self.selection_text.trace_add("write", self.schedule_bottom_layout)
        self.shift_slider.bind("<ButtonPress-1>", self.start_slider)
        self.shift_slider.bind("<ButtonRelease-1>", self.apply_slider)
        self.shift_slider.bind("<KeyRelease>", self.apply_slider)
        self.preview_job = None
        self.status = tk.StringVar(value="")
        self.status_label = ttk.Label(self, textvariable=self.status, style="Status.TLabel",
                                      padding=(10, 5), wraplength=1100)
        self.status.trace_add("write", lambda *_: self.update_status_visibility(workspace))
        self.bind("<Configure>", self.resize_status)
        self.bind("<Control-z>", self.undo)
        self.bind("<Control-Z>", self.undo)
        self.bind("<Control-a>", self.select_all)
        self.bind("<Control-A>", self.select_all)
        self.set_busy(False)
        self.change_language()

    def schedule_bottom_layout(self, *_):
        if self.bottom_layout_job is not None:
            self.after_cancel(self.bottom_layout_job)
        self.bottom_layout_job = self.after_idle(self.arrange_bottom_layout)

    def arrange_bottom_layout(self):
        self.bottom_layout_job = None
        needed = (self.selection_controls.winfo_reqwidth() + self.selection_info_label.winfo_reqwidth()
                  + self.zoom_controls.winfo_reqwidth() + 16)
        below = self.bottom_bar.winfo_width() < needed
        if below == self.selection_info_below:
            return
        self.selection_info_below = below
        if below:
            self.selection_info_label.grid(row=1, column=0, columnspan=3, sticky="w", padx=0)
        else:
            self.selection_info_label.grid(row=0, column=1, columnspan=1, sticky="w", padx=8)

    def tr(self, message, **values):
        return translate(self.language, message, **values)

    def localize_widgets(self, parent):
        for widget in parent.winfo_children():
            if widget is not self.segment_button and "text" in widget.keys():
                key = getattr(widget, "_translation_key", widget.cget("text"))
                if key in EN:
                    widget._translation_key = key
                    widget.configure(text=self.tr(key))
            self.localize_widgets(widget)

    def set_status(self, *parts):
        self._status_parts = tuple((part, {}) if isinstance(part, str) else part for part in parts)
        self.refresh_status()

    def refresh_status(self):
        self.status.set("".join(self.tr(key, **{
            name: (translate_detail(self.language, value) if name == "error"
                   else self.tr(value) if name in ("title", "orientation") else value)
            for name, value in values.items()}) for key, values in self._status_parts))

    def change_language(self, _event=None):
        self.language = "pl" if self.language_choice.get() == "Polski" else "en"
        self.title(self.tr("JPEG Fixer - eksperymentalna rekonstrukcja"))
        self.localize_widgets(self)
        self.update_orientation_selectors()
        self.segment_button.configure(text=self.tr(
            "Pasy: małe (32 px)" if self.small_segments else "Pasy: wykryte"))
        if not self.files:
            self.name.set(self.tr("Wybierz zdjęcie lub folder ze zdjęciami."))
        self.original_title.set(self.tr(
            "Oryginał niedostępny — nie można go zdekodować"
            if self.result is not None and not self.result.original_available
            else "Oryginał — granice wykrytych pasów"))
        if self.reference:
            note = self.result.reference_note if self.result else None
            self.reference_info.set(self.tr("Referencja: {name}. {note}", name=self.reference.name,
                                            note=translate_detail(self.language, note))
                                    if note else self.tr("Referencja: {name}", name=self.reference.name))
        self.refresh_status()
        if self.result is not None:
            selected_band = self.band.current()
            self.refresh_bands()
            if selected_band >= 0:
                self.band.current(selected_band)
            self.update_selection_controls()
        else:
            self.update_selection_controls()
        self.hide_help()
        self.show_result()

    def update_orientation_selectors(self):
        values = tuple(self.tr(key) for key in ("Automatycznie", "Poziome", "Pionowe"))
        modes = ("auto", "horizontal", "vertical")
        self.orientation_selector.configure(values=values)
        self.orientation_selector.current(modes.index(self.band_orientation))
        if self.batch_window is not None and self.batch_window.winfo_exists():
            self.batch_orientation_selector.configure(values=values)
            self.batch_orientation_selector.current(modes.index(self.batch_band_orientation))

    def change_band_orientation(self, _event=None):
        modes = ("auto", "horizontal", "vertical")
        index = self.orientation_selector.current()
        if index < 0:
            return
        selected = modes[index]
        if selected == self.band_orientation:
            return
        automatic_shifts = [0, *self.result.shifts] if self.result is not None else []
        has_manual_changes = (bool(self.undo_stack or self.manual_references or self.manual_splits
                                   or self.manual_merges) or any(
            shift != automatic_shifts[bisect_right(self.result.boundaries, start)]
            for start, shift in zip(self.manual_boundaries, self.manual_shifts)
        )) if self.result is not None else bool(self.undo_stack)
        if has_manual_changes and not messagebox.askyesno(
                self.tr("Zmiana orientacji"),
                self.tr("Zmiana orientacji ponownie przeanalizuje zdjęcie i usunie ręczne zmiany "
                        "oraz historię cofania. Kontynuować?")):
            self.orientation_selector.current(modes.index(self.band_orientation))
            return
        self.band_orientation = selected
        if self.files:
            self.load()

    def update_status_visibility(self, workspace):
        if self.status.get():
            if not self.status_label.winfo_manager():
                self.status_label.pack(fill="x", padx=14, pady=(0, 5), before=workspace)
        else:
            self.status_label.pack_forget()

    def show_help(self, _event=None):
        if self.help_window is not None:
            self.help_window.lift()
            return
        window = tk.Toplevel(self)
        self.help_window = window
        window.transient(self)
        window.title(self.tr("Nawigacja - skróty"))
        window.resizable(False, False)
        window.protocol("WM_DELETE_WINDOW", self.hide_help)
        window.bind("<Escape>", self.hide_help)
        ttk.Label(window, text=self.tr(
            "Lewy klik: wybierz pas; przeciągnij, aby przesunąć zaznaczenie.\n"
            "Ctrl + lewy klik: dodaj lub odznacz cały pas.\n"
            "Prawy klik / przeciąganie: zaznacz wiersz lub zakres.\n"
            "Shift + lewy klik / przeciąganie: zaznacz zakres.\n"
            "Ctrl + prawy lub Ctrl + Shift + lewy: przełącz zaznaczenie wierszy.\n"
            "Podwójny prawy klik: podziel pas w zaznaczonym wierszu.\n"
            "Środkowy klik: połącz dwa zaznaczone sąsiadujące pasy.\n"
            "Środkowy przycisk i przeciąganie: przesuń powiększony widok.\n"
            "Kółko myszy: powiększ lub pomniejsz podgląd pod kursorem.\n"
            "Przeciągnij czerwoną ramkę lub jej wnętrze, aby nawigować.\n"
            "Kliknięcie mniej niż 10 px od zdjęcia zaznacza najbliższy wiersz;\n"
            "kliknięcie co najmniej 10 px poza zdjęciem usuwa zaznaczenie.\n"
            "Ctrl + A: zaznacz całe zdjęcie.  Ctrl + Z: cofnij zmianę."),
            style="Help.TLabel", padding=(12, 10), justify="left").pack()
        ttk.Button(window, text=self.tr("Zamknij"), command=self.hide_help).pack(pady=(0, 10))

    def hide_help(self, _event=None):
        if self.help_window is not None:
            self.help_window.destroy()
            self.help_window = None

    def toggle_help(self):
        if self.help_window is None:
            self.show_help()
        else:
            self.hide_help()

    def resize_status(self, event):
        if event.widget is self:
            self.status_label.configure(wraplength=max(200, event.width - 48))

    def configure_styles(self):
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure(".", font=("Segoe UI", 9), background="#eef2f7", foreground="#24334a")
        style.configure("TFrame", background="#eef2f7")
        style.configure("TLabel", background="#eef2f7", foreground="#24334a")
        style.configure("Surface.TFrame", background="#ffffff")
        style.configure("Navigation.TFrame", background="#dce6f2")
        style.configure("Navigation.TLabel", background="#dce6f2", foreground="#344e6d",
                        font=("Segoe UI", 9, "bold"))
        style.configure("Section.TLabel", foreground="#42658e", font=("Segoe UI", 9, "bold"))
        style.configure("SurfaceSection.TLabel", background="#ffffff", foreground="#42658e",
                        font=("Segoe UI", 9, "bold"))
        style.configure("SurfaceMuted.TLabel", background="#ffffff", foreground="#596b82")
        style.configure("Strong.TLabel", font=("Segoe UI", 9, "bold"))
        style.configure("File.TLabel", font=("Segoe UI", 10, "bold"))
        style.configure("Muted.TLabel", foreground="#596b82")
        style.configure("PreviewTitle.TLabel", background="#263a53", foreground="#e6eef8",
                        font=("Segoe UI", 9, "bold"))
        style.configure("Status.TLabel", background="#dfe8f3", foreground="#304866")
        style.configure("Help.TLabel", background="#263a53", foreground="#ffffff")
        style.configure("TButton", padding=(9, 5), background="#ffffff", foreground="#24334a",
                        bordercolor="#c8d3e1", focusthickness=1, focuscolor="#507fba")
        style.configure("Compact.TButton", padding=(4, 5))
        style.map("TButton", background=[("disabled", "#e7ecf2"), ("pressed", "#dce7f3"),
                                          ("active", "#edf4fc")],
                  foreground=[("disabled", "#8a98a9")])
        style.configure("Primary.TButton", background="#285e9a", foreground="#ffffff", bordercolor="#285e9a")
        style.configure("Compact.Primary.TButton", padding=(4, 5))
        style.configure("Alignment.TButton", padding=(3, 5), font=("Arial Narrow", 9))
        style.configure("Alignment.Primary.TButton", padding=(3, 5), font=("Arial Narrow", 9))
        style.map("Primary.TButton", background=[("disabled", "#c5d1df"), ("pressed", "#1a4779"),
                                                   ("active", "#3673b5")],
                  foreground=[("disabled", "#76879a"), ("!disabled", "#ffffff")])
        style.configure("Accent.TButton", background="#6ee7c0", foreground="#102d35",
                        bordercolor="#6ee7c0", font=("Segoe UI", 9, "bold"), padding=(14, 7))
        style.map("Accent.TButton", background=[("disabled", "#536b75"), ("pressed", "#48bc98"),
                                                  ("active", "#93f2d2")],
                  foreground=[("disabled", "#b2c0c5"), ("!disabled", "#102d35")])
        style.configure("TRadiobutton", background="#eef2f7")
        style.map("TRadiobutton", background=[("active", "#eef2f7")])
        style.configure("Surface.TRadiobutton", background="#ffffff", foreground="#24334a",
                        padding=(0, 2), font=("Arial Narrow", 9))
        style.map("Surface.TRadiobutton", background=[("active", "#ffffff")])
        style.configure("Surface.TCheckbutton", background="#ffffff", foreground="#24334a", padding=0)
        style.map("Surface.TCheckbutton", background=[("active", "#ffffff")])

    def set_busy(self, busy: bool):
        self.busy = busy
        self.orientation_selector.configure(state="disabled" if busy else "readonly")
        for button in (self.auto_variant, self.manual_variant, self.color_variant):
            button.configure(state="disabled" if busy else "normal")
        self.advanced_variant.configure(state="normal" if self.result is not None and not busy else "disabled")
        for button in (self.open_button, self.folder_button, self.batch_button):
            button.configure(state="disabled" if busy else "normal")
        self.reference_button.configure(state="normal" if self.files and not busy else "disabled")
        self.clear_reference_button.configure(state="normal" if self.reference and not busy else "disabled")
        for button, enabled in ((self.previous_button, self.index > 0),
                                (self.next_button, self.index + 1 < len(self.files)),
                                (self.save_button, self.result is not None),
                                (self.undo_button, bool(self.undo_stack)),
                                (self.segment_button, self.result is not None)):
            button.configure(state="normal" if enabled and not busy else "disabled")
        manual_enabled = self.result is not None and bool(self.manual_shifts) and not busy
        self.align_all_button.configure(state="normal" if manual_enabled else "disabled")
        self.auto_whole_checkbox.configure(state="normal" if manual_enabled else "disabled")
        self.band.configure(state="readonly" if manual_enabled else "disabled")
        self.offset_input.configure(state="normal" if manual_enabled else "disabled")
        self.apply_button.configure(state="normal" if manual_enabled else "disabled")
        self.shift_slider.configure(state="normal" if manual_enabled else "disabled")
        self.align_selection_button.configure(state="normal" if manual_enabled else "disabled")
        self.update_selection_controls()

    def update_selection_controls(self):
        valid = (self.result is not None and 0 <= self.selection_start < self.selection_end
                 <= self.result.pixels.shape[0])
        enabled = valid and not self.busy
        for control in (self.offset_input, self.apply_button, self.shift_slider,
                        self.align_selection_button):
            control.configure(state="normal" if enabled else "disabled")
        for button, can_change in (
            (self.top_add, valid and self.selection_start > 0),
            (self.top_remove, valid and self.selection_end - self.selection_start > 1),
            (self.bottom_add, valid and self.selection_end < self.result.pixels.shape[0]),
            (self.bottom_remove, valid and self.selection_end - self.selection_start > 1),
        ):
            button.configure(state="normal" if enabled and can_change else "disabled")
        if not valid:
            self.selection_text.set(self.tr("Nie wybrano pasa."))
            return
        assert self.result is not None
        ranges = self.selected_ranges()
        key = ("Wiersze {first}–{last} ({count} px)" if self.orientation <= 4
               else "Kolumny {first}–{last} ({count} px)")
        text = self.tr(key, first=self.selection_start,
                       last=self.selection_end - 1, count=self.selection_end - self.selection_start)
        if len(ranges) > 1:
            text += self.tr("; zaznaczono zakresów: {count}", count=len(ranges))
        self.selection_text.set(text)

    def selected_ranges(self):
        return merge_ranges([*self.extra_ranges, (self.selection_start, self.selection_end)])

    def set_selection_ranges(self, ranges, anchor):
        ranges = merge_ranges(ranges)
        if not ranges:
            self.selection_start = self.selection_end = self.anchor_row = -1
            self.extra_ranges = []
            return
        active = next((interval for interval in ranges if interval[0] <= anchor < interval[1]),
                      min(ranges, key=lambda interval: min(abs(anchor - interval[0]), abs(anchor - interval[1] + 1))))
        self.selection_start, self.selection_end = active
        self.anchor_row = max(active[0], min(active[1] - 1, anchor))
        self.extra_ranges = [interval for interval in ranges if interval != active]

    def required_boundaries(self):
        assert self.result is not None
        return sorted(set(self.result.boundaries) | set(self.manual_grid) | self.manual_splits | self.manual_merges)

    def selectable_boundaries(self, use_small_segments=None):
        if use_small_segments is None:
            use_small_segments = self.small_segments
        if use_small_segments or self.result is None:
            boundaries = self.manual_boundaries
        else:
            boundaries = detected_boundaries(self.manual_boundaries, self.manual_shifts,
                                             [*self.result.boundaries, *self.manual_splits], self.manual_grid)
        return [row for row in boundaries if row not in self.manual_merges]

    def active_index(self):
        return bisect_right(self.manual_boundaries, self.anchor_row) - 1

    def toggle_segments(self):
        if self.busy or self.result is None or self.drag is not None or self.selection_drag is not None:
            return
        self.small_segments = not self.small_segments
        self.segment_button.configure(text=self.tr(
            "Pasy: małe (32 px)" if self.small_segments else "Pasy: wykryte"))
        self.refresh_bands()
        self.sync_selection()

    def shift_limits(self, index):
        assert self.result is not None
        limit = self.result.pixels.shape[1] - 1
        ranges = self.selected_ranges()
        selected = [shift for start, end, shift in zip(
            self.manual_boundaries, self.manual_boundaries[1:], self.manual_shifts)
                    if any(start < last and end > first for first, last in ranges)]
        anchor = self.manual_shifts[index]
        return anchor - limit - min(selected), anchor + limit - max(selected)

    def sync_selection(self):
        if (self.result is None or not self.manual_shifts
                or not 0 <= self.selection_start <= self.anchor_row < self.selection_end <= self.result.pixels.shape[0]):
            self.update_selection_controls()
            return
        index = self.active_index()
        self.band.current(bisect_right(self.selectable_boundaries(), self.anchor_row) - 1)
        lower, upper = self.shift_limits(index)
        self.offset_input.configure(from_=lower, to=upper)
        self.shift_slider.configure(from_=lower, to=upper)
        self.offset.set(str(self.manual_shifts[index]))
        self.shift_slider.set(self.manual_shifts[index])
        self.update_selection_controls()

    def resize_selection(self, edge, amount):
        if self.busy or self.drag is not None or self.result is None:
            return
        first, last = self.selection_start, self.selection_end
        height = self.result.pixels.shape[0]
        if not 0 <= first < last <= height:
            return
        if edge == "top" and amount == 1 and first > 0:
            first -= 1
        elif edge == "top" and amount == -1 and last - first > 1:
            first += 1
        elif edge == "bottom" and amount == 1 and last < height:
            last += 1
        elif edge == "bottom" and amount == -1 and last - first > 1:
            last -= 1
        else:
            return
        self.set_selection_ranges([*self.extra_ranges, (first, last)],
                                  max(first, min(last - 1, self.anchor_row)))
        self.sync_selection()
        self.variant.set("manual")
        self.show_result()

    def make_canvas(self, parent, column):
        frame = ttk.Frame(parent)
        frame.grid(row=1, column=column, sticky="nsew", padx=(0, 3) if column == 0 else (3, 0))
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)
        canvas = tk.Canvas(frame, background="#1a293b", highlightthickness=0)
        horizontal = ttk.Scrollbar(frame, orient="horizontal", command=canvas.xview)
        vertical = ttk.Scrollbar(frame, orient="vertical", command=canvas.yview)
        canvas.configure(
            xscrollcommand=lambda first, last: self.preview_scrolled(canvas, horizontal, first, last),
            yscrollcommand=lambda first, last: self.preview_scrolled(canvas, vertical, first, last))
        canvas.grid(row=0, column=0, sticky="nsew")
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        canvas.bind("<ButtonPress-1>", self.start_drag)
        canvas.bind("<B1-Motion>", self.move_drag)
        canvas.bind("<ButtonRelease-1>", self.finish_drag)
        canvas.bind("<ButtonPress-3>", self.start_selection)
        canvas.bind("<Double-ButtonPress-3>", self.split_band)
        canvas.bind("<B3-Motion>", self.move_selection)
        canvas.bind("<ButtonRelease-3>", self.finish_selection)
        canvas.bind("<MouseWheel>", self.wheel_zoom)
        canvas.bind("<Button-4>", lambda event: self.change_zoom(1.25, event))
        canvas.bind("<Button-5>", lambda event: self.change_zoom(1 / 1.25, event))
        canvas.bind("<ButtonPress-2>", self.start_pan)
        canvas.bind("<B2-Motion>", self.move_pan)
        canvas.bind("<ButtonRelease-2>", self.finish_pan)
        return canvas

    def open_file(self):
        name = filedialog.askopenfilename(filetypes=[(self.tr("Obrazy JPEG"), "*.jpg *.jpeg *.JPG *.JPEG")])
        if name:
            self.files = [Path(name)]
            self.index = 0
            self.reference = None
            self.load()

    def open_folder(self):
        name = filedialog.askdirectory()
        if not name:
            return
        try:
            files = sorted(p for p in Path(name).iterdir()
                           if p.is_file() and p.suffix.lower() in (".jpg", ".jpeg"))
        except OSError as error:
            messagebox.showerror(self.tr("Błąd folderu"), translate_detail(self.language, str(error)))
            return
        if not files:
            messagebox.showinfo(self.tr("Brak zdjęć"), self.tr("Folder nie zawiera plików JPEG."))
            return
        self.files = files
        self.index = 0
        self.reference = None
        self.load()

    def choose_reference(self):
        name = filedialog.askopenfilename(
            title=self.tr("Wybierz poprawne zdjęcie JPEG z tego samego aparatu"),
            filetypes=[(self.tr("Obrazy JPEG"), "*.jpg *.jpeg *.JPG *.JPEG")])
        if name:
            self.reference = Path(name)
            self.load()

    def clear_reference(self):
        self.reference = None
        self.load()

    def run_batch(self):
        if self.busy or self.drag is not None or self.selection_drag is not None:
            return
        if self.batch_window is not None and self.batch_window.winfo_exists():
            self.batch_window.lift()
            return
        if not self.batch_source.get() and self.files:
            self.batch_source.set(str(self.files[self.index].parent))
        window = tk.Toplevel(self)
        self.batch_window = window
        window.title(self.tr("Automatyczna naprawa folderu"))
        window.transient(self)
        window.minsize(600, 320)
        window.protocol("WM_DELETE_WINDOW", self.close_batch)
        frame = ttk.Frame(window, padding=12)
        frame.pack(fill="both", expand=True)
        frame.columnconfigure(1, weight=1)
        ttk.Label(frame, text="Folder ze zdjęciami:").grid(row=0, column=0, sticky="w", pady=5)
        self.batch_source_entry = ttk.Entry(frame, textvariable=self.batch_source)
        self.batch_source_entry.grid(row=0, column=1, sticky="ew", padx=8)
        self.batch_source_button = ttk.Button(
            frame, text="Wybierz...", command=lambda: self.choose_batch_folder(self.batch_source))
        self.batch_source_button.grid(row=0, column=2)
        ttk.Label(frame, text="Folder na wyniki:").grid(row=1, column=0, sticky="w", pady=5)
        self.batch_destination_entry = ttk.Entry(frame, textvariable=self.batch_destination)
        self.batch_destination_entry.grid(row=1, column=1, sticky="ew", padx=8)
        self.batch_destination_button = ttk.Button(
            frame, text="Wybierz...", command=lambda: self.choose_batch_folder(self.batch_destination))
        self.batch_destination_button.grid(row=1, column=2)
        self.batch_align_check = ttk.Checkbutton(
            frame, text="Wyrównaj automatycznie wykryte pasy",
            variable=self.batch_auto_align)
        self.batch_align_check.grid(row=2, column=0, columnspan=3, sticky="w", pady=(8, 2))
        orientation_frame = ttk.Frame(frame)
        orientation_frame.grid(row=3, column=0, columnspan=3, sticky="w", pady=2)
        ttk.Label(orientation_frame, text="Orientacja pasów:").pack(side="left", padx=(0, 8))
        self.batch_orientation_selector = ttk.Combobox(orientation_frame, state="readonly", width=15)
        self.batch_orientation_selector.pack(side="left")
        self.batch_orientation_selector.bind(
            "<<ComboboxSelected>>", lambda _event: setattr(
                self, "batch_band_orientation",
                ("auto", "horizontal", "vertical")[self.batch_orientation_selector.current()]))
        self.update_orientation_selectors()
        self.batch_advanced_check = ttk.Checkbutton(
            frame, text="Rekonstrukcja eksperymentalna",
            variable=self.batch_advanced)
        self.batch_advanced_check.grid(row=4, column=0, columnspan=3, sticky="w", pady=2)
        self.batch_sensitive_detection_check = ttk.Checkbutton(
            frame, text="Czułe wykrywanie pasów (eksperymentalne)",
            variable=self.batch_sensitive_detection)
        self.batch_sensitive_detection_check.grid(row=5, column=0, columnspan=3, sticky="w", pady=2)
        self.batch_output_note = ttk.Label(
            frame, text="Zdjęcia bez wykrytych pasów są kopiowane bez zmian; "
                        "istniejące pliki wynikowe są domyślnie pomijane.",
            wraplength=560)
        self.batch_output_note.grid(row=6, column=0, columnspan=3, sticky="w", pady=(2, 2))
        self.batch_progress = ttk.Progressbar(frame, mode="determinate", maximum=100, value=0)
        self.batch_progress.grid(row=7, column=0, columnspan=3, sticky="ew", pady=(8, 2))
        self.batch_progress_text = tk.StringVar(value=self.tr("Wybierz oba foldery i rozpocznij naprawę."))
        ttk.Label(frame, textvariable=self.batch_progress_text, wraplength=560).grid(
            row=8, column=0, columnspan=3, sticky="w", pady=3)
        buttons = ttk.Frame(frame)
        buttons.grid(row=9, column=0, columnspan=3, sticky="e", pady=(10, 0))
        self.batch_start_button = ttk.Button(buttons, text="Rozpocznij", command=self.start_batch)
        self.batch_start_button.pack(side="left", padx=3)
        self.batch_stop_button = ttk.Button(buttons, text="Zatrzymaj", command=self.stop_batch, state="disabled")
        self.batch_stop_button.pack(side="left", padx=3)
        self.batch_report_button = ttk.Button(
            buttons, text="Pokaż raport", command=self.show_batch_report,
            state="normal" if self.batch_report_entries else "disabled")
        self.batch_report_button.pack(side="left", padx=3)
        ttk.Button(buttons, text="Zamknij", command=self.close_batch).pack(side="left", padx=3)
        self.localize_widgets(window)
        window.grab_set()

    def choose_batch_folder(self, variable):
        name = filedialog.askdirectory(parent=self.batch_window, title=self.tr("Wybierz folder"))
        if name:
            variable.set(name)

    def choose_batch_conflict(self, count):
        parent = self.batch_window
        dialog = tk.Toplevel(parent)
        dialog.title(self.tr("Istniejące pliki wynikowe"))
        dialog.transient(parent)
        dialog.resizable(False, False)
        choice = [None]

        def finish(value):
            choice[0] = value
            dialog.destroy()

        dialog.protocol("WM_DELETE_WINDOW", lambda: finish(None))
        dialog.bind("<Escape>", lambda _event: finish(None))
        frame = ttk.Frame(dialog, padding=16)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, wraplength=480, justify="left", text=self.tr(
            "W folderze docelowym znaleziono {count} istniejących plików wynikowych.\n\n"
            "Zamień nadpisze istniejące wyniki; Pomiń pozostawi je bez zmian; "
            "Zachowaj zapisze nowe wyniki pod kolejnymi nazwami.", count=count)).pack(anchor="w")
        buttons = ttk.Frame(frame)
        buttons.pack(anchor="e", pady=(16, 0))
        for label, value in (("Zamień", "replace"), ("Pomiń", "skip"),
                             ("Zachowaj", "keep"), ("Anuluj", None)):
            ttk.Button(buttons, text=self.tr(label), command=lambda selected=value: finish(selected)).pack(
                side="left", padx=3)
        dialog.grab_set()
        self.wait_window(dialog)
        if parent is not None and parent.winfo_exists():
            parent.grab_set()
        return choice[0]

    def start_batch(self):
        source_text, destination_text = self.batch_source.get().strip(), self.batch_destination.get().strip()
        if not source_text or not destination_text:
            messagebox.showerror(self.tr("Brak folderu"), self.tr("Wybierz folder ze zdjęciami i folder na wyniki."),
                                 parent=self.batch_window)
            return
        source, destination = Path(source_text), Path(destination_text)
        if not source.is_dir() or not destination.is_dir():
            messagebox.showerror(self.tr("Błąd folderu"), self.tr("Oba foldery muszą istnieć i być dostępne."),
                                 parent=self.batch_window)
            return
        try:
            files = sorted(p for p in source.iterdir()
                           if p.is_file() and p.suffix.lower() in (".jpg", ".jpeg"))
        except OSError as error:
            messagebox.showerror(self.tr("Błąd folderu"), translate_detail(self.language, str(error)),
                                 parent=self.batch_window)
            return
        if not files:
            messagebox.showinfo(self.tr("Brak zdjęć"), self.tr("Folder nie zawiera plików JPEG."),
                                parent=self.batch_window)
            return
        try:
            existing_outputs = existing_batch_outputs(files, destination)
        except OSError as error:
            messagebox.showerror(self.tr("Błąd folderu"), translate_detail(self.language, str(error)),
                                 parent=self.batch_window)
            return
        conflict_choice = "skip"
        if existing_outputs:
            conflict_choice = self.choose_batch_conflict(len(existing_outputs))
            if conflict_choice is None:
                return
        self.batch_stop_event = threading.Event()
        self.batch_messages = queue.Queue()
        self.batch_report_entries = []
        self.batch_report_path = None
        self.batch_report_button.configure(state="disabled")
        self.batch_total = len(files)
        self.batch_progress.configure(maximum=len(files), value=0)
        self.batch_progress_text.set(self.tr("Ukończono: 0/{total}. Przygotowywanie...", total=len(files)))
        auto_align = self.batch_auto_align.get()
        advanced = self.batch_advanced.get()
        sensitive_detection = self.batch_sensitive_detection.get()
        self.batch_band_orientation = ("auto", "horizontal", "vertical")[self.batch_orientation_selector.current()]
        for control in (self.batch_source_entry, self.batch_destination_entry,
                        self.batch_source_button, self.batch_destination_button,
                        self.batch_align_check, self.batch_advanced_check,
                        self.batch_sensitive_detection_check, self.batch_start_button,
                        self.batch_orientation_selector):
            control.configure(state="disabled")
        self.batch_stop_button.configure(state="normal")
        self.set_busy(True)
        self.set_status(("Automatyczna naprawa: {current}/{total}", {"current": 0, "total": len(files)}))
        messages, stop_event = self.batch_messages, self.batch_stop_event
        self.batch_executor = ThreadPoolExecutor(max_workers=1)
        self.batch_future = self.batch_executor.submit(
            batch_repair, files, destination,
            lambda index, total, name: messages.put(("progress", index, total, name)),
            stop_event.is_set,
            lambda index, total, name: messages.put(("starting", index, total, name)),
            lambda entry: messages.put(("entry", entry)), auto_align=auto_align, advanced=advanced,
            language=self.language, band_orientation=self.batch_band_orientation,
            sensitive_detection=sensitive_detection, overwrite_existing=conflict_choice == "replace",
            keep_existing=conflict_choice == "keep")
        self.after(50, self.check_batch)

    def stop_batch(self):
        if self.busy:
            self.batch_stop_event.set()
            self.batch_stop_button.configure(state="disabled")
            self.batch_progress_text.set(self.tr("Zatrzymywanie po zakończeniu bieżącego zdjęcia..."))

    def close_app(self):
        if self.batch_window is not None and self.busy:
            self.batch_exit_requested = True
            self.stop_batch()
            return
        self.destroy()

    def destroy(self):
        for job in self.preview_scroll_jobs.values():
            self.after_cancel(job)
        self.preview_scroll_jobs.clear()
        if self.bottom_layout_job is not None:
            self.after_cancel(self.bottom_layout_job)
            self.bottom_layout_job = None
        if self.preview_job:
            self.after_cancel(self.preview_job)
            self.preview_job = None
        if self.advanced_job:
            self.after_cancel(self.advanced_job)
            self.advanced_job = None
        if self.align_job:
            self.after_cancel(self.align_job)
            self.align_job = None
        if self.advanced_executor is not None:
            self.advanced_executor.shutdown(wait=False)
            self.advanced_executor = None
        if self.align_executor is not None:
            self.align_executor.shutdown(wait=False)
            self.align_executor = None
        super().destroy()

    def close_batch(self):
        if self.busy:
            self.stop_batch()
            return
        if self.batch_window is not None:
            self.batch_window.grab_release()
            self.batch_window.destroy()
            self.batch_window = None

    def show_batch_report(self):
        if not self.batch_report_entries:
            return
        entries = tuple(self.batch_report_entries)
        window = tk.Toplevel(self.batch_window)
        window.title(self.tr("Szczegółowy raport naprawy"))
        window.transient(self.batch_window)
        window.geometry("950x550")
        window.minsize(650, 400)
        frame = ttk.Frame(window, padding=10)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="Zapisanie wyniku nie gwarantuje prawidłowej naprawy — "
                  "każde zdjęcie należy ocenić wizualnie.", wraplength=900).pack(anchor="w")
        report_text = (self.tr("Raport CSV: {path}", path=self.batch_report_path) if self.batch_report_path
                       else self.tr("Przetwarzanie przerwano z powodu błędu; raport może być niekompletny."))
        ttk.Label(frame, text=report_text, wraplength=900).pack(anchor="w", pady=(2, 6))
        problems_only = tk.BooleanVar(window, value=False)
        table_frame = ttk.Frame(frame)
        table_frame.pack(fill="both", expand=True)
        table_frame.columnconfigure(0, weight=1)
        table_frame.rowconfigure(0, weight=1)
        table = ttk.Treeview(table_frame, columns=("file", "status", "output", "details"),
                             show="headings", selectmode="browse")
        for column, heading, width in (
                ("file", "Plik", 190), ("status", "Status", 180),
                ("output", "Plik wynikowy", 190), ("details", "Szczegóły", 350)):
            table.heading(column, text=self.tr(heading))
            table.column(column, width=width, minwidth=80)
        table.tag_configure("błąd", foreground="#a00000")
        table.tag_configure("pominięto", foreground="#805000")
        table.tag_configure("nie przetworzono", foreground="#805000")
        table.tag_configure("zapisano z ostrzeżeniem", foreground="#805000")
        table.tag_configure("przeniesiono z ostrzeżeniem", foreground="#805000")
        table.tag_configure("error", foreground="#a00000")
        for tag in ("skipped", "not processed", "saved with warning", "copied with warning"):
            table.tag_configure(tag, foreground="#805000")
        vertical = ttk.Scrollbar(table_frame, orient="vertical", command=table.yview)
        horizontal = ttk.Scrollbar(table_frame, orient="horizontal", command=table.xview)
        table.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        table.grid(row=0, column=0, sticky="nsew")
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        ttk.Label(frame, text="Szczegóły zaznaczonego wpisu:").pack(anchor="w", pady=(6, 0))
        detail_frame = ttk.Frame(frame)
        detail_frame.pack(fill="x")
        details = tk.Text(detail_frame, height=4, wrap="word", state="disabled")
        detail_scroll = ttk.Scrollbar(detail_frame, orient="vertical", command=details.yview)
        details.configure(yscrollcommand=detail_scroll.set)
        details.pack(side="left", fill="x", expand=True)
        detail_scroll.pack(side="right", fill="y")

        def show_details(_event=None):
            selection = table.selection()
            details.configure(state="normal")
            details.delete("1.0", "end")
            if selection:
                name, status, output, description = table.item(selection[0], "values")
                details.insert("1.0", self.tr(
                    "Plik: {name}\nStatus: {status}\nWynik: {output}\n{description}",
                    name=name or "—", status=status, output=output or "—", description=description))
            details.configure(state="disabled")

        def populate():
            table.delete(*table.get_children())
            for entry in entries:
                if not problems_only.get() or entry[1] not in ("zapisano", "saved", "przeniesiono", "copied"):
                    table.insert("", "end", values=entry, tags=(entry[1],))
            show_details()

        ttk.Checkbutton(frame, text="Pokaż tylko błędy, ostrzeżenia i pominięte / nieprzetworzone pliki",
                        variable=problems_only, command=populate).pack(anchor="w", pady=(6, 0))
        table.bind("<<TreeviewSelect>>", show_details)
        self.localize_widgets(window)
        populate()

    def check_batch(self):
        finished = self.batch_future.done()
        while True:
            try:
                message = self.batch_messages.get_nowait()
            except queue.Empty:
                break
            kind = message[0]
            if kind == "entry":
                self.batch_report_entries.append(message[1])
                continue
            _, index, total, name = message
            if kind == "progress":
                self.batch_progress.configure(value=index)
                self.set_status(("Automatyczna naprawa: {current}/{total} — {name}",
                                 {"current": index, "total": total, "name": name}))
            if not self.batch_stop_event.is_set():
                completed = index if kind == "progress" else index - 1
                key = ("Ukończono: {completed}/{total}. Przetwarzanie: {name}" if kind == "starting"
                       else "Ukończono: {completed}/{total}. Zakończono: {name}")
                self.batch_progress_text.set(self.tr(key, completed=completed, total=total, name=name))
        if not finished:
            self.after(50, self.check_batch)
            return
        error = self.batch_future.exception()
        self.batch_executor.shutdown(wait=False)
        self.set_busy(False)
        for control in (self.batch_source_entry, self.batch_destination_entry,
                        self.batch_source_button, self.batch_destination_button,
                        self.batch_align_check, self.batch_advanced_check,
                        self.batch_sensitive_detection_check, self.batch_start_button):
            control.configure(state="normal")
        self.batch_orientation_selector.configure(state="readonly")
        self.batch_stop_button.configure(state="disabled")
        if self.batch_report_entries:
            self.batch_report_button.configure(state="normal")
        if error is not None:
            detail = f"{type(error).__name__}: {error}"
            self.set_status("Przerwano naprawę folderu; raport może być niekompletny.")
            self.batch_progress_text.set(self.tr("Błąd: {detail}", detail=detail))
            messagebox.showerror(self.tr("Błąd naprawy folderu"), detail, parent=self.batch_window)
            if self.batch_exit_requested:
                self.destroy()
            return
        report, saved, skipped, errors = self.batch_future.result()
        self.batch_report_path = report
        completed = saved + skipped + errors
        self.batch_progress.configure(value=completed)
        stopped = self.batch_stop_event.is_set() and completed < self.batch_total
        title = "Naprawa zatrzymana" if stopped else "Naprawa zakończona"
        summary_key = ("{title}. Przetworzono: {completed}/{total}; zapisano lub przeniesiono: {saved}; "
                       "pominięto: {skipped}; błędy: {errors}. Raport: {report}")
        values = {"title": title, "completed": completed, "total": self.batch_total,
                  "saved": saved, "skipped": skipped, "errors": errors, "report": report}
        self.set_status((summary_key, values))
        self.batch_progress_text.set(self.tr(summary_key, **{**values, "title": self.tr(title)}))
        if self.batch_exit_requested:
            self.destroy()

    def navigate(self, direction):
        self.index += direction
        self.load()

    def load(self):
        path = self.files[self.index]
        reference = self.reference
        band_orientation = self.band_orientation
        self.result = None
        self.manual_image = None
        self.advanced_result = None
        self.manual_shifts = []
        self.manual_boundaries = []
        self.manual_grid = []
        self.manual_splits.clear()
        self.manual_merges.clear()
        self.manual_references = []
        self.undo_stack.clear()
        self.selection_start = self.selection_end = -1
        self.extra_ranges = []
        self.anchor_row = -1
        self.band.configure(values=())
        self.band.set("")
        self.offset.set("0")
        self.variant.set("aligned")
        self.geometry_by_canvas.clear()
        self.preview_by_canvas.clear()
        self.preview_origin_by_canvas.clear()
        self.preview_source_by_canvas.clear()
        self.preview_cache.clear()
        self.drag = None
        self.drag_photo = None
        self.selection_drag = None
        self.navigation_drag = None
        self.pan_drag = None
        self.zoom = 1.0
        self.zoom_canvas = self.right
        self.zoom_text.set("100%")
        self.left.delete("all")
        self.right.delete("all")
        self.name.set(f"{self.index + 1}/{len(self.files)}: {path.name}")
        self.navigation_text.set(f"{self.index + 1} / {len(self.files)}")
        self.original_title.set(self.tr("Oryginał — granice wykrytych pasów"))
        self.reference_info.set(self.tr("Referencja: {name}", name=reference.name) if reference else "")
        self.set_status("Analizowanie obrazu, proszę czekać...")
        self.set_busy(True)
        self.show_result()

        def worker():
            try:
                self.messages.put((repair(path, reference, band_orientation=band_orientation), None))
            except (OSError, ValueError, MemoryError) as error:
                self.messages.put((None, error))

        threading.Thread(target=worker, daemon=True).start()
        self.after(100, self.check_worker)

    def check_worker(self):
        try:
            result, error = self.messages.get_nowait()
        except queue.Empty:
            self.after(100, self.check_worker)
            return
        self.result = result
        if error is not None:
            self.set_busy(False)
            self.set_status("Nie udało się przeanalizować pliku.")
            self.show_result()
            messagebox.showerror(self.tr("Błąd obrazu"), translate_detail(self.language, str(error)))
            return
        assert result is not None
        if result.reference_note and self.reference:
            self.reference_info.set(self.tr("Referencja: {name}. {note}", name=self.reference.name,
                                            note=translate_detail(self.language, result.reference_note)))
        if not result.original_available:
            self.original_title.set(self.tr("Oryginał niedostępny — nie można go zdekodować"))
        self.orientation = image_orientation(result)
        self.manual_image = result.aligned
        height = result.pixels.shape[0]
        self.manual_splits.clear()
        self.manual_merges.clear()
        self.manual_grid = list(range(32, height, 32))
        self.manual_boundaries = [0, *self.required_boundaries(), height]
        automatic_shifts = [0, *result.shifts]
        self.manual_shifts = [automatic_shifts[bisect_right(result.boundaries, start)]
                              for start in self.manual_boundaries[:-1]]
        self.offset_input.configure(from_=-result.pixels.shape[1] + 1,
                                    to=result.pixels.shape[1] - 1, increment=1)
        self.shift_slider.configure(from_=-result.pixels.shape[1] + 1,
                                    to=result.pixels.shape[1] - 1)
        selectable = self.selectable_boundaries()
        index = bisect_right(selectable, result.boundaries[0]) - 1 if result.boundaries else 0
        self.selection_start, self.selection_end = selectable[index:index + 2]
        self.anchor_row = self.selection_start
        self.refresh_bands()
        self.sync_selection()
        self.set_busy(False)
        shifts = sum(shift != 0 for shift in result.shifts)
        parts = [("Korekty współczynników JPEG: {dc}; możliwe granice pasów: {boundaries}; "
                  "przesunięcia: {shifts}. Wynik jest przybliżony; porównaj z oryginałem.",
                  {"dc": len(result.dc_rows), "boundaries": len(result.boundaries), "shifts": shifts})]
        parts.append((" Orientacja pasów: {orientation}.",
                      {"orientation": "Poziome" if self.orientation <= 4 else "Pionowe"}))
        if result.dc_error:
            parts.append((" Naprawa współczynników niedostępna: {error}", {"error": result.dc_error}))
        if result.dc_invalid_codes:
            parts.append((" Uwaga: {count} błędnych kodów Huffmana; wynik może zawierać dodatkowe artefakty.",
                          {"count": result.dc_invalid_codes}))
        if result.clipped:
            parts.append(" Uwaga: część szczegółów może być nieodwracalnie utracona.")
        self.set_status(*parts)
        self.show_result()

    def select_advanced(self):
        if self.busy or self.result is None:
            return
        if self.advanced_result is not None:
            self.show_advanced_result()
            return
        result = self.result
        self.set_busy(True)
        self.set_status("Trwa rekonstrukcja eksperymentalna, proszę czekać...")
        self.advanced_executor = ThreadPoolExecutor(max_workers=1)
        self.advanced_future = self.advanced_executor.submit(advanced_repair, result)
        self.advanced_job = self.after(20, self.check_advanced)

    def check_advanced(self):
        self.advanced_job = None
        if not self.advanced_future.done():
            self.advanced_job = self.after(20, self.check_advanced)
            return
        error = self.advanced_future.exception()
        assert self.advanced_executor is not None
        self.advanced_executor.shutdown(wait=False)
        self.advanced_executor = None
        if error is not None:
            self.variant.set("aligned")
            self.set_busy(False)
            self.set_status("Nie udało się wykonać rekonstrukcji eksperymentalnej.")
            self.show_result()
            messagebox.showerror(self.tr("Błąd rekonstrukcji"),
                                 f"{type(error).__name__}: {translate_detail(self.language, str(error))}")
            return
        self.advanced_result = self.advanced_future.result()
        self.set_busy(False)
        self.show_advanced_result()

    def show_advanced_result(self):
        assert self.result is not None and self.advanced_result is not None
        advanced = self.advanced_result
        parts = [("Eksperymentalna: wyrównane pasy: {aligned}; korekty kolorów: {colors}; "
                  "interpolowane wiersze: {rows}. Wynik jest przybliżony; interpolacja nie odzyskuje oryginalnych danych.",
                  {"aligned": advanced.aligned_bands, "colors": advanced.color_bands,
                   "rows": advanced.reconstructed_rows})]
        if advanced.alignment_rejected:
            parts.append("; odrzucono pogarszające wyrównanie, zachowano bezpieczniejszy wynik")
        if self.result.dc_error:
            parts.append((" Naprawa współczynników niedostępna: {error}", {"error": self.result.dc_error}))
        if self.result.dc_invalid_codes:
            parts.append((" Błędne kody Huffmana: {count}.", {"count": self.result.dc_invalid_codes}))
        if self.result.clipped:
            parts.append(" Część szczegółów może być nieodwracalnie utracona.")
        self.set_status(*parts)
        self.show_result()

    def refresh_bands(self):
        boundaries = self.selectable_boundaries()
        label = ("Pas {number}: wiersze {first}–{last}" if self.orientation <= 4
                 else "Pas {number}: kolumny {first}–{last}")
        self.band.configure(values=[
            self.tr(label, number=i + 1, first=start, last=end - 1)
            for i, (start, end) in enumerate(zip(boundaries, boundaries[1:]))
        ])

    def select_band(self, _event=None, preserve=False, row=None):
        index = self.band.current()
        boundaries = self.selectable_boundaries()
        if 0 <= index < len(boundaries) - 1:
            selected_row = boundaries[index] if row is None else row
            ranges = self.selected_ranges()
            if not preserve or not any(start <= selected_row < end for start, end in ranges):
                ranges = [tuple(boundaries[index:index + 2])]
            self.set_selection_ranges(ranges, selected_row)
            self.sync_selection()
            self.variant.set("manual")
            self.show_result()

    def slider_changed(self, value):
        shift = round(float(value))
        self.offset.set(str(shift))
        if self.drag is not None and self.drag["mode"] == "slider":
            self.move_overlay(shift)

    def apply_slider(self, _event):
        if not self.busy:
            self.offset.set(str(round(self.shift_slider.get())))
            if self.drag is not None and self.drag["mode"] == "slider":
                self.drag["canvas"].delete("drag")
                self.drag = None
                self.drag_photo = None
            self.apply_shift()

    def start_slider(self, _event):
        if self.busy or self.result is None or self.band.current() < 0:
            return
        self.variant.set("manual")
        self.show_result()
        self.drag = self.create_overlay(self.right, self.active_index(), "slider")

    def apply_shift(self):
        if self.result is None or self.busy:
            return
        index = self.active_index()
        if not (0 <= index < len(self.manual_shifts)
                and self.selection_start <= self.anchor_row < self.selection_end):
            return
        try:
            shift = int(self.offset.get())
        except ValueError:
            messagebox.showerror(self.tr("Nieprawidłowe przesunięcie"),
                                 self.tr("Wpisz liczbę całkowitą w pikselach."))
            return
        lower, upper = self.shift_limits(index)
        if not lower <= shift <= upper:
            messagebox.showerror(self.tr("Nieprawidłowe przesunięcie"),
                                 self.tr("Dla zaznaczonych pasów podaj wartość od {lower} do {upper} px.",
                                         lower=lower, upper=upper))
            return
        if shift == self.manual_shifts[index]:
            self.variant.set("manual")
            self.shift_slider.set(shift)
            self.show_result()
            return
        delta = shift - self.manual_shifts[index]
        ranges = self.selected_ranges()
        boundaries, shifts = self.manual_boundaries, self.manual_shifts
        for start, end in ranges:
            boundaries, shifts = shift_segments(boundaries, shifts, start, end, delta,
                                                self.required_boundaries())
        image = self.manual_image
        if image is None:
            messagebox.showerror(self.tr("Błąd rekonstrukcji"), self.tr("Brak wyniku do przesunięcia."))
            return
        boxes = [rows_box(self.result, start, end, self.orientation) for start, end in ranges]
        axis, direction = drag_direction(self.orientation)
        orientation = self.orientation
        references = update_manual_references(self.manual_references, ranges, boundaries, shifts)
        detected = sorted(set(self.result.boundaries) | self.manual_splits | self.manual_merges)
        grid = self.manual_grid.copy()
        merged = tuple(self.manual_merges)
        auto_align = self.auto_whole_manual.get()
        messages = self.messages
        self.set_busy(True)
        self.set_status("Przeliczanie ręcznego przesunięcia...")

        def worker():
            try:
                shifted = shift_images(image, boxes, axis, delta * direction)
                if auto_align:
                    output = align_whole_image(shifted, orientation, boundaries, shifts,
                                               detected, grid, tuple(references), merged)
                else:
                    output = shifted, boundaries, shifts, 0, 0
                messages.put((output, None))
            except Exception as error:
                messages.put((None, error))

        threading.Thread(target=worker, daemon=True).start()
        self.after(20, lambda: self.check_manual(references, auto_align))

    def check_manual(self, references, auto_align):
        try:
            output, error = self.messages.get_nowait()
        except queue.Empty:
            self.after(20, lambda: self.check_manual(references, auto_align))
            return
        if error is not None:
            self.set_busy(False)
            self.set_status("Nie udało się przeliczyć przesunięcia.")
            messagebox.showerror(self.tr("Błąd rekonstrukcji"),
                                 f"{type(error).__name__}: {translate_detail(self.language, str(error))}")
            return
        image, boundaries, shifts, changed, skipped = output
        self.remember_edit()
        self.manual_image = image
        self.manual_boundaries = boundaries
        self.manual_shifts = shifts
        self.manual_references = references
        self.refresh_bands()
        self.set_busy(False)
        self.sync_selection()
        self.variant.set("manual")
        if auto_align:
            self.set_status(("Zastosowano ręczne przesunięcie. Auto: wyrównano {changed}, pominięto {skipped}. "
                             "Sprawdź wynik przed zapisaniem.", {"changed": changed, "skipped": skipped}))
        else:
            self.set_status("Zastosowano ręczne przesunięcie. Porównaj wynik przed zapisaniem.")
        self.show_result()

    def auto_align(self, whole_image=False):
        if (self.busy or self.result is None or self.manual_image is None
                or self.drag is not None or self.selection_drag is not None):
            return
        if not whole_image and not 0 <= self.selection_start < self.selection_end <= self.result.pixels.shape[0]:
            messagebox.showerror(self.tr("Brak zaznaczenia"), self.tr("Zaznacz zakres do wyrównania."))
            return
        image, orientation = self.manual_image, self.orientation
        boundaries = (self.manual_boundaries.copy() if self.manual_merges else
                      self.selectable_boundaries(use_small_segments=False if whole_image else None))
        shifts = [self.manual_shifts[bisect_right(self.manual_boundaries, start) - 1]
                  for start in boundaries[:-1]]
        ranges = [(0, self.result.pixels.shape[0])] if whole_image else self.selected_ranges()
        required = (self.required_boundaries() if self.small_segments and not whole_image
                    else boundaries[1:-1])
        grid = self.manual_grid.copy()
        detected = sorted(set(self.result.boundaries) | self.manual_splits | self.manual_merges)
        merged = tuple(self.manual_merges)
        all_boundaries, all_shifts = self.manual_boundaries.copy(), self.manual_shifts.copy()
        manual_references = tuple(self.manual_references)
        self.variant.set("manual")
        self.show_result()
        self.set_busy(True)
        self.set_status("Automatyczne wyrównywanie całego zdjęcia..." if whole_image
                        else "Automatyczne wyrównywanie zaznaczonych pasów...")

        def worker():
            if whole_image:
                return align_whole_image(image, orientation, all_boundaries, all_shifts,
                                         detected, grid, manual_references, merged)
            output_image, output_boundaries, output_shifts, changed, skipped = align_ranges(
                image, orientation, boundaries, shifts, ranges, required, "context", 0,
                manual_references=manual_references)
            expanded = sorted(set(output_boundaries) | set(grid))
            expanded_shifts = [output_shifts[bisect_right(output_boundaries, start) - 1]
                               for start in expanded[:-1]]
            return output_image, expanded, expanded_shifts, changed, skipped

        self.align_executor = ThreadPoolExecutor(max_workers=1)
        self.align_future = self.align_executor.submit(worker)
        self.align_job = self.after(20, lambda: self.check_auto_align(whole_image))

    def check_auto_align(self, whole_image=False):
        self.align_job = None
        if not self.align_future.done():
            self.align_job = self.after(20, lambda: self.check_auto_align(whole_image))
            return
        error = self.align_future.exception()
        assert self.align_executor is not None
        self.align_executor.shutdown(wait=False)
        self.align_executor = None
        if error is not None:
            self.set_busy(False)
            self.set_status("Nie udało się wyrównać pasów.")
            messagebox.showerror(self.tr("Błąd wyrównania"),
                                 f"{type(error).__name__}: {translate_detail(self.language, str(error))}")
            return
        image, boundaries, shifts, changed, skipped = self.align_future.result()
        if not changed:
            self.set_busy(False)
            if whole_image:
                text = "Nie znaleziono pewnych przesunięć na całym zdjęciu."
            else:
                text = "Nie znaleziono pewnego dopasowania zaznaczenia do sąsiednich pasów."
            if self.manual_references:
                self.set_status(text, " Przesunięcia przekraczające limit ręcznych zmian są pomijane.")
            else:
                self.set_status(text)
            messagebox.showinfo(self.tr("Wyrównanie"), self.status.get())
            return
        self.remember_edit()
        self.manual_image = image
        self.manual_boundaries = boundaries
        self.manual_shifts = shifts
        self.refresh_bands()
        self.set_busy(False)
        self.sync_selection()
        self.variant.set("manual")
        parts = [("Wyrównano fragmenty: {changed}; pominięto: {skipped}. "
                  "Wynik jest przybliżony; sprawdź przed zapisaniem.",
                  {"changed": changed, "skipped": skipped})]
        if self.manual_references and skipped:
            parts.append(" Pominięte fragmenty mogą przekraczać limit ręcznych zmian.")
        self.set_status(*parts)
        self.show_result()

    def remember_edit(self):
        self.undo_stack.append((self.manual_boundaries.copy(), self.manual_shifts.copy(),
                                self.manual_references.copy(), self.manual_splits.copy(),
                                self.manual_merges.copy()))
        if len(self.undo_stack) > 100:
            self.undo_stack.pop(0)

    def undo(self, _event=None):
        if self.busy or self.drag is not None or self.selection_drag is not None:
            return "break"
        if self.result is None or self.manual_image is None or not self.undo_stack:
            self.set_status("Brak zmian do cofnięcia.")
            return "break"
        old_boundaries, old_shifts, _, _, _ = self.undo_stack[-1]
        points = sorted(set(self.manual_boundaries) | set(old_boundaries))
        differences = []
        for start, end in zip(points, points[1:]):
            current = self.manual_shifts[bisect_right(self.manual_boundaries, start) - 1]
            previous = old_shifts[bisect_right(old_boundaries, start) - 1]
            delta = previous - current
            if delta:
                if differences and differences[-1][1] == start and differences[-1][2] == delta:
                    differences[-1] = (differences[-1][0], end, delta)
                else:
                    differences.append((start, end, delta))
        axis, direction = drag_direction(self.orientation)
        regions = [(rows_box(self.result, start, end, self.orientation), delta * direction)
                   for start, end, delta in differences]
        image, messages = self.manual_image, self.messages
        self.set_busy(True)
        self.set_status("Cofanie ostatniej zmiany...")

        def worker():
            try:
                messages.put((shift_image_regions(image, regions, axis), None))
            except (OSError, ValueError, MemoryError) as error:
                messages.put((None, error))

        threading.Thread(target=worker, daemon=True).start()
        self.after(20, self.check_undo)
        return "break"

    def check_undo(self):
        try:
            image, error = self.messages.get_nowait()
        except queue.Empty:
            self.after(20, self.check_undo)
            return
        if error is not None:
            self.set_busy(False)
            self.set_status("Nie udało się cofnąć zmiany.")
            messagebox.showerror(self.tr("Błąd cofania"), translate_detail(self.language, str(error)))
            return
        (self.manual_boundaries, self.manual_shifts, self.manual_references,
         self.manual_splits, self.manual_merges) = self.undo_stack.pop()
        self.manual_image = image
        self.refresh_bands()
        self.set_busy(False)
        self.sync_selection()
        self.variant.set("manual")
        self.set_status("Cofnięto ostatnią zmianę.")
        self.show_result()

    def schedule_preview(self, _event):
        if self.preview_job:
            self.after_cancel(self.preview_job)
        self.preview_job = self.after(150, self.scheduled_preview)

    def scheduled_preview(self):
        self.preview_job = None
        self.show_result()

    def show_result(self, anchor=None):
        if self.preview_job:
            self.after_cancel(self.preview_job)
            self.preview_job = None
        if self.result is None:
            if self.busy:
                title, hint = "Analizowanie zdjęcia", "Przygotowujemy podgląd. To może chwilę potrwać."
            elif self.files:
                title, hint = "Podgląd niedostępny", "Spróbuj wybrać zdjęcie referencyjne lub otwórz inny plik."
            else:
                title, hint = "Twoje zdjęcia pozostają na komputerze", "Otwórz zdjęcie lub folder, aby rozpocząć."
            for canvas in (self.left, self.right):
                canvas.delete("all")
                canvas.configure(scrollregion=(0, 0, canvas.winfo_width(), canvas.winfo_height()))
                x, y = canvas.winfo_width() / 2, canvas.winfo_height() / 2
                canvas.create_text(x, y - 14, text=self.tr(title), fill="#e2edf9",
                                   font=("Segoe UI", 11, "bold"), width=max(1, canvas.winfo_width() - 24))
                canvas.create_text(x, y + 14, text=self.tr(hint), fill="#a5b8ce",
                                   font=("Segoe UI", 9), width=max(1, canvas.winfo_width() - 24))
            return
        if self.drag is not None:
            return
        anchors = {}
        for canvas in (self.left, self.right):
            if canvas not in self.geometry_by_canvas:
                continue
            x, y = ((anchor[1], anchor[2]) if anchor and anchor[0] is canvas
                    else (canvas.winfo_width() / 2, canvas.winfo_height() / 2))
            left, top, sx, sy = self.geometry_by_canvas[canvas]
            anchors[canvas] = ((canvas.canvasx(x) - left) / sx,
                               (canvas.canvasy(y) - top) / sy, x, y)
        selected = self.selected_image()
        if selected is None:
            return
        for canvas, image in ((self.left, self.result.original), (self.right, selected)):
            viewport_width, viewport_height = max(1, canvas.winfo_width()), max(1, canvas.winfo_height())
            fit = min(viewport_width / image.width, viewport_height / image.height, 1.0)
            scale = fit * (self.zoom if canvas is self.zoom_canvas else 1.0)
            size = (max(1, round(image.width * scale)), max(1, round(image.height * scale)))
            left = max(0, (viewport_width - size[0]) / 2)
            top = max(0, (viewport_height - size[1]) / 2)
            sx, sy = size[0] / image.width, size[1] / image.height
            self.geometry_by_canvas[canvas] = (left, top, sx, sy)
            region_width = max(viewport_width, size[0])
            region_height = max(viewport_height, size[1])
            tiled = max(size) > 12288 or size[0] * size[1] > 32_000_000
            self.preview_source_by_canvas[canvas] = (image, size, tiled)
            canvas.delete("all")
            canvas.configure(scrollregion=(0, 0, region_width, region_height))
            canvas.create_image(left, top, anchor="nw", tags="preview_image")
            if canvas is self.left:
                for index, row in enumerate(self.manual_boundaries[1:-1], 1):
                    if row in self.manual_merges:
                        continue
                    if (row in self.manual_grid and row not in self.result.boundaries
                            and row not in self.manual_splits
                            and self.manual_shifts[index - 1] == self.manual_shifts[index]):
                        continue
                    x1, y1, x2, y2 = rows_box(self.result, row, row + 1, self.orientation)
                    if self.orientation in (1, 2):
                        line = (x1, y1, x2, y1)
                    elif self.orientation in (3, 4):
                        line = (x1, y2, x2, y2)
                    elif self.orientation in (5, 8):
                        line = (x1, y1, x1, y2)
                    else:
                        line = (x2, y1, x2, y2)
                    canvas.create_line(left + line[0] * sx, top + line[1] * sy,
                                       left + line[2] * sx, top + line[3] * sy,
                                       fill="#ee7755" if row in self.result.boundaries else "#55bbdd",
                                       dash=(4, 4))
            self.draw_selection(canvas)
            if canvas in anchors:
                x, y, viewport_x, viewport_y = anchors[canvas]
                canvas.xview_moveto((left + x * sx - viewport_x) / region_width)
                canvas.yview_moveto((top + y * sy - viewport_y) / region_height)
            self.render_preview(canvas)
        self.zoom_text.set(f"{self.zoom:.0%}")
        self.draw_navigation()

    def render_preview(self, canvas):
        if canvas not in self.preview_source_by_canvas or not canvas.find_withtag("preview_image"):
            return
        image, size, tiled = self.preview_source_by_canvas[canvas]
        left, top, sx, sy = self.geometry_by_canvas[canvas]
        if tiled:
            x1 = max(0, int(canvas.canvasx(0) - left) - 128)
            y1 = max(0, int(canvas.canvasy(0) - top) - 128)
            x2 = min(size[0], ceil(canvas.canvasx(canvas.winfo_width()) - left) + 128)
            y2 = min(size[1], ceil(canvas.canvasy(canvas.winfo_height()) - top) + 128)
        else:
            x1, y1, x2, y2 = 0, 0, *size
        box = (x1, y1, x2, y2)
        key = (size, box)
        cached = self.preview_cache.get(canvas)
        if cached is not None and cached[0] is image and cached[1] == key:
            preview, photo = cached[2], cached[3]
        else:
            source_box = (x1 / sx, y1 / sy, x2 / sx, y2 / sy)
            preview = image.resize((x2 - x1, y2 - y1), Image.Resampling.LANCZOS,
                                   box=source_box if tiled else None)
            photo = ImageTk.PhotoImage(preview, master=canvas)
            self.preview_cache[canvas] = (image, key, preview, photo)
        self.preview_by_canvas[canvas] = preview
        self.preview_origin_by_canvas[canvas] = (x1, y1)
        canvas.coords("preview_image", left + x1, top + y1)
        canvas.itemconfigure("preview_image", image=photo)

    def refresh_scrolled_preview(self, canvas):
        self.preview_scroll_jobs.pop(canvas, None)
        if self.result is not None and self.drag is None:
            self.render_preview(canvas)

    def preview_scrolled(self, canvas, scrollbar, first, last):
        scrollbar.set(first, last)
        self.draw_navigation()
        source = self.preview_source_by_canvas.get(canvas)
        if source is not None and source[2] and canvas not in self.preview_scroll_jobs:
            self.preview_scroll_jobs[canvas] = self.after_idle(self.refresh_scrolled_preview, canvas)

    def draw_navigation(self):
        if (self.result is None or self.zoom_canvas is None
                or not hasattr(self, "right")):
            return
        overview = self.left if self.zoom_canvas is self.right else self.right
        overview.delete("navigation")
        if (self.zoom <= 1 or self.zoom_canvas not in self.geometry_by_canvas
                or overview not in self.geometry_by_canvas):
            return
        canvas = self.zoom_canvas
        left, top, sx, sy = self.geometry_by_canvas[canvas]
        width, height = self.result.original.size
        x1 = max(0, min(width, (canvas.canvasx(0) - left) / sx))
        y1 = max(0, min(height, (canvas.canvasy(0) - top) / sy))
        x2 = max(0, min(width, (canvas.canvasx(canvas.winfo_width()) - left) / sx))
        y2 = max(0, min(height, (canvas.canvasy(canvas.winfo_height()) - top) / sy))
        left, top, sx, sy = self.geometry_by_canvas[overview]
        overview.create_rectangle(left + x1 * sx, top + y1 * sy,
                                  left + x2 * sx, top + y2 * sy,
                                  outline="#ff2020", width=3, tags="navigation")

    def start_navigation(self, event):
        canvas = event.widget
        if (canvas is self.zoom_canvas or self.busy or self.drag is not None
                or self.selection_drag is not None or event.state & 0x5):
            return False
        items = canvas.find_withtag("navigation")
        if not items:
            return False
        x, y = canvas.canvasx(event.x), canvas.canvasy(event.y)
        x1, y1, x2, y2 = canvas.coords(items[0])
        margin = 5
        if not (x1 - margin <= x <= x2 + margin and y1 - margin <= y <= y2 + margin):
            return False
        target = self.zoom_canvas
        self.navigation_drag = (canvas, x, y, target.canvasx(0), target.canvasy(0))
        return True

    def move_navigation(self, event):
        overview, x, y, target_x, target_y = self.navigation_drag
        if event.widget is not overview:
            return
        _, _, overview_sx, overview_sy = self.geometry_by_canvas[overview]
        _, _, target_sx, target_sy = self.geometry_by_canvas[self.zoom_canvas]
        region = self.zoom_canvas.cget("scrollregion").split()
        width, height = float(region[2]) - float(region[0]), float(region[3]) - float(region[1])
        self.zoom_canvas.xview_moveto((target_x + (overview.canvasx(event.x) - x)
                                       / overview_sx * target_sx) / width)
        self.zoom_canvas.yview_moveto((target_y + (overview.canvasy(event.y) - y)
                                       / overview_sy * target_sy) / height)
        self.draw_navigation()

    def start_pan(self, event):
        canvas = event.widget
        canvas.scan_mark(event.x, event.y)
        self.pan_drag = {"canvas": canvas, "x": event.x, "y": event.y, "moved": False}

    def move_pan(self, event):
        if self.pan_drag is None or event.widget is not self.pan_drag["canvas"]:
            return
        if abs(event.x - self.pan_drag["x"]) > 3 or abs(event.y - self.pan_drag["y"]) > 3:
            self.pan_drag["moved"] = True
        event.widget.scan_dragto(event.x, event.y, gain=1)

    def finish_pan(self, event):
        if self.pan_drag is None or event.widget is not self.pan_drag["canvas"]:
            return
        pan = self.pan_drag
        self.pan_drag = None
        if (pan["moved"] or abs(event.x - pan["x"]) > 3 or abs(event.y - pan["y"]) > 3
                or self.busy or self.result is None or self.drag is not None
                or self.selection_drag is not None or self.navigation_drag is not None
                or event.widget not in self.geometry_by_canvas):
            return
        canvas = event.widget
        left, top, sx, sy = self.geometry_by_canvas[canvas]
        row = row_at_point(self.result, (canvas.canvasx(event.x) - left) / sx,
                           (canvas.canvasy(event.y) - top) / sy, self.orientation)
        ranges = self.selected_ranges()
        if row is None or not any(start <= row < end for start, end in ranges):
            return
        boundaries = self.selectable_boundaries()
        if (len(ranges) != 1 or ranges[0][0] not in boundaries or ranges[0][1] not in boundaries
                or boundaries.index(ranges[0][1]) - boundaries.index(ranges[0][0]) != 2):
            self.set_status("Zaznacz dokładnie dwa sąsiadujące pasy, aby je połączyć.")
            return
        index = boundaries.index(ranges[0][0])
        self.remember_edit()
        self.manual_merges.add(boundaries[index + 1])
        self.refresh_bands()
        self.set_busy(False)
        self.sync_selection()
        self.variant.set("manual")
        self.set_status("Połączono pasy bez zmiany obrazu. Cofnij (Ctrl+Z), aby rozdzielić.")
        self.show_result()

    def draw_selection(self, canvas):
        canvas.delete("selection")
        if self.result is None or self.variant.get() != "manual":
            return
        left, top, sx, sy = self.geometry_by_canvas[canvas]
        for start, end in self.selected_ranges():
            x1, y1, x2, y2 = rows_box(self.result, start, end, self.orientation)
            active = (start, end) == (self.selection_start, self.selection_end)
            canvas.create_rectangle(left + x1 * sx, top + y1 * sy, left + x2 * sx,
                                    top + y2 * sy, outline="#ffcc00" if active else "#55bbff",
                                    width=2, tags="selection",
                                    fill="#ffff00" if canvas is self.left else "",
                                    stipple="gray75" if canvas is self.left else "")
        canvas.tag_raise("navigation")

    def change_zoom(self, factor, event=None):
        if (self.result is None or self.drag is not None or self.selection_drag is not None
                or self.navigation_drag is not None):
            return "break"
        if event is not None:
            self.zoom_canvas = event.widget
        self.zoom = min(128.0, max(0.25, self.zoom * factor))
        anchor = (event.widget, event.x, event.y) if event else None
        self.show_result(anchor)
        return "break"

    def wheel_zoom(self, event):
        return self.change_zoom(1.25 if event.delta > 0 else 1 / 1.25, event)

    def fit_zoom(self):
        if (self.result is not None and self.drag is None and self.selection_drag is None
                and self.navigation_drag is None):
            self.zoom = 1.0
            self.show_result()

    def select_all(self, event):
        if (event.widget.winfo_toplevel() is not self
                or isinstance(event.widget, (tk.Entry, ttk.Entry, tk.Text))
                or self.busy or self.result is None or self.drag is not None
                or self.selection_drag is not None or self.navigation_drag is not None):
            return
        self.set_selection_ranges([(0, self.result.pixels.shape[0])], 0)
        self.sync_selection()
        self.variant.set("manual")
        self.show_result()
        return "break"

    def selection_point(self, event):
        canvas = event.widget
        left, top, sx, sy = self.geometry_by_canvas[canvas]
        width, height = self.result.original.size
        x, y = canvas.canvasx(event.x), canvas.canvasy(event.y)
        dx = max(left - x, 0, x - (left + width * sx))
        dy = max(top - y, 0, y - (top + height * sy))
        if max(dx, dy) >= 10:
            self.set_selection_ranges([], -1)
            self.band.set("")
            self.sync_selection()
            self.show_result()
            return None
        outside = not (left <= x < left + width * sx and top <= y < top + height * sy)
        x = min(width - 1e-9, max(0, (x - left) / sx))
        y = min(height - 1e-9, max(0, (y - top) / sy))
        return row_at_point(self.result, x, y, self.orientation), outside

    def start_drag(self, event):
        canvas = event.widget
        if (self.busy or self.result is None or self.selection_drag is not None
                or canvas not in self.geometry_by_canvas):
            return
        point = self.selection_point(event)
        if point is None:
            return
        row, outside = point
        if outside:
            self.start_selection(event, from_edge=True)
            return
        if self.start_navigation(event):
            return
        if event.state & 0x1:
            self.start_selection(event, from_shift=True)
            return
        boundaries = self.selectable_boundaries()
        index = bisect_right(boundaries, row) - 1
        if event.state & 0x4:
            first, last = boundaries[index:index + 2]
            self.set_selection_ranges(toggle_range(self.selected_ranges(), first, last), row)
            self.sync_selection()
            self.variant.set("manual")
            self.show_result()
            return
        self.band.current(index)
        self.select_band(preserve=True, row=row)
        drag = self.create_overlay(canvas, self.active_index(), "canvas")
        if drag is None:
            return
        drag["start_x"] = canvas.canvasx(event.x)
        drag["start_y"] = canvas.canvasy(event.y)
        drag["index"] = index
        self.drag = drag

    def choose_split_side(self, event, first_enabled, second_enabled, apply_choice):
        if self.split_menu is not None:
            self.split_menu.destroy()
        menu = tk.Menu(self, tearoff=False)
        self.split_menu = menu
        labels = (("Scal do góry", "Scal do dołu") if self.orientation <= 4
                  else ("Scal w lewo", "Scal w prawo"))
        for value, label, enabled in zip(("first", "second"), labels,
                                          (first_enabled, second_enabled)):
            menu.add_command(label=self.tr(label), command=lambda v=value: apply_choice(v),
                             state="normal" if enabled else "disabled")
        menu.add_separator()
        menu.add_command(label=self.tr("Anuluj"), command=menu.unpost)
        self.pending_split_popup = (event.widget, menu, event.x_root, event.y_root)

    def split_band(self, event):
        canvas = event.widget
        if (self.busy or self.result is None or self.drag is not None
                or self.selection_drag is not None or self.navigation_drag is not None
                or canvas not in self.geometry_by_canvas):
            return "break"
        point = self.selection_point(event)
        if point is None:
            return "break"
        row, outside = point
        if outside or event.state & 0x5 or self.selected_ranges() != [(row, row + 1)]:
            self.start_selection(event)
            return "break"
        boundaries = self.selectable_boundaries(use_small_segments=False)
        index = bisect_right(boundaries, row) - 1
        start, end = boundaries[index:index + 2]
        if end - start < 2:
            messagebox.showinfo(self.tr("Podziel pas"), self.tr("Tego pasa nie można już podzielić."),
                                parent=self)
            return "break"
        reversed_axis = self.orientation in (3, 4, 6, 7)
        first_cut = row if reversed_axis else row + 1
        second_cut = row + 1 if reversed_axis else row
        first_enabled = start < first_cut < end
        second_enabled = start < second_cut < end
        result = self.result
        image = self.manual_image
        original_boundaries = self.manual_boundaries.copy()
        original_shifts = self.manual_shifts.copy()
        original_splits = self.manual_splits.copy()
        original_merges = self.manual_merges.copy()

        def apply_choice(choice):
            if (self.busy or self.result is not result or self.manual_image is not image
                    or self.manual_boundaries != original_boundaries or self.manual_shifts != original_shifts
                    or self.manual_splits != original_splits or self.manual_merges != original_merges
                    or self.selected_ranges() != [(row, row + 1)]):
                self.set_status("Nie można podzielić pasa: obraz lub zaznaczenie uległy zmianie.")
                return
            if choice == "first" and first_enabled:
                cut = first_cut
            elif choice == "second" and second_enabled:
                cut = second_cut
            else:
                raise ValueError("Nieprawidłowy kierunek podziału pasa.")
            self.remember_edit()
            if cut not in self.manual_boundaries:
                index = bisect_right(self.manual_boundaries, cut) - 1
                self.manual_boundaries.insert(index + 1, cut)
                self.manual_shifts.insert(index + 1, self.manual_shifts[index])
            self.manual_splits.add(cut)
            self.manual_merges.discard(cut)
            selected = (start, cut) if row < cut else (cut, end)
            self.set_selection_ranges([selected], row)
            self.refresh_bands()
            self.set_busy(False)
            self.sync_selection()
            self.variant.set("manual")
            self.set_status("Podzielono pas. Cofnij (Ctrl+Z), aby usunąć podział.")
            self.show_result()

        self.choose_split_side(event, first_enabled, second_enabled, apply_choice)
        return "break"

    def start_selection(self, event, *, from_shift=False, from_edge=False):
        canvas = event.widget
        if (self.busy or self.result is None or self.drag is not None
                or self.selection_drag is not None or self.navigation_drag is not None
                or canvas not in self.geometry_by_canvas):
            return
        point = self.selection_point(event)
        if point is None:
            return
        row, _ = point
        base = self.selected_ranges() if event.state & 0x4 else None
        click_anchor = (self.anchor_row if from_shift and base is None
                        and 0 <= self.anchor_row < self.result.pixels.shape[0] else None)
        self.selection_drag = {"canvas": canvas, "anchor": row, "base": base,
                               "button": 1 if from_shift or from_edge else 3,
                               "click_anchor": click_anchor, "moved": False}
        ranges = toggle_range(base, row, row + 1) if base is not None else [(row, row + 1)]
        self.set_selection_ranges(ranges, row)
        self.sync_selection()
        self.variant.set("manual")
        self.show_result()

    def move_selection(self, event):
        if (self.selection_drag is None or self.result is None
                or event.widget is not self.selection_drag["canvas"]):
            return
        drag = self.selection_drag
        canvas, anchor, base = drag["canvas"], drag["anchor"], drag["base"]
        left, top, sx, sy = self.geometry_by_canvas[canvas]
        width, height = self.result.original.size
        x = min(width - 1e-9, max(0, (canvas.canvasx(event.x) - left) / sx))
        y = min(height - 1e-9, max(0, (canvas.canvasy(event.y) - top) / sy))
        row = row_at_point(self.result, x, y, self.orientation)
        assert row is not None
        drag["moved"] |= row != anchor
        start, end = min(anchor, row), max(anchor, row) + 1
        ranges = toggle_range(base, start, end) if base is not None else [(start, end)]
        if ranges == self.selected_ranges():
            return
        self.set_selection_ranges(ranges, anchor)
        self.sync_selection()
        for preview in (self.left, self.right):
            self.draw_selection(preview)

    def finish_selection(self, event):
        if (event.num == 3 and self.pending_split_popup is not None
                and event.widget is self.pending_split_popup[0]):
            _, menu, x, y = self.pending_split_popup
            self.pending_split_popup = None

            def post_menu():
                if self.split_menu is menu and menu.winfo_exists():
                    try:
                        menu.tk_popup(x, y)
                    finally:
                        menu.grab_release()

            self.after_idle(post_menu)
            return "break"
        if (self.selection_drag is None or event.widget is not self.selection_drag["canvas"]
                or event.num != self.selection_drag["button"]):
            return
        self.move_selection(event)
        drag = self.selection_drag
        if drag["click_anchor"] is not None and not drag["moved"]:
            anchor, row = drag["click_anchor"], drag["anchor"]
            self.set_selection_ranges([(min(anchor, row), max(anchor, row) + 1)], anchor)
            self.sync_selection()
        self.selection_drag = None
        self.show_result()

    def create_overlay(self, canvas, index, mode):
        if self.result is None or canvas not in self.geometry_by_canvas:
            return None
        if self.preview_source_by_canvas[canvas][2]:
            self.render_preview(canvas)
        left, top, sx, sy = self.geometry_by_canvas[canvas]
        preview = self.preview_by_canvas[canvas]
        preview_x, preview_y = self.preview_origin_by_canvas[canvas]
        photos, items = [], []
        for start, end in self.selected_ranges():
            x1, y1, x2, y2 = rows_box(self.result, start, end, self.orientation)
            crop = (max(0, int(x1 * sx) - preview_x), max(0, int(y1 * sy) - preview_y),
                    min(preview.width, ceil(x2 * sx) - preview_x),
                    min(preview.height, ceil(y2 * sy) - preview_y))
            if crop[2] <= crop[0] or crop[3] <= crop[1]:
                continue
            photo = ImageTk.PhotoImage(preview.crop(crop), master=canvas)
            origin_x, origin_y = left + preview_x + crop[0], top + preview_y + crop[1]
            item = canvas.create_image(origin_x, origin_y, image=photo, anchor="nw", tags="drag")
            photos.append(photo)
            items.append((item, origin_x, origin_y))
        if not items:
            return None
        self.drag_photo = photos
        axis, direction = drag_direction(self.orientation)
        return {
            "canvas": canvas, "item": items[0][0], "items": items, "axis": axis, "direction": direction,
            "scale": sx if axis == "x" else sy,
            "shift": self.manual_shifts[index], "mode": mode,
        }

    def move_drag(self, event):
        if self.navigation_drag is not None:
            self.move_navigation(event)
            return
        if self.selection_drag is not None and self.selection_drag["button"] == 1:
            self.move_selection(event)
            return
        if (self.drag is None or self.drag["mode"] != "canvas"
                or event.widget is not self.drag["canvas"] or self.result is None):
            return
        drag = self.drag
        canvas = drag["canvas"]
        distance = ((canvas.canvasx(event.x) - drag["start_x"]) if drag["axis"] == "x"
                    else (canvas.canvasy(event.y) - drag["start_y"]))
        shift = drag["shift"] + round(distance / drag["scale"] * drag["direction"])
        lower, upper = self.shift_limits(self.active_index())
        shift = max(lower, min(upper, shift))
        self.offset.set(str(shift))
        self.shift_slider.set(shift)
        self.move_overlay(shift)

    def move_overlay(self, shift):
        if self.drag is None:
            return
        drag = self.drag
        canvas = drag["canvas"]
        visual = (shift - drag["shift"]) * drag["scale"] * drag["direction"]
        for item, origin_x, origin_y in drag["items"]:
            canvas.coords(item, origin_x + (visual if drag["axis"] == "x" else 0),
                          origin_y + (visual if drag["axis"] == "y" else 0))

    def finish_drag(self, event):
        if self.navigation_drag is not None:
            if event.widget is self.navigation_drag[0]:
                self.move_navigation(event)
                self.navigation_drag = None
            return
        if self.selection_drag is not None and self.selection_drag["button"] == 1:
            self.finish_selection(event)
            return
        if self.drag is None or self.drag["mode"] != "canvas" or event.widget is not self.drag["canvas"]:
            return
        self.move_drag(event)
        clicked = int(self.offset.get()) == self.drag["shift"]
        index = self.drag["index"]
        self.drag["canvas"].delete("drag")
        self.drag = None
        self.drag_photo = None
        if clicked:
            boundaries = self.selectable_boundaries()
            self.set_selection_ranges([tuple(boundaries[index:index + 2])], self.anchor_row)
            self.sync_selection()
        self.apply_shift()

    def selected_image(self):
        if self.result is None:
            return None
        if self.variant.get() == "manual":
            return self.manual_image
        if self.variant.get() == "advanced":
            return self.advanced_result.image if self.advanced_result is not None else None
        return getattr(self.result, self.variant.get())

    def save(self):
        if self.result is None:
            return
        image = self.selected_image()
        if image is None:
            messagebox.showerror(self.tr("Brak wyniku"), self.tr("Wybrany wariant nie jest gotowy do zapisania."))
            return
        source = self.files[self.index]
        extension = source.suffix if source.suffix.lower() in (".jpg", ".jpeg") else ".jpg"
        path = filedialog.asksaveasfilename(
            defaultextension=extension, initialfile=source.stem + self.tr("_rekonstrukcja") + extension,
            filetypes=[(self.tr("Obraz JPEG"), "*.jpg *.jpeg"), (self.tr("Obraz PNG"), "*.png")],
            confirmoverwrite=False)
        if not path:
            return
        suffix = Path(path).suffix.lower()
        if suffix not in (".jpg", ".jpeg", ".png"):
            messagebox.showerror(self.tr("Nieprawidłowa nazwa"),
                                 self.tr("Plik wynikowy musi mieć rozszerzenie .jpg, .jpeg lub .png."))
            return
        try:
            with open(path, "xb") as output:
                if suffix == ".png":
                    image.save(output, format="PNG")
                else:
                    save_jpeg(image, output)
        except FileExistsError:
            messagebox.showerror(self.tr("Plik istnieje"),
                                 self.tr("Wybierz nową nazwę. Istniejące pliki nie są nadpisywane."))
            return
        except (OSError, ValueError) as error:
            messagebox.showerror(self.tr("Błąd zapisu"),
                                 self.tr("{error}\nPlik wynikowy może być niekompletny.",
                                         error=translate_detail(self.language, str(error))))
            return
        self.set_status(("Zapisano: {path}. Oryginał pozostaje bez zmian.", {"path": path}))


if __name__ == "__main__":
    App().mainloop()
