import pytest

from mdtpdb.runtime.config import SessionsConfig, WorkersConfig
from mdtpdb.runtime.cpu_topology import CpuTopology, auto_threads_for_physical
from mdtpdb.runtime.resources import (
    MB,
    MIN_SESSION_MEMORY,
    ResourceLimitError,
    ResourceManager,
    format_bytes,
    parse_resource_setting,
    parse_size,
    plan_resources,
)

TOTAL_MEMORY = 8 * 1024**3
TOPO_24_12 = CpuTopology(
    logical_cpus=24,
    physical_cpus=12,
    usable_logical_cpus=24,
    usable_physical_cpus=12,
    source="test",
)


@pytest.mark.parametrize(
    "physical,expected",
    [
        (1, 1),
        (4, 4),
        (5, 3),
        (6, 3),
        (7, 4),
        (16, 4),
        (17, 8),
        (32, 8),
        (33, 16),
    ],
)
def test_auto_threads_by_physical_cores(physical, expected):
    assert auto_threads_for_physical(physical) == expected


def test_plan_uses_host_fallback_and_physical_cpu_ratio():
    plan = plan_resources(
        SessionsConfig(),
        WorkersConfig(),
        total_memory=TOTAL_MEMORY,
        topology=TOPO_24_12,
    )

    available = int(TOTAL_MEMORY * 0.8)
    assert plan.total_memory_bytes == TOTAL_MEMORY
    assert plan.logical_cpus == 24
    assert plan.physical_cpus == 12
    assert plan.usable_logical_cpus == 24
    assert plan.usable_physical_cpus == 12
    assert plan.available_worker_memory_bytes == available
    assert plan.available_worker_memory_source == "host"
    assert plan.threads_per_session == 4
    assert plan.threads_source == "auto"
    assert plan.memory_per_session_bytes == int(available * 4 / 12)
    assert plan.memory_source == "auto"


def test_process_memory_limit_wins_over_cgroup():
    plan = plan_resources(
        SessionsConfig(),
        WorkersConfig(process_memory_mb=4096, cgroup_memory_mb=24576),
        total_memory=TOTAL_MEMORY,
        topology=TOPO_24_12,
    )

    assert plan.available_worker_memory_bytes == 4096 * MB
    assert plan.available_worker_memory_source == "process"
    assert plan.memory_per_session_bytes == int(4096 * MB * 4 / 12)


def test_cgroup_memory_is_used_when_no_process_limit():
    plan = plan_resources(
        SessionsConfig(),
        WorkersConfig(cgroup_memory_mb=24576),
        total_memory=TOTAL_MEMORY,
        topology=TOPO_24_12,
    )

    assert plan.available_worker_memory_bytes == 24576 * MB
    assert plan.available_worker_memory_source == "cgroup"


def test_manual_session_memory_and_threads_override_auto():
    plan = plan_resources(
        SessionsConfig(memory_per_session_mb=256, threads_per_session=3),
        WorkersConfig(),
        total_memory=TOTAL_MEMORY,
        topology=TOPO_24_12,
    )

    assert plan.threads_per_session == 3
    assert plan.threads_source == "manual"
    assert plan.memory_per_session_bytes == 256 * MB
    assert plan.memory_source == "manual"


def test_requested_memory_and_threads_override_plan():
    plan = plan_resources(
        SessionsConfig(),
        WorkersConfig(),
        total_memory=TOTAL_MEMORY,
        topology=TOPO_24_12,
    )

    limits = plan.limits_for(
        requested_memory_bytes=2 * 1024**3,
        requested_threads=6,
    )

    assert limits.memory_bytes == 2 * 1024**3
    assert limits.threads == 6
    assert limits.mode == "requested"


def test_auto_limits_ignore_active_query_count():
    plan = plan_resources(
        SessionsConfig(),
        WorkersConfig(),
        total_memory=TOTAL_MEMORY,
        topology=TOPO_24_12,
    )

    first = plan.limits_for(1)
    many = plan.limits_for(100)

    assert first == many
    assert first.mode == "auto"


def test_unknown_memory_means_no_limit():
    plan = plan_resources(
        SessionsConfig(),
        WorkersConfig(),
        total_memory=0,
        topology=TOPO_24_12,
    )

    assert plan.total_memory_bytes == 0
    assert plan.available_worker_memory_bytes == 0
    assert plan.memory_per_session_bytes == 0
    assert plan.memory_source == "none"


def test_small_worker_budget_uses_exact_ratio():
    plan = plan_resources(
        SessionsConfig(),
        WorkersConfig(process_memory_mb=128),
        total_memory=TOTAL_MEMORY,
        topology=CpuTopology(24, 12, 24, 12, "test"),
    )

    assert plan.memory_per_session_bytes == int(128 * MB * 4 / 12)
    assert plan.memory_per_session_bytes < MIN_SESSION_MEMORY


def test_resource_manager_snapshot():
    manager = ResourceManager(
        SessionsConfig(),
        WorkersConfig(),
        total_memory=TOTAL_MEMORY,
        topology=TOPO_24_12,
    )

    snapshot = manager.snapshot()

    assert snapshot["total_cpus"] == 24
    assert snapshot["physical_cpus"] == 12
    assert snapshot["usable_physical_cpus"] == 12
    assert snapshot["threads_per_session"] == 4
    assert snapshot["memory_per_session_human"].endswith("B")
    assert snapshot["memory_per_session_bytes"] == int(
        int(TOTAL_MEMORY * 0.8) * 4 / 12
    )
    assert snapshot["available_worker_memory_source"] == "host"
    assert "resource_shares" not in snapshot


def test_parse_size_units():
    assert parse_size("512B") == 512
    assert parse_size("512MB") == 512_000_000
    assert parse_size("2GB") == 2_000_000_000
    assert parse_size("1GiB") == 1024**3
    assert parse_size("1.5GiB") == int(1.5 * 1024**3)
    assert parse_size("512") == 512 * MB


def test_parse_size_invalid():
    with pytest.raises(ResourceLimitError):
        parse_size("")
    with pytest.raises(ResourceLimitError):
        parse_size("much")
    with pytest.raises(ResourceLimitError):
        parse_size("0")


def test_parse_resource_setting_memory():
    request = parse_resource_setting(
        "SET mdp_memory_limit = '2GB'"
    )

    assert request is not None
    assert request.memory_bytes == 2_000_000_000
    assert request.threads is None


def test_parse_resource_setting_threads():
    request = parse_resource_setting("SET mdp_threads = 4")

    assert request is not None
    assert request.threads == 4
    assert request.memory_bytes is None


def test_parse_resource_setting_reset():
    assert parse_resource_setting(
        "SET mdp_memory_limit = 'auto'"
    ).clear_memory
    assert parse_resource_setting("SET mdp_threads = 0").clear_threads


def test_parse_resource_setting_ignores_other_sql():
    assert parse_resource_setting("SET memory_limit='1GB'") is None
    assert parse_resource_setting("select 1") is None


def test_parse_resource_setting_invalid_threads():
    with pytest.raises(ResourceLimitError):
        parse_resource_setting("SET mdp_threads = 'many'")


def test_format_bytes():
    assert format_bytes(0) == "unknown"
    assert format_bytes(512) == "512 B"
    assert format_bytes(1024) == "1.0 KiB"
    assert format_bytes(1536) == "1.5 KiB"
