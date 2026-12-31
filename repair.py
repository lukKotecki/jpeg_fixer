"""Experimental, non-destructive correction of JPEG band artifacts."""

from dataclasses import dataclass, field
from bisect import bisect_right
from collections import Counter
from io import BytesIO
import logging
from pathlib import Path
import struct
from typing import BinaryIO

import numpy as np
from PIL import Image, ImageOps

from jpeg_dc import UnsupportedJPEG, correct_dc
from jpeg_header import rebuild_header

_LOG = logging.getLogger(__name__)


@dataclass
class Result:
    original: Image.Image
    color: Image.Image
    aligned: Image.Image
    boundaries: list[int]
    shifts: list[int]
    clipped: bool
    pixels: np.ndarray
    exif: bytes
    dc_rows: list[int] = field(default_factory=list)
    dc_error: str | None = None
    dc_invalid_codes: int = 0
    reference_note: str | None = None
    original_available: bool = True
    transposed: bool = False
    thumbnail_exif: bytes = b""


@dataclass
class AdvancedResult:
    image: Image.Image
    aligned_bands: int
    color_bands: int
    reconstructed_rows: int
    alignment_rejected: bool = False


_INVERSE_ORIENTATION = {
    2: Image.Transpose.FLIP_LEFT_RIGHT, 3: Image.Transpose.ROTATE_180,
    4: Image.Transpose.FLIP_TOP_BOTTOM, 5: Image.Transpose.TRANSPOSE,
    6: Image.Transpose.ROTATE_90, 7: Image.Transpose.TRANSVERSE,
    8: Image.Transpose.ROTATE_270,
}
_FORWARD_ORIENTATION = {**_INVERSE_ORIENTATION, 6: Image.Transpose.ROTATE_270,
                        8: Image.Transpose.ROTATE_90}


def image_orientation(result: Result) -> int:
    exif = Image.Exif()
    if result.exif:
        exif.load(result.exif)
    orientation = exif.get(274, 1)
    orientation = orientation if orientation in range(1, 9) else 1
    return (5, 6, 7, 8, 1, 2, 3, 4)[orientation - 1] if result.transposed else orientation


def _boundaries(pixels: np.ndarray, *, sensitive: bool = False) -> list[int]:
    """Find strong discontinuities at JPEG block-row boundaries."""
    height = pixels.shape[0]
    found = []
    start, step = (3, 1) if sensitive else (16, 8)
    for y in range(start, height - 4, step):
        above = pixels[y - 3 : y - 1].astype(np.int16).mean(axis=0)
        below = pixels[y + 1 : y + 3].astype(np.int16).mean(axis=0)
        difference = np.median(below - above, axis=0)
        if abs(difference[0]) >= 12 or max(abs(difference[1:])) >= 8:
            found.append((y, float(np.max(np.abs(difference))), False))
        elif _displaced_boundary(above[:, 0], below[:, 0]):
            found.append((y, 20.0, True))

    # A single discontinuity may trigger adjacent 8-pixel candidates.
    result: list[tuple[int, float, bool]] = []
    for y, score, displaced in found:
        if result and y - result[-1][0] <= 8 and (
                sensitive or not (displaced and result[-1][2])):
            if score > result[-1][1]:
                result[-1] = (y, score, displaced)
        else:
            result.append((y, score, displaced))
    return [y for y, _, _ in result]


def _sensitive_boundaries(pixels: np.ndarray, existing: list[int]) -> list[int]:
    protected = set(existing) | set(_boundaries(pixels))
    additional = {
        boundary for boundary in _boundaries(pixels, sensitive=True)
        if all(abs(boundary - known) > 7 for known in protected)
    }
    return sorted(protected | additional)


def _orientation_score(pixels: np.ndarray, boundaries: list[int]) -> tuple[float, float]:
    displaced = 0
    for y in boundaries:
        above = pixels[y - 3:y - 1, :, 0].astype(np.int16).mean(axis=0)
        below = pixels[y + 1:y + 3, :, 0].astype(np.int16).mean(axis=0)
        displaced += _displaced_boundary(above, below)
    candidates = max(1, pixels.shape[0] // 8)
    return displaced / candidates, len(boundaries) / candidates


def _best_shift(above: np.ndarray, below: np.ndarray) -> int:
    """Estimate a horizontal shift only when edge correlation is convincing."""
    a = above[:, 0].astype(np.float32)
    b = below[:, 0].astype(np.float32)
    if len(a) < 32:
        return 0
    # Smooth block noise before comparing brightness-independent edges.
    kernel = np.ones(8, dtype=np.float32) / 8
    a = np.diff(np.convolve(a, kernel, mode="same")[::4])
    b = np.diff(np.convolve(b, kernel, mode="same")[::4])
    a -= a.mean()
    b -= b.mean()
    if np.linalg.norm(a) < 20 or np.linalg.norm(b) < 20:
        return 0

    max_shift = min(128, len(a) // 4)
    scores = []
    for shift in range(-max_shift, max_shift + 1):
        if shift > 0:
            x, z = a[shift:], b[:-shift]
        elif shift < 0:
            x, z = a[:shift], b[-shift:]
        else:
            x, z = a, b
        norm = np.linalg.norm(x) * np.linalg.norm(z)
        scores.append(float(np.dot(x, z) / norm) if norm else 0.0)
    best = int(np.argmax(scores))
    shift = best - max_shift
    if abs(shift) < 2 or scores[best] < 0.30 or scores[best] < scores[max_shift] + 0.15:
        return 0
    return shift * 4


def _correct(pixels: np.ndarray, boundaries: list[int], align: bool,
             manual_shifts: list[int] | None = None) -> tuple[np.ndarray, list[int]]:
    if manual_shifts is not None and len(manual_shifts) != len(boundaries):
        raise ValueError("Liczba przesunięć nie odpowiada liczbie pasów.")
    corrected = pixels.copy()
    starts = [0, *boundaries]
    ends = [*boundaries, len(pixels)]
    shifts = []
    for i in range(1, len(starts)):
        y, end = starts[i], ends[i]
        above = corrected[y - 3 : y - 1].astype(np.int16).mean(axis=0)
        below = pixels[y + 1 : min(y + 3, end)].astype(np.int16).mean(axis=0)
        if manual_shifts is not None:
            shift = manual_shifts[i - 1]
        else:
            shift = _best_shift(above, below) if align else 0
        shifts.append(shift)
        band = np.roll(pixels[y:end], shift, axis=1) if shift else pixels[y:end]
        below = np.roll(below, shift, axis=0) if shift else below
        offsets = np.median(above - below, axis=0)
        adjusted = band.astype(np.int16) + np.rint(offsets).astype(np.int16)
        corrected[y:end] = np.clip(adjusted, 0, 255).astype(np.uint8)
    return corrected, shifts


def _to_rgb(data: np.ndarray, exif: bytes) -> Image.Image:
    result = Image.fromarray(data, "YCbCr").convert("RGB")
    if exif:
        result.info["exif"] = exif
    result = ImageOps.exif_transpose(result)
    result.info.clear()
    return result


def save_jpeg(image: Image.Image, output: BinaryIO) -> None:
    image.save(output, format="JPEG", quality=95, subsampling=0)


def shift_segments(boundaries: list[int], shifts: list[int], start: int, end: int,
                   delta: int, required_boundaries: list[int]) -> tuple[list[int], list[int]]:
    if (len(boundaries) != len(shifts) + 1 or len(boundaries) < 2
            or boundaries[0] != 0 or not 0 <= start < end <= boundaries[-1]
            or any(a >= b for a, b in zip(boundaries, boundaries[1:]))
            or not set(required_boundaries).issubset(boundaries)):
        raise ValueError("Nieprawidłowy zakres pasów.")
    points = sorted(set(boundaries) | {start, end})
    required = set(required_boundaries)
    new_boundaries = [0]
    new_shifts = []
    for first, last in zip(points, points[1:]):
        index = bisect_right(boundaries, first) - 1
        shift = shifts[index] + (delta if start <= first and last <= end else 0)
        if new_shifts and new_shifts[-1] == shift and first not in required:
            new_boundaries[-1] = last
        else:
            new_shifts.append(shift)
            new_boundaries.append(last)
    return new_boundaries, new_shifts


def _blank_edge_shift(band: np.ndarray, direction: int) -> int:
    if len(band) < 2:
        return 0
    minimum = band.min(axis=0).astype(np.int16)
    maximum = band.max(axis=0).astype(np.int16)
    edge = 0 if direction < 0 else -1
    color = (minimum[edge] + maximum[edge]) // 2
    uniform = np.all((minimum >= color - 12) & (maximum <= color + 12), axis=1)
    if direction > 0:
        uniform = uniform[::-1]
    different = np.flatnonzero(~uniform)
    if not len(different) or different[0] < 2:
        return 0
    return int(different[0]) * direction


def _neighbor_shift(above: np.ndarray, below: np.ndarray, direction: int) -> int:
    if len(above) < 32:
        return 0
    coarse = _best_shift(above[:, None], below[:, None])
    if direction and coarse and coarse * direction < 0:
        return 0
    a, b = np.diff(above), np.diff(below)
    a, b = a - a.mean(), b - b.mean()
    if np.linalg.norm(a) < 20 or np.linalg.norm(b) < 20:
        return 0

    def score(shift: int) -> float:
        if shift > 0:
            x, y = a[shift:], b[:-shift]
        elif shift < 0:
            x, y = a[:shift], b[-shift:]
        else:
            x, y = a, b
        norm = np.linalg.norm(x) * np.linalg.norm(y)
        return float(np.dot(x, y) / norm) if norm else 0.0

    radius = 3 if coarse else 7
    candidates = [s for s in range(coarse - radius, coarse + radius + 1)
                  if s and (not direction or s * direction > 0) and abs(s) <= 512 and abs(s) < len(a)]
    if not candidates:
        return 0
    best = max(candidates, key=score)
    best_score = score(best)
    return best if best_score >= 0.30 and best_score >= score(0) + 0.15 else 0


def _advanced_neighbor_shift(above: np.ndarray, below: np.ndarray) -> int:
    if len(above) < 64 or len(above) != len(below):
        return 0
    kernel = np.ones(3, dtype=np.float64) / 3
    a = np.diff(np.convolve(above, kernel, mode="valid"))
    b = np.diff(np.convolve(below, kernel, mode="valid"))
    size = len(a)
    max_shift = min(2048, int(size * 0.4))
    shifts = np.arange(-max_shift, max_shift + 1)
    lengths = size - np.abs(shifts)
    starts_a = np.maximum(shifts, 0)
    starts_b = np.maximum(-shifts, 0)
    fft_size = 1 << (2 * size - 1).bit_length()
    correlation = np.fft.irfft(np.fft.rfft(a, fft_size) * np.fft.rfft(b[::-1], fft_size),
                               fft_size)[:2 * size - 1]

    def window_sums(values: np.ndarray, starts: np.ndarray) -> np.ndarray:
        sums = np.concatenate(([0.0], np.cumsum(values)))
        return sums[starts + lengths] - sums[starts]

    sum_a, sum_b = window_sums(a, starts_a), window_sums(b, starts_b)
    square_a = window_sums(a * a, starts_a) - sum_a * sum_a / lengths
    square_b = window_sums(b * b, starts_b) - sum_b * sum_b / lengths
    denominator = np.sqrt(np.maximum(0, square_a) * np.maximum(0, square_b))
    scores = np.divide(correlation[shifts + size - 1] - sum_a * sum_b / lengths,
                       denominator, out=np.zeros_like(denominator), where=denominator > 400)
    best_index = int(np.argmax(scores))
    best_shift = int(shifts[best_index])
    best = float(scores[best_index])
    zero = float(scores[max_shift])
    alternatives = scores[np.abs(shifts - best_shift) > 8]
    second = float(np.max(alternatives)) if alternatives.size else 0.0
    if (not best_shift or zero >= 0.5 or best < 0.32
            or best < zero + 0.15 or best < second + 0.06):
        return 0
    return best_shift


def _seam_score(target: np.ndarray, moving: np.ndarray, shift: int) -> float | None:
    if len(target) < 64 or len(target) != len(moving):
        return None
    kernel = np.ones(3, dtype=np.float64) / 3
    a = np.diff(np.convolve(target, kernel, mode="valid"))
    b = np.diff(np.convolve(moving, kernel, mode="valid"))
    if shift > 0:
        a, b = a[shift:], b[:-shift]
    elif shift < 0:
        a, b = a[:shift], b[-shift:]
    if len(a) < 32:
        return None
    a, b = a - a.mean(), b - b.mean()
    norm = np.linalg.norm(a) * np.linalg.norm(b)
    return float(np.dot(a, b) / norm) if norm > 400 else None


def _context_shift(pixels: np.ndarray, first: int, last: int, preferred: int = 0) -> int:
    pairs = []
    weights = [0.299, 0.587, 0.114]
    if first:
        pairs.append((1, pixels[max(0, first - 2):first].mean(axis=0) @ weights,
                      pixels[first:min(first + 2, last)].mean(axis=0) @ weights))
    if last < len(pixels):
        pairs.append((-1, pixels[last:min(last + 2, len(pixels))].mean(axis=0) @ weights,
                      pixels[max(first, last - 2):last].mean(axis=0) @ weights))
    candidates = {_advanced_neighbor_shift(target, moving) for side, target, moving in pairs
                  if not preferred or side == preferred} - {0}
    ranked = []
    for shift in candidates:
        gain = 0.0
        supported = False
        for side, target, moving in pairs:
            before = _seam_score(target, moving, 0)
            after = _seam_score(target, moving, shift)
            if before is None or after is None:
                continue
            if before >= 0.3 and after < before - 0.1:
                break
            if not preferred or side == preferred:
                gain += after - before
                supported |= after >= 0.32 and after >= before + 0.15
        else:
            if supported and gain > 0:
                ranked.append((gain, shift))
    ranked.sort(reverse=True)
    if not ranked:
        return 0
    if len(ranked) > 1 and abs(ranked[0][1] - ranked[1][1]) > 2 and ranked[0][0] - ranked[1][0] < 0.1:
        return 0
    return ranked[0][1]


def _displaced_boundary(above: np.ndarray, below: np.ndarray) -> bool:
    if len(above) < 256:
        return False
    a, b = np.diff(above), np.diff(below)
    a, b = a - a.mean(), b - b.mean()
    norm = np.linalg.norm(a) * np.linalg.norm(b)
    if norm < 400:
        return False
    original_score = float(np.dot(a, b) / norm)
    if original_score >= 0.35:
        return False
    coarse = _best_shift(above[:, None], below[:, None])
    if coarse:
        delta = _neighbor_shift(above, below, -1 if coarse < 0 else 1)
    else:
        delta = _neighbor_shift(above, below, -1) or _neighbor_shift(above, below, 1)
    if not delta:
        return False
    if delta > 0:
        x, y = a[delta:], b[:-delta]
    else:
        x, y = a[:delta], b[-delta:]
    shifted_norm = np.linalg.norm(x) * np.linalg.norm(y)
    score = float(np.dot(x, y) / shifted_norm) if shifted_norm else 0.0
    return score >= 0.65 and score >= original_score + 0.30


def _filter_wrap_outliers(ranges: list[tuple[int, int, int]], width: int) -> list[tuple[int, int, int]]:
    """Drop isolated wrapped-edge shifts that conflict with the dominant shift pattern."""
    if len(ranges) < 4:
        return ranges
    median_shift = float(np.median([shift for _, _, shift in ranges]))
    tolerance = max(128, width // 20)
    return [item for item in ranges if abs(item[2] - median_shift) <= tolerance]


def _wrapped_margin_ranges(pixels: np.ndarray, boundaries: list[int]) -> list[tuple[int, int, int]]:
    width = pixels.shape[1]
    margin = min(512, width // 10)
    if margin < 8:
        return []
    samples = []
    for first, last in zip(boundaries, boundaries[1:]):
        for start in range(first, last, 16):
            end = min(start + 16, last)
            if end - start < 8:
                continue
            block = pixels[start:end].astype(np.int16)
            edges = np.median(np.abs(np.diff(block, axis=1)).mean(axis=2), axis=0)
            candidates = np.concatenate((edges[:margin], edges[-margin:]))
            index = int(np.argmax(candidates))
            position = index + 1 if index < margin else width - margin + index - margin
            strength = float(candidates[index])
            wrap = float(np.median(np.abs(block[:, 0] - block[:, -1]).mean(axis=1)))
            shift = -position if position <= margin else width - position
            if strength < max(10, 3 * float(np.percentile(edges, 90)), 1.1 * wrap):
                shift = 0
            samples.append((first, last, start, end, shift))

    counts = Counter(shift for _, _, _, _, shift in samples if shift)
    supported = {shift for shift, count in counts.items() if count >= 3}
    if len(supported) < 2:
        return []
    ranges = []
    for first, last in zip(boundaries, boundaries[1:]):
        observations = [(start, end, shift) for band_first, _, start, end, shift in samples
                        if band_first == first and shift in supported]
        if len(observations) < 2:
            continue
        runs = []
        for start, end, shift in observations:
            if runs and runs[-1][2] == shift:
                runs[-1] = (runs[-1][0], end, shift, runs[-1][3] + 1)
            else:
                runs.append((start, end, shift, 1))
        runs = [run for run in runs if run[3] >= 2]
        if not runs:
            continue
        cuts = [first]
        cuts.extend((left[1] + right[0]) // 2 for left, right in zip(runs, runs[1:]))
        cuts.append(last)
        ranges.extend((start, end, run[2]) for start, end, run in zip(cuts, cuts[1:], runs)
                      if start < end)
    return _filter_wrap_outliers(ranges, width)


def align_segments(image: Image.Image, orientation: int, boundaries: list[int],
                   shifts: list[int], start: int, end: int, required: list[int],
                   method: str, direction: int) -> tuple[Image.Image, list[int], list[int], int, int]:
    return align_ranges(image, orientation, boundaries, shifts, [(start, end)],
                        required, method, direction)


def align_ranges(image: Image.Image, orientation: int, boundaries: list[int],
                 shifts: list[int], ranges: list[tuple[int, int]], required: list[int],
                 method: str, direction: int, *, whole_image: bool = False,
                 manual_references: tuple[tuple[int, int, int], ...] = (),
                 merged_boundaries: tuple[int, ...] = ()
                 ) -> tuple[Image.Image, list[int], list[int], int, int]:
    if not whole_image:
        return _align_ranges_pass(image, orientation, boundaries, shifts, ranges, required, method, direction,
                                  manual_references=manual_references, merged_boundaries=merged_boundaries)

    def best_state(candidates):
        points = sorted(set(boundaries).union(*(state[1] for state in candidates)))
        return max(candidates, key=lambda state: (
            _whole_image_quality(state[0], orientation, points),
            tuple(state[2]),
        ))

    states = [(image, boundaries, shifts, 0, 0)]
    seen = {(tuple(boundaries), tuple(shifts)): 0}
    for _ in range(8):
        current_image, current_boundaries, current_shifts, changed, _ = states[-1]
        result = _align_ranges_pass(
            current_image, orientation, current_boundaries, current_shifts, ranges,
            sorted(set(required) | set(current_boundaries[1:-1])), method, direction,
            whole_image=True, manual_references=manual_references, merged_boundaries=merged_boundaries)
        next_image, next_boundaries, next_shifts, count, skipped = result
        if not count:
            return current_image, current_boundaries, current_shifts, changed, skipped
        key = (tuple(next_boundaries), tuple(next_shifts))
        if key in seen:
            return best_state(states[seen[key]:])
        seen[key] = len(states)
        states.append((next_image, next_boundaries, next_shifts, changed + count, skipped))
    return best_state(states)


def _whole_image_quality(image: Image.Image, orientation: int, boundaries: list[int]) -> float:
    raw = image.transpose(_INVERSE_ORIENTATION[orientation]) if orientation != 1 else image
    pixels = np.asarray(raw.convert("RGB"))
    weights = [0.299, 0.587, 0.114]
    return sum(_seam_score(pixels[y - 1] @ weights, pixels[y] @ weights, 0) or 0.0
               for y in boundaries[1:-1])


def _alignment_preserves_seams(before: Image.Image, after: Image.Image, orientation: int,
                               boundaries: list[int]) -> bool:
    before_raw = before.transpose(_INVERSE_ORIENTATION[orientation]) if orientation != 1 else before
    after_raw = after.transpose(_INVERSE_ORIENTATION[orientation]) if orientation != 1 else after
    weights = [0.299, 0.587, 0.114]
    before_pixels = np.asarray(before_raw.convert("RGB"), dtype=np.float64) @ weights
    after_pixels = np.asarray(after_raw.convert("RGB"), dtype=np.float64) @ weights
    for boundary in boundaries:
        if not 0 < boundary < len(before_pixels):
            continue
        previous = _seam_score(before_pixels[boundary - 1], before_pixels[boundary], 0)
        candidate = _seam_score(after_pixels[boundary - 1], after_pixels[boundary], 0)
        if previous is not None and previous >= 0.3 and (
                candidate is None or candidate < previous - 0.08):
            return False
    return True


def _align_ranges_pass(image: Image.Image, orientation: int, boundaries: list[int],
                       shifts: list[int], ranges: list[tuple[int, int]], required: list[int],
                       method: str, direction: int, *, whole_image: bool = False,
                       manual_references: tuple[tuple[int, int, int], ...] = (),
                       merged_boundaries: tuple[int, ...] = ()
                       ) -> tuple[Image.Image, list[int], list[int], int, int]:
    if (method not in ("neighbor", "advanced_neighbor", "edge", "context") or direction not in (-1, 0, 1)
            or (direction == 0 and method == "edge") or (method == "context" and direction != 0)
            or (whole_image and method != "context") or orientation not in range(1, 9)):
        raise ValueError("Nieprawidłowa metoda lub kierunek wyrównania.")
    raw_image = image.transpose(_INVERSE_ORIENTATION[orientation]) if orientation != 1 else image
    pixels = np.array(raw_image.convert("RGB"), dtype=np.uint8)
    height, width = pixels.shape[:2]
    if (not boundaries or boundaries[-1] != height or any(abs(s) >= width for s in shifts)):
        raise ValueError("Nieprawidłowe granice lub przesunięcia pasów.")
    if not ranges or any(a[1] > b[0] for a, b in zip(ranges, ranges[1:])):
        raise ValueError("Nieprawidłowe zakresy zaznaczenia.")
    if whole_image and ranges != [(0, height)]:
        raise ValueError("Wyrównanie całego zdjęcia wymaga pełnego zakresu.")
    if merged_boundaries and (not whole_image or not set(merged_boundaries).issubset(boundaries[1:-1])):
        raise ValueError("Nieprawidłowe granice połączonych pasów.")
    if (manual_references and method != "context"
            or any(not 0 <= first < last <= height or abs(shift) >= width
                   for first, last, shift in manual_references)
            or any(a[1] > b[0] for a, b in zip(manual_references, manual_references[1:]))):
        raise ValueError("Nieprawidłowe punkty odniesienia ręcznego wyrównania.")
    for start, end in ranges:
        shift_segments(boundaries, shifts, start, end, 0, required)
    if manual_references:
        reference_points = {point for start, end, _ in manual_references for point in (start, end)}
        points = sorted(set(boundaries) | reference_points)
        shifts = [shifts[bisect_right(boundaries, start) - 1] for start in points[:-1]]
        boundaries = points
        required = sorted(set(required) | (reference_points - {0, height}))
    margin_changed = 0
    if whole_image and not merged_boundaries:
        for first, last, delta in _wrapped_margin_ranges(pixels, boundaries):
            selected = [(a, b, shift) for a, b, shift in zip(boundaries, boundaries[1:], shifts)
                        if a < last and b > first]
            if (any(abs(shift + delta) >= width for _, _, shift in selected)
                    or any(abs(shift + delta - reference) > width // 10
                           for start, end, reference in manual_references
                           for a, b, shift in selected if a < min(last, end) and b > max(first, start))):
                continue
            pixels[first:last] = np.roll(pixels[first:last], delta, axis=1)
            boundaries, shifts = shift_segments(boundaries, shifts, first, last, delta, required)
            margin_changed += len(selected)
    pieces = (ranges if method == "edge" or (method == "context" and not whole_image) else
              [(max(a, start), min(b, end))
               for start, end in ranges
               for a, b in zip(boundaries, boundaries[1:])
               if a < end and b > start])
    if method == "advanced_neighbor" or (method == "context" and whole_image):
        grouped = []
        for first, last in pieces:
            if (grouped and grouped[-1][1] == first
                    and any(start < first < end for start, end in ranges)):
                if first in merged_boundaries:
                    grouped[-1] = (grouped[-1][0], last)
                    continue
                above_rgb = pixels[max(0, first - 2):first].mean(axis=0)
                below_rgb = pixels[first:min(first + 2, last)].mean(axis=0)
                if (_row_similarity(above_rgb, below_rgb) >= 0.3
                        and not _advanced_neighbor_shift(
                            above_rgb @ [0.299, 0.587, 0.114],
                            below_rgb @ [0.299, 0.587, 0.114])):
                    grouped[-1] = (grouped[-1][0], last)
                    continue
            grouped.append((first, last))
        pieces = grouped
    anchor = None
    if whole_image:
        def anchor_priority(index):
            first, last = pieces[index]
            protected = sum(max(0, min(last, end) - max(first, start))
                            for start, end, _ in manual_references)
            return protected, last - first

        anchor_index = max(range(len(pieces)), key=anchor_priority)
        anchor = pieces[anchor_index]
        pieces = ([anchor] + pieces[anchor_index + 1:] + list(reversed(pieces[:anchor_index])))
    new_boundaries, new_shifts = boundaries, shifts
    changed, skipped = margin_changed, 0
    connected = {1: True, -1: True}
    for first, last in pieces:
        if anchor == (first, last):
            skipped += 1
            continue
        if method == "context":
            preferred = (1 if first >= anchor[1] else -1) if anchor else 0
            references = [(start, end, reference) for start, end, reference in manual_references
                          if start < last and end > first]
            if preferred and not connected[preferred]:
                if references:
                    connected[preferred] = True
                skipped += 1
                continue
            delta = _context_shift(pixels, first, last, preferred)
        elif method == "edge":
            delta = _blank_edge_shift(pixels[first:last], direction)
        elif first:
            above = pixels[max(0, first - 2):first].mean(axis=0) @ [0.299, 0.587, 0.114]
            below = pixels[first:min(first + 2, last)].mean(axis=0) @ [0.299, 0.587, 0.114]
            if method == "advanced_neighbor":
                delta = _advanced_neighbor_shift(above, below)
                if direction and delta * direction < 0:
                    delta = 0
            else:
                delta = _neighbor_shift(above, below, direction)
        else:
            delta = 0
        selected_shifts = [shift for a, b, shift in zip(boundaries, boundaries[1:], shifts)
                           if a < last and b > first]
        exceeds_manual_limit = (method == "context" and any(
            abs(shift + delta - reference) > width // 10
            for start, end, reference in references
            for a, b, shift in zip(boundaries, boundaries[1:], shifts)
            if a < min(last, end) and b > max(first, start)))
        if (not delta or any(abs(shift + delta) >= width for shift in selected_shifts)
                or exceeds_manual_limit):
            if method == "context" and whole_image:
                connected[preferred] = bool(references)
            skipped += 1
            continue
        pixels[first:last] = np.roll(pixels[first:last], delta, axis=1)
        new_boundaries, new_shifts = shift_segments(
            new_boundaries, new_shifts, first, last, delta, required)
        changed += len(selected_shifts) if method == "advanced_neighbor" or whole_image else 1
    if not changed:
        return image, new_boundaries, new_shifts, changed, skipped
    aligned = Image.fromarray(pixels)
    if orientation != 1:
        aligned = aligned.transpose(_FORWARD_ORIENTATION[orientation])
    return aligned, new_boundaries, new_shifts, changed, skipped


def _row_similarity(above: np.ndarray, below: np.ndarray) -> float:
    if len(above) < 32:
        return 0.0
    a = np.diff(above.astype(np.float32) @ [0.299, 0.587, 0.114])
    b = np.diff(below.astype(np.float32) @ [0.299, 0.587, 0.114])
    a -= a.mean()
    b -= b.mean()
    norm = np.linalg.norm(a) * np.linalg.norm(b)
    return float(np.dot(a, b) / norm) if norm > 400 else 0.0


def _embedded_thumbnail(exif: bytes) -> Image.Image | None:
    if not exif.startswith(b"Exif\0\0"):
        return None
    data = exif[6:]
    try:
        byte_order = {b"II": "<", b"MM": ">"}[data[:2]]
        if struct.unpack_from(byte_order + "H", data, 2)[0] != 42:
            raise ValueError("Invalid EXIF header")
        first = struct.unpack_from(byte_order + "I", data, 4)[0]
        count = struct.unpack_from(byte_order + "H", data, first)[0]
        second = struct.unpack_from(byte_order + "I", data, first + 2 + count * 12)[0]
        if not second:
            return None
        count = struct.unpack_from(byte_order + "H", data, second)[0]
        tags = {}
        for index in range(count):
            tag, kind, length, value = struct.unpack_from(
                byte_order + "HHII", data, second + 2 + index * 12)
            if tag in (513, 514) and kind == 4 and length == 1:
                tags[tag] = value
        if 513 not in tags or 514 not in tags:
            return None
        start, length = tags[513], tags[514]
        if length < 4 or start > len(data) or length > len(data) - start:
            raise ValueError("Invalid EXIF thumbnail location")
        with Image.open(BytesIO(data[start:start + length])) as thumbnail:
            if thumbnail.format != "JPEG" or max(thumbnail.size) > 1024:
                raise ValueError("Unsupported EXIF thumbnail")
            return thumbnail.convert("RGB")
    except (KeyError, struct.error, OSError, ValueError, Image.DecompressionBombError) as error:
        _LOG.warning("Cannot read embedded JPEG thumbnail: %s", error)
        return None


def _thumbnail_align(image: Image.Image, orientation: int, transposed: bool,
                     thumbnail: Image.Image, boundaries: list[int]) -> tuple[Image.Image, int]:
    raw = image.transpose(_INVERSE_ORIENTATION[orientation]) if orientation != 1 else image
    if transposed:
        thumbnail = thumbnail.transpose(Image.Transpose.TRANSPOSE)
    width, height = raw.size
    if (min(thumbnail.size) < 32 or thumbnail.width > width or thumbnail.height > height
            or abs(thumbnail.width / thumbnail.height - width / height) > width / height * 0.02):
        return image, 0
    if thumbnail.width > 320:
        thumbnail = thumbnail.resize((320, round(thumbnail.height * 320 / thumbnail.width)),
                                     Image.Resampling.LANCZOS)
    small_width = thumbnail.width
    reference = np.asarray(thumbnail.resize((small_width, height), Image.Resampling.BILINEAR))
    sample = np.asarray(raw.convert("RGB").resize((small_width, height), Image.Resampling.LANCZOS))
    points = sorted(set(range(0, height, 16)) | set(boundaries) | {height})
    max_shift = min(int(small_width * 0.4), int(2048 * small_width / width))
    if max_shift < 1:
        return image, 0
    shifts = np.arange(-max_shift, max_shift + 1)
    scores = np.zeros((len(points) - 1, len(shifts)))
    for row, (first, last) in enumerate(zip(points, points[1:])):
        target = reference[first:last].mean(axis=0)
        moving = sample[first:last].mean(axis=0)
        for index, shift in enumerate(shifts):
            a = target[max(0, shift):min(small_width, small_width + shift)]
            b = moving[max(0, -shift):min(small_width, small_width - shift)]
            a, b = a - a.mean(axis=0), b - b.mean(axis=0)
            norm_a, norm_b = np.linalg.norm(a), np.linalg.norm(b)
            if min(norm_a, norm_b) >= 8 * np.sqrt(a.size):
                scores[row, index] = np.sum(a * b) / (norm_a * norm_b)

    if np.count_nonzero(scores.max(axis=1) >= 0.9) < max(4, len(scores) * 0.3):
        return image, 0

    best = np.empty_like(scores)
    previous = np.zeros(scores.shape, dtype=np.int32)
    best[0] = scores[0]
    penalty = 0.005 * (shifts[:, None] != shifts[None, :])
    for row in range(1, len(scores)):
        candidates = best[row - 1, :, None] - penalty
        previous[row] = np.argmax(candidates, axis=0)
        best[row] = scores[row] + np.max(candidates, axis=0)
    route = [int(np.argmax(best[-1]))]
    for row in range(len(scores) - 1, 0, -1):
        route.append(int(previous[row, route[-1]]))
    route.reverse()

    pixels = np.array(raw.convert("RGB"))
    changed = 0
    previous_end, previous_delta = -1, 0
    first = 0
    while first < len(route):
        last = first + 1
        while last < len(route) and route[last] == route[first]:
            last += 1
        index = route[first]
        if 0 < index < len(shifts) - 1 and shifts[index]:
            estimates = []
            for row in range(first, last):
                left, middle, right = scores[row, index - 1:index + 2]
                curvature = left - 2 * middle + right
                if middle >= 0.9 and curvature < -1e-6:
                    fraction = np.clip(0.5 * (left - right) / curvature, -0.5, 0.5)
                    estimates.append((shifts[index] + fraction) * width / small_width)
            delta = round(float(np.median(estimates))) if estimates else round(
                int(shifts[index]) * width / small_width)
            for row in range(first, last):
                if (delta and scores[row, index] >= 0.8
                        and scores[row, index] >= scores[row, max_shift] + 0.025):
                    pixels[points[row]:points[row + 1]] = np.roll(
                        pixels[points[row]:points[row + 1]], delta, axis=1)
                    if previous_end != points[row] or previous_delta != delta:
                        changed += 1
                    previous_end, previous_delta = points[row + 1], delta
        first = last
    if not changed:
        return image, 0
    aligned = Image.fromarray(pixels)
    if orientation != 1:
        aligned = aligned.transpose(_FORWARD_ORIENTATION[orientation])
    return aligned, changed


def advanced_repair(result: Result) -> AdvancedResult:
    """Refine detected band seams and interpolate clearly blank interior rows."""
    height, width = result.pixels.shape[:2]
    orientation = image_orientation(result)
    image = result.aligned
    aligned_bands = 0
    alignment_rejected = False
    if result.boundaries:
        image, points, shifts, aligned_bands, _ = align_ranges(
            image, orientation, [0, *result.boundaries, height], [0, *result.shifts],
            [(0, height)], result.boundaries, "context", 0, whole_image=True)
        image, _, _, extra_aligned, _ = align_ranges(
            image, orientation, points, shifts,
            [(0, height)], result.boundaries, "advanced_neighbor", 0)
        aligned_bands += extra_aligned
        if not _alignment_preserves_seams(result.aligned, image, orientation, result.boundaries):
            image = result.aligned
            aligned_bands = 0
            alignment_rejected = True
    raw = image.transpose(_INVERSE_ORIENTATION[orientation]) if orientation != 1 else image
    pixels = np.array(raw.convert("RGB"), dtype=np.uint8)
    if pixels.shape[:2] != (height, width):
        raise ValueError("Niezgodne wymiary obrazu do rekonstrukcji eksperymentalnej.")

    color_bands = 0
    ends = [*result.boundaries[1:], height]
    for start, end in zip(result.boundaries, ends):
        above = pixels[max(0, start - 2):start].mean(axis=0)
        below = pixels[start:min(start + 2, end)].mean(axis=0)
        if _row_similarity(above, below) < 0.45:
            continue
        differences = above - below
        offset = np.rint(np.median(differences, axis=0)).astype(np.int16)
        if np.max(np.abs(offset)) < 4 or np.max(np.abs(offset)) > 48:
            continue
        windows = np.array([np.median(part, axis=0) for part in np.array_split(differences, 4)])
        significant = np.abs(offset) >= 4
        if np.any(np.sum(np.abs(windows[:, significant] - offset[significant]) <= 8, axis=0) < 3):
            continue
        band = pixels[start:end].astype(np.int16) + offset
        if np.mean(np.any((band < 0) | (band > 255), axis=2)) > 0.01:
            continue
        pixels[start:end] = np.clip(band, 0, 255).astype(np.uint8)
        color_bands += 1

    step = max(1, width // 1024)
    sample = pixels[:, ::step]
    black = np.all(sample <= 12, axis=2).mean(axis=1) >= 0.98
    white = np.all(sample >= 243, axis=2).mean(axis=1) >= 0.98
    source_luma = result.pixels[:, ::step, 0]
    source_clipped = ((source_luma <= 2).mean(axis=1) >= 0.98) | ((source_luma >= 253).mean(axis=1) >= 0.98)
    flat = np.all(sample.max(axis=1).astype(np.int16) - sample.min(axis=1).astype(np.int16) <= 12, axis=1)
    blank = black | white | (source_clipped & flat)
    reconstructed_rows = 0
    first = 0
    while first < height:
        if not blank[first]:
            first += 1
            continue
        last = first + 1
        while last < height and blank[last]:
            last += 1
        length = last - first
        if (first > 0 and last < height and 2 <= length <= min(32, height // 4)
                and _row_similarity(pixels[first - 1], pixels[last]) >= 0.85
                and np.mean(np.abs(pixels[first - 1].astype(np.int16)
                                   - pixels[last].astype(np.int16))) <= 18):
            above = pixels[first - 1].astype(np.int32)
            below = pixels[last].astype(np.int32)
            for index in range(length):
                pixels[first + index] = ((above * (length - index) + below * (index + 1)
                                          + (length + 1) // 2) // (length + 1)).astype(np.uint8)
            reconstructed_rows += length
        first = last
    if color_bands or reconstructed_rows:
        image = Image.fromarray(pixels)
        if orientation != 1:
            image = image.transpose(_FORWARD_ORIENTATION[orientation])
    thumbnail = _embedded_thumbnail(result.thumbnail_exif)
    if thumbnail is not None:
        refined_image, refined = _thumbnail_align(
            image, orientation, result.transposed, thumbnail, result.boundaries)
        if refined and _alignment_preserves_seams(image, refined_image, orientation, result.boundaries):
            image = refined_image
            aligned_bands += refined
        elif refined:
            alignment_rejected = True
    if not _alignment_preserves_seams(result.aligned, image, orientation, result.boundaries):
        image = result.aligned
        aligned_bands = color_bands = reconstructed_rows = 0
        alignment_rejected = True
    return AdvancedResult(image, aligned_bands, color_bands, reconstructed_rows, alignment_rejected)


def manual_repair(result: Result, shifts: list[int],
                  segment_boundaries: list[int] | None = None) -> Image.Image:
    width = result.pixels.shape[1]
    if any(not isinstance(shift, int) or abs(shift) >= width for shift in shifts):
        raise ValueError(f"Przesunięcie musi być liczbą całkowitą od {-width + 1} do {width - 1}.")
    if segment_boundaries is None:
        pixels, _ = _correct(result.pixels, result.boundaries, False, shifts)
    else:
        height = result.pixels.shape[0]
        if (len(segment_boundaries) != len(shifts) + 1
                or not segment_boundaries or segment_boundaries[0] != 0
                or segment_boundaries[-1] != height
                or any(not isinstance(boundary, int) for boundary in segment_boundaries)
                or any(a >= b for a, b in zip(segment_boundaries, segment_boundaries[1:]))
                or not set(result.boundaries).issubset(segment_boundaries)):
            raise ValueError("Nieprawidłowe granice pasów.")
        pixels, _ = _correct(result.pixels, result.boundaries, False, result.shifts)
        original_shifts = [0, *result.shifts]
        for start, end, shift in zip(segment_boundaries, segment_boundaries[1:], shifts):
            original_shift = original_shifts[bisect_right(result.boundaries, start)]
            difference = shift - original_shift
            if difference:
                pixels[start:end] = np.roll(pixels[start:end], difference, axis=1)
    return _to_rgb(pixels.swapaxes(0, 1) if result.transposed else pixels, result.exif)


def _read_pixels(data: bytes) -> tuple[np.ndarray, bytes]:
    with Image.open(BytesIO(data)) as image:
        if image.format != "JPEG":
            raise ValueError("Wybrany plik nie jest obrazem JPEG.")
        exif = image.getexif().tobytes()
        image.draft("YCbCr", image.size)
        image.load()
        return np.array(image.convert("YCbCr"), dtype=np.uint8), exif


def repair(path: Path, reference: Path | None = None, *, band_orientation: str = "auto",
           sensitive_detection: bool = False) -> Result:
    if band_orientation not in ("auto", "horizontal", "vertical"):
        raise ValueError("Nieprawidłowa orientacja pasów.")
    if not isinstance(sensitive_detection, bool):
        raise ValueError("Nieprawidłowy tryb wykrywania pasów.")
    data = path.read_bytes()
    original_data = data
    reference_note = None
    original_available = True
    if reference is not None:
        candidate, reference_note = rebuild_header(data, reference.read_bytes())
        try:
            original_pixels, exif = _read_pixels(data)
        except (OSError, ValueError):
            original_pixels, exif = None, b""
            original_available = False
        pixels, _ = _read_pixels(candidate)
        if original_pixels is not None and pixels.shape != original_pixels.shape:
            raise UnsupportedJPEG("Niezgodne wymiary oryginału i obrazu z referencją.")
        data = candidate
    else:
        original_pixels, exif = _read_pixels(data)
        pixels = original_pixels
    base_pixels = pixels
    if original_pixels is None:
        original_pixels = base_pixels
    dc_rows: list[int] = []
    dc_error = None
    dc_invalid_codes = 0
    try:
        corrected_data, dc_rows, dc_invalid_codes = correct_dc(data)
        if dc_rows:
            with Image.open(BytesIO(corrected_data)) as image:
                image.draft("YCbCr", image.size)
                image.load()
                pixels = np.array(image.convert("YCbCr"), dtype=np.uint8)
            if pixels.shape != base_pixels.shape:
                raise UnsupportedJPEG("Niezgodne wymiary po naprawie współczynników.")
    except (UnsupportedJPEG, OSError) as error:
        pixels = base_pixels
        dc_rows = []
        dc_error = str(error)

    exif_data = Image.Exif()
    if exif:
        exif_data.load(exif)
    exif_orientation = exif_data.get(274, 1)
    if exif_orientation not in range(1, 9):
        exif_orientation = 1
    horizontal_boundaries = sorted(set(_boundaries(base_pixels) + dc_rows))
    if sensitive_detection:
        horizontal_boundaries = _sensitive_boundaries(base_pixels, horizontal_boundaries)
    vertical_pixels = base_pixels.swapaxes(0, 1)
    vertical_boundaries = _boundaries(vertical_pixels) if band_orientation == "auto" else []
    if sensitive_detection and band_orientation == "auto":
        vertical_boundaries = _sensitive_boundaries(vertical_pixels, vertical_boundaries)
    if band_orientation == "auto":
        horizontal_score = _orientation_score(base_pixels, horizontal_boundaries)
        vertical_score = _orientation_score(vertical_pixels, vertical_boundaries)
        transposed = vertical_score > horizontal_score
    else:
        transposed = (band_orientation == "vertical") == (exif_orientation <= 4)
        if transposed:
            vertical_boundaries = _boundaries(vertical_pixels)
            if sensitive_detection:
                vertical_boundaries = _sensitive_boundaries(vertical_pixels, vertical_boundaries)
    if transposed:
        base_pixels = vertical_pixels
        pixels = pixels.swapaxes(0, 1)
        boundaries = vertical_boundaries
    else:
        boundaries = horizontal_boundaries
    color, _ = _correct(base_pixels, boundaries, False)
    aligned, shifts = _correct(pixels, boundaries, True)

    clipped = any(
        np.mean((pixels[y : min(y + 16, len(pixels)), :, 0] <= 1)
                | (pixels[y : min(y + 16, len(pixels)), :, 0] >= 254)) > 0.1
        for y in boundaries
    )
    color_output = color.swapaxes(0, 1) if transposed else color
    aligned_output = aligned.swapaxes(0, 1) if transposed else aligned
    aligned_image = _to_rgb(aligned_output, exif)
    original = (_to_rgb(original_pixels, exif) if original_available
                else Image.new("RGB", aligned_image.size, "#242424"))
    thumbnail_exif = b""
    if original_available and original_data.startswith(b"\xff\xd8"):
        with Image.open(BytesIO(original_data)) as source:
            thumbnail_exif = source.info.get("exif", b"")
    return Result(original, _to_rgb(color_output, exif), aligned_image,
                  boundaries, shifts, clipped, pixels, exif, dc_rows, dc_error, dc_invalid_codes,
                  reference_note, original_available, transposed, thumbnail_exif)
