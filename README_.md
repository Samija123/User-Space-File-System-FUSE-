# CS307 Group 11 – Part 1: Storage layer

Python 3.8+ and **standard library only**, so Part 1 runs the same on Windows, macOS and Linux.
FUSE is only needed later by Part 3, to mount the image.

## Files

| File | What it is |
|---|---|
| `disk.py` | The storage layer: superblock, bitmaps, inodes, block I/O, allocation |
| `mkfs.py` | Creates an empty disk image with a root directory |
| `run_part1.py` | Runs the tests, builds a demo image and opens the HTML view |
| `visualize.py` | Writes `disk_view.html`, a browser view of any image |
| `fsinfo.py` | Shows the layout and usage, dumps inodes, lists directories, checks consistency |
| `tests/test_disk.py` | 29 unit tests |

## Run everything with one command

```bash
python run_part1.py
```

This runs the 29 tests, creates `disk.fsimg` with some demo files, prints the layout and check,
then opens **`disk_view.html`** in your browser: a block map, the inodes and the folder tree.
To view any image: `python visualize.py disk.fsimg`.

Use the `.fsimg` extension. Windows treats `.img` as a CD image and says it's "corrupted"
if you double-click it.

## Quick start

```bash
python mkfs.py disk.img --size 16M         # create (add --force to overwrite)
python fsinfo.py disk.img                  # layout + usage + consistency check
python fsinfo.py disk.img --inode 1        # dump the root inode
python fsinfo.py disk.img --ls 1           # list the root directory entries
python -m unittest discover -s tests -v    # run the tests
```

On Windows, use `py` instead of `python` if `python` isn't on your PATH.

## Disk layout (4096-byte blocks)

```
block 0          superblock      magic "CS07", sizes, where each region starts, free counts
inode bitmap     1 bit per inode (1 = used). Inode 0 is reserved, inode 1 = "/"
block bitmap     1 bit per block of the whole image (metadata blocks are always 1)
inode table      128 bytes per inode
data blocks      file data, directory entries, pointer blocks
```

With 16 MiB you get 4096 blocks and 1024 inodes; data starts at block 35.

**Inode (128 B):** `mode` (type + permissions, like `st_mode`), `uid`, `gid`, `nlink`, `size`,
`atime`/`mtime`/`ctime` (float seconds), 12 direct pointers, 1 single-indirect, 1 double-indirect.
That allows a maximum file size of about 4 GiB. Block pointer `0` means "no block".

**Directory entry (64 B):** 4-byte inode number + 60-byte UTF-8 name, zero-padded.
An inode number of 0 marks an empty slot. 64 entries fit in one block. `mkfs` gives `/` the
entries `.` and `..`, both pointing to inode 1, so its size is 128 bytes.
Use `pack_dirent(ino, name)` / `unpack_dirent(data, offset)`, so everyone uses the same format.

## API for Part 2

```python
import stat
from disk import Disk, Inode, BLOCK_SIZE, DIRENT_SIZE, ROOT_INO, pack_dirent, unpack_dirent

d = Disk("disk.img")            # or: with Disk("disk.img") as d: ...

# raw blocks
d.read_block(n) -> bytes        # always 4096 bytes
d.write_block(n, data)          # data <= 4096 bytes, zero-padded; only DATA blocks allowed
d.alloc_block() -> int          # returns a zeroed block, or raises OSError(ENOSPC)
d.free_block(n)

# inodes
d.alloc_inode(stat.S_IFREG | 0o644) -> ino   # also S_IFDIR | 0o755; raises ENOSPC
d.read_inode(ino) -> Inode                   # raises OSError(ENOENT) if not allocated
d.write_inode(ino, inode)
d.free_inode(ino)                            # also frees ALL of its data blocks

# file blocks (logical index -> disk block)
d.bmap(inode, i)                  # 0 if there's a hole
d.bmap(inode, i, allocate=True)   # allocates if missing -> then call write_inode!
d.truncate_blocks(inode, first_i) # free blocks with index >= first_i -> then write_inode!

# helpers
d.statfs() -> dict              # for FUSE statfs / `df`
d.check() -> list[str]          # tiny fsck; [] = healthy (use it in tests)
d.sync(); d.close()
```

### Example: writing at any offset (Part 2 `write_file`)

```python
def write_file(d, ino, offset, data):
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
    return len(data)
```

### Rules for Part 2

- `alloc_inode` sets `nlink` = 1 for files and 2 for directories. When you make a directory,
  also do `parent.nlink += 1`. When you remove one, do `parent.nlink -= 1`.
- A new directory needs its own `.` and `..` entries. `mkfs` shows how this is done for root.
- After `bmap(..., allocate=True)` or `truncate_blocks(...)`, always call `write_inode`.
  Do this even if an `OSError(ENOSPC)` was raised, because some blocks may already be attached.
- `truncate_blocks` does not change `inode.size`; you set it.
- If you truncate to a size that isn't a multiple of 4096, zero the tail of the last block
  so old bytes don't come back when the file grows again.

## Errors (Part 3 maps these to FUSE)

| Raised | Meaning |
|---|---|
| `OSError(ENOSPC)` | No free blocks or no free inodes |
| `OSError(ENOENT)` | Inode isn't allocated |
| `OSError(EFBIG)` | File would exceed the maximum size |
| `OSError(ENAMETOOLONG)` / `OSError(EINVAL)` | Bad file name in `pack_dirent` |
| `ValueError` | Programming bug: bad block/inode number, double free, writing to metadata |

In FUSE (mfusepy): `except OSError as e: raise FuseOSError(e.errno)`.

## Notes

- Thread-safe: every method takes an internal lock, so multithreaded FUSE is fine.
- Bitmaps are cached in memory and written to disk immediately on every change.
  The superblock free counts are kept in sync.
- Bit `i` of a bitmap is in byte `i // 8`, at bit position `i % 8` (LSB first).
