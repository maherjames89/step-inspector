"""The geometry kernel boundary: the ONLY code that imports Open Cascade (OCP).

Everything above it (model, ops, thickness, similarity, server) gets plain Python and numpy
values back: lists, floats, arrays. Shapes (TopoDS_*) travel upward only as opaque handles that
are handed back to kernel functions, never inspected. Swapping or upgrading the CAD kernel means
changing this package only.

  load      STEP reading through XCAF (part names, assembly structure)
  topology  unique sub-shapes, the face/edge/solid ID order, adjacency, the model fingerprint
  mesh      triangulation: the viewer mesh (rounded lists) and the analysis mesh (numpy)
  query     measurements: mass properties, distances, bounding boxes, surface/curve info, rays
  features  cylindrical features (holes, bosses, arcs) from cylinder faces

Lengths are mm: OCC converts STEP units to millimetres on import.
"""
