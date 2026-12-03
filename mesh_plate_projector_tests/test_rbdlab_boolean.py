"""Optional RBDLab Boolean Fracture integration. Requires Blender 4.3+ and the licensed add-on."""
import importlib
import os
from pathlib import Path
import random
import sys
import unittest

import addon_utils
import bpy
from bpy_extras.object_utils import world_to_camera_view
from mathutils import Vector
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_fracture import Fracture, activate, emission


class PreparedBoolean(Fracture):
    def test_intact_projection_through_boolean_and_bullet(self):
        self.assertGreaterEqual(bpy.app.version, (4, 3, 0))
        sys.dont_write_bytecode = True
        if vendor := os.environ.get("MPP_RBDLAB_ADDONS"):
            sys.path.insert(0, vendor)
        self.assertIsNotNone(addon_utils.enable("RBDLab", default_set=True))
        self.proj.data.type = 'PERSP'
        self.proj.data.lens = 40
        self.proj.location = (2.25, -7.5, 3.6)
        self.proj.rotation_euler = (self.wall.location - self.proj.location).to_track_quat('-Z', 'Y').to_euler()
        bpy.context.view_layer.update()
        with self.viewport_override():
            activate(self.wall)
            # Boolean solving may move an intersection slightly away from its
            # source face. Carry original world positions as an independent
            # control for that solver error when testing the plate coordinates.
            mesh = self.wall.data
            control = mesh.attributes.new("reference_world_position", 'FLOAT_VECTOR', 'CORNER')
            for loop, sample in zip(mesh.loops, control.data):
                sample.vector = self.wall.matrix_world @ mesh.vertices[loop.vertex_index].co
            self.assertEqual(bpy.ops.object.prepare_plate_fracture(), {'FINISHED'})
            self.assertIsNone(self.ops.projection_modifier(self.wall))
            shell = self.wall.material_slots[self.wall.data.polygons[0].material_index].material
            self.assertNotEqual(shell, self.outer)
            self.assertTrue(shell and shell.use_nodes)
            attribute_name = shell["mesh_plate_fracture_attribute"]
            random.seed(1729)
            self.assertEqual(bpy.ops.rbdlab.boolean_fracture_add(), {'FINISHED'})
            options = self.scene.rbdlab.scatter.boolean_fracture
            options.apply_without_separate = False
            options.auto_add_rbd = True
            self.assertEqual(bpy.ops.rbdlab.boolean_fracture_apply(), {'FINISHED'})
            target = self.scene.rbdlab.active_target_coll
            chunks = [o for o in target.objects if o.type == 'MESH']
            self.assertGreater(len(chunks), 2)
            self.assertTrue(all(o.rigid_body and o.rigid_body.type == 'ACTIVE' for o in chunks))
            interior_materials = set()
            shell_faces = cut_faces = 0
            errors = []
            inherited_errors = []
            geometry_offsets = []
            for obj in chunks:
                self.assertIsNone(self.ops.projection_modifier(obj))
                coordinates = obj.data.attributes[attribute_name]
                self.assertEqual((coordinates.domain, coordinates.data_type), ('CORNER', 'FLOAT_VECTOR'))
                cut_layer = obj.data.attributes["Inner_faces"]
                for face, cut_marker in zip(obj.data.polygons, cut_layer.data):
                    material = obj.material_slots[face.material_index].material
                    if cut_marker.value:
                        self.assertNotEqual(material, shell)
                        interior_materials.add(material)
                        cut_faces += 1
                    else:
                        self.assertEqual(material, shell)
                        shell_faces += 1
                        for index in face.loop_indices:
                            vertex = obj.data.vertices[obj.data.loops[index].vertex_index]
                            want = world_to_camera_view(self.scene, self.proj, obj.matrix_world @ vertex.co)
                            rest_position = obj.data.attributes["reference_world_position"].data[index].vector
                            original = world_to_camera_view(self.scene, self.proj, rest_position)
                            u, v, w = coordinates.data[index].vector
                            errors.append(max(abs(u / w - want.x), abs(v / w - want.y)))
                            inherited_errors.append(max(abs(u / w - original.x), abs(v / w - original.y)))
                            geometry_offsets.append(max(abs(want.x - original.x), abs(want.y - original.y)))
            self.assertGreater(shell_faces, 0)
            self.assertGreater(cut_faces, 0)
            self.assertLess(max(inherited_errors), 1e-5)
            self.assertLess(max(errors), max(1e-5, max(geometry_offsets) + 1e-6))
            self.assertLess(max(errors) * 4096, .1, "Exterior error in pixels at 4K")
            print(f"Boolean control: worst native position offset {max(geometry_offsets):.8f}, "
                  f"plate vs interpolated source {max(inherited_errors):.8f}", flush=True)
            self.assertEqual(len(interior_materials), 1)
            cut = interior_materials.pop()
            self.assertIsNotNone(cut)
            emission(cut, (1, .08, .015))
            rest = {obj.name: obj.matrix_world.copy() for obj in chunks}
            # The concave cuts interlock at frame 1. Mesh contact and damping
            # keep enough scattered pieces in view for the post-impact pixel checks.
            for obj in chunks:
                obj.rigid_body.collision_shape = 'MESH'
                obj.rigid_body.linear_damping = .999
                obj.rigid_body.angular_damping = .75
            self.simulate_and_render(chunks, cut, rest, "boolean-intact")
            print(f"PASS Intact perspective projection through RBDLab Boolean Fracture and Bullet: "
                  f"{len(chunks)} rigid bodies, {shell_faces} shell and {cut_faces} cut faces, "
                  f"{len(errors)} shell corners, maximum UV error {max(errors):.8f}", flush=True)


def main():
    assert bpy.app.version >= (4, 3, 0), "RBDLab enables Boolean Fracture on Blender 4.3+"
    sys.dont_write_bytecode = True
    if os.environ.get("MPP_RBDLAB_ADDONS"):
        sys.path.insert(0, os.environ["MPP_RBDLAB_ADDONS"])
    assert addon_utils.enable("RBDLab", default_set=True)
    module = os.environ.get("MPP_MODULE", "mesh_plate_projector")
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    if module.startswith('bl_ext.'):
        assert addon_utils.enable(module)
    elif not hasattr(bpy.types.Scene, 'plate_projector'):
        importlib.import_module(module).register()
    scene = bpy.context.scene
    scene.render.engine = 'CYCLES'
    window = bpy.context.window_manager.windows[0]
    area = next(a for a in window.screen.areas if a.type == 'VIEW_3D')
    region = next(r for r in area.regions if r.type == 'WINDOW')
    with bpy.context.temp_override(window=window, area=area, region=region):
        bpy.ops.object.select_all(action='SELECT')
        bpy.ops.object.delete()
        bpy.ops.mesh.primitive_cube_add(size=2, location=(0, 0, 2))
        wall = bpy.context.object
        wall.name = 'Boolean wall'
        wall.scale = (1.35, .6, 1.0)
        bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
        outer = bpy.data.materials.new("Original shell")
        wall.data.materials.append(outer)
        random.seed(1729)
        assert bpy.ops.rbdlab.boolean_fracture_add() == {'FINISHED'}
        options = scene.rbdlab.scatter.boolean_fracture
        options.apply_without_separate = False
        options.auto_add_rbd = True
        assert bpy.ops.rbdlab.boolean_fracture_apply() == {'FINISHED'}
        target = scene.rbdlab.active_target_coll
        assert target, "Boolean Fracture did not provide a target collection"
        shards = [o for o in target.objects if o.type == 'MESH']
        assert len(shards) > 1 and all(o.rigid_body for o in shards)
        cut_materials = {o.material_slots[p.material_index].material for o in shards
                         for p in o.data.polygons if o.material_slots[p.material_index].material != outer}
        assert len(cut_materials) == 1 and None not in cut_materials, cut_materials
        cut = cut_materials.pop()
        camera = bpy.data.objects.new("Test projector", bpy.data.cameras.new("Projector"))
        scene.collection.objects.link(camera)
        camera.location = (0, -7, 2)
        camera.rotation_euler = (Vector((0, 0, 2)) - camera.location).to_track_quat('-Z', 'Y').to_euler()
        scene.camera = camera
        settings = scene.plate_projector
        settings.target_mode = 'COLLECTIONS'
        settings.target_collections.add().collection = target
        settings.image = bpy.data.images.new("Test plate", 16, 16)
        settings.keep_material = cut
        bpy.context.view_layer.update()
        assert bpy.ops.object.capture_plate_projection() == {'FINISHED'}
        graph = bpy.context.evaluated_depsgraph_get()
        exterior, interior, errors = 0, 0, []
        for obj in shards:
            group = obj.modifiers[-1].node_group
            coordinates = obj.data.attributes[group["mesh_plate_projector_attribute"]]
            evaluated = obj.evaluated_get(graph)
            for corner, point in zip(obj.data.vertices, coordinates.data):
                u, v, w = point.vector
                want = world_to_camera_view(scene, camera, evaluated.matrix_world @ corner.co)
                errors.append(max(abs(u / w - want.x), abs(v / w - want.y)))
            for polygon in evaluated.data.polygons:
                src = obj.material_slots[obj.data.polygons[polygon.index].material_index].material
                actual = evaluated.material_slots[polygon.material_index].material.original
                if src == cut:
                    assert actual == cut
                    interior += 1
                else:
                    assert actual == group["plate_material"]
                    exterior += 1
        assert exterior > 0 and interior > 0 and max(errors) < .0001
        print(f"PASS RBDLab Boolean Fracture created {len(shards)} rigid bodies, "
              f"{exterior} exterior and {interior} retained cut faces, {len(errors)} checked vertices, "
              f"maximum UV error {max(errors):.8f}", flush=True)


if __name__ == '__main__':
    main()
    test = PreparedBoolean("test_intact_projection_through_boolean_and_bullet")
    if not unittest.TextTestRunner(verbosity=2).run(unittest.TestSuite([test])).wasSuccessful():
        raise RuntimeError("Prepared Boolean Fracture integration failed")
