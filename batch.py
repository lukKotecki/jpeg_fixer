import csv
import shutil
import time
from pathlib import Path
from typing import Callable

from repair import (_alignment_preserves_seams, _whole_image_quality, advanced_repair,
                    align_ranges, image_orientation, repair, save_jpeg)
from translations import translate, translate_detail

_AUTO_ALIGNMENT_SEAM_QUALITY_FLOOR = 0.6


def existing_batch_outputs(files: list[Path], destination: Path) -> list[Path]:
    existing = set()
    for source in files:
        source_path = source.resolve()
        for output in (destination / f"{source.stem}_auto{source.suffix}",
                       destination / source.name):
            if output.resolve() != source_path and output.exists():
                existing.add(output)
    return sorted(existing, key=lambda path: path.name.casefold())


def _csv_text(value: str) -> str:
    return "'" + value if value.startswith(("=", "+", "-", "@", "\t", "\r")) else value


def _open_batch_output(output: Path, source_paths: set[Path], *,
                       overwrite_existing: bool, keep_existing: bool):
    candidate = output
    number = 0
    while True:
        mode = "wb" if overwrite_existing and candidate.resolve() not in source_paths else "xb"
        try:
            return candidate, candidate.open(mode)
        except FileExistsError:
            if not keep_existing:
                raise
            number += 1
            candidate = output.with_name(f"{output.stem} ({number}){output.suffix}")


def batch_repair(files: list[Path], destination: Path,
                 progress: Callable[[int, int, str], None],
                 stop_requested: Callable[[], bool] | None = None,
                 starting: Callable[[int, int, str], None] | None = None,
                 report_entry: Callable[[tuple[str, str, str, str]], None] | None = None,
                 *, auto_align: bool = False, advanced: bool = False, language: str = "pl",
                 band_orientation: str = "auto", sensitive_detection: bool = False,
                 overwrite_existing: bool = False, keep_existing: bool = False
                 ) -> tuple[Path, int, int, int]:
    if language not in ("en", "pl"):
        raise ValueError("Unsupported language")
    if band_orientation not in ("auto", "horizontal", "vertical"):
        raise ValueError("Nieprawidłowa orientacja pasów.")
    if (not isinstance(overwrite_existing, bool) or not isinstance(keep_existing, bool)
            or overwrite_existing and keep_existing):
        raise ValueError("Nieprawidłowy tryb nadpisywania.")
    def tr(message, **values):
        return translate(language, message, **values)

    source_paths = {path.resolve() for path in files}
    report = destination / f"jpeg_fixer_raport_{time.time_ns()}.csv"
    saved = skipped = errors = 0
    with report.open("x", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow([tr("plik"), "status", tr("wynik"), tr("szczegoly")])
        stream.flush()

        def write_entry(entry: tuple[str, str, str, str]) -> None:
            writer.writerow([_csv_text(value) for value in entry])
            stream.flush()
            if report_entry is not None:
                report_entry(entry)

        for index, path in enumerate(files, 1):
            if stop_requested is not None and stop_requested():
                for remaining in files[index - 1:]:
                    write_entry((remaining.name, tr("nie przetworzono"), "",
                                 tr("Nie rozpoczęto przetwarzania przed zatrzymaniem.")))
                write_entry(("", tr("przerwano"), "",
                             tr("Przetworzono {count} z {total} plików.", count=index - 1, total=len(files))))
                break
            if starting is not None:
                starting(index, len(files), path.name)
            output = destination / f"{path.stem}_auto{path.suffix}"
            try:
                if not overwrite_existing and not keep_existing:
                    existing = existing_batch_outputs([path], destination)
                    if existing:
                        skipped += 1
                        write_entry((path.name, tr("pominięto"), existing[0].name,
                                     tr("Plik wynikowy już istnieje; nie został nadpisany.")))
                        progress(index, len(files), path.name)
                        continue
                if sensitive_detection:
                    result = repair(path, band_orientation=band_orientation,
                                    sensitive_detection=True)
                elif band_orientation == "auto":
                    result = repair(path)
                else:
                    result = repair(path, band_orientation=band_orientation)
                details = tr("Granice: {boundaries}; korekty JPEG: {dc}; przesunięcia: {shifts}",
                             boundaries=len(result.boundaries), dc=len(result.dc_rows),
                             shifts=sum(bool(s) for s in result.shifts))
                details += tr("; orientacja pasów: {orientation}",
                              orientation=tr("Poziome" if image_orientation(result) <= 4 else "Pionowe"))
                if result.dc_error:
                    details += tr("; naprawa współczynników niedostępna: {error}",
                                  error=translate_detail(language, result.dc_error))
                if result.dc_invalid_codes:
                    details += tr("; błędne kody Huffmana: {count}", count=result.dc_invalid_codes)
                if result.clipped:
                    details += tr("; część szczegółów może być nieodwracalnie utracona")
                advanced_result = advanced_repair(result) if advanced else None
                if advanced_result is not None:
                    details += tr("; rekonstrukcja eksperymentalna: wyrównane pasy {aligned}, "
                                  "korekty kolorów {colors}, interpolowane wiersze {rows}",
                                  aligned=advanced_result.aligned_bands, colors=advanced_result.color_bands,
                                  rows=advanced_result.reconstructed_rows)
                    if advanced_result.alignment_rejected:
                        details += tr("; odrzucono pogarszające wyrównanie, zachowano bezpieczniejszy wynik")
                    if advanced_result.reconstructed_rows:
                        details += tr("; interpolowane wiersze są przybliżeniem, nie odzyskanymi danymi")
                if (not result.boundaries and not result.dc_rows and
                        (advanced_result is None or not (advanced_result.aligned_bands
                                                         or advanced_result.reconstructed_rows))):
                    output = destination / path.name
                    output, target = _open_batch_output(
                        output, source_paths, overwrite_existing=overwrite_existing, keep_existing=keep_existing)
                    with target, path.open("rb") as source:
                        shutil.copyfileobj(source, target)
                    saved += 1
                    status = tr("przeniesiono z ostrzeżeniem"
                                if result.dc_error or result.dc_invalid_codes or result.clipped
                                else "przeniesiono")
                    output_name = output.name
                    details += tr("; nie wykryto granic pasów; skopiowano oryginał bez zmian")
                else:
                    image = advanced_result.image if advanced_result is not None else result.aligned
                    if auto_align and advanced_result is not None:
                        details += tr("; wyrównanie kontekstowe wykonano przed rekonstrukcją eksperymentalną")
                    elif auto_align:
                        height = result.pixels.shape[0]
                        orientation = image_orientation(result)
                        candidate, _, _, changed, unchanged = align_ranges(
                            image, orientation, [0, *result.boundaries, height],
                            [0, *result.shifts], [(0, height)], result.boundaries, "context", 0,
                            whole_image=True)
                        seam_regression = changed and not _alignment_preserves_seams(
                            image, candidate, orientation, result.boundaries)
                        baseline_quality = (
                            _whole_image_quality(image, orientation, result.boundaries)
                            / max(1, len(result.boundaries))
                            if seam_regression else 1.0)
                        if seam_regression and baseline_quality < _AUTO_ALIGNMENT_SEAM_QUALITY_FLOOR:
                            changed = 0
                            details += tr("; odrzucono pogarszające wyrównanie, zachowano bezpieczniejszy wynik")
                        else:
                            image = candidate
                        details += tr("; dodatkowe wyrównanie: zmieniono {changed}, pominięto {skipped}",
                                      changed=changed, skipped=unchanged)
                    output, target = _open_batch_output(
                        output, source_paths, overwrite_existing=overwrite_existing, keep_existing=keep_existing)
                    with target:
                        save_jpeg(image, target)
                    saved += 1
                    status = tr("zapisano z ostrzeżeniem"
                              if (result.dc_error or result.dc_invalid_codes or result.clipped
                                  or (advanced_result is not None and advanced_result.reconstructed_rows))
                              else "zapisano")
                    output_name = output.name
                    details += tr("; wynik wymaga oceny wizualnej")
            except FileExistsError:
                skipped += 1
                status, output_name = tr("pominięto"), output.name
                details = tr("Plik źródłowy nie został nadpisany.") if output.resolve() in source_paths else tr(
                    "Plik wynikowy już istnieje; nie został nadpisany.")
            except (OSError, ValueError, MemoryError) as error:
                errors += 1
                status, output_name = tr("błąd"), ""
                details = tr("{error}. Jeśli plik wynikowy powstał, może być niekompletny.",
                             error=translate_detail(language, str(error)))
            write_entry((path.name, status, output_name, details))
            progress(index, len(files), path.name)
    return report, saved, skipped, errors
