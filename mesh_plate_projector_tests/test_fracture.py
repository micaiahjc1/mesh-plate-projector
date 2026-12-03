"""Real Exact Boolean fracture and optional RBDLab Cell Fracture integration in a disposable scene."""
import importlib
import math
import os
from pathlib import Path
import random
import sys
import tempfile
import unittest

import addon_utils
import bmesh
import bpy
import numpy as np
from bpy_extras.object_utils import world_to_camera_view
from mathutils import Vector, noise


MODULE = os.environ.get("MPP_MODULE", "mesh_plate_projector")
VENDOR = os.environ.get("MPP_RBDLAB_ADDONS")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def cube(name, location, dimensions):
    bpy.ops.mesh.primitive_cube_add(size=1, location=location)
    obj = bpy.context.object
    obj.name = name
    obj.dimensions = dimensions
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    return obj


def activate(obj):
    bpy.ops.object.select_all(action='DESELECT')
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj


def camera(scene, name, location, target, scale):
    obj = bpy.data.objects.new(name, bpy.data.cameras.new(name))
    scene.collection.objects.link(obj)
    obj.location = location
    obj.rotation_euler = (Vector(target) - obj.location).to_track_quat('-Z', 'Y').to_euler()
    obj.data.type = 'ORTHO'
    obj.data.ortho_scale = scale
    return obj


def emission(material, color):
    material.use_nodes = True
    nodes = material.node_tree.nodes
    nodes.clear()
    source = nodes.new("ShaderNodeEmission")
    source.inputs["Color"].default_value = (*color, 1)
    material.node_tree.links.new(source.outputs[0], nodes.new("ShaderNodeOutputMaterial").inputs["Surface"])


def plate():
    size = 256
    image = bpy.data.images.new("Facade test card", size, size, float_buffer=True)
    y, x = np.mgrid[0:size, 0:size] + .5
    rgba = np.ones((size, size, 4), np.float32)
    rgba[:, :, 0] = x / size
    rgba[:, :, 1] = y / size
    rgba[:, :, 2] = np.where((x % 32 < 24) & (y % 32 < 23), .16, .76)
    image.pixels.foreach_set(rgba.ravel())
    image.update()
    image.pack()
    return image


class Fracture(unittest.TestCase):
    def setUp(self):
        bpy.ops.wm.read_factory_settings(use_empty=True)
        if MODULE.startswith("bl_ext."):
            self.assertIsNotNone(addon_utils.enable(MODULE))
        elif not hasattr(bpy.types.Scene, "plate_projector"):
            importlib.import_module(MODULE).register()
        self.ops = importlib.import_module(MODULE + ".capture")
        self.scene = bpy.context.scene
        self.scene.render.engine = 'CYCLES'
        self.scene.cycles.device = 'CPU'
        self.scene.cycles.samples = 2
        self.scene.cycles.use_denoising = False
        self.scene.render.resolution_x = 400
        self.scene.render.resolution_y = 300
        self.scene.render.resolution_percentage = 100
        self.scene.view_settings.view_transform = 'Standard'
        self.proj = camera(self.scene, "Capture", (0,-7,2), (0,0,2), 6)
        self.scene.camera = self.proj
        self.settings = self.scene.plate_projector
        self.settings.image = plate()
        self.settings.camera = self.proj
        self.wall = cube("Generated Wall", (0,0,2), (3,.9,2))
        self.outer = bpy.data.materials.new("Exterior")
        self.wall.data.materials.append(self.outer)
        self.active_window = bpy.context.window_manager.windows[0]

    def capture_targets(self, target, inner):
        self.settings.target_mode = 'COLLECTIONS'
        self.settings.target_collections.clear()
        self.settings.target_collections.add().collection = target
        self.settings.keep_material = inner
        self.assertEqual(bpy.ops.object.capture_plate_projection(), {'FINISHED'})
        bpy.context.view_layer.update()

    def check_faces(self, chunks, inner):
        total_out = total_in = 0
        graph = bpy.context.evaluated_depsgraph_get()
        for obj in chunks:
            mod = self.ops.projection_modifier(obj)
            self.assertIsNotNone(mod, obj.name)
            group = mod.node_group
            evaluated = obj.evaluated_get(graph)
            coords = evaluated.data.attributes[group[self.ops.TAG]]
            for vert, stored in zip(evaluated.data.vertices, coords.data):
                ref = world_to_camera_view(self.scene, self.proj, evaluated.matrix_world @ vert.co)
                self.assertAlmostEqual(stored.vector.x, ref.x, places=5)
                self.assertAlmostEqual(stored.vector.y, ref.y, places=5)
            for face, original in zip(evaluated.data.polygons, obj.data.polygons):
                face_material = evaluated.material_slots[face.material_index].material.original
                was_cut = obj.material_slots[original.material_index].material == inner
                expected = inner if was_cut else group["plate_material"]
                self.assertEqual(face_material, expected, obj.name)
                total_in += int(was_cut)
                total_out += int(not was_cut)
        self.assertGreater(total_in, 0)
        self.assertGreater(total_out, 0)
        return total_out, total_in

    def exact_halves(self, inner):
        collection = bpy.data.collections.new("Boolean shards")
        self.scene.collection.children.link(collection)
        for x in (-1.5, 1.5):
            obj = self.wall.copy()
            obj.data = self.wall.data.copy()
            collection.objects.link(obj)
            obj.data.materials.append(inner)
            cutter = cube("Cutter", (x,0,2), (3,3,5))
            cutter.data.materials.append(inner)
            boolean = obj.modifiers.new("Exact intersection", 'BOOLEAN')
            boolean.solver = 'EXACT'
            boolean.operation = 'INTERSECT'
            boolean.object = cutter
            boolean.material_mode = 'TRANSFER'
            activate(obj)
            bpy.ops.object.modifier_apply(modifier=boolean.name)
            bpy.data.objects.remove(cutter, do_unlink=True)
            self.assertEqual(len(obj.data.polygons), 6)
        self.wall.hide_set(True)
        self.wall.hide_render = True
        return collection

    def test_exact_boolean_closed_halves_recapture_and_remove(self):
        inner = bpy.data.materials.new("Cut")
        target = self.exact_halves(inner)
        for _ in range(2):
            self.capture_targets(target, inner)
            self.assertEqual(self.check_faces(target.objects, inner), (10, 2))
            for obj in target.objects:
                self.assertEqual(len(obj.modifiers), 1)
        self.assertEqual(bpy.ops.object.remove_plate_projection(), {'FINISHED'})
        self.assertTrue(all(not o.modifiers for o in target.objects))
        self.assertEqual(sum(o.material_slots[p.material_index].material == inner
                             for o in target.objects for p in o.data.polygons), 2)

    def vendor_setup(self):
        sys.dont_write_bytecode = True
        sys.path.insert(0, VENDOR)
        module = addon_utils.enable("RBDLab", default_set=True)
        self.assertIsNotNone(module, "RBDLab could not register")
        version = module.bl_info["version"]
        print("RBDLab integration", version, "Blender", bpy.app.version_string, flush=True)
        r = self.scene.rbdlab
        bpy.context.preferences.addons["RBDLab"].preferences.auto_add_rbd = False
        r.rbdlab_cf_source = {'VERT_OWN'}
        r.rbdlab_cf_source_limit = 8
        r.rbdlab_cf_noise = .24
        r.rbdlab_cf_margin = .001
        r.rbdlab_cf_fast_exact = 'EXACT'
        r.ui.use_auto_uv_cube_projection = False
        # RBDLab uses Python's generator for jitter magnitude and Blender's
        # separate noise generator for its direction.
        random.seed(314159)
        noise.seed_set(314159)
        return r

    def vendor_fracture(self, r, minimum=8, maximum=8):
        activate(self.wall)
        self.assertEqual(bpy.ops.rbdlab.cellfracture(), {'FINISHED'})
        self.assertEqual(bpy.ops.rbdlab.apply_mods(), {'FINISHED'})
        collection = r.active_target_coll
        chunks = [obj for obj in collection.objects if obj.type == 'MESH']
        self.assertGreaterEqual(len(chunks), minimum)
        self.assertLessEqual(len(chunks), maximum)
        self.assertTrue(all(len(o.data.polygons) >= 4 for o in chunks))
        materials = {s.material for o in chunks for s in o.material_slots if s.material}
        inner, = [mat for mat in materials if mat.name.endswith("_Inner_mat")]
        return collection, chunks, inner

    def viewport_override(self):
        area = next(a for a in self.active_window.screen.areas if a.type == 'VIEW_3D')
        region = next(r for r in area.regions if r.type == 'WINDOW')
        return bpy.context.temp_override(window=self.active_window, area=area, region=region)

    def test_rbdlab_applied_fracture_pinned_through_bullet(self):
        r = self.vendor_setup()
        with self.viewport_override():
            # Reproduce an artist starting from a previously captured source.
            activate(self.wall)
            self.assertEqual(bpy.ops.object.capture_plate_projection(), {'FINISHED'})
            self.assertEqual(bpy.ops.object.remove_plate_projection(), {'FINISHED'})
            self.verify_rbdlab_dynamics(*self.vendor_fracture(r), "rbdlab")

    def test_rbdlab_native_particle_scatter_through_bullet(self):
        r = self.vendor_setup()
        r.rbdlab_cf_source = {'PARTICLE_OWN'}
        r.particle_count = 30
        r.rbdlab_cf_source_limit = 30
        r.rbdlab_cf_noise = 0.0
        with self.viewport_override():
            # RBDLab's Cell Fracture operator creates its own particle system in
            # this mode. It may discard empty/sliver cells during application.
            self.verify_rbdlab_dynamics(*self.vendor_fracture(r, 20, 30), "rbdlab-particles")

    def test_rbdlab_project_intact_before_cell(self):
        self.verify_intact_projection(particles=False)

    def test_rbdlab_commit_existing_projection_before_particle_cell(self):
        self.verify_intact_projection(particles=True)

    def test_rbdlab_sequence_plays_on_tumbling_exterior(self):
        self.verify_fractured_sequence('PLAY')

    def test_rbdlab_sequence_holds_on_tumbling_exterior(self):
        self.verify_fractured_sequence('HOLD')

    def verify_fractured_sequence(self, playback):
        # Red and green encode the reference camera UV. Blue identifies the
        # footage frame independently of the chunk pose or reference camera.
        with tempfile.TemporaryDirectory(dir=os.environ.get("MPP_FIXTURES")) as folder:
            image = self.settings.image
            pixels = np.empty(len(image.pixels), dtype=np.float32)
            image.pixels.foreach_get(pixels)
            paths = []
            for number, blue in ((1001, .125), (1002, .875)):
                pixels[2::4] = blue
                image.pixels.foreach_set(pixels)
                image.update()
                path = Path(folder) / f"facade.{number}.exr"
                image.file_format = 'OPEN_EXR'
                image.filepath_raw = str(path)
                image.save()
                paths.append(path)
            sequence = bpy.data.images.load(str(paths[0]), check_existing=False)
            sequence.source = 'SEQUENCE'
            self.settings.image = sequence
            self.settings.playback = playback
            self.settings.sequence_length = len(paths)
            self.expected_blue = {"assembled": .125, "fallen": .875 if playback == 'PLAY' else .125}
            self.verify_intact_projection(particles=False, proof_name=f"intact-sequence-{playback.lower()}")

    def test_rbdlab_intact_without_materials(self):
        self.wall.data.materials.clear()
        self.check_two_inherited_halves()

    def test_rbdlab_intact_with_unused_empty_material_slot(self):
        self.wall.data.materials.append(None)
        self.check_two_inherited_halves()

    def test_rbdlab_intact_with_object_material_override(self):
        slot = self.wall.material_slots[0]
        slot.link = 'OBJECT'
        slot.material = bpy.data.materials.new("Object override")
        self.check_two_inherited_halves()

    def check_two_inherited_halves(self):
        r = self.vendor_setup()
        r.rbdlab_cf_source = {'VERT_CHILD'}
        r.rbdlab_cf_source_limit = 2
        r.rbdlab_cf_noise = 0.0
        with self.viewport_override():
            self.proj.data.type = 'PERSP'
            # Triangulate one end of the box. One of its two capped halves
            # will have the same face count as the original seven-face mesh.
            mesh = self.wall.data
            bm = bmesh.new()
            bm.from_mesh(mesh)
            end = max(bm.faces, key=lambda f: f.calc_center_median().x)
            bmesh.ops.triangulate(bm, faces=[end])
            bm.to_mesh(mesh)
            bm.free()
            seeds = bpy.data.meshes.new("Symmetric split points")
            seeds.from_pydata([(-.6,0,0), (.6,0,0)], [], [])
            child = bpy.data.objects.new("Cell scatter source", seeds)
            self.scene.collection.objects.link(child)
            child.parent = self.wall
            activate(self.wall)
            self.assertEqual(bpy.ops.object.prepare_plate_fracture(), {'FINISHED'})
            material = self.wall.material_slots[mesh.polygons[0].material_index].material
            attr, = (n.attribute_name for n in material.node_tree.nodes if n.type == 'ATTRIBUTE')
            self.assertTrue(bpy.ops.object.remove_plate_projection.poll())
            _, chunks, inner = self.vendor_fracture(r, 2, 2)
            self.assertEqual(self.check_inherited_faces(chunks, inner, material, attr)[:2], (11, 4))
            self.assertIn(len(mesh.polygons), [len(piece.data.polygons) for piece in chunks])
            for piece in chunks:
                activate(piece)
                self.assertFalse(bpy.ops.object.remove_plate_projection.poll(), piece.name)

    def verify_intact_projection(self, particles, proof_name=None):
        r = self.vendor_setup()
        r.ui.use_auto_uv_cube_projection = True
        if particles:
            r.rbdlab_cf_source = {'PARTICLE_OWN'}
            r.particle_count = r.rbdlab_cf_source_limit = 30
            r.rbdlab_cf_noise = 0.0
        else:
            solvers = bpy.types.BooleanModifier.bl_rna.properties['solver'].enum_items.keys()
            # RBDLab 1.6.1 calls its fast solver FAST. Blender 5.0 renamed
            # this enum to FLOAT, so Exact is the shared option on that host.
            r.rbdlab_cf_fast_exact = 'FAST' if 'FAST' in solvers else 'EXACT'
            print("RBDLab Cell solver:", r.rbdlab_cf_fast_exact, flush=True)
        with self.viewport_override():
            activate(self.wall)
            # Perspective across a tilted image plane makes both numerators
            # and depth vary. An ordinary two-channel camera UV cannot pass.
            self.proj.data.type = 'PERSP'
            self.proj.data.lens = 32
            self.proj.location = (2, -6, 3)
            self.proj.rotation_euler = (Vector((0, 0, 2)) - self.proj.location).to_track_quat('-Z', 'Y').to_euler()
            self.wall.data.uv_layers.remove(self.wall.data.uv_layers.active)
            bpy.context.view_layer.update()
            original_camera = self.proj
            self.proj = original_camera.copy()
            self.proj.data = original_camera.data.copy()
            self.scene.collection.objects.link(self.proj)
            self.proj.name = "Reference camera for pixel checks"

            def discard_settings():
                self.settings.camera = None
                self.settings.image = None
                bpy.data.objects.remove(original_camera, do_unlink=True)
                self.scene.camera = None

            if particles:
                self.assertEqual(bpy.ops.object.capture_plate_projection(), {'FINISHED'})
                discard_settings()
            self.assertEqual(bpy.ops.object.prepare_plate_fracture(), {'FINISHED'})
            if not particles:
                discard_settings()
            self.assertIsNone(self.ops.projection_modifier(self.wall))
            material = self.wall.material_slots[self.wall.data.polygons[0].material_index].material
            attr, = (n.attribute_name for n in material.node_tree.nodes if n.type == 'ATTRIBUTE')
            # Generated pieces must inherit everything even when the projector
            # extension cannot run callbacks or recapture an individual chunk.
            if MODULE.startswith("bl_ext."):
                addon_utils.disable(MODULE)
                self.addCleanup(addon_utils.enable, MODULE)
            else:
                extension = importlib.import_module(MODULE)
                extension.unregister()
                self.addCleanup(extension.register)
            self.assertFalse(hasattr(bpy.types.Scene, "plate_projector"))
            _, chunks, inner = self.vendor_fracture(r, 20 if particles else 8, 30 if particles else 8)
            self.assertEqual(bpy.ops.rbdlab.rigidbody_add(), {'FINISHED'})
            self.assertTrue(all(o.rigid_body and o.rigid_body.type == 'ACTIVE' for o in chunks))
            counts = self.check_inherited_faces(chunks, inner, material, attr)
            emission(inner, (1, .08, .015))
            rest = {obj.name: obj.matrix_world.copy() for obj in chunks}
            name = proof_name or ("intact-particles" if particles else "intact-cell")
            self.simulate_and_render(chunks, inner, rest, name)
            print(f"Inherited original perspective capture ({name}): {len(chunks)} rigid bodies, "
                  f"{counts[0]} exterior and {counts[1]} cut faces, {counts[2]} exterior corners", flush=True)

    def check_inherited_faces(self, chunks, inner, material, attr_name):
        exterior = cuts = corners = 0
        center = Vector((0, 0, 2))
        bounds = [(i, sign * half) for i, half in enumerate((1.5, .45, 1.0)) for sign in (-1, 1)]
        for obj in chunks:
            self.assertIsNone(self.ops.projection_modifier(obj))
            coords = obj.data.attributes[attr_name]
            self.assertEqual((coords.domain, coords.data_type), ('CORNER', 'FLOAT_VECTOR'))
            for face in obj.data.polygons:
                positions = [obj.matrix_world @ obj.data.vertices[i].co for i in face.vertices]
                # Identify the original box faces independently from RBDLab's material slots.
                on_shell = any(all(abs((p - center)[axis] - plane) < 5e-5 for p in positions)
                               for axis, plane in bounds)
                self.assertEqual(obj.material_slots[face.material_index].material, material if on_shell else inner)
                if on_shell:
                    exterior += 1
                    for li, position in zip(face.loop_indices, positions):
                        u, v, depth = world_to_camera_view(self.scene, self.proj, position)
                        expected = Vector((u * depth, v * depth, depth))
                        self.assertLess((coords.data[li].vector - expected).length, 2e-5)
                        corners += 1
                else:
                    cuts += 1
        self.assertGreater(min(exterior, cuts), 0)
        return exterior, cuts, corners

    def verify_rbdlab_dynamics(self, target, chunks, inner, proof_name):
        self.assertEqual(bpy.ops.rbdlab.rigidbody_add(), {'FINISHED'})
        self.assertTrue(all(o.rigid_body and o.rigid_body.type == 'ACTIVE' for o in chunks))
        emission(inner, (1, .08, .015))
        self.capture_targets(target, inner)
        counts = self.check_faces(chunks, inner)
        rest = {o.name:o.matrix_world.copy() for o in chunks}
        self.simulate_and_render(chunks, inner, rest, proof_name)
        print(f"Verified RBDLab Cell Fracture + Apply Fracture + Add Rigid Bodies ({proof_name}), "
              f"{len(chunks)} shards, {counts[0]} exterior and {counts[1]} cut faces", flush=True)

    def simulate_and_render(self, chunks, inner, rest, proof_name):
        scene = self.scene
        floor = cube("Passive inclined floor", (0,0,-.18), (20,20,.3))
        floor.rotation_euler.y = math.radians(10)
        floor.data.materials.append(bpy.data.materials.new("Slate"))
        emission(floor.data.materials[0], (.028, .036, .052))
        bpy.ops.rigidbody.object_add()
        floor.rigid_body.type = 'PASSIVE'
        floor.rigid_body.collision_shape = 'BOX'
        # The protrusion catches one side of the falling wall first and
        # imparts angular motion even when the shards initially interlock.
        ledge = cube("Off-centre collision ledge", (-.85, .18, .51), (.48,.6,.55))
        ledge.rotation_euler.y = math.radians(-19)
        ledge.data.materials.append(floor.data.materials[0])
        bpy.ops.rigidbody.object_add()
        ledge.rigid_body.type = 'PASSIVE'
        ledge.rigid_body.collision_shape = 'BOX'
        for o in chunks:
            o.rigid_body.kinematic = False
            o.rigid_body.use_deactivation = False
        view = camera(scene, "Render camera", (3,-9,5), (0,0,1), 5.8)
        scene.camera = view
        scene.frame_end = 38
        cache = scene.rigidbody_world.point_cache
        cache.frame_start, cache.frame_end = 1, scene.frame_end
        scene.frame_set(1)
        with bpy.context.temp_override(point_cache=cache):
            self.assertEqual(bpy.ops.ptcache.bake(bake=True), {'FINISHED'})
        self.assertTrue(cache.is_baked)
        if os.environ.get('MPP_PROOF_DIR'):
            scene.render.resolution_x, scene.render.resolution_y = 640, 480
            scene.cycles.samples = 8
            self.frame_proof_camera(view, chunks)
        with tempfile.TemporaryDirectory(dir=os.environ.get('MPP_FIXTURES')) as tmp:
            scene.frame_set(1)
            self.check_render(chunks, inner, rest, "assembled", Path(tmp), proof_name)
            scene.frame_set(scene.frame_end)
            graph = bpy.context.evaluated_depsgraph_get()
            angles, distances = [], []
            for o in chunks:
                moved = o.evaluated_get(graph).matrix_world
                before = rest[o.name]
                distances.append((moved.translation - before.translation).length)
                angle = before.to_quaternion().rotation_difference(moved.to_quaternion()).angle
                angles.append(min(angle, 2 * math.pi - angle))
            self.assertGreater(max(angles), .25)
            self.assertGreater(min(distances), .1)
            self.check_render(chunks, inner, rest, "fallen", Path(tmp), proof_name)
            print(f"RBDLab Bullet cache: frames 1–{scene.frame_end}, minimum displacement "
                  f"{min(distances):.3f}, max rotation {math.degrees(max(angles)):.1f} degrees", flush=True)

    def frame_proof_camera(self, view, chunks):
        scene = self.scene
        bpy.context.view_layer.update()
        inverse = view.matrix_world.inverted()
        points = []
        for frame in (1, scene.frame_end):
            scene.frame_set(frame)
            graph = bpy.context.evaluated_depsgraph_get()
            for obj in chunks:
                moved = obj.evaluated_get(graph)
                matrix = inverse @ moved.matrix_world
                points.extend((matrix @ vertex.co)[:2] for vertex in moved.data.vertices)
        xy = np.asarray(points)
        low, high = xy.min(axis=0), xy.max(axis=0)
        center = (low + high) * .5
        width, height = high - low
        aspect = scene.render.resolution_x / scene.render.resolution_y
        view.data.ortho_scale = 1.2 * max(width, height * aspect)
        view.location += view.matrix_world.to_quaternion() @ Vector((*center, 0))

    def check_render(self, chunks, inner, rest, label, tmp, proof_name):
        scene = self.scene
        scene.render.image_settings.file_format = 'OPEN_EXR'
        scene.render.image_settings.color_depth = '32'
        scene.render.filepath = str(tmp / f"{label}.exr")
        bpy.ops.render.render(write_still=True)
        image = bpy.data.images.load(scene.render.filepath)
        w, h = image.size
        pixels = np.empty(len(image.pixels), np.float32)
        image.pixels.foreach_get(pixels)
        pixels = pixels.reshape(h,w,4)
        bpy.data.images.remove(image)
        if path := os.environ.get("MPP_PROOF_DIR"):
            proof = Path(path).resolve()
            proof.mkdir(parents=True, exist_ok=True)
            scene.render.image_settings.file_format = 'PNG'
            scene.render.image_settings.color_depth = '8'
            bpy.data.images['Render Result'].save_render(str(proof / f"{proof_name}-{label}.png"), scene=scene)
        graph = bpy.context.evaluated_depsgraph_get()
        chunk_names = set(rest)
        camera = scene.camera
        corners = camera.data.view_frame(scene=scene)
        xs, ys = [c.x for c in corners], [c.y for c in corners]
        direction = camera.matrix_world.to_quaternion() @ Vector((0,0,-1))

        def ray(x,y):
            local = Vector((min(xs)+(x+.5)/w*(max(xs)-min(xs)),
                            min(ys)+(y+.5)/h*(max(ys)-min(ys)), 0))
            hit, point, _, index, obj, transform = scene.ray_cast(graph, camera.matrix_world @ local, direction)
            if hit and obj.name in chunk_names:
                return obj, index, transform, point
            return None

        errors = []
        cut_errors = []
        visible = set()
        for y in range(3,h-3,5):
            for x in range(3,w-3,5):
                center = ray(x,y)
                if not center:
                    continue
                obj, index, transform, point = center
                adjacent = [ray(x+dx,y+dy) for dx,dy in ((-1,-1),(-1,1),(1,-1),(1,1))]
                if any(not a or a[:2] != center[:2] for a in adjacent):
                    continue
                visible.add(obj.name)
                base_face = obj.data.polygons[index]
                if obj.material_slots[base_face.material_index].material == inner:
                    cut_errors.append(max(abs(pixels[y,x,:3] - [1,.08,.015])))
                else:
                    original_point = rest[obj.name] @ (transform.inverted() @ point)
                    uv = world_to_camera_view(scene,self.proj,original_point)
                    expected = [uv.x, uv.y]
                    if hasattr(self, "expected_blue"):
                        expected.append(self.expected_blue[label])
                    errors.append(max(abs(pixels[y,x,:len(expected)] - expected)))
        self.assertGreater(len(errors), 35, label)
        p99 = np.quantile(errors, .99)
        self.assertLess(p99, .015, label)
        if label == "fallen":
            self.assertGreater(len(cut_errors), 15)
            self.assertLess(np.quantile(cut_errors, .99), .01)
            self.assertGreaterEqual(len(visible), 3)
        print(f"RBDLab render {label}: {len(visible)} visible shards, {len(errors)} exterior probes, "
              f"UV p99 {p99:.5f}, {len(cut_errors)} interior probes", flush=True)


if __name__ == '__main__':
    names = ['test_exact_boolean_closed_halves_recapture_and_remove']
    if VENDOR:
        names.extend(['test_rbdlab_applied_fracture_pinned_through_bullet',
                      'test_rbdlab_native_particle_scatter_through_bullet',
                      'test_rbdlab_project_intact_before_cell',
                      'test_rbdlab_commit_existing_projection_before_particle_cell',
                      'test_rbdlab_sequence_plays_on_tumbling_exterior',
                      'test_rbdlab_sequence_holds_on_tumbling_exterior',
                      'test_rbdlab_intact_without_materials',
                      'test_rbdlab_intact_with_unused_empty_material_slot',
                      'test_rbdlab_intact_with_object_material_override'])
    result = unittest.TextTestRunner(verbosity=2).run(unittest.TestSuite(Fracture(n) for n in names))
    if not result.wasSuccessful():
        raise RuntimeError("Fracture integration failed")
