import bpy

from .connection import KritaConnection, pump_main_thread
from .image_manager import ImageManager
from .kra_loader import (
    BKL_OT_open_kra,
    BKL_OT_reload_kra,
    menu_func_open_kra,
    on_save_pre,
)
from .logger import configure_logger, logger
from .ui import BKL_PT_ImageEditor, BKL_PT_NodeEditor, BKL_PT_View3D
from .watch import WorkspaceWatch, on_depsgraph_update

bl_info = {
    "name": "Blender Krita link",
    "author": "Heisenshark",
    "version": (0, 5),
    "blender": (2, 80, 0),
    "category": "Paint",
    "description": "Companion to Krita Blender Link plugin with live texture sync and .kra loading",
}


def get_prefs():
    addon = bpy.context.preferences.addons.get(__package__)
    return addon.preferences if addon is not None else None


def _on_port_update(self, context):
    new_port = int(self.connection_port)
    logger.info("updating port %s -> %s", KritaConnection.PORT, new_port)
    if new_port == KritaConnection.PORT:
        return
    KritaConnection.PORT = new_port
    if KritaConnection.CONNECTION is not None:
        try:
            KritaConnection.CONNECTION.close()
        except Exception:
            pass
    elif KritaConnection.LINK_INSTANCE is not None and KritaConnection.LINK_INSTANCE.listener is not None:
        KritaConnection.LINK_INSTANCE.timeout_listener()


def _on_log_level_update(self, context):
    configure_logger(self.log_level)


class BKLPreferences(bpy.types.AddonPreferences):
    bl_idname = __package__

    connection_port: bpy.props.IntProperty(
        name="Connection Port",
        description="Port to connect to Krita",
        default=65431,
        min=1024,
        max=65535,
        update=_on_port_update,
    )
    sync_toggle: bpy.props.BoolProperty(
        name="Sync UVs and images",
        description="Automatically sync UV overlay and image list to Krita",
        default=True,
    )
    sync_interval: bpy.props.FloatProperty(
        name="Sync interval",
        description="Sync check interval in seconds",
        default=0.5,
        min=0.2,
        max=10.0,
    )
    log_level: bpy.props.EnumProperty(
        name="Log Level",
        items=[
            ("ERROR", "Error", "Only log errors"),
            ("WARNING", "Warning", "Log warnings and errors"),
            ("INFO", "Info", "Log info, warnings, and errors"),
            ("DEBUG", "Debug", "Verbose debug logging"),
        ],
        default="WARNING",
        update=_on_log_level_update,
    )

    def draw(self, context):
        layout = self.layout
        layout.prop(self, "connection_port")
        layout.prop(self, "sync_toggle")
        layout.prop(self, "sync_interval")
        layout.prop(self, "log_level")


class BKL_OT_disconnect(bpy.types.Operator):
    bl_idname = "bkl.disconnect"
    bl_label = "Disconnect"

    @classmethod
    def poll(cls, context):
        return KritaConnection.CONNECTION is not None

    def execute(self, context):
        if KritaConnection.CONNECTION is not None:
            try:
                KritaConnection.CONNECTION.close()
            except Exception:
                pass
        return {"FINISHED"}


def init_connection():
    prefs = get_prefs()
    level = prefs.log_level if prefs is not None else "WARNING"
    port = int(prefs.connection_port) if prefs is not None else 65431
    configure_logger(level)
    KritaConnection.PORT = port
    logger.info("init connection %s", port)
    KritaConnection().start()
    return None


_CLASSES = (
    BKLPreferences,
    BKL_OT_disconnect,
    BKL_OT_open_kra,
    BKL_OT_reload_kra,
    BKL_PT_ImageEditor,
    BKL_PT_View3D,
    BKL_PT_NodeEditor,
)


def register():
    for cls in _CLASSES:
        bpy.utils.register_class(cls)
    ImageManager()
    WorkspaceWatch()
    bpy.types.IMAGE_MT_image.append(menu_func_open_kra)
    if on_save_pre not in bpy.app.handlers.save_pre:
        bpy.app.handlers.save_pre.append(on_save_pre)
    if on_depsgraph_update not in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.append(on_depsgraph_update)
    bpy.app.timers.register(pump_main_thread, first_interval=0.05, persistent=True)
    bpy.app.timers.register(init_connection, first_interval=0.2, persistent=True)
    bpy.app.timers.register(WorkspaceWatch.instance.check_for_changes, first_interval=0.5, persistent=True)


def unregister():
    if KritaConnection.LINK_INSTANCE is not None:
        KritaConnection.LINK_INSTANCE.cleanup()
    try:
        bpy.types.IMAGE_MT_image.remove(menu_func_open_kra)
    except Exception:
        pass
    if on_save_pre in bpy.app.handlers.save_pre:
        bpy.app.handlers.save_pre.remove(on_save_pre)
    if on_depsgraph_update in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.remove(on_depsgraph_update)
    for fn in (
        init_connection,
        pump_main_thread,
        WorkspaceWatch.instance.check_for_changes if WorkspaceWatch.instance is not None else None,
    ):
        if fn is not None and bpy.app.timers.is_registered(fn):
            bpy.app.timers.unregister(fn)
    for cls in reversed(_CLASSES):
        try:
            bpy.utils.unregister_class(cls)
        except RuntimeError:
            pass


if __name__ == "__main__":
    register()
