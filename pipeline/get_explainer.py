"""Download the small language model that words the explanations (2.6 GB, needed once).

    python -m pipeline.get_explainer            download it into models/explainer/ and check it
    python -m pipeline.get_explainer --check    only check a file that is already there (no internet)

The model is Gemma 4 E2B by Google (Apache 2.0 licence), in the compressed form published by Unsloth. Two public places
serve the same file, and the second is tried when the first is blocked or fails. Whatever the source, the file is only
kept if its SHA-256 is the one below: that is the exact file measured in training/RESULTS.md.

A computer without internet: copy the .gguf file into models/explainer/ from another one, then run --check.
An interrupted download carries on where it stopped.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
FOLDER = ROOT / "models" / "explainer"
NAME = "Gemma 4 E2B"
FILE = "gemma-4-E2B-it-qat-UD-Q4_K_XL.gguf"
SIZE = 2_620_370_976
SHA256 = "e531007218dfab990486a5de7676a6932d6ea8dea233d1f698d7c21cf8a16889"
HUGGING_FACE = f"https://huggingface.co/unsloth/gemma-4-e2b-it-qat-GGUF/resolve/main/{FILE}"
DOCKER_TOKEN = "https://auth.docker.io/token?service=registry.docker.io&scope=repository:ai/gemma4:pull"
DOCKER_HUB = f"https://registry-1.docker.io/v2/ai/gemma4/blobs/sha256:{SHA256}"


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while block := f.read(1 << 22):
            h.update(block)
    return h.hexdigest()


def fetch(client: httpx.Client, url: str, part: Path, headers: dict):
    """Append to `part` until it is complete."""
    have = part.stat().st_size if part.exists() else 0
    if have >= SIZE:
        return
    with client.stream("GET", url, headers={**headers, "Range": f"bytes={have}-"} if have else headers) as r:
        r.raise_for_status()
        if have and r.status_code != 206:           # this server cannot continue: start again
            have = 0
        t, shown = time.time(), 0.0
        with open(part, "ab" if have else "wb") as f:
            for block in r.iter_bytes(1 << 20):
                f.write(block)
                have += len(block)
                if time.time() - shown > 1:
                    shown = time.time()
                    print(f"\r  {have / 1e9:.2f} of {SIZE / 1e9:.2f} GB", end="", flush=True)
        print(f"\r  {have / 1e9:.2f} of {SIZE / 1e9:.2f} GB in {time.time() - t:.0f} s")


def download(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    part = folder / (FILE + ".part")
    with httpx.Client(follow_redirects=True, timeout=httpx.Timeout(30, read=120)) as client:
        for place, url in (("Hugging Face", HUGGING_FACE), ("Docker Hub", DOCKER_HUB)):
            print(f"Downloading {FILE} from {place}")
            try:
                headers = {}
                if url == DOCKER_HUB:
                    headers = {"Authorization": "Bearer " + client.get(DOCKER_TOKEN).raise_for_status().json()["token"]}
                fetch(client, url, part, headers)
                if sha256(part) == SHA256:
                    part.replace(folder / FILE)
                    return folder / FILE
                print("  this is not the expected file (checksum differs); it is not used")
                part.unlink()
            except (httpx.HTTPError, KeyError, ValueError) as e:
                print(f"  failed: {type(e).__name__}: {e}")
    raise SystemExit("The model could not be downloaded. LinkGuard works without it: the rules write the explanations.")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--folder", default=str(FOLDER))
    ap.add_argument("--check", action="store_true", help="check the file that is there, download nothing")
    a = ap.parse_args(argv)
    folder = Path(a.folder)
    target = folder / FILE
    if target.exists():
        print(f"Checking {target}")
        if sha256(target) != SHA256:
            print("This is NOT the expected file (checksum differs). Delete it and download it again.")
            return 1
    elif a.check:
        print(f"No {FILE} in {folder}")
        return 1
    else:
        download(folder)
    cfg = folder / "linkguard.json"
    if not cfg.exists():
        cfg.write_text(json.dumps({"name": NAME}, indent=1), encoding="utf-8")
    print(f"{NAME} is ready in {folder}")
    import importlib.util
    if importlib.util.find_spec("llama_cpp") is None:
        print("One step left, the library that runs it:  pip install -r requirements-llm.txt")
    return 0


if __name__ == "__main__":
    sys.exit(main())
