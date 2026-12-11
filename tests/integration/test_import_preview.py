"""
Integration tests for the import dialog's size readout (``import_3mf.preview``).
"""

import time
import unittest
import zipfile

from test_base import Blender3mfTestCase, get_temp_test_dir

from io_mesh_3mf.import_3mf import preview

CORE = "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"
PROD = "http://schemas.microsoft.com/3dmanufacturing/production/2015/06"


def _write(path, documents):
    with zipfile.ZipFile(path, "w") as archive:
        for name, text in documents.items():
            archive.writestr(name, text)


class BuildSizeTests(Blender3mfTestCase):
    """The size shows for files whose objects live in other model files, or list coordinates in another order."""

    def test_objects_in_another_model_file(self):
        path = get_temp_test_dir() / "multi_file.3mf"
        part = (f'<model unit="millimeter" xmlns="{CORE}"><resources><object id="1"><mesh><vertices>'
                '<vertex x="0" y="0" z="0"/><vertex x="10" y="20" z="30"/></vertices>'
                '<triangles/></mesh></object></resources><build/></model>')
        root = (f'<model unit="millimeter" xmlns="{CORE}" xmlns:p="{PROD}"><resources><object id="2"><components>'
                '<component p:path="/3D/Objects/part.model" objectid="1" transform="2 0 0 0 1 0 0 0 1 5 0 0"/>'
                '</components></object></resources><build><item objectid="2"/></build></model>')
        _write(path, {"3D/3dmodel.model": root, "3D/Objects/part.model": part})
        size, unit = preview.build_size(str(path))
        self.assertEqual(unit, "millimeter")
        self.assertEqual([round(v, 6) for v in size], [20, 20, 30])

    def test_coordinates_in_another_order(self):
        path = get_temp_test_dir() / "zxy.3mf"
        root = (f'<model unit="centimeter" xmlns="{CORE}"><resources><object id="1"><mesh><vertices>'
                '<vertex z="0" x="0" y="0"/><vertex z="3" x="1" y="2"/></vertices><triangles/></mesh></object>'
                '</resources><build><item objectid="1"/></build></model>')
        _write(path, {"3D/3dmodel.model": root})
        size, unit = preview.build_size(str(path))
        self.assertEqual([round(v, 6) for v in size], [10, 20, 30])

    def test_large_file_is_read_in_the_background(self):
        path = get_temp_test_dir() / "large.3mf"
        root = (f'<model unit="millimeter" xmlns="{CORE}"><resources><object id="1"><mesh><vertices>'
                '<vertex x="0" y="0" z="0"/><vertex x="1" y="2" z="3"/></vertices><triangles/></mesh></object>'
                '</resources><build><item objectid="1"/></build></model>')
        _write(path, {"3D/3dmodel.model": root})
        old = preview.INSTANT_PREVIEW_BYTES
        preview.INSTANT_PREVIEW_BYTES = 10
        try:
            first = preview.build_size(str(path))
            deadline = time.time() + 10
            while preview.size_pending(str(path)) and time.time() < deadline:
                time.sleep(0.01)
            self.assertIsNone(first, "A large file isn't read while the dialog draws")
            self.assertEqual([round(v, 6) for v in preview.build_size(str(path))[0]], [1, 2, 3])
        finally:
            preview.INSTANT_PREVIEW_BYTES = old


if __name__ == "__main__":
    unittest.main()
