"""Test fracture interior shading through Blender's public capture operators and Cycles."""
import importlib
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

import addon_utils
import bpy
import numpy as np


MODULE = os.environ.get("MPP_MODULE", "mesh_plate_projector")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class CutMaterialTests(unittest.TestCase):
    def setUp(self):
        bpy.ops.wm.read_factory_settings(use_empty=True)
        if MODULE.startswith("bl_ext."):
            self.assertIsNotNone(addon_utils.enable(MODULE, default_set=False))
        elif not hasattr(bpy.types.Scene, "plate_projector"):
            importlib.import_module(MODULE).register()
        self.scene = bpy.context.scene
        self.scene.render.engine = 'CYCLES'
        self.scene.camera = bpy.data.objects.new("Projector", bpy.data.cameras.new("Lens"))
        self.scene.collection.objects.link(self.scene.camera)
        self.scene.camera.data.type = 'ORTHO'
        self.scene.camera.data.ortho_scale = 2.4
        self.settings = self.scene.plate_projector
        self.settings.image = bpy.data.images.new("Plate", 8, 8, float_buffer=True)
        self.settings.image.pixels[:] = [0.8, 0.1, 0.2, 1.0] * 64
        self.settings.image.pack()
        self.cut = bpy.data.materials.new("Cut concrete")
        self.skin = bpy.data.materials.new("Original surface")
        self.tmp = tempfile.TemporaryDirectory(dir=os.environ.get("MPP_FIXTURES", os.getcwd()))
        self.addCleanup(self.tmp.cleanup)

    def receiver(self, name, materials, indices=(0, 1)):
        mesh = bpy.data.meshes.new(name)
        mesh.from_pydata([(-1,-1,0), (0,-1,0), (1,-1,0), (-1,1,0), (0,1,0), (1,1,0)],
                         [], [(0,1,4,3), (1,2,5,4)])
        for mat in materials:
            mesh.materials.append(mat)
        for face, idx in zip(mesh.polygons, indices):
            face.material_index = idx
        obj = bpy.data.objects.new(name, mesh)
        self.scene.collection.objects.link(obj)
        obj.location.z = -4
        bpy.context.view_layer.update()
        obj.select_set(True)
        bpy.context.view_layer.objects.active = obj
        return obj

    @staticmethod
    def effective_materials(obj):
        bpy.context.view_layer.update()
        obj = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
        return [obj.material_slots[p.material_index].material.original for p in obj.data.polygons]

    def capture(self, as_copy=False):
        self.assertEqual(bpy.ops.object.capture_plate_projection(as_copy=as_copy), {'FINISHED'})
        return bpy.context.active_object

    def projected(self, obj):
        return obj.modifiers[-1].node_group["plate_material"]

    def capture_report(self, as_copy=False):
        # bpy.ops returns a status set; drive the same execute method with
        # a recorder to assert the report's severity as well as its text.
        reports = []
        reporter = SimpleNamespace(as_copy=as_copy, report=lambda level, text: reports.append((level, text)))
        capture = importlib.import_module(MODULE + ".capture")
        self.assertEqual(capture.PLATEPROJECTOR_OT_capture.execute(reporter, bpy.context), {'FINISHED'})
        self.assertEqual(len(reports), 1)
        return reports[0]

    def test_capture_reports_zero_or_all_faces_protected(self):
        obj = self.receiver("Shell", [self.skin, self.skin])
        self.settings.keep_material = self.cut
        level, text = self.capture_report()
        self.assertEqual(level, {'WARNING'})
        self.assertIn("Kept 0 of 2 faces", text)
        self.assertIn("Choose the material assigned", text)
        self.assertEqual(self.effective_materials(obj), [self.projected(obj)] * 2)
        for slot in obj.material_slots:
            slot.link = 'OBJECT'
            slot.material = self.cut
        level, text = self.capture_report()
        self.assertEqual(level, {'WARNING'})
        self.assertIn("Kept 2 of 2 faces", text)
        self.assertIn("All faces are protected", text)
        self.assertEqual(self.effective_materials(obj), [self.cut] * 2)

    def test_batch_report_combines_inside_outside_and_partial_failure(self):
        self.receiver("Only shell", [self.skin], (0,0))
        self.receiver("Only core", [self.cut], (0,0))
        self.settings.keep_material = self.cut
        self.settings.target_mode = 'SELECTED'
        level, text = self.capture_report()
        self.assertEqual(level, {'INFO'})
        self.assertIn("Kept 2 of 4 faces", text)
        bad = self.receiver("Behind camera", [self.cut], (0,0))
        bad.location.z = 4
        bpy.context.view_layer.update()
        level, text = self.capture_report(as_copy=True)
        self.assertEqual(level, {'WARNING'})
        self.assertIn("Kept 2 of 4 faces", text)
        self.assertIn("Skipped 1", text)
        self.assertIn("Behind camera", text)

    def test_default_recapture_keep_clear_and_remove(self):
        obj = self.receiver("Shard", [self.skin, self.cut])
        self.assertIsNone(self.settings.keep_material)
        self.capture()
        self.assertEqual(self.effective_materials(obj), [self.projected(obj)] * 2)
        self.settings.keep_material = self.cut
        self.capture()
        self.assertEqual(obj.modifiers[-1].node_group["keep_material"], self.cut)
        self.assertEqual(self.effective_materials(obj), [self.projected(obj), self.cut])
        self.settings.keep_material = None
        self.capture()
        self.assertNotIn("keep_material", obj.modifiers[-1].node_group)
        self.assertEqual(self.effective_materials(obj), [self.projected(obj)] * 2)
        self.assertEqual(bpy.ops.object.remove_plate_projection(), {'FINISHED'})
        self.assertEqual(self.effective_materials(obj), [self.skin, self.cut])

    def test_multiple_receivers_and_absent_or_all_interior(self):
        a = self.receiver("Slot two", [self.skin, self.cut])
        b = self.receiver("Slot one", [self.cut, self.skin])
        c = self.receiver("No cuts", [self.skin], (0,0))
        d = self.receiver("Only cuts", [self.cut], (0,0))
        self.settings.target_mode = 'SELECTED'
        self.settings.keep_material = self.cut
        self.capture()
        self.cut.name = "Renamed cut concrete"
        for obj, expected in [(a,[self.projected(a), self.cut]), (b,[self.cut, self.projected(b)]),
                              (c,[self.projected(c)]*2), (d,[self.cut]*2)]:
            self.assertEqual(self.effective_materials(obj), expected)

    def test_object_material_overrides_and_copy(self):
        obj = self.receiver("Object material overrides", [self.skin, self.cut])
        for slot, material in zip(obj.material_slots, [self.cut, self.skin]):
            slot.link = 'OBJECT'
            slot.material = material
        self.settings.keep_material = self.cut
        self.capture()
        self.assertEqual(self.effective_materials(obj), [self.cut, self.projected(obj)])
        copy = self.capture(as_copy=True)
        self.assertEqual(self.effective_materials(copy), [self.cut, self.projected(copy)])
        self.assertEqual(bpy.ops.object.remove_plate_projection(), {'FINISHED'})
        self.assertEqual(self.effective_materials(copy), [self.cut, self.skin])
        self.assertEqual(self.effective_materials(obj), [self.cut, self.projected(obj)])
        self.assertEqual(list(obj.data.materials), [self.skin, self.cut])

    def test_material_identity_with_same_named_library_material(self):
        library = str(Path(self.tmp.name) / "materials.blend")
        bpy.data.libraries.write(library, {self.cut})
        with bpy.data.libraries.load(library, link=True) as (_, target):
            target.materials = [self.cut.name]
        linked, = target.materials
        self.assertEqual(linked.name, self.cut.name)
        self.assertNotEqual(linked, self.cut)
        obj = self.receiver("Library cut", [self.cut, linked])
        self.settings.keep_material = linked
        self.capture()
        self.assertEqual(self.effective_materials(obj), [self.projected(obj), linked])
        self.settings.keep_material = self.cut
        self.capture()
        self.assertEqual(self.effective_materials(obj), [self.cut, self.projected(obj)])

    def test_mask_reopens_with_extension_disabled(self):
        obj = self.receiver("Persistent shard", [self.skin, self.cut])
        self.settings.keep_material = self.cut
        self.capture()
        filepath = str(Path(self.tmp.name) / "cut.blend")
        self.assertEqual(bpy.ops.wm.save_as_mainfile(filepath=filepath), {'FINISHED'})
        if MODULE.startswith("bl_ext."):
            addon_utils.disable(MODULE, default_set=False)
        else:
            importlib.import_module(MODULE).unregister()
        self.assertFalse(hasattr(bpy.types.Scene, "plate_projector"))
        bpy.ops.wm.open_mainfile(filepath=filepath)
        obj = bpy.data.objects["Persistent shard"]
        self.assertEqual(self.effective_materials(obj), [self.projected(obj), bpy.data.materials["Cut concrete"]])

    def test_cycles_lighting_changes_only_interior(self):
        self.receiver("Lit cut", [self.skin, self.cut])
        self.cut.use_nodes = True
        self.settings.keep_material = self.cut
        self.capture()
        light = bpy.data.lights.new("Key light", 'POINT')
        lamp = bpy.data.objects.new("Key light", light)
        self.scene.collection.objects.link(lamp)
        lamp.location = (0.5, 0, -1.5)
        self.scene.world = None
        self.scene.cycles.samples = 4
        self.scene.cycles.use_denoising = False
        self.scene.render.film_transparent = True
        self.scene.render.resolution_x, self.scene.render.resolution_y = 64, 32
        self.scene.render.resolution_percentage = 100
        self.scene.render.image_settings.file_format = 'OPEN_EXR'
        self.scene.render.image_settings.color_depth = '32'
        renders = []
        for energy in (0, 180):
            light.energy = energy
            self.scene.render.filepath = str(Path(self.tmp.name) / f"light-{energy}.exr")
            bpy.ops.render.render(write_still=True)
            image = bpy.data.images.load(self.scene.render.filepath, check_existing=False)
            pixels = np.empty(len(image.pixels), dtype=np.float32)
            image.pixels.foreach_get(pixels)
            renders.append(pixels.reshape(32,64,4))
            bpy.data.images.remove(image)
        for sample in renders:
            np.testing.assert_allclose(sample[16,16], [0.8,0.1,0.2,1], atol=.008)
        self.assertLess(renders[0][16,48,0], .015)
        self.assertGreater(renders[1][16,48,0], .2)


if __name__ == "__main__":
    result = unittest.TextTestRunner(verbosity=2).run(
        unittest.defaultTestLoader.loadTestsFromTestCase(CutMaterialTests))
    if not result.wasSuccessful():
        raise RuntimeError("Fracture interior material tests failed")
