# SPDX-License-Identifier: GPL-3.0-or-later
from hashlib import blake2s
from pathlib import Path
from uuid import uuid4

import bpy
import numpy as np

from .shader import build_material, build_material_modifier, validate_plate_file, validate_sequence_frame
from .targets import OUTPUT_COLLECTION_TAG, projection_targets


TAG = "mesh_plate_projector_attribute"
NATIVE_TAG = "mesh_plate_fracture_attribute"
NATIVE_STATE = "mesh_plate_fracture_source"

# These modifiers do not directly change the mesh's positions or topology.
DATA_ONLY_MODIFIERS = {
    'COLLISION', 'DATA_TRANSFER', 'NORMAL_EDIT', 'PARTICLE_SYSTEM', 'SURFACE',
    'UV_PROJECT', 'UV_WARP', 'VERTEX_WEIGHT_EDIT', 'VERTEX_WEIGHT_MIX',
    'VERTEX_WEIGHT_PROXIMITY', 'WEIGHTED_NORMAL',
}


def uses_viewport_switch(group, visited):
    if group in visited:
        return False
    visited.add(group)
    for node in group.nodes:
        if node.mute:
            continue
        if node.bl_idname == 'GeometryNodeIsViewport' and node.outputs[0].is_linked:
            return True
        if node.type == 'GROUP' and node.node_tree and any(s.is_linked for s in node.outputs):
            if uses_viewport_switch(node.node_tree, visited):
                return True
    return False


def validate_render_stack(obj, render):
    visited = set()
    for mod in obj.modifiers:
        if mod.type in DATA_ONLY_MODIFIERS or not (mod.show_viewport or mod.show_render):
            continue
        if mod.type == 'NODES' and (not mod.node_group or TAG in mod.node_group):
            continue
        reason = None
        if mod.show_viewport != mod.show_render:
            reason = "has different viewport and render visibility"
        elif mod.type == 'MULTIRES' or (mod.type == 'SUBSURF' and mod.subdivision_type != 'SIMPLE'):
            viewport, final = mod.levels, mod.render_levels
            if render.use_simplify:
                viewport = min(viewport, render.simplify_subdivision)
                final = min(final, render.simplify_subdivision_render)
            if viewport != final:
                reason = "has different viewport and render subdivision levels"
        elif mod.type == 'NODES' and uses_viewport_switch(mod.node_group, visited):
            reason = "uses an Is Viewport switch"
        if reason:
            raise ValueError(f"{mod.name} {reason}. Match the geometry or use Capture Evaluated Copy "
                             "to freeze the viewport mesh")


def projection_modifier(obj):
    if not obj:
        return None
    return next((m for m in reversed(obj.modifiers) if m.type == 'NODES' and m.node_group
                 and TAG in m.node_group), None)


def projected_points(mesh, world_matrix, camera, scene, graph):
    render = scene.render
    projection = camera.calc_matrix_camera(
        graph, x=render.resolution_x, y=render.resolution_y,
        scale_x=render.pixel_aspect_x, scale_y=render.pixel_aspect_y)
    view = camera.matrix_world.normalized().inverted() @ world_matrix
    transform = np.asarray(projection @ view, dtype=np.float64)
    points = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
    mesh.vertices.foreach_get("co", points)
    points = points.reshape(-1, 3)
    clip = points @ transform.T[:3] + transform[:, 3]
    result = np.empty((len(points), 3), dtype=np.float32)
    result[:, :2] = .5 * (clip[:, :2] + clip[:, 3, None])
    if camera.data.type == 'PERSP':
        result[:, 2] = clip[:, 3]
    else:
        # Orthographic XY already contains UV; Z is only used to reject the back side.
        view_z = np.asarray(view)[2]
        result[:, 2] = -(points @ view_z[:3] + view_z[3])
    return result


def capture_attribute(context, obj, camera, attr_name):
    mesh = obj.data
    count = len(mesh.vertices)
    if not count:
        raise ValueError("The mesh has no editable vertices. Use Capture Evaluated Copy")
    # Track original vertices through deformation and possible index reordering.
    # The extra projection test below also supports interpolating modifiers, e.g. subdivision.
    index_name = attr_name + "_index"
    marker = mesh.attributes.new(index_name, 'INT', 'POINT')
    try:
        marker.data.foreach_set("value", np.arange(1, count + 1, dtype=np.int32))
        mesh.update()
        context.view_layer.update()
        graph = context.evaluated_depsgraph_get()
        evaluated = obj.evaluated_get(graph)
        visible_mesh = evaluated.data
        if not len(visible_mesh.polygons):
            raise ValueError("The evaluated mesh has no faces")
        cam = camera.evaluated_get(graph)
        expected = projected_points(visible_mesh, evaluated.matrix_world, cam, context.scene, graph)
        if not np.isfinite(expected).all():
            raise ValueError("The camera or mesh produced invalid projection coordinates")
        if np.min(expected[:, 2]) <= 0:
            corners = np.empty(len(visible_mesh.loops), dtype=np.int32)
            visible_mesh.loops.foreach_get("vertex_index", corners)
            if not np.any(expected[corners, 2] > 0):
                raise ValueError("All faces are behind the projection camera")
        index_layer = visible_mesh.attributes.get(index_name)
        values = None
        if index_layer and len(index_layer.data) == count and len(expected) == count:
            indices = np.empty(count, dtype=np.int32)
            index_layer.data.foreach_get("value", indices)
            if np.array_equal(np.sort(indices), np.arange(1, count + 1)):
                values = np.empty_like(expected)
                values[indices - 1] = expected
        if values is None:
            values = projected_points(mesh, evaluated.matrix_world, cam, context.scene, graph)
    finally:
        mesh.attributes.remove(mesh.attributes[index_name])

    attr = mesh.attributes.new(attr_name, 'FLOAT_VECTOR', 'POINT')
    attr.data.foreach_set("vector", values.ravel())
    mesh.update()
    context.view_layer.update()
    checked = obj.evaluated_get(context.evaluated_depsgraph_get()).data.attributes.get(attr_name)
    problem = "Modifiers change the projected geometry. Use Capture Evaluated Copy"
    if not checked or checked.data_type != 'FLOAT_VECTOR' or len(checked.data) != len(expected):
        raise ValueError(problem)
    actual = np.empty(expected.size, dtype=np.float32)
    checked.data.foreach_get("vector", actual)
    if not np.allclose(actual.reshape(-1, 3), expected, rtol=2e-5, atol=2e-6):
        raise ValueError(problem)


def release_group(group):
    if group and not group.users:
        material = group.get("plate_material")
        bpy.data.node_groups.remove(group)
        if material and not material.users:
            bpy.data.materials.remove(material)


def editable_mesh(obj):
    if not obj.is_editable or obj.override_library:
        raise ValueError("This object is linked or overridden. Use Capture Evaluated Copy")
    if obj.data.users > 1 or obj.data.library:
        original = obj.data
        obj.data = original.copy()
        return original
    return None


def restore_mesh(obj, original):
    if original:
        private = obj.data
        obj.data = original
        if not private.users:
            bpy.data.meshes.remove(private)


def interior_faces(evaluated, material):
    override_slots = {}
    matching_slots = []
    for i, slot in enumerate(evaluated.material_slots):
        matches = slot.material is not None and slot.material.original == material
        if matches:
            matching_slots.append(i)
        if slot.link == 'OBJECT':
            override_slots[i] = matches
    faces = evaluated.data.polygons
    protected = 0
    if matching_slots:
        protected = int(np.count_nonzero(np.isin(face_indices(evaluated.data), matching_slots)))
    return override_slots, (protected, len(faces))


def prepared_face_counts(obj):
    result = {}
    if not obj or obj.type != 'MESH':
        return result
    counts = None
    for index, slot in enumerate(obj.material_slots):
        mat = slot.material
        name = mat.get(NATIVE_TAG) if mat else None
        layer = obj.data.attributes.get(name) if isinstance(name, str) and name else None
        if layer and layer.domain == 'CORNER' and layer.data_type == 'FLOAT_VECTOR':
            if counts is None:
                counts = np.bincount(face_indices(obj.data), minlength=len(obj.material_slots))
            if counts[index]:
                result[mat] = result.get(mat, 0) + int(counts[index])
    return result


def prepared_projection(obj):
    return next(iter(prepared_face_counts(obj)), None)


def can_remove_prepared(obj):
    if not obj or obj.type != 'MESH':
        return False
    mesh = obj.data
    state = mesh.get(NATIVE_STATE)
    if not hasattr(state, "get") or state.get("faces") != len(mesh.polygons):
        return False
    slot = state.get("slot", -1)
    material = state.get("material")
    name = state.get("indices")
    layer = mesh.attributes.get(name) if isinstance(name, str) and name else None
    slots = state.get("slots")
    if (not isinstance(slot, int) or not 0 <= slot < len(mesh.materials)
            or not isinstance(material, bpy.types.Material) or mesh.materials[slot] != material
            or not layer or layer.domain != 'FACE' or layer.data_type != 'INT'
            or not hasattr(slots, "get") or not isinstance(state.get("topology"), str)
            or "had_indices" not in state or not isinstance(material.get(NATIVE_TAG), str)):
        return False
    for key in ("filled", "filled_data"):
        saved = state.get(key)
        if not isinstance(saved, str):
            return False
        for index in saved.split(",") if saved else ():
            if not index.isdecimal() or int(index) >= slot:
                return False
            if key == "filled_data" and mesh.materials[int(index)] != slots.get(index):
                return False
    original_slots = list(obj.material_slots)[:slot + 1]
    return (state.get("links") == "".join(s.link[0] for s in original_slots)
            and all(slots.get(str(i)) == s.material for i, s in enumerate(original_slots)))


def face_indices(mesh):
    indices = np.empty(len(mesh.polygons), dtype=np.int32)
    mesh.polygons.foreach_get("material_index", indices)
    return indices


def topology_signature(mesh):
    # Vertex positions may be edited after projection. A rebuilt face layout
    # must never be assigned the intact wall's historical material indices.
    digest = blake2s(digest_size=16)
    for items, field in ((mesh.polygons, "loop_start"), (mesh.loops, "vertex_index")):
        values = np.empty(len(items), dtype=np.int32)
        items.foreach_get(field, values)
        digest.update(values)
    return digest.hexdigest()


def corner_values(mesh, attribute):
    values = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
    attribute.data.foreach_get("vector", values)
    vertices = np.empty(len(mesh.loops), dtype=np.int32)
    mesh.loops.foreach_get("vertex_index", vertices)
    return values.reshape(-1, 3)[vertices].ravel()


def face_mask(obj, material):
    if not material:
        return np.zeros(len(obj.data.polygons), dtype=bool)
    slots = [i for i, slot in enumerate(obj.material_slots) if slot.material and slot.material.original == material]
    return np.isin(face_indices(obj.data), slots)


def prepare_fracture(context, obj, settings, camera, old):
    if obj.data.get(NATIVE_STATE):
        raise ValueError("Remove the existing projections from the intact mesh before preparing another capture")
    if sum(mod.type == 'NODES' and mod.node_group is not None and TAG in mod.node_group
           for mod in obj.modifiers) > 1:
        raise ValueError("Keep one projection modifier on the intact mesh before preparing it")
    validate_render_stack(obj, context.scene.render)
    graph = context.evaluated_depsgraph_get()
    evaluated = obj.evaluated_get(graph)
    check_instances(obj, evaluated, graph)
    # Native slots sit before the modifier stack. A material selection can
    # move faces when the native material replaces their original assignment.
    check_shape = any(m != old and m.show_viewport and m.type not in DATA_ONLY_MODIFIERS for m in obj.modifiers)
    if check_shape:
        shape = np.empty(3 * len(evaluated.data.vertices), dtype=np.float32)
        evaluated.data.vertices.foreach_get("co", shape)
        topology = topology_signature(evaluated.data)

    original = editable_mesh(obj)
    mesh = obj.data
    group = old.node_group if old else None
    source_name = group[TAG] if old else "plate_" + uuid4().hex
    corner_name = "plate_corner_" + uuid4().hex
    indices_name = corner_name + "_slots"
    material = None
    added_slot = None
    filled_slots = []
    filled_data = []
    had_indices = mesh.attributes.get("material_index") is not None
    wrote_indices = False
    indices = face_indices(mesh)
    if old:
        previous_visibility = old.show_viewport
    try:
        if old:
            old.show_viewport = False
            context.view_layer.update()
            source_material = group.get("plate_material")
            if not source_material or not source_material.use_nodes:
                raise ValueError("The captured plate material is missing")
            material = source_material.copy()
            readers = [n for n in material.node_tree.nodes if n.type == 'ATTRIBUTE' and n.attribute_name == source_name]
            if not readers:
                raise ValueError("The captured shader no longer reads its projection coordinates")
            for node in readers:
                node.attribute_name = corner_name
            keep = group.get("keep_material")
        else:
            capture_attribute(context, obj, camera, source_name)
            material = bpy.data.materials.new(obj.name + " · Fracture Plate")
            build_material(material, corner_name, camera.data.type, settings, context.scene.frame_current)
            keep = settings.keep_material
        source = mesh.attributes.get(source_name)
        if not source or source.domain != 'POINT' or source.data_type != 'FLOAT_VECTOR':
            raise ValueError("The captured mesh coordinates are missing")
        graph = context.evaluated_depsgraph_get()
        evaluated = obj.evaluated_get(graph)
        evaluated_source = evaluated.data.attributes.get(source_name)
        if not evaluated_source or evaluated_source.domain != 'POINT':
            raise ValueError("The modifier stack discards the captured mesh coordinates")
        expected = corner_values(evaluated.data, evaluated_source)
        protected = face_mask(evaluated, keep)
        protected_base = face_mask(obj, keep)
        if np.all(protected):
            raise ValueError("Every face is protected. Choose an exterior surface to project")

        # New Boolean intersection vertices can come from the cutter. Corner
        # attributes interpolate on the contributing exterior face instead.
        values = corner_values(mesh, source)
        corners = mesh.attributes.new(corner_name, 'FLOAT_VECTOR', 'CORNER')
        corners.data.foreach_set("vector", values)
        backup = mesh.attributes.new(indices_name, 'INT', 'FACE')
        backup.data.foreach_set("value", indices)
        material[NATIVE_TAG] = corner_name
        # RBDLab consults actual material slots on its operands and expects
        # every slot to contain a material. Keep the original slots restorable.
        for i, slot in enumerate(obj.material_slots):
            if slot.material is None:
                slot.material = material
                filled_slots.append(i)
            if slot.link == 'OBJECT' and mesh.materials[i] is None:
                mesh.materials[i] = slot.material
                filled_data.append(i)
        added_slot = len(mesh.materials)
        mesh.materials.append(material)
        wrote_indices = True
        mesh.polygons.foreach_set("material_index", np.where(protected_base, indices, added_slot).astype(np.int32))
        mesh.update()
        context.view_layer.update()
        evaluated = obj.evaluated_get(context.evaluated_depsgraph_get())
        current = evaluated.data.attributes.get(corner_name)
        if not current or current.domain != 'CORNER' or len(current.data) * 3 != expected.size:
            raise ValueError("Apply the geometry modifiers or use an evaluated copy before preparing this mesh")
        actual = np.empty_like(expected)
        current.data.foreach_get("vector", actual)
        if check_shape:
            final = np.empty(3 * len(evaluated.data.vertices), dtype=np.float32)
            evaluated.data.vertices.foreach_get("co", final)
            if (final.shape != shape.shape or not np.allclose(final, shape, rtol=1e-7, atol=1e-7)
                    or topology_signature(evaluated.data) != topology):
                raise ValueError("The modifier stack changes the wall's shape when its material changes. "
                                 "Apply the geometry modifiers or use an evaluated copy")
        if (not np.allclose(actual, expected, rtol=2e-5, atol=2e-6)
                or not np.array_equal(face_mask(evaluated, material), ~protected)
                or (keep and not np.array_equal(face_mask(evaluated, keep), protected))):
            raise ValueError("The modifier stack changes the fracture coordinates or face materials. "
                             "Apply the geometry modifiers or use an evaluated copy")
        mesh[NATIVE_STATE] = {
            "material": material, "slot": added_slot, "faces": len(indices), "indices": indices_name,
            "had_indices": had_indices, "topology": topology_signature(mesh),
            "filled": ",".join(map(str, filled_slots)), "filled_data": ",".join(map(str, filled_data)),
            "links": "".join(s.link[0] for s in obj.material_slots),
            "slots": {str(i): s.material for i, s in enumerate(obj.material_slots)},
        }
    except Exception:
        if NATIVE_STATE in mesh:
            del mesh[NATIVE_STATE]
        if added_slot == 0:
            mesh.materials.clear()
        elif added_slot is not None and added_slot < len(mesh.materials):
            mesh.materials.pop(index=added_slot)
        if wrote_indices and added_slot:
            mesh.polygons.foreach_set("material_index", indices)
        for i in filled_slots:
            obj.material_slots[i].material = None
        for i in filled_data:
            mesh.materials[i] = None
        cleanup = [corner_name, indices_name]
        if not old:
            cleanup.append(source_name)
        if not had_indices:
            cleanup.append("material_index")
        for name in cleanup:
            layer = mesh.attributes.get(name)
            if layer is not None:
                mesh.attributes.remove(layer)
        if material and not material.users:
            bpy.data.materials.remove(material)
        if old:
            old.show_viewport = previous_visibility
        restore_mesh(obj, original)
        raise

    if old:
        obj.modifiers.remove(old)
    discard_unused_coordinates(obj, {source_name})
    release_group(group)
    mesh.update()


def remove_prepared(obj):
    if obj.data[NATIVE_STATE]["topology"] != topology_signature(obj.data):
        raise ValueError("The face layout changed after fracture preparation. Restore the intact mesh to remove its projection")
    editable_mesh(obj)
    mesh = obj.data
    state = mesh[NATIVE_STATE]
    material = state["material"]
    layer = mesh.attributes[state["indices"]]
    indices = np.empty(len(layer.data), dtype=np.int32)
    layer.data.foreach_get("value", indices)
    slot = state["slot"]
    current = face_indices(mesh)
    projected = current == slot
    if not slot and len(mesh.materials) == 1:
        mesh.materials.clear()
    elif not slot and np.any(projected):
        # Retain unshaded faces when a formerly slotless wall gained a
        # material. An empty slot keeps those faces separate from artist paint.
        mesh.materials[0] = None
    else:
        current[current > slot] -= 1
        current[projected] = indices[projected]
        active = obj.active_material_index
        mesh.materials.pop(index=slot)
        if active > slot:
            obj.active_material_index = active - 1
        mesh.polygons.foreach_set("material_index", current)
    for index in state["filled"].split(","):
        if index and int(index) < len(obj.material_slots) and obj.material_slots[int(index)].material == material:
            obj.material_slots[int(index)].material = None
    for index in state["filled_data"].split(","):
        if index:
            mesh.materials[int(index)] = None
    if not state["had_indices"] and not np.any(face_indices(mesh)):
        material_index = mesh.attributes.get("material_index")
        if material_index:
            mesh.attributes.remove(material_index)
    mesh.attributes.remove(mesh.attributes[state["indices"]])
    discard_unused_coordinates(obj, {material[NATIVE_TAG]})
    del mesh[NATIVE_STATE]
    if not material.users:
        bpy.data.materials.remove(material)
    mesh.update()


def install_projection(context, obj, settings, camera):
    attr_name = "plate_" + uuid4().hex
    original = editable_mesh(obj)
    old = projection_modifier(obj)
    old_group = old.node_group if old else None
    if old:
        old_index = obj.modifiers.find(old.name)
        old_visibility = old.show_viewport, old.show_render
    material = group = new_mod = None
    try:
        if old:
            # The replacement will sit after the artist's full stack. Downstream
            # geometry modifiers may use the underlying material as a selection.
            old.show_viewport = False
        capture_attribute(context, obj, camera, attr_name)
        material = bpy.data.materials.new(obj.name + " · Projected Plate")
        build_material(material, attr_name, camera.data.type, settings, context.scene.frame_current)
        group = bpy.data.node_groups.new(obj.name + " · Plate Material", 'GeometryNodeTree')
        keep = settings.keep_material
        override_slots = {}
        coverage = (0, 0)
        if keep:
            evaluated = obj.evaluated_get(context.evaluated_depsgraph_get())
            override_slots, coverage = interior_faces(evaluated, keep)
            group["keep_material"] = keep
        build_material_modifier(group, material, keep, override_slots)
        group[TAG] = attr_name
        group["plate_material"] = material
        group["source_camera"] = camera.name
        group["capture_frame"] = context.scene.frame_current
        if old:
            if old_index != len(obj.modifiers) - 1:
                obj.modifiers.move(old_index, len(obj.modifiers) - 1)
            old.node_group = group
            old.show_viewport = old.show_render = True
        else:
            new_mod = obj.modifiers.new("Mesh Plate Projection", 'NODES')
            new_mod.node_group = group
    except Exception:
        if old:
            old.node_group = old_group
            old.show_viewport, old.show_render = old_visibility
            current = obj.modifiers.find(old.name)
            if current != old_index:
                obj.modifiers.move(current, old_index)
        if new_mod:
            obj.modifiers.remove(new_mod)
        if group:
            bpy.data.node_groups.remove(group)
        if material and not material.users:
            bpy.data.materials.remove(material)
        attr = obj.data.attributes.get(attr_name)
        if attr is not None:
            obj.data.attributes.remove(attr)
        restore_mesh(obj, original)
        raise

    if old_group:
        discard_unused_coordinates(obj, {old_group[TAG]})
        release_group(old_group)
    obj.data.update()
    return coverage


def check_instances(obj, evaluated, graph):
    # evaluated.data exposes only the mesh component of Geometry Nodes.
    if any(m.type == 'NODES' and m.show_viewport and m.node_group and TAG not in m.node_group
           for m in obj.modifiers):
        if any(i.is_instance and i.parent == evaluated for i in graph.object_instances):
            raise ValueError("Add Realize Instances before the Geometry Nodes output, then capture again")


def discard_unused_coordinates(obj, names):
    # A surviving shader or geometry modifier can still use these coordinates.
    materials = set(obj.data.materials)
    materials.update(slot.material for slot in obj.material_slots)
    pending = []
    for mod in obj.modifiers:
        if mod.type != 'NODES' or not mod.node_group:
            continue
        names.discard(mod.node_group.get(TAG))
        pending.append(mod.node_group)
        for key, value in mod.items():
            if isinstance(value, bpy.types.Material):
                materials.add(value)
            elif key.endswith("_attribute_name") and isinstance(value, str):
                names.discard(value)
    pending.extend(mat.node_tree for mat in materials if mat and mat.use_nodes)
    seen = set()
    while names and pending:
        tree = pending.pop()
        if tree in seen:
            continue
        seen.add(tree)
        for node in tree.nodes:
            if node.type == 'SCRIPT':
                return  # OSL can request attributes by name at run time.
            if node.type == 'ATTRIBUTE':
                names.discard(node.attribute_name)
            elif node.type == 'GROUP' and node.node_tree:
                pending.append(node.node_tree)
            elif node.bl_idname == 'GeometryNodeInputNamedAttribute':
                name = node.inputs['Name']
                if name.is_linked:
                    return  # The geometry graph computes the attribute name.
                names.discard(name.default_value)
            if tree.bl_idname == 'GeometryNodeTree':
                for socket in node.inputs:
                    if socket.type == 'MATERIAL' and socket.default_value and socket.default_value.use_nodes:
                        pending.append(socket.default_value.node_tree)
    for name in names:
        attr = obj.data.attributes.get(name)
        if attr is not None:
            obj.data.attributes.remove(attr)


def snapshot(context, obj):
    # A trailing projection only assigns a material. Read the underlying faces
    # so removing the new copy's projection restores those face assignments.
    # An earlier modifier can affect downstream geometry through materials and
    # must remain in the stack when sampling the visible viewport shape.
    suspended = []
    coordinates = {mod.node_group[TAG] for mod in obj.modifiers if mod.type == 'NODES'
                   and mod.node_group and TAG in mod.node_group}
    mesh = copy = None
    try:
        try:
            # The viewport toggle is writable in memory even on library-linked
            # objects. Restore it after evaluation for every source and exit path.
            for mod in reversed(obj.modifiers):
                if not mod.show_viewport:
                    continue
                if mod.type != 'NODES' or not mod.node_group or TAG not in mod.node_group:
                    break
                mod.show_viewport = False
                suspended.append(mod)
            graph = context.evaluated_depsgraph_get()
            evaluated = obj.evaluated_get(graph)
            check_instances(obj, evaluated, graph)
            transform = evaluated.matrix_world.copy()
            mesh = bpy.data.meshes.new_from_object(
                evaluated, preserve_all_data_layers=True, depsgraph=graph)
            for i, slot in enumerate(evaluated.material_slots):
                if slot.link == 'OBJECT':
                    mesh.materials[i] = slot.material.original if slot.material else None
        finally:
            for mod in suspended:
                mod.show_viewport = True
        copy = bpy.data.objects.new(obj.name + " · Plate", mesh)
        discard_unused_coordinates(copy, coordinates)
        copy.matrix_world = transform
        # An unparented object stores translation, rotation and scale. Preserve
        # inherited shear by putting the residual into its vertices.
        basis = copy.matrix_basis.copy()
        if not np.allclose(basis, transform, rtol=1e-6, atol=1e-7):
            if basis.determinant() == 0.0:
                copy.scale = (1, 1, 1)
                basis = copy.matrix_basis.copy()
            mesh.transform(basis.inverted() @ transform)
        return copy
    except Exception:
        if copy is not None:
            bpy.data.objects.remove(copy, do_unlink=True)
        if mesh is not None and not mesh.users:
            bpy.data.meshes.remove(mesh)
        raise


def new_output_collection(scene):
    collection = bpy.data.collections.new("Projected Copies")
    try:
        collection[OUTPUT_COLLECTION_TAG] = True
        scene.collection.children.link(collection)
    except Exception:
        bpy.data.collections.remove(collection)
        raise
    return collection


def capture_copies(context, sources, settings, cam, failures):
    # Snapshot every source before linking outputs. An artist's Geometry Nodes
    # graph may read an entire collection that will also contain the copies.
    copies = []
    for source in sources:
        try:
            copies.append((source, snapshot(context, source)))
        except Exception as error:
            failures.append((source.name, str(error)))
    destination = context.collection
    output = None
    successful = []
    for source, obj in copies:
        try:
            if settings.target_mode != 'ACTIVE' and output is None:
                output = new_output_collection(context.scene)
                destination = output
            destination.objects.link(obj)
            if getattr(context.space_data, "local_view", None):
                obj.local_view_set(context.space_data, True)
            coverage = install_projection(context, obj, settings, cam)
        except Exception as error:
            mesh = obj.data
            bpy.data.objects.remove(obj, do_unlink=True)
            if not mesh.users:
                bpy.data.meshes.remove(mesh)
            failures.append((source.name, str(error)))
        else:
            successful.append((source, obj, coverage))
    if output is not None and not successful:
        bpy.data.collections.remove(output)
    if successful:
        active_source = context.view_layer.objects.active
        active_copy = successful[0][1]
        for selected in list(context.selected_objects):
            selected.select_set(False)
        for source, obj, _coverage in successful:
            obj.select_set(True)
            if source == active_source:
                active_copy = obj
        context.view_layer.objects.active = active_copy
    return [coverage for _, _, coverage in successful]


def report_result(operator, completed, success_message, failures, warning=False):
    if not completed and not failures:
        operator.report({'ERROR'}, "No eligible target meshes")
        return {'CANCELLED'}
    if failures:
        details = "\n".join(f"{name}: {reason}" for name, reason in failures)
        if not completed:
            operator.report({'ERROR'}, details)
            return {'CANCELLED'}
        operator.report({'WARNING'}, f"{success_message}. Skipped {len(failures)}.\n{details}")
    else:
        operator.report({'WARNING'} if warning else {'INFO'}, success_message)
    return {'FINISHED'}


def validate_capture_source(scene, settings, camera):
    image = settings.image
    if not camera or camera.type != 'CAMERA' or not any(item == camera for item in scene.objects):
        raise ValueError("Choose a camera in this scene")
    if camera.data.type not in {'PERSP', 'ORTHO'}:
        raise ValueError("Choose a perspective or orthographic camera")
    if not image or image.source not in {'FILE', 'MOVIE', 'SEQUENCE', 'GENERATED'}:
        raise ValueError("Choose a still image, movie or loaded image sequence")
    if image.source == 'SEQUENCE':
        validate_sequence_frame(settings, scene.frame_current)
    elif image.source in {'FILE', 'MOVIE'} and image.filepath:
        validate_plate_file(image, Path(bpy.path.abspath(image.filepath, library=image.library)))
    elif 0 in image.size:
        raise ValueError("The plate has no readable pixels. Check its file path")


class PLATEPROJECTOR_OT_prepare_fracture(bpy.types.Operator):
    bl_idname = "object.prepare_plate_fracture"
    bl_label = "Project for Fracture"
    bl_description = "Store a camera plate on the intact mesh so RBDLab can carry it onto the exterior of the chunks. An existing capture keeps its original framing"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return context.mode == 'OBJECT' and bool(projection_targets(context))

    def execute(self, context):
        settings = context.scene.plate_projector
        camera = settings.camera or context.scene.camera
        completed = 0
        failures = []
        targets = [(obj, projection_modifier(obj), prepared_face_counts(obj)) for obj in projection_targets(context)]
        source_error = None
        if any(not old and not prepared for _, old, prepared in targets):
            try:
                validate_capture_source(context.scene, settings, camera)
            except (OSError, RuntimeError, ValueError) as error:
                source_error = str(error)
        for obj, old, prepared in targets:
            try:
                if old or not prepared:
                    if source_error and not old:
                        raise ValueError(source_error)
                    prepare_fracture(context, obj, settings, camera, old)
                completed += 1
            except Exception as error:
                failures.append((obj.name, str(error)))
        noun = "mesh" if completed == 1 else "meshes"
        message = f"Projection ready for fracture on {completed} {noun}"
        existing = [(obj, counts) for obj, old, counts in targets if counts and not old]
        if existing:
            projected = sum(sum(counts.values()) for _, counts in existing)
            total = sum(len(obj.data.polygons) for obj, _ in existing)
            message += f". Previously prepared meshes kept their assignments ({projected} of {total} faces projected)"
        return report_result(self, completed, message, failures)


class PLATEPROJECTOR_OT_capture(bpy.types.Operator):
    bl_idname = "object.capture_plate_projection"
    bl_label = "Capture on Mesh"
    bl_description = "Pin the camera framing at the current frame to the target meshes"
    bl_options = {'REGISTER', 'UNDO'}

    as_copy: bpy.props.BoolProperty(
        name="Capture Evaluated Copy",
        description="Project onto an independent snapshot of the visible mesh, including its modifiers",
        default=False, options={'SKIP_SAVE'})

    @classmethod
    def poll(cls, context):
        return context.mode == 'OBJECT' and bool(projection_targets(context))

    def execute(self, context):
        s = context.scene
        settings = s.plate_projector
        cam = settings.camera or s.camera
        try:
            validate_capture_source(s, settings, cam)
        except (OSError, RuntimeError, ValueError) as error:
            self.report({'ERROR'}, str(error))
            return {'CANCELLED'}
        sources = projection_targets(context)
        failures = []
        if self.as_copy:
            captures = capture_copies(context, sources, settings, cam, failures)
        else:
            captures = []
            for obj in sources:
                try:
                    validate_render_stack(obj, s.render)
                    graph = context.evaluated_depsgraph_get()
                    check_instances(obj, obj.evaluated_get(graph), graph)
                    captures.append(install_projection(context, obj, settings, cam))
                except Exception as error:
                    failures.append((obj.name, str(error)))
        completed = len(captures)
        noun = "mesh" if completed == 1 else "meshes"
        message = f"Captured {cam.name} on {completed} {noun} at frame {s.frame_current}"
        warning = False
        if completed and settings.keep_material:
            protected = sum(count for count, _ in captures)
            faces = sum(count for _, count in captures)
            message += f". Kept {protected} of {faces} faces with '{settings.keep_material.name}'"
            warning = protected == 0 or protected == faces
            if protected == 0:
                message += ". Choose the material assigned to the fracture cuts, then recapture"
            elif protected == faces:
                message += ". All faces are protected. Assign a separate exterior material, then recapture"
        return report_result(self, completed, message, failures, warning)


class PLATEPROJECTOR_OT_remove(bpy.types.Operator):
    bl_idname = "object.remove_plate_projection"
    bl_label = "Remove Projection"
    bl_description = "Remove the captured coordinates and reveal the mesh's original materials"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return context.mode == 'OBJECT' and any(projection_modifier(obj) or can_remove_prepared(obj)
                                                for obj in projection_targets(context))

    def execute(self, context):
        completed = 0
        failures = []
        for obj in projection_targets(context):
            mod = projection_modifier(obj)
            try:
                if not mod:
                    if can_remove_prepared(obj):
                        remove_prepared(obj)
                        completed += 1
                    continue
                editable_mesh(obj)
                group = mod.node_group
                obj.modifiers.remove(mod)
                discard_unused_coordinates(obj, {group[TAG]})
                release_group(group)
                obj.data.update()
                completed += 1
            except Exception as error:
                failures.append((obj.name, str(error)))
        noun = "mesh" if completed == 1 else "meshes"
        return report_result(self, completed, f"Removed projection from {completed} {noun}", failures)
