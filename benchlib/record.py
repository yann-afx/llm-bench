"""Record of the machine and the server at the time of a run.

Attached to each result (key "record") to compare runs from one GPU to another and from
one setting to another: GPU, VRAM, driver, and the exact server command launched by
llama-swap for this model (--n-cpu-moe, -c, Strata options...).

Results without a record date from before 2026-12-11 19:58: RTX 3060 Ti 8 GB (see
GPU_BEFORE and result_gpu).
"""
from __future__ import annotations

import json
import subprocess
import urllib.request
from pathlib import Path

GPU_BEFORE = "NVIDIA GeForce RTX 3060 Ti (8 GB, until 2026-12-11 19:58)"
CUTOVER = "20261211-1958"   # timestamp prefix of the results files


def _gpu() -> dict:
    try:
        output = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total,driver_version",
             "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=10).stdout
        name, vram, driving = [x.strip() for x in output.splitlines()[0].split(",")]
        return {"gpu": name, "vram_mb": int(vram), "driver": driving}
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return {}


def _server(base_url: str, model: str) -> str | None:
    """Server command of this model, from llama-swap's /running."""
    root = base_url.rstrip("/").removesuffix("/v1")
    try:
        with urllib.request.urlopen(f"{root}/running", timeout=5) as r:
            for m in json.loads(r.read()).get("running", []):
                if m.get("model") == model:
                    return " ".join(str(m.get("cmd", "")).split())
    except (OSError, ValueError):
        pass
    return None


def _strata_config(command: str | None) -> dict | None:
    """For Strata, the command only names its config: its content (engine args) is attached."""
    words = (command or "").split()
    if "--config" not in words:
        return None
    try:
        return json.loads(Path(words[words.index("--config") + 1]).expanduser().read_text())
    except (OSError, ValueError, IndexError):
        return None


def record(base_url: str, model: str) -> dict:
    command = _server(base_url, model)
    r = {**_gpu(), "server": command}
    if (config := _strata_config(command)) is not None:
        r["strata_config"] = config
    return r


def result_gpu(path: Path, record: dict) -> str:
    """GPU of a result: from its record if it has one, else deduced from the file's date."""
    if record.get("record", {}).get("gpu"):
        return record["record"]["gpu"]
    return GPU_BEFORE if path.stem[:13] < CUTOVER else "unknown"
