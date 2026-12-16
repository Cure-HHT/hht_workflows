#!/usr/bin/env python3
"""Scan every archive in a repository's history for secrets, whatever its name.

gitleaks opens an archive only when the file name carries an archive
extension. A file whose bytes form an archive under another name is skipped
as binary. A Terraform plan is one such file: it is a zip archive, saved as
`tfplan` or `*.tfplan`, and it holds copies of the root's state.

This script selects archives by content. It reads every blob reachable from
any ref (or, with `--history head`, from the checked-out commit), keeps each blob whose leading bytes match an archive format, writes
it to a scratch directory as `<blob-sha><extension>`, and runs `gitleaks dir`
over that directory with archive traversal on.

A finding's fingerprint names the blob, not a path, for example
`<blob-sha>.zip!tfplan:slack-webhook-url:12`. A blob's id is its content
hash, so the fingerprint stays fixed across renames and commits. An entry of
that form in the repository's `.gitleaksignore` excuses one finding, such as
a revoked credential that remains in history.

Exit status: 0 when no finding remains, 1 when a finding remains, 2 when the
scan cannot run.
"""

from __future__ import annotations

import argparse
import bz2
import gzip
import io
import json
import lzma
import os
import subprocess
import sys
import tempfile
import threading
from collections import defaultdict
from pathlib import Path

# Leading bytes of each archive or compression format gitleaks can open.
MAGIC = (
    (b"PK\x03\x04", ".zip"),
    (b"PK\x05\x06", ".zip"),
    (b"\x1f\x8b", ".gz"),
    (b"BZh", ".bz2"),
    (b"\xfd7zXZ\x00", ".xz"),
    (b"\x28\xb5\x2f\xfd", ".zst"),
    (b"7z\xbc\xaf\x27\x1c", ".7z"),
)
TAR_MAGIC_OFFSET = 257
# Each decompressor reads only the first tar block, so a large archive costs
# no more than a small one.
DECOMPRESSORS = {
    ".gz": lambda raw: gzip.GzipFile(fileobj=raw),
    ".bz2": bz2.BZ2File,
    ".xz": lzma.LZMAFile,
}


def _is_tar(head: bytes) -> bool:
    return head[TAR_MAGIC_OFFSET:TAR_MAGIC_OFFSET + 5] == b"ustar"


def archive_extension(data: bytes) -> str | None:
    """Return the extension gitleaks needs to open `data`, or None.

    A compressed tar returns `.tar.<x>`, so that gitleaks reads the tar
    members rather than one decompressed binary stream.
    """
    for magic, ext in MAGIC:
        if data.startswith(magic):
            opener = DECOMPRESSORS.get(ext)
            if opener is not None:
                try:
                    with opener(io.BytesIO(data)) as stream:
                        head = stream.read(512)
                    if _is_tar(head):
                        return ".tar" + ext
                except (OSError, EOFError, ValueError, lzma.LZMAError):
                    pass
            return ext
    if _is_tar(data):
        return ".tar"
    return None


def _git(repo: Path, *args: str, stdin: bytes | None = None) -> bytes:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        input=stdin,
        stdout=subprocess.PIPE,
        check=True,
    ).stdout


def reachable_blobs(repo: Path, revs: list[str]) -> dict[str, list[str]]:
    """Map each object reachable from `revs` to the path it first appears at."""
    paths: dict[str, list[str]] = defaultdict(list)
    for line in _git(repo, "rev-list", "--objects", *revs, "--").decode().splitlines():
        sha, _, path = line.partition(" ")
        if path and path not in paths[sha]:
            paths[sha].append(path)
    return paths


def archive_blobs(repo: Path, candidates: dict[str, list[str]]):
    """Yield (sha, extension, content) for each blob whose bytes form an archive."""
    if not candidates:
        return
    request = "".join(f"{sha}\n" for sha in candidates).encode()
    proc = subprocess.Popen(
        ["git", "-C", str(repo), "cat-file", "--batch"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    assert proc.stdin is not None and proc.stdout is not None

    # A writer thread feeds the request while this thread reads the output.
    # A single thread that writes the whole request first blocks once both
    # pipe buffers fill.
    def feed() -> None:
        assert proc.stdin is not None
        proc.stdin.write(request)
        proc.stdin.close()

    writer = threading.Thread(target=feed, daemon=True)
    writer.start()
    out = proc.stdout
    for _ in candidates:
        header = out.readline().split()
        if len(header) == 2 and header[1] == b"missing":
            continue
        sha, kind, size = header[0].decode(), header[1], int(header[2])
        data = out.read(size)
        out.read(1)  # the newline after each object
        if kind != b"blob":
            continue
        ext = archive_extension(data)
        if ext is not None:
            yield sha, ext, data
    writer.join()
    if proc.wait() != 0:
        raise subprocess.CalledProcessError(proc.returncode, "git cat-file --batch")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", default=".", help="repository to scan")
    parser.add_argument("--gitleaks", default="gitleaks", help="gitleaks binary")
    parser.add_argument("--config", default=".gitleaks.toml",
                        help="gitleaks config, relative to --repo; used when it exists")
    parser.add_argument("--ignore", default=".gitleaksignore",
                        help="gitleaks ignore file, relative to --repo; used when it exists")
    parser.add_argument("--max-archive-depth", type=int, default=4)
    parser.add_argument("--history", choices=("all", "head"), default="all",
                        help="all: every ref; head: only the checked-out commit's history")
    args = parser.parse_args(argv)

    repo = Path(args.repo).resolve()
    try:
        paths = reachable_blobs(repo, ["--all"] if args.history == "all" else ["HEAD"])
    except subprocess.CalledProcessError as err:
        print(f"::error::could not list the repository's objects: {err}", file=sys.stderr)
        return 2

    with tempfile.TemporaryDirectory(prefix="archive-scan-") as tmp:
        work = Path(tmp)
        scan_dir = work / "archives"
        scan_dir.mkdir()
        found: dict[str, str] = {}
        try:
            for sha, ext, data in archive_blobs(repo, paths):
                (scan_dir / f"{sha}{ext}").write_bytes(data)
                found[sha] = ext
        except subprocess.CalledProcessError as err:
            print(f"::error::could not read the repository's objects: {err}", file=sys.stderr)
            return 2

        print(f"Archive blobs found by content: {len(found)}")
        for sha, ext in sorted(found.items()):
            print(f"  {sha}{ext}  {', '.join(paths[sha])}")
        if not found:
            return 0

        report = work / "report.json"
        cmd = [
            args.gitleaks, "dir", ".", "--no-banner", "--redact",
            f"--max-archive-depth={args.max_archive_depth}",
            "--report-format", "json", "--report-path", str(report),
            "--exit-code", "0",
        ]
        config = repo / args.config
        if config.is_file():
            cmd += ["--config", str(config)]
        ignore = repo / args.ignore
        # gitleaks reads `.gitleaksignore` from the ignore path when it is a
        # directory; an empty directory turns the default lookup off.
        ignore_dir = work / "ignore"
        ignore_dir.mkdir()
        if ignore.is_file():
            (ignore_dir / ".gitleaksignore").write_bytes(ignore.read_bytes())
        cmd += ["--gitleaks-ignore-path", str(ignore_dir)]

        result = subprocess.run(cmd, cwd=scan_dir)
        if result.returncode != 0 or not report.is_file():
            print("::error::gitleaks could not scan the archives and wrote no report.",
                  file=sys.stderr)
            return 2
        findings = json.loads(report.read_text() or "[]")

    if not findings:
        print("No secrets detected inside archives.")
        return 0

    for f in findings:
        member = f.get("File", "")
        sha = member.split("!", 1)[0].split(".", 1)[0]
        where = ", ".join(paths.get(sha, ["?"]))
        print(f"::error::{f.get('RuleID')} in archive {where} "
              f"(member {member}, line {f.get('StartLine')}). "
              f"Fingerprint: {f.get('Fingerprint')}")
    print(f"::error::Gitleaks found {len(findings)} secret(s) inside archives in history.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
