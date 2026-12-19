from types import SimpleNamespace

import pytest

from mdtpdb.runtime.cgroup import CgroupV2Job
from mdtpdb.runtime.process_job import ProcessJob, configure_cgroup_root


def _cgroup_root(tmp_path):
    root = tmp_path / "cgroup"
    root.mkdir()
    (root / "cgroup.controllers").write_text("cpu memory\n")
    (root / "cgroup.subtree_control").write_text("memory\n")
    return root


def test_cgroup_v2_attach_sets_memory_limit_and_procs(tmp_path):
    root = _cgroup_root(tmp_path)
    job = CgroupV2Job.attach(
        root,
        pid=12345,
        memory_limit_mb=128,
        name="session",
    )
    group = root / "mdtpdb-session-12345"
    assert (group / "memory.max").read_text().strip() == str(128 * 1024 * 1024)
    assert (group / "memory.oom.group").read_text().strip() == "1"
    assert (group / "cgroup.procs").read_text().strip() == "12345"

    job.close()
    assert (group / "cgroup.kill").read_text().strip() == "1"


def test_cgroup_v2_prepare_root_sets_shared_memory_limit(tmp_path):
    root = _cgroup_root(tmp_path)
    (root / "cgroup.subtree_control").write_text("")
    parent = CgroupV2Job.prepare_root(root, 512)
    assert parent == root / "mdtpdb"
    assert (root / "cgroup.subtree_control").read_text().strip() == "+memory"
    assert (parent / "memory.max").read_text().strip() == str(512 * 1024 * 1024)
    assert (
        parent / "cgroup.subtree_control"
    ).read_text().strip() == "+memory"


def test_cgroup_v2_rejects_non_cgroup_directory(tmp_path):
    with pytest.raises(RuntimeError, match="not a cgroup v2 directory"):
        CgroupV2Job.attach(tmp_path, pid=1)


def test_process_job_uses_configured_cgroup_when_linux(
    monkeypatch,
    tmp_path,
):
    import mdtpdb.runtime.process_job as process_job

    root = _cgroup_root(tmp_path)
    configure_cgroup_root(str(root))
    monkeypatch.setattr(process_job, "_WINDOWS", False)
    monkeypatch.setattr(process_job, "_LINUX", True)
    process = SimpleNamespace(pid=4242)
    try:
        job = ProcessJob.attach(
            process,
            memory_limit_mb=64,
            name="session",
        )
        assert job is not None
        group = root / "mdtpdb-session-4242"
        assert (group / "cgroup.procs").read_text().strip() == "4242"
        job.close()
        assert (group / "cgroup.kill").read_text().strip() == "1"
    finally:
        configure_cgroup_root(None)
