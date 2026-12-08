"""
fake_lmu.py - Simulateur de Le Mans Ultimate pour tester lmu_live.py sans le jeu.

Crée la mémoire partagée /dev/shm/LMU_Data (Linux uniquement) et y écrit
une fausse voiture qui boucle des tours, avec des temps légèrement différents
à chaque tour.

Utilisation (deux terminaux, dans le dossier du projet) :
  1.  python fake_lmu.py
  2.  python lmu_live.py

Ctrl+C dans le simulateur = la voiture "rentre au garage".
"""

from __future__ import annotations

import ctypes
import math
import mmap
import random
import sys
import time

from pyLMUSharedMemory.lmu_data import LMUConstants, LMUObjectOut

LAP_SECONDS = 30.0      # durée d'un tour simulé (raccourci pour tester vite)
TRACK_LENGTH = 13626.0  # longueur du circuit de la Sarthe (m)
SHM_PATH = f"/dev/shm/{LMUConstants.LMU_SHARED_MEMORY_FILE}"

# Profil de vitesse simplifié : (position dans le tour 0..1, vitesse km/h)
SPEED_PROFILE = [
    (0.00, 250), (0.10, 320), (0.15, 330), (0.18, 110),   # Hunaudières -> chicane
    (0.25, 300), (0.30, 120), (0.38, 310), (0.45, 90),    # 2e chicane -> Mulsanne
    (0.55, 320), (0.62, 110), (0.70, 260), (0.78, 180),   # Indianapolis / Arnage
    (0.88, 290), (0.95, 140), (1.00, 250),                # Porsche curves -> ligne
]
GEAR_SPEEDS = [0, 90, 130, 170, 210, 250, 290, 400]  # vitesse max par rapport


def speed_at(phase: float) -> float:
    for (p0, v0), (p1, v1) in zip(SPEED_PROFILE, SPEED_PROFILE[1:]):
        if p0 <= phase <= p1:
            k = (phase - p0) / (p1 - p0)
            k = (1 - math.cos(k * math.pi)) / 2  # transition douce
            return v0 + (v1 - v0) * k
    return SPEED_PROFILE[-1][1]


def gear_for(speed: float) -> int:
    for g, vmax in enumerate(GEAR_SPEEDS[1:], start=1):
        if speed < vmax:
            return g
    return len(GEAR_SPEEDS) - 1


def main() -> None:
    if sys.platform == "win32":
        print("Ce simulateur est prévu pour Linux (/dev/shm).")
        return

    size = ctypes.sizeof(LMUObjectOut)
    with open(SHM_PATH, "w+b") as f:
        f.write(b"\0" * size)
        f.flush()
        mm = mmap.mmap(f.fileno(), size)

    data = LMUObjectOut.from_buffer(mm)
    tel, sc = data.telemetry, data.scoring
    car = tel.telemInfo[0]
    veh = sc.vehScoringInfo[0]

    tel.activeVehicles = 1
    tel.playerVehicleIdx = 0
    tel.playerHasVehicle = True
    sc.scoringInfo.mNumVehicles = 1
    veh.mIsPlayer = True
    car.mTrackName = b"Circuit de la Sarthe"
    car.mVehicleName = b"Porsche 963 #6"

    print(f"Faux LMU actif ({SHM_PATH}). Lance lmu_live.py. Ctrl+C pour arrêter.")

    start = time.perf_counter()
    lap, lap_start = 1, 0.0
    lap_len = LAP_SECONDS
    fuel = 90.0
    prev_speed = speed_at(0)

    try:
        while True:
            now = time.perf_counter() - start
            if now - lap_start >= lap_len:
                # Fin de tour : temps "réel" mis à l'échelle d'un vrai tour du Mans
                veh.mLastLapTime = 205.0 * lap_len / LAP_SECONDS
                lap += 1
                lap_start = now
                lap_len = LAP_SECONDS * random.uniform(0.98, 1.02)
                print(f"Tour {lap - 1} bouclé")

            phase = (now - lap_start) / lap_len
            ideal = speed_at(phase)
            accel = (ideal - prev_speed) * 100  # km/h par seconde (boucle ~100 Hz)
            prev_speed = ideal
            speed = ideal * random.uniform(0.998, 1.002)  # léger bruit réaliste

            car.mElapsedTime = now
            car.mLapNumber = lap
            car.mLocalVel.z = -speed / 3.6  # LMU : vers l'avant = z négatif
            car.mUnfilteredThrottle = 1.0 if accel > -5 else 0.0
            car.mUnfilteredBrake = min(1.0, -accel / 60) if accel < -5 else 0.0
            car.mUnfilteredSteering = 0.6 * math.sin(phase * 40) if speed < 200 else 0.0
            gear = gear_for(speed)
            car.mGear = gear
            low = GEAR_SPEEDS[gear - 1]
            high = GEAR_SPEEDS[gear]
            car.mEngineRPM = 4500 + 4000 * (speed - low) / (high - low)
            fuel -= 0.0004
            car.mFuel = fuel
            veh.mLapDist = phase * TRACK_LENGTH

            time.sleep(0.01)  # ~100 Hz comme le vrai jeu
    except KeyboardInterrupt:
        tel.playerHasVehicle = False
        print("\nVoiture au garage. Arrêt du faux LMU.")
        time.sleep(0.5)
    finally:
        del data, tel, sc, car, veh
        mm.close()


if __name__ == "__main__":
    main()
