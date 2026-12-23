User-Space File System (FUSE)
Python 3.8+ and **standard library only**, so Part 1 runs the same on Windows, macOS and Linux.
FUSE is only needed later by Part 3, to mount the image.

## Files

| File | What it is |
|---|---|
| `disk.py` | The storage layer: superblock, bitmaps, inodes, block I/O, allocation |
| `filesystem.py` | Filesystem operations: files, directories, reading, writing and deletion |
| `fuse_main.py` | FUSE3 interface for mounting the filesystem |
| `mkfs.py` | Creates an empty disk image with a root directory |
| `run_part1.py` | Runs the tests, builds a demo image and opens the HTML view |
| `visualize.py` | Writes `disk_view.html`, a browser view of any image |
| `fsinfo.py` | Shows the layout and usage, dumps inodes, lists directories, checks consistency |
| `tests/test_disk.py` | 29 unit tests |
| `tests/test_part2.py` | Part 2 filesystem operation tests |

## Run Part 1 demo

```bash
python run_part1.py
```

This command runs the Part 1 unit tests, creates a demo disk image, checks filesystem consistency and generates an HTML visualization. It does not run the Part 2 tests or mount the FUSE filesystem.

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



## Part 3 – FUSE Integration

The project includes a FUSE3 interface for mounting the custom filesystem image.

### Requirements

- Linux or WSL2 with FUSE3 support
- Python 3
- pyfuse3
- trio

### Create and mount the filesystem

Create a 16 MiB filesystem image:

```bash
python3 mkfs.py test.fsimg --size 16M
mkdir -p mnt
python3 fuse_main.py test.fsimg mnt
```

Keep the mounting terminal open. In another terminal, access the filesystem:

```bash
ls -la mnt
mkdir mnt/test_folder
echo "Hello from FUSE!" > mnt/test_folder/hello.txt
cat mnt/test_folder/hello.txt
```

Unmount the filesystem:

```bash
fusermount3 -u mnt
```

### Implemented operations

The FUSE interface supports file and directory operations, reading, writing, deletion, metadata updates, filesystem statistics and synchronization.

### Testing

Manual tests verified mounting, unmounting, file and directory operations, filesystem statistics and persistence of file contents after remounting.
