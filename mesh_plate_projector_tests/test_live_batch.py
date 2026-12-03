"""Save a live two-mesh projection and verify its footage in an extension-free process."""
import os
from pathlib import Path

import addon_utils
import bpy
import numpy as np


WORK = Path(os.environ["MPP_FIXTURES"])
MODULE = os.environ["MPP_MODULE"]
SHOT = WORK / "live-collection.blend"
FRACTURE_SHOT = WORK / "live-collection-fracture.blend"
COLORS = (((1, 0, 0), (0, 1, 0)), ((0, 0, 1), (1, 1, 0)))


def save_capture():
    bpy.ops.wm.read_factory_settings(use_empty=True)
    assert addon_utils.enable(MODULE)
    scene = bpy.context.scene
    scene.render.engine = 'CYCLES'
    scene.cycles.device = 'CPU'
    scene.cycles.samples = 1
    scene.cycles.use_denoising = False
    scene.render.resolution_x, scene.render.resolution_y = 80, 40
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = 'OPEN_EXR'
    scene.render.image_settings.color_mode = 'RGBA'
    scene.render.image_settings.color_depth = '32'
    scene.render.film_transparent = True
    camera = bpy.data.objects.new("Projection camera", bpy.data.cameras.new("Projection lens"))
    camera.data.type = 'ORTHO'
    camera.data.ortho_scale = 4
    scene.collection.objects.link(camera)
    scene.camera = camera
    settings = scene.plate_projector
    settings.target_mode = 'COLLECTIONS'
    meshes = []
    for side, x in (("Left", -1), ("Right", 1)):
        collection = bpy.data.collections.new(side)
        scene.collection.children.link(collection)
        mesh = bpy.data.meshes.new(side)
        mesh.from_pydata([(-1, -1, 0), (1, -1, 0), (1, 1, 0), (-1, 1, 0)], [], [(0, 1, 2, 3)])
        obj = bpy.data.objects.new(side, mesh)
        collection.objects.link(obj)
        obj.location = (x, 0, -4)
        settings.target_collections.add().collection = collection
        meshes.append(obj)
    for frame, halves in enumerate(COLORS, start=1001):
        plate = bpy.data.images.new("Sequence fixture", 16, 8)
        pixels = np.ones((8, 16, 4), dtype=np.float32)
        pixels[:, :8, :3], pixels[:, 8:, :3] = halves
        plate.pixels.foreach_set(pixels.ravel())
        plate.file_format = 'PNG'
        plate.filepath_raw = str(WORK / f"two-walls.{frame}.png")
        plate.save()
        bpy.data.images.remove(plate)
    settings.image = bpy.data.images.load(str(WORK / "two-walls.1001.png"))
    settings.image.source = 'SEQUENCE'
    settings.sequence_length = 2
    bpy.context.view_layer.update()
    assert bpy.ops.object.capture_plate_projection() == {'FINISHED'}
    for obj in meshes:
        assert not obj.data.uv_layers and len(obj.data.polygons) == 1
        obj.location.x *= -1
    viewer = camera.copy()
    viewer.name = "Viewing camera"
    scene.collection.objects.link(viewer)
    scene.camera = viewer
    viewer.location.x = 0.12
    bpy.data.objects.remove(camera, do_unlink=True)
    bpy.ops.wm.save_as_mainfile(filepath=str(SHOT))


def prepare_existing_capture():
    assert addon_utils.enable(MODULE)
    bpy.ops.wm.open_mainfile(filepath=str(SHOT))
    scene = bpy.context.scene
    assert "Projection camera" not in scene.objects
    scene.frame_set(2)
    scene.plate_projector.image = None
    assert bpy.ops.object.prepare_plate_fracture() == {'FINISHED'}
    assert all(not bpy.data.objects[side].modifiers for side in ("Left", "Right"))
    bpy.ops.wm.save_as_mainfile(filepath=str(FRACTURE_SHOT))
    print("PASS Prepared two previously captured walls after they moved and their projector was deleted")


def verify_render(prepared=False):
    assert not addon_utils.check(MODULE)[1]
    bpy.ops.wm.open_mainfile(filepath=str(FRACTURE_SHOT if prepared else SHOT))
    assert not addon_utils.check(MODULE)[1] and not bpy.data.objects.get("Projection camera")
    if prepared:
        assert all(not bpy.data.objects[side].modifiers for side in ("Left", "Right"))
    else:
        assert all(len(mesh.uv_layers) == 0 for mesh in bpy.data.meshes)
    scene = bpy.context.scene
    for frame, (original_left, original_right) in enumerate(COLORS, start=1):
        scene.frame_set(frame)
        scene.render.filepath = str(WORK / f"live-batch-{frame}.exr")
        bpy.ops.render.render(write_still=True)
        image = bpy.data.images.load(scene.render.filepath)
        pixels = np.empty(len(image.pixels), dtype=np.float32)
        image.pixels.foreach_get(pixels)
        rgba = pixels.reshape(40, 80, 4)
        for x, expected in ((20, original_right), (60, original_left)):
            np.testing.assert_allclose(rgba[20, x], (*expected, 1), atol=0.005, rtol=0)
        bpy.data.images.remove(image)
    print("PASS Both meshes retained and played their own portion of the plate after swapping sides and reopening without the extension")


def restore_prepared_capture():
    assert addon_utils.enable(MODULE)
    bpy.ops.wm.open_mainfile(filepath=str(FRACTURE_SHOT))
    assert bpy.ops.object.remove_plate_projection() == {'FINISHED'}
    for side in ("Left", "Right"):
        obj = bpy.data.objects[side]
        assert not obj.material_slots and not obj.modifiers
        assert all(not attr.name.startswith("plate_") for attr in obj.data.attributes)
    print("PASS Reopened intact walls restored their original slotless meshes")


def verify_upgraded_capture():
    assert addon_utils.enable(MODULE)
    bpy.ops.wm.open_mainfile(filepath=str(SHOT))
    scene = bpy.context.scene
    settings = scene.plate_projector
    assert settings.target_mode == 'COLLECTIONS'
    assert {row.collection.name for row in settings.target_collections} == {"Left", "Right"}
    objects = [bpy.data.objects[side] for side in ("Left", "Right")]
    old_keys = [obj.modifiers[-1].node_group["mesh_plate_projector_attribute"] for obj in objects]
    assert all(obj.data.attributes.get(key) for obj, key in zip(objects, old_keys))
    scene.frame_set(2)
    assert bpy.ops.object.capture_plate_projection() == {'FINISHED'}
    for obj, key in zip(objects, old_keys):
        assert key not in obj.data.attributes and obj.modifiers[-1].node_group["capture_frame"] == 2
    assert bpy.ops.object.remove_plate_projection() == {'FINISHED'}
    assert all(not obj.modifiers and not obj.data.uv_layers for obj in objects)
    print("PASS Prior version's two saved collection targets, recapture at frame 2, and batch removal")


stage = os.environ.get("MPP_STAGE")
if stage == "reopen":
    verify_render()
elif stage == "prepare_existing":
    prepare_existing_capture()
elif stage == "prepare_if_available":
    assert addon_utils.enable(MODULE)
    if "prepare_plate_fracture" in dir(bpy.ops.object):
        prepare_existing_capture()
    else:
        print("Prior release predates intact-wall captures")
elif stage == "reopen_prepared":
    verify_render(prepared=True)
elif stage == "restore_prepared":
    restore_prepared_capture()
elif stage == "upgrade_open":
    verify_upgraded_capture()
else:
    save_capture()
