# SPDX-License-Identifier: GPL-3.0-or-later
from uuid import uuid4

import bpy
import numpy as np

from .shader import build_material, build_material_modifier, validate_sequence_frame
from .targets import OUTPUT_COLLECTION_TAG, projection_targets


TAG = "mesh_plate_projector_attribute"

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
        if np.max(expected[:, 2]) <= 0:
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


def remove_unused_attribute(obj, name):
    # Duplicated modifiers on one object can still refer to the same capture.
    if any(m.type == 'NODES' and m.node_group and m.node_group.get(TAG) == name
           for m in obj.modifiers):
        return
    attr = obj.data.attributes.get(name)
    if attr is not None:
        obj.data.attributes.remove(attr)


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
        indices = np.empty(len(faces), dtype=np.int32)
        faces.foreach_get("material_index", indices)
        protected = int(np.count_nonzero(np.isin(indices, matching_slots)))
    return override_slots, (protected, len(faces))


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
        remove_unused_attribute(obj, old_group[TAG])
        release_group(old_group)
    obj.data.update()
    return coverage


def check_instances(obj, evaluated, graph):
    # evaluated.data exposes only the mesh component of Geometry Nodes.
    if any(m.type == 'NODES' and m.show_viewport and m.node_group and TAG not in m.node_group
           for m in obj.modifiers):
        if any(i.is_instance and i.parent == evaluated for i in graph.object_instances):
            raise ValueError("Add Realize Instances before the Geometry Nodes output, then capture again")


def discard_unused_snapshot_coordinates(mesh, names):
    # The snapshot has no source modifiers. Keep a former capture only if a
    # surviving material still reads it, including through a shader node group.
    pending = [mat.node_tree for mat in mesh.materials if mat and mat.use_nodes]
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
    for name in names:
        attr = mesh.attributes.get(name)
        if attr is not None:
            mesh.attributes.remove(attr)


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
        discard_unused_snapshot_coordinates(mesh, coordinates)

        copy = bpy.data.objects.new(obj.name + " · Plate", mesh)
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
        image = settings.image
        if not cam or cam.type != 'CAMERA' or not any(item == cam for item in s.objects):
            self.report({'ERROR'}, "Choose a camera in this scene")
            return {'CANCELLED'}
        if cam.data.type not in {'PERSP', 'ORTHO'}:
            self.report({'ERROR'}, "Choose a perspective or orthographic camera")
            return {'CANCELLED'}
        if not image or image.source not in {'FILE', 'MOVIE', 'SEQUENCE', 'GENERATED'}:
            self.report({'ERROR'}, "Choose a still image, movie or loaded image sequence")
            return {'CANCELLED'}
        if image.source == 'SEQUENCE':
            try:
                validate_sequence_frame(settings, s.frame_current)
            except (OSError, RuntimeError, ValueError) as error:
                self.report({'ERROR'}, str(error))
                return {'CANCELLED'}
        elif 0 in image.size:
            self.report({'ERROR'}, "The plate has no readable pixels. Check its file path")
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
        return context.mode == 'OBJECT' and any(projection_modifier(obj) for obj in projection_targets(context))

    def execute(self, context):
        completed = 0
        failures = []
        for obj in projection_targets(context):
            mod = projection_modifier(obj)
            if not mod:
                continue
            try:
                editable_mesh(obj)
                group = mod.node_group
                obj.modifiers.remove(mod)
                remove_unused_attribute(obj, group[TAG])
                release_group(group)
                obj.data.update()
                completed += 1
            except Exception as error:
                failures.append((obj.name, str(error)))
        noun = "mesh" if completed == 1 else "meshes"
        return report_result(self, completed, f"Removed projection from {completed} {noun}", failures)
