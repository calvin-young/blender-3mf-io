# SPDX-License-Identifier: GPL-3.0-or-later
"""
Time one 3MF import with a given copy of the add-on: a cold import in a fresh
Blender, then a warm one in the same session after clearing the scene.

    blender --background --factory-startup -noaudio \
        --python tests/benchmarks/time_import.py -- ADDON_PARENT_DIR FILE.3mf

ADDON_PARENT_DIR is the folder holding io_mesh_3mf (a checkout of any version).
Prints one line starting with BENCH, as JSON.
"""

import json
import resource
import sys
import time

import bpy

addon, path = sys.argv[sys.argv.index("--") + 1:][:2]
sys.path.insert(0, addon)
import io_mesh_3mf  # noqa: E402

io_mesh_3mf.register()
from io_mesh_3mf import api  # noqa: E402

for ob in list(bpy.data.objects):
    bpy.data.objects.remove(ob)


def run():
    t = time.perf_counter()
    api.import_3mf(path)
    s = time.perf_counter() - t
    meshes = [o for o in bpy.data.objects if o.type == "MESH"]
    return s, meshes


cold, meshes = run()
result = {
    "file": path.rsplit("/", 1)[-1],
    "cold_s": round(cold, 2),
    "objects": len(meshes),
    "mesh_datablocks": len({o.data.name for o in meshes}),
    "placed_tris": sum(len(o.data.polygons) for o in meshes),
    "materials": len(bpy.data.materials),
    "peak_rss_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024),
}
for ob in list(bpy.data.objects):
    bpy.data.objects.remove(ob)
bpy.data.orphans_purge(do_local_ids=True, do_linked_ids=True, do_recursive=True)
result["warm_s"] = round(run()[0], 2)
print("BENCH " + json.dumps(result), flush=True)
