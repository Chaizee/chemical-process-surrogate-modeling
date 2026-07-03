import os
import sys
import clr
import pandas as pd
from scipy.stats import qmc
from tqdm import tqdm

local = os.environ.get("LOCALAPPDATA", os.path.expanduser(r"~\AppData\Local"))
dwsim_path = None

for root, _, files in os.walk(os.path.join(local, "DWSIM")):
    if "DWSIM.Automation.dll" in files:
        dwsim_path = root
        break

if dwsim_path is None:
    for folder in os.listdir(local):
        if "dwsim" not in folder.lower():
            continue
        for root, _, files in os.walk(os.path.join(local, folder)):
            if "DWSIM.Automation.dll" in files:
                dwsim_path = root
                break
        if dwsim_path:
            break

if dwsim_path is None:
    sys.exit(1)

os.environ["PATH"] = dwsim_path + os.pathsep + os.environ["PATH"]
sys.path.append(dwsim_path)

for dll in ("DWSIM.Interfaces", "DWSIM.SharedClasses", "DWSIM.Automation"):
    clr.AddReference(os.path.join(dwsim_path, dll + ".dll"))

from DWSIM.Automation import Automation3

here = os.path.dirname(os.path.abspath(__file__))
sim = os.path.join(here, "model.dwxmz")
if not os.path.exists(sim):
    sys.exit(1)

auto = Automation3()
fs = auto.LoadFlowsheet(sim)

columns = ("1-K-1", "1-K-2", "1-K-3")
products = (("3", "Propane"), ("9", "N-butane"), ("10", "N-pentane"))
lo = [1.5, 1.0, 16.0, 1.5, 1.0, 12.0, 1.5, 1.0, 5.2]
hi = [3.5, 2.5, 24.0, 3.5, 2.5, 18.0, 4.0, 3.0, 7.8]
n = 300

samples = qmc.scale(qmc.LatinHypercube(d=9, seed=42).random(n), lo, hi)
rows = []

for x in tqdm(samples):
    try:
        for j, tag in enumerate(columns):
            col = fs.GetFlowsheetSimulationObject(tag)
            r, s, p = x[3 * j], x[3 * j + 1], x[3 * j + 2]
            col.SetPropertyValue("Condenser_Specification_Value", float(r))
            col.SetPropertyValue("Reboiler_Specification_Value", float(s))
            col.SetPropertyValue("PROP_DC_0", float(p) * 1e5)
            col.SetPropertyValue("PROP_DC_1", float(p) * 1e5 + 5e4)

        auto.CalculateFlowsheet2(fs)
        if not fs.Solved:
            continue

        heats = []
        for tag in columns:
            col = fs.GetFlowsheetSimulationObject(tag)
            if not col.Calculated or col.GetAsObject().ErrorMessage:
                heats = None
                break
            heats.append(float(col.GetPropertyValue("PROP_DC_5")))
            heats.append(abs(float(col.GetPropertyValue("PROP_DC_6"))))

        if heats is None:
            continue

        pur = []
        for tag, comp in products:
            stream = fs.GetFlowsheetSimulationObject(tag).GetAsObject()
            pur.append(float(stream.Phases[0].Compounds[comp].MoleFraction))

        rows.append({
            "R1": x[0], "S1": x[1], "P1": x[2],
            "R2": x[3], "S2": x[4], "P2": x[5],
            "R3": x[6], "S3": x[7], "P3": x[8],
            "pur_C3": pur[0], "pur_C4": pur[1], "pur_C5": pur[2],
            "Q_cond1": heats[0], "Q_rebo1": heats[1],
            "Q_cond2": heats[2], "Q_rebo2": heats[3],
            "Q_cond3": heats[4], "Q_rebo3": heats[5],
        })
    except Exception:
        pass

pd.DataFrame(rows).to_csv(os.path.join(here, "gfu_dataset.csv"), index=False)
