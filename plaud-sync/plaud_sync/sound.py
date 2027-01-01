"""Maakt zachte stemmen harder, zodat het spraakmodel iemand die verder weg zit ook verstaat."""

from __future__ import annotations

import numpy as np

WINDOW = 8000  # een halve seconde bij 16 kHz
TARGET = 0.08  # gewenst gemiddeld niveau van spraak
MAX_GAIN = 12.0


def level(samples: np.ndarray) -> np.ndarray:
    """Brengt elk stuk spraak naar ongeveer hetzelfde niveau. Harde stukken en stilte blijven zoals ze zijn."""
    count = len(samples) // WINDOW
    if count < 4:
        return samples
    blocks = samples[: count * WINDOW].reshape(count, WINDOW)
    loudness = np.sqrt(np.mean(blocks**2, axis=1)) + 1e-9
    noise = np.percentile(loudness, 10)
    speech = loudness > max(3 * noise, 0.0015)  # alleen wat duidelijk boven de ruis uitkomt
    if not speech.any():
        return samples
    # De versterking vloeit over in het stuk ernaast; is dat een harde stem, dan mag die niet vervormen.
    padded = np.pad(loudness, 1, mode="edge")
    loudest = np.maximum(np.maximum(padded[:-2], padded[2:]), loudness)
    gain = np.where(speech, np.clip(np.minimum(TARGET / loudness, 0.2 / loudest), 1, MAX_GAIN), 1)
    centers = np.arange(count) * WINDOW + WINDOW / 2
    result = np.empty_like(samples)
    for start in range(0, len(samples), 16000 * 60):  # per minuut, zodat lange opnames weinig geheugen kosten
        part = samples[start : start + 16000 * 60]
        curve = np.interp(np.arange(start, start + len(part)), centers, gain)
        result[start : start + len(part)] = np.clip(part * curve, -1, 1)
    return result
