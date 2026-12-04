import pytest

from mdtpdb.core.config import SessionsConfig
from mdtpdb.core.resources import (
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
TOTAL_CPUS = 8


def test_plan_divides_resources_into_shares():
    plan = plan_resources(
        SessionsConfig(
            max_sessions=8,
            resource_shares=4,
            memory_fraction=0.5,
        ),
        total_memory=TOTAL_MEMORY,
        total_cpus=TOTAL_CPUS,
    )

    assert plan.resource_shares == 4
    assert plan.memory_per_share_bytes == 1024**3
    assert plan.threads_per_share == 2
    assert plan.default_memory_bytes == int(TOTAL_MEMORY * 0.8)
    assert plan.default_threads == TOTAL_CPUS


def test_explicit_share_overrides_automatic_split():
    plan = plan_resources(
        SessionsConfig(
            resource_shares=4,
            memory_per_session_mb=256,
            threads_per_session=3,
        ),
        total_memory=TOTAL_MEMORY,
        total_cpus=TOTAL_CPUS,
    )

    assert plan.memory_per_share_bytes == 256 * MB
    assert plan.threads_per_share == 3


def test_limits_within_shares():
    plan = plan_resources(
        SessionsConfig(resource_shares=4, memory_fraction=0.5),
        total_memory=TOTAL_MEMORY,
        total_cpus=TOTAL_CPUS,
    )

    limits = plan.limits_for(2)

    assert limits.memory_bytes == 1024**3
    assert limits.threads == 2
    assert limits.mode == "share"


def test_limits_oversubscribed_go_to_os():
    plan = plan_resources(
        SessionsConfig(resource_shares=4, memory_fraction=0.5),
        total_memory=TOTAL_MEMORY,
        total_cpus=TOTAL_CPUS,
    )

    limits = plan.limits_for(5)

    assert limits.memory_bytes == int(TOTAL_MEMORY * 0.8)
    # 8 cores / 5 active queries -> one thread per session
    assert limits.threads == 1
    assert limits.mode == "os"


def test_os_mode_keeps_total_threads_bounded():
    plan = plan_resources(
        SessionsConfig(resource_shares=5),
        total_memory=TOTAL_MEMORY,
        total_cpus=12,
    )

    total = sum(plan.limits_for(active).threads for active in range(6, 13))

    # 6 queries -> 2 threads, 7..12 -> 1; the sum does not exceed the core count
    assert total <= 12


def test_requested_memory_overrides_share():
    plan = plan_resources(
        SessionsConfig(resource_shares=4),
        total_memory=TOTAL_MEMORY,
        total_cpus=TOTAL_CPUS,
    )

    limits = plan.limits_for(1, requested_memory_bytes=2 * 1024**3)

    assert limits.memory_bytes == 2 * 1024**3
    assert limits.threads == 2
    assert limits.mode == "requested"


def test_requested_threads_only():
    plan = plan_resources(
        SessionsConfig(resource_shares=4),
        total_memory=TOTAL_MEMORY,
        total_cpus=TOTAL_CPUS,
    )

    limits = plan.limits_for(10, requested_threads=3)

    assert limits.memory_bytes == int(TOTAL_MEMORY * 0.8)
    assert limits.threads == 3
    assert limits.mode == "requested"


def test_minimum_memory_per_share():
    plan = plan_resources(
        SessionsConfig(resource_shares=100),
        total_memory=1024**3,
        total_cpus=4,
    )

    assert plan.memory_per_share_bytes >= MIN_SESSION_MEMORY


def test_unknown_memory_means_no_limit():
    plan = plan_resources(
        SessionsConfig(resource_shares=3),
        total_memory=0,
        total_cpus=4,
    )

    assert plan.total_memory_bytes == 0
    assert plan.memory_per_share_bytes == 0
    assert plan.default_memory_bytes == 0


def test_threads_at_least_one():
    plan = plan_resources(
        SessionsConfig(resource_shares=64),
        total_memory=1024**3,
        total_cpus=4,
    )

    assert plan.threads_per_share == 1


def test_resource_manager_snapshot():
    manager = ResourceManager(
        SessionsConfig(resource_shares=2),
        total_memory=TOTAL_MEMORY,
        total_cpus=4,
    )

    snapshot = manager.snapshot()

    assert snapshot["resource_shares"] == 2
    assert snapshot["total_cpus"] == 4
    assert snapshot["memory_per_share_human"].endswith("B")
    assert snapshot["default_memory_bytes"] == int(TOTAL_MEMORY * 0.8)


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
        "SET mdtpdb_memory_limit = '2GB'"
    )

    assert request is not None
    assert request.memory_bytes == 2_000_000_000
    assert request.threads is None


def test_parse_resource_setting_threads():
    request = parse_resource_setting("SET mdtpdb_threads = 4")

    assert request is not None
    assert request.threads == 4
    assert request.memory_bytes is None


def test_parse_resource_setting_reset():
    assert parse_resource_setting(
        "SET mdtpdb_memory_limit = 'auto'"
    ).clear_memory
    assert parse_resource_setting("SET mdtpdb_threads = 0").clear_threads


def test_parse_resource_setting_ignores_other_sql():
    assert parse_resource_setting("SET memory_limit='1GB'") is None
    assert parse_resource_setting("select 1") is None


def test_parse_resource_setting_invalid_threads():
    with pytest.raises(ResourceLimitError):
        parse_resource_setting("SET mdtpdb_threads = 'many'")


def test_format_bytes():
    assert format_bytes(0) == "unknown"
    assert format_bytes(512) == "512 B"
    assert format_bytes(1024) == "1.0 KiB"
    assert format_bytes(1536) == "1.5 KiB"
