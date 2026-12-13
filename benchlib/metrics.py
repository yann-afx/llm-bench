"""Peak VRAM and RAM measured during a call to the model, and live hardware state."""
from __future__ import annotations

import shutil
import subprocess
import threading
import time
from pathlib import Path

SERVER_NAMES = ("llama-server", "llama-swap")


def vram_used_mb() -> int | None:
    if shutil.which("nvidia-smi") is None:
        return None
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5,
        ).stdout
        return sum(int(x) for x in out.split())
    except (subprocess.SubprocessError, ValueError, OSError):
        return None


def server_rss_mb(field: str = "VmRSS") -> int | None:
    """Sum of the resident memory of the llama-server processes. With field="RssFile":
    only the part mapped from a file (the model, via mmap), which the "used" RAM of
    /proc/meminfo does not count (page cache)."""
    total_kb, found = 0, False
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit():
            continue
        try:
            if (proc / "comm").read_text().strip() not in SERVER_NAMES:
                continue
            for line in (proc / "status").read_text().splitlines():
                if line.startswith(field + ":"):
                    total_kb += int(line.split()[1])
                    found = True
        except (OSError, ValueError, IndexError):
            continue
    return total_kb // 1024 if found else None


class Sampler:
    """Samples VRAM and RAM in the background; used with `with`."""

    def __init__(self, interval: float = 0.5):
        self.interval = interval
        self.peak_vram_mb: int | None = None
        self.peak_ram_mb: int | None = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def _sample(self) -> None:
        for attr, value in (("peak_vram_mb", vram_used_mb()), ("peak_ram_mb", server_rss_mb())):
            if value is not None and (getattr(self, attr) is None or value > getattr(self, attr)):
                setattr(self, attr, value)

    def _loop(self) -> None:
        while not self._stop.is_set():
            self._sample()
            self._stop.wait(self.interval)

    def __enter__(self) -> "Sampler":
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self._stop.set()
        self._thread.join(timeout=5)
        self._sample()


# --- Live hardware state (console display) ------------------------------------

def gpu_state() -> dict | None:
    """Load (%), used and total VRAM (MB), temperature (°C), power (W)."""
    if shutil.which("nvidia-smi") is None:
        return None
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=utilization.gpu,memory.used,memory.total,"
             "temperature.gpu,power.draw", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5,
        ).stdout.splitlines()[0]
        load, used, total, temp, watts = (x.strip() for x in out.split(","))
        number_or_none = lambda x: None if x.startswith("[") else float(x)  # noqa: E731 ([N/A])
        return {"load": number_or_none(load), "vram_mb": number_or_none(used),
                "vram_total_mb": number_or_none(total), "temp": number_or_none(temp),
                "watts": number_or_none(watts)}
    except (subprocess.SubprocessError, ValueError, OSError, IndexError):
        return None


def memory() -> dict | None:
    """Used and total RAM, used swap (MB), from /proc/meminfo."""
    try:
        info = {l.split(":")[0]: int(l.split()[1]) // 1024
                for l in Path("/proc/meminfo").read_text().splitlines()}
        return {"ram_mb": info["MemTotal"] - info["MemAvailable"], "ram_total_mb": info["MemTotal"],
                "swap_mb": info["SwapTotal"] - info["SwapFree"]}
    except (OSError, KeyError, ValueError, IndexError):
        return None


class CpuLoad:
    """CPU load (%) between two calls, from /proc/stat."""

    def __init__(self):
        self._before = self._read()

    @staticmethod
    def _read() -> tuple[int, int] | None:
        try:
            values = [int(v) for v in Path("/proc/stat").read_text().split("\n")[0].split()[1:]]
            return sum(values), values[3] + values[4]   # total, idle (idle + iowait)
        except (OSError, ValueError, IndexError):
            return None

    def measure(self) -> float | None:
        now = self._read()
        if now is None or self._before is None:
            return None
        total, idle = (a - b for a, b in zip(now, self._before))
        self._before = now
        return 100 * (total - idle) / total if total > 0 else None


def temp_cpu() -> float | None:
    """CPU temperature (°C): "Package id 0" of coretemp (Intel), else Tctl of k10temp (AMD),
    else the first sensor of these drivers."""
    for h in sorted(Path("/sys/class/hwmon").glob("hwmon*")):
        try:
            if (h / "name").read_text().strip() not in ("coretemp", "k10temp", "zenpower"):
                continue
            sensors = sorted(h.glob("temp*_input"))
            for c in sensors:
                label = c.with_name(c.name.replace("_input", "_label"))
                if label.exists() and label.read_text().strip() in ("Package id 0",
                                                                            "Tctl", "Tdie"):
                    return int(c.read_text()) / 1000
            if sensors:
                return int(sensors[0].read_text()) / 1000
        except (OSError, ValueError):
            continue
    return None


class CPUPower:
    """CPU power (W) between two calls, from the RAPL energy counter of the "package"
    domain (/sys/class/powercap/intel-rapl:N/energy_uj). This file is readable by root only
    by default: None until it is made readable (udev rule)."""

    def __init__(self):
        self.domains = []
        for d in sorted(Path("/sys/class/powercap").glob("intel-rapl:*")):
            try:
                if d.name.count(":") == 1 and (d / "name").read_text().startswith("package"):
                    self.domains.append((d / "energy_uj",
                                          int((d / "max_energy_range_uj").read_text())))
            except (OSError, ValueError):
                continue
        self._before = self._read()

    def _read(self) -> tuple[float, list[int]] | None:
        try:
            return time.monotonic(), [int(f.read_text()) for f, _ in self.domains]
        except (OSError, ValueError):
            return None

    def measure(self) -> float | None:
        now = self._read()
        before, self._before = self._before, now
        if not self.domains or now is None or before is None:
            return None
        dt = now[0] - before[0]
        if dt <= 0:
            return None
        energy = sum((b - a) % span for a, b, (_, span)
                      in zip(before[1], now[1], self.domains))   # %: the counter wrapped around
        return energy / 1e6 / dt


def physical_disks() -> list[tuple[str, str]]:
    """(device, label) of whole disks: NVMe, SSD or HDD (rotational). A duplicate label
    takes the device name ("SSD sdc")."""
    found = []
    for b in sorted(Path("/sys/block").iterdir()):
        if not (b / "device").exists() or b.name.startswith(("loop", "ram", "zram", "sr")):
            continue
        try:
            rotational = (b / "queue" / "rotational").read_text().strip() == "1"
        except OSError:
            rotational = False
        found.append((b.name, "NVMe" if b.name.startswith("nvme") else
                        "HDD" if rotational else "SSD"))
    rank = {"NVMe": 0, "SSD": 1, "HDD": 2}
    found.sort(key=lambda x: (rank[x[1]], x[0]))
    nb = {}
    for _, e in found:
        nb[e] = nb.get(e, 0) + 1
    return [(d, e if nb[e] == 1 else f"{e} {d}") for d, e in found]


class DiskThroughput:
    """Read and write throughput (MB/s) of each disk between two calls, from
    /proc/diskstats (512-byte sectors)."""

    def __init__(self):
        self.disks = physical_disks()
        self._before = self._read()

    def _read(self) -> tuple[float, dict[str, tuple[int, int]]]:
        wanted = {d for d, _ in self.disks}
        counters = {}
        try:
            for line in Path("/proc/diskstats").read_text().splitlines():
                c = line.split()
                if len(c) > 9 and c[2] in wanted:
                    counters[c[2]] = (int(c[5]), int(c[9]))
        except (OSError, ValueError):
            pass
        return time.monotonic(), counters

    def measure(self) -> list[dict]:
        """[{"name": "NVMe", "read": MB/s, "write": MB/s}, ...] in the order of the disks."""
        t, now = self._read()
        t0, before = self._before
        self._before = (t, now)
        dt = t - t0
        result = []
        for d, name in self.disks:
            if d in now and d in before and dt > 0:
                (l1, e1), (l0, e0) = now[d], before[d]
                result.append({"name": name, "read": (l1 - l0) * 512 / 1e6 / dt,
                               "write": (e1 - e0) * 512 / 1e6 / dt})
            else:
                result.append({"name": name, "read": None, "write": None})
        return result


class Hardware:
    """Background measurement (once per second): GPU, RAM, swap, CPU and its temperature,
    disk throughput, model in RAM."""

    def __init__(self, interval: float = 1.0):
        self.interval = interval
        self.state: dict = {}
        self._cpu = CpuLoad()
        self._disks = DiskThroughput()
        self._power = CPUPower()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def _loop(self) -> None:
        while not self._stop.wait(self.interval):
            state = {"gpu": gpu_state(), "mem": memory(), "cpu": self._cpu.measure(),
                    "cpu_temp": temp_cpu(), "cpu_watts": self._power.measure(),
                    "disks": self._disks.measure(),
                    "model_mb": server_rss_mb("RssFile")}
            self.state = state   # replaced as one block: safe to read from the display

    def begin(self) -> "Hardware":
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=5)
