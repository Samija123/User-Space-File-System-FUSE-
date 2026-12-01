
"""
filesystem.py - Part 2 (files and directories)

Uses the storage layer implemented in disk.py.
"""

import errno
import os
import stat
import time

from disk import (
    Disk,
    Inode,
    BLOCK_SIZE,
    ROOT_INO,
    DIRENT_SIZE,
    pack_dirent,
    unpack_dirent,
)


class FileSystem:
    """High-level file and directory operations."""

    def __init__(self, disk):
        # disk must be an already opened Disk object.
        self.disk = disk

    # ---------------------------------------------------------
    # Path handling
    # ---------------------------------------------------------

    def _parts(self, path):
        if not isinstance(path, str):
            raise OSError(errno.EINVAL, "Path must be a string")

        if "\0" in path:
            raise OSError(errno.EINVAL, "Invalid path")

        return [part for part in path.split("/") if part not in ("", ".")]

    def _resolve(self, path):
        """Return the inode number belonging to a path."""
        current = ROOT_INO

        for part in self._parts(path):
            if part == "..":
                current = self._find_entry(current, "..")
                continue

            inode = self.disk.read_inode(current)

            if not inode.is_dir:
                raise OSError(errno.ENOTDIR, "Not a directory", path)

            current = self._find_entry(current, part)

        return current

    def _resolve_parent(self, path):
        parts = self._parts(path)

        if not parts:
            raise OSError(errno.EINVAL, "Operation not allowed on root")

        name = parts[-1]

        if name in (".", ".."):
            raise OSError(errno.EINVAL, "Invalid file name")

        # Validate the name and its maximum length.
        pack_dirent(1, name)

        parent_path = "/".join(parts[:-1])
        parent_ino = self._resolve(parent_path)

        parent = self.disk.read_inode(parent_ino)

        if not parent.is_dir:
            raise OSError(errno.ENOTDIR, "Parent is not a directory")

        return parent_ino, name

    # ---------------------------------------------------------
    # Directory entry handling
    # ---------------------------------------------------------

    def _directory_entries(self, dir_ino):
        """Return all non-empty entries as (inode_number, name)."""
        directory = self.disk.read_inode(dir_ino)

        if not directory.is_dir:
            raise OSError(errno.ENOTDIR, "Not a directory")

        entries = []

        for offset in range(0, directory.size, DIRENT_SIZE):
            block_index = offset // BLOCK_SIZE
            block_offset = offset % BLOCK_SIZE

            block_no = self.disk.bmap(directory, block_index)

            if block_no == 0:
                continue

            block = self.disk.read_block(block_no)
            ino, name = unpack_dirent(block, block_offset)

            if ino != 0:
                entries.append((ino, name))

        return entries

    def _find_entry(self, dir_ino, name):
        for ino, entry_name in self._directory_entries(dir_ino):
            if entry_name == name:
                return ino

        raise OSError(errno.ENOENT, "Entry not found: " + name)

    def _write_directory_entry(self, dir_ino, slot, data):
        directory = self.disk.read_inode(dir_ino)

        offset = slot * DIRENT_SIZE
        block_index = offset // BLOCK_SIZE
        block_offset = offset % BLOCK_SIZE

        block_no = self.disk.bmap(
            directory,
            block_index,
            allocate=True
        )

        # Save any newly allocated block pointers.
        self.disk.write_inode(dir_ino, directory)

        block = bytearray(self.disk.read_block(block_no))
        block[block_offset:block_offset + DIRENT_SIZE] = data

        self.disk.write_block(block_no, block)

        new_size = max(directory.size, offset + DIRENT_SIZE)

        if new_size != directory.size:
            directory.size = new_size
            directory.touch(mtime=True, ctime=True)
            self.disk.write_inode(dir_ino, directory)

    def _add_entry(self, dir_ino, name, target_ino):
        pack_dirent(target_ino, name)

        for existing_ino, existing_name in self._directory_entries(dir_ino):
            if existing_name == name:
                raise OSError(
                    errno.EEXIST,
                    "Entry already exists: " + name
                )

        directory = self.disk.read_inode(dir_ino)

        # Reuse an empty directory slot when possible.
        for slot in range(directory.size // DIRENT_SIZE):
            offset = slot * DIRENT_SIZE
            block_index = offset // BLOCK_SIZE
            block_offset = offset % BLOCK_SIZE

            block_no = self.disk.bmap(directory, block_index)

            if block_no == 0:
                continue

            block = self.disk.read_block(block_no)
            old_ino, _ = unpack_dirent(block, block_offset)

            if old_ino == 0:
                self._write_directory_entry(
                    dir_ino,
                    slot,
                    pack_dirent(target_ino, name)
                )
                return

        # No empty slot: append a new entry.
        slot = directory.size // DIRENT_SIZE

        self._write_directory_entry(
            dir_ino,
            slot,
            pack_dirent(target_ino, name)
        )

    def _remove_entry(self, dir_ino, name):
        directory = self.disk.read_inode(dir_ino)

        for slot in range(directory.size // DIRENT_SIZE):
            offset = slot * DIRENT_SIZE
            block_index = offset // BLOCK_SIZE
            block_offset = offset % BLOCK_SIZE

            block_no = self.disk.bmap(directory, block_index)

            if block_no == 0:
                continue

            block = self.disk.read_block(block_no)
            ino, entry_name = unpack_dirent(block, block_offset)

            if ino != 0 and entry_name == name:
                self._write_directory_entry(
                    dir_ino,
                    slot,
                    bytes(DIRENT_SIZE)
                )
                return ino

        raise OSError(errno.ENOENT, "Entry not found: " + name)

    # ---------------------------------------------------------
    # Public path operations
    # ---------------------------------------------------------

    def lookup(self, path):
        """Find a file or directory and return its inode number."""
        return self._resolve(path)

    def list_dir(self, path="/"):
        """Return the names inside a directory."""
        dir_ino = self._resolve(path)
        inode = self.disk.read_inode(dir_ino)

        if not inode.is_dir:
            raise OSError(errno.ENOTDIR, "Not a directory", path)

        return [
            name
            for ino, name in self._directory_entries(dir_ino)
        ]

    # ---------------------------------------------------------
    # File creation
    # ---------------------------------------------------------

    def create_file(self, path, mode=0o644):
        """Create an empty regular file and return its inode number."""
        parent_ino, name = self._resolve_parent(path)

        try:
            self._find_entry(parent_ino, name)
        except OSError as error:
            if error.errno != errno.ENOENT:
                raise
        else:
            raise OSError(errno.EEXIST, "File already exists", path)

        ino = self.disk.alloc_inode(stat.S_IFREG | mode)

        try:
            self._add_entry(parent_ino, name, ino)

            parent = self.disk.read_inode(parent_ino)
            parent.touch(mtime=True, ctime=True)
            self.disk.write_inode(parent_ino, parent)

            return ino

        except Exception:
            self.disk.free_inode(ino)
            raise

    # ---------------------------------------------------------
    # Directory creation
    # ---------------------------------------------------------

    def make_dir(self, path, mode=0o755):
        """Create a directory containing '.' and '..'."""
        parent_ino, name = self._resolve_parent(path)

        try:
            self._find_entry(parent_ino, name)
        except OSError as error:
            if error.errno != errno.ENOENT:
                raise
        else:
            raise OSError(errno.EEXIST, "Directory already exists", path)

        new_ino = self.disk.alloc_inode(stat.S_IFDIR | mode)

        try:
            # Every directory contains references to itself and its parent.
            self._add_entry(new_ino, ".", new_ino)
            self._add_entry(new_ino, "..", parent_ino)

            self._add_entry(parent_ino, name, new_ino)

            # A new subdirectory increases the parent's link count.
            parent = self.disk.read_inode(parent_ino)
            parent.nlink += 1
            parent.touch(mtime=True, ctime=True)
            self.disk.write_inode(parent_ino, parent)

            return new_ino

        except Exception:
            self.disk.free_inode(new_ino)
            raise

    # Convenient alias.
    mkdir = make_dir

    # ---------------------------------------------------------
    # File reading
    # ---------------------------------------------------------

    def read_file(self, path, size=-1, offset=0):
        """Read bytes from a file, starting at the requested offset."""
        if offset < 0:
            raise OSError(errno.EINVAL, "Negative offset")

        if size < -1:
            raise OSError(errno.EINVAL, "Invalid read size")

        ino = self._resolve(path)
        inode = self.disk.read_inode(ino)

        if not inode.is_file:
            raise OSError(errno.EISDIR, "Cannot read a directory", path)

        if offset >= inode.size:
            return b""

        if size == -1:
            size = inode.size - offset
        else:
            size = min(size, inode.size - offset)

        result = bytearray()
        remaining = size
        position = offset

        while remaining > 0:
            block_index = position // BLOCK_SIZE
            block_offset = position % BLOCK_SIZE

            amount = min(
                remaining,
                BLOCK_SIZE - block_offset
            )

            block_no = self.disk.bmap(inode, block_index)

            if block_no == 0:
                # An unallocated block is a sparse zero-filled region.
                result.extend(bytes(amount))
            else:
                block = self.disk.read_block(block_no)
                result.extend(
                    block[block_offset:block_offset + amount]
                )

            position += amount
            remaining -= amount

        inode.touch(atime=True)
        self.disk.write_inode(ino, inode)

        return bytes(result)

    # ---------------------------------------------------------
    # File writing
    # ---------------------------------------------------------

    def write_file(self, path, data, offset=0):
        """Write bytes to a file at an arbitrary offset."""
        if offset < 0:
            raise OSError(errno.EINVAL, "Negative offset")

        if isinstance(data, str):
            data = data.encode("utf-8")
        else:
            data = bytes(data)

        ino = self._resolve(path)
        inode = self.disk.read_inode(ino)

        if not inode.is_file:
            raise OSError(errno.EISDIR, "Cannot write to a directory", path)

        if not data:
            return 0

        position = offset
        data_position = 0
        remaining = len(data)

        while remaining > 0:
            block_index = position // BLOCK_SIZE
            block_offset = position % BLOCK_SIZE

            amount = min(
                remaining,
                BLOCK_SIZE - block_offset
            )

            block_no = self.disk.bmap(
                inode,
                block_index,
                allocate=True
            )

            # Save new direct/indirect pointers.
            self.disk.write_inode(ino, inode)

            block = bytearray(self.disk.read_block(block_no))

            block[block_offset:block_offset + amount] = (
                data[data_position:data_position + amount]
            )

            self.disk.write_block(block_no, block)

            position += amount
            data_position += amount
            remaining -= amount

        inode.size = max(inode.size, offset + len(data))
        inode.touch(mtime=True, ctime=True)
        self.disk.write_inode(ino, inode)

        return len(data)

    # ---------------------------------------------------------
    # Truncation
    # ---------------------------------------------------------

    def truncate(self, path, new_size=0):
        """Change a file's size and release blocks when shrinking."""
        if new_size < 0:
            raise OSError(errno.EINVAL, "Negative file size")

        ino = self._resolve(path)
        inode = self.disk.read_inode(ino)

        if not inode.is_file:
            raise OSError(errno.EISDIR, "Cannot truncate a directory")

        old_size = inode.size

        if new_size < old_size:
            # Zero the unused tail of the last retained block.
            if new_size > 0 and new_size % BLOCK_SIZE:
                block_index = new_size // BLOCK_SIZE
                block_offset = new_size % BLOCK_SIZE

                block_no = self.disk.bmap(inode, block_index)

                if block_no != 0:
                    block = bytearray(self.disk.read_block(block_no))
                    block[block_offset:] = bytes(BLOCK_SIZE - block_offset)
                    self.disk.write_block(block_no, block)

            first_free_block = (
                new_size + BLOCK_SIZE - 1
            ) // BLOCK_SIZE

            self.disk.truncate_blocks(inode, first_free_block)

        inode.size = new_size
        inode.touch(mtime=True, ctime=True)
        self.disk.write_inode(ino, inode)

        return 0

    # ---------------------------------------------------------
    # File deletion
    # ---------------------------------------------------------

    def remove(self, path):
        """Remove a regular file."""
        parent_ino, name = self._resolve_parent(path)
        ino = self._find_entry(parent_ino, name)

        inode = self.disk.read_inode(ino)

        if not inode.is_file:
            if inode.is_dir:
                raise OSError(errno.EISDIR, "Use rmdir for directories")
            raise OSError(errno.EINVAL, "Not a regular file")

        self._remove_entry(parent_ino, name)

        inode.nlink -= 1
        inode.touch(ctime=True)

        if inode.nlink <= 0:
            self.disk.free_inode(ino)
        else:
            self.disk.write_inode(ino, inode)

        parent = self.disk.read_inode(parent_ino)
        parent.touch(mtime=True, ctime=True)
        self.disk.write_inode(parent_ino, parent)

        return 0

    # Convenient alias.
    unlink = remove

    # ---------------------------------------------------------
    # Directory deletion
    # ---------------------------------------------------------

    def rmdir(self, path):
        """Remove an empty directory."""
        parent_ino, name = self._resolve_parent(path)
        ino = self._find_entry(parent_ino, name)

        if ino == ROOT_INO:
            raise OSError(errno.EBUSY, "Cannot remove root directory")

        directory = self.disk.read_inode(ino)

        if not directory.is_dir:
            raise OSError(errno.ENOTDIR, "Not a directory")

        contents = [
            entry_name
            for entry_ino, entry_name in self._directory_entries(ino)
            if entry_name not in (".", "..")
        ]

        if contents:
            raise OSError(errno.ENOTEMPTY, "Directory is not empty", path)

        self._remove_entry(parent_ino, name)

        parent = self.disk.read_inode(parent_ino)
        parent.nlink = max(0, parent.nlink - 1)
        parent.touch(mtime=True, ctime=True)
        self.disk.write_inode(parent_ino, parent)

        self.disk.free_inode(ino)

        return 0

    # ---------------------------------------------------------
    # Disk information
    # ---------------------------------------------------------

    def statfs(self):
        """Return storage information from the underlying disk."""
        return self.disk.statfs()

    def sync(self):
        """Flush changes to the disk image."""
        self.disk.sync()
