import bpy

from .connection import KritaConnection
from .kra_loader import check_kra_reloads, resolve_kra_path
from .uv_extractor import extract_uv_data, get_uv_state_signature, has_active_modal_edit


def _get_prefs():
    addon = bpy.context.preferences.addons.get(__package__)
    return addon.preferences if addon is not None else None


@bpy.app.handlers.persistent
def on_depsgraph_update(scene, depsgraph):
    if WorkspaceWatch.instance is not None:
        WorkspaceWatch.instance.depsgraph_dirty = True


class WorkspaceWatch:
    instance = None

    def __init__(self) -> None:
        WorkspaceWatch.instance = self
        self.last_images_hash = None
        self.last_uv_sig = None
        self.depsgraph_dirty = True

    def check_for_changes(self):
        if has_active_modal_edit():
            self.depsgraph_dirty = True
            return 0.1

        check_kra_reloads(KritaConnection.LINKED_IMAGES)

        prefs = _get_prefs()
        toggle = prefs.sync_toggle if prefs is not None else True
        interval = prefs.sync_interval if prefs is not None else 0.5

        if KritaConnection.CONNECTION is None:
            self.last_images_hash = None
            self.last_uv_sig = None
            self.depsgraph_dirty = True
            return interval

        if not toggle:
            return interval

        images_state = tuple(
            (
                image.name,
                bpy.path.abspath(image.filepath),
                resolve_kra_path(image),
                image.size[0],
                image.size[1],
            )
            for image in bpy.data.images
        )
        new_images_hash = hash(images_state)
        if new_images_hash != self.last_images_hash:
            self.last_images_hash = new_images_hash
            payload = [
                {
                    "name": name,
                    "path": path,
                    "kra_path": kra_path,
                    "size": [w, h],
                }
                for (name, path, kra_path, w, h) in images_state
            ]
            KritaConnection.send_message(
                {
                    "type": "GET_IMAGES",
                    "data": payload,
                    "requestId": -1,
                }
            )

        cur_uv_sig = get_uv_state_signature()
        if self.depsgraph_dirty or cur_uv_sig != self.last_uv_sig:
            self.depsgraph_dirty = False
            self.last_uv_sig = cur_uv_sig
            uv_data = extract_uv_data(selected_only=False)
            KritaConnection.send_message(
                {
                    "type": "GET_UV_OVERLAY",
                    "data": uv_data,
                    "noshow": True,
                    "requestId": -1,
                }
            )

        return interval
