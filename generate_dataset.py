import multiprocessing as mp
import os
import sys
from dataclasses import dataclass

import numpy as np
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
INPUT_NAMES = ("R1", "S1", "P1", "R2", "S2", "P2", "R3", "S3", "P3")

LOWER_BOUNDS = [1.5, 1.0, 16.0, 1.5, 1.0, 12.0, 1.5, 1.0, 5.2]
UPPER_BOUNDS = [3.5, 2.5, 24.0, 3.5, 2.5, 18.0, 4.0, 3.0, 7.8]
N_SAMPLES = 300
RANDOM_SEED = 42
N_WORKERS = 0
CHUNKS_PER_WORKER = 4

DWSIM_DLLS = ("DWSIM.Interfaces", "DWSIM.SharedClasses", "DWSIM.Automation")

_worker: "WorkerContext | None" = None


@dataclass
class WorkerContext:
    automation: object
    flowsheet: object
    columns: list
    streams: list


def locate_dwsim() -> str | None:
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


def worker_count() -> int:
    if N_WORKERS > 0:
        return N_WORKERS
    return max(1, min(mp.cpu_count() - 1, 6))


def sample_points(n: int, seed: int) -> np.ndarray:
    sampler = qmc.LatinHypercube(d=len(LOWER_BOUNDS), seed=seed)
    return qmc.scale(sampler.random(n), LOWER_BOUNDS, UPPER_BOUNDS)


def split_chunks(points: np.ndarray, n_chunks: int) -> list[np.ndarray]:
    n_chunks = min(n_chunks, len(points))
    return [chunk for chunk in np.array_split(points, n_chunks) if len(chunk)]


def load_worker(dwsim_path: str, model_path: str) -> WorkerContext:
    import clr

    os.environ["PATH"] = dwsim_path + os.pathsep + os.environ.get("PATH", "")
    if dwsim_path not in sys.path:
        sys.path.append(dwsim_path)

    for name in DWSIM_DLLS:
        clr.AddReference(os.path.join(dwsim_path, f"{name}.dll"))

    from DWSIM.Automation import Automation3

    automation = Automation3()
    flowsheet = automation.LoadFlowsheet(model_path)
    if hasattr(flowsheet, "SupressMessages"):
        flowsheet.SupressMessages = True

    columns = [flowsheet.GetFlowsheetSimulationObject(tag) for tag in COLUMN_TAGS]
    streams = [
        (flowsheet.GetFlowsheetSimulationObject(tag), compound, label)
        for tag, compound, label in PRODUCT_STREAMS
    ]
    return WorkerContext(automation, flowsheet, columns, streams)


def init_worker(dwsim_path: str, model_path: str) -> None:
    global _worker
    _worker = load_worker(dwsim_path, model_path)


def set_column_params(column, reflux: float, spec: float, pressure: float) -> None:
    pressure_pa = float(pressure) * 1e5
    column.SetPropertyValue("Condenser_Specification_Value", float(reflux))
    column.SetPropertyValue("Reboiler_Specification_Value", float(spec))
    column.SetPropertyValue("PROP_DC_0", pressure_pa)
    column.SetPropertyValue("PROP_DC_1", pressure_pa + 5e4)


def read_heat_duties(columns) -> list[float] | None:
    duties = []
    for column in columns:
        if not column.Calculated or column.GetAsObject().ErrorMessage:
            return None
        duties.append(float(column.GetPropertyValue("PROP_DC_5")))
        duties.append(abs(float(column.GetPropertyValue("PROP_DC_6"))))
    return duties


def build_record(point, heat_duties: list[float], streams) -> dict:
    record = dict(zip(INPUT_NAMES, point))
    record.update({
        "Q_cond1": heat_duties[0], "Q_rebo1": heat_duties[1],
        "Q_cond2": heat_duties[2], "Q_rebo2": heat_duties[3],
        "Q_cond3": heat_duties[4], "Q_rebo3": heat_duties[5],
    })
    for stream, compound, label in streams:
        material = stream.GetAsObject()
        record[label] = float(material.Phases[0].Compounds[compound].MoleFraction)
    return record


def simulate(point) -> dict | None:
    ctx = _worker
    for index, column in enumerate(ctx.columns):
        set_column_params(
            column,
            point[3 * index],
            point[3 * index + 1],
            point[3 * index + 2],
        )

    ctx.automation.CalculateFlowsheet2(ctx.flowsheet)
    if not ctx.flowsheet.Solved:
        return None

    heat_duties = read_heat_duties(ctx.columns)
    if heat_duties is None:
        return None

    return build_record(point, heat_duties, ctx.streams)


def process_chunk(points: np.ndarray) -> list[dict]:
    records = []
    for point in points:
        try:
            record = simulate(point)
            if record is not None:
                records.append(record)
        except Exception:
            continue
    return records


def main() -> None:
    dwsim_path = locate_dwsim()
    workers = worker_count()
    points = sample_points(N_SAMPLES, RANDOM_SEED)
    chunks = split_chunks(points, workers * CHUNKS_PER_WORKER)

    dataset: list[dict] = []
    with mp.Pool(workers, initializer=init_worker, initargs=(dwsim_path, MODEL_PATH)) as pool:
        for chunk_records in tqdm(pool.imap_unordered(process_chunk, chunks), total=len(chunks)):
            dataset.extend(chunk_records)

    pd.DataFrame(dataset).to_csv(OUTPUT_PATH, index=False)
    print(f"Готово: {len(dataset)}/{N_SAMPLES} точек, воркеров: {workers}")


if __name__ == "__main__":
    main()
