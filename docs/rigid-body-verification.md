# Using Mesh Plate Projector with RBDLab

## Project the intact wall (1.3.0)

1. Select the intact wall and open **N → Projection**. For a new projection, choose the plate and camera at the reference frame. For an existing capture, keep its current settings. Click **Project for Fracture**.
2. Fracture and apply the wall in RBDLab, add rigid bodies, and simulate. The pieces inherit the projected exterior and RBDLab assigns its interior material to the cuts.

| Intact projection at the reference frame | After impact |
| --- | --- |
| ![Reference plate across an intact wall](intact-cell-assembled.png) | ![Eight rotating pieces carrying the projected pattern and showing orange cut faces](intact-cell-fallen.png) |

The installable 1.3.0 ZIP passed 132 regression cases on each of Blender 4.2.7 and 4.3.2, with additional simulation-cache and saved-footage checks. The 4.2.7 run also upgraded existing 1.2.0 captures. The Windows x64 destruction tests used RBDLab 1.6.1 and CPU Cycles. The test plate encodes image coordinates in red and green, so the rendered colors can be checked numerically against Blender's own camera projection. Orange marks freshly exposed material.

| Fracture | Result |
| --- | --- |
| Cell Fracture on Blender 4.2.7 and 4.3.2 | Prepared a UV-free wall viewed from an oblique perspective camera. Removed the projector camera and disabled Mesh Plate Projector before fracturing. Eight pieces reached 91.8° of rotation. After impact, the 99th-percentile exterior error was 0.00031 in normalized image coordinates across 1,148 samples, and 1,716 cut-face samples kept the interior color. |
| Particle scatter on Blender 4.2.7 and 4.3.2 | Converted an existing capture and fractured the source into 30 rigid bodies. After 38 frames the largest rotation was 143.6°. The render retained the plate on 974 exterior samples and the cut color on 989 interior samples. |
| Boolean Fracture on Blender 4.3.2 | The original wall yielded 69 rigid bodies with 125 exterior faces and 4,837 cut faces. All 1,923 exterior corners agreed with the reference camera within 0.000005 in normalized image coordinates. Five independent simulations passed before-and-after render checks. [Boolean Fracture after impact](boolean-intact-fallen.png) |

The intact-wall action stores the perspective numerator and depth as one native vector on each face corner. RBDLab interpolates this data when it splits an exterior face. The plate shader performs the perspective divide at each shading point. A single tilted quad still works, and moving pieces keep their portion of the original frame.

## Project an existing collection of chunks (1.2.0 and later)

The earlier workflow was tested with RBDLab 1.6.1 on Windows x64, using actual RBDLab fracture operators, Blender rigid bodies and Cycles renders. It captures the **final chunks at their assembled reference frame**.

| Assembled at the capture frame | After impact |
| --- | --- |
| ![Generated wall carrying the test plate](rbdlab-assembled.png) | ![Moving shards retain pieces of the plate and show orange cut faces](rbdlab-fallen.png) |

The colored grid is a generated camera plate. Orange is a separately assigned cut material. The images use the same viewing camera. Automated checks also compared exterior pixels with the projection of the corresponding points on the original assembled wall.

### Shot workflow for existing chunks

1. Save the intact source. If it already has a Mesh Plate Projector capture, choose **Remove Projection** before running RBDLab.
2. In RBDLab, fracture and apply the result. Confirm that an outside face and a freshly cut face have different material assignments. Add rigid bodies to the chunks and return to the assembled reference frame.
3. In **Projection → Targets → Collections**, choose the chunk collection. Set **Keep Interior Material** to the actual inner material from the cut faces and choose **Capture on Meshes**. If separate sets use different inner materials, capture them separately.
4. Check the capture report. For a typical wall with both surface types, the protected face count should be greater than zero and less than the total. Then simulate or bake the rigid-body motion. The camera plate uses native Blender mesh attributes and shader nodes and requires no UV bake.

In the capture-before-fracture diagnostic, RBDLab rebuilt eight chunks, removed all eight projection modifiers, and classified every resulting face as interior. If that has happened to a shot, return to the intact source and use the order above. A fresh camera capture cannot infer lost face assignments.

### Verification of the collection workflow

The installable ZIP passed 120 regression cases on each Blender version, plus graphical sidebar, file-dialog, and simulation cache checks. Blender 4.2.7 also tested upgrading existing 1.1.1 captures. The four fracture cases were repeated in seven fresh Blender processes per version. All 56 executions passed. The eight-shard and 30-shard fixtures reached the same maximum rotations on every repeat.

| Case | What was verified |
| --- | --- |
| RBDLab Cell Fracture | Cell Fracture, Apply Fracture and Add Rigid Bodies on Blender 4.2.7 and 4.3.2. Eight capped shards struck an off-center ledge and inclined floor. In the 4.2.7 render above, one shard rotated 92.6°. The post-impact check sampled 1,174 exterior pixels and 1,711 exposed interior pixels. The 99th-percentile exterior error was 0.00036 in normalized image coordinates. |
| RBDLab particle scatter | A generated scatter fixture produced 30 active shards with 66 outside faces and 634 cut faces. By frame 38, one shard had rotated 145.9°. The post-impact render matched the expected plate on 616 sampled exterior pixels and the separate cut material on 511 sampled interior pixels. [Post-impact render](rbdlab-particle-fallen.png) |
| RBDLab Boolean Fracture | On Blender 4.3.2, the vendor's Boolean Fracture and Apply operators produced 56 active rigid bodies. All 4,718 cut faces retained their material. The maximum error across 5,797 vertex checks was below 0.000001 in normalized image coordinates. |
| Breaking constraints and reopening | Four capped pieces joined by three breakable fixed constraints struck a collider. All three joined pairs separated. The 72-frame baked cache reproduced the expected exterior and cut-face colors after reopening the blend in a separate process with Mesh Plate Projector disabled. |
| Batch size | A separate case captured 256 active box-shaped rigid bodies. All 2,048 vertices matched Blender's camera coordinates, all 1,280 cut faces retained their material, and removal preserved the rigid bodies. |
| Export and existing projects | The suite covers one-mesh and collection captures, stills and footage, exterior-only UV export, alpha, saved files, recovery after failed capture/export, and upgrading a 1.1.1 project. |

RBDLab 1.6.1 declares Blender 4.3 as its minimum. Its Cell Fracture workflow also passed here on 4.2.7. RBDLab enables its Boolean Fracture interface on Blender 4.3 and later. During isolated vendor registration, Blender reported a thumbnail-preview resource warning. The tested fracture operators and renders completed.

These tests cover standard applied chunks. High-detail render-proxy swaps, adaptive remeshing after capture, and other RBDLab releases need shot-specific validation. Test the geometry that will render, and keep the original external footage and any disk simulation cache accessible on the render machine. [Regression suite instructions](../mesh_plate_projector_tests/README.md)
