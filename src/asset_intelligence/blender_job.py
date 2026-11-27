"""Executed inside Blender, with only locally managed paths."""
import sys
from pathlib import Path


def main():
    import bpy

    source, destination, attribution = map(Path, sys.argv[sys.argv.index("--") + 1:])
    if source.suffix.lower() == ".blend":
        bpy.ops.wm.open_mainfile(filepath=str(source), load_ui=False, use_scripts=False)
    else:
        bpy.ops.wm.read_factory_settings(use_empty=True)
        result = bpy.ops.import_scene.gltf(filepath=str(source))
        if "FINISHED" not in result:
            raise RuntimeError("glTF importer did not finish")
    if not any(obj.type == "MESH" for obj in bpy.context.scene.objects):
        raise RuntimeError("Imported scene contains no mesh")
    text = bpy.data.texts.new("Asset Intelligence - Attribution")
    text.write(attribution.read_text(encoding="utf-8"))
    bpy.ops.file.pack_all()
    result = bpy.ops.wm.save_as_mainfile(filepath=str(destination))
    if "FINISHED" not in result:
        raise RuntimeError("Blender failed to save")


if __name__ == "__main__":
    main()

