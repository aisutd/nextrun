"""Download the NextRun model weights from the GitHub release into backend/weights/.

    python backend/scripts/download_weights.py

Uses only the Python standard library, so it runs before anything is installed. Files that are already there
with the right checksum are skipped; a partial or corrupt download is fetched again.
"""
from __future__ import annotations

import hashlib
import sys
import urllib.request
from pathlib import Path

RELEASE = "https://github.com/aisutd/nextrun/releases/download/weights-v1"
WEIGHTS = Path(__file__).resolve().parents[1] / "weights"

# (path under backend/weights, sha256)
FILES = [
    ("players/yolo26m-pose.pt", "2fbf16367022256a226035695c5c389384c6706e8bb8ab8fcd0e7976f05443c4"),
    ("ball_hoop/ball_pseudo.pt", "24f9c594e6c5172e9b89023cbec73a1c138d60500d01a33b4c3078505dab2ae5"),
    ("court/court_synth.pt", "2c5770979ece70379faed4571f49690aaacb392c80839e2aeb322b5c901fac2e"),
    ("reid/osnet_x1_0_msmt17.pt", "b7d73dc67c016fd044e4027ff856019496392a7aca8fa0ed56d862a1632c1cf2"),
]


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def download(url: str, dest: Path) -> None:
    tmp = dest.with_suffix(dest.suffix + ".part")
    with urllib.request.urlopen(url) as r, open(tmp, "wb") as out:
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        while chunk := r.read(1 << 20):
            out.write(chunk)
            done += len(chunk)
            if total:
                print(f"\r  {done / 1e6:5.1f} / {total / 1e6:.1f} MB", end="", flush=True)
    print()
    tmp.replace(dest)


def main() -> int:
    failed = []
    for rel, digest in FILES:
        dest = WEIGHTS / rel
        if dest.exists() and sha256(dest) == digest:
            print(f"ok       {rel}")
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        print(f"download {rel}")
        try:
            download(f"{RELEASE}/{dest.name}", dest)
        except OSError as e:
            print(f"  failed: {e}")
            failed.append(rel)
            continue
        if sha256(dest) != digest:
            print("  checksum does not match; delete the file and run this again")
            failed.append(rel)
    if failed:
        print(f"\n{len(failed)} file(s) missing: {', '.join(failed)}")
        return 1
    print(f"\nAll model weights are in {WEIGHTS}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
