# Blender add-on to import and export 3MF files.
# Copyright (C) 2026 Calvin Young
# This add-on is free software: you can redistribute it and/or modify it under the terms of the GNU General
# Public License as published by the Free Software Foundation, either version 2 of the License, or (at your
# option) any later version.
# This add-on is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; without even the
# implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU General Public License
# for more details.
# You should have received a copy of the GNU General Public License along with this program. If not, see
# <https://www.gnu.org/licenses/>.

"""
A quick look at a 3MF file before importing it: the size of its build, so the
import dialog can show it and flag a wrong unit.

Small files are read at once. Larger ones (up to MAX_PREVIEW_BYTES of model XML)
are read in a background thread, so the dialog stays responsive and shows the
size when it is known. Objects in other model files (the Production
extension's ``p:path``, as slicer projects write them) are followed.
"""

import os
import re
import threading
import zipfile
from typing import Dict, Optional, Tuple

import numpy as np

from ..common.constants import MODEL_DEFAULT_UNIT
from ..common.units import threemf_to_metre

__all__ = ["build_size", "size_pending"]

INSTANT_PREVIEW_BYTES = 50 * 1024 * 1024  # Read at once below this much model XML.
MAX_PREVIEW_BYTES = 4 * 1024 * 1024 * 1024  # Not read at all above this.

_OBJECT = re.compile(rb"<(?:\w+:)?object\b([^>]*)>(.*?)</(?:\w+:)?object>", re.S)
_ID = re.compile(rb'\bid="(\d+)"')
_VERTEX = re.compile(rb'<(?:\w+:)?vertex\b([^>]*)/?>')
_COORD = re.compile(rb'\b([xyz])="([^"]+)"')
_COMPONENT = re.compile(rb'<(?:\w+:)?component\b([^>]*)/?>')
_ITEM = re.compile(rb'<(?:\w+:)?item\b([^>]*)/?>')
_OBJECTID = re.compile(rb'\bobjectid="(\d+)"')
_PATH = re.compile(rb'\b\w+:path="([^"]+)"')
_TRANSFORM = re.compile(rb'\btransform="([^"]+)"')
_UNIT = re.compile(rb'<(?:\w+:)?model\b[^>]*\bunit="([^"]+)"')

_Size = Optional[Tuple[Tuple[float, float, float], str]]
_cache: Dict[Tuple[str, float], _Size] = {}
_pending: Dict[Tuple[str, float], threading.Thread] = {}


def _matrix(attributes: bytes) -> np.ndarray:
    """A transform attribute as a 4x3 array (rows: x, y, z axes, then translation)."""
    match = _TRANSFORM.search(attributes)
    if not match:
        return np.vstack([np.eye(3), np.zeros(3)])
    return np.array(match.group(1).split(), dtype=np.float64).reshape(4, 3)


def _corners(low: np.ndarray, high: np.ndarray) -> np.ndarray:
    return np.array([[x, y, z] for x in (low[0], high[0]) for y in (low[1], high[1]) for z in (low[2], high[2])])


def _vertex_box(body: bytes):
    """The low and high corners of an object's vertices, in any attribute order, or None."""
    coords = {b"x": [], b"y": [], b"z": []}
    simple = re.findall(rb'<(?:\w+:)?vertex\s+x="([^"]+)"\s+y="([^"]+)"\s+z="([^"]+)"', body)
    if simple and len(simple) == body.count(b"vertex "):  # Every vertex in the usual x, y, z order.
        array = np.array(simple, dtype=np.float64)
        return array.min(axis=0), array.max(axis=0)
    for attributes in _VERTEX.findall(body):  # Another attribute order: slower.
        for axis, value in _COORD.findall(attributes):
            coords[axis].append(value)
    if not coords[b"x"] or not (len(coords[b"x"]) == len(coords[b"y"]) == len(coords[b"z"])):
        return None
    array = np.array([coords[b"x"], coords[b"y"], coords[b"z"]], dtype=np.float64).T
    return array.min(axis=0), array.max(axis=0)


def _part_name(name: str) -> str:
    return "/" + name.lstrip("/")


def _read_size(path: str) -> _Size:
    with zipfile.ZipFile(path) as archive:
        names = [n for n in archive.namelist() if n.lower().endswith(".model")]
        if not names:
            return None
        root_name = "3D/3dmodel.model" if "3D/3dmodel.model" in names else names[0]
        if sum(archive.getinfo(n).file_size for n in names) > MAX_PREVIEW_BYTES:
            return None
        documents = {_part_name(n): archive.read(n) for n in names}
    root_key = _part_name(root_name)

    boxes = {}  # (model file, object ID): (low, high) in the object's own coordinates.
    composed = {}  # (model file, object ID): [((model file, child ID), transform)].
    for document, data in documents.items():
        for attributes, body in _OBJECT.findall(data):
            object_id = _ID.search(attributes)
            if not object_id:
                continue
            key = (document, object_id.group(1))
            box = _vertex_box(body)
            if box is not None:
                boxes[key] = box
            children = []
            for component in _COMPONENT.findall(body):
                child_id = _OBJECTID.search(component)
                if child_id:
                    child_path = _PATH.search(component)
                    child_document = _part_name(child_path.group(1).decode()) if child_path else document
                    children.append(((child_document, child_id.group(1)), _matrix(component)))
            if children:
                composed[key] = children

    def points(key, matrix, depth=0):
        result = []
        if key in boxes:
            result.append(_corners(*boxes[key]) @ matrix[:3] + matrix[3])
        if depth < 16:
            for child_key, child in composed.get(key, []):
                combined = np.vstack([child[:3] @ matrix[:3], child[3] @ matrix[:3] + matrix[3]])
                result.extend(points(child_key, combined, depth + 1))
        return result

    data = documents[root_key]
    placed = []
    for attributes in _ITEM.findall(data):
        object_id = _OBJECTID.search(attributes)
        if object_id:
            item_path = _PATH.search(attributes)
            document = _part_name(item_path.group(1).decode()) if item_path else root_key
            placed.extend(points((document, object_id.group(1)), _matrix(attributes)))
    if not placed:
        return None
    every = np.vstack(placed)
    unit = _UNIT.search(data)
    unit = unit.group(1).decode() if unit else MODEL_DEFAULT_UNIT
    if unit not in threemf_to_metre:
        return None
    to_mm = threemf_to_metre[unit] / 0.001
    size = tuple(float(v) * to_mm for v in every.max(axis=0) - every.min(axis=0))
    return size, unit


def _read_into_cache(key) -> None:
    try:
        _cache[key] = _read_size(key[0])
    except (OSError, zipfile.BadZipFile, ValueError, KeyError):
        _cache[key] = None
    _pending.pop(key, None)


def _model_bytes(path: str) -> int:
    with zipfile.ZipFile(path) as archive:
        return sum(i.file_size for i in archive.infolist() if i.filename.lower().endswith(".model"))


def build_size(path: str) -> _Size:
    """The build's width, depth and height in mm and the file's unit, or None if unknown or not read yet.

    Cached per file and modification time, since the dialog redraws often. A large
    file is read in the background: see size_pending().
    """
    try:
        key = (path, os.path.getmtime(path))
    except OSError:
        return None
    if key in _cache:
        return _cache[key]
    if key in _pending:
        return None
    try:
        large = _model_bytes(path) > INSTANT_PREVIEW_BYTES
    except (OSError, zipfile.BadZipFile):
        _cache[key] = None
        return None
    if not large:
        _read_into_cache(key)
        return _cache[key]
    thread = threading.Thread(target=_read_into_cache, args=(key,), daemon=True)
    _pending[key] = thread
    thread.start()
    return None


def size_pending(path: str) -> bool:
    """Whether the size of *path* is still being read in the background."""
    try:
        return (path, os.path.getmtime(path)) in _pending
    except OSError:
        return False
