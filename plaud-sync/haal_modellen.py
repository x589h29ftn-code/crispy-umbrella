"""Downloadt de twee kleine modellen voor sprekerherkenning naar modellen/ (46 MB) en controleert ze."""

import hashlib
import io
import tarfile
import urllib.request
from pathlib import Path

BASE = "https://github.com/k2-fsa/sherpa-onnx/releases/download/"
TARGET = Path(__file__).parent / "modellen"
SEGMENTATION = (
    "speaker-segmentation-models/sherpa-onnx-pyannote-segmentation-3-0.tar.bz2",
    "24615ee884c897d9d2ba09bb4d30da6bb1b15e685065962db5b02e76e4996488",
)
VOICES = ("speaker-recongition-models/nemo_en_titanet_small.onnx", "ad4a1802485d8b34c722d2a9d04249662f2ece5d28a7a039063ca22f515a789e")  # spelfout staat zo in de bron


def fetch(name: str, sha256: str) -> bytes:
    with urllib.request.urlopen(BASE + name, timeout=300) as response:
        data = response.read()
    if hashlib.sha256(data).hexdigest() != sha256:
        raise SystemExit(f"{name} is niet het verwachte bestand")
    return data


def main() -> None:
    TARGET.mkdir(exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(fetch(*SEGMENTATION))) as archive:
        for part, name in (("model.onnx", "sprekers-segmentatie.onnx"), ("LICENSE", "LICENSE-segmentatie.txt")):
            source = archive.extractfile(f"sherpa-onnx-pyannote-segmentation-3-0/{part}")
            (TARGET / name).write_bytes(source.read())
    (TARGET / "sprekers-stemmen.onnx").write_bytes(fetch(*VOICES))


if __name__ == "__main__":
    main()
