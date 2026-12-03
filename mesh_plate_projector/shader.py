# SPDX-License-Identifier: GPL-3.0-or-later
from pathlib import Path
import re

import bpy


# Blender substitutes the last ASCII digit run, retaining the padding and
# suffix of names such as take12.1001.left.exr.
FRAME_DIGITS = re.compile(r'[0-9]+(?!.*[0-9])')


def sequence_path(path, frame_number):
    stem = path.stem
    match = FRAME_DIGITS.search(stem)
    if match:
        digits = str(frame_number).zfill(len(match.group()))
        stem = stem[:match.start()] + digits + stem[match.end():]
    else:
        stem += str(frame_number)
    return path.with_name(stem + path.suffix)


def _source_at_capture(settings, frame, length):
    if settings.first_source_frame > length:
        raise ValueError("The first source frame exceeds the length of the plate")
    return min(length, settings.first_source_frame + max(0, frame - settings.start_frame))


def validate_sequence_frame(settings, frame):
    """Decode the one frame the shader will show at capture, before changing targets."""
    image = settings.image
    source = _source_at_capture(settings, frame, settings.sequence_length)
    path = Path(bpy.path.abspath(image.filepath, library=image.library))
    number = FRAME_DIGITS.search(path.stem)
    first = int(number.group()) if number else 1
    validate_plate_file(image, sequence_path(path, first + source - 1))


def validate_plate_file(image, frame_path):
    frame_path = frame_path.resolve()
    if image.source != 'SEQUENCE' and image.packed_file:
        return
    if any(Path(bpy.path.abspath(p.filepath, library=image.library)).resolve() == frame_path
           for p in image.packed_files):
        return
    label = "plate sequence frame" if image.source == 'SEQUENCE' else "plate source file"
    if not frame_path.is_file():
        raise ValueError(f"Missing {label}: {frame_path}")
    # Cached image dimensions can outlive the external file.
    sample = bpy.data.images.load(str(frame_path), check_existing=False)
    try:
        if not all(sample.size):
            raise ValueError(f"Blender could not decode {label}: {frame_path}")
    finally:
        bpy.data.images.remove(sample)


def set_plate_timing(texture, settings, frame):
    image = texture.image
    if image.source not in {'SEQUENCE', 'MOVIE'}:
        return
    length = settings.sequence_length if image.source == 'SEQUENCE' else image.frame_duration
    source = _source_at_capture(settings, frame, length)

    user = texture.image_user
    user.use_auto_refresh = True
    # Blender requests sequence files by their numeric suffix; our UI numbers
    # frames relative to the file the artist loaded, just like a movie.
    file_offset = 0
    if image.source == 'SEQUENCE':
        number = FRAME_DIGITS.search(Path(bpy.path.abspath(image.filepath, library=image.library)).stem)
        if number:
            file_offset = int(number.group()) - 1
    last_timeline_frame = user.bl_rna.properties['frame_start'].hard_max
    if (settings.playback == 'HOLD' or length == settings.first_source_frame
            or settings.start_frame == last_timeline_frame):
        # Blender falls back to the movie's first frame before a non-cyclic strip.
        user.use_cyclic = True
        user.frame_duration = 1
        user.frame_offset = file_offset + source - 1
        user.frame_start = frame
    else:
        # Non-cyclic ImageUser clamps the timeline to 0..frame_duration before
        # adding frame_offset. Put its zero on the first requested source frame.
        user.use_cyclic = False
        user.frame_duration = length - settings.first_source_frame
        user.frame_offset = file_offset + settings.first_source_frame
        user.frame_start = settings.start_frame + 1


def build_material(material, attr_name, camera_type, settings, frame):
    material.use_nodes = True
    tree = material.node_tree
    tree.nodes.clear()
    link = tree.links.new

    def node(kind, label, x, y):
        n = tree.nodes.new(kind)
        n.label = label
        n.location = (x, y)
        return n

    attribute = node('ShaderNodeAttribute', "Captured on mesh", 0, 220)
    attribute.attribute_name = attr_name
    parts = node('ShaderNodeSeparateXYZ', "Projector depth", 210, -40)
    link(attribute.outputs['Vector'], parts.inputs[0])
    coordinates = attribute.outputs['Vector']
    if camera_type == 'PERSP':
        # Interpolate the numerator and signed depth before the perspective divide.
        divide = node('ShaderNodeVectorMath', "Perspective divide", 420, 220)
        divide.operation = 'DIVIDE'
        link(coordinates, divide.inputs[0])
        link(parts.outputs['Z'], divide.inputs[1])
        coordinates = divide.outputs['Vector']

    tex = node('ShaderNodeTexImage', "Plate", 650, 220)
    tex.name = "Plate Image"
    tex.image = settings.image
    tex.extension = 'CLIP'
    set_plate_timing(tex, settings, frame)
    link(coordinates, tex.inputs['Vector'])

    front = node('ShaderNodeMath', "In front of projector", 430, -130)
    front.operation = 'GREATER_THAN'
    front.inputs[1].default_value = 0.0
    link(parts.outputs['Z'], front.inputs[0])
    alpha = node('ShaderNodeMath', "Plate coverage", 940, -80)
    alpha.name = "Plate Coverage"
    alpha.operation = 'MULTIPLY'
    link(front.outputs[0], alpha.inputs[0])
    link(tex.outputs['Alpha'], alpha.inputs[1])

    emission = node('ShaderNodeEmission', "Plate color", 940, 220)
    link(tex.outputs['Color'], emission.inputs['Color'])
    transparent = node('ShaderNodeBsdfTransparent', "", 945, -270)
    mix = node('ShaderNodeMixShader', "", 1160, 170)
    link(alpha.outputs[0], mix.inputs[0])
    link(transparent.outputs[0], mix.inputs[1])
    link(emission.outputs[0], mix.inputs[2])
    output = node('ShaderNodeOutputMaterial', "", 1360, 170)
    link(mix.outputs[0], output.inputs['Surface'])
    tree.nodes.active = tex


def build_material_modifier(group, material, keep_material=None, override_slots=None):
    # A modifier leaves original material slots and per-face assignments intact.
    group.interface.new_socket(name="Geometry", in_out='INPUT', socket_type='NodeSocketGeometry')
    group.interface.new_socket(name="Geometry", in_out='OUTPUT', socket_type='NodeSocketGeometry')
    source = group.nodes.new('NodeGroupInput')
    source.location = (-200, 0)
    assign = group.nodes.new('GeometryNodeSetMaterial')
    assign.inputs['Material'].default_value = material
    if keep_material:
        match = group.nodes.new('GeometryNodeMaterialSelection')
        match.label = "Interior material"
        match.inputs['Material'].default_value = keep_material
        # Material Selection reads mesh slots. Blender resolves object-linked
        # material overrides separately, so account for those slot indices.
        x = -410 - 190 * len(override_slots or {})
        match.location = (x, -160)
        keep = match.outputs['Selection']
        if override_slots:
            slot_index = group.nodes.new('GeometryNodeInputMaterialIndex')
            slot_index.location = (x - 190, -450)
            for i, is_interior in override_slots.items():
                compare = group.nodes.new('FunctionNodeCompare')
                compare.data_type = 'INT'
                compare.operation = 'EQUAL'
                compare.location = (x, -380)
                a, b = (socket for socket in compare.inputs if socket.enabled)
                group.links.new(slot_index.outputs['Material Index'], a)
                b.default_value = i
                x += 190
                switch = group.nodes.new('GeometryNodeSwitch')
                switch.input_type = 'BOOLEAN'
                switch.label = f"Object material slot {i + 1}"
                switch.location = (x, -160)
                group.links.new(compare.outputs[0], switch.inputs['Switch'])
                group.links.new(keep, switch.inputs['False'])
                switch.inputs['True'].default_value = is_interior
                keep = switch.outputs[0]
        exterior = group.nodes.new('FunctionNodeBooleanMath')
        exterior.operation = 'NOT'
        exterior.label = "Project exterior faces"
        exterior.location = (-210, -160)
        group.links.new(keep, exterior.inputs[0])
        group.links.new(exterior.outputs[0], assign.inputs['Selection'])
    result = group.nodes.new('NodeGroupOutput')
    result.location = (220, 0)
    group.links.new(source.outputs['Geometry'], assign.inputs['Geometry'])
    group.links.new(assign.outputs['Geometry'], result.inputs['Geometry'])
