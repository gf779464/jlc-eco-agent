#!/usr/bin/env python3
"""Fetch and verify pinned official EasyEDA Pro RA6E2 .eprj3 benchmark files into tmp/benchmarks/RA6E2-eprj3."""
from __future__ import annotations

import hashlib
import json
import sys
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
MANIFEST_PATH = REPO_ROOT / "benchmarks" / "ra6e2_manifest.json"
DEFAULT_DEST = REPO_ROOT / "tmp" / "benchmarks" / "RA6E2-eprj3"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def fetch_ra6e2(dest: Path = DEFAULT_DEST, update_manifest: bool = False) -> Path:
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    base_url = manifest["raw_base_url"].rstrip("/")
    files_spec = manifest["files"]

    dest.mkdir(parents=True, exist_ok=True)
    for rel, info in files_spec.items():
        out_path = dest / rel
        out_path.parent.mkdir(parents=True, exist_ok=True)
        expected_sha = info.get("sha256", "")
        if out_path.is_file() and expected_sha and sha256_file(out_path) == expected_sha:
            print(f"[OK cached] {rel}")
            continue

        url = f"{base_url}/{rel}"
        print(f"[GET] {rel} ...")
        req = urllib.request.Request(url, headers={"User-Agent": "jlc-eco-agent-benchmark/0.2"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = resp.read()
        out_path.write_bytes(data)
        actual_sha = sha256_file(out_path)
        actual_size = len(data)

        if update_manifest:
            info["sha256"] = actual_sha
            info["size_bytes"] = actual_size
        else:
            if expected_sha and actual_sha != expected_sha:
                raise RuntimeError(
                    f"SHA-256 mismatch for {rel}: expected {expected_sha}, got {actual_sha}"
                )
            if info.get("size_bytes") and actual_size != int(info["size_bytes"]):
                raise RuntimeError(
                    f"Size mismatch for {rel}: expected {info['size_bytes']}, got {actual_size}"
                )
        print(f"[VERIFIED] {rel} ({actual_size} bytes, sha256={actual_sha[:12]}...)")

    if update_manifest:
        MANIFEST_PATH.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"Updated manifest: {MANIFEST_PATH}")
    return dest


if __name__ == "__main__":
    update = "--update-manifest" in sys.argv
    fetch_ra6e2(update_manifest=update)
