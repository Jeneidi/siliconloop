"""Download the NVIDIA CVDP v1.1.0 files used here and check their hashes. --agent adds the second set (1.3 GB)."""

import hashlib
import json
import subprocess
import sys
from pathlib import Path

from download_dataset import fetch

BASE = "https://huggingface.co/datasets/nvidia/cvdp-benchmark-dataset/resolve/5b807d945f6a99aa645f7e43a64a2115e281b4bf/"
FILES = {"cvdp_v1.1.0_nonagentic_code_generation_no_commercial.jsonl":
         "cbcd81295561ebb16e4d857e096f4d9908d042c33aff3b58abf236e868411857"}
AGENT_FILES = {"cvdp_v1.1.0_agentic_code_generation_no_commercial.jsonl":
               "2007f4311ed731a985a4ed9187479ad2cfc2462bc4013eba0d72a9f35642fdcf",
               "cvdp_v1.1.0_agentic_heavy_code_generation_no_commercial.jsonl":
               "809916fa3248a4b2597b2a2ac364d3450d24936cad0e25bbe1bf0f1243ad1ea7"}


def main() -> None:
    data = Path(__file__).resolve().parents[1] / "data/cvdp"
    agent = "--agent" in sys.argv[1:]
    for name, digest in {**FILES, **(AGENT_FILES if agent else {})}.items():
        body = fetch(BASE + name)
        if hashlib.sha256(body).hexdigest() != digest:
            raise SystemExit("The downloaded file does not match the recorded hash.")
        (data / name).write_bytes(body)
        print(data / name)
    if not agent:
        return
    # Real projects as Git bundles. Each task names a commit, so Git checks the content by its hash.
    wanted = {i for ids in json.loads((data / "split_agent.json").read_text()).values() for i in ids}
    with open(data / list(AGENT_FILES)[1]) as lines:
        repos = sorted({t["context"]["repo"] for t in map(json.loads, lines) if t["id"] in wanted})
    (data / "repos").mkdir(exist_ok=True)
    for repo in repos:
        path = data / "repos" / f"{repo}.bundle"
        if not path.exists():
            part = path.with_suffix(".part")
            subprocess.run(["curl", "-sSfL", "--proto", "=https", "-A", "siliconloop-dataset-downloader", "-o", str(part),
                            f"{BASE}cvdp_v1.1.0_agentic_heavy_code_generation_public/{repo}.bundle"], check=True)
            part.rename(path)
        print(path)


if __name__ == "__main__":
    main()
