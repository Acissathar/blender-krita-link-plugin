import os
import tempfile
import zipfile

import bpy
from bpy_extras.io_utils import ImportHelper

from .image_manager import redraw_blender_areas
from .logger import logger


def _extract_merged_png(kra_path: str, tmp_dir: str) -> str:
    tmp_png = os.path.join(tmp_dir, "mergedimage.png")
    with zipfile.ZipFile(kra_path, "r") as zf:
        if "mergedimage.png" not in zf.namelist():
            raise KeyError(f"mergedimage.png not found in {kra_path}")
        with open(tmp_png, "wb") as out:
            out.write(zf.read("mergedimage.png"))
    return tmp_png


def resolve_kra_path(img) -> str:
    kra_path = img.get("kra_path")
    if kra_path and os.path.isfile(kra_path):
        return os.path.normpath(kra_path)
    kra_rel = img.get("kra_relpath")
    if kra_rel:
        resolved = os.path.normpath(bpy.path.abspath(kra_rel))
        if os.path.isfile(resolved):
            return resolved
    return os.path.normpath(kra_path) if kra_path else ""


def _store_kra_metadata(img, norm_path: str, mtime_ns: str):
    img["kra_path"] = norm_path
    img["kra_mtime"] = mtime_ns
    if bpy.data.filepath:
        try:
            img["kra_relpath"] = bpy.path.relpath(norm_path)
        except ValueError:
            pass


def load_kra_image(filepath: str, existing_image=None):
    norm_path = os.path.normpath(bpy.path.abspath(filepath))
    mtime_ns = str(os.stat(norm_path).st_mtime_ns)

    if existing_image is None:
        norm_cmp = os.path.normcase(norm_path)
        existing_image = next(
            (img for img in bpy.data.images if os.path.normcase(resolve_kra_path(img)) == norm_cmp),
            None,
        )

    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_png = _extract_merged_png(norm_path, tmp_dir)
        if existing_image is not None:
            prev_colorspace = existing_image.colorspace_settings.name
            if existing_image.packed_file is not None:
                existing_image.unpack(method="REMOVE")
            existing_image.filepath = tmp_png
            existing_image.reload()
            existing_image.pack()
            existing_image.filepath = ""
            existing_image.colorspace_settings.name = prev_colorspace
            existing_image.update()
            existing_image.gl_free()
            existing_image.update_tag()
            img = existing_image
        else:
            img = bpy.data.images.load(tmp_png, check_existing=False)
            img.name = os.path.basename(norm_path)
            img.pack()
            img.filepath = ""

    _store_kra_metadata(img, norm_path, mtime_ns)
    redraw_blender_areas()
    return img


def check_kra_reloads(linked_names: set[str] | None = None):
    linked = linked_names or set()
    for img in list(bpy.data.images):
        kra_path = resolve_kra_path(img)
        if not kra_path or not os.path.isfile(kra_path):
            continue
        try:
            cur_mtime = str(os.stat(kra_path).st_mtime_ns)
        except OSError:
            continue
        if cur_mtime == img.get("kra_mtime"):
            continue
        if img.name in linked:
            img["kra_mtime"] = cur_mtime
            continue
        try:
            load_kra_image(kra_path, existing_image=img)
            logger.info("Reloaded .kra image: %s", kra_path)
        except (OSError, zipfile.BadZipFile, KeyError) as e:
            logger.warning("Failed to reload .kra image %s: %s", kra_path, e)


@bpy.app.handlers.persistent
def on_save_pre(_dummy):
    for img in bpy.data.images:
        if (img.get("kra_path") or img.get("kra_relpath")) and img.is_dirty:
            try:
                img.pack()
            except Exception as e:
                logger.warning("Failed packing .kra image %s on save: %s", img.name, e)


class BKL_OT_open_kra(bpy.types.Operator, ImportHelper):
    bl_idname = "bkl.open_kra"
    bl_label = "Open Krita (.kra)"
    bl_description = "Load a Krita .kra file (via its mergedimage.png) into Blender"

    filename_ext = ".kra"
    filter_glob: bpy.props.StringProperty(default="*.kra", options={"HIDDEN"})

    def execute(self, context):
        try:
            img = load_kra_image(self.filepath)
        except (OSError, zipfile.BadZipFile, KeyError) as e:
            self.report({"ERROR"}, f"Could not load .kra file: {e}")
            return {"CANCELLED"}

        space = context.space_data
        if space is not None:
            if space.type == "IMAGE_EDITOR":
                space.image = img
            elif space.type == "NODE_EDITOR":
                node = getattr(context, "active_node", None)
                if node is not None and node.type == "TEX_IMAGE":
                    node.image = img
        return {"FINISHED"}


class BKL_OT_reload_kra(bpy.types.Operator):
    bl_idname = "bkl.reload_kra"
    bl_label = "Reload .kra Images"
    bl_description = "Reload all .kra-backed images from disk"

    def execute(self, context):
        reloaded = 0
        for img in list(bpy.data.images):
            kra_path = resolve_kra_path(img)
            if not kra_path or not os.path.isfile(kra_path):
                continue
            try:
                load_kra_image(kra_path, existing_image=img)
                reloaded += 1
            except (OSError, zipfile.BadZipFile, KeyError) as e:
                self.report({"WARNING"}, f"Failed reloading {img.name}: {e}")
        self.report({"INFO"}, f"Reloaded {reloaded} .kra image(s)")
        return {"FINISHED"}


def menu_func_open_kra(self, context):
    self.layout.operator("bkl.open_kra", text="Open Krita (.kra)...", icon="FILE_IMAGE")
