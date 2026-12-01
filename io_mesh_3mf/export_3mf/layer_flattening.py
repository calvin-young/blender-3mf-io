# Blender add-on to import and export 3MF files.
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
Flatten layered textures while exporting.

Many programs show only one layer of a ``<multiproperties>`` group, so the
export option *Layered Textures: Flatten* writes each part with layered
materials as one ordinary texture instead. It works on copies: for the length
of the export each such object shows a flattened copy of its mesh, and the
scene is put back exactly as it was afterwards, editable layers included.
The baking itself is in ``flatten.py``.
"""

import contextlib

import bpy

from . import flatten
from ..common.logging import debug


def _layered(obj):
    return obj.type == "MESH" and obj.data is not None and flatten.has_layers(obj)


@contextlib.contextmanager
def flattened_layers(mesh_objects, enabled, report):
    """Show each layered mesh object as a flattened copy until the block ends.

    :param mesh_objects: The mesh objects being exported.
    :param enabled: False to change nothing (Layered Textures: Keep).
    :param report: ``report(level_set, message)`` for what was done or kept.
    """
    if not enabled:
        yield
        return
    swaps = []  # (object, original mesh, object-linked slot materials)
    made = []  # (copied mesh, original name, original mesh, FlattenResult or None)
    copies = {}
    kept = []
    try:
        for obj in mesh_objects:
            if not _layered(obj):
                continue
            original = obj.data
            linked = [(i, s.material) for i, s in enumerate(obj.material_slots) if s.link == "OBJECT"]
            if original in copies:
                copy = copies[original]
                swaps.append((obj, original, linked))
                obj.data = copy
                for slot in obj.material_slots:
                    if slot.link == "OBJECT":
                        slot.material = copy.materials[0] if copy.materials else None
                continue
            if obj.mode != "OBJECT":
                kept.append(f"{obj.name}: in {obj.mode.title()} Mode")
                continue
            copy = original.copy()
            name = original.name
            swaps.append((obj, original, linked))
            obj.data = copy
            try:
                result = flatten.flatten_object(obj, name=f"{name}_flattened")
            except flatten.FlattenError as err:
                obj.data = original
                swaps.pop()
                bpy.data.meshes.remove(copy)
                kept.append(f"{obj.name}: {err}")
                continue
            original.name = name + " (layers)"
            copy.name = name
            made.append((copy, name, original, result))
            copies[original] = copy
        if made:
            report({"INFO"}, f"Flattened layered textures on {len(made)} part(s)")
        for note in kept:
            report({"WARNING"}, f"Layered textures kept on {note}")
        yield
    finally:
        for obj, original, linked in reversed(swaps):
            obj.data = original
            for index, material in linked:
                obj.material_slots[index].material = material
        for copy, name, original, result in made:
            bpy.data.meshes.remove(copy)
            original.name = name
            if result is not None:
                if result.material.users == 0:
                    bpy.data.materials.remove(result.material)
                if result.image.users == 0:
                    bpy.data.images.remove(result.image)
        if made:
            debug(f"Restored {len(made)} layered mesh(es) after export")
