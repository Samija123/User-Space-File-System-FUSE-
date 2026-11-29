"""
Tests for Part 1 (storage layer). Run from the project folder:

    python -m unittest discover -s tests -v
"""

import errno
import os
import stat
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from disk import (BLOCK_SIZE, DIRENT_SIZE, DOUBLE_START, MAX_FILE_BLOCKS, NUM_DIRECT,  # noqa: E402
                  ROOT_INO, SINGLE_START, Disk, Inode, pack_dirent, unpack_dirent)
from mkfs import mkfs, parse_size  # noqa: E402

FILE = stat.S_IFREG | 0o644
DIR = stat.S_IFDIR | 0o755


class DiskTestCase(unittest.TestCase):
    SIZE = 2 * 1024 * 1024        # 2 MiB = 512 blocks
    INODES = 64

    def setUp(self):
        fd, self.path = tempfile.mkstemp(suffix=".img")
        os.close(fd)
        mkfs(self.path, self.SIZE, self.INODES)
        self.d = Disk(self.path)

    def tearDown(self):
        self.d.close()
        os.remove(self.path)

    def reopen(self):
        self.d.close()
        self.d = Disk(self.path)

    def assertHealthy(self):
        self.assertEqual(self.d.check(), [])


class TestMkfs(DiskTestCase):
    def test_layout(self):
        sb = self.d.sb
        self.assertEqual(sb.total_blocks, self.SIZE // BLOCK_SIZE)
        self.assertEqual(sb.total_inodes, self.INODES)
        self.assertEqual(sb.inode_bitmap_start, 1)
        self.assertLess(sb.data_start, sb.total_blocks)
        self.assertEqual(os.path.getsize(self.path), self.SIZE)
        self.assertHealthy()

    def test_root_directory(self):
        root = self.d.read_inode(ROOT_INO)
        self.assertTrue(root.is_dir)
        self.assertEqual(root.nlink, 2)
        self.assertEqual(root.size, 2 * DIRENT_SIZE)
        data = self.d.read_block(root.direct[0])
        self.assertEqual(unpack_dirent(data, 0), (ROOT_INO, "."))
        self.assertEqual(unpack_dirent(data, DIRENT_SIZE), (ROOT_INO, ".."))
        self.assertEqual(unpack_dirent(data, 2 * DIRENT_SIZE)[0], 0)   # empty slot

    def test_free_counts_after_mkfs(self):
        sb = self.d.sb
        self.assertEqual(sb.free_blocks, sb.data_blocks - 1)     # root dir block
        self.assertEqual(sb.free_inodes, self.INODES - 2)        # 0 reserved, 1 root

    def test_too_small(self):
        with self.assertRaises(ValueError):
            mkfs(self.path + ".tiny", 8 * BLOCK_SIZE)

    def test_bad_magic(self):
        self.d.close()
        with open(self.path, "r+b") as f:
            f.write(b"\0\0\0\0")
        with self.assertRaises(ValueError):
            Disk(self.path)
        mkfs(self.path, self.SIZE, self.INODES)
        self.d = Disk(self.path)

    def test_parse_size(self):
        self.assertEqual(parse_size("16M"), 16 * 2 ** 20)
        self.assertEqual(parse_size("1G"), 2 ** 30)
        self.assertEqual(parse_size("64MiB"), 64 * 2 ** 20)
        self.assertEqual(parse_size("8192"), 8192)


class TestBlocks(DiskTestCase):
    def test_read_write_roundtrip(self):
        b = self.d.alloc_block()
        payload = os.urandom(BLOCK_SIZE)
        self.d.write_block(b, payload)
        self.assertEqual(self.d.read_block(b), payload)

    def test_short_write_is_padded(self):
        b = self.d.alloc_block()
        self.d.write_block(b, b"hello")
        data = self.d.read_block(b)
        self.assertEqual(data[:5], b"hello")
        self.assertEqual(data[5:], bytes(BLOCK_SIZE - 5))

    def test_bad_writes(self):
        b = self.d.alloc_block()
        with self.assertRaises(ValueError):
            self.d.write_block(b, bytes(BLOCK_SIZE + 1))
        with self.assertRaises(ValueError):
            self.d.write_block(0, b"x")                     # superblock protected
        with self.assertRaises(ValueError):
            self.d.read_block(self.d.sb.total_blocks)       # out of range

    def test_alloc_is_zeroed_and_unique(self):
        b1 = self.d.alloc_block()
        self.d.write_block(b1, b"\xff" * BLOCK_SIZE)
        self.d.free_block(b1)
        seen = set()
        for _ in range(20):
            b = self.d.alloc_block()
            self.assertNotIn(b, seen)
            self.assertGreaterEqual(b, self.d.sb.data_start)
            self.assertEqual(self.d.read_block(b), bytes(BLOCK_SIZE))
            seen.add(b)

    def test_free_and_counts(self):
        before = self.d.sb.free_blocks
        b = self.d.alloc_block()
        self.assertEqual(self.d.sb.free_blocks, before - 1)
        self.assertTrue(self.d.is_block_used(b))
        self.d.free_block(b)
        self.assertEqual(self.d.sb.free_blocks, before)
        self.assertFalse(self.d.is_block_used(b))

    def test_double_free_and_metadata_free(self):
        b = self.d.alloc_block()
        self.d.free_block(b)
        with self.assertRaises(ValueError):
            self.d.free_block(b)
        with self.assertRaises(ValueError):
            self.d.free_block(1)

    def test_fill_disk_enospc(self):
        got = []
        with self.assertRaises(OSError) as cm:
            while True:
                got.append(self.d.alloc_block())
        self.assertEqual(cm.exception.errno, errno.ENOSPC)
        self.assertEqual(self.d.sb.free_blocks, 0)
        self.assertEqual(len(got), self.d.sb.data_blocks - 1)
        for b in got:
            self.d.free_block(b)
        self.assertEqual(self.d.sb.free_blocks, self.d.sb.data_blocks - 1)
        self.assertHealthy()


class TestInodes(DiskTestCase):
    def test_alloc_read_write(self):
        ino = self.d.alloc_inode(FILE)
        self.assertNotIn(ino, (0, ROOT_INO))
        n = self.d.read_inode(ino)
        self.assertTrue(n.is_file)
        self.assertEqual((n.nlink, n.size), (1, 0))
        self.assertGreater(n.mtime, 0)
        n.size = 1234
        n.mode = stat.S_IFREG | 0o600
        n.direct[3] = 77
        self.d.write_inode(ino, n)
        self.assertEqual(self.d.read_inode(ino), n)

    def test_dir_nlink(self):
        ino = self.d.alloc_inode(DIR)
        self.assertEqual(self.d.read_inode(ino).nlink, 2)

    def test_free_inode(self):
        before = self.d.sb.free_inodes
        ino = self.d.alloc_inode(FILE)
        self.d.free_inode(ino)
        self.assertEqual(self.d.sb.free_inodes, before)
        with self.assertRaises(OSError) as cm:
            self.d.read_inode(ino)
        self.assertEqual(cm.exception.errno, errno.ENOENT)
        with self.assertRaises(ValueError):
            self.d.free_inode(ROOT_INO)

    def test_free_inode_releases_blocks(self):
        before = self.d.sb.free_blocks
        ino = self.d.alloc_inode(FILE)
        n = self.d.read_inode(ino)
        for i in range(NUM_DIRECT + 5):            # uses the indirect block too
            self.d.bmap(n, i, allocate=True)
        self.d.write_inode(ino, n)
        self.assertEqual(self.d.sb.free_blocks, before - (NUM_DIRECT + 5 + 1))
        self.d.free_inode(ino)
        self.assertEqual(self.d.sb.free_blocks, before)
        self.assertHealthy()

    def test_inodes_run_out(self):
        with self.assertRaises(OSError) as cm:
            while True:
                self.d.alloc_inode(FILE)
        self.assertEqual(cm.exception.errno, errno.ENOSPC)
        self.assertEqual(self.d.sb.free_inodes, 0)
        self.assertHealthy()

    def test_bad_inode_numbers(self):
        for bad in (0, -1, self.INODES):
            with self.assertRaises(ValueError):
                self.d.read_inode(bad)
        with self.assertRaises(ValueError):
            self.d.alloc_inode(0o644)              # no file type

    def test_pack_unpack(self):
        n = Inode(mode=FILE, uid=5, gid=6, nlink=1, size=99, atime=1.5, mtime=2.5, ctime=3.5,
                  direct=list(range(1, 13)), indirect=40, double_indirect=41)
        raw = n.pack()
        self.assertEqual(len(raw), 128)
        self.assertEqual(Inode.unpack(raw), n)


class TestBmap(DiskTestCase):
    SIZE = 16 * 1024 * 1024    # enough blocks for double-indirect tests

    def test_holes_return_zero(self):
        n = self.d.read_inode(self.d.alloc_inode(FILE))
        for i in (0, SINGLE_START, DOUBLE_START, DOUBLE_START + 5000):
            self.assertEqual(self.d.bmap(n, i), 0)

    def test_all_levels(self):
        ino = self.d.alloc_inode(FILE)
        n = self.d.read_inode(ino)
        idxs = [0, NUM_DIRECT - 1, SINGLE_START, DOUBLE_START - 1, DOUBLE_START, DOUBLE_START + 1500]
        mapping = {i: self.d.bmap(n, i, allocate=True) for i in idxs}
        self.d.write_inode(ino, n)
        self.assertEqual(len(set(mapping.values())), len(idxs))
        for i, b in mapping.items():
            self.d.write_block(b, ("block %d" % i).encode())
        self.reopen()
        n = self.d.read_inode(ino)
        for i, b in mapping.items():
            self.assertEqual(self.d.bmap(n, i), b)
            self.assertTrue(self.d.read_block(b).startswith(("block %d" % i).encode()))
        self.assertHealthy()

    def test_too_big(self):
        n = self.d.read_inode(self.d.alloc_inode(FILE))
        with self.assertRaises(OSError) as cm:
            self.d.bmap(n, MAX_FILE_BLOCKS, allocate=True)
        self.assertEqual(cm.exception.errno, errno.EFBIG)

    def test_truncate_partial(self):
        ino = self.d.alloc_inode(FILE)
        n = self.d.read_inode(ino)
        before = self.d.sb.free_blocks
        count = DOUBLE_START + 10
        for i in range(count):
            self.d.bmap(n, i, allocate=True)
        self.d.write_inode(ino, n)
        # data + 1 single-indirect + 1 double + 1 inner pointer block
        self.assertEqual(before - self.d.sb.free_blocks, count + 3)

        freed = self.d.truncate_blocks(n, DOUBLE_START + 3)        # inside double region
        self.assertEqual(freed, 7)
        self.d.write_inode(ino, n)
        self.assertHealthy()

        self.d.truncate_blocks(n, 20)                               # inside single region
        self.d.write_inode(ino, n)
        self.assertEqual(n.double_indirect, 0)
        self.assertNotEqual(n.indirect, 0)
        self.assertEqual(before - self.d.sb.free_blocks, 20 + 1)
        self.assertEqual(self.d.bmap(n, 25), 0)
        self.assertNotEqual(self.d.bmap(n, 19), 0)
        self.assertHealthy()

        self.d.truncate_blocks(n, 0)
        self.d.write_inode(ino, n)
        self.assertEqual(self.d.sb.free_blocks, before)
        self.assertHealthy()

    def test_enospc_does_not_leak(self):
        ino = self.d.alloc_inode(FILE)
        n = self.d.read_inode(ino)
        hog = []
        while self.d.sb.free_blocks > 1:            # leave exactly one free block
            hog.append(self.d.alloc_block())
        # index in single-indirect region needs 2 blocks (pointer block + data) -> ENOSPC
        with self.assertRaises(OSError) as cm:
            self.d.bmap(n, SINGLE_START, allocate=True)
        self.assertEqual(cm.exception.errno, errno.ENOSPC)
        self.assertEqual(n.indirect, 0)
        self.assertEqual(self.d.sb.free_blocks, 1)
        for b in hog:
            self.d.free_block(b)
        self.d.write_inode(ino, n)
        self.assertHealthy()


class TestPersistenceAndDirents(DiskTestCase):
    def test_everything_survives_reopen(self):
        ino = self.d.alloc_inode(FILE)
        n = self.d.read_inode(ino)
        b = self.d.bmap(n, 0, allocate=True)
        n.size = 11
        self.d.write_inode(ino, n)
        self.d.write_block(b, b"hello world")
        sb_before = (self.d.sb.free_blocks, self.d.sb.free_inodes)
        self.reopen()
        self.assertEqual((self.d.sb.free_blocks, self.d.sb.free_inodes), sb_before)
        n2 = self.d.read_inode(ino)
        self.assertEqual(n2.size, 11)
        self.assertEqual(self.d.read_block(self.d.bmap(n2, 0))[:11], b"hello world")
        # allocator must not hand out the same block/inode again after reopen
        extra = self.d.alloc_block()
        self.assertNotEqual(extra, b)
        self.assertNotEqual(self.d.alloc_inode(FILE), ino)
        self.d.free_block(extra)
        self.assertHealthy()

    def test_dirent(self):
        raw = pack_dirent(42, "notes.txt")
        self.assertEqual(len(raw), DIRENT_SIZE)
        self.assertEqual(unpack_dirent(raw), (42, "notes.txt"))
        self.assertEqual(unpack_dirent(pack_dirent(7, "čćžšđ.txt")), (7, "čćžšđ.txt"))
        with self.assertRaises(OSError) as cm:
            pack_dirent(1, "x" * 61)
        self.assertEqual(cm.exception.errno, errno.ENAMETOOLONG)
        for bad in ("", "a/b"):
            with self.assertRaises(OSError):
                pack_dirent(1, bad)

    def test_statfs(self):
        s = self.d.statfs()
        self.assertEqual(s["f_bsize"], BLOCK_SIZE)
        self.assertEqual(s["f_bfree"], self.d.sb.free_blocks)
        self.assertEqual(s["f_namemax"], 60)

    def test_check_detects_corruption(self):
        ino = self.d.alloc_inode(FILE)
        n = self.d.read_inode(ino)
        n.direct[0] = self.d.read_inode(ROOT_INO).direct[0]   # steal root's block
        self.d.write_inode(ino, n)
        self.assertTrue(any("used by inode" in p for p in self.d.check()))


if __name__ == "__main__":
    unittest.main()
