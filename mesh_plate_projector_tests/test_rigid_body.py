"""Blender Bullet and Cycles regression on a solid split and capped by three planes."""
import importlib
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile

import addon_utils
import bmesh
import bpy
import numpy as np
from bpy_extras.object_utils import world_to_camera_view
from mathutils import Euler, Matrix, Vector


MODULE = os.environ.get("MPP_MODULE", "mesh_plate_projector")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
WIDTH, HEIGHT = 224, 160
INTERIOR = (0.03, 0.06, 0.93)
LAST = 72


def camera(scene, name, eye, target, lens):
    obj = bpy.data.objects.new(name, bpy.data.cameras.new(name))
    scene.collection.objects.link(obj)
    obj.location = eye
    obj.rotation_euler = (Vector(target) - obj.location).to_track_quat('-Z', 'Y').to_euler()
    obj.data.lens = lens
    return obj


def solid_material(name, rgb):
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    nodes = mat.node_tree.nodes
    emission = nodes.new('ShaderNodeEmission')
    emission.inputs['Color'].default_value = (*rgb, 1)
    mat.node_tree.links.new(emission.outputs[0], nodes['Material Output'].inputs['Surface'])
    return mat


def cut_piece(name, index, source_material, cut_material):
    # Each shard is the intersection of the same box and its neighboring cut planes.
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=2)
    for v in bm.verts:
        v.co.x *= 1.8
        v.co.y *= .65
        v.co.z *= .72
    cuts = [(-.9, -.21, .18), (0, .29, -.14), (.9, -.13, -.24)]
    for cut, keep_left in [(index - 1, False), (index, True)]:
        if not 0 <= cut < len(cuts):
            continue
        x, y_slope, z_slope = cuts[cut]
        sliced = bmesh.ops.bisect_plane(
            bm, geom=list(bm.verts) + list(bm.edges) + list(bm.faces),
            plane_co=(x, 0, 0), plane_no=(1, y_slope, z_slope),
            clear_outer=keep_left, clear_inner=not keep_left, dist=1e-6)
        edges = [e for e in sliced['geom_cut'] if isinstance(e, bmesh.types.BMEdge)]
        caps = bmesh.ops.holes_fill(bm, edges=edges)['faces']
        assert len(caps) == 1
        caps[0].material_index = 1
    bmesh.ops.recalc_face_normals(bm, faces=list(bm.faces))
    assert all(e.is_manifold for e in bm.edges)
    assert sum(f.material_index == 1 for f in bm.faces) == (1 if index in (0, 3) else 2)
    volume = bm.calc_volume(signed=False)
    center = sum((v.co for v in bm.verts), Vector()) / len(bm.verts)
    for v in bm.verts:
        v.co -= center
    mesh = bpy.data.meshes.new(name)
    bm.to_mesh(mesh)
    bm.free()
    mesh.materials.append(source_material)
    mesh.materials.append(cut_material)
    obj = bpy.data.objects.new(name, mesh)
    rotation = Euler((.13, -.23, .09))
    obj.rotation_euler = rotation
    obj.location = rotation.to_matrix() @ center + Vector((0, 0, 3.4))
    obj["shard_index"] = index
    return obj, volume


def add_rigid_body(obj, kind):
    for previous in bpy.context.selected_objects:
        previous.select_set(False)
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    assert bpy.ops.rigidbody.object_add(type=kind) == {'FINISHED'}
    body = obj.rigid_body
    body.collision_shape = 'CONVEX_HULL' if kind == 'ACTIVE' else 'BOX'
    body.use_margin = True
    body.collision_margin = .003
    body.restitution = .15
    body.friction = .55


def prepare(path):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    if MODULE.startswith('bl_ext.'):
        assert addon_utils.enable(MODULE)
    elif not hasattr(bpy.types.Scene, "plate_projector"):
        importlib.import_module(MODULE).register()
    scene = bpy.context.scene
    scene.render.engine = 'CYCLES'
    scene.cycles.device = 'CPU'
    scene.cycles.samples = 4
    scene.cycles.use_denoising = False
    scene.render.resolution_x, scene.render.resolution_y = WIDTH, HEIGHT
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = 'OPEN_EXR'
    scene.render.image_settings.color_depth = '32'
    scene.render.film_transparent = True
    scene.frame_end = LAST
    chunks = bpy.data.collections.new('Four prefractured pieces')
    scene.collection.children.link(chunks)
    outside = solid_material('Original shell', (.1, .1, .1))
    inside = solid_material('Cut stone', INTERIOR)
    pieces = []
    volumes = []
    for i in range(4):
        obj, vol = cut_piece(f'Shard {i}', i, outside, inside)
        chunks.objects.link(obj)
        pieces.append(obj)
        volumes.append(vol)
        add_rigid_body(obj, 'ACTIVE')
        obj.rigid_body.mass = vol
    np.testing.assert_allclose(sum(volumes), 3.6 * 1.3 * 1.44, atol=1e-5)
    for i, (left, right) in enumerate(zip(pieces, pieces[1:])):
        joint = bpy.data.objects.new(f'Breakable joint {i}', None)
        scene.collection.objects.link(joint)
        joint.location = (left.location + right.location) * .5
        bpy.context.view_layer.objects.active = joint
        joint.select_set(True)
        assert bpy.ops.rigidbody.constraint_add(type='FIXED') == {'FINISHED'}
        link = joint.rigid_body_constraint
        link.object1, link.object2 = left, right
        link.use_breaking = True
        link.breaking_threshold = 1.0
    for name, center, dims, angle in [('Ground', (0, 0, -.25), (30, 30, .5), 0),
                                      ('Off-center impact block', (-.65, .12, .36), (1.12, 1.25, 1.1), .42)]:
        bpy.ops.mesh.primitive_cube_add(size=1, location=center)
        obj = bpy.context.object
        obj.name = name
        obj.dimensions = dims
        bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
        obj.rotation_euler.y = angle
        add_rigid_body(obj, 'PASSIVE')
        surface = bpy.data.materials.new(name + ' matte')
        surface.diffuse_color = (.095, .12, .15, 1) if name == 'Ground' else (.35, .28, .21, 1)
        obj.data.materials.append(surface)
    light = bpy.data.lights.new('Area light', 'AREA')
    light.energy, light.shape, light.size = 850, 'DISK', 4.5
    lamp = bpy.data.objects.new('Light the impact block', light)
    scene.collection.objects.link(lamp)
    lamp.location = (1, -3, 7)
    lamp.rotation_euler = (-lamp.location).to_track_quat('-Z', 'Y').to_euler()
    projector = camera(scene, 'Capture lens', (1.0, -8, 4.3), (0, 0, 3.4), 47)
    scene.camera = projector
    settings = scene.plate_projector
    settings.camera = projector
    settings.target_mode = 'COLLECTIONS'
    settings.target_collections.add().collection = chunks
    settings.image = bpy.data.images.new('U V coordinate chart', 128, 128, float_buffer=True)
    coord = (np.arange(128) + .5) / 128
    rgba = np.ones((128, 128, 4), dtype=np.float32)
    rgba[:, :, 0], rgba[:, :, 1], rgba[:, :, 2] = coord[None, :], coord[:, None], .12
    settings.image.pixels.foreach_set(rgba.ravel())
    settings.image.update()
    settings.image.pack()
    if hasattr(settings, 'keep_material'):
        settings.keep_material = inside
    bpy.context.view_layer.update()
    for obj in pieces:
        obj["rest_world"] = [n for row in obj.matrix_world for n in row]
    assert bpy.ops.object.capture_plate_projection() == {'FINISHED'}
    reference = projector.copy()
    reference.name = 'Original lens for reference calculation'
    scene.collection.objects.link(reference)
    scene.camera = camera(scene, 'Render lens', (3.8, -10.2, 6.0), (0, 0, 1.65), 44)
    bpy.data.objects.remove(projector, do_unlink=True)
    bpy.context.view_layer.update()
    assert len(scene.rigidbody_world.collection.objects) == 6
    scene.rigidbody_world.substeps_per_frame = 10
    scene.rigidbody_world.solver_iterations = 20
    cache = scene.rigidbody_world.point_cache
    cache.frame_end = LAST
    bpy.ops.wm.save_as_mainfile(filepath=str(path))
    assert bpy.ops.ptcache.bake_all(bake=True) == {'FINISHED'} and cache.is_baked
    bpy.ops.wm.save_as_mainfile(filepath=str(path))


def verify(scene, folder):
    cache = scene.rigidbody_world.point_cache
    assert cache.is_baked, "The test requires a baked Bullet world"
    pieces = [bpy.data.objects[f'Shard {i}'] for i in range(4)]
    rest = {o.name: Matrix(np.asarray(o['rest_world']).reshape(4, 4)) for o in pieces}
    assert len(scene.rigidbody_world.constraints.objects) == 3
    assert all(j.rigid_body_constraint.use_breaking for j in scene.rigidbody_world.constraints.objects)
    scene.frame_set(6)
    graph = bpy.context.evaluated_depsgraph_get()
    falling = [o.evaluated_get(graph).matrix_world.copy() for o in pieces]
    for i, (a, b) in enumerate(zip(falling, falling[1:])):
        np.testing.assert_allclose(a.inverted() @ b, rest[pieces[i].name].inverted() @ rest[pieces[i+1].name],
                                   atol=.012, err_msg="A fixed joint moved before impact")
    scene.frame_set(LAST)
    graph = bpy.context.evaluated_depsgraph_get()
    final = [o.evaluated_get(graph).matrix_world.copy() for o in pieces]
    spins = [m.to_quaternion().rotation_difference(rest[o.name].to_quaternion()).angle for m, o in zip(final, pieces)]
    # Free fall for 3 seconds would pass through the ground. Verify contact,
    # rotation and relative motion instead of accepting a uniform translation.
    lowest = [min((m @ v.co).z for v in o.data.vertices) for m, o in zip(final, pieces)]
    gaps = [(a.translation - b.translation).length -
            (rest[pieces[i].name].translation - rest[pieces[i+1].name].translation).length
            for i, (a, b) in enumerate(zip(final, final[1:]))]
    separated = sum(abs(gap) > .12 for gap in gaps)
    assert max(lowest) < 1.3 and min(lowest) > -.12 and min(lowest) < .08, lowest
    assert min(rest[o.name].translation.z - m.translation.z for o, m in zip(pieces, final)) > 1, final
    assert max(spins) > .5 and max(gaps) > .25 and separated >= 2, (spins, gaps)
    print(f"Bullet frame {LAST}: {len(pieces)} simulated shards, maximum rotation "
          f"{math.degrees(max(spins)):.1f} degrees, {separated} initially joined pairs separated,"
          f" maximum center spacing increase {max(gaps):.3f}",
          flush=True)
    for frame in (1, LAST):
        scene.frame_set(frame)
        graph = bpy.context.evaluated_depsgraph_get()
        scene.render.filepath = str(folder / f"shards-{frame}.exr")
        bpy.ops.render.render(write_still=True)
        image = bpy.data.images.load(scene.render.filepath, check_existing=False)
        pixels = np.empty(len(image.pixels), dtype=np.float32)
        image.pixels.foreach_get(pixels)
        pixels = pixels.reshape(HEIGHT, WIDTH, 4)
        bpy.data.images.remove(image)
        cam = scene.camera
        inv = (cam.calc_matrix_camera(graph, x=WIDTH, y=HEIGHT) @ cam.matrix_world.inverted()).inverted()
        def hit(x, y):
            clip = Vector((2 * (x + .5) / WIDTH - 1, 2 * (y + .5) / HEIGHT - 1, 0, 1))
            world = inv @ clip
            direction = world.to_3d() / world.w - cam.location
            return scene.ray_cast(graph, cam.location, direction.normalized())
        errs = {'shell': [], 'cut': []}
        hits = set()
        for y in range(2, HEIGHT - 2, 2):
            for x in range(2, WIDTH - 2, 2):
                ok, pos, _, poly, obj, transform = hit(x, y)
                if not ok or obj.name not in rest:
                    continue
                # Cycles jitters sample positions. Test away from triangle edges
                # and other silhouettes to avoid sampling two different surfaces.
                if any((result[3], result[4]) != (poly, obj)
                       for result in (hit(x+dx, y+dy) for dx, dy in ((-1,-1), (-1,1), (1,-1), (1,1)))):
                    continue
                hits.add(obj.name)
                if obj.data.polygons[poly].material_index == 1:
                    kind, expected = 'cut', INTERIOR
                else:
                    at_capture = rest[obj.name] @ (transform.inverted() @ pos)
                    uv = world_to_camera_view(scene, bpy.data.objects['Original lens for reference calculation'], at_capture)
                    assert .01 < uv.x < .99 and .01 < uv.y < .99, uv
                    kind, expected = 'shell', (uv.x, uv.y, .12)
                errs[kind].append(max(abs(pixels[y, x, :3] - expected)))
        for kind, errors in errs.items():
            if kind == 'cut' and frame == 1:
                continue  # Interior caps are enclosed in the assembled block.
            assert len(errors) >= (25 if kind == 'cut' else 100), (frame, kind, len(errors))
            error = np.quantile(errors, .99)
            print(f"Cycles frame {frame} {kind}: {len(errors)} pixels, p99 error {error:.5f}", flush=True)
            assert error < .018, (frame, kind, error)
        assert len(hits) >= 3, hits


def main():
    if os.environ.get("MPP_BULLET_REOPEN"):
        assert not addon_utils.check(MODULE)[1]
        path = Path(os.environ["MPP_BULLET_REOPEN"])
        bpy.ops.wm.open_mainfile(filepath=str(path))
        assert not bpy.data.objects.get('Capture lens') and not addon_utils.check(MODULE)[1]
        verify(bpy.context.scene, path.parent)
        if os.environ.get("MPP_PROOF_DIR"):
            output = Path(os.environ["MPP_PROOF_DIR"])
            output.mkdir(parents=True, exist_ok=True)
            scene = bpy.context.scene
            scene.render.resolution_x, scene.render.resolution_y = 560, 400
            scene.render.image_settings.file_format = 'PNG'
            scene.render.image_settings.color_mode = 'RGB'
            scene.render.image_settings.color_depth = '8'
            scene.view_settings.view_transform = 'Standard'
            scene.cycles.samples = 32
            scene.cycles.use_denoising = True
            for name, frame in [('assembled', 1), ('after-impact', LAST)]:
                scene.frame_set(frame)
                scene.render.filepath = str(output / f'{name}.png')
                bpy.ops.render.render(write_still=True)
        print("PASS Baked rigid-body cache rendered in extension-free process", flush=True)
        return
    fixtures = os.environ.get("MPP_FIXTURES", os.getcwd())
    with tempfile.TemporaryDirectory(prefix='bullet-', dir=fixtures) as temp:
        folder = Path(temp)
        path = folder / 'destruction.blend'
        prepare(path)
        verify(bpy.context.scene, folder)
        profile = folder / 'empty-profile'
        profile.mkdir()
        env = {k: v for k, v in os.environ.items() if not k.startswith('BLENDER_USER_')}
        env.update(BLENDER_USER_RESOURCES=str(profile), MPP_BULLET_REOPEN=str(path))
        subprocess.run([bpy.app.binary_path, '-b', '-t', '2', '--disable-autoexec', '--factory-startup',
                        '--python-exit-code', '1', '--python', str(Path(__file__).resolve())],
                       env=env, cwd=folder, check=True, timeout=90)
    print("PASS Capture before Bullet playback, real collisions, exterior and cut-face renders", flush=True)


if __name__ == '__main__':
    main()
