# SPDX-License-Identifier: GPL-3.0-or-later
"""
Write synthetic 3MF files that hold the same number of triangles in different
structures, for timing importers against file structure rather than size.

Run inside Blender (the Suzanne shape comes from Blender's monkey primitive):

    blender --background --factory-startup -noaudio \
        --python tests/benchmarks/make_structure_files.py -- OUT_DIR

Every file holds about 1 M placed triangles (Suzanne subdivided 5 times is
1,007,616); names give the count per object. See docs/BENCHMARKS.md for the matrix and results.
The 3MF is written directly here, not with the add-on, so both add-on versions
read the same bytes.
"""

import math
import os
import sys
import zipfile
import zlib
import struct

import numpy as np

CORE = "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"
MAT = "http://schemas.microsoft.com/3dmanufacturing/material/2015/02"
TEX_REL = "http://schemas.microsoft.com/3dmanufacturing/2013/01/3dtexture"
CONTENT_TYPES = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>'
    '<Default Extension="png" ContentType="image/png"/></Types>'
)
ROOT_RELS = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Target="/3D/3dmodel.model" Id="rel0" '
    'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/></Relationships>'
)


# ---------------------------------------------------------------- shapes

def suzanne(level, size=40.0):
    """Blender's monkey, Catmull-Clark subdivided `level` times, triangulated."""
    import bpy
    bpy.ops.mesh.primitive_monkey_add()
    ob = bpy.context.active_object
    if level:
        mod = ob.modifiers.new("s", "SUBSURF")
        mod.levels = level
        mod.render_levels = level
        bpy.ops.object.modifier_apply(modifier=mod.name)
    me = ob.data
    me.calc_loop_triangles()
    v = np.empty(len(me.vertices) * 3, np.float64)
    me.vertices.foreach_get("co", v)
    t = np.empty(len(me.loop_triangles) * 3, np.int64)
    me.loop_triangles.foreach_get("vertices", t)
    bpy.data.objects.remove(ob)
    v = v.reshape(-1, 3)
    v = (v - v.min(0)) * (size / np.ptp(v, 0).max())
    return v, t.reshape(-1, 3)


def uv_sphere(seg, rings, r=20.0):
    th = np.linspace(0, math.pi, rings + 1)[1:-1]
    ph = np.linspace(0, 2 * math.pi, seg, endpoint=False)
    T, P = np.meshgrid(th, ph, indexing="ij")
    v = np.stack([r * np.sin(T) * np.cos(P), r * np.sin(T) * np.sin(P), r * np.cos(T)], -1).reshape(-1, 3)
    v = np.vstack([v, [[0, 0, r], [0, 0, -r]]]) + r
    top, bot = len(v) - 2, len(v) - 1
    tris = []
    for i in range(rings - 2):
        a = i * seg + np.arange(seg)
        b = i * seg + (np.arange(seg) + 1) % seg
        c, d = a + seg, b + seg
        tris += [np.stack([a, c, b], 1), np.stack([b, c, d], 1)]
    a = np.arange(seg)
    tris.append(np.stack([np.full(seg, top), a, (a + 1) % seg], 1))
    a = (rings - 2) * seg + np.arange(seg)
    b = (rings - 2) * seg + (np.arange(seg) + 1) % seg
    tris.append(np.stack([np.full(seg, bot), b, a], 1))
    return v, np.vstack(tris)


def noisy_grid(n, size=40.0, seed=1):
    rng = np.random.default_rng(seed)
    x, y = np.meshgrid(np.linspace(0, size, n + 1), np.linspace(0, size, n + 1), indexing="ij")
    z = 2 + np.sin(x / 3) * np.cos(y / 4) + rng.normal(0, 0.05, x.shape)
    v = np.stack([x, y, z], -1).reshape(-1, 3)
    i, j = np.meshgrid(np.arange(n), np.arange(n), indexing="ij")
    a = (i * (n + 1) + j).ravel()
    b, c, d = a + 1, a + n + 1, a + n + 2
    return v, np.vstack([np.stack([a, b, d], 1), np.stack([a, d, c], 1)])


def unweld(v, t):
    """Triangle soup: three vertices of its own per triangle, as some writers do."""
    return v[t.ravel()], np.arange(t.size).reshape(-1, 3)


# ---------------------------------------------------------------- XML

def mesh_xml(oid, v, t, decimals=4, tri_props=None, obj_pid=None):
    out = ['<object id="%d" type="model"%s><mesh><vertices>' % (
        oid, ' pid="%d" pindex="0"' % obj_pid if obj_pid else "")]
    out.append("\n".join('<vertex x="{0:.{d}f}" y="{1:.{d}f}" z="{2:.{d}f}"/>'.format(
        x, y, z, d=decimals) for x, y, z in v.tolist()))
    out.append("</vertices><triangles>")
    if tri_props is None:
        out.append("\n".join('<triangle v1="%d" v2="%d" v3="%d"/>' % tuple(r) for r in t.tolist()))
    else:
        pid, p = tri_props  # p: (n,3) property indices, one per corner
        out.append("\n".join('<triangle v1="%d" v2="%d" v3="%d" pid="%d" p1="%d" p2="%d" p3="%d"/>' % (
            a, b, c, pid, x, y, z) for (a, b, c), (x, y, z) in zip(t.tolist(), p.tolist())))
    out.append("</triangles></mesh></object>")
    return "\n".join(out)


def lbl(n):
    return "%dk" % (n // 1000) if n >= 10000 else str(n)


def tf(tx, ty, tz=0.0):
    return "1 0 0 0 1 0 0 0 1 %.3f %.3f %.3f" % (tx, ty, tz)


def grid_offsets(n, pitch):
    k = math.ceil(math.sqrt(n))
    return [((i % k) * pitch, (i // k) * pitch) for i in range(n)]


def png(w, h, seed=2):
    rng = np.random.default_rng(seed)
    yy, xx = np.mgrid[0:h, 0:w]
    img = np.stack([(xx * 255 // w), (yy * 255 // h), ((xx ^ yy) & 255), np.full_like(xx, 255)], -1)
    img = (img + rng.integers(0, 8, img.shape)).clip(0, 255).astype(np.uint8)
    raw = b"".join(b"\x00" + img[r].tobytes() for r in range(h))

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def write(path, resources, items, textures=(), metadata=0, compression=zipfile.ZIP_DEFLATED):
    meta = "".join('<metadata name="b3mfbench:key%d">value %d</metadata>' % (i, i) for i in range(metadata))
    ns = ' xmlns:b3mfbench="urn:example:bench"' if metadata else ""
    model = ('<?xml version="1.0" encoding="UTF-8"?>\n<model unit="millimeter" xml:lang="en-US" '
             'xmlns="%s" xmlns:m="%s"%s>%s<resources>\n%s\n</resources><build>%s</build></model>' % (
                 CORE, MAT, ns, meta, "\n".join(resources),
                 "".join('<item objectid="%d" transform="%s"/>' % it for it in items)))
    with zipfile.ZipFile(path, "w", compression) as z:
        z.writestr("[Content_Types].xml", CONTENT_TYPES)
        z.writestr("_rels/.rels", ROOT_RELS)
        z.writestr("3D/3dmodel.model", model)
        if textures:
            rels = "".join('<Relationship Target="%s" Id="tex%d" Type="%s"/>' % (p, i, TEX_REL)
                           for i, (p, _) in enumerate(textures))
            z.writestr("3D/_rels/3dmodel.model.rels",
                       '<?xml version="1.0" encoding="UTF-8"?>\n<Relationships xmlns='
                       '"http://schemas.openxmlformats.org/package/2006/relationships">%s</Relationships>' % rels)
            for p, data in textures:
                z.writestr(p.lstrip("/"), data, compress_type=zipfile.ZIP_STORED)


# ---------------------------------------------------------------- the matrix

def main(out):
    os.makedirs(out, exist_ok=True)
    big = suzanne(5)                      # 991,232 triangles
    lv = {lvl: suzanne(lvl) for lvl in range(5)}

    def single(name, v, t, **kw):
        name = "%s-1x%s.3mf" % (name, lbl(len(t)))
        write(os.path.join(out, name), [mesh_xml(1, v, t, **{k: kw.pop(k) for k in ("decimals",) if k in kw})],
              [(1, tf(0, 0))], **kw)

    # Shape and vertex sharing, one object
    single("a1-suzanne", *big)
    single("a2-sphere", *uv_sphere(704, 705))
    single("a3-grid", *noisy_grid(704))
    single("a4-suzanne-soup", *unweld(*big))
    single("a5-suzanne-9decimals", *big, decimals=9)
    single("a6-suzanne-stored", *big, compression=zipfile.ZIP_STORED)

    # Same total split into copies (separate objects) vs instances (one object placed N times)
    for lvl, n in ((4, 4), (3, 16), (2, 64), (1, 256), (0, 1024)):
        v, t = lv[lvl]
        offs = grid_offsets(n, 45)
        write(os.path.join(out, "b-copies-%dx%s.3mf" % (n, lbl(len(t)))),
              [mesh_xml(i + 1, v, t) for i in range(n)], [(i + 1, tf(*o)) for i, o in enumerate(offs)])
        write(os.path.join(out, "c-items-%dx%s.3mf" % (n, lbl(len(t)))),
              [mesh_xml(1, v, t)], [(1, tf(*o)) for o in offs])
        comps = ['<object id="%d" type="model"><components><component objectid="1"/></components></object>'
                 % (i + 2) for i in range(n)]
        write(os.path.join(out, "d-components-%dx%s.3mf" % (n, lbl(len(t)))),
              [mesh_xml(1, v, t)] + comps, [(i + 2, tf(*o)) for i, o in enumerate(offs)])

    # Materials on the single big Suzanne
    v, t = big
    nt = len(t)
    cg = '<m:colorgroup id="10">%s</m:colorgroup>' % "".join(
        '<m:color color="#%02X%02X%02XFF"/>' % (40 * i, 255 - 30 * i, 120) for i in range(8))
    per_tri = np.repeat((np.arange(nt) // 997 % 8)[:, None], 3, 1)
    write(os.path.join(out, "e1-suzanne-colors-1x1007k.3mf"), [cg, mesh_xml(1, v, t, tri_props=(10, per_tri))],
          [(1, tf(0, 0))])
    uv = (v[:, :2] - v[:, :2].min(0)) / np.ptp(v[:, :2], 0)
    tex = '<m:texture2d id="20" path="/3D/Textures/bench.png" contenttype="image/png"/>'
    tg = '<m:texture2dgroup id="21" texid="20">%s</m:texture2dgroup>' % "".join(
        '<m:tex2coord u="%.5f" v="%.5f"/>' % (a, b) for a, b in uv.tolist())
    texfile = [("/3D/Textures/bench.png", png(1024, 1024))]
    write(os.path.join(out, "e2-suzanne-texture-1x1007k.3mf"), [tex, tg, mesh_xml(1, v, t, tri_props=(21, t))],
          [(1, tf(0, 0))], textures=texfile)
    # Layered: colorgroup + texture, one multi per vertex (texture coordinate) and color pair
    mp = '<m:multiproperties id="30" pids="10 21">%s</m:multiproperties>' % "".join(
        '<m:multi pindices="%d %d"/>' % (i % 8, i) for i in range(len(v)))
    write(os.path.join(out, "e3-suzanne-layered-1x1007k.3mf"),
          [cg, tex, tg, mp, mesh_xml(1, v, t, tri_props=(30, t))], [(1, tf(0, 0))], textures=texfile)

    # Many metadata entries, small mesh: is per-file overhead visible?
    v0, t0 = lv[2]
    write(os.path.join(out, "f-metadata-2000-1x15k.3mf"), [mesh_xml(1, v0, t0)], [(1, tf(0, 0))], metadata=2000)
    for f in sorted(os.listdir(out)):
        print("BENCHFILE", f, os.path.getsize(os.path.join(out, f)))


if __name__ == "__main__":
    main(sys.argv[sys.argv.index("--") + 1] if "--" in sys.argv else "bench-structure")
