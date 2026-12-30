import csv
import shutil
import time
from pathlib import Path
from typing import Callable

from repair import advanced_repair, align_ranges, image_orientation, repair, save_jpeg
from translations import translate, translate_detail


def _csv_text(value: str) -> str:
    return "'" + value if value.startswith(("=", "+", "-", "@", "\t", "\r")) else value


def batch_repair(files: list[Path], destination: Path,
                 progress: Callable[[int, int, str], None],
                 stop_requested: Callable[[], bool] | None = None,
                 starting: Callable[[int, int, str], None] | None = None,
                 report_entry: Callable[[tuple[str, str, str, str]], None] | None = None,
                 *, auto_align: bool = False, advanced: bool = False, language: str = "pl",
                 band_orientation: str = "auto"
                 ) -> tuple[Path, int, int, int]:
    if language not in ("en", "pl"):
        raise ValueError("Unsupported language")
    if band_orientation not in ("auto", "horizontal", "vertical"):
        raise ValueError("Nieprawidłowa orientacja pasów.")
    def tr(message, **values):
        return translate(language, message, **values)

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
                result = (repair(path) if band_orientation == "auto"
                          else repair(path, band_orientation=band_orientation))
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
                    details += tr("; rekontrukcja eksperymentalna: wyrównane pasy {aligned}, "
                                  "korekty kolorów {colors}, interpolowane wiersze {rows}",
                                  aligned=advanced_result.aligned_bands, colors=advanced_result.color_bands,
                                  rows=advanced_result.reconstructed_rows)
                    if advanced_result.reconstructed_rows:
                        details += tr("; interpolowane wiersze są przybliżeniem, nie odzyskanymi danymi")
                if (not result.boundaries and not result.dc_rows and
                        (advanced_result is None or not (advanced_result.aligned_bands
                                                         or advanced_result.reconstructed_rows))):
                    output = destination / path.name
                    with path.open("rb") as source, output.open("xb") as target:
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
                        details += tr("; wyrównanie kontekstowe wykonano przed rekontrukcją eksperymentalną")
                    elif auto_align:
                        height = result.pixels.shape[0]
                        image, _, _, changed, unchanged = align_ranges(
                            image, image_orientation(result), [0, *result.boundaries, height],
                            [0, *result.shifts], [(0, height)], result.boundaries, "context", 0,
                            whole_image=True)
                        details += tr("; dodatkowe wyrównanie: zmieniono {changed}, pominięto {skipped}",
                                      changed=changed, skipped=unchanged)
                    with output.open("xb") as target:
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
                details = tr("Plik wynikowy już istnieje; nie został nadpisany.")
            except (OSError, ValueError, MemoryError) as error:
                errors += 1
                status, output_name = tr("błąd"), ""
                details = tr("{error}. Jeśli plik wynikowy powstał, może być niekompletny.",
                             error=translate_detail(language, str(error)))
            write_entry((path.name, status, output_name, details))
            progress(index, len(files), path.name)
    return report, saved, skipped, errors
