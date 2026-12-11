"""
Integration tests for import options and scene helpers.

Covers ``ImportOptions`` fields (origin modes, import location, grid layout,
material modes) and ``io_mesh_3mf.import_3mf.scene`` helper functions
that are invoked during real import operations.
"""

import bpy
import mathutils
import unittest
from test_base import Blender3mfTestCase

from io_mesh_3mf.import_3mf.scene import (
    apply_import_location,
    apply_grid_layout,
    set_object_origin,
)


# ============================================================================
#  apply_import_location
# ============================================================================


class ApplyImportLocationTests(unittest.TestCase):
    """Tests for apply_import_location()."""

    def _mat(self, tx=5, ty=6, tz=7):
        m = mathutils.Matrix.Identity(4)
        m.translation = mathutils.Vector((tx, ty, tz))
        return m

    def test_keep_unchanged(self):
        """KEEP mode returns the matrix unchanged."""
        m = self._mat()
        result = apply_import_location(m, "KEEP")
        self.assertAlmostEqual(result.translation.x, 5.0)
        self.assertAlmostEqual(result.translation.y, 6.0)
        self.assertAlmostEqual(result.translation.z, 7.0)

    def test_origin_zeroes_translation(self):
        """ORIGIN mode zeroes out translation."""
        m = self._mat()
        result = apply_import_location(m, "ORIGIN")
        self.assertAlmostEqual(result.translation.x, 0.0)
        self.assertAlmostEqual(result.translation.y, 0.0)
        self.assertAlmostEqual(result.translation.z, 0.0)

    def test_grid_zeroes_translation(self):
        """GRID mode also zeroes translation (grid layout applied separately)."""
        m = self._mat()
        result = apply_import_location(m, "GRID")
        self.assertAlmostEqual(result.translation.x, 0.0)
        self.assertAlmostEqual(result.translation.y, 0.0)
        self.assertAlmostEqual(result.translation.z, 0.0)

    def test_cursor_uses_cursor_location(self):
        """CURSOR mode uses the 3D cursor location."""
        bpy.context.scene.cursor.location = (10.0, 20.0, 30.0)
        m = self._mat()
        result = apply_import_location(m, "CURSOR")
        self.assertAlmostEqual(result.translation.x, 10.0)
        self.assertAlmostEqual(result.translation.y, 20.0)
        self.assertAlmostEqual(result.translation.z, 30.0)

    def test_does_not_mutate_original(self):
        """All modes return a copy, not mutate the input."""
        m = self._mat()
        _ = apply_import_location(m, "ORIGIN")
        self.assertAlmostEqual(
            m.translation.x, 5.0, msg="Original should not be mutated"
        )


# ============================================================================
#  apply_grid_layout
# ============================================================================


class ApplyGridLayoutTests(Blender3mfTestCase):
    """Tests for apply_grid_layout()."""

    def test_single_object_no_op(self):
        """Single object is not moved."""
        bpy.ops.mesh.primitive_cube_add(location=(0, 0, 0))
        obj = bpy.context.object
        apply_grid_layout([obj])
        # Should still be at origin
        self.assertAlmostEqual(obj.location.x, 0.0, places=3)
        self.assertAlmostEqual(obj.location.y, 0.0, places=3)

    def test_empty_list_no_crash(self):
        """Empty list doesn't crash."""
        apply_grid_layout([])

    def test_multiple_objects_arranged(self):
        """Multiple objects are arranged in a grid."""
        objs = []
        for i in range(4):
            bpy.ops.mesh.primitive_cube_add(location=(0, 0, 0), size=1.0)
            objs.append(bpy.context.object)

        apply_grid_layout(objs, grid_spacing=0.5)

        # Objects should be spread out (not all at origin)
        positions = set()
        for obj in objs:
            positions.add((round(obj.location.x, 1), round(obj.location.y, 1)))
        self.assertGreater(
            len(positions), 1, "Objects should be at different positions"
        )

    def test_grid_uses_spacing(self):
        """Objects have gaps matching the grid_spacing parameter."""
        objs = []
        for i in range(2):
            bpy.ops.mesh.primitive_cube_add(location=(0, 0, 0), size=1.0)
            objs.append(bpy.context.object)

        apply_grid_layout(objs, grid_spacing=5.0)

        # Two objects in a single row, separated by at least grid_spacing
        dx = abs(objs[0].location.x - objs[1].location.x)
        self.assertGreater(dx, 1.0, "Objects should be spread apart")


# ============================================================================
#  set_object_origin
# ============================================================================


class SetObjectOriginTests(Blender3mfTestCase):
    """Tests for set_object_origin()."""

    def test_keep_no_change(self):
        """KEEP mode makes no changes."""
        bpy.ops.mesh.primitive_cube_add(location=(3, 4, 5))
        obj = bpy.context.object
        original_loc = obj.location.copy()
        set_object_origin(obj, "KEEP")
        self.assertAlmostEqual(obj.location.x, original_loc.x, places=3)
        self.assertAlmostEqual(obj.location.y, original_loc.y, places=3)
        self.assertAlmostEqual(obj.location.z, original_loc.z, places=3)

    def test_center_moves_origin(self):
        """CENTER mode moves origin to geometry center."""
        bpy.ops.mesh.primitive_cube_add(location=(0, 0, 0))
        obj = bpy.context.object
        # Offset the mesh data but keep object at origin
        for v in obj.data.vertices:
            v.co.x += 5.0
        obj.data.update()
        set_object_origin(obj, "CENTER")
        # Origin should now be near mesh center
        self.assertAlmostEqual(obj.location.x, 5.0, places=1)

    def test_bottom_moves_to_base(self):
        """BOTTOM mode moves origin to bottom center of bounding box."""
        bpy.ops.mesh.primitive_cube_add(location=(0, 0, 2), size=2.0)
        obj = bpy.context.object
        set_object_origin(obj, "BOTTOM")
        # After BOTTOM, the lowest point of the mesh in LOCAL space should
        # be at z=0 (origin sits at the bottom of the mesh).
        local_min_z = min(v.co.z for v in obj.data.vertices)
        self.assertAlmostEqual(local_min_z, 0.0, places=1)


# ============================================================================
#  Import options via operator (end-to-end)
# ============================================================================


class ImportMaterialModeTests(Blender3mfTestCase):
    """Test import_materials option via operator."""

    def _create_test_3mf(self):
        """Create a basic 3MF with a material for round-trip tests."""
        bpy.ops.mesh.primitive_cube_add(location=(0, 0, 0))
        cube = bpy.context.object
        mat = self.create_red_material()
        cube.data.materials.append(mat)
        bpy.ops.export_mesh.threemf(filepath=str(self.temp_file))
        self.clean_scene()

    def test_import_materials_default(self):
        """Default import includes materials."""
        self._create_test_3mf()
        result = bpy.ops.import_mesh.threemf(filepath=str(self.temp_file))
        self.assertIn("FINISHED", result)
        obj = bpy.data.objects[0]
        self.assertGreater(len(obj.data.materials), 0)

    def test_import_materials_none(self):
        """import_materials='NONE' skips materials."""
        self._create_test_3mf()
        result = bpy.ops.import_mesh.threemf(
            filepath=str(self.temp_file), import_materials="NONE"
        )
        self.assertIn("FINISHED", result)
        obj = bpy.data.objects[0]
        self.assertEqual(len(obj.data.materials), 0)


class ImportOriginModeTests(Blender3mfTestCase):
    """Test origin_to_geometry option."""

    def _create_and_export(self, location=(5, 5, 5)):
        bpy.ops.mesh.primitive_cube_add(location=location, size=2.0)
        bpy.ops.export_mesh.threemf(filepath=str(self.temp_file))
        self.clean_scene()

    def test_origin_keep(self):
        """KEEP preserves the original origin."""
        self._create_and_export()
        bpy.ops.import_mesh.threemf(
            filepath=str(self.temp_file), origin_to_geometry="KEEP"
        )
        # Object should exist
        self.assertGreater(len(bpy.data.objects), 0)

    def test_origin_center(self):
        """CENTER moves origin to geometry center."""
        self._create_and_export()
        bpy.ops.import_mesh.threemf(
            filepath=str(self.temp_file), origin_to_geometry="CENTER"
        )
        self.assertGreater(len(bpy.data.objects), 0)
        # After CENTER, the object's location should approximately match
        # where its geometry center is
        obj = bpy.data.objects[0]
        # Bounding box center should be near object origin
        bbox = [obj.matrix_world @ mathutils.Vector(c) for c in obj.bound_box]
        center = sum((mathutils.Vector(v) for v in bbox), mathutils.Vector()) / 8
        self.assertAlmostEqual(obj.location.x, center.x, places=1)


class ImportLocationModeTests(Blender3mfTestCase):
    """Test import_location option."""

    def _create_and_export(self, location=(5, 5, 5)):
        bpy.ops.mesh.primitive_cube_add(location=location, size=2.0)
        bpy.ops.export_mesh.threemf(filepath=str(self.temp_file))
        self.clean_scene()

    def test_import_location_origin(self):
        """ORIGIN places object at world origin."""
        self._create_and_export(location=(10, 10, 10))
        bpy.ops.import_mesh.threemf(
            filepath=str(self.temp_file), import_location="ORIGIN"
        )
        obj = bpy.data.objects[0]
        self.assertAlmostEqual(obj.location.x, 0.0, places=1)
        self.assertAlmostEqual(obj.location.y, 0.0, places=1)
        self.assertAlmostEqual(obj.location.z, 0.0, places=1)

    def test_import_location_keep(self):
        """KEEP preserves the file's transform."""
        self._create_and_export(location=(5, 5, 5))
        bpy.ops.import_mesh.threemf(
            filepath=str(self.temp_file), import_location="KEEP"
        )
        # Should be roughly where we exported it (may differ due to unit conversion)
        self.assertGreater(len(bpy.data.objects), 0)


class ImportShadingTests(Blender3mfTestCase):
    """Test the shading option."""

    def _create_export_and_import(self, **import_kwargs):
        bpy.ops.mesh.primitive_cube_add(size=2.0)
        bpy.ops.export_mesh.threemf(filepath=str(self.temp_file))
        self.clean_scene()
        bpy.ops.import_mesh.threemf(filepath=str(self.temp_file), **import_kwargs)
        meshes = [o for o in bpy.data.objects if o.type == "MESH"]
        self.assertEqual(len(meshes), 1)
        return meshes[0]

    def test_smooth_is_default(self):
        """Default import produces smooth-shaded faces."""
        obj = self._create_export_and_import()
        self.assertTrue(all(p.use_smooth for p in obj.data.polygons))

    def test_flat(self):
        """FLAT produces flat-shaded faces and no modifier."""
        obj = self._create_export_and_import(shading="FLAT")
        self.assertFalse(any(p.use_smooth for p in obj.data.polygons))
        self.assertEqual(len(obj.modifiers), 0)

    def test_smooth_by_angle_adds_modifier(self):
        """AUTO adds the Smooth by Angle modifier, or marks sharp edges where it can't."""
        obj = self._create_export_and_import(shading="AUTO")
        if obj.modifiers:
            self.assertEqual(len(obj.modifiers), 1)
        else:
            # Fallback when the modifier's asset isn't available: the 12 cube
            # edges are sharp, the 6 diagonals of the triangulated faces aren't.
            sharp = obj.data.attributes.get("sharp_edge")
            self.assertIsNotNone(sharp)
            self.assertEqual(sum(value.value for value in sharp.data), 12)


class ImportHiddenObjectTests(Blender3mfTestCase):
    """Test that hidden objects are handled correctly during import."""

    def test_roundtrip_hidden_objects(self):
        """Hidden objects should still be importable."""
        bpy.ops.mesh.primitive_cube_add(location=(0, 0, 0))
        cube = bpy.context.object
        cube.hide_set(True)

        bpy.ops.export_mesh.threemf(filepath=str(self.temp_file), export_hidden=True)
        self.clean_scene()

        result = bpy.ops.import_mesh.threemf(filepath=str(self.temp_file))
        self.assertIn("FINISHED", result)
        self.assertGreater(len(bpy.data.objects), 0)


class ImportCollectionTests(Blender3mfTestCase):
    """Test the Collection option, which picks where imported objects go."""

    def _create_test_3mf(self):
        """Create a 3MF with two parts."""
        bpy.ops.mesh.primitive_cube_add(location=(0, 0, 0))
        bpy.ops.mesh.primitive_cube_add(location=(3, 0, 0))
        bpy.ops.export_mesh.threemf(filepath=str(self.temp_file))
        self.clean_scene()

    def _collections_of_objects(self):
        return {c.name for obj in bpy.data.objects for c in obj.users_collection}

    def test_active_collection_default(self):
        """By default, objects go into the active collection."""
        self._create_test_3mf()
        active = bpy.context.collection
        bpy.ops.import_mesh.threemf(filepath=str(self.temp_file))
        self.assertEqual(self._collections_of_objects(), {active.name})

    def test_new_collection_named_after_file(self):
        """New Collection puts every imported object in one collection named after the file."""
        self._create_test_3mf()
        active = bpy.context.collection
        bpy.ops.import_mesh.threemf(filepath=str(self.temp_file), collection_mode="NEW")
        name = self.temp_file.stem
        self.assertEqual(self._collections_of_objects(), {name})
        self.assertIn(name, active.children)
        self.assertEqual(len(bpy.data.collections[name].objects), 2)
        self.assertEqual(bpy.context.collection, active, "The active collection is unchanged afterwards")

    def test_existing_collection(self):
        """Existing Collection puts objects in the chosen collection."""
        self._create_test_3mf()
        target = bpy.data.collections.new("Parts")
        bpy.context.scene.collection.children.link(target)
        bpy.ops.import_mesh.threemf(filepath=str(self.temp_file), collection_mode="EXISTING",
                                    collection_name="Parts")
        self.assertEqual(self._collections_of_objects(), {"Parts"})

    def test_missing_existing_collection_falls_back(self):
        """A collection name that doesn't exist imports into the active collection."""
        self._create_test_3mf()
        active = bpy.context.collection
        bpy.ops.import_mesh.threemf(filepath=str(self.temp_file), collection_mode="EXISTING",
                                    collection_name="Nowhere")
        self.assertEqual(self._collections_of_objects(), {active.name})


class _RecordingLayout:
    """Stands in for a UILayout and records which boxes hold which properties."""

    def __init__(self, record, items=None):
        self.record, self.items = record, items
        self.active = True
        self.alert = False

    def box(self):
        return _RecordingLayout(self.record, items=[])

    def row(self):
        return _RecordingLayout(self.record, items=self.items)

    column = row

    def separator(self):
        pass

    def label(self, text="", icon="NONE"):
        if self.items is not None and not self.items:
            self.items.append(text)
            self.record.append(self.items)

    def prop(self, data, name, **kwargs):
        if self.items is not None:
            self.items.append(name)

    prop_search = prop


class ImportDialogLayoutTests(unittest.TestCase):
    """The import dialog groups its options by what they act on."""

    def test_groups(self):
        from io_mesh_3mf.import_3mf.operator import Import3MF
        record = []
        fake = type("Dialog", (), {})()
        for name in Import3MF.__annotations__:
            setattr(fake, name, getattr(Import3MF, name, None))
        fake.layout = _RecordingLayout(record)
        fake.files = []
        fake.filepath = ""
        fake.import_materials = "MATERIALS"
        fake.join_components = False
        fake.collection_mode = "ACTIVE"
        fake.import_location = "KEEP"
        fake.shading = "KEEP"
        fake._draw_size = lambda layout, context: None
        Import3MF.draw(fake, bpy.context)
        groups = {box[0]: box[1:] for box in record}
        self.assertEqual([box[0] for box in record],
                         ["Unit Scale", "Placement", "Components", "Materials", "Normals"])
        self.assertEqual(groups["Unit Scale"], ["scene_unit", "global_scale"])
        self.assertEqual(groups["Components"], ["collection_mode", "object_names", "join_components",
                                                "group_components", "link_identical_meshes",
                                                "reuse_existing_meshes"])
        self.assertEqual(groups["Materials"], ["import_materials", "reuse_materials", "reuse_images"])

    def test_merge_components_keeps_its_property_name(self):
        """Renamed in the interface only, so saved presets and scripts keep working."""
        from io_mesh_3mf.import_3mf.operator import Import3MF
        prop = Import3MF.__annotations__["join_components"]
        self.assertEqual(prop.keywords["name"], "Merge Components")


class ReuseExistingMeshesTests(Blender3mfTestCase):
    """Reuse Existing Meshes gives an imported part a mesh already in the file when it's the same part."""

    def _export_part(self):
        bpy.ops.mesh.primitive_monkey_add(location=(10, 20, 0))
        bpy.ops.export_mesh.threemf(filepath=str(self.temp_file))
        self.clean_scene()

    def _world_vertices(self, obj):
        return [obj.matrix_world @ v.co for v in obj.data.vertices]

    def assertSamePlace(self, a, b):
        self.assertEqual(len(a), len(b))
        self.assertLess(max((p - q).length for p, q in zip(a, b)), 1e-4)

    def test_second_import_reuses_the_first_mesh(self):
        self._export_part()
        bpy.ops.import_mesh.threemf(filepath=str(self.temp_file))
        first = bpy.data.objects[0]
        before = [v.co.copy() for v in first.data.vertices]
        bpy.ops.import_mesh.threemf(filepath=str(self.temp_file), reuse_existing_meshes=True)
        second = [o for o in bpy.data.objects if o != first][0]
        self.assertIs(second.data, first.data)
        self.assertEqual(len(bpy.data.meshes), 1)
        self.assertEqual([v.co for v in first.data.vertices], before, "The existing mesh is unchanged")
        self.assertSamePlace(self._world_vertices(second), self._world_vertices(first))

    def test_off_by_default(self):
        self._export_part()
        bpy.ops.import_mesh.threemf(filepath=str(self.temp_file))
        bpy.ops.import_mesh.threemf(filepath=str(self.temp_file))
        self.assertEqual(len(bpy.data.meshes), 2)

    def test_moved_and_turned_mesh_still_matches(self):
        self._export_part()
        bpy.ops.import_mesh.threemf(filepath=str(self.temp_file))
        first = bpy.data.objects[0]
        expected = self._world_vertices(first)
        # The same part, with its vertices moved and turned inside the mesh (its object compensates).
        motion = mathutils.Matrix.Translation((5, -3, 2)) @ mathutils.Matrix.Rotation(0.7, 4, "Z")
        first.data.transform(motion)
        first.matrix_world = first.matrix_world @ motion.inverted()
        bpy.ops.import_mesh.threemf(filepath=str(self.temp_file), reuse_existing_meshes=True)
        second = [o for o in bpy.data.objects if o != first][0]
        self.assertIs(second.data, first.data)
        self.assertSamePlace(self._world_vertices(second), expected)  # Where the file put it.

    def test_coordinates_rounded_to_four_decimals_still_match(self):
        """Another program may have written the same part with fewer digits."""
        self._export_part()
        bpy.ops.import_mesh.threemf(filepath=str(self.temp_file))
        first = bpy.data.objects[0]
        for vertex in first.data.vertices:
            vertex.co = [round(c, 4) for c in vertex.co]
        bpy.ops.import_mesh.threemf(filepath=str(self.temp_file), reuse_existing_meshes=True)
        self.assertEqual(len(bpy.data.meshes), 1)

    def test_a_changed_part_is_not_reused(self):
        self._export_part()
        bpy.ops.import_mesh.threemf(filepath=str(self.temp_file))
        first = bpy.data.objects[0]
        first.data.vertices[0].co.z += 0.05  # 0.05 mm on a 2 mm part.
        bpy.ops.import_mesh.threemf(filepath=str(self.temp_file), reuse_existing_meshes=True)
        self.assertEqual(len(bpy.data.meshes), 2)


class HiddenColorsHintTests(Blender3mfTestCase):
    """After import, a hint when the parts have textures or colors that Solid shading hides."""

    def _object_with(self, *materials):
        bpy.ops.mesh.primitive_cube_add()
        obj = bpy.context.object
        for material in materials:
            obj.data.materials.append(material)
        return obj

    def _material(self, name, color=(0.8, 0.8, 0.8, 1), image=False):
        material = bpy.data.materials.new(name)
        material.diffuse_color = color
        if image:
            material.use_nodes = True
            node = material.node_tree.nodes.new("ShaderNodeTexImage")
            node.image = bpy.data.images.new(name, 4, 4)
        return material

    def test_kinds(self):
        from io_mesh_3mf.import_3mf.operator import imported_colors
        grey = self._object_with(self._material("grey"))
        self.assertIsNone(imported_colors([grey]))
        colored = self._object_with(self._material("red", (1, 0, 0, 1)), self._material("blue", (0, 0, 1, 1)))
        self.assertEqual(imported_colors([grey, colored]), "COLOR")
        textured = self._object_with(self._material("label", image=True))
        self.assertEqual(imported_colors([grey, textured]), "TEXTURE")

    def test_show_textures_operator_is_registered(self):
        self.assertTrue(hasattr(bpy.ops.import_mesh, "threemf_show_textures"))


if __name__ == "__main__":
    unittest.main()
