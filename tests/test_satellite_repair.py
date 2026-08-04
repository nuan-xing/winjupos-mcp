from __future__ import annotations

import hashlib
import struct
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from winjupos_mcp.satellite_repair import _write_png16_rgb, repair_satellite_trails


class SatelliteRepairTests(unittest.TestCase):
    def test_preserves_16_bit_output_and_does_not_modify_input(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            centers = [(20, 32), (30, 32)]
            sources: list[Path] = []
            source_arrays: list[np.ndarray] = []
            for index, center in enumerate(centers):
                image = Image.new("RGB", (64, 64), (52, 52, 52))
                draw = ImageDraw.Draw(image)
                draw.ellipse(
                    (center[0] - 4, center[1] - 4, center[0] + 4, center[1] + 4),
                    fill=(8, 8, 8),
                )
                path = root / f"source-{index}.png"
                image.save(path)
                sources.append(path)
                source_arrays.append(np.asarray(image, dtype=np.float32) / 255.0)

            averaged = np.mean(source_arrays, axis=0)
            derotated = root / "derotated.png"
            _write_png16_rgb(derotated, np.rint(averaged * 65535.0).astype(np.uint16))
            before_hash = hashlib.sha256(derotated.read_bytes()).hexdigest()
            output = root / "repaired.png"

            result = repair_satellite_trails(
                derotated_path=derotated,
                source_paths=sources,
                frame_utc_datetimes=["2026-01-01T00:00:00Z", "2026-01-01T00:10:00Z"],
                reference_utc_datetime="2026-01-01T00:08:00Z",
                output_path=output,
                feature_tracks=[
                    {
                        "name": "moon",
                        "centers": [[20, 32], [30, 32]],
                        "radius": 7,
                        "cleanup_margin": 5,
                    }
                ],
                blur_radius=3.0,
            )

            self.assertTrue(output.is_file())
            self.assertEqual(result["bit_depth"], 16)
            self.assertEqual(result["features"][0]["target_center"], [28.0, 32.0])
            self.assertEqual(hashlib.sha256(derotated.read_bytes()).hexdigest(), before_hash)
            header = output.read_bytes()[:29]
            width, height, depth, color, _, _, interlace = struct.unpack(">IIBBBBB", header[16:29])
            self.assertEqual((width, height, depth, color, interlace), (64, 64, 16, 2, 0))

    def test_rejects_naive_datetimes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            image = Image.new("RGB", (16, 16), "black")
            source_paths = [root / "a.png", root / "b.png"]
            for path in source_paths:
                image.save(path)
            derotated = root / "body.png"
            image.save(derotated)

            with self.assertRaisesRegex(ValueError, "explicit UTC offset"):
                repair_satellite_trails(
                    derotated_path=derotated,
                    source_paths=source_paths,
                    frame_utc_datetimes=["2026-01-01T00:00:00", "2026-01-01T00:10:00Z"],
                    reference_utc_datetime="2026-01-01T00:05:00Z",
                    output_path=root / "out.png",
                    feature_tracks=[{"centers": [[4, 4], [5, 4]], "radius": 2}],
                )


if __name__ == "__main__":
    unittest.main()
