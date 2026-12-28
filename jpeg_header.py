"""Rebuild a limited JPEG header using another image's coding tables."""

from jpeg_dc import UnsupportedJPEG, _parse, _scan_data


def _header_segments(data: bytes):
    segments = []
    position = 2
    while position + 4 <= len(data) and data[position] == 0xFF:
        start = position
        while position < len(data) and data[position] == 0xFF:
            position += 1
        if position >= len(data):
            break
        marker = data[position]
        position += 1
        if marker in (0x00, 0xD8, 0xD9) or position + 2 > len(data):
            break
        length = int.from_bytes(data[position:position + 2], "big")
        end = position + length
        if length < 2 or end > len(data):
            break
        payload = data[position + 2:end]
        segments.append((marker, data[start:end], payload))
        position = end
        if marker == 0xDA:
            break
    return segments


def rebuild_header(source: bytes, reference: bytes) -> tuple[bytes, str]:
    reference_scan_start, _, _, _, _, _ = _parse(reference)
    _scan_data(reference, reference_scan_start)
    reference_segments = _header_segments(reference)
    frames = [(raw, payload) for marker, raw, payload in reference_segments if marker == 0xC0]
    scans = [payload for marker, _, payload in reference_segments if marker == 0xDA]
    if len(frames) != 1 or len(scans) != 1:
        raise UnsupportedJPEG("Referencja nie ma obsługiwanego nagłówka JPEG.")
    reference_frame, reference_frame_data = frames[0]
    scan_payload = scans[0]
    scan_header = b"\xff\xda" + (len(scan_payload) + 2).to_bytes(2, "big") + scan_payload

    last_eoi = source.rfind(b"\xff\xd9")
    if last_eoi < 0:
        raise UnsupportedJPEG("W uszkodzonym pliku brakuje końca danych JPEG.")
    candidates = []
    search = 0
    while True:
        position = source.find(scan_header, search)
        if position < 0:
            break
        scan_start = position + len(scan_header)
        try:
            _, suffix = _scan_data(source, scan_start)
        except UnsupportedJPEG:
            search = position + 2
            continue
        if len(source) - len(suffix) == last_eoi:
            candidates.append(position)
        search = position + 2
    if len(candidates) != 1:
        raise UnsupportedJPEG("Nie znaleziono jednoznacznego, zgodnego początku danych obrazu.")
    scan_position = candidates[0]

    source_segments = _header_segments(source)
    if any(marker in (0xC1, 0xC2, 0xC3, 0xC9, 0xCA, 0xCB)
           for marker, _, _ in source_segments):
        raise UnsupportedJPEG("Uszkodzony plik nie jest obsługiwanym sekwencyjnym JPEG.")
    source_frames = [(raw, payload) for marker, raw, payload in source_segments if marker == 0xC0]
    if len(source_frames) > 1:
        raise UnsupportedJPEG("W uszkodzonym nagłówku znaleziono wiele ramek JPEG.")
    frame = reference_frame
    dimensions_note = "Wymiary przyjęto ze zdjęcia referencyjnego."
    if source_frames:
        source_frame, frame_data = source_frames[0]
        if (len(frame_data) != len(reference_frame_data) or frame_data[0] != 8
                or frame_data[5:] != reference_frame_data[5:]
                or not int.from_bytes(frame_data[1:3], "big")
                or not int.from_bytes(frame_data[3:5], "big")):
            raise UnsupportedJPEG("Układ kanałów lub próbkowanie zdjęcia różni się od referencji.")
        frame = source_frame
        dimensions_note = "Wymiary odczytano z uszkodzonego pliku."

    reference_tables = [raw for marker, raw, _ in reference_segments if marker in (0xDB, 0xC4, 0xDD)]
    source_tables = [raw for marker, raw, _ in source_segments if marker in (0xDB, 0xC4, 0xDD)]
    warning = ""
    if source_tables and source_tables != reference_tables:
        warning = " Tablice w obu plikach różnią się; kolory lub dekodowanie mogą być niepoprawne."
    candidate = (b"\xff\xd8" + b"".join(reference_tables) + frame + scan_header
                 + source[scan_position + len(scan_header):])
    return candidate, (f"Użyto tablic z referencji. {dimensions_note}{warning} "
                       "Zgodność nie jest gwarantowana.")
