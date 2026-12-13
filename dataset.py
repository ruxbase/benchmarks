#!/usr/bin/env python3
"""Generate and verify platform-neutral synthetic benchmark fixtures (no API calls)."""
import argparse
import hashlib
import json
from pathlib import Path
import sys

from bench import load_profiles

SCHEMA = 1
TENANTS = 100
TABLES = ("tenants", "users", "categories", "posts", "comments")


def record_id(prefix, index):
    return f"{prefix}{index:014x}"


def digest(seed, index):
    return hashlib.sha256(f"{seed}:{index}".encode("ascii")).hexdigest()


def rows(table, posts, seed):
    if table == "tenants":
        for t in range(TENANTS):
            yield {"id": record_id("t", t), "name": f"Tenant {t:03d}"}
    elif table == "users":
        for u in range(TENANTS * 2):
            yield {"id": record_id("u", u), "tenant_id": record_id("t", u // 2),
                   "username": f"bench_user_{u:03d}", "email": f"bench{u:03d}@example.invalid"}
    elif table == "categories":
        for c in range(TENANTS * 4):
            yield {"id": record_id("g", c), "tenant_id": record_id("t", c // 4),
                   "name": f"Category {c % 4}"}
    elif table in ("posts", "comments"):
        for i in range(posts):
            t = i % TENANTS
            block = i // TENANTS
            h = digest(seed, i)
            owner = block % 2
            if table == "posts":
                yield {"id": record_id("p", i), "tenant_id": record_id("t", t),
                       "author_id": record_id("u", t * 2 + owner),
                       "category_id": record_id("g", t * 4 + block % 4),
                       "title": "Post " + h[:27], "body": h * 4,
                       "n": int(h[:8], 16) % 1000000, "published": int(h[8:10], 16) < 192}
            else:
                yield {"id": record_id("c", i), "tenant_id": record_id("t", t),
                       "post_id": record_id("p", i),
                       "author_id": record_id("u", t * 2 + (1 - owner)),
                       "body": h * 2}
    else:
        raise ValueError("unknown fixture table")


def parameters(profile, seed):
    sizes = load_profiles()["dataset_rows"]
    if profile not in sizes or type(seed) is not int or not 0 <= seed <= 2**32 - 1:
        raise ValueError("invalid profile or seed")
    posts = sizes[profile]
    if type(posts) is not int or posts < TENANTS or posts > 1000000 or posts % TENANTS:
        raise ValueError("invalid configured post count")
    return posts


def encoded(row):
    return (json.dumps(row, sort_keys=True, separators=(",", ":"), ensure_ascii=True) + "\n").encode("ascii")


def manifest_header(profile, seed, posts):
    return {"schema": SCHEMA, "profile": profile, "seed": seed, "post_count": posts,
            "tenants": TENANTS, "format": "canonical-jsonl", "tables": {}}


def generate(directory, profile="small", seed=42):
    posts = parameters(profile, seed)
    directory = Path(directory)
    # Never overwrite an existing dataset; manifest is written last.
    directory.mkdir(mode=0o700, parents=False, exist_ok=False)
    manifest = manifest_header(profile, seed, posts)
    for table in TABLES:
        hasher = hashlib.sha256()
        count = 0
        with (directory / f"{table}.jsonl").open("xb") as output:
            for row in rows(table, posts, seed):
                line = encoded(row)
                output.write(line)
                hasher.update(line)
                count += 1
        manifest["tables"][table] = {"rows": count, "sha256": hasher.hexdigest()}
    manifest["total_rows"] = sum(t["rows"] for t in manifest["tables"].values())
    with (directory / "manifest.json").open("x", encoding="ascii") as output:
        json.dump(manifest, output, sort_keys=True, indent=2)
        output.write("\n")
    return manifest


def verify(directory):
    directory = Path(directory)
    expected_files = {"manifest.json", *(f"{t}.jsonl" for t in TABLES)}
    if set(p.name for p in directory.iterdir()) != expected_files:
        raise ValueError("missing or unexpected fixture files")
    if any(p.is_symlink() or not p.is_file() for p in directory.iterdir()):
        raise ValueError("fixture files must be regular non-symlink files")
    manifest = json.loads((directory / "manifest.json").read_text(encoding="ascii"))
    profile, seed = manifest["profile"], manifest["seed"]
    posts = parameters(profile, seed)
    expected = manifest_header(profile, seed, posts)
    for table in TABLES:
        hasher = hashlib.sha256()
        count = 0
        with (directory / f"{table}.jsonl").open("rb") as actual:
            for row in rows(table, posts, seed):
                line = encoded(row)
                # Bound the read and compare content, not just an attacker-editable hash.
                if actual.readline(len(line) + 1) != line:
                    raise ValueError(f"{table}: fixture content mismatch at row {count + 1}")
                hasher.update(line)
                count += 1
            if actual.read(1):
                raise ValueError(f"{table}: extra fixture data")
        expected["tables"][table] = {"rows": count, "sha256": hasher.hexdigest()}
    expected["total_rows"] = sum(t["rows"] for t in expected["tables"].values())
    if manifest != expected:
        raise ValueError("fixture manifest mismatch")
    return expected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    gen = commands.add_parser("generate")
    gen.add_argument("--out", required=True)
    gen.add_argument("--profile", choices=("small", "medium", "large"), default="small")
    gen.add_argument("--seed", type=int, default=42)
    check = commands.add_parser("verify")
    check.add_argument("--dir", required=True)
    args = parser.parse_args()
    try:
        result = generate(args.out, args.profile, args.seed) if args.command == "generate" else verify(args.dir)
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    except (ValueError, OSError, KeyError, TypeError) as exc:
        print(f"Dataset {args.command} failed: {type(exc).__name__}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
