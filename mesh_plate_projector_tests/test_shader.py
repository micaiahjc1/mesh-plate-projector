"""Run blender -b -t 2 --factory-startup --python-exit-code 1 -P test_shader.py.

FFmpeg on PATH supplies a real four-frame movie. Pass -- spatial or -- media
to run just one group. Tests use the installed extension if already enabled.
"""
from pathlib import Path
import importlib
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import zlib

import bpy
import numpy as np
from bpy_extras.object_utils import world_to_camera_view
from mathutils import Vector


WORKSPACE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(WORKSPACE))
if not hasattr(bpy.types.Scene, "plate_projector"):
    importlib.import_module(os.environ.get('MPP_MODULE', 'mesh_plate_projector')).register()

COLORS = [(1, 0, 0), (0, 1, 0), (0, 0, 1), (1, 1, 0)]
CHECKS = []


def camera(scene, name, location=(0, 0, 0)):
    obj = bpy.data.objects.new(name, bpy.data.cameras.new(name))
    obj.location = location
    obj.data.lens = 32
    scene.collection.objects.link(obj)
    return obj


def fixture(vertices, w, h):
    scene = bpy.context.scene
    for obj in list(scene.objects):
        bpy.data.objects.remove(obj, do_unlink=True)
    scene.render.engine = 'CYCLES'
    scene.cycles.device = 'CPU'
    scene.cycles.samples = 4
    scene.cycles.use_denoising = False
    scene.render.film_transparent = True
    scene.render.resolution_x, scene.render.resolution_y = w, h
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = 'OPEN_EXR'
    scene.render.image_settings.color_depth = '32'
    scene.render.image_settings.color_mode = 'RGBA'
    scene.view_settings.view_transform = 'Raw'
    cam = camera(scene, 'Projector')
    scene.camera = cam
    scene.plate_projector.camera = cam
    mesh = bpy.data.meshes.new('Four vertices')
    mesh.from_pydata(vertices, [], [(0, 1, 2, 3)])
    mesh.update()
    obj = bpy.data.objects.new('Test quad', mesh)
    scene.collection.objects.link(obj)
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.context.view_layer.update()
    return scene, cam, obj


def capture(scene, image):
    scene.plate_projector.image = image
    result = bpy.ops.object.capture_plate_projection()
    assert result == {'FINISHED'}, result
    assert len(bpy.context.object.data.vertices) == 4


def pixels(scene, directory):
    target = directory / 'sample.exr'
    scene.render.filepath = str(target)
    bpy.ops.render.render(write_still=True)
    image = bpy.data.images.load(str(target), check_existing=False)
    data = np.empty(len(image.pixels), dtype=np.float32)
    image.pixels.foreach_get(data)
    shape = (image.size[1], image.size[0], 4)
    bpy.data.images.remove(image)
    return data.reshape(shape)


def gradient():
    size = 128
    im = bpy.data.images.new('Coordinate plate', size, size, float_buffer=True)
    rgba = np.ones((size, size, 4), dtype=np.float32)
    centers = (np.arange(size) + .5) / size
    rgba[:, :, 0] = centers[None, :]
    rgba[:, :, 1] = centers[:, None]
    im.pixels.foreach_set(rgba.ravel())
    im.update()
    im.pack()
    return im


def spatial_oracle(scene, obj, capture_camera, rest, rgba, label):
    # Find the ray hit and its triangle coordinates in the current deformed mesh.
    # The same coordinates in the original mesh give an independent reference UV.
    graph = bpy.context.evaluated_depsgraph_get()
    evaluated = obj.evaluated_get(graph)
    mesh = evaluated.data
    assert len(mesh.vertices) == 4
    mesh.calc_loop_triangles()
    triangles = [list(t.vertices) for t in mesh.loop_triangles]
    current = np.array([evaluated.matrix_world @ v.co for v in mesh.vertices])
    view = scene.camera.evaluated_get(graph)
    h, w = rgba.shape[:2]
    projection = view.calc_matrix_camera(
        graph, x=w, y=h, scale_x=scene.render.pixel_aspect_x, scale_y=scene.render.pixel_aspect_y)
    inverse = np.array((projection @ view.matrix_world.normalized().inverted()).inverted())
    errors = []
    for y in range(3, h, 4):
        for x in range(3, w, 4):
            sx, sy = 2*(x+.5)/w-1, 2*(y+.5)/h-1
            start = inverse @ [sx, sy, -1, 1]
            end = inverse @ [sx, sy, 1, 1]
            origin = start[:3] / start[3]
            ray = end[:3]/end[3] - origin
            for ids in triangles:
                a, b, c = current[ids]
                u, v, t = np.linalg.solve(np.column_stack((b-a, c-a, -ray)), origin-a)
                weights = np.array([1-u-v, u, v])
                if t <= 0 or min(weights) < .045:
                    continue
                uv = world_to_camera_view(scene, capture_camera, Vector(weights @ rest[ids]))
                if min(uv.x, uv.y, 1-uv.x, 1-uv.y) < .03:
                    continue
                assert rgba[y, x, 3] > .99, (label, x, y, rgba[y,x])
                errors.append(max(abs(rgba[y, x, :2] - [uv.x, uv.y])))
    assert len(errors) >= 100, (label, len(errors))
    error = np.quantile(errors, .99)
    assert error < .013, (label, error)
    CHECKS.append(f'{label}: {len(errors)} interior rays, p99 error {error:.5f}')


def spatial(directory):
    rest = np.array([(-1.75,-1.18,-2.5), (2.5,-1.18,-6.5),
                     (2.5,1.48,-6.5), (-1.75,1.48,-2.5)])
    scene, cam, obj = fixture(rest, 140, 102)
    scene.render.pixel_aspect_x, scene.render.pixel_aspect_y = 1.15, 1
    cam.data.shift_x, cam.data.shift_y = -.047, .063
    reference = cam.copy()
    reference.data = cam.data.copy()
    scene.collection.objects.link(reference)
    viewer = reference.copy()
    viewer.data = reference.data.copy()
    scene.collection.objects.link(viewer)
    scene.camera = viewer
    capture(scene, gradient())
    spatial_oracle(scene, obj, reference, rest, pixels(scene, directory), 'Tilted four-vertex plane')
    cam.location = (8, -1, 0)
    cam.rotation_euler.y = .8
    cam.data.lens = 75
    viewer.location = (-.3, .12, .5)
    viewer.rotation_euler.y = -.04
    spatial_oracle(scene, obj, reference, rest, pixels(scene, directory), 'Moved projector and viewer')
    obj.location = (.48, .15, .18)
    obj.rotation_euler.z = .11
    spatial_oracle(scene, obj, reference, rest, pixels(scene, directory), 'Moved receiving mesh')
    obj.shape_key_add(name='Basis')
    shape = obj.shape_key_add(name='Fold')
    shape.data[2].co += Vector((-.28, -.18, 1.4))
    shape.data[0].co += Vector((.2, .15, -.45))
    shape.value = 1.
    spatial_oracle(scene, obj, reference, rest, pixels(scene, directory), 'Deformed receiving mesh')
    names = obj.name, reference.name
    bpy.data.objects.remove(cam, do_unlink=True)
    saved = str(directory / 'captured-without-projector.blend')
    bpy.ops.wm.save_as_mainfile(filepath=saved)
    bpy.ops.wm.open_mainfile(filepath=saved)
    scene = bpy.context.scene
    obj, reference = (bpy.data.objects[name] for name in names)
    spatial_oracle(scene, obj, reference, rest, pixels(scene, directory), 'Reopened without source camera')

    scene, cam, obj = fixture(rest, 140, 102)
    cam.data.type = 'ORTHO'
    cam.data.ortho_scale = 4.8
    cam.data.shift_x, cam.data.shift_y = .06, -.08
    scene.render.pixel_aspect_x, scene.render.pixel_aspect_y = 1., 1.3
    capture(scene, gradient())
    spatial_oracle(scene, obj, cam, rest, pixels(scene, directory), 'Shifted orthographic projector')

    for kind in ('PERSP', 'ORTHO'):
        scene, cam, obj = fixture([(-1,-1,0),(1,-1,0),(1,1,0),(-1,1,0)], 32, 32)
        cam.data.type = kind
        cam.data.ortho_scale = 3
        scene.camera = viewer = camera(scene, 'Independent viewer')
        source = bpy.data.images.new('Opaque source', 8, 8, alpha=False)
        source.generated_color = (.6,.5,.3,1.)
        source.alpha_mode = 'NONE'
        for name, x, z, wanted in [('in frame', 0,-4,1), ('outside', 6,-4,0),
                                   ('behind', 0,4,0)]:
            obj.location = (x, 0, z)
            viewer.location = (x, 0, z+3)
            if name == 'behind':
                # A fully-behind selection is rejected by the capture operator.
                # Tilt this quad through the projector while observing its back half.
                for vertex in (obj.data.vertices[0], obj.data.vertices[3]):
                    vertex.co.z = -6
                obj.data.update()
            bpy.context.view_layer.update()
            capture(scene, source)
            rgba = pixels(scene, directory)
            alpha = rgba[16,16,3]
            assert abs(alpha-wanted) < .01, (kind, name, rgba[16,16])
            CHECKS.append(f'{kind} opaque RGB plate {name}: alpha={alpha:.2f}')
    partial_alpha(directory)


def partial_alpha(directory):
    scene, _, _ = fixture([(-1,-1,-3),(1,-1,-3),(1,1,-3),(-1,1,-3)], 64, 64)
    scene.cycles.samples = 16
    def chunk(kind, data):
        return (struct.pack('!I', len(data)) + kind + data
                + struct.pack('!I', zlib.crc32(kind + data)))
    for raw_alpha in (64, 128, 192):
        # PNG defines straight-alpha RGB. Give it unequivocal, known byte values.
        plate = directory / f'alpha{raw_alpha}.png'
        raw = (b'\x00' + bytes((255, 128, 64, raw_alpha))*8) * 8
        plate.write_bytes(b'\x89PNG\r\n\x1a\n'
                          + chunk(b'IHDR', struct.pack('!IIBBBBB', 8, 8, 8, 6, 0, 0, 0))
                          + chunk(b'IDAT', zlib.compress(raw)) + chunk(b'IEND', b''))
        image = bpy.data.images.load(str(plate))
        capture(scene, image)
        sample = pixels(scene, directory)[24:40, 24:40].mean(axis=(0,1))
        color = sample[:3] / sample[3]
        assert max(abs(color - [1., .21586, .05127])) < .025, (raw_alpha, sample, color)
        assert abs(sample[3]-raw_alpha/255) < .05, (raw_alpha, sample)
        CHECKS.append(f'Straight-alpha PNG {raw_alpha}/255: unassociated red {color[0]:.4f}')


def media_fixtures(directory):
    for first in (1, 1001):
        (directory / str(first)).mkdir()
    img = bpy.data.images.new('Write frames', 32, 32, alpha=True)
    for i, rgb in enumerate(COLORS):
        rgba = np.tile(np.array((*rgb, 1), dtype=np.float32), (32*32, 1))
        img.pixels.foreach_set(rgba.ravel())
        img.file_format = 'PNG'
        img.filepath_raw = str(directory / '1' / f'take12_{i+1:04d}.png')
        img.save()
        shutil.copyfile(img.filepath_raw, directory / '1001' / f'take12_{i+1001:04d}.png')
    bpy.data.images.remove(img)
    movie = directory / 'plate.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-framerate', '24', '-start_number', '1',
                    '-i', str(directory / '1' / 'take12_%04d.png'), '-frames:v', '4',
                    '-c:v', 'libx264', '-pix_fmt', 'yuv420p', str(movie)], check=True)
    return movie


def media(directory):
    scene, _, _ = fixture([(-1,-1,-3),(1,-1,-3),(1,1,-3),(-1,1,-3)], 12, 12)
    scene.cycles.samples = 1
    movie = media_fixtures(directory)
    for label, filename in [('Movie', movie), ('0001', directory/'1'/'take12_0001.png'),
                            ('1001', directory/'1001'/'take12_1001.png')]:
        image = bpy.data.images.load(str(filename))
        if label != 'Movie':
            image.source = 'SEQUENCE'
        settings = scene.plate_projector
        settings.start_frame = 10
        settings.first_source_frame = 2
        settings.sequence_length = 4
        for mode, capture_time, expected in [
                ('PLAY', 11, {3:1, 10:1, 11:2, 12:3, 24:3}),
                ('HOLD', 11, {3:2, 10:2, 12:2, 24:2}),
                ('HOLD', 3, {3:1, 24:1}),
                ('HOLD', 24, {3:3, 24:3})]:
            settings.playback = mode
            scene.frame_set(capture_time)
            capture(scene, image)
            for frame, index in expected.items():
                scene.frame_set(frame)
                rgba = pixels(scene, directory)[6,6]
                match = np.max(abs(rgba[:3]-COLORS[index])) < .09 and rgba[3] > .99
                assert match, (label, mode, capture_time, frame, index+1, rgba)
            CHECKS.append(f'{label} {mode} captured at {capture_time}: frames {list(expected)}')
        settings.playback = 'PLAY'
        settings.first_source_frame = 4
        capture(scene, image)
        for frame in (3, 10, 24):
            scene.frame_set(frame)
            rgba = pixels(scene, directory)[6,6]
            assert np.max(abs(rgba[:3]-COLORS[3])) < .09, (label, frame, rgba)
        CHECKS.append(f'{label} playback trimmed to one frame')
        settings.start_frame = -9
        settings.first_source_frame = 2
        for mode, expected in [('HOLD', {-12:2, -8:2, 2:2}), ('PLAY', {-12:1, -9:1, -8:2, 2:3})]:
            settings.playback = mode
            scene.frame_set(-8)
            capture(scene, image)
            for frame, index in expected.items():
                scene.frame_set(frame)
                rgba = pixels(scene, directory)[6,6]
                np.testing.assert_allclose(rgba, (*COLORS[index], 1), atol=.09, rtol=0)
            CHECKS.append(f'{label} {mode} across negative timeline frames')
    settings.playback = 'PLAY'
    settings.first_source_frame = 2
    for start, expected in [(1048574, [(3,1), (1048573,1), (1048574,1)]),
                            (-1048574, [(-1048574,1), (-1048573,2), (3,3)])]:
        settings.start_frame = start
        capture(scene, image)
        for frame, index in expected:
            scene.frame_set(frame)
            rgba = pixels(scene, directory)[6,6]
            assert np.max(abs(rgba[:3]-COLORS[index])) < .09, (start, frame, rgba)
        CHECKS.append(f'Playback from Blender timeline limit {start}')


def main():
    selected = sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else []
    print('SHADER SUITE', bpy.app.version_string, flush=True)
    with tempfile.TemporaryDirectory(prefix='shader-') as tmp:
        if not selected or 'spatial' in selected:
            spatial(Path(tmp))
        if not selected or 'media' in selected:
            media(Path(tmp))
    print('\n'.join('PASS ' + line for line in CHECKS), flush=True)
    print(f'SHADER SUITE PASSED ({len(CHECKS)} cases)', flush=True)


if __name__ == '__main__':
    main()
