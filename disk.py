"""
disk.py - Part 1 (storage layer) of the CS307 User-Space File System (group 11).

The whole file system lives inside ONE ordinary file, the "disk image".
The image is split into fixed-size blocks (BLOCK_SIZE = 4096 bytes):

    block 0                         superblock
    inode_bitmap_start ...          inode bitmap  (1 bit per inode,  1 = used)
    block_bitmap_start ...          block bitmap  (1 bit per block of the WHOLE image, 1 = used)
    inode_table_start ...           inode table   (INODE_SIZE = 128 bytes per inode)
    data_start ... total_blocks-1   data blocks   (file contents, directory entries, pointer blocks)

Only the Python standard library is used, so this module works the same on
Windows, macOS and Linux. FUSE is only needed later by Part 3 to *mount* the image.

Public API used by Part 2 (all methods of the Disk class):

    read_block(n) -> bytes             write_block(n, data)
    alloc_block() -> int               free_block(n)
    alloc_inode(mode) -> int           free_inode(ino)
    read_inode(ino) -> Inode           write_inode(ino, inode)
    bmap(inode, i, allocate=False)     truncate_blocks(inode, first_index)
    statfs() -> dict                   check() -> list[str]
    sync(), close()

Shared on-disk formats (also used by Part 2): Inode, pack_dirent(), unpack_dirent().
"""

from __future__ import annotations

import errno
import os
import stat
import struct
import threading
import time
from dataclasses import astuple, dataclass, field
from typing import Iterator, List

# --------------------------------------------------------------------------- #
# Constants - these are the "contract" between the three parts. Don't change
# them without telling the group, old disk images become unreadable.
# --------------------------------------------------------------------------- #
BLOCK_SIZE = 4096
MAGIC = 0x43533037                 # "CS07"
FS_VERSION = 1

INODE_SIZE = 128
NUM_DIRECT = 12                    # direct block pointers per inode
PTR_SIZE = 4                       # block pointers are 32-bit unsigned ints
PTRS_PER_BLOCK = BLOCK_SIZE // PTR_SIZE          # 1024 pointers in one pointer block

# Logical block indexes covered by each pointer level
SINGLE_START = NUM_DIRECT                         # 12
DOUBLE_START = NUM_DIRECT + PTRS_PER_BLOCK        # 1036
MAX_FILE_BLOCKS = DOUBLE_START + PTRS_PER_BLOCK * PTRS_PER_BLOCK
MAX_FILE_SIZE = MAX_FILE_BLOCKS * BLOCK_SIZE      # ~4 GiB

NO_BLOCK = 0                       # pointer value meaning "no block" (block 0 is the superblock)
NO_INODE = 0                       # inode 0 is reserved and never used
ROOT_INO = 1                       # inode number of "/"

# Directory entry: 4-byte inode number + 60-byte name (UTF-8, zero padded).
# An entry with inode number 0 is an empty slot.
DIRENT_SIZE = 64
NAME_MAX = DIRENT_SIZE - 4         # 60 bytes
DIRENTS_PER_BLOCK = BLOCK_SIZE // DIRENT_SIZE    # 64

_SB_FMT = "<15Id"                                  # 15 unsigned ints + creation time
_INODE_FMT = "<4IQ3d%dI2I" % NUM_DIRECT            # mode uid gid nlink size atime mtime ctime direct[12] ind dind
_INODE_PAD = INODE_SIZE - struct.calcsize(_INODE_FMT)
_DIRENT_FMT = "<I%ds" % NAME_MAX
_PTRS_FMT = "<%dI" % PTRS_PER_BLOCK
_ZERO_BLOCK = bytes(BLOCK_SIZE)

assert _INODE_PAD >= 0, "inode struct does not fit in INODE_SIZE"
assert struct.calcsize(_SB_FMT) <= BLOCK_SIZE
assert struct.calcsize(_DIRENT_FMT) == DIRENT_SIZE


def _uid() -> int:
    return getattr(os, "getuid", lambda: 0)()     # Windows has no getuid


def _gid() -> int:
    return getattr(os, "getgid", lambda: 0)()


# --------------------------------------------------------------------------- #
# On-disk structures
# --------------------------------------------------------------------------- #
@dataclass
class Superblock:
    magic: int = MAGIC
    version: int = FS_VERSION
    block_size: int = BLOCK_SIZE
    total_blocks: int = 0
    total_inodes: int = 0
    inode_bitmap_start: int = 0
    inode_bitmap_blocks: int = 0
    block_bitmap_start: int = 0
    block_bitmap_blocks: int = 0
    inode_table_start: int = 0
    inode_table_blocks: int = 0
    data_start: int = 0
    free_blocks: int = 0
    free_inodes: int = 0
    root_ino: int = ROOT_INO
    created: float = 0.0

    def pack(self) -> bytes:
        raw = struct.pack(_SB_FMT, *astuple(self))
        return raw + bytes(BLOCK_SIZE - len(raw))

    @classmethod
    def unpack(cls, data: bytes) -> "Superblock":
        return cls(*struct.unpack_from(_SB_FMT, data))

    @property
    def data_blocks(self) -> int:
        return self.total_blocks - self.data_start


@dataclass
class Inode:
    """One file or directory. `mode` holds the type bits (stat.S_IFREG /
    stat.S_IFDIR) and the permission bits, exactly like st_mode in Linux.
    A mode of 0 means the inode is free."""
    mode: int = 0
    uid: int = 0
    gid: int = 0
    nlink: int = 0
    size: int = 0
    atime: float = 0.0
    mtime: float = 0.0
    ctime: float = 0.0
    direct: List[int] = field(default_factory=lambda: [NO_BLOCK] * NUM_DIRECT)
    indirect: int = NO_BLOCK
    double_indirect: int = NO_BLOCK

    def pack(self) -> bytes:
        if len(self.direct) != NUM_DIRECT:
            raise ValueError("inode.direct must have %d entries" % NUM_DIRECT)
        return struct.pack(
            _INODE_FMT, self.mode, self.uid, self.gid, self.nlink, self.size,
            self.atime, self.mtime, self.ctime, *self.direct,
            self.indirect, self.double_indirect,
        ) + bytes(_INODE_PAD)

    @classmethod
    def unpack(cls, data: bytes, offset: int = 0) -> "Inode":
        v = struct.unpack_from(_INODE_FMT, data, offset)
        return cls(
            mode=v[0], uid=v[1], gid=v[2], nlink=v[3], size=v[4],
            atime=v[5], mtime=v[6], ctime=v[7],
            direct=list(v[8:8 + NUM_DIRECT]),
            indirect=v[8 + NUM_DIRECT], double_indirect=v[9 + NUM_DIRECT],
        )

    @property
    def is_dir(self) -> bool:
        return stat.S_ISDIR(self.mode)

    @property
    def is_file(self) -> bool:
        return stat.S_ISREG(self.mode)

    @property
    def num_blocks(self) -> int:
        """Number of logical blocks needed for `size` bytes."""
        return (self.size + BLOCK_SIZE - 1) // BLOCK_SIZE

    def touch(self, atime: bool = False, mtime: bool = False, ctime: bool = False) -> None:
        now = time.time()
        if atime:
            self.atime = now
        if mtime:
            self.mtime = now
        if ctime:
            self.ctime = now


def pack_dirent(ino: int, name: str) -> bytes:
    """Encode one 64-byte directory entry."""
    if not name or "/" in name or "\0" in name:
        raise OSError(errno.EINVAL, "Invalid file name", name)
    raw = name.encode("utf-8")
    if len(raw) > NAME_MAX:
        raise OSError(errno.ENAMETOOLONG, "File name too long (max %d bytes)" % NAME_MAX, name)
    return struct.pack(_DIRENT_FMT, ino, raw)


def unpack_dirent(data: bytes, offset: int = 0):
    """Decode the directory entry at `offset`. Returns (ino, name); ino 0 = empty slot."""
    ino, raw = struct.unpack_from(_DIRENT_FMT, data, offset)
    return ino, raw.rstrip(b"\0").decode("utf-8", errors="replace")


# --------------------------------------------------------------------------- #
# Bitmap helpers (bit i lives in byte i // 8, bit position i % 8, LSB first)
# --------------------------------------------------------------------------- #
def _get_bit(bm: bytearray, i: int) -> bool:
    return bool(bm[i >> 3] & (1 << (i & 7)))


def _set_bit(bm: bytearray, i: int) -> None:
    bm[i >> 3] |= 1 << (i & 7)


def _clear_bit(bm: bytearray, i: int) -> None:
    bm[i >> 3] &= ~(1 << (i & 7)) & 0xFF


def _find_free(bm: bytearray, lo: int, hi: int, hint: int) -> int:
    """First clear bit in [lo, hi), searching from `hint` and wrapping around. -1 if none."""
    hint = min(max(hint, lo), hi)
    for start, end in ((hint, hi), (lo, hint)):
        i = start
        while i < end:
            if (i & 7) == 0 and bm[i >> 3] == 0xFF:   # skip full bytes quickly
                i += 8
                continue
            if not _get_bit(bm, i):
                return i
            i += 1
    return -1


# --------------------------------------------------------------------------- #
# The disk
# --------------------------------------------------------------------------- #
class Disk:
    """An opened disk image. Create one with `mkfs.mkfs()` first.

        with Disk("disk.img") as d:
            ino = d.alloc_inode(stat.S_IFREG | 0o644)
            ...

    All methods are thread-safe (FUSE may call from several threads).
    Errors: OSError with errno ENOSPC / ENOENT / EFBIG / EINVAL for things
    the user can cause; ValueError for programming bugs (bad block numbers,
    double free, ...).
    """

    def __init__(self, path):
        self.path = os.fspath(path)
        self._lock = threading.RLock()
        self._f = open(self.path, "r+b")
        try:
            raw = self._read_raw(0)
            if len(raw) < BLOCK_SIZE:
                raise ValueError("%s is too small to be a disk image" % self.path)
            self.sb = Superblock.unpack(raw)
            self._validate_superblock()
            self._ibm = self._load_bitmap(self.sb.inode_bitmap_start, self.sb.inode_bitmap_blocks)
            self._bbm = self._load_bitmap(self.sb.block_bitmap_start, self.sb.block_bitmap_blocks)
        except Exception:
            self._f.close()
            raise
        self._block_hint = self.sb.data_start
        self._inode_hint = ROOT_INO

    # ---- context manager / lifetime ------------------------------------- #
    def __enter__(self) -> "Disk":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def sync(self) -> None:
        """Push everything to the physical disk (call from FUSE fsync/destroy)."""
        with self._lock:
            if not self._f.closed:
                self._f.flush()
                os.fsync(self._f.fileno())

    def close(self) -> None:
        with self._lock:
            if not self._f.closed:
                self.sync()
                self._f.close()

    # ---- internal raw I/O ----------------------------------------------- #
    def _read_raw(self, n: int) -> bytes:
        self._f.seek(n * BLOCK_SIZE)
        data = self._f.read(BLOCK_SIZE)
        if len(data) < BLOCK_SIZE:
            data += bytes(BLOCK_SIZE - len(data))
        return data

    def _write_raw(self, n: int, data: bytes) -> None:
        self._f.seek(n * BLOCK_SIZE)
        self._f.write(data)

    def _validate_superblock(self) -> None:
        sb = self.sb
        if sb.magic != MAGIC:
            raise ValueError("%s is not a CS307 disk image (bad magic)" % self.path)
        if sb.version != FS_VERSION:
            raise ValueError("Unsupported file system version %d" % sb.version)
        if sb.block_size != BLOCK_SIZE:
            raise ValueError("Unsupported block size %d" % sb.block_size)
        ok = (1 == sb.inode_bitmap_start
              and sb.inode_bitmap_start + sb.inode_bitmap_blocks == sb.block_bitmap_start
              and sb.block_bitmap_start + sb.block_bitmap_blocks == sb.inode_table_start
              and sb.inode_table_start + sb.inode_table_blocks == sb.data_start
              and sb.data_start < sb.total_blocks)
        if not ok:
            raise ValueError("Corrupt superblock: inconsistent layout")
        file_size = os.fstat(self._f.fileno()).st_size
        if file_size < sb.total_blocks * BLOCK_SIZE:
            raise ValueError("Image file is shorter than the superblock says")

    def _load_bitmap(self, start: int, count: int) -> bytearray:
        bm = bytearray()
        for b in range(start, start + count):
            bm += self._read_raw(b)
        return bm

    def _persist_bit(self, bm: bytearray, start_block: int, i: int) -> None:
        """Write back the one bitmap block containing bit i."""
        k = (i >> 3) // BLOCK_SIZE
        self._write_raw(start_block + k, bytes(bm[k * BLOCK_SIZE:(k + 1) * BLOCK_SIZE]))

    def _write_superblock(self) -> None:
        self._write_raw(0, self.sb.pack())

    def _check_block_no(self, n: int) -> None:
        if not isinstance(n, int) or not 0 <= n < self.sb.total_blocks:
            raise ValueError("Block number %r out of range 0..%d" % (n, self.sb.total_blocks - 1))

    def _check_data_block_no(self, n: int) -> None:
        if not isinstance(n, int) or not self.sb.data_start <= n < self.sb.total_blocks:
            raise ValueError("Block %r is not a data block (%d..%d)"
                             % (n, self.sb.data_start, self.sb.total_blocks - 1))

    def _check_ino(self, ino: int) -> None:
        if not isinstance(ino, int) or not 1 <= ino < self.sb.total_inodes:
            raise ValueError("Inode number %r out of range 1..%d" % (ino, self.sb.total_inodes - 1))

    # ---- raw blocks ------------------------------------------------------ #
    def read_block(self, n: int) -> bytes:
        """Return the 4096 bytes of block n (any block, metadata included)."""
        with self._lock:
            self._check_block_no(n)
            return self._read_raw(n)

    def write_block(self, n: int, data: bytes) -> None:
        """Write data (<= 4096 bytes, zero padded) to DATA block n.
        Writing to metadata blocks is refused so a bug in Part 2 can't wreck the superblock."""
        data = bytes(data)
        if len(data) > BLOCK_SIZE:
            raise ValueError("write_block: %d bytes is more than one block" % len(data))
        with self._lock:
            self._check_data_block_no(n)
            if len(data) < BLOCK_SIZE:
                data += bytes(BLOCK_SIZE - len(data))
            self._write_raw(n, data)

    # ---- block allocation ----------------------------------------------- #
    def alloc_block(self) -> int:
        """Allocate one data block, fill it with zeros and return its number.
        Raises OSError(ENOSPC) when the disk is full."""
        with self._lock:
            sb = self.sb
            b = _find_free(self._bbm, sb.data_start, sb.total_blocks, self._block_hint) \
                if sb.free_blocks > 0 else -1
            if b < 0:
                raise OSError(errno.ENOSPC, "No space left on device (no free blocks)")
            _set_bit(self._bbm, b)
            self._persist_bit(self._bbm, sb.block_bitmap_start, b)
            sb.free_blocks -= 1
            self._write_superblock()
            self._write_raw(b, _ZERO_BLOCK)
            self._block_hint = b + 1 if b + 1 < sb.total_blocks else sb.data_start
            return b

    def free_block(self, n: int) -> None:
        """Give data block n back to the free pool."""
        with self._lock:
            self._check_data_block_no(n)
            if not _get_bit(self._bbm, n):
                raise ValueError("free_block(%d): block is already free (double free)" % n)
            _clear_bit(self._bbm, n)
            self._persist_bit(self._bbm, self.sb.block_bitmap_start, n)
            self.sb.free_blocks += 1
            self._write_superblock()

    def is_block_used(self, n: int) -> bool:
        with self._lock:
            self._check_block_no(n)
            return _get_bit(self._bbm, n)

    # ---- inodes ---------------------------------------------------------- #
    def _inode_location(self, ino: int):
        byte = ino * INODE_SIZE
        return self.sb.inode_table_start + byte // BLOCK_SIZE, byte % BLOCK_SIZE

    def is_inode_used(self, ino: int) -> bool:
        with self._lock:
            self._check_ino(ino)
            return _get_bit(self._ibm, ino)

    def alloc_inode(self, mode: int = stat.S_IFREG | 0o644) -> int:
        """Allocate and initialise a new inode; returns its number.

        mode = type | permissions, e.g. stat.S_IFREG | 0o644 or stat.S_IFDIR | 0o755.
        The new inode has size 0, no blocks, owner = current user, all three
        timestamps = now, nlink = 1 for files and 2 for directories
        (Part 2: remember to also bump the PARENT's nlink when making a dir).
        Raises OSError(ENOSPC) when no inode is free."""
        if not (stat.S_ISREG(mode) or stat.S_ISDIR(mode) or stat.S_ISLNK(mode)):
            raise ValueError("alloc_inode: mode must include a file type (S_IFREG/S_IFDIR)")
        with self._lock:
            sb = self.sb
            ino = _find_free(self._ibm, 1, sb.total_inodes, self._inode_hint) \
                if sb.free_inodes > 0 else -1
            if ino < 0:
                raise OSError(errno.ENOSPC, "No space left on device (no free inodes)")
            _set_bit(self._ibm, ino)
            self._persist_bit(self._ibm, sb.inode_bitmap_start, ino)
            sb.free_inodes -= 1
            self._write_superblock()
            now = time.time()
            inode = Inode(mode=mode, uid=_uid(), gid=_gid(),
                          nlink=2 if stat.S_ISDIR(mode) else 1,
                          atime=now, mtime=now, ctime=now)
            self.write_inode(ino, inode)
            self._inode_hint = ino + 1 if ino + 1 < sb.total_inodes else 1
            return ino

    def free_inode(self, ino: int) -> None:
        """Free an inode AND every data block it owns. The root inode can't be freed.
        (Part 2 removes the directory entry; this only releases storage.)"""
        with self._lock:
            self._check_ino(ino)
            if ino == ROOT_INO:
                raise ValueError("Refusing to free the root inode")
            inode = self.read_inode(ino)          # raises ENOENT if already free
            self.truncate_blocks(inode, 0)
            self._write_inode_raw(ino, Inode())
            _clear_bit(self._ibm, ino)
            self._persist_bit(self._ibm, self.sb.inode_bitmap_start, ino)
            self.sb.free_inodes += 1
            self._write_superblock()

    def read_inode(self, ino: int) -> Inode:
        """Return the Inode object for `ino`. Raises OSError(ENOENT) if it is not allocated."""
        with self._lock:
            self._check_ino(ino)
            if not _get_bit(self._ibm, ino):
                raise OSError(errno.ENOENT, "Inode %d is not allocated" % ino)
            blk, off = self._inode_location(ino)
            return Inode.unpack(self._read_raw(blk), off)

    def write_inode(self, ino: int, inode: Inode) -> None:
        """Store `inode` at slot `ino` (must be allocated)."""
        with self._lock:
            self._check_ino(ino)
            if not _get_bit(self._ibm, ino):
                raise OSError(errno.ENOENT, "Inode %d is not allocated" % ino)
            self._write_inode_raw(ino, inode)

    def _write_inode_raw(self, ino: int, inode: Inode) -> None:
        blk, off = self._inode_location(ino)
        data = bytearray(self._read_raw(blk))
        data[off:off + INODE_SIZE] = inode.pack()
        self._write_raw(blk, bytes(data))

    # ---- file block mapping (logical block index -> disk block) ---------- #
    def _read_ptrs(self, blk: int) -> List[int]:
        return list(struct.unpack(_PTRS_FMT, self._read_raw(blk)))

    def _write_ptrs(self, blk: int, ptrs: List[int]) -> None:
        self._write_raw(blk, struct.pack(_PTRS_FMT, *ptrs))

    def _ptr_slot(self, ptr_blk: int, i: int, allocate: bool) -> int:
        ptrs = self._read_ptrs(ptr_blk)
        if ptrs[i] == NO_BLOCK and allocate:
            ptrs[i] = self.alloc_block()
            self._write_ptrs(ptr_blk, ptrs)
        return ptrs[i]

    def bmap(self, inode: Inode, index: int, allocate: bool = False) -> int:
        """Translate the file's logical block `index` (0 = bytes 0..4095,
        1 = bytes 4096..8191, ...) into a disk block number.

        allocate=False: returns 0 if that part of the file has no block (a "hole").
        allocate=True : allocates the block (and any pointer blocks) if missing.
        If allocation changes inode.direct / indirect / double_indirect,
        the CALLER must write_inode() afterwards.
        Raises OSError(EFBIG) past the max file size, OSError(ENOSPC) if full."""
        if not 0 <= index < MAX_FILE_BLOCKS:
            raise OSError(errno.EFBIG, "File too large")
        with self._lock:
            if index < SINGLE_START:
                if inode.direct[index] == NO_BLOCK and allocate:
                    inode.direct[index] = self.alloc_block()
                return inode.direct[index]

            if index < DOUBLE_START:
                new_ind = False
                if inode.indirect == NO_BLOCK:
                    if not allocate:
                        return NO_BLOCK
                    inode.indirect = self.alloc_block()
                    new_ind = True
                try:
                    return self._ptr_slot(inode.indirect, index - SINGLE_START, allocate)
                except OSError:
                    if new_ind:                      # roll back so nothing leaks
                        self.free_block(inode.indirect)
                        inode.indirect = NO_BLOCK
                    raise

            outer_i, inner_i = divmod(index - DOUBLE_START, PTRS_PER_BLOCK)
            new_dind = False
            if inode.double_indirect == NO_BLOCK:
                if not allocate:
                    return NO_BLOCK
                inode.double_indirect = self.alloc_block()
                new_dind = True
            try:
                outer = self._read_ptrs(inode.double_indirect)
                inner_blk = outer[outer_i]
                new_inner = False
                if inner_blk == NO_BLOCK:
                    if not allocate:
                        return NO_BLOCK
                    inner_blk = self.alloc_block()
                    new_inner = True
                try:
                    result = self._ptr_slot(inner_blk, inner_i, allocate)
                except OSError:
                    if new_inner:
                        self.free_block(inner_blk)
                    raise
                if new_inner:
                    outer[outer_i] = inner_blk
                    self._write_ptrs(inode.double_indirect, outer)
                return result
            except OSError:
                if new_dind:
                    self.free_block(inode.double_indirect)
                    inode.double_indirect = NO_BLOCK
                raise

    def truncate_blocks(self, inode: Inode, first_index: int) -> int:
        """Free every data block of the file whose logical index >= first_index,
        plus pointer blocks that become empty. Returns how many blocks were freed.
        Does NOT change inode.size - Part 2 sets that. Caller must write_inode().

        Typical use in truncate(new_size):
            disk.truncate_blocks(inode, (new_size + BLOCK_SIZE - 1) // BLOCK_SIZE)"""
        first_index = max(0, first_index)
        freed = 0
        with self._lock:
            # direct
            for i in range(min(first_index, NUM_DIRECT), NUM_DIRECT):
                if inode.direct[i] != NO_BLOCK:
                    self.free_block(inode.direct[i])
                    inode.direct[i] = NO_BLOCK
                    freed += 1

            # single indirect
            if inode.indirect != NO_BLOCK:
                start = max(0, first_index - SINGLE_START)
                freed += self._free_ptr_range(inode.indirect, start)
                if start == 0:
                    self.free_block(inode.indirect)
                    inode.indirect = NO_BLOCK
                    freed += 1

            # double indirect
            if inode.double_indirect != NO_BLOCK:
                start = max(0, first_index - DOUBLE_START)
                outer = self._read_ptrs(inode.double_indirect)
                first_outer, first_inner = divmod(start, PTRS_PER_BLOCK)
                changed = False
                for o in range(first_outer, PTRS_PER_BLOCK):
                    if outer[o] == NO_BLOCK:
                        continue
                    istart = first_inner if o == first_outer else 0
                    freed += self._free_ptr_range(outer[o], istart)
                    if istart == 0:
                        self.free_block(outer[o])
                        outer[o] = NO_BLOCK
                        freed += 1
                        changed = True
                if start == 0:
                    self.free_block(inode.double_indirect)
                    inode.double_indirect = NO_BLOCK
                    freed += 1
                elif changed:
                    self._write_ptrs(inode.double_indirect, outer)
        return freed

    def _free_ptr_range(self, ptr_blk: int, start: int) -> int:
        ptrs = self._read_ptrs(ptr_blk)
        freed = 0
        for i in range(start, PTRS_PER_BLOCK):
            if ptrs[i] != NO_BLOCK:
                self.free_block(ptrs[i])
                ptrs[i] = NO_BLOCK
                freed += 1
        if freed and start > 0:              # block survives -> save the cleared slots
            self._write_ptrs(ptr_blk, ptrs)
        return freed

    def inode_blocks(self, inode: Inode) -> Iterator[int]:
        """Every disk block the inode uses: data blocks AND pointer blocks."""
        for b in inode.direct:
            if b != NO_BLOCK:
                yield b
        if inode.indirect != NO_BLOCK:
            yield inode.indirect
            for b in self._read_ptrs(inode.indirect):
                if b != NO_BLOCK:
                    yield b
        if inode.double_indirect != NO_BLOCK:
            yield inode.double_indirect
            for inner in self._read_ptrs(inode.double_indirect):
                if inner != NO_BLOCK:
                    yield inner
                    for b in self._read_ptrs(inner):
                        if b != NO_BLOCK:
                            yield b

    # ---- info / checks --------------------------------------------------- #
    def statfs(self) -> dict:
        """Numbers for FUSE's statfs() callback (used by `df`)."""
        sb = self.sb
        return {
            "f_bsize": BLOCK_SIZE, "f_frsize": BLOCK_SIZE,
            "f_blocks": sb.data_blocks, "f_bfree": sb.free_blocks, "f_bavail": sb.free_blocks,
            "f_files": sb.total_inodes - 1, "f_ffree": sb.free_inodes, "f_favail": sb.free_inodes,
            "f_namemax": NAME_MAX,
        }

    def check(self) -> List[str]:
        """Consistency check (a tiny fsck). Returns a list of problems; [] means healthy.
        Great for Part 3's test script after every test."""
        problems: List[str] = []
        with self._lock:
            sb = self.sb
            for b in range(sb.data_start):
                if not _get_bit(self._bbm, b):
                    problems.append("metadata block %d not marked used" % b)
            used_data = sum(1 for b in range(sb.data_start, sb.total_blocks) if _get_bit(self._bbm, b))
            if sb.data_blocks - used_data != sb.free_blocks:
                problems.append("superblock free_blocks=%d but bitmap says %d"
                                % (sb.free_blocks, sb.data_blocks - used_data))
            if not _get_bit(self._ibm, 0):
                problems.append("reserved inode 0 not marked used")
            used_inodes = sum(1 for i in range(1, sb.total_inodes) if _get_bit(self._ibm, i))
            if (sb.total_inodes - 1) - used_inodes != sb.free_inodes:
                problems.append("superblock free_inodes=%d but bitmap says %d"
                                % (sb.free_inodes, sb.total_inodes - 1 - used_inodes))
            if not _get_bit(self._ibm, ROOT_INO):
                problems.append("root inode is not allocated")

            owner = {}
            for ino in range(1, sb.total_inodes):
                if not _get_bit(self._ibm, ino):
                    continue
                inode = self.read_inode(ino)
                if inode.mode == 0:
                    problems.append("inode %d allocated but has mode 0" % ino)
                    continue
                for b in self.inode_blocks(inode):
                    if not sb.data_start <= b < sb.total_blocks:
                        problems.append("inode %d points to non-data block %d" % (ino, b))
                    elif not _get_bit(self._bbm, b):
                        problems.append("inode %d uses block %d which is marked free" % (ino, b))
                    elif b in owner:
                        problems.append("block %d used by inode %d and inode %d" % (b, owner[b], ino))
                    else:
                        owner[b] = ino
            for b in range(sb.data_start, sb.total_blocks):
                if _get_bit(self._bbm, b) and b not in owner:
                    problems.append("block %d marked used but no inode owns it (leak)" % b)
        return problems
