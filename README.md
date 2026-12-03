# Mesh Plate Projector

Pin a camera image or footage to low-poly meshes in Blender. A tilted floor can be a single quad. Once captured, you can move the mesh, change the viewing camera, or delete the projector, and the image stays attached to the faces. A live projection works without a UV map or texture bake.

**[Download the Blender add-on for v1.2.0](https://github.com/micaiahjc1/mesh-plate-projector/releases/download/v1.2.0/mesh_plate_projector-1.2.0.zip)** · [Release notes](https://github.com/micaiahjc1/mesh-plate-projector/releases/tag/v1.2.0)

## Install

1. In Blender 4.2, open **Edit → Preferences → Add-ons**.
2. Open the top-right menu, choose **Install from Disk**, and select `mesh_plate_projector-1.2.0.zip`.
3. Enable **Mesh Plate Projector**. In the 3D Viewport, press **N** and open the **Projection** tab.

## Capture a set extension

1. Align the projector camera with the set geometry at the reference frame. Match the scene's render framing to the plate.
2. In **Object Mode**, choose the camera and plate in the **Projection** panel. Leaving the projector empty uses the scene camera.
3. Choose **Active Mesh**, **Selected Meshes**, or **Collections**. In collection mode, click **Add Collection** for each target. Child collections are included by default.
4. Click **Capture on Mesh** or **Capture on Meshes**. Inspect the result in Material Preview or Cycles Rendered view and save the blend. Keep external footage available at its Blender file path.

| If you want to… | Use |
| --- | --- |
| Keep your mesh and its animation or modifiers editable | **Capture on Mesh** |
| Freeze the current shape of a modified mesh, such as an Array of windows | **Capture Evaluated Copy**. It makes a separate mesh at the same position. Hide one of the coincident objects when rendering. |
| Play footage across the captured faces or freeze a single source frame | **Play** or **Hold Frame** |
| Create a standalone texture for painting or another application | **Export UV Texture** on the active mesh. This requires a non-overlapping UV layout in the 0–1 square and writes a 16-bit PNG or half-float OpenEXR. |

The extension supports perspective and orthographic cameras. Surfaces along the same projection ray can receive the same pixels, including hidden faces. For image sequences, target visibility, and modifier handling, see the [user guide](mesh_plate_projector/README.md).

## Using RBDLab

If the intact source already has a projection, use **Remove Projection** before fracturing. Apply the fracture in RBDLab, then capture its chunk collection at the assembled reference frame. Set **Keep Interior Material** to the material assigned to the fresh cuts and use **Capture on Meshes**. This preserves the rigid bodies on the chunks, pins the exterior image to each moving piece, and leaves the cut surfaces with their own shading.

For the exact workflow, before-and-after Cycles renders, and tested Blender/RBDLab combinations, see the [destruction test report](docs/rigid-body-verification.md).

## Build and test

From the repository root, use Blender's extension builder to create an installable ZIP.

```sh
blender --command extension build --source-dir ./mesh_plate_projector --output-filepath ./mesh_plate_projector-1.2.0.zip
```

The suite checks projection accuracy, playback, UV export, saved files, batch operations, fractured geometry, and baked rigid-body simulation. To run it on an installable ZIP, see the [test instructions](mesh_plate_projector_tests/README.md).

Licensed under [GPL-3.0-or-later](LICENSE).
