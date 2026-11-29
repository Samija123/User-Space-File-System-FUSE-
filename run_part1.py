"""
run_part1.py - run ALL of Part 1 with one command (good for the demo):

    python run_part1.py

  1. runs the 29 unit tests
  2. creates a fresh 16 MiB disk image: disk.fsimg
  3. puts a few demo files and folders on it
  4. prints the layout and the consistency check
  5. writes disk_view.html and opens it in your browser

The demo files are written with a tiny stand-in for Part 2 (below), only so there's
something to look at. The real file/directory logic is Elvedina's Part 2.
"""

from __future__ import annotations

import os
import stat
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import fsinfo  # noqa: E402
import visualize  # noqa: E402
from disk import BLOCK_SIZE, DIRENT_SIZE, ROOT_INO, Disk, pack_dirent  # noqa: E402
from mkfs import mkfs  # noqa: E402

IMAGE = os.path.join(HERE, "disk.fsimg")
REPORT = os.path.join(HERE, "disk_view.html")


def step(title: str) -> None:
    print("\n" + "=" * 70 + "\n  " + title + "\n" + "=" * 70)


# ---- tiny stand-in for Part 2, demo only ---------------------------------- #
def _write(d: Disk, ino: int, offset: int, data: bytes) -> None:
    inode = d.read_inode(ino)
    pos = 0
    while pos < len(data):
        idx, off = divmod(offset + pos, BLOCK_SIZE)
        n = min(BLOCK_SIZE - off, len(data) - pos)
        blk = d.bmap(inode, idx, allocate=True)
        buf = bytearray(d.read_block(blk))
        buf[off:off + n] = data[pos:pos + n]
        d.write_block(blk, buf)
        pos += n
    inode.size = max(inode.size, offset + len(data))
    inode.touch(mtime=True, ctime=True)
    d.write_inode(ino, inode)


def _add_entry(d: Disk, dir_ino: int, name: str, child: int) -> None:
    _write(d, dir_ino, d.read_inode(dir_ino).size, pack_dirent(child, name))


def _new_file(d: Disk, parent: int, name: str, data: bytes) -> int:
    ino = d.alloc_inode(stat.S_IFREG | 0o644)
    _write(d, ino, 0, data)
    _add_entry(d, parent, name, ino)
    return ino


def _new_dir(d: Disk, parent: int, name: str) -> int:
    ino = d.alloc_inode(stat.S_IFDIR | 0o755)
    _write(d, ino, 0, pack_dirent(ino, ".") + pack_dirent(parent, ".."))
    _add_entry(d, parent, name, ino)
    p = d.read_inode(parent)
    p.nlink += 1
    d.write_inode(parent, p)
    return ino


def add_demo_files(path: str) -> None:
    with Disk(path) as d:
        _new_file(d, ROOT_INO, "hello.txt", b"Hello from CS307 group 11!\n")
        docs = _new_dir(d, ROOT_INO, "docs")
        _new_file(d, docs, "notes.txt", b"Part 1: storage layer\n" * 200)          # ~4 KB, 2 blocks
        _new_file(d, docs, "report.bin", os.urandom(120 * 1024))                    # 30 blocks -> indirect
        photos = _new_dir(d, ROOT_INO, "photos")
        _new_file(d, photos, "big.raw", os.urandom(4200 * 1024 + 7))               # ~4.1 MB -> double indirect
        _new_dir(d, ROOT_INO, "empty")


# --------------------------------------------------------------------------- #
def main() -> int:
    step("1/4  Unit tests")
    r = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests"], cwd=HERE)
    if r.returncode != 0:
        print("\nTests failed - stopping.")
        return 1

    step("2/4  Create a fresh disk image + demo files")
    mkfs(IMAGE, 16 * 1024 * 1024)
    add_demo_files(IMAGE)
    print("Created", IMAGE)

    step("3/4  Layout, usage and consistency check")
    code = fsinfo.main([IMAGE])
    print("\nRoot directory:")
    fsinfo.main([IMAGE, "--ls", str(ROOT_INO)])

    step("4/4  HTML view")
    visualize.main([IMAGE, "-o", REPORT] + (["--no-open"] if "--no-open" in sys.argv else []))
    print("\nDone. Double-click disk_view.html any time to open it again.")
    return code


if __name__ == "__main__":
    sys.exit(main())
