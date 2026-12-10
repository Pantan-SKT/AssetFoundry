"""Executed INSIDE Blender 4.5+/5.x via --background --python script -- config.json.

No imports from AssetFoundry: Blender's Python is separate from the UI Python.
Never edits the imported high-poly file. Fail closed on missing texture bake.
The caller validates the output and publishes it only after QC success.
"""
from __future__ import annotations

import json
import math
import os
import sys
import tempfile
import traceback
from pathlib import Path


def progress(path, stage):
    p = Path(path)
    with tempfile.NamedTemporaryFile('w', dir=p.parent, prefix='.blender-', suffix='.json',
                                     encoding='utf-8', delete=False) as out:
        temp = Path(out.name)
        json.dump({'stage': stage}, out)
        out.flush()
        os.fsync(out.fileno())
    os.replace(temp, p)


def mesh_count(objects):
    return sum(sum(len(poly.vertices) - 2 for poly in obj.data.polygons)
               for obj in objects if obj.type == 'MESH')


def world_bounds(objects):
    from mathutils import Vector
    points = [obj.matrix_world @ Vector(corner) for obj in objects for corner in obj.bound_box]
    if not points:
        raise ValueError('Empty mesh bounds')
    return [[min(p[i] for p in points), max(p[i] for p in points)] for i in range(3)]


def geometry_change(original, target):
    b0, b1 = world_bounds(original), world_bounds(target)
    spans = [max(1e-5, row[1] - row[0]) for row in b0]
    return max(abs((b1[i][j] - b0[i][j]) / spans[i]) for i in range(3) for j in range(2))


def active(obj):
    import bpy
    if bpy.context.object is not None and bpy.context.object.mode != 'OBJECT':
        bpy.ops.object.mode_set(mode='OBJECT')
    bpy.ops.object.select_all(action='DESELECT')
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj


def repair(obj, tolerance):
    # Never fill mesh holes blindly; windows, snow overhangs and architectural
    # cutouts are often intentional. Welding is OPT IN, zero by default.
    import bmesh
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    if tolerance > 0:
        bmesh.ops.remove_doubles(bm, verts=bm.verts[:], dist=tolerance)
    if bm.faces:
        bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    bm.to_mesh(obj.data)
    bm.free()
    obj.data.update()


def decimate(obj, triangles, ratio):
    import bpy
    if ratio >= 0.999:
        return
    active(obj)
    mod = obj.modifiers.new('AssetFoundry Decimate', 'DECIMATE')
    mod.decimate_type = 'COLLAPSE'
    mod.ratio = max(0.001, min(1.0, ratio))
    mod.use_collapse_triangulate = False
    bpy.ops.object.modifier_apply(modifier=mod.name)


def image_material(obj, color, normal):
    import bpy
    mat = bpy.data.materials.new('AssetFoundry Baked PBR')
    mat.use_nodes = True
    nodes = mat.node_tree.nodes
    links = mat.node_tree.links
    bsdf = nodes.get('Principled BSDF')
    if bsdf is None:
        bsdf = nodes.new('ShaderNodeBsdfPrincipled')
        output = nodes.get('Material Output') or nodes.new('ShaderNodeOutputMaterial')
        links.new(bsdf.outputs['BSDF'], output.inputs['Surface'])
    color_node = nodes.new('ShaderNodeTexImage')
    color_node.name = 'AF_COLOR_BAKE'
    color_node.image = color
    links.new(color_node.outputs['Color'], bsdf.inputs['Base Color'])
    if normal:
        n_node = nodes.new('ShaderNodeTexImage')
        n_node.name = 'AF_NORMAL_BAKE'
        n_node.image = normal
        n_node.image.colorspace_settings.name = 'Non-Color'
        normal_map = nodes.new('ShaderNodeNormalMap')
        links.new(n_node.outputs['Color'], normal_map.inputs['Color'])
        links.new(normal_map.outputs['Normal'], bsdf.inputs['Normal'])
    obj.data.materials.clear()
    obj.data.materials.append(mat)
    nodes.active = color_node
    return color_node, nodes.get('AF_NORMAL_BAKE')


def uv_project(obj):
    import bpy
    active(obj)
    bpy.ops.object.mode_set(mode='EDIT')
    bpy.ops.mesh.select_all(action='SELECT')
    bpy.ops.uv.smart_project(island_margin=0.02)
    bpy.ops.object.mode_set(mode='OBJECT')
    if not obj.data.uv_layers:
        raise ValueError('Quad UV unwrap failed')


def bake_source_to_target(source, target, texture_size, bake_normal, tag, folder):
    import bpy
    scene = bpy.context.scene
    scene.render.engine = 'CYCLES'
    scene.cycles.samples = 1
    scene.render.bake.use_selected_to_active = True
    # Relative cage depth: small enough not to project through opposite walls.
    b = world_bounds([source])
    diag = math.sqrt(sum((pair[1]-pair[0])**2 for pair in b))
    scene.render.bake.cage_extrusion = 0.01 * diag
    scene.render.bake.margin = 8
    color = bpy.data.images.new('AF_COLOR_'+tag, width=texture_size, height=texture_size,
                                alpha=True, float_buffer=False)
    normal = (bpy.data.images.new('AF_NORMAL_'+tag, width=texture_size, height=texture_size,
                                 alpha=False, float_buffer=False) if bake_normal else None)
    color_node, normal_node = image_material(target, color, normal)
    bpy.ops.object.select_all(action='DESELECT')
    source.select_set(True)
    target.select_set(True)
    bpy.context.view_layer.objects.active = target
    target.active_material.node_tree.nodes.active = color_node
    bpy.ops.object.bake(type='DIFFUSE', pass_filter={'COLOR'}, use_clear=True)
    color.filepath_raw = str(folder / ('color-'+tag+'.png'))
    color.file_format = 'PNG'
    color.save()
    color.pack()
    if normal:
        target.active_material.node_tree.nodes.active = normal_node
        bpy.ops.object.bake(type='NORMAL', normal_space='TANGENT', use_clear=True)
        normal.filepath_raw = str(folder / ('normal-'+tag+'.png'))
        normal.file_format = 'PNG'
        normal.save()
        normal.pack()
    source.select_set(False)
    return True, bool(normal)


def main(config):
    import bpy
    source = Path(config['source'])
    destination = Path(config['output'])
    opts = config['options']
    pr = config['progress']
    warnings = []
    progress(pr, 'import')
    bpy.ops.object.select_all(action='SELECT')
    bpy.ops.object.delete(use_global=False)
    bpy.ops.import_scene.gltf(filepath=str(source))
    original = [ob for ob in bpy.context.scene.objects if ob.type == 'MESH' and ob.data.polygons]
    if not original:
        raise ValueError('Die GLB enthält keine verwendbaren Mesh-Flächen.')
    before = mesh_count(original)
    if before <= 0:
        raise ValueError('No input triangles')
    if len(original) > 50:
        raise ValueError('Zu viele Mesh-Teile (max. 50); manuelle Aufteilung erforderlich.')
    progress(pr, 'repair')
    for obj in original:
        repair(obj, float(opts['weld_distance']))
    total_after_repair = mesh_count(original)
    selected_outputs = []
    has_color_bake = False
    has_normal_bake = False
    if opts['mode'] == 'decimate':
        progress(pr, 'decimate')
        # Preserve existing materials/UVs by modifying the imported geometry only.
        factor = min(1.0, opts['target_triangles'] / max(1, total_after_repair))
        for obj in original:
            decimate(obj, len(obj.data.polygons), factor)
        selected_outputs = list(original)
        warnings.append('Decimate erhält vorhandene UVs/Materialien; keine neuen Texturen gebacken.')
    else:
        progress(pr, 'quadriflow')
        # Separate high-poly and retopologized copies so Blender can bake
        # original colors/normals by ray casting, then export only the copies.
        for i, obj in enumerate(original):
            low = obj.copy()
            low.data = obj.data.copy()
            bpy.context.collection.objects.link(low)
            low.name = 'AF_Quad_'+str(i)
            active(low)
            ratio = max(0.001, len(obj.data.polygons) / max(1, total_after_repair))
            # Quad faces -> ~2 triangles. Never target less than 500 faces per component.
            faces_target = max(500, round(opts['target_triangles'] * ratio / 2))
            bpy.ops.object.quadriflow_remesh(mode='FACES', target_faces=faces_target,
                                             use_mesh_symmetry=False,
                                             use_preserve_sharp=True,
                                             use_preserve_boundary=True)
            if not low.data.polygons:
                raise ValueError('QuadriFlow erzeugte kein Mesh.')
            uv_project(low)
            progress(pr, 'bake-'+str(i+1))
            color_ok, normal_ok = bake_source_to_target(obj, low, int(opts['texture_size']),
                                                       bool(opts['bake_normal']), str(i), destination.parent)
            has_color_bake |= color_ok
            has_normal_bake |= normal_ok
            selected_outputs.append(low)
        warnings.append('Automatisches Quad-Baking ist ein Qualitätsversuch; Details und Texturen visuell prüfen.')
    progress(pr, 'quality-check')
    after = mesh_count(selected_outputs)
    if after < 1 or after > 2_000_000:
        raise ValueError('Ungültige Polygonzahl nach Optimierung.')
    change = geometry_change(original, selected_outputs) if opts['mode']=='quads' else 0.0
    if change > 0.15:
        raise ValueError('Optimiertes Modell weicht geometrisch zu stark von Original-Bounds ab.')
    if after > before * 1.20:
        raise ValueError('Optimierung hat die Dreieckszahl erhöht.')
    progress(pr, 'export')
    bpy.ops.object.select_all(action='DESELECT')
    for obj in selected_outputs:
        obj.select_set(True)
    bpy.context.view_layer.objects.active = selected_outputs[0]
    bpy.ops.export_scene.gltf(filepath=str(destination), export_format='GLB', use_selection=True,
                               export_animations=False, export_cameras=False, export_lights=False)
    if not destination.is_file() or destination.stat().st_size < 100:
        raise RuntimeError('Export enthält keine GLB.')
    return {'ok': True, 'method': opts['mode'], 'triangles_before': before,
            'triangles_after': after, 'texture_baked': has_color_bake,
            'normal_baked': has_normal_bake, 'bounding_change_ratio': round(change, 5),
            'warnings': warnings}


if __name__ == '__main__':
    try:
        import bpy  # noqa: F401
        args = sys.argv[sys.argv.index('--') + 1:]
        if len(args) != 1:
            raise ValueError('Need exactly one config JSON')
        cfg = json.loads(Path(args[0]).read_text(encoding='utf-8'))
        report = Path(cfg['report'])
        data = main(cfg)
        report.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
        progress(cfg['progress'], 'done')
        print('ASSETFOUNDRY_OPTIMIZER_SUCCESS', flush=True)
    except Exception:
        traceback.print_exc()
        sys.exit(23)
