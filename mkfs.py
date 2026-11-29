"""
mkfs.py - create an empty CS307 disk image.

    python mkfs.py disk.img                 # 16 MiB, default inode count
    python mkfs.py disk.img --size 64M --inodes 2048
    python mkfs.py disk.img --force         # overwrite an existing image

Can also be imported:  from mkfs import mkfs;  mkfs("disk.img", 16 * 1024 * 1024)
"""

from __future__ import annotations

import argparse
import os
import stat
import sys
import time

from disk import (BLOCK_SIZE, DIRENT_SIZE, INODE_SIZE, ROOT_INO, Disk, Superblock,
                  _set_bit, pack_dirent)

DEFAULT_SIZE = 16 * 1024 * 1024
MIN_DATA_BLOCKS = 8


def _ceil_div(a: int, b: int) -> int:
    return (a + b - 1) // b


def parse_size(text: str) -> int:
    """'16M' -> 16777216. Accepts K, M, G (optionally followed by B / iB) or plain bytes."""
    t = text.strip().upper().replace("IB", "").rstrip("B")
    mult = {"K": 1024, "M": 1024 ** 2, "G": 1024 ** 3}.get(t[-1:], 1)
    num = t[:-1] if mult != 1 else t
    return int(float(num) * mult)


def mkfs(path, size_bytes: int = DEFAULT_SIZE, num_inodes: int | None = None) -> Superblock:
    """Create (or overwrite) a disk image with an empty root directory. Returns the superblock."""
    total_blocks = size_bytes // BLOCK_SIZE
    if num_inodes is None:
        num_inodes = max(64, total_blocks // 4)       # roughly one inode per 16 KiB
    if num_inodes < 2:
        raise ValueError("Need at least 2 inodes (0 is reserved, 1 is root)")

    bits_per_block = BLOCK_SIZE * 8
    ibm_blocks = _ceil_div(num_inodes, bits_per_block)
    bbm_blocks = _ceil_div(total_blocks, bits_per_block)
    itab_blocks = _ceil_div(num_inodes * INODE_SIZE, BLOCK_SIZE)
    data_start = 1 + ibm_blocks + bbm_blocks + itab_blocks
    if total_blocks - data_start < MIN_DATA_BLOCKS:
        raise ValueError("Image too small: only %d data blocks left after metadata"
                         % (total_blocks - data_start))

    sb = Superblock(
        total_blocks=total_blocks, total_inodes=num_inodes,
        inode_bitmap_start=1, inode_bitmap_blocks=ibm_blocks,
        block_bitmap_start=1 + ibm_blocks, block_bitmap_blocks=bbm_blocks,
        inode_table_start=1 + ibm_blocks + bbm_blocks, inode_table_blocks=itab_blocks,
        data_start=data_start,
        free_blocks=total_blocks - data_start,
        free_inodes=num_inodes - 1,                    # inode 0 reserved
        created=time.time(),
    )

    # Inode bitmap: inode 0 reserved; padding bits past the end marked used.
    ibm = bytearray(ibm_blocks * BLOCK_SIZE)
    _set_bit(ibm, 0)
    for i in range(num_inodes, ibm_blocks * bits_per_block):
        _set_bit(ibm, i)
    # Block bitmap: all metadata blocks used; padding bits past the end marked used.
    bbm = bytearray(bbm_blocks * BLOCK_SIZE)
    for b in range(data_start):
        _set_bit(bbm, b)
    for b in range(total_blocks, bbm_blocks * bits_per_block):
        _set_bit(bbm, b)

    with open(path, "wb") as f:
        f.truncate(total_blocks * BLOCK_SIZE)          # whole image = zeros
        f.seek(0)
        f.write(sb.pack())
        f.write(ibm)
        f.write(bbm)
        f.flush()
        os.fsync(f.fileno())

    # Root directory "/" with "." and ".." (both point to itself).
    with Disk(path) as d:
        root = d.alloc_inode(stat.S_IFDIR | 0o755)
        assert root == ROOT_INO, "root must be inode 1"
        inode = d.read_inode(root)
        blk = d.alloc_block()
        d.write_block(blk, pack_dirent(root, ".") + pack_dirent(root, ".."))
        inode.direct[0] = blk
        inode.size = 2 * DIRENT_SIZE
        d.write_inode(root, inode)
        return d.sb


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Create an empty CS307 FUSE disk image.")
    p.add_argument("image", help="path of the image file to create, e.g. disk.img")
    p.add_argument("--size", default="16M", help="image size, e.g. 4M, 16M, 1G (default 16M)")
    p.add_argument("--inodes", type=int, default=None, help="number of inodes (default: size/16K)")
    p.add_argument("-f", "--force", action="store_true", help="overwrite an existing file")
    a = p.parse_args(argv)

    if os.path.exists(a.image) and not a.force:
        print("error: %s already exists (use --force to overwrite)" % a.image, file=sys.stderr)
        return 1
    try:
        sb = mkfs(a.image, parse_size(a.size), a.inodes)
    except ValueError as e:
        print("error:", e, file=sys.stderr)
        return 1
    print("Created %s: %d blocks x %d B = %.1f MiB, %d inodes, %d free data blocks"
          % (a.image, sb.total_blocks, BLOCK_SIZE, sb.total_blocks * BLOCK_SIZE / 2 ** 20,
             sb.total_inodes, sb.free_blocks))
    return 0


if __name__ == "__main__":
    sys.exit(main())
