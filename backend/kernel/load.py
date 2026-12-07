"""STEP reading through XCAF, which keeps part names and the assembly structure."""

from OCP.BRep import BRep_Builder
from OCP.IFSelect import IFSelect_RetDone
from OCP.STEPCAFControl import STEPCAFControl_Reader
from OCP.TCollection import TCollection_ExtendedString
from OCP.TDataStd import TDataStd_Name
from OCP.TDF import TDF_Label, TDF_LabelSequence
from OCP.TDocStd import TDocStd_Document
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS_Compound
from OCP.XCAFDoc import XCAFDoc_DocumentTool, XCAFDoc_ShapeTool


def _label_name(label):
    attr = TDataStd_Name()
    if label.FindAttribute(TDataStd_Name.GetID_s(), attr):
        return attr.Get().ToExtString().strip()
    return ""


def load_step(path: str) -> dict:
    """Read a STEP file with its assembly structure and part names.

    Returns {"shape": compound of all leaf parts in tree order,
             "leaves": [{"shape", "name", "path", "pathKeys"}]}  (path = names of parent assemblies).
    The compound's sub-shape order defines face and edge IDs, so every consumer
    (mesh, tools, tree) must load through this function. Raises ValueError for an unreadable file.
    """
    doc = TDocStd_Document(TCollection_ExtendedString("step"))
    reader = STEPCAFControl_Reader()
    reader.SetNameMode(True)
    if reader.ReadFile(path) != IFSelect_RetDone or not reader.Transfer(doc):
        raise ValueError("Could not read STEP file")
    tool = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())

    leaves = []

    def walk(label, loc, parents, keys, key):
        name = _label_name(label)
        if XCAFDoc_ShapeTool.IsAssembly_s(label):
            comps = TDF_LabelSequence()
            XCAFDoc_ShapeTool.GetComponents_s(label, comps)
            for i in range(1, comps.Length() + 1):
                comp = comps.Value(i)
                ref = TDF_Label()
                XCAFDoc_ShapeTool.GetReferredShape_s(comp, ref)
                walk(ref, loc.Multiplied(XCAFDoc_ShapeTool.GetLocation_s(comp)),
                     parents + [name or "Assembly"], keys + [key], f"{key}.{i}")
        else:
            shape = XCAFDoc_ShapeTool.GetShape_s(label)
            if not shape.IsNull():
                # pathKeys[k] uniquely identifies the assembly instance named path[k]
                # (two copies of the same sub-assembly get different keys)
                leaves.append({"shape": shape.Moved(loc), "name": name, "path": parents, "pathKeys": keys})

    free = TDF_LabelSequence()
    tool.GetFreeShapes(free)
    for i in range(1, free.Length() + 1):
        walk(free.Value(i), TopLoc_Location(), [], [], f"r{i}")

    if not leaves:
        raise ValueError("STEP file contains no geometry")
    compound = TopoDS_Compound()
    builder = BRep_Builder()
    builder.MakeCompound(compound)
    for leaf in leaves:
        builder.Add(compound, leaf["shape"])
    return {"shape": compound, "leaves": leaves}
