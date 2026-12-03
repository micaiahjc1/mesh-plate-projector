# SPDX-License-Identifier: GPL-3.0-or-later
"""Export one projected frame into an existing UV layout."""

import os
from pathlib import Path
import errno
import sys
import tempfile

import bmesh
import bpy
import numpy as np
from bpy.props import BoolProperty, EnumProperty, IntProperty, StringProperty
from bpy_extras.io_utils import ExportHelper

from .capture import NATIVE_TAG, TAG, prepared_projection, projection_modifier
from .shader import FRAME_DIGITS, sequence_path, validate_plate_file


def _check_uv_coordinates(mesh, uv):
    coords = np.empty(len(uv.uv) * 2, dtype=np.float32)
    uv.uv.foreach_get('vector', coords)
    if not np.isfinite(coords).all() or coords.min() < -1e-5 or coords.max() > 1.00001:
        raise ValueError('Use a destination UV map packed into the 0–1 square')
    mesh.calc_loop_triangles()
    loops = np.empty(3 * len(mesh.loop_triangles), dtype=np.int32)
    mesh.loop_triangles.foreach_get('loops', loops)
    triangles = coords.reshape(-1, 2)[loops.reshape(-1, 3)]
    edges = np.subtract(triangles[:, 1:], triangles[:, :1], dtype=np.float64)
    if np.any(edges[:, 0, 0] * edges[:, 1, 1] == edges[:, 0, 1] * edges[:, 1, 0]):
        raise ValueError('The destination UV map contains zero-area triangles. Unwrap these faces')


def _check_uv_islands(context, scene, obj, uv_name):
    # Use Blender's own overlap test on the private bake copy, including hidden
    # faces and whichever UV layer is active for rendering on the source mesh.
    mesh = obj.data
    mesh.uv_layers.active = mesh.uv_layers[uv_name]
    scene.tool_settings.use_uv_select_sync = True
    scene.tool_settings.mesh_select_mode = (False, False, True)
    with context.temp_override(scene=scene, view_layer=scene.view_layers[0], active_object=obj,
                               object=obj, selected_objects=[obj], selected_editable_objects=[obj]):
        bpy.ops.object.mode_set(mode='EDIT')
        try:
            with context.temp_override(edit_object=obj, objects_in_mode=[obj],
                                       objects_in_mode_unique_data=[obj]):
                bpy.ops.mesh.reveal(select=False)
                bpy.ops.mesh.select_all(action='SELECT')
                bpy.ops.uv.select_overlap(extend=False)
        finally:
            bpy.ops.object.mode_set(mode='OBJECT')
    flags = np.empty(len(mesh.polygons), dtype=np.bool_)
    mesh.polygons.foreach_get('select', flags)
    if flags.any():
        raise ValueError('The destination UV map has overlapping faces. Unwrap or repack its islands')


def _bake_pass(context, scene, obj, target, uv_name):
    layer = scene.view_layers[0]
    with context.temp_override(scene=scene, view_layer=layer, active_object=obj,
                               object=obj, selected_objects=[obj],
                               selected_editable_objects=[obj]):
        result = bpy.ops.object.bake(type='EMIT', target='IMAGE_TEXTURES',
                                     use_selected_to_active=False, use_clear=True,
                                     uv_layer=uv_name, margin=4, margin_type='EXTEND')
    if 'FINISHED' not in result:
        raise RuntimeError('Cycles could not bake the projection')
    pixels = np.empty(len(target.pixels), dtype=np.float32)
    target.pixels.foreach_get(pixels)
    return pixels.reshape(-1, 4)


def _projection_faces(source, evaluated):
    modifier = projection_modifier(source)
    group = modifier.node_group if modifier else None
    if group:
        plate = group.get('plate_material')
        attribute = evaluated.data.attributes.get(group[TAG])
        if not attribute or attribute.domain != 'POINT' or attribute.data_type != 'FLOAT_VECTOR':
            raise ValueError('The evaluated mesh is missing its captured coordinates. Recapture before exporting')
    else:
        native = prepared_projection(evaluated)
        plate = native.original if native else None
    interior = group.get('keep_material') if group else None
    slots = [slot.material.original if slot.material else None for slot in evaluated.material_slots]
    plate_slots = {i for i, mat in enumerate(slots) if mat and mat == plate}
    interior_slots = {i for i, mat in enumerate(slots) if mat and mat == interior}
    face_slots = np.empty(len(evaluated.data.polygons), dtype=np.int32)
    evaluated.data.polygons.foreach_get('material_index', face_slots)
    assigned = set(np.unique(face_slots))
    if not assigned.intersection(plate_slots):
        raise ValueError('No visible faces use the captured projection material')
    if group and assigned - plate_slots - interior_slots:
        raise ValueError('Some faces use an unexpected material. Recapture before exporting')
    if not group and any(i < len(slots) and slots[i] and slots[i].get(NATIVE_TAG) for i in assigned - plate_slots):
        raise ValueError('Multiple prepared plates share this mesh. Separate their faces before exporting')
    # The evaluated image user tracks the displayed sequence/movie frame.
    # The original ID is only used above to compare material identities.
    projected_index = next(iter(assigned.intersection(plate_slots)))
    return evaluated.material_slots[projected_index].material, assigned - plate_slots


def _remove_interior_faces(mesh, interior_slots):
    # RBDLab cut faces may share or collapse UVs. Only the exterior is exported.
    edit = bmesh.new()
    try:
        edit.from_mesh(mesh)
        faces = [face for face in edit.faces if face.material_index in interior_slots]
        bmesh.ops.delete(edit, geom=faces, context='FACES')
        edit.to_mesh(mesh)
    finally:
        edit.free()


def _publish_new_file(source, destination):
    # Windows rename never replaces an existing destination. POSIX rename can.
    if os.name == 'nt':
        os.rename(source, destination)
        return
    try:
        os.link(source, destination)
    except OSError as error:
        if error.errno not in {errno.EPERM, errno.EOPNOTSUPP, errno.ENOSYS, errno.EMLINK}:
            raise
        # FAT and some network volumes cannot hard-link. Both supported POSIX
        # platforms also have an atomic no-replace variant of rename.
        import ctypes
        libc = ctypes.CDLL(None, use_errno=True)
        src, dst = os.fsencode(source), os.fsencode(destination)
        if sys.platform == 'darwin' and hasattr(libc, 'renamex_np'):
            result = libc.renamex_np(src, dst, 4)  # RENAME_EXCL
        elif sys.platform.startswith('linux') and hasattr(libc, 'renameat2'):
            result = libc.renameat2(-100, src, -100, dst, 1)  # AT_FDCWD, RENAME_NOREPLACE
        else:
            raise
        if result != 0:
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code), str(destination))
    else:
        os.unlink(source)


def _export(context, destination, width, height, image_format, replace_existing):
    source = context.active_object
    graph = context.evaluated_depsgraph_get()
    evaluated = source.evaluated_get(graph)
    uv = next((u for u in evaluated.data.uv_layers if u.active_render), None)
    if uv is None:
        raise ValueError('Unwrap the mesh and mark the destination UV map active for rendering')
    uv_name = uv.name
    if not evaluated.data.polygons:
        raise ValueError('The evaluated mesh has no faces to bake')
    source_mat, interior_slots = _projection_faces(source, evaluated)
    plate_node = source_mat.node_tree.nodes.get('Plate Image') if source_mat and source_mat.use_nodes else None
    if not plate_node or not plate_node.image:
        raise ValueError('The visible material must be the captured projection')
    plate = plate_node.image
    if plate.filepath:
        plate_file = Path(bpy.path.abspath(plate.filepath, library=plate.library))
        current_file = Path(bpy.path.abspath(plate.filepath_from_user(image_user=plate_node.image_user),
                                             library=plate.library)).resolve()
        output_file = destination.resolve()
        if output_file in (plate_file.resolve(), current_file):
            raise ValueError('Choose a different filename from the source plate')
        if plate.source == 'SEQUENCE':
            # Build the frame name from the artist's path. Each sequence
            # member may link to a master file with a different name.
            for name in {destination.stem, output_file.stem}:
                number = FRAME_DIGITS.search(name)
                if number and sequence_path(plate_file, int(number.group())).resolve() == output_file:
                    raise ValueError('Choose a different filename from the source plate sequence')
        if plate.source in {'FILE', 'MOVIE', 'SEQUENCE'}:
            validate_plate_file(plate, current_file)
    # The copied shader retains its original image-user frame start, duration and offset.
    temp_scene = mesh = obj = material = image = None
    temporary_path = None
    try:
        temp_scene = bpy.data.scenes.new('Plate projection bake')
        temp_scene.render.engine = 'CYCLES'
        temp_scene.cycles.samples = 1
        temp_scene.cycles.device = context.scene.cycles.device
        mesh = bpy.data.meshes.new_from_object(evaluated, preserve_all_data_layers=True,
                                                depsgraph=graph)
        if interior_slots:
            _remove_interior_faces(mesh, interior_slots)
        _check_uv_coordinates(mesh, mesh.uv_layers[uv_name])
        mesh.materials.clear()
        material = source_mat.copy()
        mesh.materials.append(material)
        obj = bpy.data.objects.new('Plate projection bake mesh', mesh)
        temp_scene.collection.objects.link(obj)
        obj.matrix_world = evaluated.matrix_world.copy()
        layer = temp_scene.view_layers[0]
        obj.select_set(True, view_layer=layer)
        layer.objects.active = obj
        _check_uv_islands(context, temp_scene, obj, uv_name)
        temp_scene.frame_set(context.scene.frame_current, subframe=context.scene.frame_subframe)

        nodes = material.node_tree.nodes
        link = material.node_tree.links.new
        output = material.node_tree.get_output_node('CYCLES')
        if not output or not output.inputs['Surface'].is_linked:
            raise ValueError('The projected material has no connected surface')
        mix = output.inputs['Surface'].links[0].from_node
        if mix.type != 'MIX_SHADER' or not all(s.is_linked for s in mix.inputs):
            raise ValueError('Restore the generated projection shader before baking')
        emission = mix.inputs[2].links[0].from_node
        if emission.type != 'EMISSION' or mix.inputs[1].links[0].from_node.type != 'BSDF_TRANSPARENT':
            raise ValueError('Restore the generated transparent and emission shaders before baking')
        alpha = mix.inputs[0].links[0].from_socket

        # Bake the complete surface so Cycles evaluates the texture's color and
        # alpha together. The transparent/emission mix provides associated RGB.
        image = bpy.data.images.new('Plate projection bake target', width=width,
                                    height=height, alpha=True, float_buffer=True)
        target = nodes.new('ShaderNodeTexImage')
        target.image = image
        for node in nodes:
            node.select = False
        target.select = True
        nodes.active = target
        colors = _bake_pass(context, temp_scene, obj, image, uv_name)
        opacity_emission = nodes.new('ShaderNodeEmission')
        link(alpha, opacity_emission.inputs['Color'])
        link(opacity_emission.outputs[0], output.inputs['Surface'])
        nodes.active = target
        opacity = _bake_pass(context, temp_scene, obj, image, uv_name)
        colors[:, 3] = np.clip(opacity[:, 0], 0.0, 1.0)
        del opacity
        image.alpha_mode = 'PREMUL'
        image.pixels.foreach_set(colors.ravel())
        image.update()
        temp_scene.view_settings.view_transform = 'Standard'
        temp_scene.view_settings.look = 'None'
        settings = temp_scene.render.image_settings
        settings.file_format = image_format
        settings.color_mode = 'RGBA'
        settings.color_depth = '16'
        descriptor, temporary_path = tempfile.mkstemp(dir=destination.parent,
                                                      suffix=destination.suffix)
        os.close(descriptor)
        image.save_render(temporary_path, scene=temp_scene)
        if replace_existing:
            os.replace(temporary_path, destination)
        else:
            try:
                _publish_new_file(temporary_path, destination)
            except FileExistsError:
                raise ValueError('Another file appeared at the output path during baking. Choose a new path or confirm replacement') from None
        temporary_path = None
    finally:
        if temporary_path is not None:
            Path(temporary_path).unlink(missing_ok=True)
        if obj:
            bpy.data.objects.remove(obj, do_unlink=True)
        if temp_scene:
            bpy.data.scenes.remove(temp_scene)
        if mesh:
            bpy.data.meshes.remove(mesh)
        if material:
            bpy.data.materials.remove(material)
        if image:
            bpy.data.images.remove(image)


class PLATEPROJECTOR_OT_export_uv_texture(bpy.types.Operator, ExportHelper):
    bl_idname = 'object.export_plate_uv_texture'
    bl_label = 'Export UV Texture'
    bl_description = 'Bake the current projected frame to the active render UV map. Use a non-overlapping UV layout in the 0–1 square'

    filter_glob: StringProperty(default='*.png;*.exr', options={'HIDDEN'})
    image_format: EnumProperty(name='Format', items=[
        ('PNG', 'PNG', '16-bit sRGB RGBA'),
        ('OPEN_EXR', 'OpenEXR', 'Half-float scene-linear RGBA'),
    ], default='PNG')
    width: IntProperty(name='Width', min=1, max=8192, default=2048)
    height: IntProperty(name='Height', min=1, max=8192, default=2048)
    from_file_browser: BoolProperty(default=False, options={'HIDDEN', 'SKIP_SAVE'})

    @property
    def filename_ext(self):
        return '.exr' if self.image_format == 'OPEN_EXR' else '.png'

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return (context.mode == 'OBJECT' and obj is not None and obj.type == 'MESH'
                and (projection_modifier(obj) is not None or prepared_projection(obj) is not None))

    def invoke(self, context, event):
        self.from_file_browser = True
        if not self.filepath:
            filename = bpy.path.clean_name(context.active_object.name) + '-plate' + self.filename_ext
            self.filepath = bpy.path.abspath('//' + filename)
        return ExportHelper.invoke(self, context, event)

    def draw(self, context):
        layout = self.layout
        layout.prop(self, 'image_format')
        row = layout.row(align=True)
        row.prop(self, 'width')
        row.prop(self, 'height')
        layout.label(text='Uses the active render UV map in the 0–1 square.')

    def execute(self, context):
        if not self.filepath:
            self.report({'ERROR'}, 'Choose an output file')
            return {'CANCELLED'}
        destination = Path(bpy.path.abspath(self.filepath)).expanduser().absolute()
        if destination.suffix.lower() != self.filename_ext:
            self.report({'ERROR'}, 'Choose a filename ending in ' + self.filename_ext)
            return {'CANCELLED'}
        replace_existing = destination.exists()
        if replace_existing and not self.from_file_browser:
            self.report({'ERROR'}, 'Choose a new path or confirm replacement in the file browser')
            return {'CANCELLED'}
        try:
            if not destination.parent.is_dir():
                raise ValueError('Choose an existing output directory')
            _export(context, destination, self.width, self.height, self.image_format, replace_existing)
        except (OSError, RuntimeError, ValueError) as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        self.report({'INFO'}, 'UV texture saved to ' + str(destination))
        return {'FINISHED'}
