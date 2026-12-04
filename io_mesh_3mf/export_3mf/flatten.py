# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright 2026 Calvin Young
"""Flatten an object's layered textures into one image, one UV map and one material.

A layered material is one whose Principled BSDF Base Color is a chain of Mix
nodes, bottom layer first: the base (a color, or an Image Texture) in A, each
layer's Image Texture in B, and the layer's alpha (or a constant) as the
factor, each texture read through its own UV map. That is how the Blender
3MF add-on imports a layered 3MF (``multiproperties``) and how decal add-ons
build labels. Many programs show only one layer of such a file, so
``flatten_object`` bakes what the layers show into one ordinary texture.

How: every face gets an island in a new image (an atlas). Faces with a texture
use the UV layout of their sharpest texture, at that texture's own resolution,
so a decal's pixels are copied one to one. Faces with only plain colors share
a small swatch of their color. Each texel of an island is found on its
triangle and the material's layers are evaluated there (sampled and blended
as Blender's Image Texture and Mix nodes do). No render engine is used,
so it runs headless and in a fraction of a second for typical parts.

The file depends on nothing but bpy and numpy, so add-ons can carry identical
copies of it. Entry points: ``layer_stack``, ``has_layers``, ``flatten_object``.
"""

import math

import bpy
import numpy as np

__all__ = ["FlattenError", "FlattenResult", "layer_stack", "has_layers", "flatten_object"]

PADDING = 4  # texels around each island, filled with its edge colors
SWATCH = 4  # side of a plain-color swatch, in texels
MAX_SIDE = 16384  # longest side of the flattened image
MAX_PIXELS = 64_000_000  # whole flattened image
NO_MATERIAL = (1.0, 1.0, 1.0)  # faces without a material print white (Calvin, 2026-12-02)
CHUNK = 4_000_000  # texels rasterized per numpy batch


class FlattenError(Exception):
    """The object can't be flattened (the message says why)."""


class FlattenResult:
    """What flatten_object made: image, material, uv_map (name), old_materials, warnings."""

    def __init__(self, image, material, uv_map, old_materials, warnings):
        self.image = image
        self.material = material
        self.uv_map = uv_map
        self.old_materials = old_materials
        self.warnings = warnings


# ---------------------------------------------------------------------------
# Reading materials

def _principled(mat):
    if mat is None or not mat.node_tree:
        return None
    out = next((n for n in mat.node_tree.nodes if n.type == "OUTPUT_MATERIAL"
                and n.is_active_output), None)
    if out and out.inputs["Surface"].is_linked:
        node = _through_reroutes(out.inputs["Surface"].links[0].from_node)
        if node.type == "BSDF_PRINCIPLED":
            return node
    return next((n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)


def _through_reroutes(node):
    while node.type == "REROUTE" and node.inputs[0].is_linked:
        node = node.inputs[0].links[0].from_node
    return node


def _source(socket):
    """(node, output socket name) feeding socket, past reroutes, or (None, None)."""
    if not socket.is_linked:
        return None, None
    link = socket.links[0]
    node, out = link.from_node, link.from_socket
    while node.type == "REROUTE":
        if not node.inputs[0].is_linked:
            return None, None
        link = node.inputs[0].links[0]
        node, out = link.from_node, link.from_socket
    return node, out.identifier if hasattr(out, "identifier") else out.name


def _image_layer(node, mat):
    if node.image is None:
        raise FlattenError(f"material {mat.name}: an Image Texture node has no image")
    uv = None  # None: the render UV map
    vec, out = _source(node.inputs["Vector"])
    if vec is not None and not (vec.type == "TEX_COORD" and out == "UV"):
        if vec.type != "UVMAP":
            raise FlattenError(f"material {mat.name}: texture coordinates other than a "
                               "UV map aren't supported")
        uv = vec.uv_map or None
    return {"kind": "IMAGE", "image": node.image, "uv": uv, "extension": node.extension,
            "closest": node.interpolation == "Closest"}


def _stack_from(socket, mat):
    node, out = _source(socket)
    if node is None:
        return [{"kind": "COLOR", "color": tuple(socket.default_value[:3])}]
    if node.type == "TEX_IMAGE" and out == "Color":
        return [_image_layer(node, mat)]
    if node.type == "MIX" and node.data_type == "RGBA":
        fac, a, b = node.inputs[0], node.inputs[6], node.inputs[7]
    elif node.type == "MIX_RGB":
        fac, a, b = node.inputs[0], node.inputs[1], node.inputs[2]
    else:
        raise FlattenError(f"material {mat.name}: Base Color uses a {node.bl_label} node, "
                           "which Flatten doesn't read")
    if node.blend_type not in {"MIX", "MULTIPLY"}:
        raise FlattenError(f"material {mat.name}: Mix blending '{node.blend_type.title()}' "
                           "isn't supported (Mix and Multiply are)")
    below = _stack_from(a, mat)
    top = _stack_from(b, mat)
    if len(top) != 1:
        raise FlattenError(f"material {mat.name}: a Mix node's B input is itself a mix")
    layer = dict(top[0], blend=node.blend_type)
    fnode, fout = _source(fac)
    if fnode is None:
        layer["factor"] = float(fac.default_value)
    elif (fnode.type == "TEX_IMAGE" and fout == "Alpha" and layer["kind"] == "IMAGE"
          and fnode.image == layer["image"]):
        layer["factor"] = "ALPHA"
    else:
        raise FlattenError(f"material {mat.name}: a Mix factor comes from something other "
                           "than its texture's alpha")
    return below + [layer]


def layer_stack(mat):
    """How mat's Base Color is made, bottom layer first.

    A list of dicts: {"kind": "COLOR", "color": linear rgb} or {"kind": "IMAGE",
    "image", "uv" (UV map name, None for the render UV map), "extension",
    "closest"}; layers above the first also have "blend" ("MIX" or "MULTIPLY")
    and "factor" (a number, or "ALPHA" for the texture's own alpha).
    Raises FlattenError for node setups it doesn't understand.
    """
    if mat is None:
        return [{"kind": "COLOR", "color": NO_MATERIAL}]
    bsdf = _principled(mat)
    if bsdf is None:
        return [{"kind": "COLOR", "color": tuple(mat.diffuse_color[:3])}]
    return _stack_from(bsdf.inputs["Base Color"], mat)


def has_layers(obj):
    """True when a material on obj has a texture layer over its base."""
    if obj is None or obj.type != "MESH":
        return False
    for slot in obj.material_slots:
        try:
            if len(layer_stack(slot.material)) > 1:
                return True
        except FlattenError:
            continue
    return False


# ---------------------------------------------------------------------------
# Images

def _srgb_to_linear(c):
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def _linear_to_srgb(c):
    c = np.clip(c, 0.0, 1.0)
    return np.where(c <= 0.0031308, c * 12.92, 1.055 * np.power(c, 1 / 2.4) - 0.055)


def _texels(img, cache):
    """img as an (h, w, 4) float32 array: color as stored (straight alpha), alpha.

    Blender's Image Texture interpolates the stored values (8-bit sRGB images
    in sRGB) and converts to linear afterwards; Flatten does the same so its
    image matches the render texel for texel.
    """
    key = img.name_full
    if key not in cache:
        w, h = img.size
        if w == 0 or h == 0:
            raise FlattenError(f"image {img.name} has no pixels (missing file?)")
        px = np.empty(w * h * 4, dtype=np.float32)
        img.pixels.foreach_get(px)
        px = px.reshape(h, w, 4)
        if img.alpha_mode in {"NONE", "CHANNEL_PACKED"} or not img.alpha_mode:
            px[..., 3] = 1.0
        elif img.alpha_mode == "PREMUL":
            a = px[..., 3:4]
            px[..., :3] = np.where(a > 1e-6, px[..., :3] / np.maximum(a, 1e-6), 0.0)
        cache[key] = px
    return cache[key]


def _to_linear(img, rgb):
    if img.colorspace_settings.name == "sRGB" and not img.is_float:
        return _srgb_to_linear(np.clip(rgb, 0.0, 1.0))
    return rgb


def _sample(px, uv, extension, closest):
    """Sample an (h, w, 4) image at uv (n, 2) like Blender's Image Texture.

    Returns straight (unpremultiplied) color and alpha."""
    h, w = px.shape[:2]
    x = uv[:, 0] * w - 0.5
    y = uv[:, 1] * h - 0.5
    if closest:
        x, y = np.floor(x + 0.5), np.floor(y + 0.5)
    x0, y0 = np.floor(x).astype(np.int64), np.floor(y).astype(np.int64)
    fx, fy = (x - x0)[:, None], (y - y0)[:, None]
    out = np.zeros((len(uv), 4), dtype=np.float32)
    for dx, dy, weight in ((0, 0, (1 - fx) * (1 - fy)), (1, 0, fx * (1 - fy)),
                           (0, 1, (1 - fx) * fy), (1, 1, fx * fy)):
        xi, yi = x0 + dx, y0 + dy
        if extension == "CLIP":
            inside = (xi >= 0) & (xi < w) & (yi >= 0) & (yi < h)
            val = np.zeros((len(uv), 4), dtype=np.float32)
            val[inside] = px[yi[inside], xi[inside]]
        elif extension == "EXTEND":
            val = px[np.clip(yi, 0, h - 1), np.clip(xi, 0, w - 1)]
        else:  # REPEAT (and MIRROR, treated as repeat)
            val = px[yi % h, xi % w]
        # Interpolate with premultiplied alpha, as Blender does, so the color of
        # transparent texels doesn't darken a decal's edges.
        out[:, :3] += val[:, :3] * val[:, 3:4] * weight
        out[:, 3:4] += val[:, 3:4] * weight
    a = out[:, 3:4]
    out[:, :3] = np.where(a > 1e-6, out[:, :3] / np.maximum(a, 1e-6), 0.0)
    return out


def _evaluate(stack, uvs, cache, n):
    """Linear rgb (n, 3) of stack, with uvs: {uv map key: (n, 2)}."""
    color = None
    for i, layer in enumerate(stack):
        if layer["kind"] == "COLOR":
            rgb = np.broadcast_to(np.array(layer["color"], dtype=np.float32), (n, 3))
            alpha = np.ones((n, 1), dtype=np.float32)
        else:
            sample = _sample(_texels(layer["image"], cache), uvs[layer["uv"]],
                             layer["extension"], layer["closest"])
            rgb, alpha = _to_linear(layer["image"], sample[:, :3]), sample[:, 3:4]
        if i == 0:
            color = np.array(rgb, dtype=np.float32)
            continue
        if layer["factor"] == "ALPHA":
            fac = alpha
        else:
            fac = np.float32(min(max(layer["factor"], 0.0), 1.0))
        if layer["blend"] == "MULTIPLY":
            color = color * (1 - fac) + color * rgb * fac
        else:
            color = color * (1 - fac) + rgb * fac
    return color


# ---------------------------------------------------------------------------
# Mesh

def _mesh_arrays(obj):
    me = obj.data
    me.calc_loop_triangles()
    nt = len(me.loop_triangles)
    tri_loops = np.empty(nt * 3, dtype=np.int32)
    tri_verts = np.empty(nt * 3, dtype=np.int32)
    tri_face = np.empty(nt, dtype=np.int32)
    me.loop_triangles.foreach_get("loops", tri_loops)
    me.loop_triangles.foreach_get("vertices", tri_verts)
    me.loop_triangles.foreach_get("polygon_index", tri_face)
    nf = len(me.polygons)
    face_mat = np.zeros(nf, dtype=np.int32)
    me.polygons.foreach_get("material_index", face_mat)
    face_mat = face_mat.astype(np.int64)
    co = np.empty(len(me.vertices) * 3, dtype=np.float64)
    me.vertices.foreach_get("co", co)
    mw = np.array(obj.matrix_world, dtype=np.float64)
    world = co.reshape(-1, 3) @ mw[:3, :3].T + mw[:3, 3]
    return (tri_loops.astype(np.int64).reshape(-1, 3), world[tri_verts.reshape(-1, 3)],
            tri_face.astype(np.int64), face_mat)


def _uv_array(me, name):
    """Loop UVs (n, 2) of UV map name, or of the render UV map for None."""
    layer = None
    if name is None:
        layer = next((uv for uv in me.uv_layers if uv.active_render), None)
    else:
        layer = me.uv_layers.get(name)
    if layer is None:
        return np.zeros((len(me.loops), 2), dtype=np.float64)
    data = np.empty(len(me.loops) * 2, dtype=np.float32)
    layer.data.foreach_get("uv", data)
    return data.reshape(-1, 2).astype(np.float64)


def _tri_area(p):
    a = p[:, 1] - p[:, 0]
    b = p[:, 2] - p[:, 0]
    if p.shape[-1] == 2:
        return np.abs(a[:, 0] * b[:, 1] - a[:, 1] * b[:, 0]) / 2
    return np.linalg.norm(np.cross(a, b), axis=1) / 2


# ---------------------------------------------------------------------------
# Rasterizing

def _raster(tri_px, w, h):
    """Texels whose centres lie in each triangle.

    tri_px: (n, 3, 2) corners in texel units. Returns (texel y, texel x,
    triangle index, barycentric (m, 3)); a texel on a shared edge goes to one
    of its triangles.
    """
    ys, xs, ts, bs = [], [], [], []
    if not len(tri_px):
        return (np.zeros(0, np.int64),) * 3 + (np.zeros((0, 3)),)
    lo = np.ceil(tri_px.min(axis=1) - 0.5).astype(np.int64)
    hi = np.floor(tri_px.max(axis=1) - 0.5).astype(np.int64)
    lo = np.maximum(lo, 0)
    hi = np.minimum(hi, (w - 1, h - 1))
    span = np.maximum(hi - lo + 1, 0)
    size = span.max(axis=1)
    a, b, c = tri_px[:, 0], tri_px[:, 1], tri_px[:, 2]
    den = (b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (b[:, 1] - a[:, 1]) * (c[:, 0] - a[:, 0])
    ok = (size > 0) & (np.abs(den) > 1e-12)
    bucket = np.where(size <= 1, 1, 2 ** np.ceil(np.log2(np.maximum(size, 1))).astype(np.int64))

    def emit(idx, gx, gy):
        # gx, gy: (k, sy, sx) texel indices for triangles idx (k,)
        px = gx + 0.5
        py = gy + 0.5
        A, B, C, D = (v[idx][:, None, None] for v in (a, b, c, den[:, None]))
        D = D[..., 0]
        wa = ((B[..., 0] - px) * (C[..., 1] - py) - (B[..., 1] - py) * (C[..., 0] - px)) / D
        wb = ((C[..., 0] - px) * (A[..., 1] - py) - (C[..., 1] - py) * (A[..., 0] - px)) / D
        wc = 1.0 - wa - wb
        eps = -1e-7
        inside = (wa >= eps) & (wb >= eps) & (wc >= eps) & (gx < w) & (gy < h)
        inside &= (gx <= hi[idx, 0][:, None, None]) & (gy <= hi[idx, 1][:, None, None])
        k = np.nonzero(inside)
        ys.append(gy[k])
        xs.append(gx[k])
        ts.append(idx[k[0]])
        bs.append(np.stack([wa[k], wb[k], wc[k]], axis=1))

    for s in np.unique(bucket[ok]):
        members = np.flatnonzero(ok & (bucket == s))
        if s <= 256:
            per = max(1, CHUNK // int(s * s))
            off = np.arange(s)
            for start in range(0, len(members), per):
                idx = members[start:start + per]
                gx = lo[idx, 0][:, None, None] + off[None, None, :]
                gy = lo[idx, 1][:, None, None] + off[None, :, None]
                gx, gy = np.broadcast_arrays(gx, gy)
                emit(idx, gx, gy)
        else:  # big triangles: one at a time, in strips of rows
            for t in members:
                sx, sy = span[t]
                rows = max(1, CHUNK // int(sx))
                for r0 in range(0, sy, rows):
                    ry = np.arange(lo[t, 1] + r0, lo[t, 1] + min(sy, r0 + rows))
                    rx = np.arange(lo[t, 0], lo[t, 0] + sx)
                    gx, gy = np.meshgrid(rx, ry)
                    emit(np.array([t]), gx[None], gy[None])
    return (np.concatenate(ys), np.concatenate(xs), np.concatenate(ts),
            np.concatenate(bs))


def _dilate(rgb, filled, steps):
    """Spread island colors into empty texels next to them, steps times.

    Returns (rgb, filled mask)."""
    h, w = filled.shape
    for _ in range(steps):
        if filled.all():
            break
        acc = np.zeros_like(rgb)
        cnt = np.zeros((h, w), dtype=np.float32)
        for dy, dx in ((0, 1), (0, -1), (1, 0), (-1, 0), (1, 1), (1, -1), (-1, 1), (-1, -1)):
            src = np.zeros((h, w), dtype=bool)
            moved = np.zeros_like(rgb)
            ys = slice(max(dy, 0), h + min(dy, 0))
            yd = slice(max(-dy, 0), h + min(-dy, 0))
            xs = slice(max(dx, 0), w + min(dx, 0))
            xd = slice(max(-dx, 0), w + min(-dx, 0))
            src[yd, xd] = filled[ys, xs]
            moved[yd, xd] = rgb[ys, xs]
            acc += moved * src[..., None]
            cnt += src
        new = (~filled) & (cnt > 0)
        rgb[new] = acc[new] / cnt[new][:, None]
        filled = filled | new
    return rgb, filled


def _uv_islands(tris, loop_uv, tri_loops, limit=256):
    """tris split into groups connected in UV space (sharing a corner's UV).

    Each group gets its own rectangle in the atlas, so the unused space between a
    texture's islands (e.g. an earlier flattened image's) isn't copied along. More
    than limit groups stay one group, so a mesh with an island per face doesn't
    get thousands of padded rectangles.
    """
    if len(tris) < 2:
        return [tris]
    corner = np.round(loop_uv[tri_loops[tris]].reshape(-1, 2), 6)
    _, point = np.unique(corner, axis=0, return_inverse=True)
    point = point.ravel().reshape(-1, 3)
    parent = np.arange(point.max() + 1)
    edges = np.concatenate([point[:, [0, 1]], point[:, [1, 2]]])
    while True:
        a, b = parent[edges[:, 0]], parent[edges[:, 1]]
        lo, hi = np.minimum(a, b), np.maximum(a, b)
        if (lo == hi).all():
            break
        np.minimum.at(parent, hi, lo)
        while True:  # pointer jumping
            nxt = parent[parent]
            if (nxt == parent).all():
                break
            parent = nxt
    label = parent[point[:, 0]]
    groups, inverse = np.unique(label, return_inverse=True)
    if len(groups) > limit:
        return [tris]
    order = np.argsort(inverse.ravel(), kind="stable")
    bounds = np.searchsorted(inverse.ravel()[order], np.arange(1, len(groups)))
    return np.split(tris[order], bounds)


def _merge_overlapping(islands):
    """Islands of one material and layout whose rectangles overlap become one."""
    out = []
    for isl in islands:
        isl = dict(isl)
        merged = True
        while merged:
            merged = False
            for k, other in enumerate(out):
                if other["stack"] is not isl["stack"] or other["layout"] is not isl["layout"]:
                    continue
                lo = np.maximum(isl["lmin"], other["lmin"])
                hi = np.minimum(isl["lmin"] + isl["extent"], other["lmin"] + other["extent"])
                if (hi > lo).all():
                    del out[k]
                    top = np.maximum(isl["lmin"] + isl["extent"], other["lmin"] + other["extent"])
                    isl["lmin"] = np.minimum(isl["lmin"], other["lmin"])
                    isl["extent"] = top - isl["lmin"]
                    isl["tris"] = np.concatenate([isl["tris"], other["tris"]])
                    merged = True
                    break
        out.append(isl)
    return out


# ---------------------------------------------------------------------------
# Packing

def _pack(sizes):
    """Shelf-pack (w, h) rectangles. Returns (positions, atlas w, atlas h)."""
    if not sizes:
        return [], SWATCH, SWATCH
    area = sum(w * h for w, h in sizes)
    width = max(max(w for w, _ in sizes), int(math.ceil(math.sqrt(area) * 1.1)))
    width = (width + 3) // 4 * 4
    order = sorted(range(len(sizes)), key=lambda i: (-sizes[i][1], -sizes[i][0]))
    pos = [None] * len(sizes)
    x = y = shelf = 0
    for i in order:
        w, h = sizes[i]
        if x + w > width:
            x, y, shelf = 0, y + shelf, 0
        pos[i] = (x, y)
        x += w
        shelf = max(shelf, h)
    height = (y + shelf + 3) // 4 * 4
    return pos, width, height


# ---------------------------------------------------------------------------
# Flattening

def flatten_object(obj, name=None, uv_map="Flattened", remove_layer_uvs=True,
                   max_side=MAX_SIDE, max_pixels=MAX_PIXELS):
    """Bake obj's materials into one packed image, one UV map and one material.

    The new material copies the Principled settings of the material on most
    faces, with the image as its Base Color. Every face gets it. UV maps read
    only by texture layers are removed (remove_layer_uvs); others are kept.
    Old materials are left to the caller (returned in old_materials).
    Works in Object Mode. Raises FlattenError, changing nothing, when a
    material can't be read or the mesh has no faces.
    """
    if obj is None or obj.type != "MESH":
        raise FlattenError("not a mesh object")
    if obj.mode != "OBJECT":
        raise FlattenError("switch to Object Mode first")
    me = obj.data
    if not len(me.polygons):
        raise FlattenError(f"{obj.name} has no faces")
    name = name or f"{obj.name} Flattened"
    warnings = []
    mats = [slot.material for slot in obj.material_slots] or [None]
    stacks = [layer_stack(m) for m in mats]  # raises before anything changes

    tri_loops, tri_world, tri_face, face_mat = _mesh_arrays(obj)
    face_mat = np.clip(face_mat, 0, len(mats) - 1)
    tri_mat = face_mat[tri_face]
    nl = len(me.loops)
    uv_cache = {}

    def uvs(key):
        if key not in uv_cache:
            uv_cache[key] = _uv_array(me, key)
        return uv_cache[key]

    world_area = _tri_area(tri_world)
    images = {}
    islands = []  # dicts: tris, stack, layout (layer), lmin, extent, wh
    swatches = {}  # 8-bit color -> list of loop index arrays
    swatch_color = {}

    def add_swatch(rgb, loops):
        key = tuple(np.round(_linear_to_srgb(rgb) * 255).astype(int))
        swatches.setdefault(key, []).append(loops)
        swatch_color[key] = rgb

    for mi, stack in enumerate(stacks):
        tris = np.flatnonzero(tri_mat == mi)
        if not len(tris):
            continue
        textured = [layer for layer in stack if layer["kind"] == "IMAGE"]
        if not textured:
            add_swatch(_evaluate(stack, {}, images, 1)[0], tri_loops[tris].ravel())
            continue
        # Each triangle is laid out in the sharpest texture that maps it to an area. One
        # whose every texture maps it to a point (e.g. a face that was a plain-color swatch
        # in an earlier Flatten) can't be rasterized: it shows one color, so it gets a swatch.
        left, choices = tris, list(textured)
        while len(left) and choices:
            best, best_density, best_ok = None, -1.0, None
            for layer in choices:
                w, h = layer["image"].size
                uv_area = _tri_area(uvs(layer["uv"])[tri_loops[left]] * (w, h))
                ok = uv_area > 1e-9
                if not ok.any():
                    continue
                density = math.sqrt(uv_area[ok].sum() / max(world_area[left[ok]].sum(), 1e-12))
                if density > best_density:
                    best, best_density, best_ok = layer, density, ok
            if best is None:
                break
            islands += [{"tris": part, "stack": stack, "layout": best}
                        for part in _uv_islands(left[best_ok], uvs(best["uv"]), tri_loops)]
            left = left[~best_ok]
            choices.remove(best)
        if len(left):
            loops = tri_loops[left]
            needed = {layer["uv"] for layer in textured}
            at = {k: uvs(k)[loops].mean(axis=1) for k in needed}
            colors = _evaluate(stack, at, images, len(left))
            keys = np.round(_linear_to_srgb(colors) * 255).astype(np.int64)
            _, first, inverse = np.unique(keys, axis=0, return_index=True, return_inverse=True)
            for j, i in enumerate(first):
                add_swatch(colors[i], loops[inverse.ravel() == j].ravel())

    # Island extents in the layout texture's texels.
    for isl in islands:
        img = isl["layout"]["image"]
        w, h = img.size
        uv = uvs(isl["layout"]["uv"])[tri_loops[isl["tris"]]].reshape(-1, 2)
        px = uv * (w, h)
        isl["lmin"] = np.floor(px.min(axis=0)).astype(np.int64) - PADDING
        lmax = np.ceil(px.max(axis=0)).astype(np.int64) + PADDING
        isl["extent"] = np.maximum(lmax - isl["lmin"], 1)
        isl["wh"] = np.array((w, h), dtype=np.float64)
    islands = _merge_overlapping(islands)

    scale = 1.0
    while True:
        sizes = [tuple(int(v) for v in np.maximum(np.ceil(i["extent"] * scale), 1))
                 for i in islands] + [(SWATCH, SWATCH)] * len(swatches)
        pos, aw, ah = _pack(sizes)
        if max(aw, ah) <= max_side and aw * ah <= max_pixels:
            break
        scale *= 0.9 * min(1.0, max_side / max(aw, ah), math.sqrt(max_pixels / (aw * ah)))
    if scale < 1.0:
        warnings.append(f"the flattened image would be too large: textures scaled to "
                        f"{scale:.0%} of their resolution")

    rgb = np.zeros((ah, aw, 3), dtype=np.float32)
    used = np.zeros((ah, aw), dtype=bool)
    new_uv = np.zeros((nl, 2), dtype=np.float64)
    for isl, (ox, oy), size in zip(islands, pos, sizes):
        iw, ih = size
        lay = isl["layout"]
        loops = tri_loops[isl["tris"]]  # (n, 3)
        layout_uv = uvs(lay["uv"])[loops]  # (n, 3, 2)
        local = (layout_uv * isl["wh"] - isl["lmin"]) * scale  # island texels
        new_uv[loops.ravel()] = ((local + (ox, oy)) / (aw, ah)).reshape(-1, 2)
        if len(isl["stack"]) == 1 and scale == 1.0:
            # A texture alone: copy its texels, neighbours included, so filtering
            # across the island's edges matches the original.
            src = _texels(lay["image"], images)
            th, tw = src.shape[:2]
            yy = isl["lmin"][1] + np.arange(ih)
            xx = isl["lmin"][0] + np.arange(iw)
            if lay["extension"] in {"REPEAT", "MIRROR"}:
                yy, xx = yy % th, xx % tw
            else:
                yy, xx = np.clip(yy, 0, th - 1), np.clip(xx, 0, tw - 1)
            rgb[oy:oy + ih, ox:ox + iw] = _to_linear(lay["image"], src[yy][:, xx, :3])
            used[oy:oy + ih, ox:ox + iw] = True
            continue
        ys, xs, ts, bary = _raster(local, iw, ih)
        tile = np.zeros((ih, iw, 3), dtype=np.float32)
        filled = np.zeros((ih, iw), dtype=bool)
        if len(ts):
            corner = loops[ts]  # (m, 3)
            needed = {layer["uv"] for layer in isl["stack"] if layer["kind"] == "IMAGE"}
            at = {k: np.einsum("mk,mkj->mj", bary, uvs(k)[corner]) for k in needed}
            tile[ys, xs] = _evaluate(isl["stack"], at, images, len(ts))
            filled[ys, xs] = True
        tile, filled = _dilate(tile, filled, PADDING + 1)
        rgb[oy:oy + ih, ox:ox + iw][filled] = tile[filled]
        used[oy:oy + ih, ox:ox + iw] |= filled
    for (key, groups), (ox, oy) in zip(swatches.items(), pos[len(islands):]):
        rgb[oy:oy + SWATCH, ox:ox + SWATCH] = swatch_color[key]
        used[oy:oy + SWATCH, ox:ox + SWATCH] = True
        centre = ((ox + SWATCH / 2) / aw, (oy + SWATCH / 2) / ah)
        for loops in groups:
            new_uv[loops] = centre
    # Texels no face reads: the average color rather than black, so the image looks clean
    # in an image editor and nothing dark can bleed in through a reader's mipmaps.
    if used.any() and not used.all():
        rgb[~used] = rgb[used].mean(axis=0)

    old = [m for m in mats if m is not None]
    layer_uvs = {x["uv"] for st in stacks for x in st[1:] if x["kind"] == "IMAGE"}
    base_uvs = {x["uv"] for st in stacks for x in st[:1] if x["kind"] == "IMAGE"}
    drop = set()
    if remove_layer_uvs:
        users = _uv_maps_read_elsewhere(me, old)
        drop = {k for k in layer_uvs - base_uvs - {None} if k in me.uv_layers and k not in users}
    if uv_map in me.uv_layers:
        drop.add(uv_map)
    if len(me.uv_layers) - len(drop) >= 8:
        raise FlattenError("the mesh has 8 UV maps, Blender's limit: remove one first")

    # Everything is computed: now change the object.
    img = bpy.data.images.new(name, aw, ah, alpha=False)
    out = np.ones((ah, aw, 4), dtype=np.float32)
    out[..., :3] = _linear_to_srgb(rgb)
    img.pixels.foreach_set(out.ravel())
    img.pack()

    counts = np.bincount(face_mat, minlength=len(mats))
    template = mats[int(np.argmax(counts))]
    mat = _flat_material(name, template, img)

    me.materials.clear()
    me.materials.append(mat)
    for slot in obj.material_slots:
        if slot.link == "OBJECT":
            slot.material = mat
    me.polygons.foreach_set("material_index", np.zeros(len(me.polygons), dtype=np.int32))
    for key in drop:
        me.uv_layers.remove(me.uv_layers[key])
    layer = me.uv_layers.new(name=uv_map)
    layer.data.foreach_set("uv", new_uv.astype(np.float32).ravel())
    me.uv_layers.active = layer
    layer.active_render = True
    me.update()
    return FlattenResult(img, mat, uv_map, old, warnings)


def _uv_maps_read_elsewhere(me, old):
    """UV map names read by materials of other objects that use this mesh's maps."""
    names = set()
    for ob in bpy.data.objects:
        if ob.type != "MESH" or ob.data == me:
            continue
        for slot in ob.material_slots:
            if slot.material in old and slot.material.node_tree:
                names |= {n.uv_map for n in slot.material.node_tree.nodes if n.type == "UVMAP"}
    return names


def _flat_material(name, template, img):
    # No UV Map node: the texture reads the render UV map, which is the flattened
    # one. A 3MF importer that reuses this material for a re-imported copy (whose
    # only UV map has another name) then still shows it.
    mat = bpy.data.materials.new(name)
    if not mat.node_tree:
        mat.use_nodes = True
    nt = mat.node_tree
    bsdf = next(n for n in nt.nodes if n.type == "BSDF_PRINCIPLED")
    src = _principled(template)
    if src is not None:
        for inp in src.inputs:
            dst = bsdf.inputs.get(inp.identifier) or bsdf.inputs.get(inp.name)
            if (dst is None or inp.is_linked or not hasattr(inp, "default_value")
                    or inp.name == "Base Color"):
                continue
            try:
                dst.default_value = inp.default_value
            except (TypeError, ValueError, AttributeError):
                pass
    tex = nt.nodes.new("ShaderNodeTexImage")
    tex.image = img
    tex.extension = "EXTEND"
    tex.location = bsdf.location + type(bsdf.location)((-320, 0))
    nt.links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
    return mat
