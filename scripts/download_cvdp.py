"""Download the NVIDIA CVDP v1.1.0 file used here and check its hash."""

import hashlib
from pathlib import Path

from download_dataset import fetch

NAME = "cvdp_v1.1.0_nonagentic_code_generation_no_commercial.jsonl"
URL = ("https://huggingface.co/datasets/nvidia/cvdp-benchmark-dataset/resolve/"
       f"5b807d945f6a99aa645f7e43a64a2115e281b4bf/{NAME}")
SHA256 = "cbcd81295561ebb16e4d857e096f4d9908d042c33aff3b58abf236e868411857"

if __name__ == "__main__":
    body = fetch(URL)
    if hashlib.sha256(body).hexdigest() != SHA256:
        raise SystemExit("The downloaded file does not match the recorded hash.")
    path = Path(__file__).resolve().parents[1] / "data/cvdp" / NAME
    path.write_bytes(body)
    print(path)
