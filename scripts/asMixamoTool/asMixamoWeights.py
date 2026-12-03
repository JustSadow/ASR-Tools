# -*- coding: utf-8 -*-
"""Swap skin weights (and, optionally, UVs).

Reads every skinCluster of a rig file (e.g. CharA_Rig.mb with fixed weights) and writes the
weights into animation files that carry an older copy of the same rig.  Only skinCluster data
changes (weights, bind matrices, missing influences) - plus the UVs when asked, written into the mesh's original
(pre-skin) shape so no history node is added; keys, anim layers, controls and joints are never touched - every file
is checked before it is saved.
"""
import datetime
import hashlib
import os
import shutil

import maya.cmds as cmds
import maya.api.OpenMaya as om
import maya.api.OpenMayaAnim as oma

TOL_JOINT = 1e-4


def _log(cb, msg):
    if cb:
        cb(msg)


def _short(n):
    return n.split("|")[-1].split(":")[-1]


def _key(path):
    """DAG path without namespaces: |Group|Geometry|Body -> matching key between files."""
    return "|".join(p.split(":")[-1] for p in path.split("|"))


def _sel(node):
    sl = om.MSelectionList()
    sl.add(node)
    return sl


def _all_verts(n):
    fc = om.MFnSingleIndexedComponent()
    comp = fc.create(om.MFn.kMeshVertComponent)
    fc.setCompleteData(n)
    return comp


def _skin_map():
    """{key: (skinCluster, shape, transform)} for every skinned mesh in the scene."""
    out = {}
    for sc in cmds.ls(type="skinCluster"):
        for shape in cmds.skinCluster(sc, q=True, geometry=True) or []:
            shape = (cmds.ls(shape, long=True) or [shape])[0]
            if cmds.nodeType(shape) != "mesh":
                continue
            tr = cmds.listRelatives(shape, parent=True, fullPath=True)[0]
            out[_key(tr)] = (sc, shape, tr)
    return out


def _find(entry, skins):
    if entry["key"] in skins:
        return skins[entry["key"]]
    hits = [v for k, v in skins.items() if k.split("|")[-1] == entry["short"]]
    return hits[0] if len(hits) == 1 else None


def _read_skin(sc, shape):
    fn = oma.MFnSkinCluster(_sel(sc).getDependNode(0))
    dag = _sel(shape).getDagPath(0)
    n = cmds.polyEvaluate(shape, vertex=True)
    infs = fn.influenceObjects()
    w, _ = fn.getWeights(dag, _all_verts(n))
    names = [_short(p.partialPathName()) for p in infs]
    bpm = {}
    for p, name in zip(infs, names):
        li = fn.indexForInfluenceObject(p)
        bpm[name] = list(cmds.getAttr("%s.bindPreMatrix[%d]" % (sc, li)))
    method = cmds.getAttr(sc + ".skinningMethod")
    blend = list(fn.getBlendWeights(dag, _all_verts(n))) if method == 2 else None
    return {"vtx": n, "infs": names, "weights": list(w), "bpm": bpm, "method": method,
            "maxInf": cmds.getAttr(sc + ".maxInfluences"),
            "maintainMax": cmds.getAttr(sc + ".maintainMaxInfluences"), "blend": blend}


def _topology(shape):
    """Fingerprint of the face/vertex layout: UVs can only be copied between meshes with the same one."""
    counts, conn = om.MFnMesh(_sel(shape).getDagPath(0)).getVertices()
    h = hashlib.md5()
    h.update(",".join(map(str, counts)).encode())
    h.update(b"|")
    h.update(",".join(map(str, conn)).encode())
    return h.hexdigest()


def _read_uv(shape):
    fn = om.MFnMesh(_sel(shape).getDagPath(0))
    sets = []
    for name in fn.getUVSetNames():
        u, v = fn.getUVs(name)
        counts, ids = fn.getAssignedUVs(name)
        sets.append({"name": name, "u": list(u), "v": list(v), "counts": list(counts), "ids": list(ids)})
    return {"sets": sets, "current": fn.currentUVSetName(), "topo": _topology(shape)}


def _orig_shape(shape):
    """The skinned mesh's original (pre-deformer) shape, or None."""
    try:
        g = cmds.deformableShape(shape, originalGeometry=True) or []
    except Exception:
        return None
    g = [x.split(".")[0] for x in g if x]
    return (cmds.ls(g[0], long=True) or [None])[0] if g else None


def _same_uv(a, b):
    if [x["name"] for x in a["sets"]] != [x["name"] for x in b["sets"]] or a["current"] != b["current"]:
        return False
    for x, y in zip(a["sets"], b["sets"]):
        if x["counts"] != y["counts"] or x["ids"] != y["ids"] or len(x["u"]) != len(y["u"]):
            return False
        if any(abs(p - q) > 1e-6 for p, q in zip(x["u"] + x["v"], y["u"] + y["v"])):
            return False
    return True


def _apply_uv(e, shape):
    """Copy the rig mesh's UVs (every UV set) onto this skinned mesh. Returns 'same', 'done' or raises."""
    uv = e.get("uv")
    if not uv:
        return None
    if _topology(shape) != uv["topo"]:
        raise ValueError(u"面的拓樸不同（點／面順序不一樣），不能直接複製 UV")
    if _same_uv(_read_uv(shape), uv):
        return "same"
    orig = _orig_shape(shape)
    if not orig or orig == shape:
        raise ValueError(u"找不到蒙皮前的原始形狀")
    if cmds.listConnections(orig + ".inMesh", s=True, d=False):
        raise ValueError(u"原始形狀上游還有建模歷史，UV 沒換（請先刪掉模型的 non-deformer history）")
    if _topology(orig) != uv["topo"]:
        raise ValueError(u"原始形狀的拓樸和 rig 不同")
    fn = om.MFnMesh(_sel(orig).getDagPath(0))
    want = [x["name"] for x in uv["sets"]]
    have = list(fn.getUVSetNames())
    for x in uv["sets"]:
        if x["name"] not in have:
            fn.createUVSet(x["name"])
        fn.clearUVs(x["name"])
        fn.setUVs(om.MFloatArray(x["u"]), om.MFloatArray(x["v"]), x["name"])
        fn.assignUVs(om.MIntArray(x["counts"]), om.MIntArray(x["ids"]), x["name"])
    fn.setCurrentUVSetName(uv["current"])
    for name in have:
        if name not in want:
            try:
                fn.deleteUVSet(name)
            except Exception:
                pass
    cmds.dgdirty(shape)
    # the current UV set is a setting of each shape node: the visible (deformed) one has its own
    try:
        cmds.setAttr(shape + ".currentUVSet", uv["current"], type="string")
    except Exception:
        pass
    if not _same_uv(_read_uv(shape), uv):
        raise ValueError(u"寫入後讀回來的 UV 和 rig 不一樣")
    return "done"


def read_scene(cb=None):
    """Weights of every skinned mesh in the current scene."""
    meshes = []
    for key, (sc, shape, tr) in sorted(_skin_map().items()):
        e = _read_skin(sc, shape)
        e.update({"key": key, "short": key.split("|")[-1], "skin": sc, "uv": _read_uv(shape)})
        meshes.append(e)
        _log(cb, u"  讀取 %s：%d 個頂點、%d 根骨頭" % (e["short"], e["vtx"], len(e["infs"])))
    return {"meshes": meshes}


def read_file(rig, cb=None):
    _log(cb, u"開新權重的 rig：" + os.path.basename(rig))
    cmds.file(rig, open=True, force=True, executeScriptNodes=False, ignoreVersion=True)
    data = read_scene(cb)
    data["rig"] = rig
    if not data["meshes"]:
        raise RuntimeError(u"rig 檔裡找不到有蒙皮的模型")
    return data


def _find_influence(name):
    hits = [n for n in cmds.ls(name, long=True) + cmds.ls("*:" + name, long=True)
            if cmds.objectType(n, isAType="transform")]
    return hits[0] if len(hits) == 1 else None


def _apply_one(e, sc, shape, cb):
    """Write one mesh's weights. Returns a dict describing what changed."""
    n = cmds.polyEvaluate(shape, vertex=True)
    if n != e["vtx"]:
        raise ValueError(u"頂點數不同（rig %d／動作檔 %d），模型可能改過拓樸" % (e["vtx"], n))
    cur = {_short(x): x for x in cmds.skinCluster(sc, q=True, influence=True) or []}
    missing = [x for x in e["infs"] if x not in cur]
    found = {x: _find_influence(x) for x in missing}
    lost = [x for x, v in found.items() if not v]
    if lost:
        raise ValueError(u"動作檔裡沒有這些骨頭：%s" % ", ".join(lost))
    for x in missing:
        cmds.skinCluster(sc, e=True, addInfluence=found[x], weight=0.0)
    fn = oma.MFnSkinCluster(_sel(sc).getDependNode(0))
    dag = _sel(shape).getDagPath(0)
    infs = fn.influenceObjects()
    names = [_short(p.partialPathName()) for p in infs]
    # bind matrices = the rig's (needed for added bones; same as before for the others)
    bpm_set = 0
    for p, name in zip(infs, names):
        m = e["bpm"].get(name)
        if not m:
            continue
        plug = "%s.bindPreMatrix[%d]" % (sc, fn.indexForInfluenceObject(p))
        if cmds.listConnections(plug, s=True, d=False):
            continue
        old = cmds.getAttr(plug)
        if max(abs(a - b) for a, b in zip(old, m)) > 1e-5:
            cmds.setAttr(plug, *m, type="matrix")
            bpm_set += 1
    nt, ns = len(names), len(e["infs"])
    idx = [names.index(x) for x in e["infs"]]
    vals = [0.0] * (n * nt)
    src = e["weights"]
    for v in range(n):
        so, to = v * ns, v * nt
        for i, t in enumerate(idx):
            vals[to + t] = src[so + i]
    for attr, key in (("skinningMethod", "method"), ("maxInfluences", "maxInf"), ("maintainMaxInfluences", "maintainMax")):
        if not cmds.listConnections("%s.%s" % (sc, attr), s=True, d=False):
            cmds.setAttr("%s.%s" % (sc, attr), e[key])
    comp = _all_verts(n)
    fn.setWeights(dag, comp, om.MIntArray(list(range(nt))), om.MDoubleArray(vals), False)
    if e.get("blend"):
        fn.setBlendWeights(dag, comp, om.MDoubleArray(e["blend"]))
    # read back: the weights must equal the rig's
    back, _ = fn.getWeights(dag, _all_verts(n))
    err = max(abs(back[i] - vals[i]) for i in range(len(vals))) if vals else 0.0
    return {"added": missing, "bpm": bpm_set, "err": err}


def apply_scene(data, cb=None, uv=False):
    skins = _skin_map()
    done, skipped = [], []
    for e in data["meshes"]:
        t = _find(e, skins)
        if not t:
            skipped.append((e["short"], u"動作檔裡沒有這個模型（或沒蒙皮）"))
            continue
        try:
            r = _apply_one(e, t[0], t[1], cb)
            r["mesh"] = e["short"]
            extra = (u"，補上骨頭 %s" % ", ".join(r["added"])) if r["added"] else u""
            if uv:
                try:
                    r["uv"] = _apply_uv(e, t[1])
                    extra += {"done": u"，UV 已同步", "same": u"，UV 本來就一樣"}.get(r["uv"], u"")
                except Exception as ex:
                    r["uv"] = "error"
                    r["uvError"] = str(ex)
                    extra += u"，UV 沒換（%s）" % ex
            done.append(r)
            _log(cb, u"  %s：已換權重%s" % (e["short"], extra))
        except Exception as ex:
            skipped.append((e["short"], str(ex)))
    for name, why in skipped:
        _log(cb, u"  %s：略過（%s）" % (name, why))
    return {"done": done, "skipped": skipped}


def _joint_snapshot():
    joints = cmds.ls(type="joint", long=True)
    st, en = cmds.playbackOptions(q=True, minTime=True), cmds.playbackOptions(q=True, maxTime=True)
    frames = sorted({st, round((st + en) / 2.0), en})
    out = {}
    for f in frames:
        cmds.currentTime(f, edit=True)
        for j in joints:
            out[(j, f)] = cmds.xform(j, q=True, ws=True, m=True)
    return out


def _anim_stats():
    curves = cmds.ls(type="animCurve")
    keys = cmds.keyframe(curves, q=True, keyframeCount=True) if curves else 0
    return len(curves), keys, len(cmds.ls(type="animLayer"))


def _backup(path):
    d = os.path.join(os.path.dirname(path), "_weights_backup")
    if not os.path.isdir(d):
        os.makedirs(d)
    base, ext = os.path.splitext(os.path.basename(path))
    dst = os.path.join(d, base + ext)
    if os.path.exists(dst):
        dst = os.path.join(d, "%s_%s%s" % (base, datetime.datetime.now().strftime("%Y%m%d_%H%M%S"), ext))
    shutil.copy2(path, dst)
    return dst


def swap_file(path, out, data, overwrite=False, cb=None, uv=False):
    """Open an animation file, put the rig's weights (and UVs when uv=True) in, check the animation, save."""
    cmds.file(path, open=True, force=True, executeScriptNodes=False, ignoreVersion=True)
    cur = cmds.currentTime(q=True)
    stats0 = _anim_stats()
    snap0 = _joint_snapshot()
    rep = apply_scene(data, cb, uv=uv)
    if not rep["done"]:
        raise RuntimeError(u"沒有任何模型能換（%s）" % "; ".join(u"%s：%s" % s for s in rep["skipped"]))
    stats1 = _anim_stats()
    snap1 = _joint_snapshot()
    jerr = max([max(abs(a - b) for a, b in zip(snap0[k], snap1[k])) for k in snap0] or [0.0])
    if stats0 != stats1 or jerr > TOL_JOINT:
        raise RuntimeError(u"動畫有變化（key %s→%s，骨頭誤差 %.5f），沒有存檔" % (stats0, stats1, jerr))
    werr = max([r["err"] for r in rep["done"]] or [0.0])
    cmds.currentTime(cur, edit=True)
    backup = None
    if overwrite:
        backup = _backup(path)
        out = path
    cmds.file(rename=out)
    cmds.file(save=True, force=True, type="mayaAscii" if out.lower().endswith(".ma") else "mayaBinary")
    rep.update({"out": out, "backup": backup, "jointErr": jerr, "weightErr": werr,
                "curves": stats0[0], "keys": stats0[1]})
    return rep
