# Mesh Plate Projector

A Blender 4.2 extension for attaching stills, movies, and loaded image sequences to mesh faces. A strongly tilted floor can be a single quad. The capture stores camera coordinates and depth on the mesh, then computes perspective at each shading point. Once captured, the mesh can move independently of the projector. The material uses native Blender nodes and works in Cycles.

## Install and capture

1. In **Edit → Preferences → Add-ons**, open the top-right menu, choose **Install from Disk**, and select the release ZIP. Enable **Mesh Plate Projector**.
2. In the 3D Viewport, switch to Object Mode, press **N**, and open **Projection → Mesh Plate Projector**.
3. Choose a projector or leave it empty to use the scene camera. Choose an existing image or use the folder button to open an image or movie.
4. Choose **Targets**. **Active Mesh** uses the active object. **Selected Meshes** uses the mesh objects in your selection. For **Collections**, click **Add Collection** once for each collection you want and choose its name. **Include Child Collections** is on by default.
5. Go to the frame where camera and geometry line up, then click **Capture on Mesh** or **Capture on Meshes**. Switch to Material Preview or Cycles Rendered view. Orbit or move a mesh to inspect the result.

For a set extension, you can target the floor, wall, and roof together. Each receives the same camera and plate at the same frame, using its own position in the scene. They stay separate objects. Collection mode uses meshes visible in the current view layer and viewport. A mesh belonging to two chosen collections is processed once. For batch removal, use the same target choice and click **Remove … Projections**. If a mesh fails, the operation identifies it, retains the successful captures, and supports one Undo for the batch.

The capture uses the full scene render frame, including lens shift and pixel aspect. Match the render framing to the plate. Camera background-image offsets, crops, tracking lens distortion, and compositing transforms belong to the plate preparation stage. Use a perspective or orthographic camera and an image matching that camera. Any surfaces along a projector ray can receive the same pixels, including hidden faces.

## Movies and sequences

**Play** plays the plate with fixed mesh coordinates. It holds the chosen first frame before playback starts and holds the last frame after playback ends. **Hold Frame** locks the source frame visible at capture. **Start on Timeline** is the scene frame where **First Source Frame** appears. For example, timeline start 1001 and first source frame 1 place source frame 10 at scene frame 1010. For an image sequence, select an existing Blender sequence image and enter its total number of source frames. An individual file opened with the folder button loads as a still or movie.

For a numbered image sequence, capture checks the file for the frame shown at capture time. If that file is missing or unreadable, Blender reports its path and you can repair it before recapturing. Keep the remaining frames available for playback.

## Existing materials and modifiers

Capture displays an unlit plate on all faces through a Geometry Nodes material modifier. The original face assignments and UV maps are preserved. Source alpha and areas outside or behind the projector render transparent. The shader treats colors in Blender's working color space, so the scene's view transform affects the display.

**Recapture on Mesh** uses the current camera, frame, source, and evaluated mesh pose. **Remove Projection** restores the underlying material assignments. Capturing on a linked mesh datablock shared by several local objects gives the selected object its own mesh data.

**Capture on Mesh** pins the plate to the original mesh and keeps its modifier stack and animation live. Use it for an ordinary plane, wall or floor. **Capture Evaluated Copy** freezes the viewport shape at that frame into a separate mesh. For example, it turns an Array of windows into real faces on the copy. You can animate the copy separately. Later edits to the original Array affect the original.

Batch copies are selected together and grouped under a new **Projected Copies** collection. The copies coincide with the originals. Use Local View to inspect them, and hide one set when rendering. Capturing a parent collection skips generated output collections by default. You can target an output collection explicitly. For Geometry Nodes output with instances, add **Realize Instances** before the group output. Keep viewport and render geometry consistent when capturing an editable mesh. Recapture if later edits change the topology.

## Export a UV texture

For a live projection in Blender, save the captured mesh and keep the source plate available. A mesh with no UV map can display the plate and play its footage. Use UV export when you need a standalone paintable image or a texture for another application.

To make a portable texture image, unwrap the mesh into a non-overlapping 0–1 UV layout and make that map active for rendering. Make the projected object active and choose **Export UV Texture** (labeled **Export Active Mesh UV Texture** in batch mode). Select the dimensions and format, and save. The exporter bakes the current visible plate frame and alpha through Cycles into a 16-bit PNG or half-float OpenEXR. For another application, use the exported image with that same UV map.

Save the blend after capture. The stored coordinates, material, and Geometry Nodes modifier work without the extension. When sending a live movie projection to another machine, include its media files and preserve the paths Blender uses to find them.

Files captured with version 1.0.0 can be opened, exported and recaptured. To update the playback timing of an existing trimmed movie or sequence, return to its original capture frame and click **Recapture on Mesh**.
