"""Copy one optional regular file from a stopped Docker container to a trusted path."""

import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path


def copy_member(archive, output, limit):
    """Read contents only. Container filenames, links and modes are never applied."""
    member = archive.next()
    if member is None or member.type not in (tarfile.REGTYPE, tarfile.AREGTYPE) or member.size > limit:
        raise ValueError("expected one regular file within the size limit")
    with archive.extractfile(member) as stream:
        shutil.copyfileobj(stream, output)
    if archive.next() is not None:
        raise ValueError("unexpected additional archive member")


def collect(source, destination, limit):
    with tempfile.TemporaryFile() as errors:
        with subprocess.Popen(["docker", "cp", source, "-"], stdout=subprocess.PIPE, stderr=errors) as proc:
            try:
                # A missing solver output is a valid Nop input; other Docker failures are errors.
                if not proc.stdout.peek(1):
                    status = proc.wait()
                    errors.seek(0)
                    message = errors.read(4096).decode(errors="replace")
                    if status and "could not find the file" in message.lower():
                        return
                    raise ValueError(message or "empty docker cp response")
                with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
                    staged = Path(tmp) / "output"
                    with staged.open("wb") as data, tarfile.open(fileobj=proc.stdout, mode="r|") as archive:
                        copy_member(archive, data, limit)
                    while proc.stdout.read(65536):
                        pass
                    if proc.wait():
                        raise ValueError("docker cp did not finish")
                    staged.replace(destination)
            finally:
                proc.stdout.close()
                if proc.poll() is None:
                    proc.kill()


if __name__ == "__main__":
    collect(sys.argv[1], Path(sys.argv[2]), int(sys.argv[3]))
