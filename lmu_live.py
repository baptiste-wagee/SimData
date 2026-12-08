"""
lmu_live.py - Premier collecteur de télémétrie pour Le Mans Ultimate.

- Lit la mémoire partagée native de LMU (LMU_Data)
- Affiche en direct : vitesse, rapport, régime, gaz, frein, volant
- Enregistre chaque tour dans un CSV : sessions/<date>_<circuit>_<voiture>/lap_XXX.csv

Prérequis :
  1. Dans LMU : Settings > Gameplay > Enable Plugins = ON, puis redémarrer le jeu.
  2. À côté de ce fichier, cloner la lib (MIT, aucune dépendance) :
       git clone https://github.com/TinyPedal/pyLMUSharedMemory.git
  3. Lancer :  python lmu_live.py
"""

from __future__ import annotations

import csv
import ctypes
import math
import mmap
import sys
import time
from dataclasses import dataclass, asdict, fields
from datetime import datetime
from pathlib import Path

from pyLMUSharedMemory.lmu_data import LMUConstants, LMUObjectOut

POLL_HZ = 60  # fréquence de lecture (LMU publie la télémétrie à ~100 Hz)
OUTPUT_DIR = Path(__file__).parent / "sessions"


# ---------------------------------------------------------------------------
# Modèle commun : c'est ce format que tous les futurs adaptateurs
# (ACC, AC, F1, iRacing...) devront produire.
# ---------------------------------------------------------------------------
@dataclass
class TelemetryFrame:
    time: float        # temps de session (s)
    lap: int           # numéro du tour en cours
    lap_dist: float    # distance parcourue dans le tour (m)
    speed_kmh: float
    throttle: float    # 0..1
    brake: float       # 0..1
    steering: float    # -1 (gauche) .. 1 (droite)
    gear: int          # -1 = R, 0 = N
    rpm: float
    fuel: float        # litres


@dataclass
class SessionInfo:
    track: str
    car: str
    last_lap_time: float  # dernier tour bouclé (s), <= 0 si aucun


# ---------------------------------------------------------------------------
# Adaptateur LMU
# ---------------------------------------------------------------------------
def _open_shared_memory(name: str, size: int) -> mmap.mmap:
    if sys.platform == "win32":
        return mmap.mmap(-1, size, name)
    # Linux (Proton) : la mémoire partagée est exposée dans /dev/shm
    with open(f"/dev/shm/{name}", "r+b") as f:
        return mmap.mmap(f.fileno(), size)


def _text(raw: bytes) -> str:
    return raw.split(b"\0", 1)[0].decode("utf-8", errors="replace").strip()


class LMUSource:
    def __init__(self) -> None:
        self._mm = _open_shared_memory(
            LMUConstants.LMU_SHARED_MEMORY_FILE, ctypes.sizeof(LMUObjectOut)
        )

    def _snapshot(self) -> LMUObjectOut:
        # Copie instantanée pour éviter de lire pendant que le jeu écrit
        return LMUObjectOut.from_buffer_copy(self._mm)

    def read(self) -> tuple[SessionInfo, TelemetryFrame] | None:
        data = self._snapshot()
        tel = data.telemetry
        if not tel.playerHasVehicle:
            return None

        t = tel.telemInfo[tel.playerVehicleIdx]

        # Distance dans le tour + dernier temps : données "scoring" (≈ 5 Hz)
        lap_dist, last_lap = 0.0, -1.0
        scoring = data.scoring
        for i in range(scoring.scoringInfo.mNumVehicles):
            veh = scoring.vehScoringInfo[i]
            if veh.mIsPlayer:
                lap_dist, last_lap = veh.mLapDist, veh.mLastLapTime
                break

        v = t.mLocalVel
        speed = math.sqrt(v.x * v.x + v.y * v.y + v.z * v.z) * 3.6

        frame = TelemetryFrame(
            time=t.mElapsedTime,
            lap=t.mLapNumber,
            lap_dist=lap_dist,
            speed_kmh=speed,
            throttle=t.mUnfilteredThrottle,
            brake=t.mUnfilteredBrake,
            steering=t.mUnfilteredSteering,
            gear=t.mGear,
            rpm=t.mEngineRPM,
            fuel=t.mFuel,
        )
        info = SessionInfo(
            track=_text(t.mTrackName), car=_text(t.mVehicleName), last_lap_time=last_lap
        )
        return info, frame

    def close(self) -> None:
        self._mm.close()


# ---------------------------------------------------------------------------
# Enregistrement tour par tour
# ---------------------------------------------------------------------------
def _safe(name: str) -> str:
    return "".join(c if c.isalnum() or c in "-_" else "_" for c in name)[:40] or "inconnu"


class LapRecorder:
    COLUMNS = [f.name for f in fields(TelemetryFrame)]

    def __init__(self, info: SessionInfo) -> None:
        stamp = datetime.now().strftime("%Y-%m-%d_%H-%M")
        self.folder = OUTPUT_DIR / f"{stamp}_{_safe(info.track)}_{_safe(info.car)}"
        self.folder.mkdir(parents=True, exist_ok=True)
        self._file = None
        self._writer = None
        self.lap = None

    def write(self, frame: TelemetryFrame) -> bool:
        """Écrit une frame. Renvoie True si un nouveau tour vient de commencer."""
        new_lap = frame.lap != self.lap
        if new_lap:
            self._close_file()
            self.lap = frame.lap
            path = self.folder / f"lap_{frame.lap:03d}.csv"
            self._file = open(path, "w", newline="", encoding="utf-8")
            self._writer = csv.DictWriter(self._file, fieldnames=self.COLUMNS)
            self._writer.writeheader()
        self._writer.writerow({k: round(v, 4) if isinstance(v, float) else v
                               for k, v in asdict(frame).items()})
        return new_lap

    def _close_file(self) -> None:
        if self._file:
            self._file.close()
            self._file = None

    def close(self) -> None:
        self._close_file()


# ---------------------------------------------------------------------------
# Affichage console
# ---------------------------------------------------------------------------
def _bar(value: float, width: int = 10) -> str:
    n = max(0, min(width, round(value * width)))
    return "█" * n + "·" * (width - n)


def _gear(g: int) -> str:
    return "R" if g < 0 else "N" if g == 0 else str(g)


def _fmt_lap(seconds: float) -> str:
    if seconds <= 0:
        return "--:--.---"
    m, s = divmod(seconds, 60)
    return f"{int(m)}:{s:06.3f}"


def main() -> None:
    print("En attente de Le Mans Ultimate… Ctrl+C pour quitter.")
    source = None
    while source is None:
        try:
            source = LMUSource()
        except OSError:
            # Jeu pas encore lancé (ou mémoire partagée pas exposée) : on réessaie
            try:
                time.sleep(2)
            except KeyboardInterrupt:
                print("\nArrêt.")
                return

    print("Jeu détecté ! En attente du pilote en piste…")
    recorder: LapRecorder | None = None
    last_lap_shown = -1.0
    period = 1.0 / POLL_HZ

    try:
        while True:
            start = time.perf_counter()
            result = source.read()

            if result is None:
                if recorder:
                    recorder.close()
                    recorder = None
                    print("\nSortie de piste / garage. En attente…")
            else:
                info, frame = result
                if recorder is None:
                    recorder = LapRecorder(info)
                    last_lap_shown = info.last_lap_time  # ignore l'ancien temps
                    print(f"\nSession : {info.track} — {info.car}")
                    print(f"Enregistrement dans : {recorder.folder}\n")

                recorder.write(frame)
                if info.last_lap_time > 0 and info.last_lap_time != last_lap_shown:
                    last_lap_shown = info.last_lap_time
                    print(f"\n  Tour {frame.lap - 1} terminé : {_fmt_lap(info.last_lap_time)}")

                print(
                    f"\rTour {frame.lap:>2} | {frame.speed_kmh:6.1f} km/h | "
                    f"{_gear(frame.gear):>1} | {frame.rpm:6.0f} tr/min | "
                    f"Gaz {_bar(frame.throttle)} | Frein {_bar(frame.brake)} | "
                    f"Volant {frame.steering:+.2f}   ",
                    end="",
                    flush=True,
                )

            elapsed = time.perf_counter() - start
            time.sleep(max(0.0, period - elapsed))
    except KeyboardInterrupt:
        print("\nArrêt.")
    finally:
        if recorder:
            recorder.close()
        source.close()


if __name__ == "__main__":
    main()
