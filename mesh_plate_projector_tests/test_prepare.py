"""Checks for the intact mesh action that run without RBDLab installed."""
import importlib
import os
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import addon_utils
import bpy
from bpy_extras.object_utils import world_to_camera_view
import numpy as np


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
MODULE = os.environ.get("MPP_MODULE", "mesh_plate_projector")


class PrepareTests(unittest.TestCase):
    def setUp(self):
        bpy.ops.wm.read_factory_settings(use_empty=True)
        if MODULE.startswith("bl_ext."):
            assert addon_utils.enable(MODULE)
        elif not hasattr(bpy.types.Scene, "plate_projector"):
            importlib.import_module(MODULE).register()
        self.scene = bpy.context.scene
        self.scene.render.engine = 'CYCLES'
        self.camera = bpy.data.objects.new("Plate camera", bpy.data.cameras.new("Lens"))
        self.scene.collection.objects.link(self.camera)
        self.scene.camera = self.camera
        self.camera.data.shift_x = 0.12
        self.settings = self.scene.plate_projector
        self.settings.image = bpy.data.images.new("Original photograph", 16, 8)
        self.obj = self.wall("Intact wall")

    def wall(self, name):
        mesh = bpy.data.meshes.new(name)
        mesh.from_pydata([(-1,-1,-3), (1,-1,-8), (1,1,-8), (-1,1,-3)], [], [(0,1,2,3)])
        obj = bpy.data.objects.new(name, mesh)
        self.scene.collection.objects.link(obj)
        obj.select_set(True)
        bpy.context.view_layer.objects.active = obj
        bpy.context.view_layer.update()
        return obj

    def projected_corners(self, obj):
        mesh = obj.data
        mat = obj.material_slots[mesh.polygons[0].material_index].material
        self.assertEqual(mat.node_tree.nodes["Plate Image"].image.name, "Original photograph")
        attribute, = [n.attribute_name for n in mat.node_tree.nodes if n.type == 'ATTRIBUTE']
        layer = mesh.attributes[attribute]
        self.assertEqual((layer.domain, layer.data_type), ('CORNER', 'FLOAT_VECTOR'))
        return np.array([tuple(entry.vector) for entry in layer.data])

    def test_perspective_on_shared_single_quad_preserves_artist_layers(self):
        mesh = self.obj.data
        uv = mesh.uv_layers.new(name="Paint UV")
        texcoords = ((.1,.2), (.8,.2), (.8,.9), (.1,.9))
        for entry, coords in zip(uv.data, texcoords):
            entry.uv = coords
        mesh.materials.append(bpy.data.materials.new("Plaster"))
        other = self.obj.copy()
        self.scene.collection.objects.link(other)
        self.assertEqual(bpy.ops.object.prepare_plate_fracture(), {'FINISHED'})
        self.assertEqual(other.data, mesh)
        self.assertEqual(other.material_slots[0].material.name, "Plaster")
        self.assertNotEqual(self.obj.data, other.data)
        self.assertEqual(len(self.obj.data.polygons), 1)
        self.assertEqual(len(self.obj.modifiers), 0)
        self.assertEqual(self.obj.data.uv_layers.active.name, "Paint UV")
        np.testing.assert_allclose([tuple(d.uv) for d in self.obj.data.uv_layers.active.data], texcoords,
                                   rtol=0, atol=1e-7)
        samples = self.projected_corners(self.obj)
        for loop, (x, y, depth) in zip(self.obj.data.loops, samples):
            point = self.obj.matrix_world @ self.obj.data.vertices[loop.vertex_index].co
            ref = world_to_camera_view(self.scene, self.camera, point)
            np.testing.assert_allclose([x/depth, y/depth, depth], ref, rtol=1e-5, atol=1e-6)

    def test_preparing_an_earlier_capture_uses_original_frame_and_plate(self):
        self.assertEqual(bpy.ops.object.capture_plate_projection(), {'FINISHED'})
        group = self.obj.modifiers[-1].node_group
        old = self.obj.data.attributes[group["mesh_plate_projector_attribute"]]
        expected = np.array([tuple(old.data[loop.vertex_index].vector) for loop in self.obj.data.loops])
        self.settings.image = bpy.data.images.new("Different plate", 8, 8)
        self.obj.location.x += 3
        bpy.data.objects.remove(self.camera, do_unlink=True)
        self.scene.frame_set(40)
        self.assertEqual(bpy.ops.object.prepare_plate_fracture(), {'FINISHED'})
        np.testing.assert_array_equal(self.projected_corners(self.obj), expected)

    def test_selected_mixed_batch_keeps_failed_mesh_untouched(self):
        behind = self.wall("Behind projector")
        behind.location.z = 20
        self.settings.target_mode = 'SELECTED'
        bpy.context.view_layer.update()
        data = behind.data
        attributes = set(data.attributes.keys())
        self.assertEqual(bpy.ops.object.prepare_plate_fracture(), {'FINISHED'})
        self.projected_corners(self.obj)
        self.assertEqual(behind.data, data)
        self.assertEqual(set(data.attributes.keys()), attributes)
        self.assertFalse(behind.modifiers or behind.material_slots)

    def test_repeat_then_remove_keeps_original_shading_and_later_vertex_edit(self):
        plaster = bpy.data.materials.new("Flat plaster")
        self.obj.data.materials.append(plaster)
        self.assertEqual(bpy.ops.object.prepare_plate_fracture(), {'FINISHED'})
        mesh = self.obj.data
        attrs = set(mesh.attributes.keys())
        slots = [s.material for s in self.obj.material_slots]
        self.settings.image = None
        bpy.data.objects.remove(self.camera, do_unlink=True)
        self.assertEqual(bpy.ops.object.prepare_plate_fracture(), {'FINISHED'})
        self.assertEqual(set(self.obj.data.attributes.keys()), attrs)
        self.assertEqual([s.material for s in self.obj.material_slots], slots)
        self.obj.data.vertices[0].co.x = -2.5
        self.assertEqual(bpy.ops.object.remove_plate_projection(), {'FINISHED'})
        self.assertEqual(self.obj.data.vertices[0].co.x, -2.5)
        self.assertEqual(self.obj.material_slots[self.obj.data.polygons[0].material_index].material, plaster)

    def test_object_and_empty_material_slots_survive_prepare_and_removal(self):
        bpy.ops.mesh.primitive_cube_add(location=(0, 0, -6))
        obj = bpy.context.object
        mesh = obj.data
        plaster = bpy.data.materials.new("Object-linked plaster")
        keep = bpy.data.materials.new("Existing trim")
        self.settings.keep_material = keep
        for material in (None, None, keep, None):
            mesh.materials.append(material)
        obj.material_slots[0].link = 'OBJECT'
        obj.material_slots[0].material = plaster
        obj.material_slots[3].link = 'OBJECT'
        for face in mesh.polygons:
            face.material_index = face.index % 4
        data_slots = list(mesh.materials)
        object_slots = [(slot.link, slot.material) for slot in obj.material_slots]
        indices = [face.material_index for face in mesh.polygons]
        self.assertEqual(bpy.ops.object.prepare_plate_fracture(), {'FINISHED'})
        self.assertTrue(all(mesh.materials))
        self.assertTrue(all(slot.material for slot in obj.material_slots))
        for face in mesh.polygons:
            mat = obj.material_slots[face.material_index].material
            if indices[face.index] == 2:
                self.assertEqual(mat, keep)
            else:
                self.assertEqual(mat.node_tree.nodes["Plate Image"].image, self.settings.image)
        self.assertEqual(bpy.ops.object.remove_plate_projection(), {'FINISHED'})
        self.assertEqual(list(mesh.materials), data_slots)
        self.assertEqual([(slot.link, slot.material) for slot in obj.material_slots], object_slots)
        self.assertEqual([face.material_index for face in mesh.polygons], indices)

    def test_removal_keeps_faces_reassigned_by_the_artist(self):
        mesh = self.obj.data
        plaster = bpy.data.materials.new("Plaster")
        paint = bpy.data.materials.new("Artist paint")
        mesh.materials.append(plaster)
        mesh.materials.append(paint)
        self.assertEqual(bpy.ops.object.prepare_plate_fracture(), {'FINISHED'})
        mesh.polygons[0].material_index = 1
        self.assertEqual(bpy.ops.object.remove_plate_projection(), {'FINISHED'})
        self.assertEqual(mesh.materials[mesh.polygons[0].material_index], paint)

    def test_changed_topology_with_same_face_count_stops_removal(self):
        mesh = self.obj.data
        self.assertEqual(bpy.ops.object.prepare_plate_fracture(), {'FINISHED'})
        material = mesh.materials[mesh.polygons[0].material_index]
        attributes = set(mesh.attributes.keys())
        mesh.polygons[0].flip()
        with self.assertRaisesRegex(RuntimeError, "face layout changed"):
            bpy.ops.object.remove_plate_projection()
        self.assertEqual(mesh.materials[mesh.polygons[0].material_index], material)
        self.assertEqual(set(mesh.attributes.keys()), attributes)

    def test_appended_artist_slot_and_assignment_survive_removal(self):
        bpy.ops.mesh.primitive_cube_add(location=(0, 0, -8))
        obj = bpy.context.object
        original = bpy.data.materials.new("Original plaster")
        obj.data.materials.append(original)
        self.assertEqual(bpy.ops.object.prepare_plate_fracture(), {'FINISHED'})
        paint = bpy.data.materials.new("Paint added later")
        obj.data.materials.append(paint)
        trim = bpy.data.materials.new("Trim added later")
        obj.data.materials.append(trim)
        obj.active_material_index = 2
        obj.data.polygons[2].material_index = 2
        self.assertEqual(bpy.ops.object.remove_plate_projection(), {'FINISHED'})
        self.assertEqual(list(obj.data.materials), [original, paint, trim])
        self.assertEqual(obj.active_material, paint)
        self.assertEqual([f.material_index for f in obj.data.polygons], [0, 0, 1, 0, 0, 0])

    def test_new_artist_material_on_previously_slotless_wall(self):
        bpy.ops.mesh.primitive_cube_add(location=(0, 0, -8))
        obj = bpy.context.object
        self.assertEqual(bpy.ops.object.prepare_plate_fracture(), {'FINISHED'})
        paint = bpy.data.materials.new("Paint added after preparation")
        obj.data.materials.append(paint)
        obj.data.polygons[1].material_index = 1
        self.assertEqual(bpy.ops.object.remove_plate_projection(), {'FINISHED'})
        self.assertEqual(list(obj.data.materials), [None, paint])
        self.assertEqual([f.material_index for f in obj.data.polygons], [0, 1, 0, 0, 0, 0])

    def test_an_unused_projection_slot_cannot_confirm_existing_fracture_preparation(self):
        self.obj.data.materials.append(bpy.data.materials.new("Artist finish"))
        self.assertEqual(bpy.ops.object.prepare_plate_fracture(), {'FINISHED'})
        self.obj.data.polygons[0].material_index = 0
        with self.assertRaisesRegex(RuntimeError, "Remove the existing projection"):
            bpy.ops.object.prepare_plate_fracture()
        self.assertEqual(self.obj.data.polygons[0].material_index, 0)

    def test_material_driven_shape_change_rolls_back_new_and_existing_preparation(self):
        material = bpy.data.materials.new("Wall displacement mask")
        self.obj.data.materials.append(material)
        ng = bpy.data.node_groups.new("Move faces using original material", 'GeometryNodeTree')
        ng.interface.new_socket(name="Geometry", in_out='INPUT', socket_type='NodeSocketGeometry')
        ng.interface.new_socket(name="Geometry", in_out='OUTPUT', socket_type='NodeSocketGeometry')
        move = ng.nodes.new('GeometryNodeSetPosition')
        select = ng.nodes.new('GeometryNodeMaterialSelection')
        select.inputs['Material'].default_value = material
        move.inputs['Offset'].default_value = (0, 0, 1)
        ng.links.new(ng.nodes.new('NodeGroupInput').outputs[0], move.inputs['Geometry'])
        ng.links.new(select.outputs[0], move.inputs['Selection'])
        ng.links.new(move.outputs[0], ng.nodes.new('NodeGroupOutput').inputs[0])
        self.obj.modifiers.new("Move plaster", 'NODES').node_group = ng
        for existing in (False, True):
            if existing:
                self.assertEqual(bpy.ops.object.capture_plate_projection(), {'FINISHED'})
            bpy.context.view_layer.update()
            graph = bpy.context.evaluated_depsgraph_get()
            before = np.array([tuple(v.co) for v in self.obj.evaluated_get(graph).data.vertices])
            attrs = set(self.obj.data.attributes.keys())
            modifiers = list(self.obj.modifiers.keys())
            with self.assertRaisesRegex(RuntimeError, "modifier stack changes"):
                bpy.ops.object.prepare_plate_fracture()
            bpy.context.view_layer.update()
            np.testing.assert_array_equal([tuple(v.co) for v in self.obj.evaluated_get(graph).data.vertices], before)
            self.assertEqual(set(self.obj.data.attributes.keys()), attrs)
            self.assertEqual(list(self.obj.modifiers.keys()), modifiers)
            self.assertEqual(list(self.obj.data.materials), [material])

    def test_mixed_prepare_batch_validates_media_once_and_keeps_existing_capture(self):
        captured = self.obj
        self.assertEqual(bpy.ops.object.capture_plate_projection(), {'FINISHED'})
        fresh = [self.wall("Uncaptured " + name) for name in ('A', 'B')]
        self.settings.target_mode = 'SELECTED'
        self.settings.image = None
        bpy.data.objects.remove(self.camera, do_unlink=True)
        capture = importlib.import_module(MODULE + ".capture")
        with patch.object(capture, "validate_capture_source", wraps=capture.validate_capture_source) as check:
            self.assertEqual(bpy.ops.object.prepare_plate_fracture(), {'FINISHED'})
            self.assertEqual(check.call_count, 1)
        self.projected_corners(captured)
        self.assertTrue(all(not obj.modifiers and not obj.material_slots for obj in fresh))

    def test_prepared_mesh_reports_partial_coverage_after_manual_reassignment(self):
        bpy.ops.mesh.primitive_cube_add(location=(0, 0, -8))
        obj = bpy.context.object
        paint = bpy.data.materials.new("Artist paint")
        obj.data.materials.append(paint)
        self.assertEqual(bpy.ops.object.prepare_plate_fracture(), {'FINISHED'})
        obj.data.polygons[1].material_index = 0
        messages = []
        operator = importlib.import_module(MODULE + ".capture").PLATEPROJECTOR_OT_prepare_fracture
        recorder = SimpleNamespace(report=lambda flag, message: messages.append(message))
        self.assertEqual(operator.execute(recorder, bpy.context), {'FINISHED'})
        self.assertIn("5 of 6 faces projected", messages[0])
        self.assertEqual(obj.material_slots[obj.data.polygons[1].material_index].material, paint)


if __name__ == "__main__":
    result = unittest.TextTestRunner(verbosity=2).run(
        unittest.defaultTestLoader.loadTestsFromTestCase(PrepareTests))
    if not result.wasSuccessful():
        raise RuntimeError("Intact mesh preparation tests failed")
