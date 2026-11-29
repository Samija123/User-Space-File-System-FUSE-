"""
fsinfo.py - inspect and check a CS307 disk image (no FUSE needed).

    python fsinfo.py disk.img              # layout, usage, consistency check
    python fsinfo.py disk.img --inode 1    # dump one inode
    python fsinfo.py disk.img --ls 1       # list raw directory entries of inode 1
"""

from __future__ import annotations

import argparse
import stat
import sys
import time

from disk import BLOCK_SIZE, DIRENT_SIZE, Disk, unpack_dirent


def show_layout(d: Disk) -> None:
    sb = d.sb
    print("Image:        %s" % d.path)
    print("Created:      %s" % time.ctime(sb.created))
    print("Block size:   %d bytes, %d blocks total (%.1f MiB)"
          % (BLOCK_SIZE, sb.total_blocks, sb.total_blocks * BLOCK_SIZE / 2 ** 20))
    print("Layout:")
    print("  superblock     block 0")
    print("  inode bitmap   blocks %d..%d" % (sb.inode_bitmap_start, sb.block_bitmap_start - 1))
    print("  block bitmap   blocks %d..%d" % (sb.block_bitmap_start, sb.inode_table_start - 1))
    print("  inode table    blocks %d..%d" % (sb.inode_table_start, sb.data_start - 1))
    print("  data           blocks %d..%d" % (sb.data_start, sb.total_blocks - 1))
    used_b = sb.data_blocks - sb.free_blocks
    used_i = sb.total_inodes - 1 - sb.free_inodes
    print("Data blocks:  %d used / %d (%.1f%%), %d free"
          % (used_b, sb.data_blocks, 100 * used_b / sb.data_blocks, sb.free_blocks))
    print("Inodes:       %d used / %d, %d free" % (used_i, sb.total_inodes - 1, sb.free_inodes))


def show_inode(d: Disk, ino: int) -> None:
    n = d.read_inode(ino)
    kind = "dir" if n.is_dir else "file" if n.is_file else "other"
    print("Inode %d: %s %s  nlink=%d uid=%d gid=%d size=%d"
          % (ino, kind, stat.filemode(n.mode), n.nlink, n.uid, n.gid, n.size))
    print("  atime %s | mtime %s | ctime %s"
          % (time.ctime(n.atime), time.ctime(n.mtime), time.ctime(n.ctime)))
    print("  direct:", [b for b in n.direct])
    print("  indirect: %d  double_indirect: %d" % (n.indirect, n.double_indirect))
    print("  blocks in use: %d" % sum(1 for _ in d.inode_blocks(n)))


def list_dir(d: Disk, ino: int) -> None:
    n = d.read_inode(ino)
    if not n.is_dir:
        print("inode %d is not a directory" % ino)
        return
    for i in range(n.num_blocks):
        blk = d.bmap(n, i)
        if not blk:
            continue
        data = d.read_block(blk)
        for off in range(0, BLOCK_SIZE, DIRENT_SIZE):
            if i * BLOCK_SIZE + off >= n.size:
                break
            child, name = unpack_dirent(data, off)
            if child:
                print("  %6d  %s" % (child, name))


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Inspect a CS307 disk image.")
    p.add_argument("image")
    p.add_argument("--inode", type=int, help="dump this inode")
    p.add_argument("--ls", type=int, metavar="INO", help="list directory entries of this inode")
    a = p.parse_args(argv)
    try:
        d = Disk(a.image)
    except (OSError, ValueError) as e:
        print("error:", e, file=sys.stderr)
        return 1
    with d:
        if a.inode is not None:
            show_inode(d, a.inode)
        elif a.ls is not None:
            list_dir(d, a.ls)
        else:
            show_layout(d)
            problems = d.check()
            print("Check:        %s" % ("OK" if not problems else "%d problem(s)" % len(problems)))
            for pr in problems:
                print("  -", pr)
            return 0 if not problems else 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
