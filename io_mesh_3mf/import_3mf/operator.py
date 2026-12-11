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
Slim Import3MF operator — Blender UI shell that delegates all work to submodules.

Responsibilities:
- Define Blender operator properties (UI panel)
- Create :class:`ImportContext` and populate from operator properties
- Orchestrate the import pipeline via module calls
- Progress reporting and camera zoom
"""

import os.path
import xml.etree.ElementTree
from typing import Optional, Set

import bpy
import bpy.ops
import bpy.props
import bpy.types
import bpy_extras.io_utils

from ..common import debug, warn, error
from ..progress import ProgressReporter, PHASES, get_progress_mode
from ..common.constants import (
    RELS_MIMETYPE,
    MODEL_MIMETYPE,
    MODEL_NAMESPACES,
    SUPPORTED_EXTENSIONS,
    MATERIAL_NAMESPACE,
)
from ..common.extensions import get_extension_by_namespace
from ..common.metadata import Metadata, MetadataEntry, declare_metadata_namespace
from ..common.annotations import Annotations
from ..common.size import draw_size, format_length, size_problem
from ..common.units import blender_unit_to_metre_scale, export_unit_scale, scale_one_is_millimetres, threemf_to_metre
from .linking import link_identical_meshes, reuse_existing_meshes
from .preview import build_size, size_pending
from .context import ImportContext, ImportOptions
from . import archive as archive_mod
from . import geometry as geometry_mod
from .fast_parse import parse_model
from . import builder as builder_mod
from .scene import apply_grid_layout
from .slicer import (
    detect_vendor,
    read_all_slicer_colors,
)
from .materials import (
    read_materials as _read_materials_impl,
    read_textures as _read_textures_impl,
    read_texture_groups as _read_texture_groups_impl,
    extract_textures_from_archive as _extract_textures_impl,
    read_pbr_metallic_properties as _read_pbr_metallic_impl,
    read_pbr_specular_properties as _read_pbr_specular_impl,
    read_pbr_translucent_properties as _read_pbr_translucent_impl,
    read_pbr_texture_display_properties as _read_pbr_texture_display_impl,
    read_composite_materials as _read_composite_impl,
    read_multiproperties as _read_multiproperties_impl,
    store_passthrough_materials as _store_passthrough_impl,
)

__all__ = ["Import3MF"]

# Mapping from 3MF unit names to Blender length_unit identifiers.
_THREEMF_TO_BLENDER_UNIT = {
    "micron": "MICROMETERS",
    "millimeter": "MILLIMETERS",
    "centimeter": "CENTIMETERS",
    "inch": "INCHES",
    "foot": "FEET",
    "meter": "METERS",
}

# Blender length_unit → unit system.
_BLENDER_UNIT_SYSTEM = {
    "MICROMETERS": "METRIC", "MILLIMETERS": "METRIC", "CENTIMETERS": "METRIC",
    "DECIMETERS": "METRIC", "METERS": "METRIC", "DEKAMETERS": "METRIC",
    "HECTOMETERS": "METRIC", "KILOMETERS": "METRIC",
    "THOU": "IMPERIAL", "INCHES": "IMPERIAL", "FEET": "IMPERIAL",
    "YARDS": "IMPERIAL", "CHAINS": "IMPERIAL", "FURLONGS": "IMPERIAL", "MILES": "IMPERIAL",
}


class Import3MF(bpy.types.Operator, bpy_extras.io_utils.ImportHelper):
    """Operator that imports a 3MF file into Blender."""

    # Metadata.
    bl_idname = "import_mesh.threemf"
    bl_label = "Import 3MF"
    bl_description = "Load a 3MF scene"
    bl_options = {"UNDO"}
    filename_ext = ".3mf"

    # ----- Operator properties (user-facing) --------------------------------

    filter_glob: bpy.props.StringProperty(default="*.3mf", options={"HIDDEN"})
    files: bpy.props.CollectionProperty(name="File Path", type=bpy.types.OperatorFileListElement)
    directory: bpy.props.StringProperty(subtype="DIR_PATH")
    scene_unit: bpy.props.EnumProperty(
        name="Scene Unit",
        description="Set the Blender scene unit after import. Geometry is always scaled correctly "
                    "regardless of which unit is chosen",
        items=[
            ("KEEP", "Keep Current", "Leave the Blender scene unit unchanged"),
            ("FILE", "From File", "Set scene units to match the unit declared in the 3MF file"),
            ("MILLIMETERS", "Millimeters", "Set scene to millimeters"),
            ("CENTIMETERS", "Centimeters", "Set scene to centimeters"),
            ("METERS", "Meters", "Set scene to meters"),
            ("INCHES", "Inches", "Set scene to inches"),
            ("FEET", "Feet", "Set scene to feet"),
            ("MICROMETERS", "Micrometers", "Set scene to micrometers"),
            ("KILOMETERS", "Kilometers", "Set scene to kilometers"),
        ],
        default="KEEP",
    )
    global_scale: bpy.props.FloatProperty(
        name="Scale Multiplier",
        description="Additional scale factor applied on top of automatic unit conversion. "
                    "1.0 imports at the correct physical size for the chosen scene unit",
        default=1.0, soft_min=0.001, soft_max=1000.0, min=1e-6, max=1e6,
    )
    import_materials: bpy.props.EnumProperty(
        name="Material Mode",
        description="How to import material and color data",
        items=[
            ("MATERIALS", "Import Materials",
             "Import material colors and properties (standard 3MF)"),
            ("PAINT", "Import MMU Paint Data",
             "Render multi-material segmentation to UV texture for painting "
             "(experimental, may be slow for large models)"),
            ("NONE", "Geometry Only", "Skip all material and color data"),
        ],
        default="MATERIALS",
    )
    collection_mode: bpy.props.EnumProperty(
        name="Collection",
        description="Which collection the imported objects go into",
        items=[
            ("ACTIVE", "Active Collection", "Put imported objects in the active collection"),
            ("NEW", "New Collection",
             "Put everything imported into a new collection inside the active one, named after "
             "the file, or after the folder when several files are imported at once"),
            ("EXISTING", "Existing Collection", "Put imported objects in a collection chosen below"),
        ],
        default="ACTIVE",
    )
    collection_name: bpy.props.StringProperty(
        name="Collection Name",
        description="The existing collection to import into",
        default="",
    )
    reuse_materials: bpy.props.BoolProperty(
        name="Reuse Existing Materials",
        description="Match and reuse existing Blender materials by name and color. "
                    "Prevents material duplication when re-importing edited files",
        default=True,
    )
    reuse_images: bpy.props.BoolProperty(
        name="Reuse Existing Images",
        description="Reuse an image of the same name (or a numbered copy) when its file contents are identical, "
                    "instead of adding another copy",
        default=True,
    )
    object_names: bpy.props.EnumProperty(
        name="Object Names",
        description="What to name the imported objects",
        items=[
            ("PART", "Part Name", "Use the part names stored in the 3MF file"),
            ("FILE", "File Name",
             "Name each object after the 3MF file. With several parts in the file, "
             "the file name is put in front of each part name"),
        ],
        default="PART",
    )
    join_components: bpy.props.BoolProperty(
        name="Merge Components",
        description="Import a part made of several components as one object, "
                    "instead of a parent with a child object per component",
        default=False,
    )
    group_components: bpy.props.BoolProperty(
        name="Group Components",
        description="Put the objects of a part made of several components in a collection of their own, "
                    "named after the part. Not used with Merge Components",
        default=True,
    )
    link_identical_meshes: bpy.props.BoolProperty(
        name="Link Identical Meshes",
        description="Copies of the same part, stored as separate meshes in the file, share one mesh after "
                    "import (like linked duplicates), each copy staying where it is. Editing one copy's mesh "
                    "then changes them all",
        default=True,
    )
    reuse_existing_meshes: bpy.props.BoolProperty(
        name="Reuse Existing Meshes",
        description="An imported part whose mesh is identical to one already in the file (moved or turned is "
                    "fine) uses that mesh instead of a new copy. Meshes already in the file are never changed, "
                    "but editing one then changes both",
        default=False,
    )
    import_location: bpy.props.EnumProperty(
        name="Location",
        description="Where to place imported objects in the scene",
        items=[
            ("ORIGIN", "World Origin", "Place objects at world origin (0,0,0)"),
            ("CURSOR", "3D Cursor", "Place objects at 3D cursor position"),
            ("KEEP", "Keep Original", "Keep object positions from 3MF file"),
            ("GRID", "Grid Layout", "Arrange multiple files in a grid pattern"),
        ],
        default="KEEP",
    )
    grid_spacing: bpy.props.FloatProperty(
        name="Grid Spacing",
        description="Gap between objects when using Grid Layout (in scene units)",
        default=0.1, min=0.0, soft_max=10.0,
    )
    origin_to_geometry: bpy.props.EnumProperty(
        name="Origin Placement",
        description="How to set the object origin after import",
        items=[
            ("KEEP", "Keep Original", "Keep origin from 3MF file (typically corner)"),
            ("CENTER", "Center of Geometry", "Move origin to center of bounding box"),
            ("BOTTOM", "Bottom Center",
             "Move origin to bottom center (useful for placing on surfaces)"),
        ],
        default="KEEP",
    )
    shading: bpy.props.EnumProperty(
        name="Shading",
        description="Shading to apply to imported objects",
        items=[
            ("SMOOTH", "Smooth", "Smooth shading on all faces"),
            ("FLAT", "Flat", "Flat shading on all faces, showing every facet"),
            ("AUTO", "Smooth by Angle",
             "Add a Smooth by Angle modifier: smooth, except for edges sharper than the angle"),
        ],
        default="SMOOTH",
    )
    auto_smooth_angle: bpy.props.FloatProperty(
        name="Angle",
        description="Maximum angle between face normals that will be considered smooth",
        default=0.5236,
        min=0.0,
        max=3.14159,
        subtype="ANGLE",
    )

    # ----- Advanced MMU Paint settings (collapsed by default) ---------------

    show_advanced: bpy.props.BoolProperty(
        name="Advanced Settings",
        description="Show advanced MMU paint import settings",
        default=False,
    )
    paint_uv_method: bpy.props.EnumProperty(
        name="UV Method",
        description=(
            "UV unwrap method for MMU paint texture rendering.\n"
            "Smart UV Project groups adjacent faces into contiguous islands — "
            "best for seamless pixel coverage with the built-in rasterizer.\n"
            "Lightmap Pack gives every face its own rectangle — higher fidelity "
            "but may show gaps at triangle edges"
        ),
        items=[
            ("SMART", "Smart UV Project",
             "Groups coplanar faces into islands (best for most models)"),
            ("LIGHTMAP", "Lightmap Pack",
             "Every face gets unique UV space (higher fidelity, may show edge gaps)"),
        ],
        default="SMART",
    )
    paint_texture_size: bpy.props.EnumProperty(
        name="Texture Size",
        description="Resolution of the MMU paint texture",
        items=[
            ("0", "Auto", "Automatic based on triangle count (2K / 4K / 8K)"),
            ("1024", "1024", "1024\u00d71024 (fast, lower detail)"),
            ("2048", "2048", "2048\u00d72048 (good for simple models)"),
            ("4096", "4096", "4096\u00d74096 (recommended for most models)"),
            ("8192", "8192", "8192\u00d78192 (high detail, uses more memory)"),
            ("16384", "16384", "16384\u00d716384 (very high detail, slow)"),
        ],
        default="0",
    )
    shared_paint_texture: bpy.props.BoolProperty(
        name="Shared UV Texture",
        description=(
            "Pack all solid-color parts into one shared UV texture using "
            "multi-object UV projection. Saves memory and lets you paint "
            "across all parts at once. Disable to give each part its own texture"
        ),
        default=True,
    )

    # ----- UI ---------------------------------------------------------------

    def draw(self, context):
        """Draw the import options in the file browser."""
        layout = self.layout

        file_count = len(self.files) if self.files else 1
        if file_count > 1:
            info_box = layout.box()
            info_box.label(text=f"Importing {file_count} files", icon="FILE_FOLDER")

        unit_box = layout.box()
        unit_box.label(text="Unit Scale", icon="EMPTY_ARROWS")
        unit_box.prop(self, "scene_unit")
        unit_box.prop(self, "global_scale")
        if file_count == 1:
            self._draw_size(unit_box, context)

        layout.separator()
        placement_box = layout.box()
        placement_box.label(text="Placement", icon="OBJECT_ORIGIN")
        placement_box.prop(self, "import_location")
        if self.import_location == "GRID":
            placement_box.prop(self, "grid_spacing")
        placement_box.prop(self, "origin_to_geometry", text="Origin")  # The full name doesn't fit the dialog.

        layout.separator()
        box = layout.box()
        box.label(text="Components", icon="OUTLINER_COLLECTION")
        box.prop(self, "collection_mode")
        if self.collection_mode == "EXISTING":
            box.prop_search(self, "collection_name", bpy.data, "collections", text="")
        box.prop(self, "object_names")
        box.prop(self, "join_components")
        row = box.row()
        row.active = not self.join_components
        row.prop(self, "group_components")
        box.prop(self, "link_identical_meshes")
        box.prop(self, "reuse_existing_meshes")

        layout.separator()
        material_box = layout.box()
        material_box.label(text="Materials", icon="MATERIAL")
        material_box.prop(self, "import_materials")
        sub = material_box.column()
        sub.active = self.import_materials != "NONE"  # Nothing to reuse when importing geometry only.
        sub.prop(self, "reuse_materials")
        sub.prop(self, "reuse_images")

        layout.separator()
        smooth_box = layout.box()
        smooth_box.label(text="Normals", icon="MOD_SMOOTH")
        smooth_box.prop(self, "shading")
        if self.shading == "AUTO":
            smooth_box.prop(self, "auto_smooth_angle")

        # --- Advanced settings (collapsible, only relevant for MMU Paint) ---
        if self.import_materials == "PAINT":
            layout.separator()
            adv_box = layout.box()
            adv_header = adv_box.row()
            adv_header.prop(
                self, "show_advanced",
                icon="TRIA_DOWN" if self.show_advanced else "TRIA_RIGHT",
                emboss=False,
            )
            if self.show_advanced:
                adv_box.prop(self, "paint_uv_method")
                adv_box.prop(self, "paint_texture_size")
                adv_box.prop(self, "shared_paint_texture")

    def invoke(self, context, event):
        """Initialize properties from preferences when the import dialog opens."""
        prefs = context.preferences.addons.get(__package__.rsplit(".", 1)[0])
        if prefs and prefs.preferences:
            # A value passed in by the caller wins over the saved default.
            for name, default in (
                ("global_scale", "default_import_global_scale"),
                ("import_materials", "default_import_materials"),
                ("reuse_materials", "default_reuse_materials"),
                ("collection_mode", "default_collection_mode"),
                ("reuse_images", "default_reuse_images"),
                ("object_names", "default_object_names"),
                ("join_components", "default_join_components"),
                ("group_components", "default_group_components"),
                ("link_identical_meshes", "default_link_identical_meshes"),
                ("reuse_existing_meshes", "default_reuse_existing_meshes"),
                ("import_location", "default_import_location"),
                ("origin_to_geometry", "default_origin_to_geometry"),
                ("scene_unit", "default_scene_unit"),
                ("grid_spacing", "default_grid_spacing"),
                ("shading", "default_shading"),
                ("auto_smooth_angle", "default_auto_smooth_angle"),
                ("paint_uv_method", "default_paint_uv_method"),
                ("paint_texture_size", "default_paint_texture_size"),
                ("shared_paint_texture", "default_shared_paint_texture"),
            ):
                if hasattr(prefs.preferences, default) and not self.properties.is_property_set(name):
                    setattr(self, name, getattr(prefs.preferences, default))

        # If files are already provided (drag-drop), show popup instead of file browser
        if getattr(self, "directory", "") and getattr(self, "files", None):
            return self.invoke_popup(context)

        self.report({"INFO"}, "Importing, please wait...")
        return super().invoke(context, event)

    def safe_report(self, level: Set[str], message: str) -> None:
        """Safely report a message — works in both operator and unit-test contexts."""
        if hasattr(self, "report") and callable(getattr(self, "report", None)):
            self.report(level, message)

    # ----- Progress helpers -------------------------------------------------

    def _progress_begin(self, context: bpy.types.Context, message: str) -> None:
        self._progress_context = context
        self._progress_value = 0
        self._progress_file_share = (0.0, 1.0)  # Start and span of the current file's share
        self._progress_prefix = ""
        self._progress_window: Optional[ProgressReporter] = None
        wm = getattr(context, "window_manager", None)
        # No wm.progress_begin(): its number on the mouse cursor flickers, and
        # the status text and viewport bar already show progress.
        if wm and hasattr(wm, "status_text_set"):
            wm.status_text_set(message)
        # Start browser progress card if threshold is met.
        # Compute total file size across all paths being imported.
        import os as _os
        paths = [_os.path.join(self.directory, name.name) for name in self.files]
        if not paths:
            paths = [self.filepath]
        total_bytes = sum(
            _os.path.getsize(p) for p in paths if _os.path.isfile(p)
        )
        filename = _os.path.basename(paths[0]) if paths else "model.3mf"
        _mode = get_progress_mode("import", file_size_bytes=total_bytes)
        if _mode != "NONE":
            _pw = ProgressReporter(_mode)
            _pw.start(
                context,
                "import",
                filename,
                phases=PHASES["import"],
                can_cancel=False,
            )
            self._progress_window = _pw

    def _progress_update(self, value: int, message: Optional[str] = None) -> None:
        ctx_bl = getattr(self, "_progress_context", None)
        if not ctx_bl:
            return
        # With several files, each file's 0-100 maps onto its share of the bar.
        start, span = self._progress_file_share
        file_value = value
        value = int(start + span * value)
        current = getattr(self, "_progress_value", 0)
        new_value = max(current, value)
        self._progress_value = new_value
        wm = getattr(ctx_bl, "window_manager", None)
        if message:
            message = self._progress_prefix + message
        if message and wm and hasattr(wm, "status_text_set"):
            wm.status_text_set(message)
        # Forward to browser progress card.
        # Import phases (weights): Reading Archive=10, Parsing Objects=40,
        #   Materials=30, Building Scene=20
        pw = getattr(self, "_progress_window", None)
        if pw is not None:
            # Cumulative % thresholds: 10, 50, 80, 100
            _PHASE_BREAKS = [10, 50, 80, 100]
            phase_idx = 0
            for i, threshold in enumerate(_PHASE_BREAKS):
                if file_value < threshold:
                    phase_idx = i
                    break
            else:
                phase_idx = len(_PHASE_BREAKS) - 1
            pw.update(new_value / 100.0, phase_idx, message or "")

    def _progress_end(self) -> None:
        ctx_bl = getattr(self, "_progress_context", None)
        if not ctx_bl:
            return
        wm = getattr(ctx_bl, "window_manager", None)
        if wm and hasattr(wm, "status_text_set"):
            wm.status_text_set(None)
        self._progress_context = None
        pw = getattr(self, "_progress_window", None)
        if pw is not None:
            pw.finish()
            self._progress_window = None

    # ----- Main entry point -------------------------------------------------

    def _enter_target_collection(self, context: bpy.types.Context, paths: list) -> None:
        """Make the collection chosen in Collection the active one, creating it if it's new.

        :param paths: The files being imported, which name a new collection.
        """
        if self.collection_mode == "NEW":
            if len(paths) == 1:
                name = os.path.splitext(os.path.basename(paths[0]))[0]
            else:
                name = os.path.basename(os.path.dirname(os.path.abspath(paths[0]))) or "3MF Import"
            collection = bpy.data.collections.new(name)
            context.collection.children.link(collection)
        elif self.collection_mode == "EXISTING" and self.collection_name:
            collection = bpy.data.collections.get(self.collection_name)
            if collection is None:
                self.safe_report({"WARNING"}, f"No collection named {self.collection_name}; "
                                              "importing into the active collection")
                return
        else:
            return
        layer_collection = _find_layer_collection(context.view_layer.layer_collection, collection)
        if layer_collection is None:  # Not in this scene yet.
            context.scene.collection.children.link(collection)
            layer_collection = _find_layer_collection(context.view_layer.layer_collection, collection)
        context.view_layer.active_layer_collection = layer_collection

    def execute(self, context: bpy.types.Context) -> Set[str]:
        """Import one or more 3MF files."""
        self._progress_begin(context, "Importing 3MF...")
        try:
            return self._execute_inner(context)
        finally:
            self._progress_end()

    def _execute_inner(self, context: bpy.types.Context) -> Set[str]:
        """Core import logic — separated for clean progress begin/end."""
        existing_meshes = list(bpy.data.meshes) if self.reuse_existing_meshes else []
        # Build ImportContext from operator properties.
        options = ImportOptions(
            global_scale=self.global_scale,
            import_materials=self.import_materials,
            reuse_materials=self.reuse_materials,
            reuse_images=self.reuse_images,
            import_location=self.import_location,
            origin_to_geometry=self.origin_to_geometry,
            grid_spacing=self.grid_spacing,
            shading=self.shading,
            auto_smooth_angle=self.auto_smooth_angle,
            paint_uv_method=self.paint_uv_method,
            paint_texture_size=int(self.paint_texture_size),
            shared_paint_texture=self.shared_paint_texture,
            object_names=self.object_names,
            join_components=self.join_components,
            group_components=self.group_components,
        )
        ctx = ImportContext(options=options, operator=self)

        # Scene-level metadata (combine with existing scene metadata).
        scene_metadata = Metadata()
        scene_metadata.retrieve(bpy.context.scene)
        del scene_metadata["Title"]
        annotations = Annotations()
        annotations.retrieve()

        # Prepare input paths.
        paths = [os.path.join(self.directory, name.name) for name in self.files]
        if not paths:
            paths.append(self.filepath)

        # Switch to object mode, deselect everything.
        if bpy.ops.object.mode_set.poll():
            bpy.ops.object.mode_set(mode="OBJECT")
        if bpy.ops.object.select_all.poll():
            bpy.ops.object.select_all(action="DESELECT")

        original_layer_collection = context.view_layer.active_layer_collection
        self._enter_target_collection(context, paths)
        num_paths = len(paths)
        try:
            for file_idx, path in enumerate(paths):
                ctx.current_archive_path = path
                basename = os.path.basename(path)
                # Each file gets an equal share of the bar, so it moves forward
                # across many files rather than resetting 0→100 for each one.
                self._progress_file_share = (file_idx * 100 / num_paths, 1 / num_paths)
                self._progress_prefix = f"File {file_idx + 1}/{num_paths}: " if num_paths > 1 else ""
                self._progress_update(5, f"Reading {basename}...")
                self._import_single_archive(ctx, path, context, scene_metadata, annotations)
        finally:
            context.view_layer.active_layer_collection = original_layer_collection
        self._progress_file_share = (0.0, 1.0)
        self._progress_prefix = ""

        # Store scene-level data.
        # The scene was there before the import: add metadata, change nothing.
        scene_metadata.store(bpy.context.scene, keep_existing=True)
        for prefix, uri in ctx.metadata_namespaces.items():
            declare_metadata_namespace(prefix, uri, bpy.context.scene, replace=False)
        annotations.store()
        _store_passthrough_impl(ctx)

        # Grid layout (multi-file or multi-object).
        if ctx.options.import_location == "GRID":
            apply_grid_layout(ctx.imported_objects, ctx.options.grid_spacing)

        # Zoom camera to imported objects.
        self._zoom_to_imported()

        self._progress_update(100, "Finalizing import...")

        # Store FullSpectrum mixed filament definitions on the scene so they
        # survive and can be round-tripped on export.
        if ctx.mixed_filament_definitions_raw:
            context.scene["3mf_mixed_filament_definitions"] = ctx.mixed_filament_definitions_raw
            context.scene["3mf_has_mixed_filaments"] = True
            debug("Stored mixed filament definitions on scene")

            # Populate the UI collection for the Mix Colors panel.
            settings = context.scene.mmu_paint
            settings.has_mixed_filaments = True
            settings.mixed_filaments.clear()
            from ..common.colors import hex_to_rgb
            for mf in ctx.mixed_filament_entries:
                item = settings.mixed_filaments.add()
                item.component_a = mf.component_a
                item.component_b = mf.component_b
                item.mix_b_percent = mf.mix_b_percent
                item.distribution_mode = str(mf.distribution_mode)
                item.manual_pattern = mf.manual_pattern or ""
                # Set UI type from mode + pattern presence
                if mf.distribution_mode == 1:
                    item.ui_type = "pointillism"
                elif mf.distribution_mode == 0:
                    item.ui_type = "layer_cycle"
                elif mf.manual_pattern:
                    item.ui_type = "pattern"
                else:
                    item.ui_type = "gradient"
                item.stable_id = mf.stable_id
                item.enabled = mf.enabled
                item.deleted = mf.deleted
                if mf.display_color:
                    try:
                        r, g, b = hex_to_rgb(mf.display_color)
                        item.display_color = (r, g, b)
                    except Exception:
                        pass
            debug(f"Populated {len(settings.mixed_filaments)} mixed filament UI entries")

        # Force-sync the filament palette.  For deferred solid-paint textures
        # (e.g. PeggyPalette shared-texture mode) the mesh custom properties
        # are set AFTER the objects are added to the scene, so the depsgraph
        # handler may have already run with stale state.  We explicitly find
        # an imported paint object and trigger a fresh sync so that the
        # physical filament list (CMYK etc.) is populated immediately.
        _paint_obj = next(
            (o for o in context.selected_objects
             if o.type == "MESH" and o.data.get("3mf_is_paint_texture")),
            None,
        )
        if _paint_obj is not None:
            context.view_layer.objects.active = _paint_obj
            from ..paint.helpers import _sync_filaments_from_mesh
            settings = context.scene.mmu_paint
            settings.loaded_mesh_name = ""  # Invalidate cache so sync always runs
            _sync_filaments_from_mesh(context)
            debug(f"Force-synced filament palette: {len(settings.filaments)} slots")

        linked = shared = 0
        if self.link_identical_meshes:
            linked, shared = link_identical_meshes(ctx.imported_objects)
        reused = reuse_existing_meshes(ctx.imported_objects, existing_meshes) if existing_meshes else 0

        debug(f"Imported {ctx.num_loaded} objects from 3MF files.")
        self.safe_report({"INFO"}, f"Imported {ctx.num_loaded} objects from 3MF files")
        self._report_size(context, ctx)
        if linked:
            self._report_linked(linked, shared)
        if reused:
            self.safe_report({"INFO"}, f"{reused} imported parts use meshes already in the file")

        # Show paint popup if needed.
        self._show_paint_popup(ctx)
        self._hint_hidden_colors(context, ctx)

        if self._progress_window is not None:
            self._progress_window.show_done(len(PHASES["import"]) - 1, "Done")
        return {"FINISHED"}

    # ----- Per-archive pipeline ---------------------------------------------

    def _import_single_archive(
        self,
        ctx: ImportContext,
        path: str,
        context: bpy.types.Context,
        scene_metadata: Metadata,
        annotations: Annotations,
    ) -> None:
        """Import a single 3MF archive into the running context."""
        import time as _time
        _t0_archive = _time.perf_counter()

        files_by_content_type = archive_mod.read_archive(ctx, path)

        # File metadata.
        for rels_file in files_by_content_type.get(RELS_MIMETYPE, []):
            annotations.add_rels(rels_file)
        annotations.add_content_types(files_by_content_type)
        archive_mod.must_preserve(ctx, files_by_content_type, annotations)

        # Stash slicer config files for round-trip export.
        archive_mod.stash_slicer_configs(ctx, path)

        # Parse each model file.
        for model_file in files_by_content_type.get(MODEL_MIMETYPE, []):
            message = f"Reading {os.path.basename(path)}..."
            try:
                root = parse_model(
                    ctx, model_file, progress=lambda f: self._progress_update(5 + int(40 * f), message)
                )
            except xml.etree.ElementTree.ParseError as e:
                error(f"3MF document in {path} is malformed: {str(e)}")
                ctx.safe_report({"ERROR"}, f"3MF document in {path} is malformed: {str(e)}")
                continue

            self._process_model_root(ctx, root, path, context, scene_metadata)

        debug(f"[TIMING] Total archive import: {_time.perf_counter() - _t0_archive:.3f}s  ({os.path.basename(path)})")

    def _process_model_root(
        self,
        ctx: ImportContext,
        root: xml.etree.ElementTree.Element,
        path: str,
        context: bpy.types.Context,
        scene_metadata: Metadata,
    ) -> None:
        """Process a single <model> root element."""
        # --- Early-out for external resource files (Orca multi-file format) ---
        # External object files (e.g. 3D/Objects/*.model) have no <build>/<item>
        # entries.  Their geometry is already loaded via load_external_model when
        # the main model's wrapper objects reference them through p:path.  Re-
        # processing them here would redundantly re-parse all geometry for no
        # benefit — the main model's build_items already created every object.
        build_node = root.find("./3mf:build", MODEL_NAMESPACES)
        if build_node is None or next(
            build_node.iterfind("./3mf:item", MODEL_NAMESPACES), None
        ) is None:
            debug("No <build>/<item> in model — skipping (external resource file).")
            return

        # Vendor detection.
        if ctx.options.import_materials != "NONE":
            ctx.vendor_format = detect_vendor(root)
            if ctx.vendor_format:
                ctx.safe_report({"INFO"}, f"Detected {ctx.vendor_format.upper()} Slicer format")
                debug(f"Will import {ctx.vendor_format} specific color data")
        else:
            ctx.vendor_format = None
            debug("Material import disabled: importing geometry only")

        # Extension activation.
        self._activate_extensions(ctx, root, path)

        # Apply requested scene unit before computing scale (may update context.scene.unit_settings).
        self._apply_scene_unit(context, root)

        # Unit scale.
        scale_unit = self._unit_scale(context, root)

        # Reset per-model resource dictionaries.
        ctx.resource_objects = {}
        ctx.resource_materials = {}
        ctx.resource_textures = {}
        ctx.resource_texture_groups = {}
        # Resource IDs repeat across files, so these caches must not carry over
        # from the previous file when several are imported at once.
        ctx.resource_to_material = {}
        ctx.textured_to_basematerial_map = {}
        ctx.component_instance_cache = {}
        # Keyed by id() of this file's resource objects, which ends with the file.
        ctx.item_mesh_cache = {}
        ctx.orca_filament_colors = {}
        ctx.object_default_extruders = {}
        ctx.part_subtypes = {}
        ctx.part_groups = {}
        ctx.part_metadata = {}
        ctx.wrapper_metadata = {}
        ctx.part_names = {}
        ctx.part_extruders = {}
        ctx.pending_solid_paint_parts = []

        # Read filament colours (single archive open, priority order).
        import time as _time
        _t = _time.perf_counter()
        read_all_slicer_colors(ctx, path)
        debug(f"[TIMING]   slicer colors:    {_time.perf_counter() - _t:.3f}s")

        # Read modifier part subtypes from Orca/BambuStudio model_settings.
        # orca_fullspectrum is a superset of orca: same file layout, same
        # model_settings.config structure, so part_groups / part_extruders /
        # part_names all need to be populated for either format.
        if ctx.vendor_format in ("orca", "orca_fullspectrum"):
            _t = _time.perf_counter()
            from .slicer.colors import read_orca_part_subtypes
            read_orca_part_subtypes(ctx, path)
            debug(f"[TIMING]   part subtypes:    {_time.perf_counter() - _t:.3f}s")

        self._progress_update(45, "Reading materials and objects...")

        # Metadata.
        _t = _time.perf_counter()
        self._read_metadata(ctx, root, scene_metadata)
        debug(f"[TIMING]   metadata:         {_time.perf_counter() - _t:.3f}s")

        # Materials.
        _t = _time.perf_counter()
        self._read_all_materials(ctx, root)
        debug(f"[TIMING]   materials:        {_time.perf_counter() - _t:.3f}s")

        # Extract texture images.
        self._progress_update(48, "Reading textures...")
        _t = _time.perf_counter()
        _extract_textures_impl(ctx, path)
        debug(f"[TIMING]   textures:         {_time.perf_counter() - _t:.3f}s")

        # Objects.
        self._progress_update(50, "Reading objects...")
        _t = _time.perf_counter()
        geometry_mod.read_objects(ctx, root)
        debug(f"[TIMING]   read_objects:     {_time.perf_counter() - _t:.3f}s  "
              f"({len(ctx.resource_objects)} objects)")

        # Build items.
        self._progress_update(60, "Building objects...")
        _t = _time.perf_counter()
        builder_mod.build_items(
            ctx, root, scale_unit,
            progress_callback=lambda v, m: self._progress_update(v, m),
        )
        debug(f"[TIMING]   build_items:      {_time.perf_counter() - _t:.3f}s  "
              f"({ctx.num_loaded} objects loaded)")

        # Finalize deferred solid-paint parts.
        if ctx.pending_solid_paint_parts:
            self._progress_update(80, "Creating paint texture(s)...")
            _t = _time.perf_counter()
            if ctx.options.shared_paint_texture:
                from .scene import finalize_shared_solid_texture
                finalize_shared_solid_texture(ctx)
            else:
                from .scene import create_solid_paint_texture
                for mesh, extruder_1based in list(ctx.pending_solid_paint_parts):
                    create_solid_paint_texture(ctx, mesh, extruder_1based)
                ctx.pending_solid_paint_parts.clear()
            debug(f"[TIMING]   paint texture:    {_time.perf_counter() - _t:.3f}s")

    # ----- Extension handling -----------------------------------------------

    def _activate_extensions(
        self, ctx: ImportContext, root: xml.etree.ElementTree.Element, path: str,
    ) -> None:
        """Activate required and recommended extensions from the model root."""
        required_ext = root.attrib.get("requiredextensions", "")
        if required_ext:
            resolved = self._resolve_extension_prefixes(root, required_ext)
            for ns in resolved:
                if ns in SUPPORTED_EXTENSIONS:
                    ctx.extension_manager.activate(ns)
                    debug(f"Activated required extension: {ns}")

        # Validate required extensions.
        if not self._is_supported(required_ext, root):
            resolved = self._resolve_extension_prefixes(root, required_ext)
            truly_unsupported = resolved - SUPPORTED_EXTENSIONS
            if truly_unsupported:
                ext_names = []
                for ns in truly_unsupported:
                    ext = get_extension_by_namespace(ns)
                    if ext:
                        ext_names.append(f"{ext.name} ({ext.extension_type.value})")
                    else:
                        ext_names.append(ns)
                ext_list = ", ".join(ext_names) if ext_names else ", ".join(truly_unsupported)
                warn(f"3MF document in {path} requires unsupported extensions: {ext_list}")
                ctx.safe_report(
                    {"WARNING"},
                    f"3MF document requires unsupported extensions: {ext_list}",
                )

        # Recommended extensions (v1.3.0 spec).
        recommended = root.attrib.get("recommendedextensions", "")
        if recommended:
            resolved_rec = self._resolve_extension_prefixes(root, recommended)
            for ns in resolved_rec:
                if ns in SUPPORTED_EXTENSIONS:
                    ctx.extension_manager.activate(ns)
                    debug(f"Activated recommended extension: {ns}")
            if not self._is_supported(recommended, root):
                truly_unsupported = resolved_rec - SUPPORTED_EXTENSIONS
                if truly_unsupported:
                    rec_names = []
                    for ns in truly_unsupported:
                        ext = get_extension_by_namespace(ns)
                        if ext:
                            rec_names.append(f"{ext.name} ({ext.extension_type.value})")
                        else:
                            rec_names.append(ns)
                    rec_list = ", ".join(rec_names) if rec_names else ", ".join(truly_unsupported)
                    debug(f"3MF document recommends extensions not fully supported: {rec_list}")
                    ctx.safe_report(
                        {"INFO"},
                        f"Document recommends extensions not fully supported: {rec_list}",
                    )

    @staticmethod
    def _resolve_extension_prefixes(
        root: xml.etree.ElementTree.Element, prefixes: str,
    ) -> Set[str]:
        """Resolve space-separated extension prefixes to full namespace URIs."""
        if not prefixes:
            return set()

        prefix_to_ns = {}
        for attr_name, attr_value in root.attrib.items():
            if attr_name.startswith("{"):
                continue
            if attr_name.startswith("xmlns:"):
                prefix_to_ns[attr_name[6:]] = attr_value

        # Known fallback mappings.
        from ..common.constants import PRODUCTION_NAMESPACE
        known = {
            "p": PRODUCTION_NAMESPACE,
            "m": "http://schemas.microsoft.com/3dmanufacturing/material/2015/02",
            "slic3rpe": "http://schemas.slic3r.org/3mf/2017/06",
        }
        prefix_to_ns.update({k: v for k, v in known.items() if k not in prefix_to_ns})

        resolved: Set[str] = set()
        for prefix in prefixes.split():
            prefix = prefix.strip()
            if not prefix:
                continue
            if prefix in prefix_to_ns:
                resolved.add(prefix_to_ns[prefix])
            else:
                resolved.add(prefix)
                debug(f"Unknown extension prefix: {prefix}")
        return resolved

    @staticmethod
    def _is_supported(
        required_extensions: str,
        root: Optional[xml.etree.ElementTree.Element] = None,
    ) -> bool:
        """Return whether all required extensions are supported."""
        if root is not None:
            extensions = Import3MF._resolve_extension_prefixes(root, required_extensions)
        else:
            extensions = set(filter(lambda x: x != "", required_extensions.split(" ")))
        return extensions <= SUPPORTED_EXTENSIONS

    # ----- Unit scale -------------------------------------------------------

    def _report_linked(self, linked: int, shared: int) -> None:
        """Report how many copies of identical parts now share a mesh."""
        # Each shared mesh is used by its first object and by the copies linked to it.
        objects = linked + shared
        meshes = "1 mesh" if shared == 1 else f"{shared} meshes"
        self.safe_report({"INFO"}, f"Linked {objects} copies of identical parts to {meshes}")

    def _report_size(self, context: bpy.types.Context, ctx: ImportContext) -> None:
        """Warn when what was imported is too small or too large to be a printable part."""
        import mathutils
        corners = [
            obj.matrix_world @ mathutils.Vector(corner)
            for obj in ctx.imported_objects if obj.type == "MESH" for corner in obj.bound_box
        ]
        if not corners:
            return
        to_mm = export_unit_scale(context)
        size = [(max(c[i] for c in corners) - min(c[i] for c in corners)) * to_mm for i in range(3)]
        problem = size_problem(size)
        if problem:
            self.safe_report(
                {"WARNING"},
                f"{problem} after import ({' x '.join(format_length(d) for d in size)}): "
                "check the file's unit, Scale and the scene's Unit Scale",
            )

    def _draw_size(self, layout, context: bpy.types.Context) -> None:
        """The size of the selected file's build, and the scale its objects will get in this scene."""
        if not self.filepath.lower().endswith(".3mf"):
            return
        found = build_size(self.filepath)
        if found is None:
            if size_pending(self.filepath):
                layout.label(text="Size in file: reading...", icon="TIME")
                _redraw_when_read(self.filepath)
            return
        size, unit = found
        draw_size(layout, "Size in file", size, "the file's unit is wrong")
        if self.scene_unit == "KEEP":
            unit_m = blender_unit_to_metre_scale(context)
        else:  # The scene unit is set with Unit Scale 1.
            unit_m = 0.001 if scale_one_is_millimetres(context) else 1.0
        scale = threemf_to_metre[unit] / unit_m * self.global_scale
        row = layout.row()
        if abs(scale - 1) < 1e-6:
            row.label(text=f"1 unit = {format_length(unit_m * 1000)}: imported at scale 1", icon="BLANK1")
        else:
            row.alert = True
            row.label(text=f"1 unit = {format_length(unit_m * 1000)}: objects get scale {scale:.4g}", icon="BLANK1")

    def _apply_scene_unit(
        self, context: bpy.types.Context, root: xml.etree.ElementTree.Element
    ) -> None:
        """Set context.scene.unit_settings to match the requested scene_unit option."""
        if self.scene_unit == "KEEP":
            return
        from ..common.constants import MODEL_DEFAULT_UNIT
        if self.scene_unit == "FILE":
            threemf_unit = root.attrib.get("unit", MODEL_DEFAULT_UNIT)
            target = _THREEMF_TO_BLENDER_UNIT.get(threemf_unit, "MILLIMETERS")
        else:
            target = self.scene_unit
        system = _BLENDER_UNIT_SYSTEM.get(target, "METRIC")
        context.scene.unit_settings.system = system
        context.scene.unit_settings.length_unit = target
        context.scene.unit_settings.scale_length = 1.0
        debug(f"Scene units set to {target} ({system})")

    def _unit_scale(self, context: bpy.types.Context, root: xml.etree.ElementTree.Element) -> float:
        """Calculate the scale factor for the 3MF document's units (including global_scale)."""
        from ..common.constants import MODEL_DEFAULT_UNIT

        scale = self.global_scale

        blender_unit_to_metre = blender_unit_to_metre_scale(context)

        threemf_unit = root.attrib.get("unit", MODEL_DEFAULT_UNIT)
        threemf_unit_to_metre = threemf_to_metre[threemf_unit]
        scale *= threemf_unit_to_metre / blender_unit_to_metre
        return scale

    # ----- Metadata ---------------------------------------------------------

    def _read_metadata(
        self,
        ctx: ImportContext,
        root: xml.etree.ElementTree.Element,
        scene_metadata: Metadata,
    ) -> None:
        """Read metadata tags from the model root."""
        for metadata_node in root.iterfind("./3mf:metadata", MODEL_NAMESPACES):
            if "name" not in metadata_node.attrib:
                warn("Metadata entry without name is discarded.")
                ctx.safe_report({"WARNING"}, "Metadata entry without name is discarded")
                continue
            name = metadata_node.attrib["name"]
            preserve_str = metadata_node.attrib.get("preserve", "0")
            preserve = preserve_str != "0" and preserve_str.lower() != "false"
            datatype = metadata_node.attrib.get("type", "")
            value = metadata_node.text
            scene_metadata[name] = MetadataEntry(
                name=name, preserve=preserve, datatype=datatype, value=value,
            )

    # ----- Materials pipeline -----------------------------------------------

    def _read_all_materials(
        self, ctx: ImportContext, root: xml.etree.ElementTree.Element,
    ) -> None:
        """Read all material resources from the 3MF document.

        Delegates to the materials sub-package functions, passing *ctx* as the
        ``op`` parameter (duck-typed — :class:`ImportContext` exposes the same
        attributes that the material functions access).
        """
        if ctx.options.import_materials == "NONE":
            debug("Material import disabled, skipping all material data")
            return

        material_ns = {"m": MATERIAL_NAMESPACE}

        # PBR display properties first (basematerials reference them).
        pbr_metallic = _read_pbr_metallic_impl(ctx, root, material_ns)
        pbr_specular = _read_pbr_specular_impl(ctx, root, material_ns)
        pbr_translucent = _read_pbr_translucent_impl(ctx, root, material_ns)
        _read_pbr_texture_display_impl(ctx, root, material_ns)

        display_properties = {}
        display_properties.update(pbr_metallic)
        display_properties.update(pbr_specular)
        display_properties.update(pbr_translucent)
        if display_properties:
            debug(f"Parsed {len(display_properties)} PBR display property groups")

        # Base materials and colour groups.
        _read_materials_impl(ctx, root, material_ns, display_properties)

        # Textures.
        _read_textures_impl(ctx, root, material_ns)
        _read_texture_groups_impl(ctx, root, material_ns, display_properties)

        # Passthrough types (round-trip).
        _read_composite_impl(ctx, root, material_ns)
        _read_multiproperties_impl(ctx, root, material_ns)

    # ----- Post-import helpers ----------------------------------------------

    def _zoom_to_imported(self) -> None:
        """Zoom the 3D viewport to fit imported objects."""
        if bpy.app.background or not bpy.context.screen:
            return
        for area in bpy.context.screen.areas:
            if area.type == "VIEW_3D":
                for region in area.regions:
                    if region.type == "WINDOW":
                        try:
                            override = bpy.context.copy()
                            override["area"] = area
                            override["region"] = region
                            override["edit_object"] = bpy.context.edit_object
                            with bpy.context.temp_override(**override):
                                bpy.ops.view3d.view_selected()
                        except AttributeError:
                            override = {
                                "area": area,
                                "region": region,
                                "edit_object": bpy.context.edit_object,
                            }
                            bpy.ops.view3d.view_selected(override)

    def _hint_hidden_colors(self, context: bpy.types.Context, ctx: ImportContext) -> None:
        """Say so when the parts carry textures or colors that the viewport isn't showing.

        Only a report and an offer: the viewport changes only if the user clicks Show Textures.
        """
        kind = imported_colors(ctx.imported_objects)
        if kind is None or not viewports_hiding(context, kind):
            return
        what = "textures" if kind == "TEXTURE" else "colors"
        self.safe_report({"INFO"}, f"The imported parts have {what}, which the viewport's Solid shading hides")
        if bpy.app.background or getattr(context, "window_manager", None) is None:
            return

        def draw(menu, _context):
            menu.layout.label(text=f"The viewport's Solid shading hides these parts' {what}.")
            menu.layout.operator(THREEMF_OT_show_textures.bl_idname, icon="TEXTURE")
        context.window_manager.popup_menu(draw, title="3MF Import", icon="INFO")

    @staticmethod
    def _show_paint_popup(ctx: ImportContext) -> None:
        """Show the MMU paint popup if any objects had paint data."""
        if not ctx._paint_object_names:
            return
        paint_obj_name = ctx._paint_object_names[0]
        for obj in ctx.imported_objects:
            if obj.data and obj.data.name == paint_obj_name:
                paint_obj_name = obj.name
                break
        try:
            bpy.ops.mmu.import_paint_popup("INVOKE_DEFAULT", object_name=paint_obj_name)
        except Exception as e:
            debug(f"Could not show paint popup: {e}")


def _find_layer_collection(layer_collection, collection):
    """Find the layer collection that shows *collection* in a view layer, or ``None``."""
    if layer_collection.collection == collection:
        return layer_collection
    for child in layer_collection.children:
        found = _find_layer_collection(child, collection)
        if found is not None:
            return found
    return None


_waiting_for_size = set()


def _redraw_when_read(path: str) -> None:
    """Redraw the windows once a size being read in the background is known."""
    if path in _waiting_for_size:
        return
    _waiting_for_size.add(path)

    def check():
        if size_pending(path):
            return 0.25
        _waiting_for_size.discard(path)
        for window in bpy.context.window_manager.windows:
            for area in window.screen.areas:
                area.tag_redraw()
        return None
    bpy.app.timers.register(check, first_interval=0.25)


def imported_colors(objects) -> Optional[str]:
    """"TEXTURE" if any of *objects* has an image texture, "COLOR" if they have colors, else None."""
    colors = set()
    for obj in objects:
        if obj.type != "MESH":
            continue
        if obj.data.color_attributes:
            return "TEXTURE"  # Solid shading shows color attributes only in its Attribute or Texture modes.
        for material in obj.data.materials:
            if material is None:
                continue
            if material.use_nodes and material.node_tree and any(
                    node.type == "TEX_IMAGE" and node.image for node in material.node_tree.nodes):
                return "TEXTURE"
            colors.add(tuple(round(c, 3) for c in material.diffuse_color))
    return "COLOR" if len(colors) > 1 else None


def viewports_hiding(context: bpy.types.Context, kind: str) -> bool:
    """Whether a 3D viewport in Solid shading hides the *kind* of color the parts have."""
    showing = {"TEXTURE"} if kind == "TEXTURE" else {"TEXTURE", "MATERIAL"}
    screen = getattr(context, "screen", None)
    for area in screen.areas if screen else []:
        if area.type != "VIEW_3D":
            continue
        shading = area.spaces.active.shading
        if shading.type == "SOLID" and shading.color_type not in showing:
            return True
    return False


class THREEMF_OT_show_textures(bpy.types.Operator):
    """Show textures and colors in the Solid shading of the 3D viewports"""
    bl_idname = "import_mesh.threemf_show_textures"
    bl_label = "Show Textures"
    bl_options = {"REGISTER"}  # A display setting, not part of the file's undo history.

    def execute(self, context):
        for area in context.screen.areas if context.screen else []:
            if area.type == "VIEW_3D" and area.spaces.active.shading.type == "SOLID":
                area.spaces.active.shading.color_type = "TEXTURE"
                area.tag_redraw()
        return {"FINISHED"}
