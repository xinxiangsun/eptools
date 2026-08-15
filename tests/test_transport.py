from eptools.models import HostProfile
from eptools.transport import SSHTransport


class FakeSFTP:
    def __init__(self):
        self.paths = {"/", "/NFS", "/NFS/ep-pipeline"}
        self.created = []
        self.chmod_calls = []

    def stat(self, path):
        if path not in self.paths:
            raise OSError(path)
        return object()

    def mkdir(self, path):
        self.paths.add(path)
        self.created.append(path)

    def chmod(self, path, mode):
        self.chmod_calls.append((path, mode))


def test_mkdir_only_chmods_the_requested_final_directory():
    transport = SSHTransport(HostProfile(alias="server"))
    fake = FakeSFTP()
    transport._client = object()
    transport._sftp = fake
    transport.mkdir("/NFS/ep-pipeline/jobs/observer1", mode=0o700)
    assert fake.created == ["/NFS/ep-pipeline/jobs", "/NFS/ep-pipeline/jobs/observer1"]
    assert fake.chmod_calls == [("/NFS/ep-pipeline/jobs/observer1", 0o700)]
