import argparse
import errno
import os
import stat
import time

import pyfuse3
import trio

from disk import Disk, ROOT_INO, BLOCK_SIZE
from filesystem import FileSystem


class FuseOperations(pyfuse3.Operations):
    def __init__(self, fs, disk):
        super().__init__()
        self.fs = fs
        self.disk = disk
        self.paths = {ROOT_INO: "/"}
        self.next_fh = ROOT_INO
        self.handles = {}

    def _path(self, parent_inode, name):
        parent = self.paths.get(parent_inode)
        if parent is None:
            raise pyfuse3.FUSEError(errno.ENOENT)
        name = os.fsdecode(name)
        return os.path.join(parent, name).replace("\\", "/")

    def _attributes(self, inode_number):
        inode = self.disk.read_inode(inode_number)
        attr = pyfuse3.EntryAttributes()
        attr.st_ino = inode_number
        attr.st_mode = inode.mode
        attr.st_uid = inode.uid
        attr.st_gid = inode.gid
        attr.st_nlink = inode.nlink
        attr.st_size = inode.size
        attr.st_atime_ns = int(inode.atime * 1_000_000_000)
        attr.st_mtime_ns = int(inode.mtime * 1_000_000_000)
        attr.st_ctime_ns = int(inode.ctime * 1_000_000_000)
        attr.st_blksize = BLOCK_SIZE
        attr.st_blocks = (inode.size + 511) // 512
        attr.entry_timeout = 1
        attr.attr_timeout = 1
        return attr

    async def lookup(self, parent_inode, name, ctx):
        path = self._path(parent_inode, name)
        try:
            ino = self.fs.lookup(path)
            self.paths[ino] = path
            return self._attributes(ino)
        except OSError as exc:
            raise pyfuse3.FUSEError(exc.errno or errno.EIO)

    async def getattr(self, inode, ctx):
        try:
            return self._attributes(inode)
        except OSError as exc:
            raise pyfuse3.FUSEError(exc.errno or errno.EIO)

    async def opendir(self, inode, ctx):
        if inode not in self.paths:
            raise pyfuse3.FUSEError(errno.ENOENT)
        return inode

    async def readdir(self, fh, start_id, token):
        path = self.paths.get(fh)
        if path is None:
            raise pyfuse3.FUSEError(errno.ENOENT)
        try:
            names = self.fs.list_dir(path)
            for index, name in enumerate(names):
                next_id = index + 1
                if next_id <= start_id:
                    continue
                child_path = os.path.join(path, name).replace("\\", "/")
                ino = self.fs.lookup(child_path)
                self.paths[ino] = child_path
                if not pyfuse3.readdir_reply(
                    token, os.fsencode(name), self._attributes(ino), next_id
                ):
                    break
        except OSError as exc:
            raise pyfuse3.FUSEError(exc.errno or errno.EIO)

    async def create(self, parent_inode, name, mode, flags, ctx):
        path = self._path(parent_inode, name)
        try:
            ino = self.fs.create_file(path, mode=mode)
            self.paths[ino] = path
            info = pyfuse3.FileInfo(fh=ino)
            info.direct_io = True
            return info, self._attributes(ino)
        except OSError as exc:
            raise pyfuse3.FUSEError(exc.errno or errno.EIO)

    async def open(self, inode, flags, ctx):
        if inode not in self.paths:
            raise pyfuse3.FUSEError(errno.ENOENT)
        info = pyfuse3.FileInfo(fh=inode)
        info.direct_io = True
        return info

    async def read(self, fh, off, size):
        try:
            path = self.paths[fh]
            return self.fs.read_file(path, size=size, offset=off)
        except OSError as exc:
            raise pyfuse3.FUSEError(exc.errno or errno.EIO)

    async def write(self, fh, off, buf):
        try:
            path = self.paths[fh]
            return self.fs.write_file(path, buf, offset=off)
        except OSError as exc:
            raise pyfuse3.FUSEError(exc.errno or errno.EIO)

    async def mkdir(self, parent_inode, name, mode, ctx):
        path = self._path(parent_inode, name)
        try:
            ino = self.fs.make_dir(path, mode=mode)
            self.paths[ino] = path
            return self._attributes(ino)
        except OSError as exc:
            raise pyfuse3.FUSEError(exc.errno or errno.EIO)

    async def unlink(self, parent_inode, name, ctx):
        path = self._path(parent_inode, name)
        try:
            ino = self.fs.lookup(path)
            self.fs.remove(path)
            self.paths.pop(ino, None)
        except OSError as exc:
            raise pyfuse3.FUSEError(exc.errno or errno.EIO)

    async def rmdir(self, parent_inode, name, ctx):
        path = self._path(parent_inode, name)
        try:
            ino = self.fs.lookup(path)
            self.fs.rmdir(path)
            self.paths.pop(ino, None)
        except OSError as exc:
            raise pyfuse3.FUSEError(exc.errno or errno.EIO)

    async def setattr(self, inode, attr, fields, fh, ctx):
        path = self.paths.get(inode)
        if path is None:
            raise pyfuse3.FUSEError(errno.ENOENT)
        try:
            if fields.update_size:
                self.fs.truncate(path, attr.st_size)
            current = self.disk.read_inode(inode)
            if fields.update_mode:
                current.mode = attr.st_mode
            if fields.update_uid:
                current.uid = attr.st_uid
            if fields.update_gid:
                current.gid = attr.st_gid
            if fields.update_atime:
                current.atime = attr.st_atime_ns / 1_000_000_000
            if fields.update_mtime:
                current.mtime = attr.st_mtime_ns / 1_000_000_000
            if fields.update_ctime:
                current.ctime = attr.st_ctime_ns / 1_000_000_000
            self.disk.write_inode(inode, current)
            return self._attributes(inode)
        except OSError as exc:
            raise pyfuse3.FUSEError(exc.errno or errno.EIO)

    async def statfs(self, ctx):
        values = self.fs.statfs()
        result = pyfuse3.StatvfsData()
        for key, value in values.items():
            setattr(result, key, value)
        return result

    async def fsync(self, fh, datasync):
        self.fs.sync()

    async def flush(self, fh):
        self.fs.sync()

    async def release(self, fh):
        self.fs.sync()


def main():
    parser = argparse.ArgumentParser(description="Mount the custom user-space filesystem")
    parser.add_argument("disk_image", help="Path to the filesystem image")
    parser.add_argument("mountpoint", help="Directory where the filesystem will be mounted")
    args = parser.parse_args()

    os.makedirs(args.mountpoint, exist_ok=True)

    with Disk(args.disk_image) as disk:
        fs = FileSystem(disk)
        operations = FuseOperations(fs, disk)
        pyfuse3.init(operations, args.mountpoint, options=set())

        try:
            trio.run(pyfuse3.main)
        finally:
            pyfuse3.close(unmount=True)
            fs.sync()


if __name__ == "__main__":
    main()
