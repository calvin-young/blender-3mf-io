# Blender add-on to import and export 3MF files.
# Copyright (C) 2020 Ghostkeeper
# Copyright (C) 2025 Jack (modernization for Blender 4.2+)
# This add-on is free software; you can redistribute it and/or modify it under the terms of the GNU General Public
# License as published by the Free Software Foundation; either version 2 of the License, or (at your option) any later
# version.
# This add-on is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; without even the implied
# warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU General Public License for more details.
# You should have received a copy of the GNU General Public License along with this program; if not, write to the Free
# Software Foundation, Inc., 51 Franklin Street, Fifth Floor, Boston, MA 02110-1301 USA.

# <pep8 compliant>

"""
3MF Export operator for Blender.

This module contains the main ``Export3MF`` operator that handles the UI and
dispatches to format-specific exporters (Standard, Orca Slicer, PrusaSlicer).
"""

from __future__ import annotations

import mathutils
from typing import Dict, Set

import bpy
import bpy.props
import bpy.types
import bpy_extras.io_utils
from bl_operators.presets import AddPresetBase

from ..common.extensions import ExtensionManager
from ..common.logging import debug, warn, error
from ..common.size import draw_size, format_length, size_problem
from ..common.units import export_unit_scale

from .archive import create_archive
from .components import collect_mesh_objects, is_export_root
from .context import ExportContext, ExportOptions
from .geometry import check_non_manifold_geometry, clear_all_raw_geometry
from .layer_flattening import flattened_layers
from .orca import OrcaExporter
from .prusa import PrusaExporter
from .standard import StandardExporter
from ..progress import DONE_NOTE_SECONDS, DONE_SECONDS, ProgressReporter, PHASES, get_progress_mode

# The top-level package name — works in both dev (io_mesh_3mf.export_3mf)
# and installed-extension namespace (bl_ext.user_default.io_mesh_3mf.export_3mf).
_ADDON_PACKAGE = __package__.rsplit(".", 1)[0]

# IDE and Documentation support.
__all__ = ["Export3MF", "EXPORT_MT_threemf_presets", "EXPORT_OT_threemf_preset"]


# ---------------------------------------------------------------------------
# Scene detection helpers
# ---------------------------------------------------------------------------

def _scene_has_paint_textures() -> bool:
    """Check if any mesh in the current scene has MMU paint texture data."""
    for obj in bpy.data.objects:
        if obj.type != "MESH" or obj.data is None:
            continue
        if obj.data.get("3mf_is_paint_texture"):
            return True
    return False


def _draw_rating_popup(self, context):
    """Draw callback for the rating nudge popup_menu."""
    layout = self.layout
    layout.separator(factor=0.5)
    col = layout.column(align=True)
    col.label(text="You've exported several files now, glad it's been useful!", icon='FUND')
    col.separator(factor=0.4)
    col.label(text="A quick rating on the Blender Extensions marketplace would")
    col.label(text="be really appreciated, and helps support continued development.")
    layout.separator()
    layout.operator("threemf.rating_nudge", text="Rate it \u2605  (opens browser)").action = "RATE"
    layout.operator("threemf.rating_nudge", text="Remind me after 5 more exports").action = "SNOOZE"
    layout.operator("threemf.rating_nudge", text="Don't ask again").action = "DISMISS"
    layout.separator(factor=0.5)


def _maybe_show_rating_nudge(context) -> None:
    """Increment the export counter and schedule a rating prompt if the threshold is reached.

    The popup is deferred via bpy.app.timers so it fires after the export
    operator has fully returned — Blender cannot open a dialog from inside a
    running operator's execute().  The timer callback uses temp_override to
    supply a real window, which is required for INVOKE_DEFAULT to work.
    """
    try:
        prefs_entry = context.preferences.addons.get(_ADDON_PACKAGE)
        if prefs_entry is None:
            return
        prefs = prefs_entry.preferences
        if prefs.rating_prompt_after == -1:
            return  # User permanently dismissed the prompt
        prefs.export_count += 1
        if prefs.export_count >= prefs.rating_prompt_after:
            def _show():
                try:
                    wm = bpy.context.window_manager
                    for window in wm.windows:
                        with bpy.context.temp_override(window=window, screen=window.screen):
                            wm.popup_menu(_draw_rating_popup, title="Enjoying 3MF Format?", icon='FUND')
                        break
                except Exception:
                    pass
            bpy.app.timers.register(_show, first_interval=0.1)
    except Exception:
        pass  # Never let the nudge break an export


def _select_exporter(ctx, context, mesh_objects, has_materials):
    """Choose the right exporter based on mode, scene data, and user options.

    :param ctx: The ExportContext.
    :param context: The Blender context.
    :param mesh_objects: List of mesh objects being exported.
    :param has_materials: Whether any mesh has material slots.
    :return: An exporter instance (StandardExporter, OrcaExporter, or PrusaExporter).
    """
    mode = ctx.options.use_orca_format
    slicer = ctx.options.mmu_slicer_format

    # --- Explicit PAINT mode ---
    if mode == "PAINT":
        if slicer == "ORCA":
            return OrcaExporter(ctx)
        elif slicer == "PRUSA":
            if ctx.project_template_path or ctx.object_settings:
                warn(
                    "project_template and object_settings are Orca-specific "
                    "features and will be ignored for PrusaSlicer export"
                )
            return PrusaExporter(ctx)
        return StandardExporter(ctx)

    # --- Explicit STANDARD mode — always spec-compliant ---
    if mode == "STANDARD":
        debug("Standard mode: using spec-compliant StandardExporter")
        return StandardExporter(ctx)

    # --- AUTO mode — detect and dispatch ---
    # Orca-specific API features force OrcaExporter
    if ctx.project_template_path or ctx.object_settings:
        return OrcaExporter(ctx)

    # Check for MMU paint textures — route to slicer exporter
    has_paint = any(
        obj.data.get("3mf_is_paint_texture")
        for obj in mesh_objects
        if obj.type == "MESH" and obj.data is not None
    )
    if has_paint:
        debug("AUTO: MMU paint textures detected — promoting to PAINT mode")
        ctx.options.use_orca_format = "PAINT"
        if slicer == "ORCA":
            return OrcaExporter(ctx)
        elif slicer == "PRUSA":
            return PrusaExporter(ctx)
        return OrcaExporter(ctx)

    if has_materials:
        # Passthrough data from prior import → StandardExporter for round-trip
        scene = context.scene
        has_passthrough = bool(
            scene.get("3mf_colorgroups")
            or scene.get("3mf_compositematerials")
            or scene.get("3mf_multiproperties")
            or scene.get("3mf_textures")
            or scene.get("3mf_texture_groups")
            or scene.get("3mf_pbr_display_props")
            or scene.get("3mf_pbr_texture_displays")
        )
        if has_passthrough:
            debug(
                "AUTO: passthrough Materials Extension data detected, "
                "using StandardExporter for round-trip fidelity"
            )
            return StandardExporter(ctx)

        # Textures (single or layered) only exist in the Materials Extension:
        # slicer projects would drop them.
        from .layers import detect_layered_materials
        from .materials import detect_textured_materials
        if detect_layered_materials(mesh_objects) or detect_textured_materials(mesh_objects):
            debug("AUTO: textured materials detected, using StandardExporter")
            return StandardExporter(ctx)

        # Material slots present — use Orca for slicer compatibility
        debug("AUTO: materials detected, using OrcaExporter for slicer compatibility")
        return OrcaExporter(ctx)

    # No materials, no paint — plain geometry
    return StandardExporter(ctx)


# ---------------------------------------------------------------------------
# Export Presets
# ---------------------------------------------------------------------------

class EXPORT_MT_threemf_presets(bpy.types.Menu):
    """Preset menu for 3MF export settings."""

    bl_label = "3MF Export Presets"
    preset_subdir = "operator/export_mesh.threemf"
    preset_operator = "script.execute_preset"
    draw = bpy.types.Menu.draw_preset


class EXPORT_OT_threemf_preset(AddPresetBase, bpy.types.Operator):
    """Add or remove a 3MF export preset."""

    bl_idname = "export_mesh.threemf_preset_add"
    bl_label = "Add 3MF Export Preset"
    preset_menu = "EXPORT_MT_threemf_presets"

    # Presets are stored as Python scripts in:
    #   <blender_config>/scripts/presets/operator/export_mesh.threemf/
    preset_subdir = "operator/export_mesh.threemf"

    preset_defines = [
        "op = bpy.context.active_operator",
    ]

    preset_values = [
        "op.use_selection",
        "op.export_mode",
        "op.batch_keep_hierarchy",
        "op.part_names",
        "op.export_hidden",
        "op.include_disabled",
        "op.global_scale",
        "op.export_location",
        "op.use_mesh_modifiers",
        "op.coordinate_precision",
        "op.compression_level",
        "op.use_orca_format",
        "op.use_components",
        "op.flatten_hierarchy",
        "op.layered_textures",
        "op.mmu_slicer_format",
        "op.slicer_profile",
        "op.subdivision_depth",
        "op.thumbnail_mode",
        "op.thumbnail_resolution",
        "op.strip_identifying_data",
    ]


def _size_mm(mesh_objects, scale: float):
    """Width, depth and height in millimetres of the objects' bounding boxes, or None."""
    corners = [obj.matrix_world @ mathutils.Vector(corner) for obj in mesh_objects for corner in obj.bound_box]
    if not corners:
        return None
    return tuple((max(c[i] for c in corners) - min(c[i] for c in corners)) * scale for i in range(3))


def _safe_filename(name: str) -> str:
    """Make an object name usable as a file name, the way Blender's STL batch export does."""
    return "".join("_" if char in ' /\\:*?"<>|' or ord(char) < 32 else char for char in name)


# Cache for dynamic enum to prevent Blender GC issues.
_thumbnail_image_cache: list = []


def _thumbnail_image_items(self, context):
    """Dynamic enum callback listing images in the current .blend file."""
    global _thumbnail_image_cache
    items = []
    for img in bpy.data.images:
        # Skip internal renders, viewers, and zero-pixel images.
        if img.type in {"RENDER_RESULT", "COMPOSITING"}:
            continue
        items.append((img.name, img.name, "", "IMAGE_DATA", len(items)))
    # Always offer a "Custom File Path" option at the end.
    items.append(
        ("__CUSTOM_PATH__", "Custom File Path", "Enter a file path manually", "FILEBROWSER", len(items))
    )
    _thumbnail_image_cache = items
    return _thumbnail_image_cache


# Cache for dynamic enum to prevent Blender GC issues.
_slicer_profile_cache: list = []

# Vendor strings grouped by slicer format compatibility.
_ORCA_VENDORS = {"Orca Slicer", "BambuStudio"}
_PRUSA_VENDORS = {"PrusaSlicer", "SuperSlicer"}


def _slicer_profile_items(self, context):
    """Dynamic enum items listing saved slicer profiles filtered by slicer format."""
    global _slicer_profile_cache

    slicer_fmt = getattr(self, "mmu_slicer_format", "ORCA")
    if slicer_fmt == "PRUSA":
        allowed = _PRUSA_VENDORS
        default_label = "None"
        default_tip = (
            "PrusaSlicer can interpret color zones without an embedded profile. "
            "Optionally add one in Preferences > Add-ons > 3MF > Advanced"
        )
    else:
        allowed = _ORCA_VENDORS
        default_label = "Default (Bambu A1)"
        default_tip = (
            "Uses built-in Bambu Lab A1 template. "
            "Add more profiles in Preferences > Add-ons > 3MF > Advanced"
        )

    items = [("NONE", default_label, default_tip)]
    try:
        from ..slicer_profiles import list_profiles

        for profile in list_profiles():
            if profile.vendor not in allowed and profile.vendor != "Unknown":
                continue
            name = profile.name[:64]
            detail = profile.machine or profile.vendor
            items.append((
                name,
                name,
                f"Slicer profile: {detail} (from {profile.source_file})",
            ))
    except Exception:
        pass
    _slicer_profile_cache = items
    return items


class _BatchFileProgress:
    """Reports one file's progress as its share of the batch's single progress card."""

    def __init__(self, reporter, index: int, count: int):
        self.reporter = reporter
        self.index = index
        self.count = count

    def update(self, percent: float, phase_index: int, message: str = "") -> None:
        if self.reporter is not None:
            self.reporter.update(
                (self.index + percent) / self.count, phase_index,
                f"File {self.index + 1}/{self.count}: {message}",
            )

    def finish(self) -> None:
        pass  # The batch finishes the card.


def _discard_archive(archive, filepath: str) -> None:
    """Close and remove the archive of an export that didn't finish.

    An open file can't be deleted or replaced on Windows, and what's written so
    far isn't a valid 3MF.
    """
    import os
    try:
        archive.close()
    except Exception as e:
        debug(f"Closing the unfinished archive failed: {e}")
    try:
        os.remove(filepath)
    except OSError as e:
        debug(f"Removing the unfinished archive failed: {e}")


# Export As for the rest of the session, once the user picked one in the dialog; and what the dialog proposed.
_chosen_export_as = None
_proposed_export_as = None


def default_export_as(preferred: str, part_count: int) -> str:
    """What Export As starts at: the user's choice this session, else Print File for several parts.

    A part file would merge several parts, such as a packed build, into one and center it.
    """
    if _chosen_export_as is not None:
        return _chosen_export_as
    if preferred == "PART_FILE" and part_count > 1:
        return "PRINT_FILE"
    return preferred


# Settings that "Export As" chooses for a part file and each kind of print file.
# Custom leaves every option to the user.
EXPORT_AS_SETTINGS = {
    "PART": {"export_mode": "ONE_PART", "use_orca_format": "STANDARD", "export_location": "CENTER",
             "part_names": "AUTO", "use_components": True, "flatten_hierarchy": False},
    "PBF": {"export_mode": "PARTS", "use_orca_format": "STANDARD", "export_location": "KEEP",
            "part_names": "AUTO", "use_components": True},
    "ORCA": {"export_mode": "PARTS", "use_orca_format": "AUTO", "mmu_slicer_format": "ORCA",
             "export_location": "CENTER", "part_names": "AUTO", "use_components": True},
    "PRUSA": {"export_mode": "PARTS", "use_orca_format": "AUTO", "mmu_slicer_format": "PRUSA",
              "export_location": "CENTER", "part_names": "AUTO", "use_components": True},
}


class Export3MF(bpy.types.Operator, bpy_extras.io_utils.ExportHelper):
    """
    Operator that exports a 3MF file from Blender.
    """

    # Metadata.
    bl_idname = "export_mesh.threemf"
    bl_label = "Export 3MF"
    bl_description = "Save the current scene to 3MF"
    filename_ext = ".3mf"

    # Options for the user.
    filter_glob: bpy.props.StringProperty(default="*.3mf", options={"HIDDEN"})
    export_as: bpy.props.EnumProperty(
        name="Export As",
        description="What kind of file to write, which sets the other options to suit it. A part file holds "
                    "one part made of components, named after the file; a print file holds every part as its "
                    "own build item where it sits. See docs/EXPORT_AS.md in the add-on's repository",
        items=[
            ("PART_FILE", "A Part File", "A single part in its own file"),
            ("PRINT_FILE", "A Print File",
             "A build for a powder-bed printer, or a slicer project, with each part where it belongs"),
            ("CUSTOM", "Custom", "Choose every option yourself"),
        ],
        default="CUSTOM",
    )
    center_part: bpy.props.BoolProperty(
        name="Center",
        description="Center the part on the origin in X and Y, with its lowest point at Z=0. "
                    "Off keeps it where it is in the scene",
        default=True,
    )
    printer_type: bpy.props.EnumProperty(
        name="Printer",
        description="The kind of printer, or the slicer, the file goes to",
        items=[
            ("PBF", "PBF (MJF, SLS)",
             "A build for powder-bed fusion printers: Multi Jet Fusion, SLS and others"),
            ("ORCA", "Orca / Bambu", "An Orca Slicer or Bambu Studio project with filament colors"),
            ("PRUSA", "Prusa / SuperSlicer", "A PrusaSlicer or SuperSlicer project with filament colors"),
        ],
        default="PBF",
    )
    print_parts: bpy.props.EnumProperty(
        name="Parts",
        description="What makes one part in a print file",
        items=[
            ("OBJECTS", "One per Object",
             "An object and everything parented to it make one part, made of components"),
            ("MESHES", "One per Mesh", "Every mesh is its own part"),
        ],
        default="OBJECTS",
    )
    use_selection: bpy.props.BoolProperty(
        name="Selection Only",
        description="Export selected objects only.",
        default=False,
    )
    export_mode: bpy.props.EnumProperty(
        name="Layout",
        description="How the exported objects are arranged in 3MF files",
        items=[
            ("PARTS", "Separate Parts in One File",
             "One 3MF file with each object as its own part, as in a build"),
            ("ONE_PART", "One Part in One File",
             "One 3MF file with all the objects grouped into a single part"),
            ("BATCH", "One File per Part (Batch)",
             "A 3MF file for each part, named like Blender's STL batch export: "
             "the file name typed here followed by the part name"),
        ],
        default="PARTS",
    )
    batch_keep_hierarchy: bpy.props.BoolProperty(
        name="Keep Hierarchies Together",
        description="In a batch export, write an object and its children to one file. "
                    "When off, every mesh object gets its own file",
        default=True,
    )
    part_names: bpy.props.EnumProperty(
        name="Part Names",
        description="What to name the parts inside the 3MF file",
        items=[
            ("AUTO", "Automatic",
             "File name for a file with one part, the object names for a file with several parts"),
            ("FILE", "File Name",
             "Name the part after the file. With several parts, the file name goes in front of each "
             "object name"),
            ("OBJECT", "Object Name", "The Blender object names"),
            ("MESH", "Mesh Name", "The names of the objects' mesh data"),
        ],
        default="AUTO",
    )
    export_hidden: bpy.props.BoolProperty(
        name="Include Hidden",
        description="Export objects hidden in the viewport (eye icon, collection visibility)",
        default=False,
    )
    include_disabled: bpy.props.BoolProperty(
        name="Include Disabled",
        description=(
            "Include objects disabled for rendering (camera icon) "
            "and objects in excluded collections"
        ),
        default=False,
    )
    global_scale: bpy.props.FloatProperty(
        name="Scale", default=1.0, soft_min=0.001, soft_max=1000.0, min=1e-6, max=1e6, precision=4
    )
    export_location: bpy.props.EnumProperty(
        name="Location",
        description="Where to place exported objects in the 3MF file",
        items=[
            (
                "CENTER",
                "Center and Drop to Bed",
                "Center objects on the origin in X and Y, and move them down so the "
                "lowest point is at Z=0, ready to print on an FDM slicer's bed",
            ),
            (
                "KEEP",
                "Keep Original",
                "Keep object positions from the Blender scene. Use when placement matters, "
                "e.g. pre-arranged build volumes or parts that should line up with other files",
            ),
        ],
        default="CENTER",
    )
    use_mesh_modifiers: bpy.props.BoolProperty(
        name="Apply Modifiers",
        description="Apply the modifiers before saving.",
        default=True,
    )
    coordinate_precision: bpy.props.IntProperty(
        name="Precision",
        description="The number of decimal digits to use in coordinates in the file.",
        default=9,
        min=0,
        max=12,
    )
    compression_level: bpy.props.IntProperty(
        name="Compression",
        description=(
            "ZIP deflate compression level. 0 = no compression (fastest, largest file), "
            "9 = maximum compression (slowest, smallest file). Default 3 balances speed and size"
        ),
        default=3,
        min=0,
        max=9,
    )
    use_orca_format: bpy.props.EnumProperty(
        name="Material Export Mode",
        description="How to export material and color data",
        items=[
            (
                "AUTO",
                "Auto",
                "Automatically detect materials and MMU paint data. "
                "Uses slicer-compatible export when colors are present, "
                "standard spec-compliant export otherwise",
            ),
            (
                "STANDARD",
                "Standard 3MF",
                "Always export spec-compliant 3MF with basematerials, textures, "
                "and proper component instancing. Use this when you want "
                "clean geometry without slicer-specific encoding",
            ),
            (
                "PAINT",
                "Paint Segmentation",
                "Export UV-painted regions as hash segmentation for multi-material printing"
                " (experimental, may be slow)",
            ),
        ],
        default="AUTO",
    )

    use_components: bpy.props.BoolProperty(
        name="Use Components",
        description="Export linked duplicates as component instances for smaller file sizes. "
        "When objects share the same mesh data (Alt+D duplicates), the mesh is exported "
        "once and referenced multiple times. Dramatically reduces file size for assemblies "
        "with repeated parts.",
        default=True,
    )

    layered_textures: bpy.props.EnumProperty(
        name="Layered Textures",
        description="Materials that blend texture layers (labels, decals): Flatten them for "
        "other programs, or keep the layers to edit them in Blender again",
        items=[
            ("FLATTEN", "Flatten",
             "For other programs: bake the layers into one texture per part, which every program "
             "shows. The scene keeps its layers"),
            ("KEEP", "Keep Layers",
             "To edit the layers in Blender again, or for programs that read them (Magics): "
             "write them as multiproperties"),
        ],
        default="FLATTEN",
    )

    flatten_hierarchy: bpy.props.BoolProperty(
        name="Flatten Hierarchy",
        description="Write child meshes directly as top-level build items instead of "
        "using component containers. Some printing services reject files that use "
        "3MF component references. Enable this to maximize compatibility",
        default=False,
    )

    mmu_slicer_format: bpy.props.EnumProperty(
        name="Slicer Format",
        description="Target slicer format for multi-material export",
        items=[
            (
                "ORCA",
                "Orca Slicer / BambuStudio",
                "Use Production Extension with paint_color attributes (Orca Slicer, BambuStudio, Handy)",
            ),
            (
                "PRUSA",
                "PrusaSlicer / SuperSlicer",
                "Use mmu_segmentation attributes (PrusaSlicer, SuperSlicer)",
            ),
        ],
        default="ORCA",
    )

    slicer_profile: bpy.props.EnumProperty(
        name="Slicer Profile",
        description=(
            "Saved slicer settings to embed in the exported 3MF. "
            "Profiles provide printer and filament configuration for the target slicer"
        ),
        items=_slicer_profile_items,
    )

    subdivision_depth: bpy.props.IntProperty(
        name="Subdivision Depth",
        description=(
            "Maximum recursive subdivision depth for paint segmentation export. "
            "Higher values capture finer color boundaries but increase export time. "
            "Each level quadruples the potential leaf nodes per triangle"
        ),
        default=7,
        min=4,
        max=10,
    )

    thumbnail_mode: bpy.props.EnumProperty(
        name="Thumbnail",
        description="How to generate the preview thumbnail embedded in the 3MF file",
        items=[
            (
                "AUTO",
                "Automatic",
                "Render a clean preview from an elevated 3/4 angle with grid and gizmos hidden",
            ),
            (
                "CUSTOM",
                "Custom Image",
                "Use a custom image file as the thumbnail",
            ),
            (
                "NONE",
                "None",
                "Do not include a thumbnail in the 3MF file",
            ),
        ],
        default="AUTO",
    )

    thumbnail_resolution: bpy.props.IntProperty(
        name="Resolution",
        description="Thumbnail width and height in pixels (square)",
        default=256,
        min=64,
        max=1024,
        step=64,
    )

    thumbnail_image: bpy.props.EnumProperty(
        name="Image",
        description="Choose an image from the current .blend file to use as the thumbnail",
        items=_thumbnail_image_items,
    )

    # No FILE_PATH subtype: its browse button can't work here, because Blender
    # can't open a second file browser while the export file browser is open.
    strip_identifying_data: bpy.props.BoolProperty(
        name="Strip Names & Metadata",
        description=(
            "Leave out object, material and texture names, part numbers, metadata, the thumbnail, "
            "timestamps, and data carried over from imported 3MF files. Geometry, colors, textures "
            "and placement are unchanged. Use when sharing parts whose names or origin are sensitive"
        ),
        default=False,
    )

    thumbnail_image_path: bpy.props.StringProperty(
        name="Path",
        description=(
            "Full path to a custom image file to use as the thumbnail. "
            "Paste the path here, or open the image in Blender first and pick it from the list"
        ),
        default="",
    )

    def invoke(self, context, event):
        """Initialize properties from preferences when the export dialog is opened."""
        prefs = context.preferences.addons.get(__package__.rsplit(".", 1)[0])
        if prefs and prefs.preferences:
            # A value passed in by the caller (a script, another add-on) wins over the saved default.
            for name, default in (
                ("coordinate_precision", "default_coordinate_precision"),
                ("compression_level", "default_compression_level"),
                ("strip_identifying_data", "default_strip_identifying_data"),
                ("export_hidden", "default_export_hidden"),
                ("use_mesh_modifiers", "default_apply_modifiers"),
                ("global_scale", "default_global_scale"),
                ("export_location", "default_export_location"),
                ("use_orca_format", "default_multi_material_export"),
                ("subdivision_depth", "default_subdivision_depth"),
                ("thumbnail_mode", "default_thumbnail_mode"),
                ("thumbnail_resolution", "default_thumbnail_resolution"),
                ("use_selection", "default_use_selection"),
                ("include_disabled", "default_include_disabled"),
                ("use_components", "default_use_components"),
                ("flatten_hierarchy", "default_flatten_hierarchy"),
                ("layered_textures", "default_layered_textures"),
                ("mmu_slicer_format", "default_mmu_slicer_format"),
                ("export_mode", "default_export_mode"),
                ("batch_keep_hierarchy", "default_batch_keep_hierarchy"),
                ("part_names", "default_part_names"),
                ("export_as", "default_export_as"),
                ("center_part", "default_center_part"),
                ("printer_type", "default_printer_type"),
                ("print_parts", "default_print_parts"),
            ):
                if not self.properties.is_property_set(name):
                    setattr(self, name, getattr(prefs.preferences, default))
        global _proposed_export_as
        if not self.properties.is_property_set("export_as"):
            self.export_as = default_export_as(self.export_as, len(self._parts(context)))
        _proposed_export_as = self.export_as
        if not self.filepath:
            # Name the file after the part when exporting a single part
            # (Blender's default is the .blend file's name).
            parts = self._parts(context)
            if len(parts) == 1:
                import os
                folder = os.path.dirname(context.blend_data.filepath)
                self.filepath = os.path.join(folder, _safe_filename(parts[0].name) + self.filename_ext)
        self.report({"INFO"}, "Exporting, please wait...")
        return super().invoke(context, event)

    def draw(self, context):
        """Custom draw method for the export dialog."""
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False

        # Preset selector row
        preset_row = layout.row(align=True)
        preset_row.menu(EXPORT_MT_threemf_presets.__name__, text=EXPORT_MT_threemf_presets.bl_label)
        preset_row.operator(EXPORT_OT_threemf_preset.bl_idname, text="", icon="ADD")
        preset_row.operator(EXPORT_OT_threemf_preset.bl_idname, text="", icon="REMOVE").remove_active = True

        col = layout.column(align=True)
        col.prop(self, "export_as")
        if self.export_as == "PRINT_FILE":
            col.prop(self, "printer_type")
            col.prop(self, "print_parts")
        elif self.export_as == "PART_FILE":
            col.prop(self, "center_part")
        settings = self._export_as_settings()
        if settings:
            tip = layout.column(align=True)
            tip.scale_y = 0.7
            for i, line in enumerate(self._export_as_summary()):
                tip.label(text=line, icon="INFO" if i == 0 else "BLANK1")
            col = layout.column(align=True)
            col.prop(self, "use_selection")
            # A selection already says exactly what to export.
            sub = col.column(align=True)
            sub.enabled = not self.use_selection
            sub.prop(self, "export_hidden")
            sub.prop(self, "include_disabled")
            col.prop(self, "use_mesh_modifiers")
            if settings.get("use_orca_format") == "STANDARD":
                col.label(text="Layered Textures:")  # Label above: label and choice don't fit side by side.
                col.prop(self, "layered_textures", text="")
            col.prop(self, "global_scale")
            self._draw_size(layout, context)
            self._draw_archive(layout)
            return

        # --- Multi-Color Printing ---
        header, body = layout.panel("EXPORT_3MF_multi_color", default_closed=False)
        header.label(text="Multi-Color Printing", icon="COLORSET_01_VEC")
        if body:
            body.use_property_split = False
            body.prop(self, "use_orca_format")
            if self.use_orca_format == "PAINT":
                body.prop(self, "mmu_slicer_format", text="Slicer")
                body.prop(self, "slicer_profile", text="Profile")
                body.prop(self, "subdivision_depth")
            elif self.use_orca_format == "AUTO":
                # Detect what's in the scene and show appropriate controls
                has_paint = _scene_has_paint_textures()
                if has_paint:
                    tip = body.column(align=True)
                    tip.scale_y = 0.7
                    tip.label(text="MMU paint data detected.", icon="INFO")
                    body.prop(self, "mmu_slicer_format", text="Slicer")
                    body.prop(self, "slicer_profile", text="Profile")
                    body.prop(self, "subdivision_depth")
                else:
                    tip = body.column(align=True)
                    tip.scale_y = 0.7
                    tip.label(text="Assign materials to faces in Edit Mode.", icon="INFO")
                    tip.label(text="Each color becomes a filament slot in the slicer.")
            elif self.use_orca_format == "STANDARD":
                tip = body.column(align=True)
                tip.scale_y = 0.7
                tip.label(text="Spec-compliant export with proper components.", icon="INFO")
                tip.label(text="Materials exported as basematerials/textures.")
            if self.use_orca_format != "PAINT":
                body.label(text="Layered Textures:")  # Label above: label and choice don't fit side by side.
                body.prop(self, "layered_textures", text="")

        # --- Geometry ---
        header, body = layout.panel("EXPORT_3MF_geometry", default_closed=False)
        header.label(text="Geometry", icon="MESH_DATA")
        if body:
            col = body.column(align=True)
            col.prop(self, "export_mode", text="")
            if self.export_mode == "BATCH":
                col.prop(self, "batch_keep_hierarchy")
            elif self.export_mode == "ONE_PART" and self.use_orca_format == "PAINT":
                col.label(text="One Part needs the Standard 3MF format.", icon="ERROR")
            col.prop(self, "part_names")
            col.prop(self, "use_selection")
            # A selection already says exactly what to export.
            sub = col.column(align=True)
            sub.enabled = not self.use_selection
            sub.prop(self, "export_hidden")
            sub.prop(self, "include_disabled")
            col.prop(self, "use_mesh_modifiers")
            col.prop(self, "use_components")
            col.prop(self, "flatten_hierarchy")
            col.separator()
            col.prop(self, "export_location")
            col.prop(self, "global_scale")
            col.prop(self, "coordinate_precision")
            self._draw_size(col, context)

        self._draw_archive(layout)

    def _draw_archive(self, layout):
        header, body = layout.panel("EXPORT_3MF_archive", default_closed=True)
        header.label(text="Archive", icon="PACKAGE")
        if body:
            body.prop(self, "compression_level")
            body.prop(self, "strip_identifying_data")
            body.separator()
            # Stripping leaves out the thumbnail regardless of these settings.
            thumb = body.column()
            thumb.active = not self.strip_identifying_data
            thumb.label(text="Thumbnail", icon="IMAGE_DATA")
            thumb.use_property_split = False
            thumb.row().prop(self, "thumbnail_mode", expand=True)
            if self.thumbnail_mode == "AUTO":
                thumb.use_property_split = True
                thumb.prop(self, "thumbnail_resolution")
            elif self.thumbnail_mode == "CUSTOM":
                thumb.prop(self, "thumbnail_image", text="")
                if self.thumbnail_image == "__CUSTOM_PATH__":
                    thumb.prop(self, "thumbnail_image_path", text="")

    def safe_report(self, level: Set[str], message: str) -> None:
        """
        Safely report a message, using Blender's report system if available, otherwise just logging.
        This allows the class to work both as a Blender operator and in unit tests.
        :param level: The report level (e.g., {'ERROR'}, {'WARNING'}, {'INFO'})
        :param message: The message to report
        """
        if hasattr(self, "report") and callable(getattr(self, "report", None)):
            self.report(level, message)

    def _build_context(self) -> ExportContext:
        """Create an ExportContext from the current operator properties."""
        options = ExportOptions(
            use_selection=self.use_selection,
            export_hidden=self._include_hidden(),
            include_disabled=self._include_disabled(),
            global_scale=self.global_scale,
            export_location=self.export_location,
            use_mesh_modifiers=self.use_mesh_modifiers,
            coordinate_precision=self.coordinate_precision,
            compression_level=self.compression_level,
            use_orca_format=self.use_orca_format,
            use_components=self.use_components,
            layered_textures=self.layered_textures,
            flatten_hierarchy=self.flatten_hierarchy,
            mmu_slicer_format=self.mmu_slicer_format,
            subdivision_depth=self.subdivision_depth,
            slicer_profile=self.slicer_profile,
            thumbnail_mode=self.thumbnail_mode,
            thumbnail_resolution=self.thumbnail_resolution,
            thumbnail_image=(
                self.thumbnail_image_path
                if self.thumbnail_image == "__CUSTOM_PATH__"
                else self.thumbnail_image
            ),
            strip_identifying_data=self.strip_identifying_data,
            part_names=self.part_names,
            one_part=self.export_mode == "ONE_PART",
        )
        return ExportContext(
            options=options,
            operator=self,
            filepath=self.filepath,
            extension_manager=ExtensionManager(),
        )

    def _candidate_objects(self, context: bpy.types.Context) -> list:
        """The objects this export starts from: the selection or the whole scene."""
        return list(context.selected_objects) if self.use_selection else list(context.scene.objects)

    def _include_hidden(self) -> bool:
        return self.export_hidden or self.use_selection

    def _include_disabled(self) -> bool:
        return self.include_disabled or self.use_selection

    def _parts(self, context: bpy.types.Context) -> list:
        """Objects that become parts of their own and contain at least one exportable mesh."""
        hidden, disabled = self._include_hidden(), self._include_disabled()
        exported = {
            obj for obj in self._candidate_objects(context)
            if obj.type in {"MESH", "EMPTY"}
            and (hidden or obj.visible_get())
            and (disabled or not obj.hide_render)
        }
        return [
            obj for obj in self._candidate_objects(context)
            if obj in exported
            and is_export_root(obj, exported)
            and collect_mesh_objects([obj], export_hidden=hidden, include_disabled=disabled)
        ]

    def _export_size(self, context: bpy.types.Context):
        """Width, depth and height in millimetres of what will be exported, or None."""
        meshes = collect_mesh_objects(
            self._candidate_objects(context),
            export_hidden=self._include_hidden(),
            include_disabled=self._include_disabled(),
        )
        return _size_mm(meshes, export_unit_scale(context, self.global_scale))

    def _draw_size(self, layout, context) -> None:
        """A line with the exported size, so a wrong unit or scale shows before exporting."""
        size = self._export_size(context)
        if size is not None:
            draw_size(layout, "Size in file", size, "check Scale and Unit Scale")

    def _batch_groups(self, context: bpy.types.Context) -> list:
        """``(object, filepath)`` for each file of a batch export."""
        import os
        if self.batch_keep_hierarchy:
            objects = self._parts(context)
        else:
            objects = collect_mesh_objects(
                self._candidate_objects(context),
                export_hidden=self._include_hidden(),
                include_disabled=self._include_disabled(),
            )
        # Like Blender's STL batch export: the typed file name, then the object name.
        prefix = os.path.splitext(self.filepath)[0]
        return [(obj, prefix + _safe_filename(obj.name) + self.filename_ext)
                for obj in objects]

    def _remember_export_as(self) -> None:
        """Keep Export As for the session when the user changed what the dialog proposed."""
        global _chosen_export_as, _proposed_export_as
        if _proposed_export_as is not None and self.export_as != _proposed_export_as:
            _chosen_export_as = self.export_as
        _proposed_export_as = None

    def _export_as_settings(self):
        """The options Export As sets, or None for Custom."""
        if self.export_as == "PART_FILE":
            return {**EXPORT_AS_SETTINGS["PART"], "export_location": "CENTER" if self.center_part else "KEEP"}
        if self.export_as == "PRINT_FILE":
            return {**EXPORT_AS_SETTINGS[self.printer_type],
                    "flatten_hierarchy": self.print_parts == "MESHES"}
        return None

    def _export_as_summary(self):
        """Two short lines saying what Export As will write."""
        if self.export_as == "PART_FILE":
            return ("One part, named after the file.",
                    "Colors and textures." + (" Centered." if self.center_part else " Kept in place."))
        if self.printer_type == "PBF":
            return ("Parts kept in place.", "Colors and textures.")
        return ("Parts centered on the bed.", "Colors become filaments.")

    def execute(self, context: bpy.types.Context) -> Set[str]:
        """
        The main routine that writes the 3MF archive.

        This function serves as a high-level overview of the steps involved to write a 3MF file.
        :param context: The Blender context.
        :return: A set of status flags to indicate whether the write succeeded or not.
        """
        self._remember_export_as()
        settings = self._export_as_settings()
        if settings:
            for name, value in settings.items():
                setattr(self, name, value)
        if self.export_mode == "BATCH":
            return self._execute_batch(context)
        return self._export_file(context, self.filepath, None)

    def _execute_batch(self, context: bpy.types.Context) -> Set[str]:
        """Export each part to its own file."""
        groups = self._batch_groups(context)
        if not groups:
            self.safe_report({"ERROR"}, "No mesh objects to export.")
            return {"CANCELLED"}
        # One progress card for the whole batch.
        mesh_objects = collect_mesh_objects(
            [obj for obj, _ in groups],
            export_hidden=self._include_hidden(),
            include_disabled=self._include_disabled(),
        )
        mode = get_progress_mode(
            "export",
            tri_count=sum(len(obj.data.polygons) for obj in mesh_objects if obj.data),
            has_paint=False,
            thumbnail_render=self.thumbnail_mode == "AUTO",
        )
        reporter = None
        if mode != "NONE":
            reporter = ProgressReporter(mode)
            reporter.start(context, "export", f"{len(groups)} files", phases=PHASES["export"], can_cancel=False)
        written = 0
        notes = 0
        try:
            for index, (blender_object, filepath) in enumerate(groups):
                result = self._export_file(
                    context, filepath, [blender_object],
                    single_object=not self.batch_keep_hierarchy,
                    progress=_BatchFileProgress(reporter, index, len(groups)),
                )
                if result == {"FINISHED"}:
                    written += 1
                    notes += bool(self._last_export_note)
            if reporter is not None and written:
                note = f"{notes} file(s) have parts that aren't watertight" if notes else ""
                reporter.show_done(
                    len(PHASES["export"]) - 1, f"Done. {note}" if note else "Done",
                    DONE_NOTE_SECONDS if note else DONE_SECONDS,
                )
        finally:
            if reporter is not None:
                reporter.finish()
        self.safe_report({"INFO"}, f"Exported {written} of {len(groups)} 3MF files")
        return {"FINISHED"} if written else {"CANCELLED"}

    def _export_file(self, context: bpy.types.Context, filepath: str, objects,
                     single_object: bool = False, progress=None) -> Set[str]:
        """Write one 3MF file.

        :param objects: The objects to export, or None for the selection or scene.
        :param single_object: Write only the given object, without its children.
        :param progress: Progress card to report to instead of starting one for this file.
        """
        ctx = self._build_context()
        ctx.filepath = filepath
        ctx.options.single_object = single_object

        # ── Browser progress window (pre-flight heuristics) ──────────────────
        import os as _os
        _filename = _os.path.basename(filepath) if filepath else "model.3mf"

        # Compute hints cheaply before the archive is opened
        if objects is not None:
            _candidate_objects = list(objects)
        else:
            _candidate_objects = (
                list(context.selected_objects)
                if self.use_selection
                else list(context.scene.objects)
            )
        _mesh_objs = [o for o in _candidate_objects if o.type == "MESH"]
        _tri_count = sum(len(o.data.polygons) for o in _mesh_objs if o.data)
        _has_paint = any(
            o.data and o.data.get("3mf_is_paint_texture") for o in _mesh_objs
        )
        _thumbnail_render = self.thumbnail_mode == "AUTO"

        _mode = get_progress_mode(
            "export",
            tri_count=_tri_count,
            has_paint=_has_paint,
            thumbnail_render=_thumbnail_render,
        )
        if progress is not None:
            ctx.progress = progress
        elif _mode != "NONE":
            _pw = ProgressReporter(_mode)
            _pw.start(
                context,
                "export",
                _filename,
                phases=PHASES["export"],
                can_cancel=False,
            )
            ctx.progress = _pw

        ctx._progress_begin(context, "Exporting 3MF...")

        archive = None
        finished = False
        try:
            archive = create_archive(
                filepath, ctx.safe_report, ctx.options.compression_level,
                preserve_imported=not ctx.options.strip_identifying_data,
                fixed_date=ctx.options.strip_identifying_data,
            )
            if archive is None:
                return {"CANCELLED"}

            ctx._progress_update(5, "Preparing export...")

            if objects is not None:
                blender_objects = objects
            elif ctx.options.use_selection:
                blender_objects = context.selected_objects
                # Validate that at least one mesh object is in the selection
                # (recursively, since meshes may be parented to empties).
                # Use the most permissive filters here so that disabled/hidden
                # objects in the selection are not incorrectly rejected before
                # the real filter pass below.
                mesh_objects = collect_mesh_objects(
                    blender_objects, export_hidden=True, include_disabled=True
                )
                if not mesh_objects:
                    ctx.safe_report(
                        {"ERROR"},
                        "No mesh objects selected. Select at least one mesh object to export.",
                    )
                    error("Export cancelled: No mesh objects in selection")
                    return {"CANCELLED"}
            else:
                blender_objects = context.scene.objects

            # Check for non-manifold geometry before export
            non_manifold_objects = []
            mesh_objects = collect_mesh_objects(
                blender_objects,
                export_hidden=ctx.options.export_hidden,
                include_disabled=ctx.options.include_disabled,
            )
            if mesh_objects:
                non_manifold_objects = check_non_manifold_geometry(
                    mesh_objects, ctx.options.use_mesh_modifiers
                )
                if non_manifold_objects:
                    warn(f"Non-manifold geometry detected in: {non_manifold_objects[0]}")

            global_scale = export_unit_scale(context, ctx.options.global_scale)
            size = _size_mm(mesh_objects, global_scale)
            if size and size_problem(size):
                ctx.safe_report(
                    {"WARNING"},
                    "Exported size is " + " x ".join(format_length(d) for d in size)
                    + ". Check Scale and the scene's Unit Scale",
                )

            # Check if any mesh has materials assigned.
            # Must check EVALUATED objects because Geometry Nodes "Set Material"
            # nodes only create material slots on the evaluated depsgraph copy.
            # Detect ANY material (not just multi-material) because Orca/BambuStudio
            # ignore core-spec <basematerials> and only read colorgroup/paint_color.
            has_materials = False
            if mesh_objects and ctx.options.use_mesh_modifiers:
                depsgraph = context.evaluated_depsgraph_get()
                for obj in mesh_objects:
                    eval_obj = obj.evaluated_get(depsgraph)
                    if len(eval_obj.material_slots) >= 1:
                        has_materials = True
                        break
            elif mesh_objects:
                has_materials = any(
                    len(obj.material_slots) >= 1 for obj in mesh_objects
                )

            # Advance browser card: Preparing → Geometry
            if ctx.progress is not None:
                ctx.progress.update(0.05, 1, f"{len(mesh_objects)} object(s)")

            # Dispatch to format-specific exporter
            # Only the standard format groups parts. Painted parts stay with the slicer formats.
            if (
                ctx.options.one_part and ctx.options.use_orca_format == "AUTO"
                and len(mesh_objects) > 1
                and not any(obj.data.get("3mf_is_paint_texture") for obj in mesh_objects)
            ):
                ctx.options.use_orca_format = "STANDARD"
            exporter = _select_exporter(ctx, context, mesh_objects, has_materials)
            if ctx.options.one_part and len(mesh_objects) > 1 and not isinstance(exporter, StandardExporter):
                ctx.safe_report({"WARNING"}, "One Part needs the Standard 3MF format; exported separate parts")

            clear_all_raw_geometry()
            with flattened_layers(mesh_objects, ctx.options.layered_textures == "FLATTEN", ctx.safe_report):
                result = exporter.execute(context, archive, blender_objects, global_scale)
            finished = result == {"FINISHED"}
            if finished:
                # A note, not a warning: the export worked. Said last, so it isn't replaced.
                note = ""
                if mesh_objects and non_manifold_objects:
                    note = f"{len(non_manifold_objects)} object(s) aren't watertight (non-manifold)"
                    ctx.safe_report({"INFO"}, f"Exported. {note}; some slicers may warn about this.")
                if progress is None and ctx.progress is not None:
                    ctx.progress.show_done(
                        len(PHASES["export"]) - 1, f"Done. {note}" if note else "Done",
                        DONE_NOTE_SECONDS if note else DONE_SECONDS,
                    )
                self._last_export_note = note
                _maybe_show_rating_nudge(context)
            return result
        finally:
            ctx._progress_end()
            if archive is not None and not finished:
                _discard_archive(archive, self.filepath)

    # =========================================================================
    # Backward-compatible wrapper methods for unit tests
    # These methods delegate to the refactored utility modules while maintaining
    # the original method signatures that unit tests expect.
    # =========================================================================

    def create_archive(self, filepath: str):
        """Create a 3MF archive. Backward-compatible wrapper."""
        return create_archive(filepath, self.safe_report, getattr(self, 'compression_level', 3))

    def unit_scale(self, context):
        """Calculate unit scale. Backward-compatible wrapper."""
        return export_unit_scale(context, self.global_scale)

    def format_transformation(self, transformation: mathutils.Matrix) -> str:
        """Format transformation matrix. Backward-compatible wrapper."""
        from ..common.xml import format_transformation as _format_transformation
        return _format_transformation(transformation)

    def write_materials(self, resources_element, blender_objects) -> Dict[str, int]:
        """
        Write materials to the 3MF document. Backward-compatible wrapper.

        Returns just the name_to_index dict for backward compatibility.
        Updates self.next_resource_id and self.material_resource_id internally.
        """
        from .materials import write_materials as _write_materials

        name_to_index, self.next_resource_id, self.material_resource_id, _ = _write_materials(
            resources_element,
            blender_objects,
            self.use_orca_format,
            getattr(self, "vertex_colors", {}),
            getattr(self, "next_resource_id", 1),
        )
        self.material_name_to_index = name_to_index
        return name_to_index

    def write_vertices(self, mesh_element, vertices) -> None:
        """Write vertices to mesh element. Backward-compatible wrapper."""
        from .geometry import write_vertices as _write_vertices

        _write_vertices(
            mesh_element, vertices, self.use_orca_format, self.coordinate_precision
        )

    def write_triangles(
        self,
        mesh_element,
        triangles,
        default_material,
        material_slots,
        mesh=None,
        blender_object=None,
    ) -> None:
        """Write triangles to mesh element. Backward-compatible wrapper."""
        from .geometry import write_triangles as _write_triangles

        _write_triangles(
            mesh_element,
            triangles,
            default_material,
            material_slots,
            getattr(self, "material_name_to_index", {}),
            self.use_orca_format,
            getattr(self, "mmu_slicer_format", "ORCA"),
            getattr(self, "vertex_colors", {}),
            mesh,
            blender_object,
            getattr(self, "texture_groups", None),
            (
                str(self.material_resource_id)
                if hasattr(self, "material_resource_id") and self.material_resource_id
                else None
            ),
            None,  # segmentation_strings - not used in this wrapper
        )

    def write_objects(self, root, resources_element, blender_objects, global_scale: float) -> None:
        """Write objects to 3MF document. Backward-compatible wrapper."""
        ctx = self._build_context()
        exporter = StandardExporter(ctx)
        exporter.write_objects(root, resources_element, blender_objects, global_scale)

    def write_object_resource(self, resources_element, blender_object, global_scale: float = 1.0):
        """Write a single object resource. Backward-compatible wrapper."""
        ctx = self._build_context()
        exporter = StandardExporter(ctx)
        return exporter.write_object_resource(resources_element, blender_object, global_scale)
