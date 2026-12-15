# -*- coding: utf-8 -*-
"""Build a 30 m simply-supported prestressed concrete T-girder in MIDAS Civil NX.

Run via MIDAS Civil NX + MAPI:
    D:\python\python.exe scripts\build_t_beam.py

The script expects a MIDAS Civil NX session connected to MAPI in the current
user profile. It creates the model through the midas-civil Python package.
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))

import midas_civil as mc  # noqa: E402

# --- connection -----------------------------------------------------------------
mc.MAPI_COUNTRY("CH")                 # Chinese Civil NX registry path
mc.NX.SHOW_OUPTUT_IN_TERMINAL = False  # cleaner console output
mc.NX.SYS_EXIT_ON_ERROR = False

Model = mc.Model
Node = mc.Node
Element = mc.Element
Material = mc.Material
Section = mc.Section
Boundary = mc.Boundary
Load = mc.Load
Load_Case = mc.Load_Case
Tendon = mc.Tendon

# --- geometry (m) ---------------------------------------------------------------
L = 30.0
N_ELEM = 30
DX = L / N_ELEM

b_top, h_top = 2.00, 0.20      # top flange
b_web, h_web = 0.20, 1.60      # web
b_bot, h_bot = 0.60, 0.20      # bottom bulb
H = h_top + h_web + h_bot      # 2.00 m

# --- T-section properties -------------------------------------------------------
# areas and centroid (from bottom, z=0)
segments = [
    (b_top, h_top, h_bot + h_web + h_top / 2),            # top flange
    (b_web, h_web, h_bot + h_web / 2),                    # web
    (b_bot, h_bot, h_bot / 2),                            # bottom bulb
]
areas = [b * h for b, h, _ in segments]
total_area = sum(areas)
z_c = sum(a * z for a, (_, _, z) in zip(areas, segments)) / total_area

# strong-axis inertia about y (horizontal axis), weak-axis inertia about z
I_strong = 0.0
I_weak = 0.0
for a, (b, h, z) in zip(areas, segments):
    I_strong += b * h**3 / 12.0 + a * (z - z_c) ** 2
    I_weak += h * b**3 / 12.0

print(f"T-section: A={total_area:.4f} m2, z_c={z_c:.3f} m, Iyy={I_strong:.5f} m4, Izz={I_weak:.5f} m4")

# --- create model ---------------------------------------------------------------
Model.new()
Model.units("KN", "M")
Model.type(1)  # X-Z plane

# Materials: 1=C50 concrete, 2=1860 MPa prestressing strand
Material.USER("C50 Concrete", E=3.45e7, pois=0.2, den=25.0, mass=2.55, therm=1e-5, id=1)
Material.USER("1860 Strand", E=1.95e8, pois=0.3, den=78.5, mass=8.0, therm=1.2e-5, id=2)

# Real T-shaped PSC section (genuine outer polygon, not a rectangle)
# Outer polygon vertices are [y, z] in metres; z=0 at the bottom.
# Outline: 2.0x0.2 top flange + 0.2x1.6 web + 0.6x0.2 bottom bulb.
t_outline = [
    (-1.00, 2.00),
    (1.00, 2.00),
    (1.00, 1.80),
    (0.10, 1.80),
    (0.10, 0.20),
    (0.30, 0.20),
    (0.30, 0.00),
    (-0.30, 0.00),
    (-0.30, 0.20),
    (-0.10, 0.20),
    (-0.10, 1.80),
    (-1.00, 1.80),
]
Section.FromShape(
    Name="T-2000",
    shape1=mc.Shape(t_outline),
    id=1,
)
print("section upload:", Section.create())

# Nodes and beam elements along X at z=0 (section reference line)
for i in range(N_ELEM + 1):
    Node(i * DX, 0.0, 0.0)

for i in range(1, N_ELEM + 1):
    Element.Beam(i, i + 1, mat=1, sect=1)

# Simply supported: pin at x=0, roller at x=L (X-Z plane model)
Boundary.Support(1, "1110000")
Boundary.Support(N_ELEM + 1, "0110000")

# Load cases and loads
Load_Case("D", "SW")          # self weight
Load.SW("SW", "Z", -1.0)
Load_Case("L", "LL")          # 100 kN midspan point load for a sanity check
Load.Nodal(N_ELEM // 2 + 1, "LL", FZ=-100.0)

# --- prestressing tendons -------------------------------------------------------
# 4 post-tensioned tendons, 9-phi15.2 each (1260 mm2), fpk=1860 MPa, control stress=1395 MPa
n_tendons = 4
tendon_area = 9 * 140e-6       # m2
duct_dia = 0.080               # m
fpk = 1860.0e3                 # kN/m2
fpy = 1670.0e3                 # kN/m2
jack_stress = 1395.0e3         # kN/m2 (0.75 fpk)

relax = Tendon.Relaxation.Null(fpk, fpy, 0.20, 0.0015)
Tendon.Property(
    name="PT-9s15.2",
    type="Internal - Post",
    matID=2,
    tdn_area=tendon_area,
    duct_dia=duct_dia,
    relaxation=relax,
    anch_slip_begin=0.006,
    anch_slip_end=0.006,
    bond_type=True,
    id=1,
)

# Parabolic profile: at midspan z=0.20 m above bottom (inside bottom bulb);
# at ends z=1.30 m above bottom (section centroid). Tendon local z is relative
# to the section centroid line (node z=0).
z_mid = 0.20 - z_c   # -1.10 m
z_end = 1.30 - z_c   # 0.00 m
y_mid_values = [-0.18, -0.06, 0.06, 0.18]
y_end_values = [-0.06, -0.02, 0.02, 0.06]

x_stations = [i * 2.5 for i in range(13)]  # 0 .. 30 m step 2.5 m
for idx in range(n_tendons):
    y_mid = y_mid_values[idx]
    y_end = y_end_values[idx]
    points = []
    for x in x_stations:
        factor = 1.0 - ((x - L / 2.0) / (L / 2.0)) ** 2
        y = y_end + (y_mid - y_end) * factor
        z = z_end + (z_mid - z_end) * factor
        points.append((x, y, z))
    Tendon.Profile(
        name=f"PT{idx + 1}",
        tdn_prop=1,
        elem=list(range(1, N_ELEM + 1)),
        inp_type="3D",
        curve_type="SPLINE",
        prof_xyzR=points,
        ref_axis="ELEMENT",
        prof_ins_point_end="END-I",
        prof_ins_point_elem=1,
    )

Load_Case("PS", "PS1")
for idx in range(n_tendons):
    Tendon.Prestress(
        profile_name=f"PT{idx + 1}",
        load_case="PS1",
        prestress_type="STRESS",
        jack_step="BOTH",
        jack_begin=jack_stress,
        jack_end=jack_stress,
        grouting_stage=0,
        id=idx + 1,
    )

# Push everything to MIDAS
Model.create()

out_dir = ROOT / "runs" / "t_beam_30m"
out_dir.mkdir(parents=True, exist_ok=True)
out_file = out_dir / "T30.mcb"
Model.save(str(out_file))
print("saved:", out_file)

# Run analysis and report status
try:
    Model.analyse()
    print("analysis complete")
    Model.save()  # save analysis results with the model
except Exception as exc:  # pragma: no cover
    print("analysis failed:", type(exc).__name__, exc)

# Quick API readback summary
try:
    nodes = mc.MidasAPI("GET", "/db/NODE")
    elems = mc.MidasAPI("GET", "/db/ELEM")
    sections = mc.MidasAPI("GET", "/db/SECT")
    tendon_props = mc.MidasAPI("GET", "/db/TDNT")
    tendon_profiles = mc.MidasAPI("GET", "/db/TDNA")
    prestress = mc.MidasAPI("GET", "/db/TDPL")
    sect_all = sections.get("SECT") or {}
    sec = sect_all.get("1", {}) if isinstance(sect_all, dict) else {}
    print("API counts: nodes", len(nodes.get("NODE", {})), "elements", len(elems.get("ELEM", {})),
          "sections", len(sect_all),
          "sect shape", sec.get("SECT_BEFORE", {}).get("SHAPE"),
          "tendon props", len(tendon_props.get("TDNT", {})),
          "profiles", len(tendon_profiles.get("TDNA", {})),
          "prestress records", len(prestress.get("TDPL", {})))
except Exception as exc:
    print("readback warning:", type(exc).__name__, exc)
