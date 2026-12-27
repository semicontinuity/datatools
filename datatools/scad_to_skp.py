#!/usr/bin/env python3
"""
scad_to_skp.py

Exports colored OpenSCAD models to a colored Collada .dae file for SketchUp.

Requirements:
- Python 3
- OpenSCAD installed or path passed with --openscad
- Your .scad file must use color_part("name") from color_export.scad

Output:
- model.dae, which can be opened/imported by SketchUp with colors/materials
"""

import argparse
import hashlib
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path


COLLADA_NS = "http://www.collada.org/2005/11/COLLADASchema"
ET.register_namespace("", COLLADA_NS)

COLORS = {
    "red": (1.0, 0.0, 0.0, 1.0),
    "green": (0.0, 0.5, 0.0, 1.0),
    "blue": (0.0, 0.0, 1.0, 1.0),
    "yellow": (1.0, 1.0, 0.0, 1.0),
    "cyan": (0.0, 1.0, 1.0, 1.0),
    "magenta": (1.0, 0.0, 1.0, 1.0),
    "orange": (1.0, 0.647, 0.0, 1.0),
    "purple": (0.5, 0.0, 0.5, 1.0),
    "white": (1.0, 1.0, 1.0, 1.0),
    "black": (0.0, 0.0, 0.0, 1.0),
    "gray": (0.5, 0.5, 0.5, 1.0),
    "grey": (0.5, 0.5, 0.5, 1.0),
    "silver": (0.753, 0.753, 0.753, 1.0),
    "gold": (1.0, 0.843, 0.0, 1.0),
    "brown": (0.647, 0.165, 0.165, 1.0),
    "pink": (1.0, 0.753, 0.796, 1.0),
    "lime": (0.0, 1.0, 0.0, 1.0),
    "navy": (0.0, 0.0, 0.5, 1.0),
    "teal": (0.0, 0.5, 0.5, 1.0),
    "olive": (0.5, 0.5, 0.0, 1.0),
    "axis": (0.0, 0.0, 0.0, 1.0),
}


def tag(name):
    return f"{{{COLLADA_NS}}}{name}"


def sub(parent, name, attrib=None):
    return ET.SubElement(parent, tag(name), attrib or {})


def strip_comments(text):
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    text = re.sub(r"//.*", "", text)
    return text


def read_local_includes(path, seen=None):
    """
    Read a .scad file and local include/use files recursively.
    This is only used to discover color_part("...") names.
    """
    path = Path(path).resolve()
    if seen is None:
        seen = set()

    if path in seen or not path.exists():
        return ""

    seen.add(path)

    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return ""

    combined = text

    pattern = r"(?:include|use)\s*(?:<([^>]+)>|\"([^\"]+)\")"
    for match in re.finditer(pattern, text):
        inc = match.group(1) or match.group(2)
        if not inc:
            continue

        inc_path = (path.parent / inc).resolve()
        combined += "\n" + read_local_includes(inc_path, seen)

    return combined


def discover_parts(scad_path):
    """
    Find color_part("...") calls and axis-guide names in the SCAD file and
    local includes.  Axis guides are often passed through a helper module as
    literals (e.g. port_cross_line("axis_in_x", ...)), so their names are
    discovered from the string literal as well.
    """
    text = strip_comments(read_local_includes(scad_path))
    names = []

    pattern = re.compile(
        r'\bcolor_part\s*\(\s*"([^"]+)"\s*\)'
        r'|"(axis_[A-Za-z0-9_.-]+)"'
    )
    for match in pattern.finditer(text):
        name = (match.group(1) or match.group(2)).strip()
        if name and name not in names:
            names.append(name)

    return names


def make_safe_id(name, index, used_ids):
    """
    Make a COLLADA-safe id.
    """
    s = re.sub(r"[^A-Za-z0-9_.-]", "_", str(name)).strip("._")
    if not s:
        s = f"part_{index}"

    if not re.match(r"[A-Za-z_]", s[0]):
        s = f"part_{index}_{s}"

    base = s
    n = index
    while s in used_ids:
        n += 1
        s = f"{base}_{n}"

    used_ids.add(s)
    return s


def color_to_rgba(name):
    """
    Convert a color name/hex string to RGBA floats.
    Unknown colors get a stable random color.
    """
    s = str(name).strip().lower()

    if s in COLORS:
        return COLORS[s]

    if s.startswith("#"):
        h = s.lstrip("#")

        if len(h) == 3:
            h = "".join(ch * 2 for ch in h)

        if len(h) == 6:
            r = int(h[0:2], 16) / 255.0
            g = int(h[2:4], 16) / 255.0
            b = int(h[4:6], 16) / 255.0
            return (r, g, b, 1.0)

        if len(h) == 8:
            r = int(h[0:2], 16) / 255.0
            g = int(h[2:4], 16) / 255.0
            b = int(h[4:6], 16) / 255.0
            a = int(h[6:8], 16) / 255.0
            return (r, g, b, a)

    # Try to find a known color token inside names like "red_body", "blue-part".
    for token in re.split(r"[\s_\-]+", s):
        if token in COLORS:
            return COLORS[token]

    # Fallback: stable random color from name hash.
    digest = hashlib.md5(str(name).encode("utf-8")).digest()
    return (
        digest[0] / 255.0,
        digest[1] / 255.0,
        digest[2] / 255.0,
        1.0,
    )


def normalize_vec(v):
    x, y, z = v
    length = (x * x + y * y + z * z) ** 0.5
    if length == 0:
        return (0.0, 0.0, 1.0)
    return (x / length, y / length, z / length)


def compute_normal(a, b, c):
    ux = b[0] - a[0]
    uy = b[1] - a[1]
    uz = b[2] - a[2]

    vx = c[0] - a[0]
    vy = c[1] - a[1]
    vz = c[2] - a[2]

    nx = uy * vz - uz * vy
    ny = uz * vx - ux * vz
    nz = ux * vy - uy * vx

    return normalize_vec((nx, ny, nz))


def read_stl(path):
    """
    Read STL triangles.
    Returns:
        verts: list of 3D points, 3 vertices per triangle
        normals: list of face normals, one per triangle
    """
    path = Path(path)
    data = path.read_bytes()

    # Try binary STL first.
    if len(data) >= 84:
        triangle_count = struct.unpack("<I", data[80:84])[0]
        expected_size = 84 + 50 * triangle_count

        if triangle_count >= 0 and len(data) == expected_size:
            verts = []
            normals = []
            offset = 84

            for _ in range(triangle_count):
                vals = struct.unpack_from("<12fH", data, offset)

                n = vals[0:3]
                v1 = vals[3:6]
                v2 = vals[6:9]
                v3 = vals[9:12]

                if abs(n[0]) < 1e-12 and abs(n[1]) < 1e-12 and abs(n[2]) < 1e-12:
                    n = compute_normal(v1, v2, v3)
                else:
                    n = normalize_vec(n)

                verts.extend([v1, v2, v3])
                normals.append(n)
                offset += 50

            return verts, normals

    # Fallback: ASCII STL.
    return read_ascii_stl(path)


def read_ascii_stl(path):
    text = Path(path).read_text(encoding="utf-8", errors="ignore")

    verts = []
    normals = []

    current_normal = None
    current_vertices = []

    for line in text.splitlines():
        line = line.strip()

        if line.startswith("facet normal"):
            parts = line.split()
            try:
                current_normal = tuple(float(x) for x in parts[2:5])
            except Exception:
                current_normal = None
            current_vertices = []

        elif line.startswith("vertex"):
            parts = line.split()
            try:
                current_vertices.append(tuple(float(x) for x in parts[1:4]))
            except Exception:
                pass

        elif line.startswith("endfacet"):
            if len(current_vertices) == 3:
                if current_normal is None or all(abs(x) < 1e-12 for x in current_normal):
                    n = compute_normal(*current_vertices)
                else:
                    n = normalize_vec(current_normal)

                verts.extend(current_vertices)
                normals.append(n)

            current_normal = None
            current_vertices = []

    return verts, normals


def is_axis_guide_part(name):
    """Axis guides are named 'axis' or 'axis_<suffix>' (e.g. axis_in_x)."""
    return name == "axis" or name.startswith("axis_")


def axis_line_endpoints(verts):
    """
    Collapse an axis-guide STL (a thin cylinder along the part axis) to one
    line along its longest bounding-box axis, passing through the bounding
    box center.  Returns two 3D points.
    """
    mins = [min(v[i] for v in verts) for i in range(3)]
    maxs = [max(v[i] for v in verts) for i in range(3)]
    extents = [maxs[i] - mins[i] for i in range(3)]
    axis = max(range(3), key=lambda i: extents[i])
    center = [(mins[i] + maxs[i]) / 2.0 for i in range(3)]

    p0 = list(center)
    p1 = list(center)
    p0[axis] = mins[axis]
    p1[axis] = maxs[axis]
    return tuple(p0), tuple(p1)


def float_list(values):
    return " ".join(f"{x:.9g}" for x in values)


def build_dae(meshes, out_path):
    """
    meshes: list of dicts:
        {
            "id": safe_id,
            "name": display_name,
            "rgba": (r, g, b, a),
            "verts": [v0, v1, v2, ...],
            "normals": [n0, n1, ...],
            "line": True            # optional: emit one COLLADA <lines> edge
        }
    """
    root = ET.Element(tag("COLLADA"), {"version": "1.4.1"})

    asset = sub(root, "asset")
    sub(asset, "unit", {"name": "millimeter", "meter": "0.001"})

    up_axis = sub(asset, "up_axis")
    up_axis.text = "Z_UP"

    created = sub(asset, "created")
    created.text = datetime.now(timezone.utc).isoformat()

    modified = sub(asset, "modified")
    modified.text = datetime.now(timezone.utc).isoformat()

    library_effects = sub(root, "library_effects")
    library_materials = sub(root, "library_materials")
    library_geometries = sub(root, "library_geometries")
    library_visual_scenes = sub(root, "library_visual_scenes")

    visual_scene = sub(
        library_visual_scenes,
        "visual_scene",
        {"id": "Scene", "name": "Scene"},
    )

    for mesh in meshes:
        mesh_id = mesh["id"]
        mesh_name = mesh["name"]
        rgba = mesh["rgba"]
        verts = mesh["verts"]
        normals = mesh["normals"]

        effect_id = f"{mesh_id}-effect"
        material_id = f"{mesh_id}-material"
        symbol = f"{mesh_id}-symbol"

        # Effect / material color
        effect = sub(library_effects, "effect", {"id": effect_id})
        profile_common = sub(effect, "profile_COMMON")
        technique = sub(profile_common, "technique", {"sid": "common"})
        lambert = sub(technique, "lambert")
        diffuse = sub(lambert, "diffuse")
        color_el = sub(diffuse, "color")

        r, g, b, a = rgba
        color_el.text = f"{r:.6f} {g:.6f} {b:.6f} {a:.6f}"

        material = sub(
            library_materials,
            "material",
            {"id": material_id, "name": mesh_name},
        )
        sub(material, "instance_effect", {"url": f"#{effect_id}"})

        # Geometry
        geometry_id = f"{mesh_id}-geometry"
        geometry = sub(
            library_geometries,
            "geometry",
            {"id": geometry_id, "name": mesh_name},
        )
        mesh_el = sub(geometry, "mesh")

        # Positions.  Weld duplicate STL vertices to a shared indexed vertex
        # list so COLLADA faces connect edge-to-edge (a closed surface in
        # SketchUp instead of unshared per-triangle positions).
        if mesh.get("line"):
            welded_verts = list(verts)
            welded_indices = None
        else:
            welded_verts = []
            welded_indices = []
            vertex_map = {}
            for v in verts:
                key = tuple(v)
                index = vertex_map.get(key)
                if index is None:
                    index = len(welded_verts)
                    vertex_map[key] = index
                    welded_verts.append(v)
                welded_indices.append(index)

        positions_source_id = f"{geometry_id}-positions"
        positions_array_id = f"{positions_source_id}-array"

        position_source = sub(mesh_el, "source", {"id": positions_source_id})

        flat_positions = []
        for v in welded_verts:
            flat_positions.extend(v)

        positions_array = sub(
            position_source,
            "float_array",
            {
                "id": positions_array_id,
                "count": str(len(flat_positions)),
            },
        )
        positions_array.text = float_list(flat_positions)

        technique_common = sub(position_source, "technique_common")
        accessor = sub(
            technique_common,
            "accessor",
            {
                "source": f"#{positions_array_id}",
                "count": str(len(welded_verts)),
                "stride": "3",
            },
        )
        for axis in ("X", "Y", "Z"):
            sub(accessor, "param", {"name": axis, "type": "float"})

        vertices_id = f"{geometry_id}-vertices"

        if mesh.get("line"):
            # One line edge (axis guide) instead of a triangle mesh.
            vertices = sub(mesh_el, "vertices", {"id": vertices_id})
            sub(
                vertices,
                "input",
                {
                    "semantic": "POSITION",
                    "source": f"#{positions_source_id}",
                },
            )

            lines = sub(
                mesh_el,
                "lines",
                {
                    "material": symbol,
                    "count": "1",
                },
            )
            sub(
                lines,
                "input",
                {
                    "semantic": "VERTEX",
                    "source": f"#{vertices_id}",
                    "offset": "0",
                },
            )
            p_el = sub(lines, "p")
            p_el.text = "0 1"
        else:
            # Normals
            normals_source_id = f"{geometry_id}-normals"
            normals_array_id = f"{normals_source_id}-array"

            normal_source = sub(mesh_el, "source", {"id": normals_source_id})

            flat_normals = []
            for n in normals:
                flat_normals.extend(n)

            normals_array = sub(
                normal_source,
                "float_array",
                {
                    "id": normals_array_id,
                    "count": str(len(flat_normals)),
                },
            )
            normals_array.text = float_list(flat_normals)

            normal_technique_common = sub(normal_source, "technique_common")
            normal_accessor = sub(
                normal_technique_common,
                "accessor",
                {
                    "source": f"#{normals_array_id}",
                    "count": str(len(normals)),
                    "stride": "3",
                },
            )
            for axis in ("X", "Y", "Z"):
                sub(normal_accessor, "param", {"name": axis, "type": "float"})

            # Vertices
            vertices = sub(mesh_el, "vertices", {"id": vertices_id})
            sub(
                vertices,
                "input",
                {
                    "semantic": "POSITION",
                    "source": f"#{positions_source_id}",
                },
            )

            # Triangles
            face_count = len(normals)
            triangles = sub(
                mesh_el,
                "triangles",
                {
                    "material": symbol,
                    "count": str(face_count),
                },
            )

            sub(
                triangles,
                "input",
                {
                    "semantic": "VERTEX",
                    "source": f"#{vertices_id}",
                    "offset": "0",
                },
            )

            sub(
                triangles,
                "input",
                {
                    "semantic": "NORMAL",
                    "source": f"#{normals_source_id}",
                    "offset": "1",
                },
            )

            p = []
            for i in range(face_count):
                normal_index = i
                vertex_base = i * 3

                p.extend(
                    [
                        welded_indices[vertex_base],
                        normal_index,
                        welded_indices[vertex_base + 1],
                        normal_index,
                        welded_indices[vertex_base + 2],
                        normal_index,
                    ]
                )

            p_el = sub(triangles, "p")
            p_el.text = " ".join(str(x) for x in p)

        # Scene node
        node = sub(
            visual_scene,
            "node",
            {
                "id": f"{mesh_id}-node",
                "name": mesh_name,
                "type": "NODE",
            },
        )

        instance_geometry = sub(
            node,
            "instance_geometry",
            {"url": f"#{geometry_id}"},
        )

        bind_material = sub(instance_geometry, "bind_material")
        bind_technique_common = sub(bind_material, "technique_common")

        sub(
            bind_technique_common,
            "instance_material",
            {
                "symbol": symbol,
                "target": f"#{material_id}",
            },
        )

    scene = sub(root, "scene")
    sub(scene, "instance_visual_scene", {"url": "#Scene"})

    try:
        ET.indent(root, space="  ")
    except AttributeError:
        pass

    tree = ET.ElementTree(root)
    tree.write(out_path, encoding="utf-8", xml_declaration=True)


def find_openscad():
    exe = shutil.which("openscad")
    if exe:
        return Path(exe)

    candidates = [
        Path("C:/Program Files/OpenSCAD/openscad.exe"),
        Path("C:/Program Files (x86)/OpenSCAD/openscad.exe"),
        Path("/Applications/OpenSCAD.app/Contents/MacOS/OpenSCAD"),
        Path("/usr/bin/openscad"),
        Path("/usr/local/bin/openscad"),
    ]

    for candidate in candidates:
        if candidate.exists():
            return candidate

    return None


def export_stl(openscad_exe, scad_path, stl_path, part_name):
    clean_part = str(part_name).replace('"', "").replace("\n", " ")

    cmd = [
        str(openscad_exe),
        "-o",
        str(stl_path),
        "-D",
        f'$export_part="{clean_part}"',
        str(scad_path),
    ]

    result = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
    )

    if result.returncode != 0:
        combined = (result.stderr or "") + "\n" + (result.stdout or "")

        if "Current top level object is empty." in combined:
            return False

        err = result.stderr.strip() or result.stdout.strip()
        raise RuntimeError(f"OpenSCAD failed for part '{part_name}':\n{err}")

    return True


def main():
    parser = argparse.ArgumentParser(
        description="Convert colored OpenSCAD color_part model to colored Collada DAE for SketchUp."
    )

    parser.add_argument(
        "scad",
        help="OpenSCAD file using color_part() from color_export.scad",
    )

    parser.add_argument(
        "-o",
        "--output",
        help="Output .dae file. Default: same name as input with .dae",
    )

    parser.add_argument(
        "--openscad",
        help="Path to OpenSCAD executable, if not found automatically",
    )

    parser.add_argument(
        "--colors",
        help="Comma-separated color names to export. If omitted, script parses color_part() calls.",
    )

    parser.add_argument(
        "--workdir",
        help="Directory to keep exported STL files. If omitted, temporary directory is used.",
    )

    args = parser.parse_args()

    scad_path = Path(args.scad).expanduser().resolve()
    if not scad_path.exists():
        sys.exit(f"File not found: {scad_path}")

    if args.openscad:
        openscad_exe = Path(args.openscad).expanduser()
    else:
        openscad_exe = find_openscad()

    if not openscad_exe or not Path(openscad_exe).exists():
        sys.exit(
            "OpenSCAD executable not found.\n"
            "Install OpenSCAD or pass --openscad /path/to/openscad"
        )

    if args.colors:
        parts = [x.strip() for x in args.colors.split(",") if x.strip()]
    else:
        parts = discover_parts(scad_path)

        if not parts:
            sys.exit(
                "No color_part(\"...\") calls found.\n\n"
                "Add color_export.scad and wrap your colored parts, for example:\n\n"
                "    include <color_export.scad>\n\n"
                "    color_part(\"red\") cube(10);\n"
                "    color_part(\"blue\") sphere(5);\n"
            )

    if args.output:
        out_dae = Path(args.output).expanduser().resolve()
    else:
        out_dae = scad_path.with_suffix(".dae")

    temp_dir = None

    if args.workdir:
        workdir = Path(args.workdir).expanduser().resolve()
        workdir.mkdir(parents=True, exist_ok=True)
    else:
        temp_dir = tempfile.TemporaryDirectory(prefix="openscad_to_skp_")
        workdir = Path(temp_dir.name)

    meshes = []
    used_ids = set()

    try:
        for i, part in enumerate(parts):
            part_id = make_safe_id(part, i, used_ids)
            stl_path = workdir / f"{part_id}.stl"

            print(f"Exporting '{part}' -> {stl_path.name}")

            try:
                exported = export_stl(openscad_exe, scad_path, stl_path, part)
            except RuntimeError as exc:
                sys.exit(str(exc))

            if not exported or not stl_path.exists():
                print(f"  Skipping '{part}': empty geometry")
                continue

            verts, normals = read_stl(stl_path)

            if not verts:
                print(f"  Skipping '{part}': empty STL")
                continue

            if is_axis_guide_part(part):
                p0, p1 = axis_line_endpoints(verts)
                meshes.append(
                    {
                        "id": part_id,
                        "name": part,
                        "rgba": color_to_rgba(part),
                        "verts": [p0, p1],
                        "normals": [],
                        "line": True,
                    }
                )
            else:
                meshes.append(
                    {
                        "id": part_id,
                        "name": part,
                        "rgba": color_to_rgba(part),
                        "verts": verts,
                        "normals": normals,
                    }
                )

        if not meshes:
            sys.exit("No non-empty meshes were exported.")

        build_dae(meshes, out_dae)

        print()
        print(f"Done. Created: {out_dae}")
        print()
        print("Next steps:")
        print("1. Open/import this .dae file in SketchUp.")
        print("2. Save As / Save Copy as .skp.")

    finally:
        if temp_dir is not None:
            temp_dir.cleanup()


if __name__ == "__main__":
    main()