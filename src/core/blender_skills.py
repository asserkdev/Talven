"""
ForgeAI Blender integration: modular, data-driven skill registry.

Each capability (import/export assets, scene analysis, object creation,
material assignment, geometry processing, optimization, environment
generation) is an independent skill with a description, parameters, and
a Blender Python script template. Skills render to plain `bpy` scripts
that run through the desktop operator's `run_blender_script` action —
Blender itself is treated as a tool, not a special case.

No project-specific assets are embedded here; every script is
parameterized and the registry can grow over time via `register()`.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional


def _reqBackground() -> List[str]:
    return ["blender"]


SKILLS: Dict[str, Dict[str, Any]] = {
    "analyze_scene": {
        "description": "List objects, meshes, materials, and render settings of a .blend file.",
        "params": {"blend_file": "Path to the .blend file (empty = current scene)."},
        "requirements": _reqBackground(),
        "script": (
            "import bpy, json\n"
            "blend = {blend_file!r}\n"
            "if blend:\n"
            "    bpy.ops.wm.open_mainfile(filepath=blend)\n"
            "info = {'objects': [], 'materials': list(bpy.data.materials.keys()),\n"
            "        'meshes': [m.name for m in bpy.data.meshes],\n"
            "        'render_engine': bpy.context.scene.render.engine}\n"
            "for ob in bpy.data.objects:\n"
            "    info['objects'].append({'name': ob.name, 'type': ob.type,\n"
            "                            'location': list(ob.location),\n"
            "                            'material_slots': len(ob.material_slots)})\n"
            "print('FORGEAI_SCENE_JSON:' + json.dumps(info))\n"
        ),
    },
    "create_object": {
        "description": "Create a primitive object with location, scale, and optional name.",
        "params": {"primitive": "cube | sphere | cylinder | cone | plane | torus",
                   "name": "Object name (optional).",
                   "location": "[x, y, z] tuple.",
                   "scale": "[x, y, z] tuple."},
        "requirements": _reqBackground(),
        "script": (
            "import bpy\n"
            "prim = {primitive!r}.lower()\n"
            "loc = tuple({location!r}) if {location!r} else (0.0, 0.0, 0.0)\n"
            "ops = {'cube': bpy.ops.mesh.primitive_cube_add,\n"
            "       'sphere': bpy.ops.mesh.primitive_uv_sphere_add,\n"
            "       'cylinder': bpy.ops.mesh.primitive_cylinder_add,\n"
            "       'cone': bpy.ops.mesh.primitive_cone_add,\n"
            "       'plane': bpy.ops.mesh.primitive_plane_add,\n"
            "       'torus': bpy.ops.mesh.primitive_torus_add}\n"
            "ops.get(prim, ops['cube'])(location=loc)\n"
            "ob = bpy.context.active_object\n"
            "if {name!r}:\n"
            "    ob.name = {name!r}\n"
            "if {scale!r}:\n"
            "    ob.scale = tuple({scale!r})\n"
            "print('FORGEAI_CREATED:' + ob.name)\n"
        ),
    },
    "assign_material": {
        "description": "Create (or reuse) a Principled BSDF material and assign it to an object.",
        "params": {"object": "Object name.",
                   "material": "Material name.",
                   "color": "[r, g, b, a] 0-1 floats."},
        "requirements": _reqBackground(),
        "script": (
            "import bpy\n"
            "ob = bpy.data.objects.get({object!r})\n"
            "if ob is None:\n"
            "    raise SystemExit('FORGEAI_ERROR: object not found')\n"
            "mat = bpy.data.materials.get({material!r})\n"
            "if mat is None:\n"
            "    mat = bpy.data.materials.new({material!r})\n"
            "    mat.use_nodes = True\n"
            "    bsdf = mat.node_tree.nodes.get('Principled BSDF')\n"
            "    if bsdf and {color!r}:\n"
            "        bsdf.inputs['Base Color'].default_value = tuple({color!r})\n"
            "if ob.data.materials:\n"
            "    ob.data.materials[0] = mat\n"
            "else:\n"
            "    ob.data.materials.append(mat)\n"
            "print('FORGEAI_MATERIAL_OK:' + mat.name)\n"
        ),
    },
    "import_asset": {
        "description": "Import an external asset (obj/fbx/gltf/stl) into the scene.",
        "params": {"path": "Asset file path.", "format": "obj | fbx | gltf | stl (auto-detect by default)."},
        "requirements": _reqBackground(),
        "script": (
            "import bpy, os\n"
            "path = {path!r}\n"
            "fmt = ({format!r} or os.path.splitext(path)[1].lstrip('.')).lower()\n"
            "before = set(bpy.data.objects.keys())\n"
            "if fmt == 'obj':\n"
            "    bpy.ops.wm.obj_import(filepath=path)\n"
            "elif fmt == 'fbx':\n"
            "    bpy.ops.import_scene.fbx(filepath=path)\n"
            "elif fmt in ('gltf', 'glb'):\n"
            "    bpy.ops.import_scene.gltf(filepath=path)\n"
            "elif fmt == 'stl':\n"
            "    bpy.ops.wm.stl_import(filepath=path)\n"
            "else:\n"
            "    raise SystemExit('FORGEAI_ERROR: unsupported format ' + fmt)\n"
            "print('FORGEAI_IMPORTED:' + ','.join(sorted(set(bpy.data.objects.keys()) - before)))\n"
        ),
    },
    "export_asset": {
        "description": "Export the scene or selected objects (obj/fbx/gltf/stl).",
        "params": {"path": "Output path.", "format": "obj | fbx | gltf | stl.",
                   "selected_only": "True/False."},
        "requirements": _reqBackground(),
        "script": (
            "import bpy, os\n"
            "path, fmt = {path!r}, {format!r}.lower()\n"
            "sel = bool({selected_only!r})\n"
            "if fmt == 'obj':\n"
            "    bpy.ops.wm.obj_export(filepath=path, export_selected_objects=sel)\n"
            "elif fmt == 'fbx':\n"
            "    bpy.ops.export_scene.fbx(filepath=path, use_selection=sel)\n"
            "elif fmt in ('gltf', 'glb'):\n"
            "    bpy.ops.export_scene.gltf(filepath=path, use_selection=sel)\n"
            "elif fmt == 'stl':\n"
            "    bpy.ops.wm.stl_export(filepath=path, export_selected_objects=sel)\n"
            "else:\n"
            "    raise SystemExit('FORGEAI_ERROR: unsupported format ' + fmt)\n"
            "print('FORGEAI_EXPORTED:' + path)\n"
        ),
    },
    "process_geometry": {
        "description": "Apply a modifier or transform to an object (subsurf, decimate, mirror, shade smooth).",
        "params": {"object": "Object name.", "operation": "subsurf | decimate | mirror | shade_smooth | apply_transforms",
                   "ratio": "Decimate ratio 0-1 (decimate only).", "levels": "Subsurf levels (subsurf only)."},
        "requirements": _reqBackground(),
        "script": (
            "import bpy\n"
            "ob = bpy.data.objects.get({object!r})\n"
            "if ob is None:\n"
            "    raise SystemExit('FORGEAI_ERROR: object not found')\n"
            "bpy.context.view_layer.objects.active = ob\n"
            "op = {operation!r}\n"
            "if op == 'subsurf':\n"
            "    m = ob.modifiers.new('ForgeSubsurf', 'SUBSURF')\n"
            "    m.levels = int({levels!r} or 2)\n"
            "elif op == 'decimate':\n"
            "    m = ob.modifiers.new('ForgeDecimate', 'DECIMATE')\n"
            "    m.ratio = float({ratio!r} or 0.5)\n"
            "elif op == 'mirror':\n"
            "    ob.modifiers.new('ForgeMirror', 'MIRROR')\n"
            "elif op == 'shade_smooth':\n"
            "    bpy.ops.object.shade_smooth()\n"
            "elif op == 'apply_transforms':\n"
            "    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)\n"
            "else:\n"
            "    raise SystemExit('FORGEAI_ERROR: unknown operation ' + op)\n"
            "print('FORGEAI_GEOMETRY_OK:' + op)\n"
        ),
    },
    "optimize_asset": {
        "description": "Reduce mesh complexity (decimate + remove doubles) and report polygon counts.",
        "params": {"object": "Object name (empty = all meshes).", "ratio": "Decimate ratio 0-1."},
        "requirements": _reqBackground(),
        "script": (
            "import bpy\n"
            "names = [{object!r}] if {object!r} else [o.name for o in bpy.data.objects if o.type == 'MESH']\n"
            "for name in names:\n"
            "    ob = bpy.data.objects.get(name)\n"
            "    if ob is None or ob.type != 'MESH':\n"
            "        continue\n"
            "    before = len(ob.data.polygons)\n"
            "    m = ob.modifiers.new('ForgeOpt', 'DECIMATE')\n"
            "    m.ratio = float({ratio!r} or 0.5)\n"
            "    bpy.context.view_layer.objects.active = ob\n"
            "    bpy.ops.object.modifier_apply(modifier=m.name)\n"
            "    print(f'FORGEAI_OPTIMIZED:{name}:{before}->{len(ob.data.polygons)}')\n"
        ),
    },
    "generate_environment": {
        "description": "Build a simple studio environment: ground plane, sun light, camera, world background.",
        "params": {"size": "Ground plane size.", "energy": "Sun energy."},
        "requirements": _reqBackground(),
        "script": (
            "import bpy\n"
            "size = float({size!r} or 20.0)\n"
            "bpy.ops.mesh.primitive_plane_add(size=size)\n"
            "ground = bpy.context.active_object\n"
            "ground.name = 'ForgeGround'\n"
            "light = bpy.data.lights.new('ForgeSun', 'SUN')\n"
            "light.energy = float({energy!r} or 3.0)\n"
            "bpy.data.objects.new('ForgeSun', light)\n"
            "bpy.context.scene.collection.objects.link(bpy.data.objects['ForgeSun'])\n"
            "world = bpy.context.scene.world\n"
            "world.use_nodes = True\n"
            "bg = world.node_tree.nodes.get('Background')\n"
            "if bg:\n"
            "    bg.inputs['Strength'].default_value = 1.0\n"
            "print('FORGEAI_ENVIRONMENT_OK')\n"
        ),
    },
}

_CUSTOM: Dict[str, Dict[str, Any]] = {}


def register(name: str, skill: Dict[str, Any]) -> None:
    """Add or override a Blender skill at runtime (expandable over time)."""
    if not name or not isinstance(skill, dict) or "script" not in skill:
        raise ValueError("Blender skill needs at least a 'script' template.")
    _CUSTOM[name] = skill


def list_skills() -> List[Dict[str, Any]]:
    """Capability descriptions for the agent and developer reports."""
    merged = dict(SKILLS)
    merged.update(_CUSTOM)
    return [{"name": name,
             "description": skill.get("description", ""),
             "params": skill.get("params", {}),
             "requirements": skill.get("requirements", ["blender"])}
            for name, skill in merged.items()]


def get_skill(name: str) -> Dict[str, Any]:
    merged = dict(SKILLS)
    merged.update(_CUSTOM)
    return merged.get(name, {})


def render_skill(name: str, params: Optional[Dict[str, Any]] = None) -> str:
    """Render a skill template with validated params into a runnable script."""
    skill = get_skill(name)
    if not skill:
        raise KeyError(f"Unknown Blender skill: {name}")
    template = str(skill.get("script", ""))
    # Templates use {param!r} placeholders alongside literal braces
    # (dict/set literals), so substitute tokens explicitly instead of
    # str.format(), which would misparse the literal braces.
    script = template
    for key in skill.get("params", {}):
        token = "{" + key + "!r}"
        if token not in script:
            continue
        script = script.replace(token, repr((params or {}).get(key)))
    # A typo'd placeholder ({param!r} with no matching declared param)
    # would ship an invalid script to Blender — fail loudly instead.
    leftover = re.search(r"\{[A-Za-z_][A-Za-z0-9_]*!r\}", script)
    if leftover:
        raise KeyError(
            f"Blender skill '{name}' has an undeclared placeholder: {leftover.group(0)}")
    return script
