"""Build a Blender scene from REAL persisted Companion embedding projections.

Run using an explicitly authorized Blender installation:
    blender -b -t 4 --python tools/blender/render_semantic_space.py
    BLACKBOX_RENDER_VIDEO=1 blender -b -t 4 --python tools/blender/render_semantic_space.py

Source data: docs/showcase/semantic-space-points.json
Separate 256D and 384D latent spaces are intentionally not cross-comparable.
No Photos access, source media retrieval, inference, or outbound network traffic.
"""
import json
import math
import os
from pathlib import Path
from collections import defaultdict

import bpy

ROOT = Path(__file__).resolve().parents[2]
DATA = json.loads(Path(os.environ.get("BLACKBOX_VECTOR_DATA", ROOT / "docs/showcase/semantic-space-points.json")).read_text())
TARGET = Path(os.environ.get("BLACKBOX_BLEND_FILE", ROOT / "docs/showcase/blackbox-semantic-space.blend"))
VIDEO = Path(os.environ.get("BLACKBOX_RENDER_PATH", ROOT / "docs/showcase/blackbox-semantic-space.mp4"))
if DATA.get("schema_version") != 2 or not DATA.get("points_are_actual_projections"):
    raise ValueError("Source-projected current-revision embedding data is required")
if {item["dimensions"] for item in DATA["datasets"]} != {256, 384}:
    raise ValueError("Do not flatten independent model embedding spaces")

bpy.ops.object.select_all(action="SELECT")
bpy.ops.object.delete(use_global=False)
scene = bpy.context.scene
scene.render.engine = "BLENDER_EEVEE_NEXT" if bpy.app.version >= (4, 2, 0) else "BLENDER_EEVEE"
scene.render.resolution_x = 1920
scene.render.resolution_y = 1080
scene.render.resolution_percentage = 100
scene.render.fps = 24
scene.frame_start, scene.frame_end = 1, 288
scene.world.color = (0.014, 0.022, 0.035)
PALETTE = {
 "3D printing": (0.28, 0.86, 1.0, 1),
 "Fabrication": (1, 0.65, 0.34, 1),
 "Travel": (0.72, 0.56, 1, 1),
 "Sports": (0.97, 0.77, 0.24, 1),
 "Food & dining": (1, 0.45, 0.41, 1),
 "People & family": (1, 0.70, 0.75, 1),
 "Vehicles": (0.67, 0.86, 0.97, 1),
 "Outdoors": (0.42, 0.93, 0.67, 1),
 "Technology": (0.46, 0.72, 1, 1),
 "Other": (0.72, 0.78, 0.83, 1),
}

def emissive(name, color, energy=3.3):
    material = bpy.data.materials.new(name)
    material.use_nodes = True
    tree = material.node_tree
    tree.nodes.clear()
    node = tree.nodes.new("ShaderNodeEmission")
    node.inputs["Color"].default_value = color
    node.inputs["Strength"].default_value = energy
    output = tree.nodes.new("ShaderNodeOutputMaterial")
    tree.links.new(node.outputs["Emission"], output.inputs["Surface"])
    return material

def cloud(dimension, theme, positions):
    mesh = bpy.data.meshes.new(f"{dimension}D / {theme} observations")
    mesh.from_pydata(positions, [], [])
    mesh.update()
    obj = bpy.data.objects.new(f"{dimension}D {theme} ({len(positions)} frames)", mesh)
    bpy.context.collection.objects.link(obj)
    node_group = bpy.data.node_groups.new(f"{dimension}D {theme} instancer", "GeometryNodeTree")
    node_group.interface.new_socket(name="Geometry", in_out="INPUT", socket_type="NodeSocketGeometry")
    node_group.interface.new_socket(name="Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
    inp = node_group.nodes.new("NodeGroupInput")
    out = node_group.nodes.new("NodeGroupOutput")
    ico = node_group.nodes.new("GeometryNodeMeshIcoSphere")
    ico.inputs["Radius"].default_value = 0.10 if dimension == 256 else 0.18
    ico.inputs["Subdivisions"].default_value = 1
    material = node_group.nodes.new("GeometryNodeSetMaterial")
    material.inputs["Material"].default_value = emissive(f"{dimension}D {theme} light", PALETTE[theme])
    points = node_group.nodes.new("GeometryNodeInstanceOnPoints")
    node_group.links.new(inp.outputs["Geometry"], points.inputs["Points"])
    node_group.links.new(ico.outputs["Mesh"], material.inputs["Geometry"])
    node_group.links.new(material.outputs["Geometry"], points.inputs["Instance"])
    node_group.links.new(points.outputs["Instances"], out.inputs["Geometry"])
    modifier = obj.modifiers.new("Instanced embedding particles", "NODES")
    modifier.node_group = node_group

def label(text, xyz, size=0.8):
    font = bpy.data.curves.new("Typography", type="FONT")
    font.body = text
    font.align_x = "CENTER"
    font.size = size
    obj = bpy.data.objects.new(text, font)
    obj.location = xyz
    bpy.context.collection.objects.link(obj)
    font.materials.append(emissive("Label: " + text, (0.84, 0.96, 1, 1), 2.5))
    return obj

groups = defaultdict(list)
for point in DATA["points"]:
    groups[(point["embedding_dimensions"], point["theme"])].append(tuple(point["position"]))
for (dimension, theme), locations in sorted(groups.items()):
    cloud(dimension, theme, locations)
label("256-D MAIN EMBEDDING SPACE", (-13, 0, 12), 0.95)
label("384-D SECONDARY SPACE", (15, 0, 12), 0.95)
label("SOURCE-BOUND OBSERVATIONS  /  NO NEW INFERENCE", (0, -18, -10), 0.49)

camera_data = bpy.data.cameras.new("Semantic exploration")
camera = bpy.data.objects.new("Orbit camera", camera_data)
bpy.context.collection.objects.link(camera)
scene.camera = camera
camera.data.lens = 35
focus = bpy.data.objects.new("Look target", None)
bpy.context.collection.objects.link(focus)
aim = camera.constraints.new(type="TRACK_TO")
aim.target = focus
aim.track_axis = "TRACK_NEGATIVE_Z"
aim.up_axis = "UP_Y"
for frame, position, target in [
    (1, (-10, -57, 21), (-10, 0, 0)),
    (80, (-28, -34, 16), (-13, 0, 0)),
    (160, (5, -50, 19), (0, 0, 0)),
    (235, (27, -29, 16), (15, 0, 0)),
    (288, (-4, -57, 21), (0, 0, 0)),
]:
    camera.location = position
    focus.location = target
    camera.keyframe_insert(data_path="location", frame=frame)
    focus.keyframe_insert(data_path="location", frame=frame)

TARGET.parent.mkdir(parents=True, exist_ok=True)
bpy.ops.wm.save_as_mainfile(filepath=str(TARGET))
print("Saved scene:", TARGET, "sampled vectors:", len(DATA["points"]))
if os.getenv("BLACKBOX_RENDER_VIDEO") == "1":
    scene.render.image_settings.color_mode = "RGB"
    scene.render.image_settings.file_format = "FFMPEG"
    scene.render.ffmpeg.format = "MPEG4"
    scene.render.ffmpeg.codec = "H264"
    scene.render.filepath = str(VIDEO)
    bpy.ops.render.render(animation=True)
    print("Rendered video:", VIDEO)
