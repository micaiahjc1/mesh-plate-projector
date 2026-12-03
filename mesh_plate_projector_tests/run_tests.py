"""Run the installed ZIP in disposable Blender profiles. Requires Python 3.8+."""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile


HERE = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("blender", help="Path to the Blender 4.2 executable")
    parser.add_argument("zip", type=Path, help="Extension ZIP to install")
    parser.add_argument("--only", choices=("workflow", "capture", "batch", "shader", "bake", "interior",
                                           "prepare", "fracture", "rigidbody", "ui"),
                        help="Run a single group")
    parser.add_argument("--ui", action="store_true", help="Also open a disposable Blender window to test panel drawing")
    parser.add_argument("--scratch", type=Path, default=Path.cwd(),
                        help="Writable parent for temporary Blender profiles and test media")
    parser.add_argument("--previous", type=Path, help="Also test upgrading an existing capture made with this older ZIP")
    parser.add_argument("--rbdlab-addons", type=Path,
                        help="Also test RBDLab using the local add-ons directory containing RBDLab")
    parser.add_argument("--rbdlab-boolean", action="store_true",
                        help="Also exercise the RBDLab Boolean Fracture workflow (requires Blender 4.3+)")
    args = parser.parse_args()
    if args.rbdlab_addons and not (args.rbdlab_addons / "RBDLab" / "__init__.py").is_file():
        parser.error("--rbdlab-addons must point to the directory containing the installed RBDLab package")
    if args.rbdlab_boolean and not args.rbdlab_addons:
        parser.error("--rbdlab-boolean needs --rbdlab-addons")
    if args.only in (None, "bake", "shader") and not shutil.which("ffmpeg"):
        parser.error("FFmpeg with H.264 and FFV1 encoding is needed to build the test movie fixtures")
    archive = args.zip.resolve()
    with zipfile.ZipFile(archive) as package:
        assert package.testzip() is None
        assert set(package.namelist()) == {
            "__init__.py", "blender_manifest.toml", "capture.py", "targets.py", "shader.py", "bake.py", "README.md", "LICENSE"
        }, "Unexpected release contents"
    print("ZIP SHA-256 " + hashlib.sha256(archive.read_bytes()).hexdigest(), flush=True)
    with tempfile.TemporaryDirectory(prefix="mesh-plate-projector-", dir=args.scratch.resolve()) as temporary:
        work = Path(temporary)
        (work / "profile").mkdir()
        (work / "clean-profile").mkdir()
        env = os.environ.copy()
        # A preexisting Blender-specific override could route individual resources
        # outside our disposable user tree (e.g. a studio's shared scripts).
        for name in list(env):
            if name.startswith("BLENDER_USER_"):
                del env[name]
        env.update(BLENDER_USER_RESOURCES=str(work / "profile"), MPP_FIXTURES=str(work),
                   MPP_MODULE="bl_ext.user_default.mesh_plate_projector", PYTHONIOENCODING="utf-8",
                   TEMP=str(work), TMP=str(work), TMPDIR=str(work))
        if args.rbdlab_addons:
            env["MPP_RBDLAB_ADDONS"] = str(args.rbdlab_addons.resolve())
        def run(label, argv, overrides=None):
            print("\n--- " + label + " ---", flush=True)
            result = subprocess.run([args.blender, *argv], cwd=str(work), env={**env, **(overrides or {})},
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=300)
            output = result.stdout.decode("utf-8", errors="replace")
            for line in output.splitlines():
                if " | " not in line or result.returncode != 0:
                    print(line)
            if result.returncode:
                raise RuntimeError(f"{label} returned {result.returncode}")
            if "OK (skipped=" in output:
                raise RuntimeError(f"{label} had skipped tests")
            return output
        base = ["-b", "-t", "2", "--disable-autoexec", "--factory-startup"]
        live_batch = [*base, "--python-exit-code", "1", "--python", str(HERE / "test_live_batch.py")]
        def verify_prepared_footage():
            run("Prepare existing captures without the original projector", live_batch, {"MPP_STAGE": "prepare_existing"})
            run("Play prepared footage with the projector extension disabled", live_batch,
                {"BLENDER_USER_RESOURCES": str(work / "clean-profile"), "MPP_STAGE": "reopen_prepared"})
            run("Restore original materials on reopened intact walls", live_batch, {"MPP_STAGE": "restore_prepared"})

        previous_has_collection_targets = False
        run("Validate extension", [*base, "--command", "extension", "validate", str(archive)])
        if args.previous:
            run("Install previous release", [*base, "--command", "extension", "install-file",
                "-r", "user_default", "--enable", str(args.previous.resolve())])
            run("Save prior release capture", [*base, "--python-exit-code", "1", "--python",
                str(HERE / "test_workflow.py")], {"MPP_STAGE": "legacy_save"})
            with zipfile.ZipFile(args.previous.resolve()) as previous_package:
                previous_has_collection_targets = "targets.py" in previous_package.namelist()
            if previous_has_collection_targets:
                run("Save prior release collection capture", live_batch)
                run("Save an intact wall prepared by the prior release when supported", live_batch,
                    {"MPP_STAGE": "prepare_if_available"})
        run("Install ZIP", [*base, "--command", "extension", "install-file", "-r", "user_default",
                            "--enable", str(archive)])
        installed = work / "profile" / "extensions" / "user_default" / "mesh_plate_projector"
        with zipfile.ZipFile(archive) as package:
            for name in package.namelist():
                assert (installed / name).read_bytes() == package.read(name), name
        run("Restart with installed extension enabled", ["-b", "-t", "2", "--disable-autoexec",
            "--python-exit-code", "1", "--python-expr",
            "import os, addon_utils; assert addon_utils.check(os.environ['MPP_MODULE'])[1]"])
        if args.previous:
            run("Open and update prior release capture", [*base, "--python-exit-code", "1", "--python",
                str(HERE / "test_workflow.py")], {"MPP_STAGE": "legacy_open"})
            if previous_has_collection_targets:
                if (work / "live-collection-fracture.blend").exists():
                    run("Render native captures prepared by the prior release", live_batch,
                        {"BLENDER_USER_RESOURCES": str(work / "clean-profile"), "MPP_STAGE": "reopen_prepared"})
                    run("Restore a native capture prepared by the prior release", live_batch,
                        {"MPP_STAGE": "restore_prepared"})
                verify_prepared_footage()
                run("Open and update prior release collection capture", live_batch, {"MPP_STAGE": "upgrade_open"})
        groups = {
            "workflow": "test_workflow.py", "capture": "verify_capture.py",
            "batch": "test_batch.py",
            "shader": "test_shader.py", "bake": "test_bake.py",
            "interior": "test_cut_material.py", "fracture": "test_fracture.py", "rigidbody": "test_rigid_body.py",
            "prepare": "test_prepare.py",
        }
        for name, script in groups.items():
            if args.only and args.only != name:
                continue
            run(name, [*base, "--python-exit-code", "1", "--python", str(HERE / script)])
            if name == "workflow":
                run("Open saved file without extension", [*base, "--python-exit-code", "1", "--python",
                    str(HERE / script)], {"BLENDER_USER_RESOURCES": str(work / "clean-profile"),
                                          "MPP_STAGE": "reopen"})
            if name == "batch":
                run("Save unbaked collection projection", live_batch)
                run("Reopen and render two live footage frames", live_batch,
                    {"BLENDER_USER_RESOURCES": str(work / "clean-profile"), "MPP_STAGE": "reopen"})
                verify_prepared_footage()
            if name == "fracture" and args.rbdlab_boolean:
                run("RBDLab Boolean Fracture", [*base, "--python-exit-code", "1", "--python",
                    str(HERE / "test_rbdlab_boolean.py")])
        if args.ui or args.only == "ui":
            output = run("Blender sidebar redraw", ["-t", "2", "--factory-startup", "-noaudio", "--enable-event-simulate",
                "--window-geometry", "20", "20", "880", "650", "--python-exit-code", "1",
                "--python", str(HERE / "test_ui.py")])
            marker = work / "ui-pass.txt"
            if not marker.is_file() or "Traceback (most recent call last)" in output:
                if (work / "ui-error.txt").exists():
                    print((work / "ui-error.txt").read_text())
                raise RuntimeError("UI check failed to complete")
            print(marker.read_text())
        if args.only is None:
            run("Uninstall from the disposable profile",
                [*base, "--command", "extension", "remove", "user_default.mesh_plate_projector"])
            assert not (installed / "__init__.py").exists(), "The uninstalled extension is still present"
            run("Render the saved native plate after uninstall", live_batch, {"MPP_STAGE": "reopen_prepared"})
            run("Reinstall the release ZIP", [*base, "--command", "extension", "install-file",
                "-r", "user_default", "--enable", str(archive)])
            run("Restore the saved wall after reinstall", live_batch, {"MPP_STAGE": "restore_prepared"})
    print("\nAll requested groups passed.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        sys.exit(str(exc))
