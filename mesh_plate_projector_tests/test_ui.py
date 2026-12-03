"""Run in a fresh graphical Blender instance. Observe Blender drawing the registered panel."""
import os
from pathlib import Path
import time
import traceback
import sys

import addon_utils
import bpy


module = addon_utils.enable(os.environ["MPP_MODULE"])
assert module
work = Path(os.environ["MPP_FIXTURES"])
panel = module.PLATEPROJECTOR_PT_panel
observed = set()
batch_draws = set()
stage = "empty"
trace = []
tab_attempt = 0
last_stage = None
stage_started = None
panel_draws = 0
last_window_check = 0


def restore_minimized_test_windows():
    # Blender skips all panel draws while minimized. Include only native
    # Blender windows owned by this test's UI thread and leave focus alone.
    import ctypes
    from ctypes import wintypes
    windows = ctypes.windll.user32
    def restore(handle, unused):
        hwnd = wintypes.HWND(handle)
        if windows.IsIconic(hwnd):
            class_name = ctypes.create_unicode_buffer(64)
            windows.GetClassNameW(hwnd, class_name, len(class_name))
            if class_name.value == 'GHOST_WindowClass':
                windows.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE
                print("Restored minimized Blender test window", flush=True)
        return True
    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)(restore)
    windows.EnumThreadWindows(ctypes.windll.kernel32.GetCurrentThreadId(), callback, 0)


def observe_after_draw(self, context):
    global panel_draws
    if self.layout and context.area.type == 'VIEW_3D':
        panel_draws += 1
        settings = context.scene.plate_projector
        state = (settings.image.source if settings.image else "EMPTY",
                 bool(module.projection_modifier(context.active_object)))
        observed.add(state)
        if settings.target_mode != 'ACTIVE':
            targets = module.projection_targets(context)
            batch_draws.add((settings.target_mode, len(targets),
                             sum(bool(module.projection_modifier(obj)) for obj in targets)))


panel.append(observe_after_draw)


def tick():
    global stage, tab_attempt, last_stage, stage_started, last_window_check
    try:
        if stage != last_stage:
            print(f"UI stage {stage}, panel draws {panel_draws}", flush=True)
            last_stage = stage
            stage_started = time.monotonic()
        now = time.monotonic()
        if sys.platform == 'win32' and now - last_window_check > 1:
            restore_minimized_test_windows()
            last_window_check = now
        if now - stage_started > 35:
            scene = bpy.context.scene
            plate = scene.plate_projector.image
            windows = [(w.screen.name, [(r.active_panel_category, r.width, r.height)
                       for a in w.screen.areas if a.type == 'VIEW_3D'
                       for r in a.regions if r.type == 'UI']) for w in bpy.context.window_manager.windows]
            raise RuntimeError(f"Sidebar timed out at {stage}: scene {scene.name}, image "
                               f"{(plate.name, plate.source) if plate else None}, windows {windows}, "
                               f"{panel_draws} panel draws, observed {observed}, batch {batch_draws}")
        windows = bpy.context.window_manager.windows
        if stage in {"open_dialog", "export_dialog"}:
            for dialog in windows:
                file_area = next((a for a in dialog.screen.areas if a.type == 'FILE_BROWSER'), None)
                if not file_area or file_area.spaces.active.params is None or not file_area.spaces.active.active_operator:
                    continue
                file_region = next(r for r in file_area.regions if r.type == 'WINDOW')
                with bpy.context.temp_override(window=dialog, area=file_area, region=file_region):
                    browser = file_area.spaces.active
                    if stage == "open_dialog":
                        assert browser.active_operator.bl_idname == "IMAGE_OT_open_projection_plate"
                        assert bpy.ops.file.cancel() == {'FINISHED'}
                        trace.append("open file picker and cancel")
                        stage = "after_open"
                    else:
                        assert browser.active_operator.bl_idname == "OBJECT_OT_export_plate_uv_texture"
                        assert browser.params.filename == "ui-bake.png", browser.params.filename
                        assert bpy.ops.file.execute() == {'FINISHED'}
                        trace.append("export file picker and confirm")
                        stage = "after_export"
                break
            return 0.2
        window = windows[0]
        area = next(a for a in window.screen.areas if a.type == 'VIEW_3D')
        area.spaces.active.show_region_ui = True
        sidebar = next(r for r in area.regions if r.type == 'UI')
        area.tag_redraw()
        if sidebar.width < 2:
            return 0.15
        with bpy.context.temp_override(window=window, area=area, region=sidebar):
            if sidebar.active_panel_category != "Projection":
                # Blender 4.2 exposes the active tab read-only. Click along the
                # tab strip using Blender's test event queue for this window.
                x = sidebar.x + sidebar.width - 8
                y = sidebar.y + sidebar.height - 10 - 10 * tab_attempt
                if y <= sidebar.y:
                    raise RuntimeError(f"Projection tab not found, last tab {sidebar.active_panel_category}")
                for value in ('PRESS', 'RELEASE'):
                    window.event_simulate(type='LEFTMOUSE', value=value, x=x, y=y)
                tab_attempt += 1
                return 0.12
            if stage == "empty" and ("EMPTY", False) in observed:
                trace.append("empty source, scene camera fallback")
                assert bpy.ops.image.open_projection_plate('INVOKE_DEFAULT') == {'RUNNING_MODAL'}
                stage = "open_dialog"
            elif stage == "after_open":
                settings = bpy.context.scene.plate_projector
                settings.image = bpy.data.images.new("UI Plate", 8, 8)
                bpy.ops.ed.undo_push(message="Select test plate")
                stage = "ready"
            elif stage == "ready" and ("GENERATED", False) in observed:
                trace.append("mesh and plate selected")
                assert bpy.ops.object.capture_plate_projection('EXEC_DEFAULT', True) == {'FINISHED'}
                stage = "captured"
            elif stage == "captured" and ("GENERATED", True) in observed:
                trace.append("captured mesh with UV export and removal controls")
                assert bpy.ops.ed.undo() == {'FINISHED'}
                stage = "after_undo"
            elif stage == "after_undo":
                assert not module.projection_modifier(bpy.context.active_object)
                assert bpy.ops.ed.redo() == {'FINISHED'}
                stage = "after_redo"
            elif stage == "after_redo":
                assert module.projection_modifier(bpy.context.active_object)
                trace.append("capture undo and redo")
                assert bpy.ops.object.prepare_plate_fracture('EXEC_DEFAULT', True) == {'FINISHED'}
                stage = "prepared"
            elif stage == "prepared":
                assert not module.projection_modifier(bpy.context.active_object)
                assert module.prepared_projection(bpy.context.active_object)
                assert bpy.ops.ed.undo() == {'FINISHED'}
                stage = "prepare_undone"
            elif stage == "prepare_undone":
                assert module.projection_modifier(bpy.context.active_object)
                assert bpy.ops.ed.redo() == {'FINISHED'}
                stage = "prepare_redone"
            elif stage == "prepare_redone":
                assert not module.projection_modifier(bpy.context.active_object)
                assert module.prepared_projection(bpy.context.active_object)
                assert bpy.ops.ed.undo() == {'FINISHED'}
                stage = "export_ready"
            elif stage == "export_ready":
                assert module.projection_modifier(bpy.context.active_object)
                trace.append("prepare the intact mesh for fracture, undo and redo")
                assert bpy.ops.object.export_plate_uv_texture('INVOKE_DEFAULT',
                    filepath=str(work / "ui-bake.png"), width=32, height=32) == {'RUNNING_MODAL'}
                stage = "export_dialog"
            elif stage == "after_export":
                assert (work / "ui-bake.png").is_file()
                assert bpy.context.scene.name == "Scene" and bpy.context.active_object.name == "Cube"
                assert bpy.ops.object.remove_plate_projection() == {'FINISHED'}
                plate = bpy.context.scene.plate_projector.image
                plate.file_format = 'PNG'
                plate.filepath_raw = str(work / "ui.0001.png")
                plate.save()
                sequence = bpy.data.images.load(plate.filepath_raw, check_existing=False)
                sequence.source = 'SEQUENCE'
                bpy.context.scene.plate_projector.image = sequence
                stage = "sequence"
            elif stage == "sequence" and ("SEQUENCE", False) in observed:
                trace.append("loaded image sequence with timing controls")
                scene = bpy.context.scene
                settings = scene.plate_projector
                settings.image = bpy.data.images.new("Batch Test Plate", 8, 8)
                cube = bpy.context.active_object
                second = cube.copy()
                second.name = "Second panel mesh"
                second.location.x += 1.5
                cut = bpy.data.materials.new("UI cut material")
                settings.keep_material = cut
                cube.data.materials.append(cut)
                cube.data.polygons[0].material_index = len(cube.data.materials) - 1
                for name, obj in [("UI Set A", cube), ("UI Set B", second)]:
                    collection = bpy.data.collections.new(name)
                    scene.collection.children.link(collection)
                    collection.objects.link(obj)
                bpy.context.view_layer.update()
                second.select_set(True)
                settings.target_mode = 'SELECTED'
                stage = "batch_ready"
            elif stage == "batch_ready" and ('SELECTED', 2, 0) in batch_draws:
                bpy.ops.ed.undo_push(message="Select two target meshes")
                assert bpy.ops.object.capture_plate_projection('EXEC_DEFAULT', True) == {'FINISHED'}
                stage = "batch_captured"
            elif stage == "batch_captured" and ('SELECTED', 2, 2) in batch_draws:
                assert bpy.ops.ed.undo() == {'FINISHED'}
                stage = "batch_undone"
            elif stage == "batch_undone":
                assert all(not module.projection_modifier(o) for o in module.projection_targets(bpy.context))
                assert bpy.ops.ed.redo() == {'FINISHED'}
                stage = "batch_redone"
            elif stage == "batch_redone":
                targets = module.projection_targets(bpy.context)
                assert len(targets) == 2 and all(module.projection_modifier(o) for o in targets)
                cut = bpy.context.scene.plate_projector.keep_material
                assert cut and all(module.projection_modifier(o).node_group["keep_material"] == cut for o in targets)
                trace.append("selected meshes, both captures undone and redone in one step")
                settings = bpy.context.scene.plate_projector
                settings.target_mode = 'COLLECTIONS'
                for name in ("UI Set A", "UI Set B"):
                    assert bpy.ops.scene.add_plate_target_collection() == {'FINISHED'}
                    settings.target_collections[-1].collection = bpy.data.collections[name]
                stage = "collections"
            elif stage == "collections" and ('COLLECTIONS', 2, 2) in batch_draws:
                assert bpy.ops.object.remove_plate_projection() == {'FINISHED'}
                assert bpy.ops.scene.remove_plate_target_collection(index=0) == {'FINISHED'}
                stage = "after_collection_remove"
            elif stage == "after_collection_remove" and ('COLLECTIONS', 1, 0) in batch_draws:
                assert not any(module.projection_modifier(o) for o in bpy.context.selected_objects)
                trace.append("collection pickers, two-collection removal and target count update")
                batch_draws.clear()
                window.view_layer = bpy.context.scene.view_layers.new("Second test view layer")
                stage = "second_layer"
            elif stage == "second_layer" and ('COLLECTIONS', 1, 0) in batch_draws:
                assert bpy.context.view_layer.name == "Second test view layer"
                assert bpy.ops.object.capture_plate_projection() == {'FINISHED'}
                stage = "second_layer_captured"
            elif stage == "second_layer_captured" and ('COLLECTIONS', 1, 1) in batch_draws:
                trace.append("capture and sidebar count after switching to a new view layer")
                (work / "ui-pass.txt").write_text("Observed sidebar draws for " + ", ".join(trace))
                bpy.ops.wm.quit_blender()
                return None
    except BaseException:
        (work / "ui-error.txt").write_text(traceback.format_exc())
        print(traceback.format_exc(), flush=True)
        bpy.ops.wm.quit_blender()
        return None
    return 0.15


bpy.app.timers.register(tick, first_interval=0.4)
