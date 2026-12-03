"""Exercise the public operators, saved file, and install from disk workflow."""
import importlib
import os
from pathlib import Path
import unittest

import addon_utils
import bpy
from mathutils import Vector


MODULE = os.environ["MPP_MODULE"]
WORK = Path(os.environ["MPP_FIXTURES"])
SAVED = WORK / "projected.blend"


def setup_scene():
    bpy.ops.wm.read_factory_settings(use_empty=True)
    module = addon_utils.enable(MODULE)
    assert module and Path(module.__file__).resolve().is_relative_to(
        Path(bpy.utils.user_resource("EXTENSIONS")).resolve()
    ), "The suite must load the ZIP installed in the isolated Blender profile"
    scene = bpy.context.scene
    scene.render.engine = 'CYCLES'
    scene.cycles.samples = 1
    scene.render.resolution_x = scene.render.resolution_y = 48
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = 'OPEN_EXR'
    scene.render.image_settings.color_depth = '32'
    scene.render.film_transparent = True
    bpy.ops.mesh.primitive_plane_add(size=3)
    obj = bpy.context.object
    obj.name = "Extension QA Plane"
    cam = bpy.data.objects.new("Source camera", bpy.data.cameras.new("Source lens"))
    scene.collection.objects.link(cam)
    cam.location.z = 6
    scene.camera = cam
    bpy.context.view_layer.update()
    return scene, obj, cam


def make_plate(name="plate.1001.png", size=(8, 8)):
    path = WORK / name
    image = bpy.data.images.new("Fixture", width=size[0], height=size[1], alpha=True)
    image.pixels[:] = [0.8, 0.4, 0.1, 1.0] * (size[0] * size[1])
    image.filepath_raw = str(path)
    image.file_format = 'PNG'
    image.save()
    bpy.data.images.remove(image)
    return path


class Workflow(unittest.TestCase):
    def setUp(self):
        self.scene, self.obj, self.cam = setup_scene()
        self.settings = self.scene.plate_projector

    def test_open_relative_path_and_reuse_existing_image(self):
        path = make_plate()
        bpy.ops.wm.save_as_mainfile(filepath=str(WORK / "relative.blend"))
        self.assertEqual(bpy.ops.image.open_projection_plate(filepath="//" + path.name), {'FINISHED'})
        image = self.settings.image
        self.assertEqual(list(image.size), [8, 8])
        count = len(bpy.data.images)
        bpy.ops.image.open_projection_plate(filepath=str(path))
        self.assertEqual(self.settings.image, image)
        self.assertEqual(len(bpy.data.images), count)

    def test_corrupt_file_preserves_selected_plate_and_image_list(self):
        self.assertEqual(bpy.ops.image.open_projection_plate(filepath=str(make_plate())), {'FINISHED'})
        before = list(bpy.data.images)
        current = self.settings.image
        path = WORK / "corrupt.png"
        path.write_bytes(b"unreadable image fixture")
        with self.assertRaises(RuntimeError):
            bpy.ops.image.open_projection_plate(filepath=str(path))
        self.assertEqual(self.settings.image, current)
        self.assertEqual(list(bpy.data.images), before)

    def test_missing_file_preserves_selected_plate_and_image_list(self):
        self.assertEqual(bpy.ops.image.open_projection_plate(filepath=str(make_plate())), {'FINISHED'})
        before = list(bpy.data.images)
        current = self.settings.image
        with self.assertRaises(RuntimeError):
            bpy.ops.image.open_projection_plate(filepath=str(WORK / "missing.png"))
        self.assertEqual(self.settings.image, current)
        self.assertEqual(list(bpy.data.images), before)

    def test_reopen_loaded_sequence_preserves_artist_length(self):
        path = make_plate()
        seq = bpy.data.images.load(str(path))
        seq.source = 'SEQUENCE'
        self.settings.image = seq
        self.settings.sequence_length = 24
        self.assertEqual(bpy.ops.image.open_projection_plate(filepath=str(path)), {'FINISHED'})
        self.assertEqual(self.settings.image, seq)
        self.assertEqual(self.settings.sequence_length, 24)

    def test_reopen_cached_plate_rejects_disk_damage_and_reads_repaired_file(self):
        path = make_plate("disk.1001.png")
        self.assertEqual(bpy.ops.image.open_projection_plate(filepath=str(path)), {'FINISHED'})
        original = self.settings.image
        fallback = bpy.data.images.new("Keep selected", 4, 4)
        self.settings.image = fallback
        before = list(bpy.data.images)
        path.unlink()
        for bad_file in ("missing", "corrupt"):
            with self.subTest(bad_file=bad_file):
                if bad_file == "corrupt":
                    path.write_bytes(b"damaged plate")
                with self.assertRaises(RuntimeError):
                    bpy.ops.image.open_projection_plate(filepath=str(path))
                self.assertEqual(self.settings.image, fallback)
                self.assertEqual(list(bpy.data.images), before)
        make_plate(path.name, (16, 4))
        self.assertEqual(bpy.ops.image.open_projection_plate(filepath=str(path)), {'FINISHED'})
        self.assertEqual(self.settings.image, original)
        self.assertEqual(list(original.size), [16, 4])

    def test_reopen_packed_plate_after_source_is_removed(self):
        path = make_plate("packed.1001.png")
        self.assertEqual(bpy.ops.image.open_projection_plate(filepath=str(path)), {'FINISHED'})
        image = self.settings.image
        image.pack()
        path.unlink()
        self.settings.image = None
        self.assertEqual(bpy.ops.image.open_projection_plate(filepath=str(path)), {'FINISHED'})
        self.assertEqual(self.settings.image, image)
        self.assertEqual(list(image.size), [8, 8])

    def test_reopen_existing_plate_keeps_unsaved_paint(self):
        path = make_plate("paint.png")
        self.assertEqual(bpy.ops.image.open_projection_plate(filepath=str(path)), {'FINISHED'})
        image = self.settings.image
        image.pixels[0] = 0.02
        image.update()
        edited_pixel = image.pixels[0]
        self.assertTrue(image.is_dirty)
        self.assertEqual(bpy.ops.image.open_projection_plate(filepath=str(path)), {'FINISHED'})
        self.assertEqual(self.settings.image, image)
        self.assertEqual(image.pixels[0], edited_pixel)
        self.assertTrue(image.is_dirty)

    def test_failed_batch_recapture_preserves_existing_projection_and_retry(self):
        capture = importlib.import_module(MODULE + ".capture")
        self.settings.image = bpy.data.images.load(str(make_plate("initial.png")))
        self.settings.target_mode = 'SELECTED'
        bpy.ops.mesh.primitive_plane_add(size=1)
        peer = bpy.context.object
        self.obj.select_set(True)
        bpy.context.view_layer.objects.active = self.obj
        self.obj.data.materials.append(bpy.data.materials.new("Original face material"))
        self.assertEqual(bpy.ops.object.capture_plate_projection(), {'FINISHED'})
        self.obj.location.z = 12  # Behind the camera at z=6.
        self.scene.frame_set(9)
        self.settings.image = bpy.data.images.load(str(make_plate("new.png")))

        def state(obj):
            mod = capture.projection_modifier(obj)
            group = mod.node_group
            attr = obj.data.attributes[group[capture.TAG]]
            return (obj.data.as_pointer(), tuple(v.co[:] for v in obj.data.vertices),
                    tuple(tuple(f.vertices) for f in obj.data.polygons), list(obj.data.materials),
                    tuple(a.name for a in obj.data.attributes), tuple(v.vector[:] for v in attr.data),
                    group.as_pointer(), group["plate_material"].as_pointer(), mod.show_viewport, mod.show_render)

        before = state(self.obj)
        old_peer = capture.projection_modifier(peer).node_group[capture.TAG]
        self.assertEqual(bpy.ops.object.capture_plate_projection(), {'FINISHED'})
        self.assertEqual(state(self.obj), before)
        self.assertEqual(set(bpy.context.selected_objects), {self.obj, peer})
        self.assertEqual(bpy.context.active_object, self.obj)
        new_peer = capture.projection_modifier(peer).node_group
        self.assertNotEqual(new_peer[capture.TAG], old_peer)
        self.assertEqual(new_peer["capture_frame"], 9)
        self.assertEqual(new_peer["plate_material"].node_tree.nodes["Plate Image"].image, self.settings.image)

        self.obj.location.z = 0
        bpy.context.view_layer.update()
        self.assertEqual(bpy.ops.object.capture_plate_projection(), {'FINISHED'})
        group = capture.projection_modifier(self.obj).node_group
        self.assertEqual(group["capture_frame"], 9)
        self.assertEqual(group["plate_material"].node_tree.nodes["Plate Image"].image, self.settings.image)
        for obj in (self.obj, peer):
            self.assertEqual(len(obj.modifiers), 1)
            self.assertEqual(sum(a.name.startswith("plate_") for a in obj.data.attributes), 1)

    def check_bad_sequence_frame(self, mode):
        capture = importlib.import_module(MODULE + ".capture")
        self.settings.image = bpy.data.images.load(str(make_plate("original.png")))
        bpy.ops.object.capture_plate_projection()
        self.settings.target_mode = 'SELECTED'
        bpy.ops.mesh.primitive_plane_add(size=1)
        peer = bpy.context.object
        self.obj.select_set(True)
        original = capture.projection_modifier(self.obj).node_group
        anchor = make_plate(f"{mode}_take2.1001.left.png")
        current = anchor.with_name(anchor.name.replace("1001", "1003"))
        self.settings.image = bpy.data.images.load(str(anchor))
        self.settings.image.source = 'SEQUENCE'
        self.settings.sequence_length = 4
        self.settings.first_source_frame = 2
        self.settings.start_frame = 10
        self.settings.playback = mode
        self.scene.frame_set(11)
        before = tuple(len(ids) for ids in (bpy.data.images, bpy.data.materials, bpy.data.node_groups,
                                            bpy.data.meshes, bpy.data.objects, bpy.data.collections))
        for failure, as_copy in (("missing", False), ("corrupt", True)):
            if failure == "corrupt":
                current.write_bytes(b"broken sequence frame")
            with self.assertRaisesRegex(RuntimeError, r"1003\.left\.png"):
                bpy.ops.object.capture_plate_projection(as_copy=as_copy)
            self.assertEqual(capture.projection_modifier(self.obj).node_group, original)
            self.assertFalse(capture.projection_modifier(peer))
            self.assertEqual(set(bpy.context.selected_objects), {self.obj, peer})
            self.assertEqual(bpy.context.active_object, peer)
            self.assertEqual(before, tuple(len(ids) for ids in (bpy.data.images, bpy.data.materials,
                             bpy.data.node_groups, bpy.data.meshes, bpy.data.objects, bpy.data.collections)))

        make_plate(current.name)
        anchor.unlink()  # Only the displayed frame is required at capture.
        self.assertEqual(bpy.ops.object.capture_plate_projection(), {'FINISHED'})
        self.assertTrue(all(capture.projection_modifier(obj) for obj in (self.obj, peer)))

    def test_missing_corrupt_and_repaired_held_sequence_frame(self):
        self.check_bad_sequence_frame('HOLD')

    def test_missing_corrupt_and_repaired_playing_sequence_frame(self):
        self.check_bad_sequence_frame('PLAY')

    def test_sequence_frame_preflight_matches_blender_filenames(self):
        source = bpy.data.textures.new("Reference ImageUser", type='IMAGE')
        try:
            for name, first in (("unnumbered.png", 1), ("digits0000.png", 0),
                                ("shot12_take2.1001.left.png", 1001), ("shot23.v2.0001.png", 1)):
                with self.subTest(name=name):
                    anchor = make_plate(name)
                    image = bpy.data.images.load(str(anchor))
                    image.source = 'SEQUENCE'
                    self.settings.image = image
                    self.settings.sequence_length = 3
                    self.settings.playback = 'HOLD'
                    self.settings.start_frame = 1
                    self.settings.first_source_frame = 1
                    self.scene.frame_set(3)
                    source.image_user.frame_current = first + 2
                    expected = Path(image.filepath_from_user(image_user=source.image_user))
                    self.assertFalse(expected.exists())
                    with self.assertRaises(RuntimeError) as caught:
                        bpy.ops.object.capture_plate_projection()
                    self.assertIn(expected.name, str(caught.exception))
                    make_plate(expected.name)
                    self.assertEqual(bpy.ops.object.capture_plate_projection(), {'FINISHED'})
        finally:
            bpy.data.textures.remove(source)

    def test_explicit_camera_override_and_scene_camera_fallback(self):
        self.settings.image = bpy.data.images.load(str(make_plate()))
        self.assertEqual(bpy.ops.object.capture_plate_projection(), {'FINISHED'})
        capture = importlib.import_module(MODULE + ".capture")
        group = capture.projection_modifier(self.obj).node_group
        self.assertEqual(group["source_camera"], self.cam.name)
        override = self.cam.copy()
        self.scene.collection.objects.link(override)
        self.settings.camera = override
        self.assertEqual(bpy.ops.object.capture_plate_projection(), {'FINISHED'})
        self.assertEqual(capture.projection_modifier(self.obj).node_group['source_camera'], override.name)
        self.assertEqual(bpy.ops.object.remove_plate_projection(), {'FINISHED'})
        self.assertFalse(capture.projection_modifier(self.obj))

    def test_camera_validation_and_mesh_poll(self):
        self.settings.image = bpy.data.images.load(str(make_plate()))
        self.scene.camera = None
        with self.assertRaisesRegex(RuntimeError, "camera"):
            bpy.ops.object.capture_plate_projection()
        self.scene.camera = self.cam
        self.cam.data.type = 'PANO'
        with self.assertRaisesRegex(RuntimeError, "perspective or orthographic"):
            bpy.ops.object.capture_plate_projection()
        bpy.context.view_layer.objects.active = self.cam
        self.assertFalse(bpy.ops.object.capture_plate_projection.poll())
        self.assertFalse(bpy.ops.object.export_plate_uv_texture.poll())
        self.assertFalse(bpy.ops.object.remove_plate_projection.poll())

    def test_unregister_reregister(self):
        collection = bpy.data.collections.new("Saved wall targets")
        self.scene.collection.children.link(collection)
        collection.objects.link(self.obj)
        self.settings.target_mode = 'COLLECTIONS'
        self.settings.target_collections.add().collection = collection
        plate = bpy.data.images.load(str(make_plate("persist.png")))
        self.settings.image = plate
        self.assertEqual(bpy.ops.object.prepare_plate_fracture(), {'FINISHED'})
        projected = self.obj.material_slots[self.obj.data.polygons[0].material_index].material
        for _ in range(2):
            addon_utils.disable(MODULE)
            self.assertFalse(hasattr(bpy.types.Scene, "plate_projector"))
            self.assertIsNotNone(addon_utils.enable(MODULE))
            settings = self.scene.plate_projector
            self.assertEqual(settings.image, plate)
            self.assertEqual(settings.target_mode, 'COLLECTIONS')
            self.assertEqual(settings.target_collections[0].collection, collection)
            self.assertEqual(self.obj.material_slots[self.obj.data.polygons[0].material_index].material, projected)
            self.assertTrue(bpy.ops.object.remove_plate_projection.poll())
        self.assertEqual(bpy.ops.object.remove_plate_projection(), {'FINISHED'})

    def test_save_for_independent_reopen(self):
        self.settings.image = bpy.data.images.load(str(make_plate()))
        self.settings.image.pack()
        self.assertEqual(bpy.ops.object.capture_plate_projection(), {'FINISHED'})
        # Pick a different viewing camera, then remove the camera that made the capture.
        viewer = self.cam.copy()
        self.scene.collection.objects.link(viewer)
        viewer.location.x = 0.7
        viewer.rotation_euler = (Vector((0, 0, 0)) - viewer.location).to_track_quat('-Z', 'Y').to_euler()
        self.scene.camera = viewer
        bpy.data.objects.remove(self.cam, do_unlink=True)
        self.scene.render.filepath = str(WORK / "before.exr")
        bpy.ops.render.render(write_still=True)
        bpy.ops.wm.save_as_mainfile(filepath=str(SAVED))


def verify_without_extension():
    import numpy as np
    assert not addon_utils.check(MODULE)[1]
    bpy.ops.wm.open_mainfile(filepath=str(SAVED))
    assert not addon_utils.check(MODULE)[1]
    scene = bpy.context.scene
    plane = bpy.data.objects["Extension QA Plane"]
    assert len(plane.data.vertices) == 4 and len(plane.data.polygons) == 1
    scene.render.filepath = str(WORK / "after.exr")
    bpy.ops.render.render(write_still=True)
    arrays = []
    for filename in ("before.exr", "after.exr"):
        image = bpy.data.images.load(str(WORK / filename))
        array = np.empty(len(image.pixels), dtype=np.float32)
        image.pixels.foreach_get(array)
        arrays.append(array.reshape(48, 48, 4))
    np.testing.assert_allclose(arrays[0], arrays[1], atol=0.0001, rtol=0)
    assert arrays[1][24, 24, 0] > 0.15 and arrays[1][24, 24, 3] > 0.99
    assert arrays[1][0, 0, 3] < 0.01
    print("PASS Saved single quad renders identically with the projector deleted and extension disabled")


if __name__ == "__main__":
    stage = os.environ.get("MPP_STAGE")
    if stage == "legacy_save":
        scene, obj, cam = setup_scene()
        scene.plate_projector.image = bpy.data.images.load(str(make_plate("legacy.png")))
        assert bpy.ops.object.capture_plate_projection() == {'FINISHED'}
        bpy.ops.wm.save_as_mainfile(filepath=str(WORK / "legacy.blend"))
    elif stage == "legacy_open":
        assert addon_utils.enable(MODULE)
        bpy.ops.wm.open_mainfile(filepath=str(WORK / "legacy.blend"))
        assert bpy.ops.object.export_plate_uv_texture(
            filepath=str(WORK / "legacy-uv.png"), width=32, height=32) == {'FINISHED'}
        assert bpy.ops.object.capture_plate_projection() == {'FINISHED'}
        assert bpy.ops.object.remove_plate_projection() == {'FINISHED'}
        print("PASS Export, recapture and removal using the previous release's saved mesh")
    elif stage == "reopen":
        verify_without_extension()
    else:
        result = unittest.TextTestRunner(verbosity=2).run(
            unittest.defaultTestLoader.loadTestsFromTestCase(Workflow))
        if not result.wasSuccessful():
            raise RuntimeError("Public workflow regression suite failed")
