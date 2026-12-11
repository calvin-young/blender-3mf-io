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

# Reload functionality - must check before importing bpy
_needs_reload = "bpy" in locals()

import bpy.types  # To (un)register the add-on as an import/export function.
import bpy.props  # For addon preferences properties.
import bpy.utils  # To (un)register the add-on.

from . import (
    common,
    import_3mf,
    export_3mf,
    paint,
    panels,
    slicer_profiles,
)

if _needs_reload:
    import importlib

    common = importlib.reload(common)
    import_3mf = importlib.reload(import_3mf)
    export_3mf = importlib.reload(export_3mf)
    paint = importlib.reload(paint)
    panels = importlib.reload(panels)
    slicer_profiles = importlib.reload(slicer_profiles)
    pass  # Reloaded

from .import_3mf import Import3MF, THREEMF_OT_show_textures
from .export_3mf import Export3MF, EXPORT_MT_threemf_presets, EXPORT_OT_threemf_preset
from .paint import (
    register as register_paint,
    unregister as unregister_paint,
)
from .panels import (
    register as register_panels,
    unregister as unregister_panels,
)
from .slicer_profiles import (
    THREEMF_OT_load_slicer_profile,
    THREEMF_OT_delete_slicer_profile,
    THREEMF_OT_rename_slicer_profile,
)

# IDE and Documentation support.
__all__ = [
    "Export3MF",
    "EXPORT_MT_threemf_presets",
    "EXPORT_OT_threemf_preset",
    "Import3MF",
    "ThreeMF_FH_import",
    "ThreeMFPreferences",
    "THREEMF_OT_load_slicer_profile",
    "THREEMF_OT_delete_slicer_profile",
    "THREEMF_OT_rename_slicer_profile",
    "THREEMF_OT_rating_nudge",
    "register",
    "unregister",
]

"""
Import and export 3MF files in Blender.
"""


class ThreeMF_FH_import(bpy.types.FileHandler):
    """
    FileHandler for drag-and-drop import of 3MF files.

    Enables users to drag .3mf files directly into Blender's 3D viewport
    to import them. Supports multiple files at once.

    Requires Blender 4.2+ (FileHandler API).
    """

    bl_idname = "IMPORT_FH_threemf"
    bl_label = "3MF File Handler"
    bl_import_operator = "import_mesh.threemf"
    bl_file_extensions = ".3mf"

    @classmethod
    def poll_drop(cls, context):
        """
        Allow drops in the 3D viewport and outliner.

        :param context: The current Blender context
        :return: True if the drop should be handled
        """
        return context.area and context.area.type in {"VIEW_3D", "OUTLINER"}


class ThreeMFPreferences(bpy.types.AddonPreferences):
    """
    Preferences for the 3MF addon.
    """

    bl_idname = __package__

    # ---- Preferences tab selector ----
    pref_tab: bpy.props.EnumProperty(
        name="Category",
        items=[
            ("EXPORT", "Export", "Default export settings"),
            ("IMPORT", "Import", "Default import settings"),
            ("ADVANCED", "Advanced", "Advanced settings and slicer profiles"),
        ],
        default="EXPORT",
    )

    show_slicer_profiles: bpy.props.BoolProperty(
        name="Slicer Profiles",
        default=True,
    )

    show_mixed_filaments: bpy.props.BoolProperty(
        name="Show Mixed Filaments",
        description=(
            "Show the Mix Colors sub-panel in the MMU Paint suite. "
            "Enables creating virtual mixed-color filaments (OrcaSlicer-FullSpectrum). "
            "Auto-enabled when importing a file with mixed filament definitions"
        ),
        default=False,
    )

    # ---- Precision settings ----
    default_coordinate_precision: bpy.props.IntProperty(
        name="Coordinate Precision",
        description=(
            "Number of decimal digits for vertex coordinates. "
            "9 = lossless 32-bit float precision (recommended for 3D printing). "
            "Lower values reduce file size but may cause manifold issues"
        ),
        default=9,
        min=0,
        max=12,
    )

    # Export behavior settings
    default_export_as: bpy.props.EnumProperty(
        name="Export As",
        description="What kind of file to write. Sets the other options to suit it",
        items=[
            ("PART_FILE", "A Part File", "A single part in its own file"),
            ("PRINT_FILE", "A Print File",
             "A build for a powder-bed printer, or a slicer project, with each part where it belongs"),
            ("CUSTOM", "Custom", "Choose every option yourself"),
        ],
        default="PART_FILE",
    )
    default_center_part: bpy.props.BoolProperty(
        name="Center Part Files",
        description="Center a part file's part on the origin, with its lowest point at Z=0",
        default=True,
    )
    default_printer_type: bpy.props.EnumProperty(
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
    default_print_parts: bpy.props.EnumProperty(
        name="Parts",
        description="What makes one part in a print file",
        items=[
            ("OBJECTS", "One per Object",
             "An object and everything parented to it make one part, made of components"),
            ("MESHES", "One per Mesh", "Every mesh is its own part"),
        ],
        default="OBJECTS",
    )
    default_export_mode: bpy.props.EnumProperty(
        name="Layout",
        description="How the exported objects are arranged in 3MF files",
        items=[
            ("PARTS", "Separate Parts in One File",
             "One 3MF file with each object as its own part, as in a build"),
            ("ONE_PART", "One Part in One File",
             "One 3MF file with all the objects grouped into a single part"),
            ("BATCH", "One File per Part (Batch)", "A 3MF file for each part"),
        ],
        default="ONE_PART",
    )
    default_batch_keep_hierarchy: bpy.props.BoolProperty(
        name="Keep Hierarchies Together",
        description="In a batch export, write an object and its children to one file",
        default=True,
    )
    default_part_names: bpy.props.EnumProperty(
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
    default_use_selection: bpy.props.BoolProperty(
        name="Selection Only",
        description="Export selected objects only",
        default=True,
    )

    default_export_hidden: bpy.props.BoolProperty(
        name="Include Hidden Objects",
        description="Include viewport-hidden objects in exports. When off, hidden objects are skipped",
        default=False,
    )

    default_include_disabled: bpy.props.BoolProperty(
        name="Include Disabled Objects",
        description="Include objects disabled for rendering (camera icon) and objects in excluded collections",
        default=False,
    )

    default_use_components: bpy.props.BoolProperty(
        name="Use Components",
        description="Export linked duplicates (Alt+D) as component instances for smaller file sizes",
        default=True,
    )

    default_layered_textures: bpy.props.EnumProperty(
        name="Layered Textures",
        description="Default for materials that blend texture layers (labels, decals): Flatten them "
        "for other programs, or keep the layers to edit them in Blender again",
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

    default_flatten_hierarchy: bpy.props.BoolProperty(
        name="Flatten Hierarchy",
        description="Write child meshes directly as top-level build items instead of "
        "using component containers. Some printing services reject files that use "
        "3MF component references",
        default=False,
    )

    default_apply_modifiers: bpy.props.BoolProperty(
        name="Apply Modifiers",
        description="Bake modifiers into mesh before export. Disable to export base mesh only",
        default=True,
    )

    default_export_location: bpy.props.EnumProperty(
        name="Export Location",
        description="Default placement of exported objects in the 3MF file",
        items=[
            (
                "CENTER",
                "Center and Drop to Bed",
                "Center objects on the origin in X and Y, and move them down so the lowest point is at Z=0",
            ),
            ("KEEP", "Keep Original", "Keep object positions from the Blender scene"),
        ],
        default="CENTER",
    )

    # Scale settings
    default_global_scale: bpy.props.FloatProperty(
        name="Global Scale",
        description="Scale factor applied during export, on top of automatic unit conversion",
        default=1.0,
        soft_min=0.001,
        soft_max=1000.0,
        min=1e-6,
        max=1e6,
        precision=4,
    )

    scale_one_millimeters: bpy.props.BoolProperty(
        name="Unit Scale 1 Means Millimeters",
        description="In a scene with Unit Scale 1 (Blender's default scene, or Unit System None), 1 Blender unit "
                    "is 1 mm on import and export, as 3D printing programs and Blender's STL exporter treat it. "
                    "Off: 1 unit is 1 m, as Blender's unit settings define it",
        default=True,
    )

    default_import_global_scale: bpy.props.FloatProperty(
        name="Global Scale",
        description="Scale factor applied during import, on top of automatic unit conversion",
        default=1.0,
        soft_min=0.001,
        soft_max=1000.0,
        min=1e-6,
        max=1e6,
        precision=4,
    )

    # Import behavior settings
    default_import_materials: bpy.props.EnumProperty(
        name="Material Import Mode",
        description="How to handle materials and multi-material paint data",
        items=[
            (
                "MATERIALS",
                "Import Materials",
                "Import material colors and properties (standard 3MF)",
            ),
            (
                "PAINT",
                "Import MMU Paint Data",
                "Render multi-material segmentation to UV texture for painting (experimental, may be slow)",
            ),
            ("NONE", "Geometry Only", "Skip all material and color data"),
        ],
        default="MATERIALS",
    )

    default_reuse_materials: bpy.props.BoolProperty(
        name="Reuse Existing Materials",
        description="Match and reuse existing Blender materials by name and color instead of always creating new ones. "
        "Prevents material duplication when re-importing edited files",
        default=True,
    )
    default_collection_mode: bpy.props.EnumProperty(
        name="Collection",
        description="Which collection imported objects go into",
        items=[
            ("ACTIVE", "Active Collection", "Put imported objects in the active collection"),
            ("NEW", "New Collection", "Put each import into a new collection named after the file"),
        ],
        default="ACTIVE",
    )
    default_reuse_images: bpy.props.BoolProperty(
        name="Reuse Existing Images",
        description="Reuse an image of the same name (or a numbered copy) when its file contents are identical, "
                    "instead of adding another copy",
        default=True,
    )

    default_object_names: bpy.props.EnumProperty(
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
    default_join_components: bpy.props.BoolProperty(
        name="Merge Components",
        description="Import a part made of several components as one object",
        default=False,
    )
    default_group_components: bpy.props.BoolProperty(
        name="Group Components",
        description="Put the objects of a part made of several components in a collection of their own",
        default=True,
    )
    default_link_identical_meshes: bpy.props.BoolProperty(
        name="Link Identical Meshes",
        description="Copies of the same part, stored as separate meshes in the file, share one mesh after import",
        default=True,
    )
    default_reuse_existing_meshes: bpy.props.BoolProperty(
        name="Reuse Existing Meshes",
        description="An imported part identical to a mesh already in the file uses that mesh",
        default=False,
    )
    default_import_location: bpy.props.EnumProperty(
        name="Import Location",
        description="Default location for imported objects",
        items=[
            ("ORIGIN", "World Origin", "Place at world origin"),
            ("CURSOR", "3D Cursor", "Place at 3D cursor"),
            ("KEEP", "Keep Original", "Keep positions from file"),
            ("GRID", "Grid Layout", "Arrange files in a grid (for multi-file import)"),
        ],
        default="KEEP",
    )

    default_grid_spacing: bpy.props.FloatProperty(
        name="Grid Spacing",
        description="Spacing between objects when using Grid Layout placement (in scene units). "
        "Objects are arranged in a grid pattern with this gap between them",
        default=0.1,
        min=0.0,
        soft_max=10.0,
    )

    default_origin_to_geometry: bpy.props.EnumProperty(
        name="Origin Placement",
        description="How to set the object origin after import",
        items=[
            ("KEEP", "Keep Original", "Keep origin from 3MF file (typically corner)"),
            ("CENTER", "Center of Geometry", "Move origin to center of bounding box"),
            (
                "BOTTOM",
                "Bottom Center",
                "Move origin to bottom center (useful for placing on surfaces)",
            ),
        ],
        default="KEEP",
    )

    default_shading: bpy.props.EnumProperty(
        name="Shading",
        description="Default shading for imported objects",
        items=[
            ("SMOOTH", "Smooth", "Smooth shading on all faces"),
            ("FLAT", "Flat", "Flat shading on all faces, showing every facet"),
            ("AUTO", "Smooth by Angle",
             "Add a Smooth by Angle modifier: smooth, except for edges sharper than the angle"),
        ],
        default="AUTO",
    )

    default_auto_smooth_angle: bpy.props.FloatProperty(
        name="Angle",
        description="Default maximum angle between face normals that will be considered smooth",
        default=0.5236,
        min=0.0,
        max=3.14159,
        subtype="ANGLE",
    )

    default_scene_unit: bpy.props.EnumProperty(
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

    default_paint_uv_method: bpy.props.EnumProperty(
        name="UV Method",
        description="UV unwrap method for MMU paint texture rendering",
        items=[
            ("SMART", "Smart UV Project", "Groups coplanar faces into islands (best for most models)"),
            ("LIGHTMAP", "Lightmap Pack", "Every face gets unique UV space (higher fidelity, may show edge gaps)"),
        ],
        default="SMART",
    )

    default_paint_texture_size: bpy.props.EnumProperty(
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

    default_shared_paint_texture: bpy.props.BoolProperty(
        name="Shared UV Texture",
        description="Pack all solid-color parts into one shared UV texture. "
                    "Saves memory and lets you paint across all parts at once",
        default=True,
    )

    default_multi_material_export: bpy.props.EnumProperty(
        name="Material Export Mode",
        description="How to export material and color data to 3MF",
        items=[
            (
                "AUTO",
                "Auto",
                "Automatically detect materials and MMU paint data, "
                "choosing the best exporter",
            ),
            (
                "STANDARD",
                "Standard 3MF",
                "Always export spec-compliant 3MF with proper component instancing",
            ),
            (
                "PAINT",
                "Paint Segmentation",
                "Export UV-painted regions as hash segmentation (experimental, may be slow)",
            ),
        ],
        default="AUTO",
    )

    default_mmu_slicer_format: bpy.props.EnumProperty(
        name="Slicer Format",
        description="Default target slicer format for multi-material export",
        items=[
            ("ORCA", "Orca Slicer / BambuStudio", "Use Production Extension with paint_color attributes"),
            ("PRUSA", "PrusaSlicer / SuperSlicer", "Use mmu_segmentation attributes"),
        ],
        default="ORCA",
    )

    default_subdivision_depth: bpy.props.IntProperty(
        name="Subdivision Depth",
        description=(
            "Default subdivision depth for paint segmentation export. "
            "Higher values capture finer color boundaries but increase export time (4-10)"
        ),
        default=7,
        min=4,
        max=10,
    )

    default_compression_level: bpy.props.IntProperty(
        name="Compression Level",
        description=(
            "Default ZIP compression level for exported 3MF archives. "
            "0 = no compression (fastest), 9 = maximum compression (smallest). "
            "3 is a good balance between speed and file size"
        ),
        default=3,
        min=0,
        max=9,
    )

    default_thumbnail_mode: bpy.props.EnumProperty(
        name="Thumbnail",
        description="Default thumbnail mode for 3MF export",
        items=[
            ("AUTO", "Automatic", "Render a clean preview from an elevated 3/4 angle"),
            ("CUSTOM", "Custom Image", "Use a custom image file as the thumbnail"),
            ("NONE", "None", "Do not include a thumbnail"),
        ],
        default="AUTO",
    )

    default_thumbnail_resolution: bpy.props.IntProperty(
        name="Thumbnail Resolution",
        description="Default thumbnail size in pixels (square)",
        default=256,
        min=64,
        max=1024,
        step=64,
    )

    default_strip_identifying_data: bpy.props.BoolProperty(
        name="Strip Names & Metadata",
        description=(
            "Leave out object, material and texture names, part numbers, metadata, the thumbnail, "
            "timestamps, and data carried over from imported 3MF files. Geometry, colors, textures "
            "and placement are unchanged. Use when sharing parts whose names or origin are sensitive"
        ),
        default=False,
    )

    # ---- Rating nudge tracking (not shown in prefs UI) ----
    export_count: bpy.props.IntProperty(
        name="Export Count",
        description="Number of successful exports since the addon was installed",
        default=0,
        options={'HIDDEN'},
    )

    rating_prompt_after: bpy.props.IntProperty(
        name="Rating Prompt After",
        description="Show the rating prompt when export_count reaches this value. -1 = never show again",
        default=5,
        options={'HIDDEN'},
    )

    def draw(self, context):
        layout = self.layout

        # Tab selector
        row = layout.row()
        row.prop(self, "pref_tab", expand=True)
        layout.separator()

        if self.pref_tab == "EXPORT":
            self._draw_export(layout)
        elif self.pref_tab == "IMPORT":
            self._draw_import(layout)
        elif self.pref_tab == "ADVANCED":
            self._draw_advanced(layout)

    # The Export and Import tabs mirror the layout of the export and import
    # dialogs (same grouping, labels and widgets), so each default is easy to
    # find next to the option it sets.

    def _draw_export(self, layout):
        """Mirror the layout of ``Export3MF.draw()``."""
        layout.use_property_split = True
        layout.use_property_decorate = False

        col = layout.column(align=True)
        col.prop(self, "default_export_as")
        if self.default_export_as == "PRINT_FILE":
            col.prop(self, "default_printer_type")
            col.prop(self, "default_print_parts")
        elif self.default_export_as == "PART_FILE":
            col.prop(self, "default_center_part", text="Center")
        if self.default_export_as != "CUSTOM":
            tip = layout.column(align=True)
            tip.scale_y = 0.7
            tip.label(text="The defaults below apply to Custom exports.", icon="INFO")

        # --- Multi-Color Printing ---
        header, body = layout.panel("THREEMF_prefs_export_multi_color", default_closed=False)
        header.label(text="Multi-Color Printing", icon="COLORSET_01_VEC")
        if body:
            body.use_property_split = False
            body.prop(self, "default_multi_material_export")
            if self.default_multi_material_export in ("PAINT", "AUTO"):
                body.prop(self, "default_mmu_slicer_format", text="Slicer")
                body.prop(self, "default_subdivision_depth")

        # --- Geometry ---
        header, body = layout.panel("THREEMF_prefs_export_geometry", default_closed=False)
        header.label(text="Geometry", icon="MESH_DATA")
        if body:
            col = body.column(align=True)
            col.prop(self, "default_export_mode", text="")
            if self.default_export_mode == "BATCH":
                col.prop(self, "default_batch_keep_hierarchy")
            col.prop(self, "default_part_names")
            col.prop(self, "default_use_selection")
            sub = col.column(align=True)
            sub.enabled = not self.default_use_selection
            sub.prop(self, "default_export_hidden", text="Include Hidden")
            sub.prop(self, "default_include_disabled", text="Include Disabled")
            col.prop(self, "default_apply_modifiers")
            col.prop(self, "default_use_components")
            col.prop(self, "default_flatten_hierarchy")
            col.prop(self, "default_layered_textures")
            col.separator()
            col.prop(self, "default_export_location", text="Location")
            col.prop(self, "default_global_scale", text="Scale")
            col.prop(self, "scale_one_millimeters")
            col.prop(self, "default_coordinate_precision", text="Precision")

        # --- Archive ---
        header, body = layout.panel("THREEMF_prefs_export_archive", default_closed=False)
        header.label(text="Archive", icon="PACKAGE")
        if body:
            body.prop(self, "default_compression_level", text="Compression")
            body.prop(self, "default_strip_identifying_data")
            body.separator()
            thumb = body.column()
            thumb.active = not self.default_strip_identifying_data
            thumb.label(text="Thumbnail", icon="IMAGE_DATA")
            thumb.use_property_split = False
            thumb.row().prop(self, "default_thumbnail_mode", expand=True)
            if self.default_thumbnail_mode == "AUTO":
                thumb.use_property_split = True
                thumb.prop(self, "default_thumbnail_resolution", text="Resolution")

    def _draw_import(self, layout):
        """Mirror the layout of ``Import3MF.draw()``."""
        unit_box = layout.box()
        unit_box.label(text="Unit Scale", icon="EMPTY_ARROWS")
        unit_box.prop(self, "default_scene_unit")
        unit_box.prop(self, "default_import_global_scale", text="Scale Multiplier")
        unit_box.prop(self, "scale_one_millimeters")

        layout.separator()
        placement_box = layout.box()
        placement_box.label(text="Placement", icon="OBJECT_ORIGIN")
        placement_box.prop(self, "default_import_location", text="Location")
        if self.default_import_location == "GRID":
            placement_box.prop(self, "default_grid_spacing")
        placement_box.prop(self, "default_origin_to_geometry", text="Origin")

        layout.separator()
        box = layout.box()
        box.label(text="Components", icon="OUTLINER_COLLECTION")
        box.prop(self, "default_collection_mode")
        box.prop(self, "default_object_names")
        box.prop(self, "default_join_components")
        row = box.row()
        row.active = not self.default_join_components
        row.prop(self, "default_group_components")
        box.prop(self, "default_link_identical_meshes")
        box.prop(self, "default_reuse_existing_meshes")

        layout.separator()
        material_box = layout.box()
        material_box.label(text="Materials", icon="MATERIAL")
        material_box.prop(self, "default_import_materials", text="Material Mode")
        sub = material_box.column()
        sub.active = self.default_import_materials != "NONE"
        sub.prop(self, "default_reuse_materials")
        sub.prop(self, "default_reuse_images")

        layout.separator()
        smooth_box = layout.box()
        smooth_box.label(text="Normals", icon="MOD_SMOOTH")
        smooth_box.prop(self, "default_shading")
        if self.default_shading == "AUTO":
            smooth_box.prop(self, "default_auto_smooth_angle")

        # Only relevant for MMU Paint, as in the import dialog.
        if self.default_import_materials == "PAINT":
            layout.separator()
            adv_box = layout.box()
            adv_box.label(text="Advanced Settings", icon="BRUSH_DATA")
            adv_box.prop(self, "default_paint_uv_method")
            adv_box.prop(self, "default_paint_texture_size")
            adv_box.prop(self, "default_shared_paint_texture")

    def _draw_advanced(self, layout):
        from .slicer_profiles import list_profiles

        # ---- Slicer Profiles (collapsible) ----
        box = layout.box()
        row = box.row()
        row.prop(
            self, "show_slicer_profiles",
            icon="TRIA_DOWN" if self.show_slicer_profiles else "TRIA_RIGHT",
            emboss=False,
        )
        if self.show_slicer_profiles:
            profiles = list_profiles()
            if profiles:
                for p in profiles:
                    prow = box.row(align=True)
                    detail = p.machine or p.vendor
                    if p.vendor in ("PrusaSlicer", "SuperSlicer"):
                        tag = "Prusa"
                    elif p.vendor in ("Orca Slicer", "BambuStudio"):
                        tag = "Orca/Bambu"
                    else:
                        tag = p.vendor
                    prow.label(
                        text=f"[{tag}]  {p.name}  \u2014  {detail}",
                        icon="FILE_3D",
                    )
                    op = prow.operator(
                        "threemf.rename_slicer_profile",
                        text="", icon="GREASEPENCIL",
                    )
                    op.old_name = p.name
                    op = prow.operator(
                        "threemf.delete_slicer_profile",
                        text="", icon="X",
                    )
                    op.profile_name = p.name
            else:
                box.label(text="No profiles saved", icon="INFO")
            box.operator("threemf.load_slicer_profile", icon="FILEBROWSER")

        # ---- Mixed Filaments (FullSpectrum) ----
        layout.separator()
        box = layout.box()
        box.prop(self, "show_mixed_filaments", icon="COLORSET_13_VEC")


# ---------------------------------------------------------------------------
# Rating nudge
# ---------------------------------------------------------------------------

_EXTENSIONS_URL = "https://extensions.blender.org/add-ons/threemf-io/"


class THREEMF_OT_rating_nudge(bpy.types.Operator):
    """Ask the user to rate the addon after several successful exports."""

    bl_idname = "threemf.rating_nudge"
    bl_label = "Enjoying 3MF Format?"
    bl_options = {'INTERNAL'}

    action: bpy.props.EnumProperty(
        name="",
        items=[
            ("RATE", "Rate it ★  (opens browser)", "Open the Blender Extensions page to leave a rating"),
            ("SNOOZE", "Remind me after 5 more exports", "Ask again later"),
            ("DISMISS", "Don't ask again", "Stop showing this prompt"),
        ],
        default="RATE",
        options={'SKIP_SAVE'},
    )

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self, width=440)

    def draw(self, context):
        layout = self.layout
        layout.separator(factor=0.5)
        col = layout.column(align=True)
        col.label(text="You've exported several files — glad it's been useful!", icon='FUND')
        col.separator(factor=0.4)
        col.label(text="A quick rating on the Blender Extensions marketplace helps")
        col.label(text="others discover this add-on. It only takes a few seconds.")
        layout.separator()
        layout.prop(self, "action", expand=True)
        layout.separator(factor=0.5)

    def execute(self, context):
        prefs_entry = context.preferences.addons.get(__package__)
        if prefs_entry is None:
            return {'FINISHED'}
        prefs = prefs_entry.preferences
        if self.action == "RATE":
            bpy.ops.wm.url_open(url=_EXTENSIONS_URL)
            prefs.rating_prompt_after = -1
        elif self.action == "SNOOZE":
            prefs.rating_prompt_after = prefs.export_count + 5
        else:  # DISMISS
            prefs.rating_prompt_after = -1
        return {'FINISHED'}


def menu_import(self, _) -> None:
    """
    Calls the 3MF import operator from the menu item.
    """
    self.layout.operator(Import3MF.bl_idname, text="3D Manufacturing Format (.3mf)")


def menu_export(self, _) -> None:
    """
    Calls the 3MF export operator from the menu item.
    """
    self.layout.operator(Export3MF.bl_idname, text="3D Manufacturing Format (.3mf)")


classes = (
    ThreeMFPreferences,
    THREEMF_OT_rating_nudge,
    EXPORT_MT_threemf_presets,
    EXPORT_OT_threemf_preset,
    THREEMF_OT_load_slicer_profile,
    THREEMF_OT_delete_slicer_profile,
    THREEMF_OT_rename_slicer_profile,
    Import3MF,
    THREEMF_OT_show_textures,
    Export3MF,
    ThreeMF_FH_import,
)


def register() -> None:
    for cls in classes:
        bpy.utils.register_class(cls)

    # Guard against duplicate menu entries on reinstall / reload.
    _remove_menu_entries()
    bpy.types.TOPBAR_MT_file_import.append(menu_import)
    bpy.types.TOPBAR_MT_file_export.append(menu_export)

    register_paint()
    register_panels()

    # Register API in bpy.app.driver_namespace for addon discovery.
    # The api module self-registers on import, but we explicitly call it here
    # to ensure it's available after addon enable (not just first import).
    try:
        from . import api
        api._register_api()
    except Exception:
        pass  # Non-critical — API still works via direct import


def _remove_menu_entries() -> None:
    """Remove our import/export menu entries, tolerating stale references.

    On reinstall (drag-and-drop zip), Blender may call unregister() with
    new function objects that don't match the old ones that were append()ed.
    We walk the draw funcs and remove ANY entry whose qualified name matches
    ours, regardless of object identity.
    """
    for menu, func_name in (
        (bpy.types.TOPBAR_MT_file_import, menu_import.__qualname__),
        (bpy.types.TOPBAR_MT_file_export, menu_export.__qualname__),
    ):
        draw_funcs = getattr(menu, "_dyn_ui_initialize", lambda: menu.draw._draw_funcs)()
        to_remove = [f for f in draw_funcs if getattr(f, "__qualname__", None) == func_name]
        for f in to_remove:
            try:
                menu.remove(f)
            except ValueError:
                pass


def unregister() -> None:
    # Unregister API from bpy.app.driver_namespace.
    try:
        from . import api
        api._unregister_api()
    except Exception:
        pass

    unregister_panels()
    unregister_paint()

    _remove_menu_entries()

    for cls in classes:
        bpy.utils.unregister_class(cls)


# Allow the add-on to be ran directly without installation.
if __name__ == "__main__":
    register()
