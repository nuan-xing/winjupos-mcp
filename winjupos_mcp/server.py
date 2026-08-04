from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import Image, MCPServer
from mcp_types import ToolAnnotations

from . import __version__
from .controller import WinJUPOSController


controller = WinJUPOSController()

server = MCPServer(
    name="winjupos",
    title="WinJUPOS 12.4.1",
    version=__version__,
    description="Local Windows integration for WinJUPOS planetary image measurement and de-rotation workflows.",
    instructions=(
        "Use get_status before GUI operations. Prefer get_central_meridian for read-only calculations and "
        "open_settings_file for existing .ims/.icm/.ics/.drs/.mcs files. WinJUPOS is single-process stateful "
        "software, so call GUI tools serially. Never run a computation until the user has reviewed inputs, "
        "output destination, and overwrite behavior. F11 Jupiter alignment is only a starting fit and requires "
        "visual verification before saving. When moons or shadows move across a long image-de-rotation span, "
        "use repair_derotation_satellites after F12 instead of accepting a stretched trail. Do not rewrite "
        "WinJUPOS binary settings files."
    ),
    log_level="WARNING",
)


READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
GUI_WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)
GUI_DESTRUCTIVE = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False)
ARTIFACT_WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)


@server.tool(
    title="Get WinJUPOS status",
    description="Check installation, version, process state, active planet, and currently open WinJUPOS modules.",
    annotations=READ_ONLY,
    structured_output=True,
)
def get_status() -> dict[str, Any]:
    return controller.get_status()


@server.tool(
    title="List WinJUPOS modules",
    description="List stable module keys accepted by open_module and capture_window.",
    annotations=READ_ONLY,
    structured_output=True,
)
def list_modules() -> dict[str, Any]:
    return controller.list_modules()


@server.tool(
    title="Calculate central meridian",
    description=(
        "Use WinJUPOS's native command-line calculator to return central-meridian systems and optional altitude "
        "for a Solar System body at a UTC timestamp."
    ),
    annotations=READ_ONLY,
    structured_output=True,
)
def get_central_meridian(
    body: str,
    utc_datetime: str,
    longitude_east: float | None = None,
    latitude_north: float | None = None,
    include_altitude: bool = False,
) -> dict[str, Any]:
    return controller.get_central_meridian(
        body=body,
        utc_datetime=utc_datetime,
        longitude_east=longitude_east,
        latitude_north=latitude_north,
        include_altitude=include_altitude,
    )


@server.tool(
    title="Launch WinJUPOS",
    description="Launch WinJUPOS if needed and bring its main window to the foreground.",
    annotations=GUI_WRITE,
    structured_output=True,
)
def launch_winjupos(activate: bool = True) -> dict[str, Any]:
    return controller.ensure_running(activate=activate)


@server.tool(
    title="Set active celestial body",
    description="Set the active WinJUPOS body, such as jupiter, mars, saturn, moon, or venus.",
    annotations=GUI_WRITE,
    structured_output=True,
)
def set_planet(planet: str) -> dict[str, Any]:
    return controller.set_planet(planet)


@server.tool(
    title="Open WinJUPOS module",
    description="Open or focus a named WinJUPOS module. Call list_modules to obtain stable module keys.",
    annotations=GUI_WRITE,
    structured_output=True,
)
def open_module(module: str, activate: bool = True) -> dict[str, Any]:
    return controller.open_module(module, activate=activate)


@server.tool(
    title="Open WinJUPOS settings file",
    description=(
        "Open an existing WinJUPOS binary settings file (.ims, .mcs, .icm, .ics, .drs, .pcs, .ses, or .grs) "
        "through the native explicit-file entry point."
    ),
    annotations=GUI_WRITE,
    structured_output=True,
)
def open_settings_file(path: str, activate: bool = True) -> dict[str, Any]:
    return controller.open_settings_file(path, activate=activate)


@server.tool(
    title="Open image for measurement",
    description=(
        "Open a local image in a new Image measurement window. Refuses if that module is already open so it "
        "cannot replace potentially unsaved work. This does not save or overwrite an .ims file; capture the "
        "window afterward to verify that WinJUPOS loaded the intended image."
    ),
    annotations=GUI_WRITE,
    structured_output=True,
)
def open_image_for_measurement(path: str) -> dict[str, Any]:
    return controller.open_image_for_measurement(path)


@server.tool(
    title="Configure image measurement",
    description=(
        "Set the UTC date/time and optional observer/image-information text in the currently open Jupiter "
        "measurement, then verify WinJUPOS central-meridian values."
    ),
    annotations=GUI_WRITE,
    structured_output=True,
)
def configure_image_measurement(
    utc_datetime: str,
    observer: str | None = None,
    image_info: str | None = None,
) -> dict[str, Any]:
    return controller.configure_image_measurement(utc_datetime, observer, image_info)


@server.tool(
    title="Save image measurement",
    description="Save the open image measurement to a new allowed .ims path. Existing files are never overwritten.",
    annotations=GUI_WRITE,
    structured_output=True,
)
def save_image_measurement(path: str) -> dict[str, Any]:
    return controller.save_image_measurement(path)


@server.tool(
    title="Close WinJUPOS module",
    description=(
        "Close an open WinJUPOS module. The tool refuses to dismiss unsaved-state or confirmation dialogs."
    ),
    annotations=GUI_DESTRUCTIVE,
    structured_output=True,
)
def close_module(module: str) -> dict[str, Any]:
    return controller.close_module(module)


@server.tool(
    title="Auto-align Jupiter outline",
    description=(
        "Trigger WinJUPOS F11 automatic outline alignment for a Jupiter image. The result must be visually "
        "verified and adjusted by a human before saving."
    ),
    annotations=GUI_DESTRUCTIVE,
    structured_output=True,
)
def auto_align_jupiter() -> dict[str, Any]:
    return controller.auto_align_jupiter()


@server.tool(
    title="Ensure Jupiter north-up orientation",
    description=(
        "Inspect the open Jupiter measurement's NR/SR orientation indicator and apply WinJUPOS's 180-degree "
        "north/south flip only when the image is currently south-up."
    ),
    annotations=GUI_DESTRUCTIVE,
    structured_output=True,
)
def ensure_jupiter_north_up() -> dict[str, Any]:
    return controller.ensure_jupiter_north_up()


@server.tool(
    title="Add image measurements for de-rotation",
    description=(
        "Add one or more existing allowed .ims files to the currently open De-rotation of images module. "
        "Call capture_window afterward to review list order, weights, LD values, and computed reference time."
    ),
    annotations=GUI_WRITE,
    structured_output=True,
)
def add_derotation_measurements(paths: list[str]) -> dict[str, Any]:
    return controller.add_derotation_measurements(paths)


@server.tool(
    title="Set de-rotation LD values",
    description=(
        "Set one limb-darkening blend value per row in the open De-rotation of images list, then verify each "
        "native grid value. Call capture_window afterward for visual review."
    ),
    annotations=GUI_WRITE,
    structured_output=True,
)
def set_derotation_ld_values(values: list[float]) -> dict[str, Any]:
    return controller.set_derotation_ld_values(values)


@server.tool(
    title="Configure image de-rotation output",
    description=(
        "Configure a new non-overwriting 48-bit PNG output, image size, and north/south orientation in the open "
        "De-rotation of images module. Call capture_window and review before F12 execution."
    ),
    annotations=GUI_WRITE,
    structured_output=True,
)
def configure_derotation_output(
    destination_directory: str,
    filename: str,
    image_size: int = 448,
    north_up: bool = True,
) -> dict[str, Any]:
    return controller.configure_derotation_output(destination_directory, filename, image_size, north_up)


@server.tool(
    title="Save image de-rotation settings",
    description="Save the reviewed image de-rotation recipe to a new allowed .icm path without overwriting.",
    annotations=GUI_WRITE,
    structured_output=True,
)
def save_derotation_settings(path: str) -> dict[str, Any]:
    return controller.save_derotation_settings(path)


@server.tool(
    title="Execute image de-rotation",
    description=(
        "Run WinJUPOS Compile image (F12) for a pre-reviewed configuration and require creation of the exact new "
        "allowed PNG output path. Existing files are never overwritten."
    ),
    annotations=GUI_DESTRUCTIVE,
    structured_output=True,
)
def execute_image_derotation(output_path: str) -> dict[str, Any]:
    return controller.execute_image_derotation(output_path)


@server.tool(
    title="Repair moons and shadows after image de-rotation",
    description=(
        "Post-process a WinJUPOS de-rotated PNG when moving moons or their shadows were stretched into trails. "
        "For each feature, provide one [x,y] center per time-ordered source image plus its radius. The tool "
        "interpolates the feature position at the requested reference time, suppresses its complete trail, and "
        "restores only real high-frequency detail from the nearest source frame. It never invents moon detail, "
        "never overwrites inputs, and preserves 16-bit RGB when the WinJUPOS result is 48-bit PNG. An optional "
        "target_center per feature can override interpolation after visual registration."
    ),
    annotations=ARTIFACT_WRITE,
    structured_output=True,
)
def repair_derotation_satellites(
    derotated_path: str,
    source_paths: list[str],
    frame_utc_datetimes: list[str],
    reference_utc_datetime: str,
    output_path: str,
    feature_tracks: list[dict[str, Any]],
    blur_radius: float = 5.5,
) -> dict[str, Any]:
    return controller.repair_derotation_satellites(
        derotated_path=derotated_path,
        source_paths=source_paths,
        frame_utc_datetimes=frame_utc_datetimes,
        reference_utc_datetime=reference_utc_datetime,
        output_path=output_path,
        feature_tracks=feature_tracks,
        blur_radius=blur_radius,
    )


@server.tool(
    title="Capture WinJUPOS window",
    description=(
        "Capture the main window or an open module as an image for visual review. This writes a bounded local "
        "screenshot artifact and may launch or focus WinJUPOS."
    ),
    annotations=ARTIFACT_WRITE,
)
def capture_window(target: str = "main") -> Image:
    return Image(path=controller.capture_window(target))


@server.tool(
    title="List WinJUPOS settings files",
    description="List supported WinJUPOS settings files under an allowed local directory.",
    annotations=READ_ONLY,
    structured_output=True,
)
def list_settings_files(
    directory: str,
    extensions: list[str] | None = None,
    recursive: bool = False,
    limit: int = 200,
) -> dict[str, Any]:
    return controller.list_settings_files(directory, extensions, recursive, limit)


@server.tool(
    title="Inspect WinJUPOS settings file",
    description=(
        "Return safe metadata, hash, binary header, and bounded embedded strings from a WinJUPOS settings file "
        "without modifying its proprietary binary contents."
    ),
    annotations=READ_ONLY,
    structured_output=True,
)
def inspect_settings_file(path: str) -> dict[str, Any]:
    return controller.inspect_settings_file(path)


def main() -> None:
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
