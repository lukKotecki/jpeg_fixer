"""Experimental baseline JPEG DC-predictor correction."""

from dataclasses import dataclass

import numpy as np


class UnsupportedJPEG(ValueError):
    pass


@dataclass
class Component:
    identifier: int
    horizontal: int
    vertical: int
    quantizer: int
    dc_table: int = 0
    ac_table: int = 0


def _huffman(counts: bytes, symbols: bytes):
    table = np.zeros(65536, dtype=np.uint16)
    codes = {}
    code = 0
    offset = 0
    for length, count in enumerate(counts, 1):
        if code + count > 1 << length:
            raise UnsupportedJPEG("Nadmiarowe kody w tablicy Huffmana.")
        for symbol in symbols[offset:offset + count]:
            start = code << (16 - length)
            table[start:start + (1 << (16 - length))] = (length << 8) | symbol
            codes[symbol] = (code, length)
            code += 1
        offset += count
        code <<= 1
    if offset != len(symbols):
        raise UnsupportedJPEG("Nieprawidłowa tablica Huffmana.")
    return table, codes


class BitReader:
    def __init__(self, data: bytes):
        self.data = data
        self.position = 0
        self.buffer = 0
        self.bits = 0
        self.invalid_codes = 0

    def fill(self, count):
        while self.bits < count:
            if self.position >= len(self.data):
                raise UnsupportedJPEG("Przedwczesny koniec danych JPEG.")
            self.buffer = (self.buffer << 8) | self.data[self.position]
            self.position += 1
            self.bits += 8

    def take(self, count):
        if not count:
            return 0
        self.fill(count)
        self.bits -= count
        result = self.buffer >> self.bits
        self.buffer &= (1 << self.bits) - 1
        return result

    def symbol(self, table):
        self.fill(16)
        value = int(table[self.buffer >> (self.bits - 16)])
        length = value >> 8
        if not length:
            self.invalid_codes += 1
            if self.invalid_codes > 64:
                raise UnsupportedJPEG("Zbyt wiele uszkodzonych kodów Huffmana.")
            self.take(17)
            return 0
        self.bits -= length
        self.buffer &= (1 << self.bits) - 1
        return value & 255

    def tell(self):
        return self.position * 8 - self.bits


def _parse(data: bytes):
    if data[:2] != b"\xff\xd8":
        raise UnsupportedJPEG("Brak znacznika JPEG.")
    pos = 2
    components = {}
    quantizers = {}
    huffman = {}
    width = height = 0
    while pos < len(data):
        if data[pos] != 255:
            raise UnsupportedJPEG("Nieprawidłowy nagłówek JPEG.")
        while pos < len(data) and data[pos] == 255:
            pos += 1
        if pos >= len(data):
            raise UnsupportedJPEG("Niepełny nagłówek JPEG.")
        marker = data[pos]
        pos += 1
        if pos + 2 > len(data):
            raise UnsupportedJPEG("Niepełny segment JPEG.")
        length = int.from_bytes(data[pos:pos + 2], "big")
        if length < 2 or pos + length > len(data):
            raise UnsupportedJPEG("Nieprawidłowa długość segmentu JPEG.")
        segment = data[pos + 2:pos + length]
        pos += length
        if marker == 0xDB:
            i = 0
            while i < len(segment):
                spec = segment[i]
                i += 1
                size = 128 if spec >> 4 else 64
                if spec >> 4 > 1 or i + size > len(segment):
                    raise UnsupportedJPEG("Nieprawidłowa tablica kwantyzacji.")
                quantizers[spec & 15] = int.from_bytes(segment[i:i + (2 if size == 128 else 1)], "big")
                i += size
        elif marker == 0xC4:
            i = 0
            while i < len(segment):
                if i + 17 > len(segment):
                    raise UnsupportedJPEG("Niepełna tablica Huffmana.")
                spec = segment[i]
                counts = segment[i + 1:i + 17]
                i += 17
                count = sum(counts)
                if i + count > len(segment):
                    raise UnsupportedJPEG("Niepełna tablica Huffmana.")
                huffman[(spec >> 4, spec & 15)] = _huffman(counts, segment[i:i + count])
                i += count
        elif marker == 0xC0:
            if len(segment) < 6 or segment[0] != 8:
                raise UnsupportedJPEG("Obsługiwane są tylko 8-bitowe obrazy JPEG.")
            height, width, count = int.from_bytes(segment[1:3], "big"), int.from_bytes(segment[3:5], "big"), segment[5]
            if not width or not height or len(segment) != 6 + 3 * count or count != 3:
                raise UnsupportedJPEG("Obsługiwane są tylko trójkanałowe obrazy JPEG.")
            for i in range(count):
                ident, sampling, quant = segment[6 + i * 3:9 + i * 3]
                components[ident] = Component(ident, sampling >> 4, sampling & 15, quant)
        elif marker in (0xC1, 0xC2, 0xC3, 0xC9, 0xCA, 0xCB):
            raise UnsupportedJPEG("Ten typ JPEG nie obsługuje naprawy współczynników.")
        elif marker == 0xDD:
            if segment != b"\x00\x00":
                raise UnsupportedJPEG("JPEG ze znacznikami restartu nie jest obsługiwany.")
        elif marker == 0xDA:
            if not components or len(segment) < 4:
                raise UnsupportedJPEG("Brak danych obrazu.")
            count = segment[0]
            if count != len(components) or len(segment) != 1 + 2 * count + 3 or segment[-3:] != b"\x00\x3f\x00":
                raise UnsupportedJPEG("Obsługiwane są tylko pojedyncze sekwencyjne skany JPEG.")
            scan = []
            for i in range(count):
                ident, tables = segment[1 + i * 2:3 + i * 2]
                if ident not in components:
                    raise UnsupportedJPEG("Nieznany kanał obrazu.")
                comp = components[ident]
                comp.dc_table, comp.ac_table = tables >> 4, tables & 15
                if (0, comp.dc_table) not in huffman or (1, comp.ac_table) not in huffman or comp.quantizer not in quantizers:
                    raise UnsupportedJPEG("Brak wymaganych tablic JPEG.")
                scan.append(comp)
            if [c.identifier for c in scan] != [1, 2, 3]:
                raise UnsupportedJPEG("Nieznany układ kanałów JPEG.")
            if any(not c.horizontal or not c.vertical or c.horizontal > 4 or c.vertical > 4 for c in scan):
                raise UnsupportedJPEG("Nieobsługiwane próbkowanie JPEG.")
            return pos, width, height, scan, quantizers, huffman
    raise UnsupportedJPEG("Nie znaleziono danych obrazu.")


def _scan_data(data: bytes, start: int):
    result = bytearray()
    pos = start
    while pos < len(data):
        if data[pos] != 255:
            result.append(data[pos])
            pos += 1
        elif pos + 1 < len(data) and data[pos + 1] == 0:
            result.append(255)
            pos += 2
        else:
            if pos + 1 >= len(data) or data[pos + 1] != 0xD9:
                raise UnsupportedJPEG("Nieobsługiwany znacznik w danych obrazu.")
            return bytes(result), data[pos:]
    raise UnsupportedJPEG("Brak znacznika końca JPEG.")


def _decode(data, width, height, components, huffman, *, all_positions=False):
    max_h = max(c.horizontal for c in components)
    max_v = max(c.vertical for c in components)
    columns = (width + max_h * 8 - 1) // (max_h * 8)
    rows = (height + max_v * 8 - 1) // (max_v * 8)
    values = {c.identifier: np.zeros((rows * c.vertical, columns * c.horizontal), dtype=np.int32)
              for c in components}
    positions = {}
    predictors = {c.identifier: 0 for c in components}
    reader = BitReader(data + b"\x00\x00")
    for row in range(rows):
        for column in range(columns):
            for c in components:
                dc_table = huffman[(0, c.dc_table)][0]
                ac_table = huffman[(1, c.ac_table)][0]
                for v in range(c.vertical):
                    for h in range(c.horizontal):
                        start = reader.tell()
                        size = reader.symbol(dc_table)
                        if size > 11:
                            raise UnsupportedJPEG("Nieprawidłowy współczynnik DC.")
                        encoded = reader.take(size)
                        diff = encoded if not size or encoded >= 1 << (size - 1) else encoded - (1 << size) + 1
                        predictors[c.identifier] += diff
                        values[c.identifier][row * c.vertical + v, column * c.horizontal + h] = predictors[c.identifier]
                        key = (row, c.identifier)
                        if all_positions or (column < 16 and len(positions.get(key, ())) < 16):
                            positions.setdefault(key, []).append((start, reader.tell(), diff))
                        k = 1
                        while k < 64:
                            symbol = reader.symbol(ac_table)
                            run, size = symbol >> 4, symbol & 15
                            if size == 0:
                                if run != 15:
                                    break
                                k += 16
                            else:
                                k += run + 1
                                reader.take(size)
    if reader.tell() > len(data) * 8:
        raise UnsupportedJPEG("Niepełne dane skanu JPEG.")
    return values, positions, max_v, reader.tell(), reader.invalid_codes


def _encode_dc(diff, codes):
    size = abs(diff).bit_length()
    if size > 11 or size not in codes:
        raise UnsupportedJPEG("Nie można zakodować poprawionego współczynnika DC.")
    code, length = codes[size]
    value = diff if diff >= 0 else diff + (1 << size) - 1
    return [int(bit) for bit in f"{code:0{length}b}"] + (
        [int(bit) for bit in f"{value:0{size}b}"] if size else [])


def _split_delta(positions, delta, codes):
    replacements = []
    remaining = delta
    for first, last, diff in positions:
        target = diff + remaining
        lower, upper = sorted((diff, target))
        candidates = []
        for size in codes:
            if size > 11:
                continue
            intervals = [(0, 0)] if size == 0 else [
                (1 << (size - 1), (1 << size) - 1),
                (-((1 << size) - 1), -(1 << (size - 1))),
            ]
            for start, end in intervals:
                lo, hi = max(lower, start), min(upper, end)
                if lo <= hi:
                    candidates.append(max(lo, min(hi, target)))
        if not candidates:
            continue
        value = min(candidates, key=lambda candidate: abs(target - candidate))
        if value != diff:
            replacements.append((first, last, _encode_dc(value, codes)))
            remaining -= value - diff
        if remaining == 0:
            return replacements
    raise UnsupportedJPEG("Nie można zakodować poprawionego współczynnika DC.")


def _rewrite_scan(data, scan, start, suffix, replacements, end_bit):
    bits = np.unpackbits(np.frombuffer(scan, dtype=np.uint8))
    pieces = []
    cursor = 0
    for first, last, replacement in sorted(replacements):
        pieces.append(bits[cursor:first])
        pieces.append(np.asarray(replacement, dtype=np.uint8))
        cursor = last
    pieces.append(bits[cursor:end_bit])
    packed_bits = np.concatenate(pieces)
    remainder = len(packed_bits) % 8
    if remainder:
        packed_bits = np.concatenate((packed_bits, np.ones(8 - remainder, dtype=np.uint8)))
    packed = np.packbits(packed_bits).tobytes().replace(b"\xff", b"\xff\x00")
    return data[:start] + packed + suffix


def _localized_dc_rows(values, positions, component, quantizer):
    if quantizer != 1:
        return []
    plane = values[component.identifier]
    vertical, horizontal = component.vertical, component.horizontal
    result = []
    for row in range(1, plane.shape[0] // vertical - 1):
        blocks = (plane[row * vertical:(row + 1) * vertical]
                  .reshape(vertical, -1, horizontal).transpose(1, 0, 2).reshape(-1))
        entries = positions[(row, component.identifier)]
        candidates = []
        for index in range(16, len(entries) - 63):
            diff = entries[index][2]
            if abs(diff) < 1024:
                continue
            tail = blocks[index:]
            delta = -2048 if diff > 0 else 2048
            # An 8-bit block with unit DC quantization has a DC range of [-1024, 1016].
            before = np.mean((tail < -1024) | (tail > 1016))
            after = np.mean((tail + delta < -1024) | (tail + delta > 1016))
            if before >= 0.5 and after < 0.2 and after < before * 0.3:
                candidates.append((before - after, index, delta))
        if candidates:
            _, index, delta = max(candidates)
            result.append((row, index, delta))
    return result


def correct_dc(data: bytes, *, allow_localized: bool = False):
    start, width, height, components, quantizers, tables = _parse(data)
    scan, suffix = _scan_data(data, start)
    values, positions, max_v, end_bit, invalid_codes = _decode(
        scan, width, height, components, tables, all_positions=True)
    y = components[0]
    rows = values[y.identifier].shape[0] // y.vertical
    replacements = []
    corrected_rows = []
    for row in range(1, rows):
        plane = values[y.identifier]
        above = plane[row * y.vertical - 1]
        below = plane[row * y.vertical]
        difference = float(np.median(below - above)) * quantizers[y.quantizer] / 8
        chroma = []
        for c in components[1:]:
            plane = values[c.identifier]
            chroma.append(float(np.median(plane[row * c.vertical] - plane[row * c.vertical - 1])))
        if abs(difference) < 12 and all(abs(d * quantizers[c.quantizer] / 8) < 8
                                        for d, c in zip(chroma, components[1:])):
            continue
        for c in components:
            plane = values[c.identifier]
            delta = -int(np.rint(np.median(plane[row * c.vertical] - plane[row * c.vertical - 1])))
            if delta:
                replacements.extend(_split_delta(positions[(row, c.identifier)][:16], delta,
                                                 tables[(0, c.dc_table)][1]))
        corrected_rows.append(row * max_v * 8)
    localized = (_localized_dc_rows(values, positions, y, quantizers[y.quantizer])
                 if allow_localized else [])
    if replacements:
        data = _rewrite_scan(data, scan, start, suffix, replacements, end_bit)
        if localized:
            scan, suffix = _scan_data(data, start)
            values, positions, _, end_bit, _ = _decode(
                scan, width, height, components, tables, all_positions=True)
            localized = _localized_dc_rows(values, positions, y, quantizers[y.quantizer])
    if localized:
        changes = []
        codes = tables[(0, y.dc_table)][1]
        for row, index, delta in localized:
            changes.extend(_split_delta(positions[(row, y.identifier)][index:index + 16], delta, codes))
            changes.extend(_split_delta(positions[(row + 1, y.identifier)][:16], -delta, codes))
            corrected_rows.append(row * max_v * 8)
        data = _rewrite_scan(data, scan, start, suffix, changes, end_bit)
    return data, sorted(set(corrected_rows)), invalid_codes
