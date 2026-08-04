from __future__ import annotations

import json
import os
from pathlib import Path

import anyio
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client


PROJECT = Path(__file__).resolve().parents[1]


async def run() -> None:
    env = dict(os.environ)
    env.update(
        {
            "PYTHONUTF8": "1",
            "PYTHONIOENCODING": "utf-8",
            "WINJUPOS_EXE": r"D:\WinJUPOS 12.4.1\WinJUPOS.x64.exe",
            "WINJUPOS_ALLOWED_ROOTS": rf"D:\Desktop\astro;D:\WinJUPOS 12.4.1;{PROJECT}",
        }
    )
    parameters = StdioServerParameters(
        command=str(PROJECT / "run_server.cmd"),
        cwd=PROJECT,
        env=env,
        encoding="utf-8",
    )
    async with stdio_client(parameters) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream, read_timeout_seconds=30) as session:
            await session.initialize()
            launched = await session.call_tool("launch_winjupos", {"activate": False})
            assert not launched.is_error
            planet = await session.call_tool("set_planet", {"planet": "jupiter"})
            assert not planet.is_error and planet.structured_content["verified"] is True
            image_opened = await session.call_tool(
                "open_image_for_measurement",
                {"path": r"D:\WinJUPOS 12.4.1\WinJUPOS_Icon.png"},
            )
            assert not image_opened.is_error
            assert image_opened.structured_content["file_dialog"]["dialog_closed"] is True
            image_screenshot = await session.call_tool(
                "capture_window", {"target": "image_measurement"}
            )
            assert not image_screenshot.is_error
            assert any(getattr(item, "type", None) == "image" for item in image_screenshot.content)
            refused_planet_change = await session.call_tool("set_planet", {"planet": "mars"})
            assert refused_planet_change.is_error
            opened = await session.call_tool(
                "open_module", {"module": "derotation_images", "activate": False}
            )
            assert not opened.is_error
            screenshot = await session.call_tool("capture_window", {"target": "derotation_images"})
            assert not screenshot.is_error
            assert any(getattr(item, "type", None) == "image" for item in screenshot.content)
            status = await session.call_tool("get_status")
            data = status.structured_content
            assert data["active_planet"] == "jupiter"
            assert any(item["key"] == "derotation_images" for item in data["open_modules"])
            print(
                json.dumps(
                    {
                        "planet": data["active_planet"],
                        "image_measurement": "loaded_and_captured",
                        "unsafe_planet_change": "refused",
                        "module": "derotation_images",
                        "screenshot_content": "image",
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )


if __name__ == "__main__":
    anyio.run(run)
