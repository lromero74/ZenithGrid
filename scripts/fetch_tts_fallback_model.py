#!/usr/bin/env python3
"""Download the Kokoro ONNX model files for the local TTS fallback (stdlib only).

    python3 scripts/fetch_tts_fallback_model.py [DEST_DIR]

DEST_DIR defaults to backend/tts_models (or $TTS_FALLBACK_MODEL_DIR). Files are
SHA-256 verified and skipped when already correct. ~120 MB total.
"""
import hashlib
import os
import sys
import urllib.request
from pathlib import Path

BASE = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
FILES = {
    "kokoro-v1.0.int8.onnx": "6e742170d309016e5891a994e1ce1559c702a2ccd0075e67ef7157974f6406cb",
    "voices-v1.0.bin": "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d",
}


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def main() -> int:
    default = Path(__file__).resolve().parent.parent / "backend" / "tts_models"
    dest = Path(sys.argv[1] if len(sys.argv) > 1 else os.environ.get("TTS_FALLBACK_MODEL_DIR") or default)
    dest.mkdir(parents=True, exist_ok=True)
    for name, digest in FILES.items():
        target = dest / name
        if target.is_file() and sha256(target) == digest:
            print(f"ok (already present): {target}")
            continue
        tmp = target.with_suffix(target.suffix + ".part")
        print(f"downloading {name} ...")
        urllib.request.urlretrieve(BASE + name, tmp)
        if sha256(tmp) != digest:
            tmp.unlink()
            print(f"CHECKSUM MISMATCH for {name}", file=sys.stderr)
            return 1
        tmp.replace(target)
        print(f"ok: {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
