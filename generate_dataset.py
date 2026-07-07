import os
import sys

import clr
import pandas as pd
from scipy.stats import qmc
from tqdm import tqdm

ROOT = os.path.dirname(os.path.abspath(__file__))
MODEL_PATH = os.path.join(ROOT, "model.dwxmz")
OUTPUT_PATH = os.path.join(ROOT, "gfu_dataset.csv")

COLUMN_TAGS = ("1-K-1", "1-K-2", "1-K-3")
PRODUCT_STREAMS = (
    ("3", "Propane", "pur_C3"),
    ("9", "N-butane", "pur_C4"),
    ("10", "N-pentane", "pur_C5"),
)

LOWER_BOUNDS = [1.5, 1.0, 16.0, 1.5, 1.0, 12.0, 1.5, 1.0, 5.2]
UPPER_BOUNDS = [3.5, 2.5, 24.0, 3.5, 2.5, 18.0, 4.0, 3.0, 7.8]
N_SAMPLES = 300
RANDOM_SEED = 42


def locate_dwsim():
    local = os.environ.get("LOCALAPPDATA", os.path.expanduser(r"~\AppData\Local"))
    candidates = [os.path.join(local, "DWSIM")]
    candidates.extend(
        os.path.join(local, name)
        for name in os.listdir(local)
        if "dwsim" in name.lower()
    )

    for base in candidates:
        if not os.path.isdir(base):
            continue
        for root, _, files in os.walk(base):
            if "DWSIM.Automation.dll" in files:
                return root
    return None


if not os.path.exists(MODEL_PATH):
    sys.exit(1)

dwsim_path = locate_dwsim()
if dwsim_path is None:
    sys.exit(1)

os.environ["PATH"] = dwsim_path + os.pathsep + os.environ["PATH"]
sys.path.append(dwsim_path)

for name in ("DWSIM.Interfaces", "DWSIM.SharedClasses", "DWSIM.Automation"):
    clr.AddReference(os.path.join(dwsim_path, name + ".dll"))

from DWSIM.Automation import Automation3

automation = Automation3()
flowsheet = automation.LoadFlowsheet(MODEL_PATH)
if hasattr(flowsheet, "SupressMessages"):
    flowsheet.SupressMessages = True

columns = [flowsheet.GetFlowsheetSimulationObject(tag) for tag in COLUMN_TAGS]
streams = [
    (flowsheet.GetFlowsheetSimulationObject(tag), compound, label)
    for tag, compound, label in PRODUCT_STREAMS
]

sampler = qmc.LatinHypercube(d=9, seed=RANDOM_SEED)
points = qmc.scale(sampler.random(N_SAMPLES), LOWER_BOUNDS, UPPER_BOUNDS)

dataset = []
for point in tqdm(points):
    try:
        for index, column in enumerate(columns):
            reflux = point[3 * index]
            spec = point[3 * index + 1]
            pressure = point[3 * index + 2]

            column.SetPropertyValue("Condenser_Specification_Value", float(reflux))
            column.SetPropertyValue("Reboiler_Specification_Value", float(spec))
            column.SetPropertyValue("PROP_DC_0", float(pressure) * 1e5)
            column.SetPropertyValue("PROP_DC_1", float(pressure) * 1e5 + 5e4)

        automation.CalculateFlowsheet2(flowsheet)
        if not flowsheet.Solved:
            continue

        heat_duties = []
        for column in columns:
            if not column.Calculated or column.GetAsObject().ErrorMessage:
                heat_duties = None
                break
            heat_duties.append(float(column.GetPropertyValue("PROP_DC_5")))
            heat_duties.append(abs(float(column.GetPropertyValue("PROP_DC_6"))))
        if heat_duties is None:
            continue

        record = {
            "R1": point[0], "S1": point[1], "P1": point[2],
            "R2": point[3], "S2": point[4], "P2": point[5],
            "R3": point[6], "S3": point[7], "P3": point[8],
            "Q_cond1": heat_duties[0], "Q_rebo1": heat_duties[1],
            "Q_cond2": heat_duties[2], "Q_rebo2": heat_duties[3],
            "Q_cond3": heat_duties[4], "Q_rebo3": heat_duties[5],
        }
        for stream, compound, label in streams:
            material = stream.GetAsObject()
            record[label] = float(material.Phases[0].Compounds[compound].MoleFraction)

        dataset.append(record)
    except Exception:
        continue

pd.DataFrame(dataset).to_csv(OUTPUT_PATH, index=False)
