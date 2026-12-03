# SPDX-License-Identifier: GPL-3.0-or-later
import os

import bpy
from bpy.props import BoolProperty, CollectionProperty, EnumProperty, IntProperty, PointerProperty, StringProperty
from bpy_extras.io_utils import ImportHelper

from .capture import (
    PLATEPROJECTOR_OT_capture,
    PLATEPROJECTOR_OT_prepare_fracture,
    PLATEPROJECTOR_OT_remove,
    can_remove_prepared,
    prepared_projection,
    projection_modifier,
)
from .bake import PLATEPROJECTOR_OT_export_uv_texture
from .targets import projection_targets


class PLATEPROJECTOR_TargetCollection(bpy.types.PropertyGroup):
    def is_scene_collection(self, collection):
        root = self.id_data.collection
        return collection == root or collection in root.children_recursive

    collection: PointerProperty(
        name="Target Collection", type=bpy.types.Collection, poll=is_scene_collection,
        description="Collection in this scene containing meshes to project onto")


class PLATEPROJECTOR_Settings(bpy.types.PropertyGroup):
    target_mode: EnumProperty(
        name="Targets",
        items=[
            ('ACTIVE', "Active Mesh", "Use the active mesh"),
            ('SELECTED', "Selected Meshes", "Use the selected mesh objects"),
            ('COLLECTIONS', "Collections", "Use visible meshes in the chosen collections"),
        ], default='ACTIVE')
    target_collections: CollectionProperty(type=PLATEPROJECTOR_TargetCollection)
    include_children: BoolProperty(
        name="Include Child Collections", default=True,
        description="Include meshes in nested collections")
    camera: PointerProperty(
        name="Projector", type=bpy.types.Object,
        poll=lambda self, obj: obj.type == 'CAMERA',
        description="Camera to capture; leave empty to use the active scene camera")
    image: PointerProperty(name="Plate", type=bpy.types.Image)
    keep_material: PointerProperty(
        name="Keep Interior Material", type=bpy.types.Material,
        description="Choose the material assigned to cut faces after applying the fracture. "
                    "These faces keep their original shading. Leave empty to project on all faces")
    playback: EnumProperty(
        name="Footage",
        items=[
            ('PLAY', "Play", "Follow the timeline with the captured projection"),
            ('HOLD', "Hold Frame", "Use the source frame corresponding to the capture frame"),
        ], default='PLAY')
    start_frame: IntProperty(
        name="Start on Timeline", default=1, min=-1048574, max=1048574,
        description="Scene frame that displays the first source frame")
    first_source_frame: IntProperty(
        name="First Source Frame", default=1, min=1, max=1048574,
        description="1-based frame within the movie or sequence")
    sequence_length: IntProperty(
        name="Sequence Length", default=1, min=1, max=1048574,
        description="Total source frames in the loaded image sequence")


class PLATEPROJECTOR_OT_open(bpy.types.Operator, ImportHelper):
    bl_idname = "image.open_projection_plate"
    bl_label = "Open Plate"
    bl_description = "Open a local still image or movie as the projection source"
    bl_options = {'UNDO'}

    filter_glob: StringProperty(
        default="*.png;*.exr;*.jpg;*.jpeg;*.tif;*.tiff;*.bmp;*.tga;*.hdr;*.webp;"
                "*.cin;*.dpx;*.jp2;*.j2c;*.mov;*.mp4;*.m4v;*.mkv;*.avi;*.webm;"
                "*.mpg;*.mpeg;*.mxf;*.mts;*.m2ts", options={'HIDDEN'})

    def execute(self, context):
        filepath = bpy.path.abspath(self.filepath)
        image_count = len(bpy.data.images)
        plate = None
        try:
            plate = bpy.data.images.load(filepath, check_existing=True)
            if not all(plate.size):
                # Blender can report 0 × 0 for a valid sequence without an
                # ImageUser. Decode the selected file directly in that case.
                if plate.source != 'SEQUENCE':
                    raise ValueError("Blender could not decode this plate")
                probe = bpy.data.images.load(filepath, check_existing=False)
                try:
                    if not all(probe.size):
                        raise ValueError("Blender could not decode this sequence frame")
                finally:
                    bpy.data.images.remove(probe)
        except (RuntimeError, ValueError) as error:
            if plate is not None and len(bpy.data.images) > image_count and not plate.users:
                bpy.data.images.remove(plate)
            self.report({'ERROR'}, str(error))
            return {'CANCELLED'}
        settings = context.scene.plate_projector
        if plate.source == 'SEQUENCE' and plate != settings.image:
            settings.sequence_length = max(1, plate.frame_duration)
        settings.image = plate
        self.report({'INFO'}, "Loaded " + os.path.basename(self.filepath))
        return {'FINISHED'}


class PLATEPROJECTOR_OT_add_target_collection(bpy.types.Operator):
    bl_idname = "scene.add_plate_target_collection"
    bl_label = "Add Collection"
    bl_description = "Add a collection picker to the projection targets"
    bl_options = {'UNDO'}

    def execute(self, context):
        context.scene.plate_projector.target_collections.add()
        return {'FINISHED'}


class PLATEPROJECTOR_OT_remove_target_collection(bpy.types.Operator):
    bl_idname = "scene.remove_plate_target_collection"
    bl_label = "Remove Collection from Targets"
    bl_description = "Remove this collection from the projection target list"
    bl_options = {'UNDO'}

    index: IntProperty(default=-1, options={'SKIP_SAVE', 'HIDDEN'})

    def execute(self, context):
        entries = context.scene.plate_projector.target_collections
        if not 0 <= self.index < len(entries):
            return {'CANCELLED'}
        entries.remove(self.index)
        return {'FINISHED'}


class PLATEPROJECTOR_PT_panel(bpy.types.Panel):
    bl_label = "Mesh Plate Projector"
    bl_idname = "PLATEPROJECTOR_PT_panel"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Projection"

    def draw(self, context):
        layout = self.layout
        s = context.scene
        settings = s.plate_projector
        obj = context.active_object
        layout.prop(settings, "camera")
        if settings.camera is None:
            name = s.camera.name if s.camera else "Choose a camera"
            layout.label(text="Scene camera · " + name, icon='CAMERA_DATA')
        row = layout.row(align=True)
        row.template_ID(settings, "image")
        row.operator("image.open_projection_plate", text="", icon='FILE_FOLDER')
        image = settings.image
        if image and image.source in {'MOVIE', 'SEQUENCE'}:
            layout.prop(settings, "playback", expand=True)
            layout.prop(settings, "start_frame")
            layout.prop(settings, "first_source_frame")
            if image.source == 'SEQUENCE':
                layout.prop(settings, "sequence_length")
        if image and all(image.size):
            render = s.render
            aspect = render.resolution_x * render.pixel_aspect_x / (
                render.resolution_y * render.pixel_aspect_y)
            if abs((image.size[0] / image.size[1]) / aspect - 1) > 0.005:
                layout.label(text="Plate will fit the full render frame", icon='INFO')
        layout.separator()
        layout.prop(settings, "keep_material")
        layout.prop(settings, "target_mode")
        if settings.target_mode == 'COLLECTIONS':
            for index, entry in enumerate(settings.target_collections):
                row = layout.row(align=True)
                row.prop(entry, "collection", text="")
                row.operator("scene.remove_plate_target_collection", text="", icon='REMOVE').index = index
            layout.operator("scene.add_plate_target_collection", icon='ADD')
            layout.prop(settings, "include_children")

        targets = projection_targets(context)
        batch = settings.target_mode != 'ACTIVE'
        active_mod = projection_modifier(obj)
        native = prepared_projection(obj)
        captured = sum(projection_modifier(target) is not None for target in targets) if batch else bool(active_mod)
        removable = sum(bool(projection_modifier(t) or can_remove_prepared(t)) for t in targets) if batch else bool(
            active_mod or can_remove_prepared(obj))
        if context.mode != 'OBJECT':
            layout.label(text="Switch to Object Mode to capture", icon='INFO')
        elif batch:
            count = len(targets)
            layout.label(text=f"{count} visible {'mesh' if count == 1 else 'meshes'} · Frame {s.frame_current}",
                         icon='MESH_DATA')
        elif targets:
            layout.label(text=f"{obj.name}  ·  Frame {s.frame_current}", icon='MESH_DATA')
        else:
            layout.label(text="Select a mesh", icon='INFO')

        col = layout.column(align=True)
        col.enabled = bool(context.mode == 'OBJECT' and targets and image and (settings.camera or s.camera))
        action = "Recapture" if captured and captured == len(targets) else "Capture"
        noun = "Meshes" if batch else "Mesh"
        col.operator("object.capture_plate_projection", text=f"{action} on {noun}", icon='CAMERA_DATA').as_copy = False
        copy_label = "Capture Evaluated Copies" if batch else "Capture Evaluated Copy"
        col.operator("object.capture_plate_projection", text=copy_label, icon='DUPLICATE').as_copy = True
        fracture = layout.row()
        fracture.enabled = bool(col.enabled or captured or (native if not batch else any(
            prepared_projection(target) for target in targets)))
        fracture.operator("object.prepare_plate_fracture", text="Project for Fracture", icon='MOD_BOOLEAN')

        if batch and removable:
            noun = "Projection" if removable == 1 else "Projections"
            layout.operator("object.remove_plate_projection", text=f"Remove {removable} {noun}", icon='X')
        if active_mod and not batch:
            tree = active_mod.node_group
            layout.label(text=f"Captured at {tree.get('capture_frame')} · {tree.get('source_camera')}")
        elif native and not batch:
            layout.label(text="Projection stored on mesh faces", icon='MESH_DATA')
        if active_mod or native:
            export = "Export Active Mesh UV Texture…" if batch else "Export UV Texture…"
            layout.operator("object.export_plate_uv_texture", text=export, icon='EXPORT')
        if removable and not batch:
            layout.operator("object.remove_plate_projection", icon='X')


classes = (
    PLATEPROJECTOR_TargetCollection,
    PLATEPROJECTOR_Settings,
    PLATEPROJECTOR_OT_add_target_collection,
    PLATEPROJECTOR_OT_remove_target_collection,
    PLATEPROJECTOR_OT_open,
    PLATEPROJECTOR_OT_capture,
    PLATEPROJECTOR_OT_prepare_fracture,
    PLATEPROJECTOR_OT_remove,
    PLATEPROJECTOR_OT_export_uv_texture,
    PLATEPROJECTOR_PT_panel,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.plate_projector = PointerProperty(type=PLATEPROJECTOR_Settings)


def unregister():
    del bpy.types.Scene.plate_projector
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
