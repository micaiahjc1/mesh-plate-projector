"""Public-operator integration tests for selected meshes and collection targets."""
import importlib
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

import addon_utils
import bpy
from bpy_extras.object_utils import world_to_camera_view
from mathutils import Vector
import numpy as np


MODULE = os.environ.get("MPP_MODULE", "mesh_plate_projector")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class BatchProjection(unittest.TestCase):
    def setUp(self):
        bpy.ops.wm.read_factory_settings(use_empty=True)
        if MODULE.startswith("bl_ext."):
            self.assertIsNotNone(addon_utils.enable(MODULE, default_set=False))
        elif not hasattr(bpy.types.Scene, "plate_projector"):
            importlib.import_module(MODULE).register()
        self.capture_module = importlib.import_module(MODULE + ".capture")
        self.scene = bpy.context.scene
        self.scene.render.engine = 'CYCLES'
        self.settings = self.scene.plate_projector
        self.camera = bpy.data.objects.new("Projector", bpy.data.cameras.new("Projector"))
        self.scene.collection.objects.link(self.camera)
        self.scene.camera = self.camera
        self.settings.image = bpy.data.images.new("Plate", 128, 128, float_buffer=True)
        self.folder = tempfile.TemporaryDirectory(dir=os.environ.get("MPP_FIXTURES", os.getcwd()))
        self.addCleanup(self.folder.cleanup)

    def collection(self, name, parent=None):
        coll = bpy.data.collections.new(name)
        (parent or self.scene.collection).children.link(coll)
        return coll

    def plane(self, name, collection=None, x=0, front=True):
        mesh = bpy.data.meshes.new(name + " geometry")
        mesh.from_pydata([(-1, -1, 0), (1, -1, 0), (1, 1, 0), (-1, 1, 0)],
                         [], [(0, 1, 2, 3)])
        obj = bpy.data.objects.new(name, mesh)
        obj.location = (x, 0, -5 if front else 5)
        (collection or self.scene.collection).objects.link(obj)
        return obj

    def select(self, objects, active=None):
        bpy.context.view_layer.update()
        for obj in list(bpy.context.selected_objects):
            obj.select_set(False)
        for obj in objects:
            obj.select_set(True)
        bpy.context.view_layer.objects.active = active
        bpy.context.view_layer.update()

    def use_collections(self, *collections):
        self.settings.target_mode = 'COLLECTIONS'
        self.settings.target_collections.clear()
        for coll in collections:
            self.settings.target_collections.add().collection = coll
        bpy.context.view_layer.update()

    def capture(self, as_copy=False):
        self.assertEqual(bpy.ops.object.capture_plate_projection(as_copy=as_copy), {'FINISHED'})
        bpy.context.view_layer.update()

    def projected(self, obj):
        return self.capture_module.projection_modifier(obj)

    def output_collections(self):
        return [c for c in self.scene.collection.children if c.get("mesh_plate_projector_output")]

    def assert_pinned(self, obj):
        mod = self.projected(obj)
        self.assertIsNotNone(mod, obj.name)
        attr = obj.data.attributes[mod.node_group[self.capture_module.TAG]]
        for item, vertex in zip(attr.data, obj.data.vertices):
            ref = world_to_camera_view(self.scene, self.camera, obj.matrix_world @ vertex.co)
            u, v, depth = item.vector
            np.testing.assert_allclose((u / depth, v / depth, depth), (ref.x, ref.y, ref.z),
                                       rtol=2e-5, atol=2e-6, err_msg=obj.name)

    def test_active_mode_remains_single_mesh_with_multiple_selected(self):
        left, right = self.plane("Left"), self.plane("Right")
        self.assertEqual(self.settings.target_mode, 'ACTIVE')
        self.select([left, right], right)
        self.capture()
        self.assertIsNone(self.projected(left))
        self.assert_pinned(right)
        self.assertEqual(set(bpy.context.selected_objects), {left, right})

    def test_hidden_active_mesh_cannot_be_changed_until_revealed(self):
        obj = self.plane("Hidden active wall")
        self.select([obj], obj)
        self.capture()
        group = self.projected(obj).node_group
        obj.hide_set(True)
        bpy.context.view_layer.update()
        self.assertEqual(bpy.context.active_object, obj)
        for op in (bpy.ops.object.capture_plate_projection, bpy.ops.object.prepare_plate_fracture,
                   bpy.ops.object.remove_plate_projection):
            self.assertFalse(op.poll(), op.idname())
        self.assertEqual(self.projected(obj).node_group, group)
        obj.hide_set(False)
        obj.select_set(False)
        bpy.context.view_layer.update()
        self.assertEqual(bpy.context.active_object, obj)
        self.assertEqual(bpy.ops.object.remove_plate_projection(), {'FINISHED'})
        self.assertIsNone(self.projected(obj))

    def test_local_collection_filter_uses_target_membership_in_current_viewport(self):
        chosen, other = self.collection("Chosen wall"), self.collection("Other wall")
        shared = self.plane("Shared wall", chosen)
        other.objects.link(shared)
        self.use_collections(chosen)
        window = bpy.context.window
        area = next(a for a in window.screen.areas if a.type == 'VIEW_3D')
        region = next(r for r in area.regions if r.type == 'WINDOW')
        with bpy.context.temp_override(window=window, area=area, region=region):
            viewport = area.spaces.active
            viewport.use_local_collections = True
            self.assertEqual(bpy.ops.object.hide_collection(collection_index=2), {'FINISHED'})
            self.assertTrue(shared.visible_get(viewport=viewport))
            self.assertFalse(bpy.ops.object.capture_plate_projection.poll())
            self.assertEqual(bpy.ops.object.hide_collection(collection_index=1), {'FINISHED'})
            self.capture()
            self.assert_pinned(shared)

    def test_selected_meshes_with_active_camera_and_shared_data(self):
        source = self.plane("Left", x=-1)
        other = source.copy()
        other.name = "Right"
        other.location.x = 1
        self.scene.collection.objects.link(other)
        bystander = source.copy()
        self.scene.collection.objects.link(bystander)
        original_data = bystander.data
        self.settings.target_mode = 'SELECTED'
        self.select([self.camera, source, other], self.camera)
        self.assertTrue(bpy.ops.object.capture_plate_projection.poll())
        self.capture()
        self.assert_pinned(source)
        self.assert_pinned(other)
        self.assertEqual(len({source.data, other.data, original_data}), 3)
        self.assertEqual(bystander.data, original_data)
        self.assertIsNone(self.projected(bystander))
        self.assertFalse(any(a.name.startswith("plate_") for a in original_data.attributes))
        self.assertEqual(set(bpy.context.selected_objects), {self.camera, source, other})
        self.assertEqual(bpy.context.active_object, self.camera)

    def test_batch_recapture_and_remove_respect_target_scope(self):
        a, b, outside = [self.plane(name) for name in ("A", "B", "Other")]
        self.select([outside], outside)
        self.capture()
        other_group = self.projected(outside).node_group
        self.settings.target_mode = 'SELECTED'
        self.select([a, b], a)
        self.capture()
        old_attrs = {o: self.projected(o).node_group[self.capture_module.TAG] for o in (a, b)}
        self.scene.frame_set(12)
        self.camera.location.x = 1.4
        self.camera.data.shift_x = .17
        self.capture()
        for obj in (a, b):
            self.assert_pinned(obj)
            self.assertEqual(self.projected(obj).node_group["capture_frame"], 12)
            self.assertNotIn(old_attrs[obj], obj.data.attributes)
            self.assertEqual(sum(m.type == 'NODES' for m in obj.modifiers), 1)
        self.assertEqual(bpy.ops.object.remove_plate_projection(), {'FINISHED'})
        self.assertFalse(any(self.projected(o) for o in (a, b)))
        self.assertFalse(bpy.ops.object.remove_plate_projection.poll())
        self.assertEqual(self.projected(outside).node_group, other_group)
        self.assertEqual(set(bpy.context.selected_objects), {a, b})
        self.assertEqual(bpy.context.active_object, a)

    def test_recursive_overlapping_collections_visit_each_mesh_once(self):
        first = self.collection("Facade")
        child = self.collection("Windows", first)
        second = self.collection("Street")
        direct = self.plane("Wall", first)
        nested = self.plane("Glass", child)
        shared = self.plane("Trim", second)
        child.objects.link(shared)
        outside = self.plane("Other")
        self.use_collections(first, child, second, first)
        self.assertTrue(self.settings.include_children)
        self.select([], None)
        self.capture(as_copy=True)
        outputs = self.output_collections()
        self.assertEqual(len(outputs), 1)
        copies = set(outputs[0].objects)
        self.assertEqual(len(copies), 3)
        self.assertEqual(copies, set(bpy.context.selected_objects))
        for copy in copies:
            self.assert_pinned(copy)
        self.assertFalse(any(self.projected(o) for o in (direct, nested, shared, outside)))

    def test_direct_collection_members_only_and_out_of_scope_active(self):
        first, second = self.collection("Walls"), self.collection("Ground")
        child = self.collection("Doors", first)
        a, b = self.plane("Wall", first), self.plane("Floor", second)
        nested = self.plane("Door", child)
        self.use_collections(first, second)
        self.settings.include_children = False
        self.select([self.camera], self.camera)
        self.capture()
        self.assert_pinned(a)
        self.assert_pinned(b)
        self.assertIsNone(self.projected(nested))
        self.assertEqual(set(bpy.context.selected_objects), {self.camera})
        self.assertEqual(bpy.context.active_object, self.camera)
        self.assertEqual(bpy.ops.object.remove_plate_projection(), {'FINISHED'})
        self.assertFalse(any(self.projected(o) for o in (a, b)))

    def test_256_rigid_chunks_keep_cut_faces_and_physics(self):
        wall = self.collection("Wall chunks")
        exterior = bpy.data.materials.new("Facade")
        interior = bpy.data.materials.new("Cut concrete")
        bpy.ops.mesh.primitive_cube_add(size=.18)
        first = bpy.context.object
        self.scene.collection.objects.unlink(first)
        source = first.data
        source.materials.append(exterior)
        source.materials.append(interior)
        for polygon in source.polygons:
            polygon.material_index = int(polygon.normal.z < .9)
        shards = []
        for i in range(256):
            shard = first if i == 0 else bpy.data.objects.new(f"Chunk {i}", source)
            wall.objects.link(shard)
            shard.location = (((i % 16) - 7.5) * .19, ((i // 16) - 7.5) * .19, -6)
            shards.append(shard)
        self.select(shards, first)
        self.assertEqual(bpy.ops.rigidbody.objects_add(type='ACTIVE'), {'FINISHED'})
        for shard in shards:
            shard.rigid_body.collision_shape = 'BOX'
        self.use_collections(wall)
        self.settings.keep_material = interior
        before = len(bpy.data.materials), len(bpy.data.node_groups)
        start = time.monotonic()
        self.capture()
        elapsed = time.monotonic() - start
        graph = bpy.context.evaluated_depsgraph_get()
        for shard in shards:
            self.assert_pinned(shard)
            evaluated = shard.evaluated_get(graph)
            materials = [evaluated.material_slots[p.material_index].material.original
                         for p in evaluated.data.polygons]
            self.assertEqual(materials.count(interior), 5)
            self.assertIn(self.projected(shard).node_group["plate_material"], materials)
        for frame in range(2, 17):
            self.scene.frame_set(frame)
        graph = bpy.context.evaluated_depsgraph_get()
        self.assertTrue(all(s.evaluated_get(graph).matrix_world.translation.z < -6.5 for s in shards))
        self.assertEqual(bpy.ops.object.remove_plate_projection(), {'FINISHED'})
        self.assertEqual((len(bpy.data.materials), len(bpy.data.node_groups)), before)
        self.assertTrue(all(not self.projected(s) and s.rigid_body.type == 'ACTIVE' for s in shards))
        print(f"Verified 256 simulated box shards, 2048 projected vertices and 1280 preserved cut faces. Capture took {elapsed:.2f} seconds.")

    def test_collection_visibility_and_mesh_filter(self):
        root = self.collection("Set")
        excluded = self.collection("Excluded", root)
        visible = self.plane("Visible", root)
        eye = self.plane("Hidden with H", root)
        monitor = self.plane("Disabled in viewport", root)
        excluded_mesh = self.plane("Excluded mesh", excluded)
        root.objects.link(self.camera)
        bpy.context.view_layer.update()
        eye.hide_set(True)
        monitor.hide_viewport = True
        bpy.context.view_layer.layer_collection.children[root.name].children[excluded.name].exclude = True
        self.use_collections(root)
        self.capture()
        self.assert_pinned(visible)
        self.assertFalse(any(self.projected(o) for o in (eye, monitor, excluded_mesh, self.camera)))

    def test_mesh_visible_elsewhere_does_not_leak_into_hidden_target_path(self):
        target, other = self.collection("Target"), self.collection("Other")
        member = self.plane("Shared wall", target)
        other.objects.link(member)
        visible = self.plane("Selected floor")
        self.use_collections(target)
        self.select([visible], visible)
        path = bpy.context.view_layer.layer_collection.children[target.name]
        for owner, property_name in [(path, "exclude"), (path, "hide_viewport"), (target, "hide_viewport")]:
            with self.subTest(property_name=property_name, owner=type(owner).__name__):
                setattr(owner, property_name, True)
                bpy.context.view_layer.update()
                self.assertTrue(member.visible_get())
                self.assertFalse(bpy.ops.object.capture_plate_projection.poll())
                self.assertIsNone(self.projected(member))
                self.assertIsNone(self.projected(visible))
                setattr(owner, property_name, False)
                bpy.context.view_layer.update()
        self.capture()
        self.assert_pinned(member)
        self.assertIsNone(self.projected(visible))

    def test_collection_targets_follow_current_view_layer(self):
        a, b = self.collection("Architecture"), self.collection("Street")
        left, right = self.plane("Wall", a), self.plane("Ground", b)
        first = bpy.context.window.view_layer
        second = self.scene.view_layers.new("Street only")
        first.layer_collection.children[b.name].exclude = True
        second.layer_collection.children[a.name].exclude = True
        self.use_collections(a, b)
        self.capture()
        self.assert_pinned(left)
        self.assertIsNone(self.projected(right))
        bpy.context.window.view_layer = second
        self.scene.frame_set(2)
        self.assertFalse(bpy.ops.object.remove_plate_projection.poll())
        self.capture()
        self.assert_pinned(right)
        self.assertEqual(self.projected(right).node_group["capture_frame"], 2)
        self.assertEqual(self.projected(left).node_group["capture_frame"], 1)
        self.assertEqual(bpy.ops.object.remove_plate_projection(), {'FINISHED'})
        self.assertIsNone(self.projected(right))
        self.assertIsNotNone(self.projected(left))
        bpy.context.window.view_layer = first
        self.assertTrue(bpy.ops.object.remove_plate_projection.poll())

    def test_multiply_linked_child_uses_visible_chosen_path(self):
        facade, interior = self.collection("Facade"), self.collection("Interior")
        shared = self.collection("Shared trim", facade)
        interior.children.link(shared)
        trim = self.plane("Trim", shared)
        self.use_collections(facade)
        hidden_path = bpy.context.view_layer.layer_collection.children[facade.name].children[shared.name]
        hidden_path.hide_viewport = True
        bpy.context.view_layer.update()
        self.assertTrue(trim.visible_get())
        self.assertFalse(bpy.ops.object.capture_plate_projection.poll())
        self.use_collections(shared, facade, interior)
        self.capture(as_copy=True)
        output, = self.output_collections()
        copy, = output.objects
        self.assert_pinned(copy)
        self.assertIsNone(self.projected(trim))

    def test_nested_explicit_target_inside_generated_output(self):
        root = self.collection("Sequence")
        output = self.collection("Earlier copies", root)
        output["mesh_plate_projector_output"] = True
        take = self.collection("Chosen take", output)
        sibling = self.collection("Other take", output)
        a, b = self.plane("Source", root), self.plane("Picked mesh", take)
        c = self.plane("Unpicked mesh", sibling)
        self.use_collections(root, take)
        self.capture()
        self.assert_pinned(a)
        self.assert_pinned(b)
        self.assertIsNone(self.projected(c))

    def test_empty_foreign_and_nonmesh_collection_have_no_targets(self):
        foreign_scene = bpy.data.scenes.new("Another scene")
        foreign = self.collection("Foreign", foreign_scene.collection)
        obj = self.plane("Foreign mesh", foreign)
        empty = self.collection("Empty")
        cameras = self.collection("Cameras")
        cameras.objects.link(self.camera)
        for targets in [(), (empty,), (foreign,), (cameras,)]:
            with self.subTest(targets=targets):
                self.use_collections(*targets)
                self.assertFalse(bpy.ops.object.capture_plate_projection.poll())
                self.assertFalse(bpy.ops.object.remove_plate_projection.poll())
        self.assertIsNone(self.projected(obj))

    def test_batch_copy_freezes_visible_geometry_and_preserves_source_selection_identity(self):
        a, b = self.plane("A", x=-1), self.plane("B", x=1)
        array = b.modifiers.new("Second panel", 'ARRAY')
        array.count = 2
        self.settings.target_mode = 'SELECTED'
        self.select([a, b, self.camera], b)
        self.capture(as_copy=True)
        outputs = self.output_collections()
        self.assertEqual(len(outputs), 1)
        copies = set(outputs[0].objects)
        self.assertEqual(copies, set(bpy.context.selected_objects))
        self.assertEqual(len(copies), 2)
        active_copy = bpy.context.active_object
        self.assertIn(active_copy, copies)
        self.assertEqual(len(active_copy.data.polygons), 2)
        self.assertAlmostEqual(active_copy.matrix_world.translation.x, 1)
        self.assertFalse(any(self.projected(o) for o in (a, b)))
        array.count = 3
        bpy.context.view_layer.update()
        self.assertEqual(len(active_copy.data.polygons), 2)
        self.assertEqual(len(b.evaluated_get(bpy.context.evaluated_depsgraph_get()).data.polygons), 3)

    def test_collection_copy_branches_skipped_until_explicitly_targeted(self):
        root = self.collection("Source group")
        source = self.plane("Wall", root)
        self.use_collections(root)
        self.capture(as_copy=True)
        output, = self.output_collections()
        first_copy, = output.objects
        root.children.link(output)
        self.scene.collection.children.unlink(output)
        previous = self.projected(first_copy).node_group[self.capture_module.TAG]
        self.capture(as_copy=True)
        self.assertEqual(len(self.output_collections()[0].objects), 1)
        self.assertEqual(self.projected(first_copy).node_group[self.capture_module.TAG], previous)
        self.use_collections(output)
        self.capture()
        self.assertNotEqual(self.projected(first_copy).node_group[self.capture_module.TAG], previous)
        self.assertIsNone(self.projected(source))

    def test_mixed_batch_failure_retains_valid_capture_and_retries_cleanly(self):
        good, bad = self.plane("Visible"), self.plane("Behind", front=False)
        self.select([good, bad], bad)
        self.settings.target_mode = 'SELECTED'
        self.capture()
        self.assert_pinned(good)
        self.assertIsNone(self.projected(bad))
        self.assertEqual(bpy.context.active_object, bad)
        self.assertFalse(any(a.name.startswith("plate_") for a in bad.data.attributes))
        bad.location.z = -6
        bpy.context.view_layer.update()
        self.capture()
        self.assert_pinned(bad)
        self.assertEqual(len(good.modifiers), 1)

    def test_partial_copy_failure_selects_only_valid_copies(self):
        good, bad = self.plane("Front"), self.plane("Behind", front=False)
        self.settings.target_mode = 'SELECTED'
        self.select([good, bad], bad)
        self.capture(as_copy=True)
        output, = self.output_collections()
        copy, = output.objects
        self.assertEqual(bpy.context.active_object, copy)
        self.assertEqual(bpy.context.selected_objects, [copy])
        self.assert_pinned(copy)
        self.assertFalse(any(self.projected(o) for o in (good, bad)))

    def test_all_targets_fail_without_copy_or_capture_debris(self):
        a, b = self.plane("Behind one", front=False), self.plane("Behind two", front=False)
        self.settings.target_mode = 'SELECTED'
        self.select([a, b], b)
        def ids():
            return {v.as_pointer() for group in (bpy.data.objects, bpy.data.meshes,
                    bpy.data.materials, bpy.data.node_groups, bpy.data.collections) for v in group}
        before = ids()
        for as_copy in (False, True):
            with self.subTest(as_copy=as_copy):
                with self.assertRaisesRegex(RuntimeError, "(?i)behind"):
                    bpy.ops.object.capture_plate_projection(as_copy=as_copy)
                self.assertEqual(ids(), before)
                self.assertEqual(bpy.context.active_object, b)
                self.assertEqual(set(bpy.context.selected_objects), {a, b})

    def test_saved_target_collections_and_child_setting_roundtrip(self):
        a, b = self.collection("A"), self.collection("B")
        self.plane("One", a)
        self.plane("Two", b)
        self.use_collections(a, b)
        self.settings.include_children = False
        self.settings.image.pack()
        path = str(Path(self.folder.name) / "targets.blend")
        bpy.ops.wm.save_as_mainfile(filepath=path)
        bpy.ops.wm.open_mainfile(filepath=path)
        settings = bpy.context.scene.plate_projector
        self.assertEqual(settings.target_mode, 'COLLECTIONS')
        self.assertFalse(settings.include_children)
        self.assertEqual([item.collection.name for item in settings.target_collections], ["A", "B"])
        self.capture()
        self.assertTrue(all(self.projected(bpy.data.objects[name]) for name in ["One", "Two"]))

    def test_cycles_seam_between_separate_tilted_quads(self):
        # A red/green UV ramp renders to screen x/y when both receivers accurately
        # reproduce the same camera projection. This tests the shared seam directly.
        panels = []
        for name, bounds in [('Left', (-3., 0.)), ('Right', (0., 3.))]:
            obj = self.plane(name)
            for vertex, (x, y) in zip(obj.data.vertices, [
                    (bounds[0], -2), (bounds[1], -2), (bounds[1], 2), (bounds[0], 2)]):
                vertex.co = (x, y, -.36 * x)
            obj.data.update()
            panels.append(obj)
        plate = self.settings.image
        rgba = np.ones((128, 128, 4), np.float32)
        centers = (np.arange(128) + .5) / 128
        rgba[:, :, 0] = centers[None, :]
        rgba[:, :, 1] = centers[:, None]
        plate.pixels.foreach_set(rgba.ravel())
        plate.update()
        self.camera.location = (.18, -.12, .25)
        self.camera.rotation_euler.y = .055
        self.camera.data.shift_x = .06
        self.camera.data.lens = 50
        self.scene.cycles.samples = 4
        self.scene.cycles.device = 'CPU'
        self.scene.cycles.use_denoising = False
        self.scene.render.film_transparent = True
        self.scene.render.resolution_x, self.scene.render.resolution_y = 96, 64
        self.scene.render.resolution_percentage = 100
        self.scene.render.image_settings.file_format = 'OPEN_EXR'
        self.scene.render.image_settings.color_depth = '32'
        self.scene.render.image_settings.color_mode = 'RGBA'
        self.settings.target_mode = 'SELECTED'
        self.select(panels, panels[0])
        self.capture()
        for obj in panels:
            self.assertEqual(len(obj.data.polygons), 1)
            self.assert_pinned(obj)
        self.scene.render.filepath = str(Path(self.folder.name) / "two-panels.exr")
        bpy.ops.render.render(write_still=True)
        image = bpy.data.images.load(self.scene.render.filepath, check_existing=False)
        buf = np.empty(len(image.pixels), dtype=np.float32)
        image.pixels.foreach_get(buf)
        buf = buf.reshape((64, 96, 4))
        seam = world_to_camera_view(self.scene, self.camera, Vector((0, 0, -5)))
        seam_x, seam_y = int(96 * seam.x), int(64 * seam.y)
        self.assertTrue(20 < seam_x < 76 and 10 < seam_y < 54)
        ys, xs = np.mgrid[seam_y - 4:seam_y + 5, seam_x - 20:seam_x + 21]
        observed = buf[ys, xs]
        expected = np.stack(((xs + .5) / 96, (ys + .5) / 64), axis=-1)
        err = np.max(np.abs(observed[:, :, :2] - expected), axis=-1)
        self.assertGreater(observed[:, :, 3].min(), .99)
        self.assertLess(np.quantile(err, .99), .012)
        self.assertLess(err[:, 19:22].max(), .018)
        print(f"Two-quad seam: {err.size} pixels, 99th percentile UV error {np.quantile(err, .99):.5f}")


if __name__ == "__main__":
    result = unittest.TextTestRunner(verbosity=2).run(
        unittest.defaultTestLoader.loadTestsFromTestCase(BatchProjection))
    if not result.wasSuccessful():
        raise RuntimeError("Multi-mesh regression suite failed")
