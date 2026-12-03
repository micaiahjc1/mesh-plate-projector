# Mesh Plate Projector regression suite

Run this suite against the same ZIP you would install through Blender Preferences. The runner creates disposable Blender profiles and temporary media in the current directory. It checks each installed file against the archive before running the geometry and render tests.

Use Python 3.8 or later, Blender 4.2, and FFmpeg with H.264 and FFV1 encoding on the executable search path. FFmpeg creates the test movies. Artists installing the add-on need only Blender and the extension ZIP.

From the repository root, place the downloaded or locally built release ZIP beside the source folder and run the following command with your Blender executable path.

```text
python mesh_plate_projector_tests/run_tests.py "/path/to/blender" mesh_plate_projector-1.1.1.zip --ui
```

On Windows, a typical executable path is `C:\Program Files\Blender Foundation\Blender 4.2\blender.exe`. Use an ordinary writable directory for the fixtures. `--scratch` accepts an alternate directory. `--previous` additionally creates a capture with the older release, upgrades the installation, reopens that file and exercises export, recapture and removal. The default run uses background Blender for the numerical and workflow checks. `--ui` also opens a separate Blender window and drives its sidebar and native file dialogs with Blender's test event queue.

| Group | Coverage |
| --- | --- |
| Workflow | Image loading and reuse, invalid media, source-camera selection, installation, operator registration, and save/reopen in a second process with the extension disabled |
| Capture | Sparse meshes, posed and reordered vertices, modifiers, render-time evaluation, linked data, object material overrides, sheared parents, recapture, removal, and rollback |
| Batch | Selected meshes, several collections, nested and overlapping collection membership, copies, per-object failure handling, and two externally sourced footage frames on UV-free meshes in an extension-free Blender process |
| Shader | Cycles against independent ray and camera-coordinate calculations, transparency, projector boundaries, H.264 and numbered sequences, including playback and holds |
| UV bake | PNG and EXR dimensions, storage precision, HDR, alpha, the active render UV, overlapping or collapsed triangles, real footage, source-file protection, and failed-export cleanup |
| Graphical UI | Sidebar tab, camera fallback, source picker cancellation, capture, undo and redo, confirmed export, removal and sequence controls |

Use `--only workflow`, `--only capture`, `--only batch`, `--only shader`, `--only bake` or `--only ui` to rerun a group.
