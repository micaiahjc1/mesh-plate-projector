"""Run blender.exe -b -t 4 --factory-startup --python-exit-code 1 -P <this file>."""
from pathlib import Path
import importlib
import math
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zlib

import bpy
import numpy as np
from bpy_extras.object_utils import world_to_camera_view
from mathutils import Vector

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
addon = importlib.import_module(os.environ.get('MPP_MODULE', 'mesh_plate_projector'))
bake = importlib.import_module(addon.__name__ + '.bake')


def png(path, values, size=8):
    def chunk(tag, payload):
        return (struct.pack('>I', len(payload)) + tag + payload
                + struct.pack('>I', zlib.crc32(tag + payload)))
    header = struct.pack('>IIBBBBB', size, size, 8, 6, 0, 0, 0)
    rows = (b'\0' + bytes(values) * size) * size
    path.write_bytes(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', header)
                     + chunk(b'IDAT', zlib.compress(rows)) + chunk(b'IEND', b''))


def state():
    data = bpy.data
    groups = [data.scenes, data.objects, data.images, data.meshes, data.materials, data.node_groups]
    scene = bpy.context.scene
    obj = bpy.context.active_object
    mesh = obj.data
    modifier = addon.projection_modifier(obj)
    material = modifier.node_group['plate_material'] if modifier else addon.prepared_projection(obj)
    tree = material.node_tree
    return (tuple(tuple(x.name for x in group) for group in groups), scene.name,
            scene.frame_current, scene.frame_subframe, scene.render.engine, scene.cycles.samples,
            scene.view_settings.view_transform, scene.render.filepath, scene.camera.name, obj.name,
            tuple(x.name for x in bpy.context.selected_objects), obj.mode, obj.data.name,
            tuple((p.select, p.hide, p.material_index) for p in mesh.polygons),
            tuple((uv.name, uv.active, uv.active_render,
                   tuple((item.vector.x, item.vector.y) for item in uv.uv)) for uv in mesh.uv_layers),
            tuple(attr.name for attr in mesh.attributes), tuple(m.name for m in obj.modifiers),
            tuple((n.name, n.select) for n in tree.nodes), tree.nodes.active.name,
            tuple((link.from_node.name, link.to_node.name) for link in tree.links))


class BakeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.did_register = not hasattr(bpy.types.Scene, 'plate_projector')
        if cls.did_register:
            addon.register()

    @classmethod
    def tearDownClass(cls):
        if cls.did_register:
            addon.unregister()

    def setUp(self):
        bpy.ops.object.select_all(action='SELECT')
        bpy.ops.object.delete()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.release_images)
        self.folder = Path(self.tmp.name)
        self.scene = bpy.context.scene
        for key in ('playback', 'start_frame', 'first_source_frame', 'sequence_length', 'keep_material'):
            self.scene.plate_projector.property_unset(key)
        self.scene.frame_set(1)
        self.scene.render.resolution_x = self.scene.render.resolution_y = 64
        self.scene.render.engine = 'CYCLES'
        bpy.ops.object.camera_add()
        self.camera = bpy.context.object
        self.camera.data.type = 'ORTHO'
        self.camera.data.ortho_scale = 2
        self.scene.camera = self.camera
        bpy.ops.mesh.primitive_plane_add(size=2, location=(0, 0, -4))
        self.plane = bpy.context.object
        self.scene.plate_projector.camera = self.camera
        self.plate_path = self.folder / 'plate.png'
        png(self.plate_path, (188, 137, 99, 128))
        self.plate = bpy.data.images.load(str(self.plate_path))

    def release_images(self):
        for image in list(bpy.data.images):
            if image.filepath and Path(bpy.path.abspath(image.filepath)).parent == self.folder:
                bpy.data.images.remove(image)

    def capture(self, img=None):
        self.scene.plate_projector.image = img or self.plate
        self.assertEqual({'FINISHED'}, bpy.ops.object.capture_plate_projection())
        bpy.context.view_layer.update()

    def export(self, name='out.exr', **options):
        path = self.folder / name
        image_format = 'OPEN_EXR' if path.suffix.lower() == '.exr' else 'PNG'
        before = state()
        try:
            self.assertEqual({'FINISHED'}, bpy.ops.object.export_plate_uv_texture(
                filepath=str(path), image_format=image_format, width=32, height=32, **options))
        finally:
            self.assertEqual(before, state(), 'export changed source state or leaked data')
        return path

    def read(self, path):
        image = bpy.data.images.load(str(path))
        buf = np.empty(len(image.pixels), np.float32)
        image.pixels.foreach_get(buf)
        result = buf.reshape(image.size[1], image.size[0], 4)
        bpy.data.images.remove(image)
        return result

    def test_partial_alpha_png_and_exr_and_clip(self):
        self.plane.scale *= 2
        self.capture()
        for name in ['out.png', 'out.exr']:
            with self.subTest(name=name):
                path = self.export(name)
                encoded = path.read_bytes()
                if name.endswith('.png'):
                    self.assertEqual(encoded[24:26], bytes([16, 6]))  # IHDR bit depth and RGBA type
                else:
                    # OpenEXR chlist entries hold a null-terminated name, then an
                    # int32 pixel type (1 = HALF), padding and two sampling factors.
                    start = encoded.index(b'channels\0chlist\0') + len(b'channels\0chlist\0') + 4
                    channels = {}
                    while encoded[start]:
                        end = encoded.index(0, start)
                        channels[encoded[start:end]] = struct.unpack_from('<I', encoded, end + 1)[0]
                        start = end + 17
                    self.assertEqual(channels, dict.fromkeys([b'R', b'G', b'B', b'A'], 1))
                buf = self.read(path)
                linear = np.array([((v / 255 + .055) / 1.055) ** 2.4 for v in (188, 137, 99)])
                np.testing.assert_allclose(buf[16,16], [*(linear * (128 / 255)), 128 / 255], atol=.006)
                np.testing.assert_allclose(buf[2,2], [0,0,0,0], atol=.001)

    def test_exterior_only_uv_bake_leaves_cut_material_and_projected_texels_intact(self):
        mesh = self.plane.data
        mesh.clear_geometry()
        mesh.from_pydata([(-1,-1,0),(0,-1,0),(0,1,0),(-1,1,0),(1,-1,0),(1,1,0)],
                         [], [(1,4,5,2), (0,1,2,3)])
        cut = bpy.data.materials.new("Interior")
        outside = bpy.data.materials.new("Exterior")
        mesh.materials.append(cut)
        mesh.materials.append(outside)
        mesh.polygons[1].material_index = 1
        uv = mesh.uv_layers.active or mesh.uv_layers.new()
        # The first face is interior with a collapsed UV in the exterior island.
        for i, xy in enumerate([(.25,.5)] * 4 + [(0,0),(.5,0),(.5,1),(0,1)]):
            uv.uv[i].vector = xy
        mesh.update()
        self.scene.plate_projector.keep_material = cut
        self.capture()
        result = self.read(self.export('exterior.exr'))
        np.testing.assert_allclose(result[16, 8], [.2524, .1255, .0627, 128/255], atol=.007)
        np.testing.assert_allclose(result[16, 28], [0, 0, 0, 0], atol=.001)
        self.assertEqual([p.material_index for p in mesh.polygons], [0,1])
        self.assertEqual([m.name for m in mesh.materials], [cut.name, outside.name])

        self.assertEqual(bpy.ops.object.prepare_plate_fracture(), {'FINISHED'})
        np.testing.assert_allclose(self.read(self.export('prepared.exr')), result, atol=.007)
        self.assertEqual(self.plane.material_slots[self.plane.data.polygons[0].material_index].material, cut)

    def test_default_size_png_and_hd_exr(self):
        self.capture()
        before = state()
        for name, fmt, dimensions in [
            ('default.png', 'PNG', (2048, 2048)),
            ('hd.exr', 'OPEN_EXR', (1920, 1080)),
        ]:
            with self.subTest(name=name):
                filepath = self.folder / name
                options = {} if fmt == 'PNG' else dict(width=dimensions[0], height=dimensions[1])
                self.assertEqual(bpy.ops.object.export_plate_uv_texture(
                    filepath=str(filepath), image_format=fmt, **options), {'FINISHED'})
                decoded = self.read(filepath)
                self.assertEqual(decoded.shape, (dimensions[1], dimensions[0], 4))
                pixel = decoded[dimensions[1] // 2, dimensions[0] // 2]
                self.assertAlmostEqual(pixel[0], .2524, delta=.006)
                self.assertAlmostEqual(pixel[3], 128 / 255, delta=.002)
                self.assertEqual(before, state())

    def test_hdr_exr_premultiplied(self):
        path = self.folder / 'hdr.exr'
        image = bpy.data.images.new('HDR', 8, 8, alpha=True, float_buffer=True)
        image.colorspace_settings.name = 'Linear Rec.709'
        image.alpha_mode = 'PREMUL'
        image.pixels.foreach_set(np.tile([2, .3, .04, .25], 64).astype(np.float32))
        self.scene.render.image_settings.file_format = 'OPEN_EXR'
        self.scene.render.image_settings.color_depth = '32'
        self.scene.render.image_settings.color_mode = 'RGBA'
        image.save_render(str(path), scene=self.scene)
        bpy.data.images.remove(image)
        np.testing.assert_allclose(self.read(path)[4, 4], [2, .3, .04, .25], atol=.005)
        src = bpy.data.images.load(str(path))
        self.capture(src)
        output = self.read(self.export())
        np.testing.assert_allclose(output[16, 16], [2, .3, .04, .25], atol=.005)

    def test_uv_validation(self):
        self.capture()
        mesh = self.plane.data
        mesh.uv_layers.active.uv[0].vector = (-.3, .5)
        mesh.update()
        with self.assertRaisesRegex(RuntimeError, '0–1'):
            self.export()
        for corner in mesh.uv_layers.active.uv:
            corner.vector = (.5, .5)
        mesh.update()
        with self.assertRaisesRegex(RuntimeError, 'zero-area'):
            self.export()
        mesh.uv_layers.remove(mesh.uv_layers.active)
        mesh.update()
        bpy.context.view_layer.update()
        with self.assertRaisesRegex(RuntimeError, 'Unwrap'):
            self.export()

    def test_overlapping_and_touching_uv_triangles(self):
        mesh = self.plane.data
        mesh.clear_geometry()
        mesh.from_pydata([(0,0,0),(1,0,0),(0,1,0),(1,1,0)], [], [(0,1,2),(3,2,1)])
        uv = mesh.uv_layers.active or mesh.uv_layers.new()
        for i, xy in enumerate([(0,0),(1,0),(0,1)]*2):
            uv.uv[i].vector = xy
        mesh.update()
        self.capture()
        with self.assertRaisesRegex(RuntimeError, 'overlapping'):
            self.export()
        for i, xy in enumerate([(1,1),(0,1),(1,0)], 3):
            uv.uv[i].vector = xy
        mesh.update()
        bpy.context.view_layer.update()
        self.export()

    def test_perspective_quad_with_separate_render_uv(self):
        self.camera.data.type = 'PERSP'
        self.camera.data.lens = 36
        self.plane.rotation_euler.y = math.radians(55)
        mesh = self.plane.data
        render_name = mesh.uv_layers.active.name
        alternate = mesh.uv_layers.new(name='Other UV')
        for corner in alternate.uv:
            corner.vector = (1.4, 3)
        mesh.uv_layers.active = alternate
        # Adding a UV layer may reallocate Blender's custom data.
        mesh.uv_layers[render_name].active_render = True
        # Encode source texel coordinates in linear red/green on a 32x32 float plate.
        n = 32
        src = bpy.data.images.new('XY coordinates', n, n, alpha=True, float_buffer=True)
        src.colorspace_settings.name = 'Non-Color'
        y, x = np.mgrid[:n, :n]
        src.pixels.foreach_set(np.stack([x / n, y / n, np.zeros_like(x), np.ones_like(x)],
                                        axis=-1).astype(np.float32).ravel())
        src.update()
        self.capture(src)
        material = self.plane.modifiers[-1].node_group['plate_material']
        material.node_tree.nodes['Plate Image'].interpolation = 'Closest'
        baked = self.read(self.export())
        for u, v in [(4, 4), (18, 11), (22, 28), (25, 6), (29, 22)]:
            local = Vector((2 * (u + .5) / n - 1, 2 * (v + .5) / n - 1, 0))
            camera_xy = world_to_camera_view(self.scene, self.camera, self.plane.matrix_world @ local)
            expected = [math.floor(camera_xy.x*n)/n, math.floor(camera_xy.y*n)/n, 0, 1]
            np.testing.assert_allclose(baked[v, u], expected, atol=.001)
        self.assertEqual(mesh.uv_layers.active.name, 'Other UV')
        self.assertTrue(mesh.uv_layers[render_name].active_render)

    def test_packed_plate_with_missing_source(self):
        self.plate.pack()
        self.plate_path.unlink()
        self.capture()
        self.assertAlmostEqual(self.read(self.export())[16,16,3], 128/255, delta=.001)

    def test_generated_image(self):
        src = bpy.data.images.new('Generated source', width=8, height=8, alpha=True, float_buffer=True)
        src.generated_color = (.8, .2, .05, 1)
        self.capture(src)
        linear = [((v + .055) / 1.055) ** 2.4 for v in (.8, .2, .05)]
        np.testing.assert_allclose(self.read(self.export())[16,16], [*linear, 1], atol=.002)

    def test_bad_destination_and_protected_path(self):
        self.capture()
        with self.assertRaisesRegex(RuntimeError, 'existing output directory'):
            self.export('absent/no.png')
        sentinel = self.folder / 'existing.png'
        sentinel.write_bytes(b'sentinel')
        with self.assertRaisesRegex(RuntimeError, 'confirm replacement'):
            self.export(sentinel.name)
        self.assertEqual(sentinel.read_bytes(), b'sentinel')
        before = self.plate_path.read_bytes()
        with self.assertRaisesRegex(RuntimeError, 'source plate'):
            self.export(self.plate_path.name, from_file_browser=True)
        self.assertEqual(self.plate_path.read_bytes(), before)

    def test_replace_failure_cleans_file_and_data(self):
        self.capture()
        sentinel = self.folder / 'old.png'
        sentinel.write_bytes(b'sentinel')
        with patch.object(bake.os, 'replace', side_effect=PermissionError('locked target')):
            with self.assertRaisesRegex(RuntimeError, 'locked target'):
                self.export(sentinel.name, from_file_browser=True)
        self.assertEqual(sentinel.read_bytes(), b'sentinel')
        self.assertEqual(sorted(p.name for p in self.folder.iterdir()), ['old.png', 'plate.png'])

    def test_file_created_during_export_survives_with_no_temp_files(self):
        self.capture()
        for browser in (False, True):
            with self.subTest(from_file_browser=browser):
                target = self.folder / f'late-{browser}.png'
                before = set(self.folder.iterdir())
                mkstemp = bake.tempfile.mkstemp

                def other_writer(*args, **kwargs):
                    # Both Cycles passes finished, but the export is still unpublished.
                    target.write_bytes(b'another completed export')
                    return mkstemp(*args, **kwargs)

                with patch.object(bake.tempfile, 'mkstemp', side_effect=other_writer):
                    with self.assertRaises(RuntimeError):
                        self.export(target.name, from_file_browser=browser)
                self.assertEqual(target.read_bytes(), b'another completed export')
                self.assertEqual(set(self.folder.iterdir()), before | {target})

    def test_preexisting_output_can_be_replaced_after_confirmation(self):
        self.capture()
        target = self.folder / 'confirmed.png'
        target.write_bytes(b'previous export')
        self.export(target.name, from_file_browser=True)
        self.assertEqual(target.read_bytes()[:8], b'\x89PNG\r\n\x1a\n')

    def test_bake_failure_cleans_data(self):
        self.capture()
        with patch.object(bake, '_bake_pass', side_effect=RuntimeError('injected Cycles error')):
            with self.assertRaisesRegex(RuntimeError, 'injected Cycles error'):
                self.export()
        self.assertFalse((self.folder / 'out.exr').exists())

    def sequence(self):
        for index, color in enumerate([(255, 0, 0, 255), (0, 255, 0, 255), (0, 0, 255, 255)],1001):
            png(self.folder / f'shot{index}.png', color)
        seq = bpy.data.images.load(str(self.folder / 'shot1001.png'))
        seq.source = 'SEQUENCE'
        self.scene.plate_projector.sequence_length = 3
        self.scene.plate_projector.start_frame = 10
        return seq

    def test_sequence_current_and_held(self):
        seq = self.sequence()
        self.scene.frame_set(10)
        self.capture(seq)
        self.scene.frame_set(12)
        np.testing.assert_allclose(self.read(self.export())[16,16], [0,0,1,1], atol=.01)
        self.scene.frame_set(11)
        self.scene.plate_projector.playback = 'HOLD'
        self.capture(seq)
        self.scene.frame_set(14)
        np.testing.assert_allclose(self.read(self.export('held.png'))[16,16], [0,1,0,1], atol=.01)

    def test_sequence_protects_other_source_frames(self):
        seq = self.sequence()
        self.scene.frame_set(10)
        self.capture(seq)
        with self.assertRaisesRegex(RuntimeError, 'source plate'):
            self.export('shot1003.png', from_file_browser=True)

    def test_unnumbered_sequence_base_protects_later_source_frame(self):
        base = self.folder / 'take.png'
        for name, color in [('take.png', (255, 0, 0, 255)), ('take1.png', (255, 0, 0, 255)),
                            ('take2.png', (0, 255, 0, 255))]:
            png(self.folder / name, color)
        seq = bpy.data.images.load(str(base))
        seq.source = 'SEQUENCE'
        self.scene.plate_projector.sequence_length = 2
        self.capture(seq)
        next_frame = self.folder / 'take2.png'
        original = next_frame.read_bytes()
        with self.assertRaisesRegex(RuntimeError, 'source plate'):
            self.export(next_frame.name, from_file_browser=True)
        self.assertEqual(next_frame.read_bytes(), original)

    def test_sequence_with_padding_allows_independent_output_name(self):
        seq = self.sequence()
        self.capture(seq)
        # Blender's four-digit pattern cannot resolve "shot1.png".
        path = self.export('shot1.png')
        np.testing.assert_allclose(self.read(path)[16,16], [1,0,0,1], atol=.01)

    def test_sequence_with_linked_anchor_protects_later_frame(self):
        seq = self.sequence()
        self.scene.frame_set(10)
        self.capture(seq)
        anchor = self.folder / 'shot1001.png'
        master = self.folder / 'master.png'
        shutil.copyfile(anchor, master)
        second = self.folder / 'shot1002.png'
        approved = second.read_bytes()
        # Windows can require an elevated privilege to create file symlinks.
        # Model a link at the filesystem-resolution boundary on every host.
        resolve = Path.resolve
        def follow_anchor(path, *args, **kwargs):
            return resolve(master if path == anchor else path, *args, **kwargs)
        with patch.object(Path, 'resolve', follow_anchor):
            with self.assertRaisesRegex(RuntimeError, 'source plate'):
                self.export(second.name, from_file_browser=True)
        self.assertEqual(second.read_bytes(), approved)

    def test_export_preserves_preselected_source_uvs(self):
        self.capture()
        mesh = self.plane.data
        if hasattr(mesh.uv_layers.active, 'vertex_selection'):
            selection = mesh.uv_layers.active.vertex_selection
        else:
            attr = mesh.attributes.get('.uv_select_vert')
            if attr is None:
                attr = mesh.attributes.new('.uv_select_vert', 'BOOLEAN', 'CORNER')
            selection = attr.data
        flags = [True, False, True, False]
        selection.foreach_set('value', flags)
        result = self.read(self.export())[16,16]
        np.testing.assert_allclose(result, [.2524, .1255, .0627, 128/255], atol=.007)
        self.assertEqual([entry.value for entry in selection], flags)

    def test_unused_prepared_material_slot_does_not_hide_visible_plate(self):
        self.scene.plate_projector.image = self.plate
        self.assertEqual(bpy.ops.object.prepare_plate_fracture(), {'FINISHED'})
        mesh = self.plane.data
        visible = mesh.materials[mesh.polygons[0].material_index]
        unused = visible.copy()
        mesh.materials[0] = unused
        mesh.materials.append(visible)
        mesh.polygons[0].material_index = len(mesh.materials) - 1
        bpy.context.view_layer.update()
        result = self.read(self.export())[16,16]
        np.testing.assert_allclose(result, [.2524, .1255, .0627, 128/255], atol=.007)

    def test_joined_mesh_with_two_assigned_plates_preserves_existing_output(self):
        self.scene.plate_projector.image = self.plate
        self.assertEqual(bpy.ops.object.prepare_plate_fracture(), {'FINISHED'})
        bpy.ops.mesh.primitive_plane_add(size=1, location=(0,0,-5))
        second = bpy.context.object
        self.assertEqual(bpy.ops.object.prepare_plate_fracture(), {'FINISHED'})
        self.plane.select_set(True)
        self.assertEqual(bpy.ops.object.join(), {'FINISHED'})
        self.assertEqual(bpy.context.object, second)
        target = self.folder / 'approved.png'
        target.write_bytes(b'prior output')
        with self.assertRaisesRegex(RuntimeError, 'Multiple prepared plates'):
            self.export(target.name, from_file_browser=True)
        self.assertEqual(target.read_bytes(), b'prior output')

    def test_missing_capture_coordinates_preserve_previous_output(self):
        self.capture()
        prior = self.export('approved.exr')
        approved = prior.read_bytes()
        group = addon.projection_modifier(self.plane).node_group
        mesh = self.plane.data
        mesh.attributes.remove(mesh.attributes[group['mesh_plate_projector_attribute']])
        with self.assertRaisesRegex(RuntimeError, 'coordinates'):
            self.export(prior.name, from_file_browser=True)
        self.assertEqual(prior.read_bytes(), approved)

    def test_sequence_missing_frame(self):
        seq = self.sequence()
        self.capture(seq)
        (self.folder / 'shot1002.png').unlink()
        self.scene.frame_set(11)
        with self.assertRaisesRegex(RuntimeError, 'frame|source file'):
            self.export()
        self.assertFalse((self.folder / 'out.exr').exists())

    def test_corrupt_sequence_frame_preserves_previous_bake(self):
        seq = self.sequence()
        self.scene.frame_set(10)
        self.capture(seq)
        prior = self.export("approved.exr")
        prior_bytes = prior.read_bytes()
        (self.folder / 'shot1002.png').write_bytes(b'damaged frame')
        self.scene.frame_set(11)
        with self.assertRaisesRegex(RuntimeError, 'shot1002'):
            self.export(prior.name, from_file_browser=True)
        self.assertEqual(prior.read_bytes(), prior_bytes)
        png(self.folder / 'shot1002.png', (0, 255, 0, 255))
        np.testing.assert_allclose(self.read(self.export('retry.exr'))[16, 16], [0, 1, 0, 1], atol=.01)

    def test_still_damaged_since_capture_preserves_previous_output(self):
        self.capture()
        prior = self.export('approved.exr')
        approved = prior.read_bytes()
        self.plate_path.write_bytes(b'damaged after capture')
        with self.assertRaisesRegex(RuntimeError, 'plate.png'):
            self.export(prior.name, from_file_browser=True)
        self.assertEqual(prior.read_bytes(), approved)

    def test_linked_sequence_resolves_source_relative_to_library(self):
        source_dir = self.folder / 'library'
        source_dir.mkdir()
        for index, color in [(1001, (255, 0, 0, 255)), (1002, (0, 255, 0, 255))]:
            png(source_dir / f'linked{index}.png', color)
        plate = bpy.data.images.load(str(source_dir / 'linked1001.png'))
        plate.source = 'SEQUENCE'
        plate.filepath = '//linked1001.png'
        name = plate.name
        library = source_dir / 'sources.blend'
        bpy.data.libraries.write(str(library), {plate}, path_remap='NONE')
        bpy.data.images.remove(plate)
        with bpy.data.libraries.load(str(library), link=True) as (available, loaded):
            self.assertIn(name, available.images)
            loaded.images = [name]
        linked = loaded.images[0]
        self.assertIsNotNone(linked.library)
        self.scene.plate_projector.sequence_length = 2
        self.scene.frame_set(1)
        self.capture(linked)
        self.scene.frame_set(2)
        np.testing.assert_allclose(self.read(self.export())[16, 16], [0, 1, 0, 1], atol=.01)

    @unittest.skipUnless(shutil.which('ffmpeg'), 'ffmpeg required for movie fixture')
    def test_movie_current_frame(self):
        self.sequence()
        path = self.folder / 'plate.mkv'
        subprocess.run([shutil.which('ffmpeg'), '-y', '-loglevel', 'error', '-framerate', '24',
                        '-start_number','1001','-i',str(self.folder/'shot%04d.png'), '-c:v', 'ffv1',
                        '-pix_fmt','bgr0',str(path)], check=True)
        clip = bpy.data.images.load(str(path))
        self.assertEqual(clip.source, 'MOVIE')
        self.scene.frame_set(10)
        self.capture(clip)
        self.scene.frame_set(11)
        np.testing.assert_allclose(self.read(self.export())[16,16], [0,1,0,1], atol=.02)


if __name__ == '__main__':
    result = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(BakeTests))
    if not result.wasSuccessful():
        raise RuntimeError('UV exporter regression suite failed')
