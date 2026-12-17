import bpy
import bmesh
import numpy as np


_EMPTY_UV_PAYLOAD = {"format": "numpy_uv_v1", "uvs": b"", "counts": b""}
_LAST_UV_OVERLAY: dict | None = None
_BLOCKING_MODAL_PREFIXES = (
    "TRANSFORM_OT_",
    "UV_OT_",
    "MESH_OT_",
    "SCULPT_OT_",
)


def has_active_modal_edit() -> bool:
    wm = getattr(bpy.context, "window_manager", None)
    if wm is None:
        return False
    for win in wm.windows:
        for op in getattr(win, "modal_operators", ()):
            op_id = getattr(op, "bl_idname", "")
            if (
                op_id.startswith(_BLOCKING_MODAL_PREFIXES)
                or "TRANSFORM" in op_id
                or "_UV_" in op_id
            ):
                return True
    return False


def _selected_mesh_objects():
    objs = set(bpy.context.view_layer.objects.selected)
    active = bpy.context.view_layer.objects.active
    if active is not None:
        objs.add(active)
    return [o for o in objs if o is not None and o.type == "MESH" and o.data is not None]


def extract_uv_data(selected_only: bool = False) -> dict:
    global _LAST_UV_OVERLAY
    if has_active_modal_edit():
        if not selected_only and _LAST_UV_OVERLAY is not None:
            return _LAST_UV_OVERLAY
        return _EMPTY_UV_PAYLOAD

    uv_chunks = []
    count_chunks = []
    use_sync = getattr(bpy.context.scene.tool_settings, "use_uv_select_sync", True)

    for obj in _selected_mesh_objects():
        if obj.mode == "EDIT":
            bm = bmesh.from_edit_mesh(obj.data)
            uv_layer = bm.loops.layers.uv.active
            if uv_layer is None:
                continue
            if selected_only:
                if use_sync:
                    faces = [f for f in bm.faces if f.select]
                else:
                    faces = [f for f in bm.faces if f.select and getattr(f, "uv_select", True)]
            else:
                has_sel = any(f.select for f in bm.faces)
                faces = [f for f in bm.faces if f.select] if has_sel else list(bm.faces)

            if not faces:
                continue

            total_loops = sum(len(f.loops) for f in faces)
            uvs = np.empty((total_loops, 2), dtype=np.float32)
            counts = np.empty(len(faces), dtype=np.int32)
            idx = 0
            for fi, face in enumerate(faces):
                n = len(face.loops)
                counts[fi] = n
                for loop in face.loops:
                    uv = loop[uv_layer].uv
                    uvs[idx, 0] = uv[0]
                    uvs[idx, 1] = 1.0 - uv[1]
                    idx += 1
            uv_chunks.append(uvs)
            count_chunks.append(counts)
        else:
            if selected_only:
                continue
            uv_layer = obj.data.uv_layers.active
            if uv_layer is None:
                continue
            n_loops = len(obj.data.loops)
            n_polys = len(obj.data.polygons)
            if n_loops == 0 or n_polys == 0:
                continue
            uvs = np.empty(n_loops * 2, dtype=np.float32)
            uv_layer.uv.foreach_get("vector", uvs)
            uvs = uvs.reshape(-1, 2)
            uvs[:, 1] = 1.0 - uvs[:, 1]
            counts = np.empty(n_polys, dtype=np.int32)
            obj.data.polygons.foreach_get("loop_total", counts)
            uv_chunks.append(uvs)
            count_chunks.append(counts)

    if not uv_chunks:
        if not selected_only:
            _LAST_UV_OVERLAY = _EMPTY_UV_PAYLOAD
        return _EMPTY_UV_PAYLOAD

    all_uvs = np.ascontiguousarray(np.concatenate(uv_chunks, axis=0), dtype=np.float32)
    all_counts = np.ascontiguousarray(np.concatenate(count_chunks, axis=0), dtype=np.int32)
    result = {
        "format": "numpy_uv_v1",
        "uvs": all_uvs.tobytes(),
        "counts": all_counts.tobytes(),
    }
    if not selected_only:
        _LAST_UV_OVERLAY = result
    return result


def get_uv_state_signature():
    if has_active_modal_edit():
        return None
    parts = []
    for obj in sorted(_selected_mesh_objects(), key=lambda o: o.name):
        if obj.mode == "EDIT":
            bm = bmesh.from_edit_mesh(obj.data)
            uv_layer = bm.loops.layers.uv.active
            if uv_layer is None:
                parts.append((obj.name, "EDIT", None))
                continue
            sel_count = 0
            uv_sel_count = 0
            uv_sum = 0.0
            sampled = 0
            for f in bm.faces:
                if f.select:
                    sel_count += 1
                    if getattr(f, "uv_select", True):
                        uv_sel_count += 1
                    if sampled < 200:
                        for loop in f.loops:
                            uv = loop[uv_layer].uv
                            uv_sum += uv[0] + uv[1]
                            sampled += 1
            parts.append((obj.name, "EDIT", uv_layer.name, len(bm.faces), sel_count, uv_sel_count, round(uv_sum, 5)))
        else:
            uv_layer = obj.data.uv_layers.active
            parts.append((obj.name, "OBJ", uv_layer.name if uv_layer else None, len(obj.data.polygons)))
    return tuple(parts)
