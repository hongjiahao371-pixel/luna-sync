"""Fetch and verify the two offline models while building the Docker image."""

import hashlib
from http.client import HTTPException
import os
from pathlib import Path
import shutil
import time
from urllib.request import urlopen


# Systran/faster-whisper-base. Keep the local tokenizer so WhisperModel never
# needs to download it when the NAS is offline.
REVISION = 'ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66'
WHISPER = {
    'config.json': '56a6d8110d311f19c8f0471e562832c7527f146b567275bfca59fcf7c184da9a',
    'tokenizer.json': 'fb7b63191e9bb045082c79fd742a3106a12c99513ab30df4a0d47fa6cb6fd0ab',
    'vocabulary.txt': '34ce3fe1c5041027b3f8d42912270993f986dbc4bb34cf27f951e34a1e453913',
    'model.bin': 'd01c3014881c9c6f3133c182f3d2887eb6ca1c789a7538c5c007196857a0a6a9',
}


def fetch(url, target, expected):
    target.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(3):
        try:
            with urlopen(url, timeout=90) as response, target.open('wb') as out:
                shutil.copyfileobj(response, out, length=1 << 20)
            with target.open('rb') as source:
                digest = hashlib.file_digest(source, 'sha256').hexdigest()
            if digest != expected:
                raise OSError(f'SHA-256 mismatch for {target.name}: {digest}')
            print(f'Verified {target.name} ({target.stat().st_size} bytes)', flush=True)
            return
        except (OSError, HTTPException):
            target.unlink(missing_ok=True)
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)


def main():
    origin = os.environ.get('WHISPER_MODEL_ORIGIN', 'https://huggingface.co').rstrip('/')
    root = Path('/opt/whisper-models/faster-whisper-base')
    for name, digest in WHISPER.items():
        fetch(f'{origin}/Systran/faster-whisper-base/resolve/{REVISION}/{name}?download=true',
              root / name, digest)
    fetch('https://github.com/PeterL1n/RobustVideoMatting/releases/download/v1.0.0/rvm_mobilenetv3_fp32.onnx',
          Path('/opt/cutout-models/rvm-mobilenetv3.onnx'),
          '88d4531297118f595bf2fd60f6f566aec2e559393802d1f436c380f0cbbd2828')


if __name__ == '__main__':
    main()
