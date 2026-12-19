"""Freeze data/raw/ with SHA-256 checksums, read-only permissions, and verify Phase 0 gate."""

from __future__ import annotations

import argparse
import csv
import hashlib
import os
import stat
import subprocess
import sys
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
RAW_DIR = REPO_ROOT / "data" / "raw"
CHECKSUMS_FILE = REPO_ROOT / "data" / "CHECKSUMS.txt"
REQUIRED_HDFC_IDS = {
    "hdfc_mid_cap",
    "hdfc_flexi_cap",
    "hdfc_large_cap",
    "hdfc_small_cap",
    "hdfc_balanced_advantage",
}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def iter_raw_files() -> list[Path]:
    return sorted(p for p in RAW_DIR.rglob("*") if p.is_file())


def write_checksums() -> int:
    files = iter_raw_files()
    lines = []
    for f in files:
        rel = f.relative_to(REPO_ROOT).as_posix()
        lines.append(f"{sha256_file(f)}  {rel}")
    CHECKSUMS_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Wrote {len(lines)} checksums to {CHECKSUMS_FILE.relative_to(REPO_ROOT)}")
    return len(lines)


def verify_checksums() -> list[str]:
    if not CHECKSUMS_FILE.exists():
        return [f"Missing checksums file: {CHECKSUMS_FILE}"]

    recorded: dict[str, str] = {}
    for line in CHECKSUMS_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        digest, rel = line.split("  ", maxsplit=1)
        recorded[rel] = digest

    actual_files = {f.relative_to(REPO_ROOT).as_posix(): f for f in iter_raw_files()}
    errors: list[str] = []

    for rel, expected_digest in recorded.items():
        if rel not in actual_files:
            errors.append(f"Missing frozen file: {rel}")
            continue
        actual_digest = sha256_file(actual_files[rel])
        if actual_digest != expected_digest:
            errors.append(
                f"Checksum mismatch for {rel}: expected {expected_digest}, got {actual_digest}"
            )

    extra = set(actual_files) - set(recorded)
    if extra:
        errors.append(f"Unfrozen files in data/raw/: {sorted(extra)}")

    return errors


def set_raw_readonly() -> int:
    files = iter_raw_files()
    for f in files:
        current_mode = f.stat().st_mode
        readonly_mode = current_mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH)
        os.chmod(f, readonly_mode)
    print(f"Marked {len(files)} files under data/raw/ read-only")
    return len(files)


def verify_readiness() -> list[str]:
    errors = verify_checksums()

    # 1. data_private ignored and untracked
    ls_priv = subprocess.run(
        ["git", "ls-files", "data_private"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if ls_priv.stdout.strip():
        errors.append(f"data_private/ contains tracked git files: {ls_priv.stdout.strip()}")

    chk_ign = subprocess.run(
        ["git", "check-ignore", "-q", "data_private"],
        cwd=REPO_ROOT,
        check=False,
    )
    if chk_ign.returncode != 0:
        errors.append("data_private/ is not ignored by .gitignore")

    # 2. Reviews & profile
    clean_csv = RAW_DIR / "reviews" / "groww_reviews_clean.csv"
    profile_md = RAW_DIR / "reviews" / "reviews_profile.md"
    if not clean_csv.exists():
        errors.append("Missing groww_reviews_clean.csv")
    else:
        with clean_csv.open("r", encoding="utf-8", newline="") as f:
            reader = csv.DictReader(f)
            if reader.fieldnames != ["review_id", "rating", "review_text", "created_at"]:
                errors.append(f"Unexpected review CSV columns: {reader.fieldnames}")
            row_count = sum(1 for _ in reader)
            if row_count < 100:
                errors.append(f"Expected substantial reviews dataset, got {row_count} rows")

    if not profile_md.exists():
        errors.append("Missing reviews_profile.md")
    else:
        prof_text = profile_md.read_text(encoding="utf-8")
        for w in range(1, 13):
            if f"| W{w:02d} |" not in prof_text:
                errors.append(f"reviews_profile.md missing weekly bucket W{w:02d}")

    # 3. Manifest & fetch_log
    manifest = yaml.safe_load((RAW_DIR / "sources" / "manifest.yaml").read_text(encoding="utf-8"))
    manifest_urls = {s["id"]: s["url"] for s in manifest["sources"]}
    fetch_log = RAW_DIR / "sources" / "fetch_log.csv"
    if not fetch_log.exists():
        errors.append("Missing fetch_log.csv")
    else:
        with fetch_log.open("r", encoding="utf-8", newline="") as f:
            statuses = {row["source_id"]: row["status"] for row in csv.DictReader(f)}
        for req_id in REQUIRED_HDFC_IDS:
            if statuses.get(req_id) != "OK":
                errors.append(f"Required HDFC source {req_id} status is {statuses.get(req_id)}")
            snap_txt = RAW_DIR / "sources" / "snapshots" / f"{req_id}.txt"
            if not snap_txt.exists() or snap_txt.stat().st_size < 300:
                errors.append(f"Required HDFC snapshot missing or too small: {snap_txt}")

    # 4. Seed questions & repeat set
    seed_path = RAW_DIR / "questions" / "seed_questions.csv"
    with seed_path.open("r", encoding="utf-8", newline="") as f:
        seed_rows = list(csv.DictReader(f))
    if len(seed_rows) < 95:
        errors.append(f"Expected >= 95 seed questions, got {len(seed_rows)}")
    routes = {r["expected_route"] for r in seed_rows}
    for req_route in ("FACTUAL", "OUT_OF_SCOPE", "ACCOUNT_HANDOFF", "OFF_TOPIC"):
        if req_route not in routes:
            errors.append(f"seed_questions.csv missing route {req_route}")

    repeat_path = RAW_DIR / "questions" / "repeat_set.csv"
    with repeat_path.open("r", encoding="utf-8", newline="") as f:
        repeat_rows = list(csv.DictReader(f))
    if len(repeat_rows) != 5:
        errors.append(f"repeat_set.csv must have 5 variants, got {len(repeat_rows)}")

    # 5. PII canaries
    canary_path = REPO_ROOT / "tests" / "fixtures" / "pii_canaries.csv"
    with canary_path.open("r", encoding="utf-8", newline="") as f:
        canary_rows = list(csv.DictReader(f))
    if not canary_rows or any(r["is_synthetic"].lower() != "true" for r in canary_rows):
        errors.append("All rows in pii_canaries.csv must be marked is_synthetic=true")

    # 6. Retrieval labels (20 rows)
    rl_path = RAW_DIR / "eval" / "retrieval_labels.csv"
    with rl_path.open("r", encoding="utf-8", newline="") as f:
        rl_rows = list(csv.DictReader(f))
    if len(rl_rows) != 20:
        errors.append(f"retrieval_labels.csv must have exactly 20 rows, got {len(rl_rows)}")
    for r in rl_rows:
        sid = r["expected_source_id"]
        if manifest_urls.get(sid) != r["expected_url"]:
            errors.append(
                f"retrieval_labels.csv mismatch for {r['eval_id']}: {sid} -> {r['expected_url']}"
            )

    # 7. DATA_SOURCES.md exists
    if not (REPO_ROOT / "data" / "DATA_SOURCES.md").exists():
        errors.append("Missing data/DATA_SOURCES.md")

    return errors


def main() -> None:
    parser = argparse.ArgumentParser(description="Freeze and verify Phase 0 raw data.")
    parser.add_argument("--write-checksums", action="store_true")
    parser.add_argument("--freeze", action="store_true", help="Mark data/raw/ files read-only")
    parser.add_argument("--checksums-only", action="store_true")
    args = parser.parse_args()

    if args.write_checksums:
        write_checksums()
    if args.freeze:
        set_raw_readonly()

    errs = verify_checksums() if args.checksums_only else verify_readiness()
    if errs:
        print("Phase 0 verification FAILED:", file=sys.stderr)
        for e in errs:
            print(f"  - {e}", file=sys.stderr)
        sys.exit(1)

    print("Phase 0 verification PASSED (checksums + readiness checklist green).")


if __name__ == "__main__":
    main()
