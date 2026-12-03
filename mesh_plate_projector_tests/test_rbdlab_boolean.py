"""Optional RBDLab Boolean Fracture integration. Requires Blender 4.3+ and the licensed add-on."""
import importlib
import os
from pathlib import Path
import random
import sys

import addon_utils
import bpy
from bpy_extras.object_utils import world_to_camera_view
from mathutils import Vector
import numpy as np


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
