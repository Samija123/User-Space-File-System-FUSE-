
import os
from mkfs import mkfs
from disk import Disk, BLOCK_SIZE
from filesystem import FileSystem


IMAGE = "part2_test.img"


def test_part2():
    # Create a separate disk image for testing.
    if os.path.exists(IMAGE):
        os.remove(IMAGE)

    mkfs(IMAGE)

    try:
        with Disk(IMAGE) as disk:
            fs = FileSystem(disk)

            print("1. Testing directory creation...")
            fs.make_dir("/docs")
            assert "docs" in fs.list_dir("/")
            print("   OK")

            print("2. Testing file creation...")
            fs.create_file("/docs/test.txt")
            assert "test.txt" in fs.list_dir("/docs")
            print("   OK")

            print("3. Testing writing and reading...")
            fs.write_file("/docs/test.txt", b"Hello World")
            result = fs.read_file("/docs/test.txt")
            assert result == b"Hello World"
            print("   OK")

            print("4. Testing writing across blocks...")
            fs.write_file("/docs/test.txt", b"ABCDEF", BLOCK_SIZE - 2)
            result = fs.read_file("/docs/test.txt", 6, BLOCK_SIZE - 2)
            assert result == b"ABCDEF"
            print("   OK")

            print("5. Testing truncate...")
            fs.truncate("/docs/test.txt", 5)
            result = fs.read_file("/docs/test.txt")
            assert result == b"Hello"
            print("   OK")

            print("6. Testing file deletion...")
            fs.remove("/docs/test.txt")
            assert "test.txt" not in fs.list_dir("/docs")
            print("   OK")

            print("7. Testing directory deletion...")
            fs.rmdir("/docs")
            assert "docs" not in fs.list_dir("/")
            print("   OK")

            print("8. Testing sync...")
            fs.sync()
            print("   OK")

        print("\nALL PART 2 TESTS PASSED!")

    finally:
        if os.path.exists(IMAGE):
            os.remove(IMAGE)


if __name__ == "__main__":
    test_part2()
