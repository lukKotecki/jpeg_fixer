# JPEG Fixer

English | [Polski](README.pl.md)

JPEG Fixer is an experimental Windows application for comparing attempts to reconstruct damaged JPEG photographs. It works locally and does not upload images.

**Keep the originals.** Reconstruction is approximate: it can miss damage, introduce artifacts or make an image worse. Missing data cannot be recovered reliably. Inspect every result before relying on it.

## Screenshots

The screenshots below show real damaged photographs and automatic attempts to repair them. Filenames displayed in the screenshots have been replaced with example names. Results are approximate and may contain artifacts; recovery of lost data is not guaranteed.

![Town square photograph before and after a repair attempt](docs/screenshots/example-photo-1-en.png)

![Indoor photograph before and after a repair attempt](docs/screenshots/example-photo-2-en.png)

<details>
<summary>Interface with a generated illustration</summary>

![JPEG Fixer interface with a generated illustration](docs/screenshots/interface-en.png)

</details>

## Language

The interface currently starts in Polish. Use the **English / Polski** selector at the top, between **Cofnij** and **Zapisz wynik**, to switch languages without losing edits. The choice lasts until the application is closed. Batch reports use the language selected when processing starts.

## Install and run from scratch on Windows

The ready-made [JPEG_Fixer.exe](JPEG_Fixer.exe) starts the application directly on Windows, without a console or a separate Python command. The current build was tested on Windows with Python 3.15.3.

Download the EXE from a GitHub release or build it again from source:

```powershell
.\build_exe.ps1
```

The script installs PyInstaller and creates `JPEG_Fixer.exe` in the project directory.

### Run from source

1. **Install Python 3.10 or later.** Download and run the installer from the [Python downloads page for Windows](https://www.python.org/downloads/windows/). Also install `pip`, the `py` launcher and Tcl/Tk (`tkinter`) if the installer offers those options. After installation, open a new PowerShell window and check the version:

   ```powershell
   py --version
   ```

2. **Download the project.** On the GitHub repository page choose **Code → Download ZIP**, then extract the archive. Git is not needed to run the application.

3. **Open PowerShell in the project directory.** In File Explorer, open the extracted folder containing `app.py` and `requirements.txt`. Click the address bar, type `powershell` and press Enter.

4. **Create a local environment and install dependencies.** In that PowerShell window, run:

   ```powershell
   py -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   ```

   This downloads NumPy and Pillow. There is no need to activate the environment or change PowerShell's script execution settings.

5. **Start the application:**

   ```powershell
   .\.venv\Scripts\python.exe app.py
   ```

For later launches, open PowerShell in the same project directory and run only the final command again.

### Installation troubleshooting

- If `py` is not recognized, close and reopen PowerShell. If `python --version` works and reports at least version 3.10, use `python -m venv .venv` instead of `py -m venv .venv`; the remaining commands stay the same. Otherwise, repair the Python and launcher installation.
- If dependency installation fails, check your internet connection and confirm that the terminal is open in the directory containing `requirements.txt`.
- If Tkinter is missing, run `.\.venv\Scripts\python.exe -m tkinter`. If a test window does not open, modify or reinstall Python with Tcl/Tk support, then create the `.venv` environment again.

### First use

Choose **Open image** or **Open folder**. The application analyzes the image and shows a reconstruction attempt alongside the original. Select a result and alignment method above the previews; band editing and zoom controls are below them. The arrows beside the folder button navigate between photos and the counter shows the current position.

Under **Alignment — band orientation**, choose **Automatic**, **Horizontal**, or **Vertical** relative to the displayed image after EXIF rotation. Automatic detection compares both axes heuristically and can be wrong; the chosen orientation is reported after analysis. Changing it reanalyzes the image and asks for confirmation before discarding manual edits and undo history. The choice remains active when navigating between images.

Use **Save result** to create a separate file. By default it is a JPEG with the same extension as the original. Choose PNG by entering a `.png` extension.

### Reference image

Open a damaged image or folder, then choose **Select reference** and select a valid JPEG from the same camera, ideally with the same settings and resolution. A reference can also be chosen when opening the damaged image fails. The application attempts to use JPEG tables from the reference while retaining the damaged image data. The reference remains selected while navigating the current folder; **Remove reference** returns to ordinary analysis. Opening another image or folder clears it. Batch repair does not use a reference.

Dimensions are taken from the damaged header when available and compatible; otherwise they come from the reference. The application reports which source was used. If the original cannot be decoded, the left preview is empty and marked unavailable. Reference metadata is not copied. An ambiguous image-data start or incompatible headers cause the attempt to be rejected.

Matching identifiers and sampling do not guarantee correct tables or image content: different camera settings can produce artifacts and incorrect colors. A result using reference dimensions or tables can be wrong even if it opens successfully. Both original files remain unchanged.

### Batch folder repair

**Repair folder** opens a form for an existing input folder and an output folder. After **Start**, progress shows the number of completed files and the current filename. An individual image can take longer to analyze, so progress may pause during that image.

![Batch folder repair form](docs/screenshots/batch-en.png)

The form has a separate automatic, horizontal, or vertical band orientation setting. It affects detection and repair of every image even when additional alignment is off; the report records the orientation used. The setting is locked during processing.

**More sensitive band detection (experimental)** scans every row instead of every 8 pixels to find displaced seams off the standard grid. It may add boundaries but still requires discontinuity evidence; it is off by default.

**Align automatically detected bands** is on by default. It applies the same additional contextual alignment as **Align whole image** for an individual image. The report lists the total fragment changes leading to the result and skipped fragments, including the stationary reference fragment. Alignment is approximate and can skip uncertain fragments or introduce artifacts.

If the output folder already contains files matching the selected photos' output names, a prompt appears before processing: **Replace** overwrites existing results, **Skip** skips them, **Keep both** saves new results under numbered names such as `photo_auto (1).jpg`, and **Cancel** stops without changes. Source files are not overwritten, including when both folders are the same.

Wrapped-margin correction drops isolated shifts that conflict with the dominant shifts of neighboring fragments.

Additional automatic alignment checks seam continuity; if the starting continuity is weak and the candidate makes it worse, the change is rejected and the safer result is kept.

**Experimental reconstruction** runs the additional preview variant described below and is off by default. It first performs contextual whole-image alignment and then adds experimental corrections, even if the separate alignment option is off. The report lists band changes, color corrections and interpolated rows. An image without detected band boundaries can still be saved if an experimental alignment or interpolation is performed. Results with interpolated rows are marked with a warning.

Experimental alignment is rejected if it significantly worsens continuity at a previously well-matched seam; the report notes when the safer baseline was kept. This guard prevents some bad matches but cannot guarantee improvement for every image.

Results are written as processing proceeds, with an `_auto` suffix and the original JPEG extension. A CSV report is saved in the output folder. **Stop** finishes the current image but does not start another, retaining a partial report. Closing the form during processing also requests a stop; the form can be closed after the current image finishes.

After completion or stopping, **Show report** displays each file's status, output path and details. Selecting a row shows the full description. A filter shows errors, warnings, skipped and unprocessed files. Results saved despite detected limitations or possible loss of detail are marked as saved with a warning; the CSV also lists unprocessed files. A saved result is not proof of a successful reconstruction. Inspect all results, including those without warnings.

Files with no detected band boundaries and no other applied corrections are copied unchanged to the output folder under their original names, without recompression; **Keep both** numbers a conflicting copy. The report marks them as “copied”; the originals remain in place. If analysis encountered limitations, the status also includes a warning. A lack of detected bands does not guarantee that an image is undamaged. Existing output files are skipped by default unless replacement or keeping both was selected. The “saved or copied” summary includes both kinds of outputs. Errors and limitations are recorded in the report. Only the selected folder is processed, not subfolders.

### Experimental reconstruction

Select **Experimental** under **Compare results**. Processing runs locally and can take longer. The resulting variant can be compared and saved; it is calculated from the automatic repair and contextual alignment, not from manual edits.

The algorithm compares structure at detected band boundaries and searches both directions, up to 2,048 pixels and at most 40% of image width. Neighboring matching bands can move together. If the original JPEG contains a matching EXIF thumbnail, it is also used as an approximate reference to align short fragments, including outside detected boundaries. Full-resolution pixels are shifted; thumbnail pixels do not replace image details. Uncertain matches are skipped, and this step is omitted without a matching thumbnail. The algorithm also cautiously adjusts colors at similar boundaries and can interpolate short, visibly empty rows between similar sections.

Interpolation **invents approximate content** from surrounding pixels; it does not recover the original data. The algorithm can miss damage, alter a correct region or worsen the image. Better results and recovery of missing detail are not guaranteed. Compare the variants and keep the original.

### Manual shifting

Click a detected band in either preview or select it from the list. Dashed lines on the original mark detected boundaries. Drag a band or move the slider; the result is recalculated when released. You can also enter an exact pixel offset and press **Apply**. Bands move along their axis; the sign of the shift depends on the working data orientation and EXIF rotation. Dragging shows an approximate preview before recalculation.

In the descriptions below, “rows” and “width” refer to the working axes: for bands displayed vertically, they correspond to image columns and height. The **Top/Bottom** controls adjust selection ends along those axes and can therefore correspond to the sides of the image.

The **Navigation - shortcuts** button opens a window describing keyboard shortcuts, selection and mouse navigation.

**Ctrl+A** selects the whole image. Left- or right-clicking at least 10 screen pixels outside the image clears all selected ranges. Closer to the edge, the row (or column, depending on orientation) of the nearest image pixel is selected.

Manual editing selects **detected bands** by default. **Bands: detected / small** switches between detected bands and fragments of up to 32 rows without changing the automatic correction; earlier manual boundaries are retained. Switching does not change the current selection. Hold **Ctrl** and left-click another fragment to add or deselect it. Disjoint selections are supported. Manual shifts and **Align selection** affect only selected ranges while preserving their existing relative shifts.

Hold the **right mouse button** and drag over either preview to select entire image rows across one or more bands. The selection on the original is shown with a yellow pattern. Drag in either direction, then move the selection by dragging with the left button, using the slider or entering a value. EXIF rotation can make rows appear vertical.

**Double right-click** splits the larger band at the selected row or column. In the menu at the pointer, choose which part includes the 1-pixel strip: up/down or left/right, according to the displayed orientation. The chosen part becomes selected; a direction is disabled if it would leave an empty band. **Cancel** leaves the split unchanged. Splitting does not move pixels and can be undone with **Ctrl+Z**. The manual boundary remains available after further shifts and changes of band mode.

Select exactly two complete adjacent bands, for example by left-clicking the first and **Ctrl**-clicking the second. Middle-click inside the selection to merge them into one block. The image and existing differences in shifts remain unchanged, and subsequent movement applies to the whole block. The merge can be undone with **Ctrl+Z**, or the band can be split again.

Alternatively, hold **Shift** and left-drag to select a range. **Shift + click** selects rows from the last selection anchor to the clicked point; subsequent Shift-clicks keep that anchor. Without an earlier selection, one row is selected.

Hold **Ctrl** while right-dragging, or use **Ctrl + Shift** while left-dragging, to toggle the dragged rows: unselected rows are added and selected rows are deselected. The yellow outline marks the active range and blue outlines mark others. The **Top/Bottom** controls resize only the active range. The slider value refers to the active band, and changing it shifts all selected ranges by the same amount.

**Align selection** compares available rows on both sides of each selected range and looks for matching image structure. The first or last band can be aligned to its sole neighbor. Each continuous range moves as a unit; disjoint ranges are analyzed separately and other rows remain unchanged.

**Align whole image** works independently of the selection. It considers detected boundaries as well as boundaries and shifts created manually, and groups adjacent matching fragments. The reference is the group with the most manually edited rows or, if none were edited, the largest group. Alignment proceeds outward in both directions. If a connection to a neighbor is uncertain, subsequent fragments on that side are skipped until another manually edited fragment can serve as a new reference.

Whole-image alignment repeats until the result stabilizes, up to eight passes. If changes cycle, it chooses the variant with better agreement at band boundaries; at the pass limit it compares the available variants. Both comparisons include boundaries discovered during alignment. A fragment changed more than once can be counted more than once.

Before contextual alignment, the application may also detect repeated wraparound edges near a margin and align them to the image edge, even when the displacement changes within a detected band. This heuristic requires sufficient evidence, does not work for every image, and can mistake an object edge for wraparound. It does not split manually merged bands.

Both buttons protect manually shifted rows: subsequent automatic corrections cannot move them more than 10% of image width, rounded down to whole pixels, from their last manual position. Matches beyond the limit are skipped. A later manual change establishes a new reference position for the edited rows. Undo also restores the previous references; they are cleared when opening another image or reloading the current one.

The **Auto** checkbox beside **Align whole image** is enabled by default. After each manual shift, it runs the same whole-image alignment as the button. The same references and manual-edit limit apply, so manually shifted rows can also be corrected within that limit. Turn **Auto** off to apply only the manual movement. One undo reverses both the movement and its automatic corrections. If an error occurs, neither part of the operation is applied.

Both alignment operations search in either direction, up to approximately 40% of the band length or 2,048 pixels. They do not require a uniform margin. Uniform or conflicting regions may be skipped; results are approximate and do not restore missing data. Shifted pixels wrap around the opposite edge. The number of changed and skipped fragments appears above the previews. These operations change the manual variant, can be undone and should be checked before saving.

**Top +/−** and **Bottom +/−** expand or shrink the active selection by exactly one pixel row in the working orientation. A selection can begin or end inside a detected band. Only selected rows change when moved; their earlier relative shifts remain intact. Clicking without dragging selects one current band. “Top” and “bottom” can appear at the sides. Blue lines indicate manually created boundaries.

The mouse wheel zooms the preview under the pointer; the other stays fitted and shows a red frame around the visible area. Drag the **frame or its interior** with the left mouse button to move the zoomed view. Left-dragging bands remains available outside the frame and on the zoomed preview; right-button, Shift and Ctrl selection also work inside the frame. **+**, **−** and **Fit** control the most recently zoomed preview (the right one initially). In a narrow window the selection description moves below the buttons. Maximum zoom is 128 times the fitted size. At high zoom, only the visible part of the image is rendered. Scrollbars and middle-button dragging are also available for panning.

Multiple bands can be edited in sequence; the manual variant initially uses the automatic shifts. **Ctrl+Z** or **Undo** reverses the last manual movement or automatic alignment, up to 100 changes. Selection and zoom are not undone. Opening another image or reloading the current one clears undo history. Saving uses the selected variant without selection overlays.

## Limitations

The automatic method attempts to correct brightness and color coefficients before JPEG decoding, then aligns bands using edge similarity. The experimental localized brightness correction is disabled by default because it can mistake valid image content for damage; it does not remove every stripe or recover missing data. The method also detects clear horizontal displacement without a mean brightness change by comparing neighboring rows at block boundaries. These heuristics can miss damage. Coefficient correction supports only certain 8-bit sequential JPEGs without restart markers. Other files receive pixel correction only, which is reported in the application and batch report. Invalid Huffman codes may require approximate interpretation; the application reports their count and the result can contain further artifacts.

This is not a full equivalent of JAR or a guarantee of lossless repair. It can miss damage or incorrectly alter a valid region. Reference-based header reconstruction supports only certain sequential three-channel 8-bit JPEGs with one scan, no restart markers, a preserved compatible scan header and an end marker. RAW files are not supported. Shifts wrap pixels around band edges, and colors can be inaccurate. Missing data cannot be recovered.

JPEG output is re-encoded with lossy compression (quality 95, no chroma subsampling); PNG avoids additional lossy compression. Inspect the results and keep the originals. Output files do not retain the original photograph's metadata. A valid photograph of another scene cannot restore missing data; an intact copy of the same file is the best source.

## Tests

After installing the requirements, run from the project directory:

```powershell
.\.venv\Scripts\python.exe -m unittest -q
```

For a narrow change, you can run only the test for the behavior you changed by using its full name, for example:

```powershell
.\.venv\Scripts\python.exe -m unittest test_app.BandInteractionTests.test_batch_form_validates_folders_and_processes_a_jpeg
```

Run the full suite before a release and after larger changes spanning multiple areas.

GUI tests need an available graphical display. They are skipped when Tkinter cannot open a window.

## Publishing to GitHub

[`.gitignore`](.gitignore) excludes local photo folders, JPEG and PNG files, application reports and common Python environment files. The named screenshots in `docs/screenshots`, including those showing real photographs, are exceptions. These rules do not protect files uploaded manually through a browser or remove files already tracked by Git. Always review the files staged for publication and make sure they are suitable for public release.

If this directory is not yet a Git repository, run:

```powershell
git init
git add .
git status --short
git commit -m "Initial commit"
git branch -M main
git remote add origin https://github.com/YOUR_USERNAME/YOUR_REPOSITORY.git
git push -u origin main
```

Replace the URL with that of your empty repository. Other images are ignored by default; add them deliberately only after checking rights and metadata.

## License

Copyright (c) 2026 mojestrony.pl. This project is available under the [GNU Affero General Public License, version 3 only](LICENSE) (AGPL-3.0-only). Commercial use is permitted under the AGPL terms. For different terms, contact the copyright holder, mojestrony.pl, to discuss a [separate commercial license](LICENSE-COMMERCIAL.md). Dependencies have their own licenses.
