# SPDX-License-Identifier: GPL-3.0-or-later
"""Resolve the mesh objects for one capture or removal."""

OUTPUT_COLLECTION_TAG = "mesh_plate_projector_output"


def projection_targets(context):
    settings = context.scene.plate_projector
    if context.mode != 'OBJECT':
        return []
    if settings.target_mode == 'SELECTED':
        return [obj for obj in context.selected_objects if obj.type == 'MESH']

    view_layer = context.view_layer
    space = context.space_data
    viewport = space if space and space.type == 'VIEW_3D' else None
    if settings.target_mode == 'ACTIVE':
        obj = context.active_object
        if obj and obj.type == 'MESH' and obj.visible_get(view_layer=view_layer, viewport=viewport):
            return [obj]
        return []
    chosen = {row.collection for row in settings.target_collections if row.collection}
    if not chosen:
        return []
    found = {}
    # Walk LayerCollections so an excluded/hidden membership cannot capture an
    # object merely because it is also visible through a different collection.
    root = view_layer.layer_collection
    stack = [(root, False)]
    while stack:
        layer, inherited = stack.pop()
        collection = layer.collection
        if layer.exclude or layer.hide_viewport or collection.hide_viewport:
            continue
        # Blender 4.2 can report visible_get() as false on a new view layer's
        # synthetic scene root while its children and direct objects are visible.
        if layer != root and not layer.visible_get():
            continue
        targeted = collection in chosen or (inherited and not collection.get(OUTPUT_COLLECTION_TAG))
        if targeted:
            for obj in collection.objects:
                if obj.type == 'MESH' and obj not in found and obj.visible_get(view_layer=view_layer, viewport=viewport):
                    found[obj] = None
        inherit = targeted and settings.include_children
        stack.extend((child, inherit) for child in reversed(list(layer.children)))
    return list(found)
