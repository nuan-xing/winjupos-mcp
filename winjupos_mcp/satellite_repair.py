from __future__ import annotations

import binascii
import hashlib
import math
import struct
import zlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image


def _parse_datetime(value: str) -> datetime:
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"Invalid ISO 8601 datetime: {value!r}") from exc
    if parsed.tzinfo is None:
        raise ValueError(f"Datetime must include Z or an explicit UTC offset: {value!r}")
    return parsed.astimezone(timezone.utc)


def _paeth(a: int, b: int, c: int) -> int:
    estimate = a + b - c
    da, db, dc = abs(estimate - a), abs(estimate - b), abs(estimate - c)
    if da <= db and da <= dc:
        return a
    if db <= dc:
        return b
    return c


def _png_header(path: Path) -> tuple[int, int, int, int, int] | None:
    with path.open("rb") as handle:
        header = handle.read(29)
    if len(header) < 29 or header[:8] != b"\x89PNG\r\n\x1a\n" or header[12:16] != b"IHDR":
        return None
    width, height, depth, color, _, _, interlace = struct.unpack(">IIBBBBB", header[16:29])
    return width, height, depth, color, interlace


def _read_png16_rgb(path: Path) -> np.ndarray:
    data = path.read_bytes()
    position = 8
    compressed = bytearray()
    width = height = depth = color = interlace = None
    while position < len(data):
        length = struct.unpack(">I", data[position : position + 4])[0]
        kind = data[position + 4 : position + 8]
        payload = data[position + 8 : position + 8 + length]
        position += length + 12
        if kind == b"IHDR":
            width, height, depth, color, _, _, interlace = struct.unpack(">IIBBBBB", payload)
        elif kind == b"IDAT":
            compressed.extend(payload)
        elif kind == b"IEND":
            break
    if (depth, color, interlace) != (16, 2, 0):
        raise ValueError("Only non-interlaced 16-bit RGB PNG is supported by the lossless reader")
    raw = zlib.decompress(bytes(compressed))
    stride = int(width) * 6
    rows = np.empty((int(height), stride), dtype=np.uint8)
    offset = 0
    previous = np.zeros(stride, dtype=np.uint8)
    for row_index in range(int(height)):
        filter_type = raw[offset]
        offset += 1
        encoded = np.frombuffer(raw, dtype=np.uint8, count=stride, offset=offset)
        offset += stride
        decoded = np.empty(stride, dtype=np.uint8)
        for column in range(stride):
            left = int(decoded[column - 6]) if column >= 6 else 0
            up = int(previous[column])
            upper_left = int(previous[column - 6]) if column >= 6 else 0
            if filter_type == 0:
                predictor = 0
            elif filter_type == 1:
                predictor = left
            elif filter_type == 2:
                predictor = up
            elif filter_type == 3:
                predictor = (left + up) // 2
            elif filter_type == 4:
                predictor = _paeth(left, up, upper_left)
            else:
                raise ValueError(f"Unsupported PNG row filter: {filter_type}")
            decoded[column] = (int(encoded[column]) + predictor) & 0xFF
        rows[row_index] = decoded
        previous = decoded
    pairs = rows.reshape(int(height), int(width), 3, 2).astype(np.uint16)
    return pairs[..., 0] * 256 + pairs[..., 1]


def _png_chunk(kind: bytes, payload: bytes) -> bytes:
    return (
        struct.pack(">I", len(payload))
        + kind
        + payload
        + struct.pack(">I", binascii.crc32(kind + payload) & 0xFFFFFFFF)
    )


def _write_png16_rgb(path: Path, image: np.ndarray) -> None:
    height, width, channels = image.shape
    if image.dtype != np.uint16 or channels != 3:
        raise ValueError("Expected an HxWx3 uint16 image")
    big_endian = image.astype(">u2", copy=False).tobytes()
    stride = width * 6
    scanlines = b"".join(
        b"\x00" + big_endian[row * stride : (row + 1) * stride] for row in range(height)
    )
    ihdr = struct.pack(">IIBBBBB", width, height, 16, 2, 0, 0, 0)
    path.write_bytes(
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", zlib.compress(scanlines, level=9))
        + _png_chunk(b"IEND", b"")
    )


def _read_rgb(path: Path) -> tuple[np.ndarray, int]:
    header = _png_header(path)
    if header and header[2:] == (16, 2, 0):
        return _read_png16_rgb(path).astype(np.float32) / 65535.0, 16
    with Image.open(path) as image:
        rgb = np.asarray(image.convert("RGB"), dtype=np.float32) / 255.0
    return rgb, 8


def _blur(image: np.ndarray, radius: float) -> np.ndarray:
    half_width = max(1, math.ceil(radius * 3.0))
    positions = np.arange(-half_width, half_width + 1, dtype=np.float32)
    kernel = np.exp(-(positions**2) / (2.0 * radius * radius))
    kernel /= kernel.sum()

    horizontal = np.pad(image, ((0, 0), (half_width, half_width), (0, 0)), mode="reflect")
    horizontal = np.apply_along_axis(
        lambda line: np.convolve(line, kernel, mode="valid"), 1, horizontal
    )
    vertical = np.pad(horizontal, ((half_width, half_width), (0, 0), (0, 0)), mode="reflect")
    return np.apply_along_axis(
        lambda line: np.convolve(line, kernel, mode="valid"), 0, vertical
    ).astype(np.float32)


def _shift(image: np.ndarray, dx: float, dy: float) -> np.ndarray:
    height, width, _ = image.shape
    yy, xx = np.mgrid[:height, :width]
    source_x = xx.astype(np.float32) - dx
    source_y = yy.astype(np.float32) - dy
    x0 = np.floor(source_x).astype(np.int32)
    y0 = np.floor(source_y).astype(np.int32)
    x1 = x0 + 1
    y1 = y0 + 1
    valid = (x0 >= 0) & (y0 >= 0) & (x1 < width) & (y1 < height)
    x0c, x1c = np.clip(x0, 0, width - 1), np.clip(x1, 0, width - 1)
    y0c, y1c = np.clip(y0, 0, height - 1), np.clip(y1, 0, height - 1)
    wx = (source_x - x0)[..., None]
    wy = (source_y - y0)[..., None]
    shifted = (
        image[y0c, x0c] * (1.0 - wx) * (1.0 - wy)
        + image[y0c, x1c] * wx * (1.0 - wy)
        + image[y1c, x0c] * (1.0 - wx) * wy
        + image[y1c, x1c] * wx * wy
    )
    shifted[~valid] = 0.0
    return shifted.astype(np.float32)


def _ellipse_alpha(
    shape: tuple[int, int], center: tuple[float, float], radii: tuple[float, float], feather: float
) -> np.ndarray:
    height, width = shape
    yy, xx = np.mgrid[:height, :width]
    cx, cy = center
    rx, ry = radii
    distance = np.sqrt(((xx - cx) / rx) ** 2 + ((yy - cy) / ry) ** 2)
    return np.clip((1.0 - distance) * min(rx, ry) / feather, 0.0, 1.0).astype(np.float32)


def _track_alpha(
    shape: tuple[int, int], centers: list[tuple[float, float]], radii: tuple[float, float], feather: float
) -> np.ndarray:
    result = np.zeros(shape, dtype=np.float32)
    for start, end in zip(centers, centers[1:]):
        distance = math.dist(start, end)
        count = max(2, math.ceil(distance / 2.0) + 1)
        for fraction in np.linspace(0.0, 1.0, count):
            center = (
                start[0] + (end[0] - start[0]) * float(fraction),
                start[1] + (end[1] - start[1]) * float(fraction),
            )
            result = np.maximum(result, _ellipse_alpha(shape, center, radii, feather))
    if len(centers) == 1:
        result = _ellipse_alpha(shape, centers[0], radii, feather)
    return result


def _interpolate_center(
    times: list[datetime], centers: list[tuple[float, float]], reference: datetime
) -> tuple[float, float]:
    if reference <= times[0]:
        return centers[0]
    if reference >= times[-1]:
        return centers[-1]
    for index in range(len(times) - 1):
        if times[index] <= reference <= times[index + 1]:
            span = (times[index + 1] - times[index]).total_seconds()
            fraction = (reference - times[index]).total_seconds() / span
            return (
                centers[index][0] + (centers[index + 1][0] - centers[index][0]) * fraction,
                centers[index][1] + (centers[index + 1][1] - centers[index][1]) * fraction,
            )
    raise RuntimeError("Could not interpolate satellite center")


def repair_satellite_trails(
    derotated_path: Path,
    source_paths: list[Path],
    frame_utc_datetimes: list[str],
    reference_utc_datetime: str,
    output_path: Path,
    feature_tracks: list[dict[str, Any]],
    blur_radius: float = 5.5,
) -> dict[str, Any]:
    if len(source_paths) < 2:
        raise ValueError("At least two source images are required")
    if len(source_paths) != len(frame_utc_datetimes):
        raise ValueError("source_paths and frame_utc_datetimes must have the same length")
    if not feature_tracks:
        raise ValueError("feature_tracks must describe at least one moon or shadow")
    if not 1.0 <= blur_radius <= 20.0:
        raise ValueError("blur_radius must be between 1.0 and 20.0 pixels")

    times = [_parse_datetime(value) for value in frame_utc_datetimes]
    if any(later <= earlier for earlier, later in zip(times, times[1:])):
        raise ValueError("frame_utc_datetimes must be strictly increasing")
    reference = _parse_datetime(reference_utc_datetime)
    if reference < times[0] or reference > times[-1]:
        raise ValueError("reference_utc_datetime must lie within the source frame time range")

    derotated, output_depth = _read_rgb(derotated_path)
    sources = [_read_rgb(path)[0] for path in source_paths]
    if any(source.shape != derotated.shape for source in sources):
        raise ValueError("All source images must have the same dimensions as the de-rotated image")

    parsed_tracks: list[dict[str, Any]] = []
    for index, raw in enumerate(feature_tracks):
        name = str(raw.get("name") or f"feature_{index + 1}")
        raw_centers = raw.get("centers")
        if not isinstance(raw_centers, list) or len(raw_centers) != len(source_paths):
            raise ValueError(f"Feature {name!r} must provide one [x, y] center per source frame")
        centers: list[tuple[float, float]] = []
        for center in raw_centers:
            if not isinstance(center, (list, tuple)) or len(center) != 2:
                raise ValueError(f"Feature {name!r} contains an invalid center: {center!r}")
            x, y = float(center[0]), float(center[1])
            if not (0 <= x < derotated.shape[1] and 0 <= y < derotated.shape[0]):
                raise ValueError(f"Feature {name!r} center is outside the image: {[x, y]}")
            centers.append((x, y))
        radius = float(raw.get("radius", 9.0))
        radius_x = float(raw.get("radius_x", radius))
        radius_y = float(raw.get("radius_y", radius))
        feather = float(raw.get("feather", min(radius_x, radius_y) / 3.0))
        cleanup_margin = float(raw.get("cleanup_margin", 10.0))
        if min(radius_x, radius_y, feather) <= 0 or cleanup_margin < 0:
            raise ValueError(f"Feature {name!r} radii/feather must be positive and cleanup_margin non-negative")
        target_raw = raw.get("target_center")
        if target_raw is not None:
            if not isinstance(target_raw, (list, tuple)) or len(target_raw) != 2:
                raise ValueError(f"Feature {name!r} target_center must be [x, y]")
            target = (float(target_raw[0]), float(target_raw[1]))
        else:
            target = _interpolate_center(times, centers, reference)
        parsed_tracks.append(
            {
                "name": name,
                "centers": centers,
                "target": target,
                "radii": (radius_x, radius_y),
                "feather": feather,
                "cleanup_margin": cleanup_margin,
            }
        )

    nearest_index = min(range(len(times)), key=lambda i: abs((times[i] - reference).total_seconds()))
    base_smooth = _blur(derotated, blur_radius)
    cleanup = np.zeros(derotated.shape[:2], dtype=np.float32)
    for track in parsed_tracks:
        radii = (
            track["radii"][0] + track["cleanup_margin"],
            track["radii"][1] + track["cleanup_margin"] / 2.0,
        )
        cleanup = np.maximum(
            cleanup,
            _track_alpha(derotated.shape[:2], track["centers"], radii, track["feather"] + 1.0),
        )
    repaired = derotated * (1.0 - cleanup[..., None]) + base_smooth * cleanup[..., None]

    source = sources[nearest_index]
    for track in parsed_tracks:
        source_center = track["centers"][nearest_index]
        target_center = track["target"]
        shifted = _shift(source, target_center[0] - source_center[0], target_center[1] - source_center[1])
        shifted_smooth = _blur(shifted, blur_radius)
        real_detail_on_base = np.clip(base_smooth + (shifted - shifted_smooth), 0.0, 1.0)
        feature_alpha = _ellipse_alpha(
            derotated.shape[:2], target_center, track["radii"], track["feather"]
        )[..., None]
        repaired = repaired * (1.0 - feature_alpha) + real_detail_on_base * feature_alpha

    repaired = np.clip(repaired, 0.0, 1.0)
    if output_depth == 16:
        _write_png16_rgb(output_path, np.rint(repaired * 65535.0).astype(np.uint16))
    else:
        Image.fromarray(np.rint(repaired * 255.0).astype(np.uint8), "RGB").save(output_path, "PNG")

    return {
        "output_path": str(output_path),
        "size_bytes": output_path.stat().st_size,
        "sha256": hashlib.sha256(output_path.read_bytes()).hexdigest(),
        "dimensions": {"width": derotated.shape[1], "height": derotated.shape[0]},
        "bit_depth": output_depth,
        "reference_utc_datetime": reference.isoformat().replace("+00:00", "Z"),
        "real_source_path": str(source_paths[nearest_index]),
        "real_source_utc_datetime": times[nearest_index].isoformat().replace("+00:00", "Z"),
        "features": [
            {
                "name": track["name"],
                "target_center": [round(track["target"][0], 3), round(track["target"][1], 3)],
                "radius_x": track["radii"][0],
                "radius_y": track["radii"][1],
            }
            for track in parsed_tracks
        ],
        "method": "trail suppression plus real single-frame high-frequency reconstruction",
        "original_preserved": True,
        "created": True,
    }
