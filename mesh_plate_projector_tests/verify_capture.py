"""Run in Blender 4.2 background with --factory-startup --python-exit-code 1 --python THIS_FILE."""
import importlib
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import bpy
from bpy_extras.object_utils import world_to_camera_view
from mathutils import Vector
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
module_name = os.environ.get("MPP_MODULE", "mesh_plate_projector")
if module_name.startswith("bl_ext."):
    import addon_utils
    if not addon_utils.check(module_name)[1]:
        addon_utils.enable(module_name, default_set=False)
addon = importlib.import_module(module_name)
capture = importlib.import_module(module_name + ".capture")
if not hasattr(bpy.types.Scene, "plate_projector"):
    addon.register()


def activate(obj):
    for other in bpy.context.selected_objects:
        other.select_set(False)
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.context.view_layer.update()


def evaluated(obj):
    bpy.context.view_layer.update()
    return obj.evaluated_get(bpy.context.evaluated_depsgraph_get())


def attribute_vectors(attribute):
    result = np.empty(len(attribute.data) * 3, dtype=np.float32)
    attribute.data.foreach_get("vector", result)
    return result.reshape(-1, 3)


def projected_attr(obj):
    mod = capture.projection_modifier(obj)
    return obj.data.attributes[mod.node_group[capture.TAG]]


def ids():
    return {item.as_pointer() for collection in
            (bpy.data.meshes, bpy.data.materials, bpy.data.node_groups, bpy.data.objects)
            for item in collection}


def effective_materials(obj):
    ob = evaluated(obj)
    return [ob.material_slots[p.material_index].material.original for p in ob.data.polygons]


class CaptureTests(unittest.TestCase):
    def setUp(self):
        cleanup = (bpy.data.objects, bpy.data.meshes, bpy.data.materials, bpy.data.node_groups,
                   bpy.data.libraries, bpy.data.cameras, bpy.data.images)
        bpy.data.batch_remove(ids=[item for collection in cleanup for item in collection])
        self.scene = bpy.context.scene
        self.scene.render.engine = 'CYCLES'
        self.scene.render.use_simplify = False
        self.settings = self.scene.plate_projector
        cam_data = bpy.data.cameras.new("Projector")
        self.cam = bpy.data.objects.new("Projector", cam_data)
        self.scene.collection.objects.link(self.cam)
        self.scene.camera = self.cam
        self.settings.image = bpy.data.images.new("Plate", 64, 64)
        mesh = bpy.data.meshes.new("Slanted quad")
        mesh.from_pydata([(-1, -1, -2), (1, -1, -3), (1, 1, -6), (-1, 1, -5)], [], [(0, 1, 2, 3)])
        self.obj = bpy.data.objects.new("Target", mesh)
        self.scene.collection.objects.link(self.obj)
        activate(self.obj)

    def capture(self, as_copy=False):
        self.assertEqual(bpy.ops.object.capture_plate_projection(as_copy=as_copy), {'FINISHED'})
        return bpy.context.active_object

    def remove(self):
        self.assertEqual(bpy.ops.object.remove_plate_projection(), {'FINISHED'})

    def assert_reference(self, obj):
        ev = evaluated(obj)
        camera = evaluated(self.cam)
        attr_name = projected_attr(obj).name
        values = attribute_vectors(ev.data.attributes[attr_name])
        expected = []
        for v in ev.data.vertices:
            point = world_to_camera_view(self.scene, camera, ev.matrix_world @ v.co)
            x, y, depth = point
            expected.append((x * depth, y * depth, depth) if camera.data.type == 'PERSP' else (x, y, depth))
        np.testing.assert_allclose(values, expected, rtol=1e-5, atol=2e-6)

    def test_shift_pixel_aspect_and_sparse_quad(self):
        self.cam.data.shift_x, self.cam.data.shift_y = .13, -.23
        self.scene.render.resolution_x, self.scene.render.resolution_y = 1000, 701
        self.scene.render.pixel_aspect_x, self.scene.render.pixel_aspect_y = 1, 1.33
        self.obj.rotation_euler.z = .4
        self.capture()
        self.assert_reference(self.obj)
        verts = self.obj.data.vertices
        weights = (.2, .5, .3)
        local = sum((verts[i].co * weight for i, weight in enumerate(weights)), Vector())
        ref = world_to_camera_view(self.scene, self.cam, self.obj.matrix_world @ local)
        xyz = weights @ attribute_vectors(projected_attr(self.obj))[:3]
        np.testing.assert_allclose(xyz[:2] / xyz[2], ref[:2], atol=1e-6)
        self.assertEqual(len(verts), 4)
        self.assertEqual(len(evaluated(self.obj).data.polygons), 1)

    def test_orthographic(self):
        self.cam.data.type = 'ORTHO'
        self.cam.data.ortho_scale = 5
        self.cam.data.shift_x = -.11
        self.capture()
        self.assert_reference(self.obj)

    def test_shape_keys_capture_pose_then_move_target_and_remove_camera(self):
        self.obj.shape_key_add(name="Basis")
        key = self.obj.shape_key_add(name="Test")
        key.data[0].co.z -= 2
        key.value = .8
        self.capture()
        self.assert_reference(self.obj)
        values = attribute_vectors(projected_attr(self.obj))
        key.value = .1
        self.obj.location.x = .8
        bpy.data.objects.remove(self.cam, do_unlink=True)
        ev = evaluated(self.obj)
        np.testing.assert_array_equal(attribute_vectors(ev.data.attributes[projected_attr(self.obj).name]), values)

    def test_original_face_slots_uv_and_artist_attribute(self):
        mesh = self.obj.data
        mesh.clear_geometry()
        mesh.from_pydata([(-1,-1,-4), (1,-1,-4), (1,1,-4), (-1,1,-4)], [], [(0,1,2), (2,3,0)])
        red = bpy.data.materials.new("Red")
        blue = bpy.data.materials.new("Blue")
        green = bpy.data.materials.new("Object override")
        mesh.materials.append(red)
        mesh.materials.append(blue)
        self.obj.material_slots[0].link = 'OBJECT'
        self.obj.material_slots[0].material = green
        mesh.polygons[1].material_index = 1
        uv = mesh.uv_layers.new(name="Artist UV")
        uv.data[1].uv = (.32, .71)
        attr = mesh.attributes.new("artist", 'FLOAT', 'POINT')
        attr.data[3].value = 3.4
        artist_ids = ids()
        self.capture()
        mat = capture.projection_modifier(self.obj).node_group["plate_material"]
        self.assertEqual(effective_materials(self.obj), [mat, mat])
        self.remove()
        self.assertEqual(effective_materials(self.obj), [green, blue])
        self.assertEqual(list(mesh.materials), [red, blue])
        np.testing.assert_allclose(mesh.uv_layers["Artist UV"].data[1].uv, (.32, .71))
        self.assertAlmostEqual(mesh.attributes["artist"].data[3].value, 3.4, places=5)
        self.assertEqual(ids(), artist_ids)

    def test_linked_duplicate_isolated_on_capture_and_remove(self):
        self.capture()
        twin = self.obj.copy()
        self.scene.collection.objects.link(twin)
        old_mesh = self.obj.data
        old_mod = capture.projection_modifier(self.obj)
        old_group = old_mod.node_group
        old_attr = old_group[capture.TAG]
        activate(twin)
        self.remove()
        self.assertNotEqual(twin.data, old_mesh)
        self.assertIsNone(twin.data.attributes.get(old_attr))
        self.assertEqual(capture.projection_modifier(self.obj).node_group, old_group)
        self.assert_reference(self.obj)
        second = self.obj.copy()
        self.scene.collection.objects.link(second)
        activate(second)
        self.cam.location.x = .5
        self.capture()
        self.assertNotEqual(second.data, self.obj.data)
        self.assertIsNone(second.data.attributes.get(old_attr))
        self.assert_reference(second)
        self.assertIn(old_attr, self.obj.data.attributes)
        activate(self.obj)
        self.remove()
        self.assert_reference(second)

    def test_recapture_is_final_and_visible(self):
        self.capture()
        old_modifier = capture.projection_modifier(self.obj)
        old_name = old_modifier.node_group.name
        old_attr = projected_attr(self.obj).name
        old_modifier.show_viewport = old_modifier.show_render = False
        artist_group = bpy.data.node_groups.new("Paint override", 'GeometryNodeTree')
        artist_mat = bpy.data.materials.new("Paint")
        capture.build_material_modifier(artist_group, artist_mat)
        artist_mod = self.obj.modifiers.new("Paint", 'NODES')
        artist_mod.node_group = artist_group
        self.cam.location.x = .5
        self.capture()
        mod = capture.projection_modifier(self.obj)
        self.assertEqual(self.obj.modifiers[-1], mod)
        self.assertTrue(mod.show_viewport and mod.show_render)
        self.assertEqual(effective_materials(self.obj), [mod.node_group["plate_material"]])
        self.assert_reference(self.obj)
        self.assertNotIn(old_attr, self.obj.data.attributes)
        self.assertNotIn(old_name, bpy.data.node_groups)
        self.remove()
        self.assertEqual(effective_materials(self.obj), [artist_mat])

    def test_removing_duplicated_modifier_preserves_remaining_capture(self):
        self.capture()
        group = capture.projection_modifier(self.obj).node_group
        duplicate = self.obj.modifiers.new("User duplicated projection", 'NODES')
        duplicate.node_group = group
        self.remove()
        self.assert_reference(self.obj)
        self.assertEqual(capture.projection_modifier(self.obj).node_group, group)
        self.remove()
        self.assertIsNone(capture.projection_modifier(self.obj))

    def test_equal_count_generated_replacement_is_rejected(self):
        group = bpy.data.node_groups.new("Replacement", 'GeometryNodeTree')
        group.interface.new_socket(name="Geometry", in_out='OUTPUT', socket_type='NodeSocketGeometry')
        dest = group.nodes.new('NodeGroupOutput')
        grid = group.nodes.new('GeometryNodeMeshGrid')
        grid.inputs['Vertices X'].default_value = grid.inputs['Vertices Y'].default_value = 2
        offset = group.nodes.new('GeometryNodeTransform')
        offset.inputs['Translation'].default_value = (0, 0, -4)
        group.links.new(grid.outputs[0], offset.inputs['Geometry'])
        group.links.new(offset.outputs[0], dest.inputs[0])
        self.obj.modifiers.new("Replacement", 'NODES').node_group = group
        ev = evaluated(self.obj)
        self.assertEqual(len(ev.data.vertices), len(self.obj.data.vertices))
        before = ids()
        attrs = list(self.obj.data.attributes.keys())
        with self.assertRaisesRegex(RuntimeError, "Evaluated Copy"):
            bpy.ops.object.capture_plate_projection()
        self.assertEqual(ids(), before)
        self.assertEqual(list(self.obj.data.attributes.keys()), attrs)
        snapshot = self.capture(as_copy=True)
        self.assert_reference(snapshot)

    def test_partial_instance_geometry_requires_realize(self):
        group = bpy.data.node_groups.new("Partly instanced", 'GeometryNodeTree')
        group.interface.new_socket(name="Geometry", in_out='INPUT', socket_type='NodeSocketGeometry')
        group.interface.new_socket(name="Geometry", in_out='OUTPUT', socket_type='NodeSocketGeometry')
        source = group.nodes.new('NodeGroupInput')
        dest = group.nodes.new('NodeGroupOutput')
        instance = group.nodes.new('GeometryNodeGeometryToInstance')
        join = group.nodes.new('GeometryNodeJoinGeometry')
        group.links.new(source.outputs[0], instance.inputs[0])
        group.links.new(source.outputs[0], join.inputs[0])
        group.links.new(instance.outputs[0], join.inputs[0])
        group.links.new(join.outputs[0], dest.inputs[0])
        self.obj.modifiers.new("Instanced mesh", 'NODES').node_group = group
        before = ids()
        attrs = list(self.obj.data.attributes.keys())
        for copy in (False, True):
            with self.assertRaisesRegex(RuntimeError, "Realize Instances"):
                bpy.ops.object.capture_plate_projection(as_copy=copy)
            self.assertEqual(ids(), before)
            self.assertEqual(list(self.obj.data.attributes.keys()), attrs)
        realize = group.nodes.new('GeometryNodeRealizeInstances')
        group.links.new(join.outputs[0], realize.inputs['Geometry'])
        group.links.new(realize.outputs[0], dest.inputs[0])
        snapshot = self.capture(as_copy=True)
        self.assertEqual(len(snapshot.data.polygons), 2)
        self.assert_reference(snapshot)

    def test_recapture_after_material_driven_deformation(self):
        original = bpy.data.materials.new("Material mask")
        self.obj.data.materials.append(original)
        self.capture()
        group = bpy.data.node_groups.new("Offset by material", 'GeometryNodeTree')
        group.interface.new_socket(name="Geometry", in_out='INPUT', socket_type='NodeSocketGeometry')
        group.interface.new_socket(name="Geometry", in_out='OUTPUT', socket_type='NodeSocketGeometry')
        source = group.nodes.new('NodeGroupInput')
        dest = group.nodes.new('NodeGroupOutput')
        deform = group.nodes.new('GeometryNodeSetPosition')
        mask = group.nodes.new('GeometryNodeMaterialSelection')
        mask.inputs['Material'].default_value = original
        deform.inputs['Offset'].default_value = (1, 1, 0)
        group.links.new(mask.outputs[0], deform.inputs['Selection'])
        group.links.new(source.outputs[0], deform.inputs['Geometry'])
        group.links.new(deform.outputs[0], dest.inputs[0])
        self.obj.modifiers.new("Offset by material", 'NODES').node_group = group
        self.capture()
        self.assert_reference(self.obj)
        np.testing.assert_allclose(evaluated(self.obj).data.vertices[0].co, (0, 0, -2), atol=1e-6)

    def test_reordered_vertices_use_propagated_indices(self):
        group = bpy.data.node_groups.new("Sort mesh", 'GeometryNodeTree')
        group.interface.new_socket(name="Geometry", in_out='INPUT', socket_type='NodeSocketGeometry')
        group.interface.new_socket(name="Geometry", in_out='OUTPUT', socket_type='NodeSocketGeometry')
        source = group.nodes.new('NodeGroupInput')
        dest = group.nodes.new('NodeGroupOutput')
        sort = group.nodes.new('GeometryNodeSortElements')
        idx = group.nodes.new('GeometryNodeInputIndex')
        neg = group.nodes.new('ShaderNodeMath')
        neg.operation = 'MULTIPLY'
        neg.inputs[1].default_value = -1
        group.links.new(source.outputs[0], sort.inputs['Geometry'])
        group.links.new(idx.outputs[0], neg.inputs[0])
        group.links.new(neg.outputs[0], sort.inputs['Sort Weight'])
        group.links.new(sort.outputs[0], dest.inputs[0])
        self.obj.modifiers.new("Reverse indices", 'NODES').node_group = group
        self.assertAlmostEqual((evaluated(self.obj).data.vertices[0].co - self.obj.data.vertices[3].co).length, 0.)
        self.capture()
        self.assert_reference(self.obj)

    def test_simple_subdivision_interpolates_and_remains_editable(self):
        subdiv = self.obj.modifiers.new("Subdivide", 'SUBSURF')
        subdiv.subdivision_type = 'SIMPLE'
        subdiv.levels = 2
        subdiv.render_levels = 3
        self.capture()
        self.assert_reference(self.obj)
        self.assertEqual(len(self.obj.data.vertices), 4)
        self.assertEqual(len(evaluated(self.obj).data.polygons), 16)

    def test_render_only_array_rejected_and_snapshot_verified_in_cycles(self):
        array = self.obj.modifiers.new("Render array", 'ARRAY')
        array.show_viewport = False
        array.count = 2
        before = ids()
        with self.assertRaisesRegex(RuntimeError, "different viewport and render visibility"):
            bpy.ops.object.capture_plate_projection()
        self.assertEqual(ids(), before)
        self.scene.render.resolution_x = self.scene.render.resolution_y = 16
        self.scene.render.resolution_percentage = 100
        self.scene.cycles.samples = 1
        snapshot = self.capture(as_copy=True)
        name = projected_attr(snapshot).name
        sampled = []

        def sample_render(scene, graph):
            if graph and graph.mode == 'RENDER':
                ev = snapshot.evaluated_get(graph)
                coords = attribute_vectors(ev.data.attributes[name])
                cam = self.cam.evaluated_get(graph)
                ref = [world_to_camera_view(scene, cam, ev.matrix_world @ v.co) for v in ev.data.vertices]
                sampled.append((len(ev.data.polygons), coords[:, :2] / coords[:, 2, None], np.array(ref)[:, :2]))

        bpy.app.handlers.frame_change_post.append(sample_render)
        try:
            self.scene.frame_start = self.scene.frame_end = 1
            with tempfile.TemporaryDirectory() as temp:
                self.scene.render.filepath = str(Path(temp) / "snapshot")
                bpy.ops.render.render(animation=True)
        finally:
            bpy.app.handlers.frame_change_post.remove(sample_render)
        self.assertTrue(sampled)
        for faces, actual, expected in sampled:
            self.assertEqual(faces, 1)
            np.testing.assert_allclose(actual, expected, atol=1e-5)
        activate(self.obj)
        array.show_viewport, array.show_render = True, False
        with self.assertRaisesRegex(RuntimeError, "visibility"):
            bpy.ops.object.capture_plate_projection()
        self.assertEqual(len(self.capture(as_copy=True).data.polygons), 2)

    def test_smooth_subdivision_levels_and_scene_simplify(self):
        mod = self.obj.modifiers.new("Smooth subdivision", 'SUBSURF')
        mod.levels = 0
        mod.render_levels = 2
        with self.assertRaisesRegex(RuntimeError, "subdivision levels"):
            bpy.ops.object.capture_plate_projection()
        self.assertEqual(len(self.capture(as_copy=True).data.polygons), 1)
        activate(self.obj)
        mod.levels = mod.render_levels
        self.scene.render.use_simplify = True
        self.scene.render.simplify_subdivision = 0
        self.scene.render.simplify_subdivision_render = 2
        with self.assertRaisesRegex(RuntimeError, "subdivision levels"):
            bpy.ops.object.capture_plate_projection()

    def test_multires_level_mismatch(self):
        mod = self.obj.modifiers.new("Multires", 'MULTIRES')
        bpy.ops.object.multires_subdivide(modifier=mod.name, mode='CATMULL_CLARK')
        mod.levels, mod.render_levels = 0, 1
        with self.assertRaisesRegex(RuntimeError, "subdivision levels"):
            bpy.ops.object.capture_plate_projection()
        self.assertEqual(len(self.capture(as_copy=True).data.polygons), 1)

    def test_viewport_switch_in_nested_geometry_nodes(self):
        def tree(name):
            group = bpy.data.node_groups.new(name, 'GeometryNodeTree')
            group.interface.new_socket(name="Geometry", in_out='INPUT', socket_type='NodeSocketGeometry')
            group.interface.new_socket(name="Geometry", in_out='OUTPUT', socket_type='NodeSocketGeometry')
            return group, group.nodes.new('NodeGroupInput'), group.nodes.new('NodeGroupOutput')
        child, source, dest = tree("Viewport dependent")
        marker = child.nodes.new('GeometryNodeIsViewport')
        move = child.nodes.new('GeometryNodeSetPosition')
        move.inputs["Offset"].default_value = (1, 0, 0)
        child.links.new(marker.outputs[0], move.inputs["Selection"])
        child.links.new(source.outputs[0], move.inputs[0])
        child.links.new(move.outputs[0], dest.inputs[0])
        outer, source, dest = tree("Parent group")
        group_node = outer.nodes.new('GeometryNodeGroup')
        group_node.node_tree = child
        outer.links.new(source.outputs[0], group_node.inputs[0])
        outer.links.new(group_node.outputs[0], dest.inputs[0])
        mod = self.obj.modifiers.new("Viewport conditional", 'NODES')
        mod.node_group = outer
        with self.assertRaisesRegex(RuntimeError, "Is Viewport"):
            bpy.ops.object.capture_plate_projection()
        snapshot = self.capture(as_copy=True)
        self.assert_reference(snapshot)
        np.testing.assert_allclose(snapshot.data.vertices[0].co, (0, -1, -2))
        activate(self.obj)
        mod.show_viewport = mod.show_render = False
        self.capture()

    def test_data_only_modifier_mismatch_allowed(self):
        modifier = self.obj.modifiers.new("Artist UVs", 'UV_WARP')
        modifier.show_render = False
        self.capture()
        self.assert_reference(self.obj)

    def test_generated_duplicates_rejected_then_snapshot(self):
        array = self.obj.modifiers.new("Array", 'ARRAY')
        array.count = 2
        array.relative_offset_displace = (.3, 0, 0)
        twin = self.obj.copy()
        self.scene.collection.objects.link(twin)
        original = self.obj.data
        before = ids()
        attrs = list(original.attributes.keys())
        with self.assertRaisesRegex(RuntimeError, "Evaluated Copy"):
            bpy.ops.object.capture_plate_projection()
        self.assertEqual(self.obj.data, original)
        self.assertEqual(ids(), before)
        self.assertEqual(list(original.attributes.keys()), attrs)
        copy = self.capture(as_copy=True)
        self.assert_reference(copy)
        self.assertEqual(len(copy.data.polygons), 2)
        self.assertEqual(self.obj.data, twin.data)
        self.assertEqual(list(original.attributes.keys()), attrs)
        self.assertFalse(self.obj.select_get())
        self.assertIsNone(capture.projection_modifier(self.obj))

    def test_snapshot_preserves_object_linked_face_material(self):
        data_mat = bpy.data.materials.new("Data")
        obj_mat = bpy.data.materials.new("Object")
        self.obj.data.materials.append(data_mat)
        self.obj.material_slots[0].link = 'OBJECT'
        self.obj.material_slots[0].material = obj_mat
        projected = self.capture(as_copy=True)
        self.remove()
        self.assertEqual(effective_materials(projected), [obj_mat])
        self.assertEqual(effective_materials(self.obj), [obj_mat])

    def test_repeated_snapshots_release_previous_coordinates(self):
        artist = bpy.data.materials.new("Brick")
        self.obj.data.materials.append(artist)
        self.obj.data.attributes.new("plate_artist", 'FLOAT_VECTOR', 'POINT')
        self.capture()
        source = self.obj
        for _ in range(3):
            source_attr = projected_attr(source).name
            snapshot = self.capture(as_copy=True)
            self.assert_reference(snapshot)
            self.assertIn(source_attr, source.data.attributes)
            self.assertNotIn(source_attr, snapshot.data.attributes)
            self.assertIn("plate_artist", snapshot.data.attributes)
            source = snapshot
        self.remove()
        self.assertEqual(effective_materials(snapshot), [artist])
        self.assertEqual([a.name for a in snapshot.data.attributes if a.name.startswith("plate_")],
                         ["plate_artist"])

    def test_snapshot_of_projected_library_object_restores_face_materials(self):
        mesh = self.obj.data
        mesh.clear_geometry()
        mesh.from_pydata([(-1,-1,-4), (1,-1,-4), (1,1,-4), (-1,1,-4)], [], [(0,1,2), (2,3,0)])
        mesh.materials.append(bpy.data.materials.new("Plaster"))
        mesh.materials.append(bpy.data.materials.new("Window"))
        mesh.polygons[1].material_index = 1
        self.obj.material_slots[0].link = 'OBJECT'
        self.obj.material_slots[0].material = bpy.data.materials.new("Concrete")
        self.capture()
        with tempfile.TemporaryDirectory() as temp:
            path = str(Path(temp) / "projected-library.blend")
            bpy.data.libraries.write(path, {self.obj})
            stored = Path(path).read_bytes()
            with bpy.data.libraries.load(path, link=True) as (_, dst):
                dst.objects = [self.obj.name]
            linked, = dst.objects
            self.scene.collection.objects.link(linked)
            activate(linked)
            original = capture.projection_modifier(linked)
            previous_attr = projected_attr(linked).name
            before = ids()
            with patch.object(capture, "check_instances", side_effect=ValueError("Snapshot failure")):
                with self.assertRaisesRegex(RuntimeError, "Snapshot failure"):
                    bpy.ops.object.capture_plate_projection(as_copy=True)
            self.assertTrue(original.show_viewport)
            self.assertEqual(ids(), before)
            result = self.capture(as_copy=True)
            self.assert_reference(result)
            self.remove()
            self.assertEqual([m.name for m in effective_materials(result)], ["Concrete", "Window"])
            self.assertNotIn(previous_attr, result.data.attributes)
            self.assertIn(previous_attr, linked.data.attributes)
            self.assertTrue(original.show_viewport)
            self.assertEqual(effective_materials(linked), [original.node_group["plate_material"]] * 2)
            self.assertEqual(Path(path).read_bytes(), stored)

    def test_snapshot_preserves_coordinates_used_by_an_artist_material(self):
        artist = bpy.data.materials.new("Coordinate preview")
        artist.use_nodes = True
        self.obj.data.materials.append(artist)
        self.capture()
        source_name = projected_attr(self.obj).name
        group = bpy.data.node_groups.new("Read captured coordinates", 'ShaderNodeTree')
        group.nodes.new('ShaderNodeAttribute').attribute_name = source_name
        artist.node_tree.nodes.new('ShaderNodeGroup').node_tree = group
        result = self.capture(as_copy=True)
        self.remove()
        self.assertEqual(effective_materials(result), [artist])
        np.testing.assert_array_equal(attribute_vectors(result.data.attributes[source_name]),
                                      attribute_vectors(projected_attr(self.obj)))

    def test_regular_recapture_and_removal_keep_coordinates_used_by_artist_override(self):
        self.obj.data.materials.append(None)
        self.obj.material_slots[0].link = 'OBJECT'
        artist = bpy.data.materials.new("Artist coordinate reader")
        artist.use_nodes = True
        self.obj.material_slots[0].material = artist
        for remove in (False, True):
            self.capture()
            attr = projected_attr(self.obj)
            name, before = attr.name, attribute_vectors(attr)
            artist.node_tree.nodes.new('ShaderNodeAttribute').attribute_name = name
            if remove:
                self.remove()
            else:
                self.capture()
            self.assertIn(name, self.obj.data.attributes)
            np.testing.assert_array_equal(attribute_vectors(self.obj.data.attributes[name]), before)

    def test_loose_vertex_in_front_cannot_validate_faces_behind_projector(self):
        mesh = self.obj.data
        mesh.clear_geometry()
        mesh.from_pydata([(-1,-1,2), (1,-1,2), (0,1,2), (0,0,-4)], [], [(0,1,2)])
        before = set(mesh.attributes.keys())
        for operator in (bpy.ops.object.capture_plate_projection, bpy.ops.object.prepare_plate_fracture):
            with self.assertRaisesRegex(RuntimeError, "behind the projection camera"):
                operator()
            self.assertEqual(set(mesh.attributes.keys()), before)
            self.assertFalse(self.obj.modifiers)

    def test_removal_keeps_coordinates_used_by_geometry_modifier(self):
        self.capture()
        attr = projected_attr(self.obj)
        name, before = attr.name, attribute_vectors(attr)
        ng = bpy.data.node_groups.new("Artist mask modifier", 'GeometryNodeTree')
        ng.interface.new_socket(name="Geometry", in_out='INPUT', socket_type='NodeSocketGeometry')
        ng.interface.new_socket(name="Geometry", in_out='OUTPUT', socket_type='NodeSocketGeometry')
        source = ng.nodes.new('NodeGroupInput')
        output = ng.nodes.new('NodeGroupOutput')
        stored = ng.nodes.new('GeometryNodeInputNamedAttribute')
        stored.data_type = 'FLOAT_VECTOR'
        stored.inputs['Name'].default_value = name
        preview = ng.nodes.new('GeometryNodeStoreNamedAttribute')
        preview.data_type = 'FLOAT_VECTOR'
        preview.inputs['Name'].default_value = "Artist output"
        ng.links.new(source.outputs[0], preview.inputs['Geometry'])
        ng.links.new(stored.outputs['Attribute'], preview.inputs['Value'])
        ng.links.new(preview.outputs['Geometry'], output.inputs[0])
        self.obj.modifiers.new("Artist mask", 'NODES').node_group = ng
        self.remove()
        np.testing.assert_array_equal(attribute_vectors(evaluated(self.obj).data.attributes["Artist output"]), before)

        self.capture()
        attr = projected_attr(self.obj)
        another = attr.name
        value = ng.nodes.new('FunctionNodeInputString')
        value.string = another
        ng.links.new(value.outputs[0], stored.inputs['Name'])
        self.remove()
        self.assertIn(another, self.obj.data.attributes)

    def test_removal_keeps_coordinates_for_material_assigned_by_geometry_nodes(self):
        self.capture()
        name = projected_attr(self.obj).name
        artist = bpy.data.materials.new("Generated surface")
        artist.use_nodes = True
        artist.node_tree.nodes.new('ShaderNodeAttribute').attribute_name = name
        ng = bpy.data.node_groups.new("Assign material procedurally", 'GeometryNodeTree')
        ng.interface.new_socket(name="Geometry", in_out='INPUT', socket_type='NodeSocketGeometry')
        ng.interface.new_socket(name="Geometry", in_out='OUTPUT', socket_type='NodeSocketGeometry')
        assign = ng.nodes.new('GeometryNodeSetMaterial')
        assign.inputs['Material'].default_value = artist
        ng.links.new(ng.nodes.new('NodeGroupInput').outputs[0], assign.inputs['Geometry'])
        ng.links.new(assign.outputs[0], ng.nodes.new('NodeGroupOutput').inputs[0])
        self.obj.modifiers.new("Procedural finish", 'NODES').node_group = ng
        self.remove()
        self.assertEqual(effective_materials(self.obj), [artist])
        self.assertIn(name, self.obj.data.attributes)

    def test_cached_still_with_broken_disk_source_stops_fresh_captures(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "cached.png"
            self.settings.image.filepath_raw = str(path)
            self.settings.image.file_format = 'PNG'
            self.settings.image.save()
            still = bpy.data.images.load(str(path), check_existing=False)
            self.settings.image = still
            self.assertEqual(tuple(still.size), (64, 64))
            path.write_bytes(b"damaged plate")
            for operator in (bpy.ops.object.capture_plate_projection, bpy.ops.object.prepare_plate_fracture):
                with self.assertRaisesRegex(RuntimeError, "decode"):
                    operator()
                self.assertFalse(self.obj.modifiers or self.obj.material_slots)

    def test_snapshot_world_alignment_with_shear(self):
        parent = bpy.data.objects.new("Scaled parent", None)
        self.scene.collection.objects.link(parent)
        parent.scale = (2.0, .8, 1.2)
        parent.rotation_euler.y = .1
        self.obj.parent = parent
        self.obj.rotation_euler.z = .5
        source = evaluated(self.obj)
        world = [tuple(source.matrix_world @ v.co) for v in source.data.vertices]
        projected = self.capture(as_copy=True)
        out = evaluated(projected)
        np.testing.assert_allclose([tuple(out.matrix_world @ v.co) for v in out.data.vertices], world, atol=1e-5)
        self.assert_reference(projected)

    def test_linked_object_and_local_object_with_library_mesh(self):
        with tempfile.TemporaryDirectory() as temp:
            path = str(Path(temp) / "linked.blend")
            bpy.data.libraries.write(path, {self.obj})
            with bpy.data.libraries.load(path, link=True) as (src, dst):
                dst.objects = src.objects
            linked = dst.objects[0]
            self.scene.collection.objects.link(linked)
            activate(linked)
            with self.assertRaisesRegex(RuntimeError, "linked"):
                bpy.ops.object.capture_plate_projection()
            new = self.capture(as_copy=True)
            self.assert_reference(new)
            original_mesh = linked.data
            self.obj.data = original_mesh
            activate(self.obj)
            self.capture()
            self.assertIsNone(self.obj.data.library)
            self.assertEqual(linked.data, original_mesh)
            self.assert_reference(self.obj)
            self.assertFalse(any(a.name.startswith("plate_") for a in linked.data.attributes))

    def test_external_camera_with_identical_name_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            path = str(Path(temp) / "projector.blend")
            bpy.data.libraries.write(path, {self.cam})
            with bpy.data.libraries.load(path, link=True) as (src, dst):
                dst.objects = src.objects
            external = dst.objects[0]
            self.assertEqual(external.name, self.cam.name)
            self.settings.camera = external
            with self.assertRaisesRegex(RuntimeError, "camera in this scene"):
                bpy.ops.object.capture_plate_projection()

    def test_no_faces_behind_camera_and_invalid_camera_clean(self):
        before = ids()
        attrs = list(self.obj.data.attributes.keys())
        self.obj.location.z = 10
        with self.assertRaisesRegex(RuntimeError, "behind"):
            bpy.ops.object.capture_plate_projection()
        self.assertEqual(ids(), before)
        self.assertEqual(list(self.obj.data.attributes.keys()), attrs)
        self.obj.location.z = 0
        self.cam.data.type = 'PANO'
        with self.assertRaisesRegex(RuntimeError, "perspective"):
            bpy.ops.object.capture_plate_projection()
        self.cam.data.type = 'PERSP'
        self.obj.data.clear_geometry()
        self.obj.data.from_pydata([(0, 0, -5)], [], [])
        with self.assertRaisesRegex(RuntimeError, "faces"):
            bpy.ops.object.capture_plate_projection(as_copy=True)
        self.assertEqual(ids(), before)
        self.assertEqual(bpy.context.active_object, self.obj)

    def test_group_build_failure_rolls_back_prior_capture_duplicates_and_copy(self):
        self.capture()
        twin = self.obj.copy()
        self.scene.collection.objects.link(twin)
        initial_ids = ids()
        initial_mesh = self.obj.data
        initial_group = capture.projection_modifier(self.obj).node_group
        initial_attrs = list(initial_mesh.attributes.keys())
        with patch.object(capture, "build_material_modifier", side_effect=ValueError("Synthetic failure")):
            for make_copy in (False, True):
                with self.assertRaisesRegex(RuntimeError, "Synthetic failure"):
                    bpy.ops.object.capture_plate_projection(as_copy=make_copy)
                self.assertEqual(ids(), initial_ids)
                self.assertEqual(self.obj.data, initial_mesh)
                self.assertEqual(capture.projection_modifier(self.obj).node_group, initial_group)
                self.assertEqual(list(initial_mesh.attributes.keys()), initial_attrs)
                self.assertEqual(bpy.context.active_object, self.obj)


if __name__ == "__main__":
    result = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(CaptureTests))
    if not result.wasSuccessful():
        raise RuntimeError("Capture regression suite failed")
