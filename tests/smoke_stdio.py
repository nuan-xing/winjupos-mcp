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
        args=[],
        cwd=PROJECT,
        env=env,
        encoding="utf-8",
    )
    async with stdio_client(parameters) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream, read_timeout_seconds=20) as session:
            initialized = await session.initialize()
            tools = await session.list_tools()
            tool_names = {tool.name for tool in tools.tools}
            required = {
                "get_status",
                "get_central_meridian",
                "open_module",
                "open_settings_file",
                "capture_window",
                "configure_image_measurement",
                "save_image_measurement",
                "ensure_jupiter_north_up",
                "add_derotation_measurements",
                "set_derotation_ld_values",
                "configure_derotation_output",
                "save_derotation_settings",
                "execute_image_derotation",
                "repair_derotation_satellites",
            }
            assert required <= tool_names, (required, tool_names)

            status = await session.call_tool("get_status")
            assert not status.is_error
            status_data = status.structured_content
            assert status_data and status_data["installed"] is True
            assert status_data["version"] == "12.4.1.0"

            cm = await session.call_tool(
                "get_central_meridian",
                {
                    "body": "jupiter",
                    "utc_datetime": "2026-08-03T12:00:00Z",
                    "longitude_east": 121.5,
                    "latitude_north": 31.2,
                    "include_altitude": True,
                },
            )
            assert not cm.is_error
            cm_data = cm.structured_content
            assert cm_data and set(cm_data["central_meridian_degrees"]) == {"I", "II", "III"}
            assert cm_data["altitude_degrees"] is not None

            print(
                json.dumps(
                    {
                        "server": initialized.server_info.name,
                        "version": initialized.server_info.version,
                        "tool_count": len(tool_names),
                        "status_version": status_data["version"],
                        "cm": cm_data["central_meridian_degrees"],
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )


if __name__ == "__main__":
    anyio.run(run)
