import bpy
from ..connection import KritaConnection
from ..kra_loader import resolve_kra_path


def _get_prefs(context):
    pkg = __package__.split(".")[0]
    addon = context.preferences.addons.get(pkg)
    return addon.preferences if addon is not None else None


def draw_bkl_panel(layout, context):
    layout.label(text="Connection: " + KritaConnection.STATUS)
    prefs = _get_prefs(context)
    if prefs is not None:
        layout.prop(prefs, "connection_port")
        if KritaConnection.CONNECTION is not None:
            layout.operator("bkl.disconnect", icon="CANCEL")
        layout.prop(prefs, "sync_toggle")
        layout.prop(prefs, "sync_interval")
    else:
        if KritaConnection.CONNECTION is not None:
            layout.operator("bkl.disconnect", icon="CANCEL")

    layout.separator()
    layout.operator("bkl.open_kra", icon="FILE_IMAGE")
    kra_images = [img for img in bpy.data.images if resolve_kra_path(img)]
    if kra_images:
        layout.operator("bkl.reload_kra", icon="FILE_REFRESH")

    space = getattr(context, "space_data", None)
    active_img = None
    if space is not None and space.type == "IMAGE_EDITOR":
        active_img = space.image
    elif space is not None and space.type == "NODE_EDITOR":
        node = getattr(context, "active_node", None)
        if node is not None and node.type == "TEX_IMAGE":
            active_img = node.image
    if active_img is not None:
        kp = resolve_kra_path(active_img)
        if kp:
            box = layout.box()
            box.label(text=active_img.name, icon="FILE_IMAGE")
            if active_img.name in KritaConnection.LINKED_IMAGES:
                box.label(text="Live linked in Krita", icon="LINKED")


class BKL_PT_ImageEditor(bpy.types.Panel):
    bl_idname = "BKL_PT_ImageEditor"
    bl_label = "Krita Link"
    bl_space_type = "IMAGE_EDITOR"
    bl_region_type = "UI"
    bl_category = "Krita Link"

    def draw(self, context):
        draw_bkl_panel(self.layout, context)


class BKL_PT_View3D(bpy.types.Panel):
    bl_idname = "BKL_PT_View3D"
    bl_label = "Krita Link"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Krita Link"

    def draw(self, context):
        draw_bkl_panel(self.layout, context)


class BKL_PT_NodeEditor(bpy.types.Panel):
    bl_idname = "BKL_PT_NodeEditor"
    bl_label = "Krita Link"
    bl_space_type = "NODE_EDITOR"
    bl_region_type = "UI"
    bl_category = "Krita Link"

    def draw(self, context):
        draw_bkl_panel(self.layout, context)
