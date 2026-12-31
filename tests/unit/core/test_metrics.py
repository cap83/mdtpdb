from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from mdtpdb.runtime.metrics import Metrics, MetricsServer


class _CatalogObject:
    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)


def _fake_server():
    schema = _CatalogObject(tables={"orders": object()}, views={"v": object()})
    database = _CatalogObject(schemas={"public": schema})
    return SimpleNamespace(
        metadata=_CatalogObject(databases={"main": database}),
        metadata_store=SimpleNamespace(version=7),
        config=SimpleNamespace(default_db_path="."),
        stats={"started_at": 0},
        sessions_snapshot=lambda: (
            [{"state": "running"}, {"state": "idle"}],
            [],
        ),
    )


def test_metrics_render_counters_histograms_and_gauges():
    metrics = Metrics(_fake_server())

    metrics.query_started("pg")
    metrics.query_finished("pg", "ok", 0.25)
    metrics.query_started("pg")
    metrics.query_finished("pg", "error", 0.5, "42501")
    metrics.auth_failure("invalid")
    metrics.ingest_finished("ok", 0.2, rows=10, bytes_=1024)

    text = metrics.render()

    assert 'mdp_queries_total{protocol="pg",status="ok"} 1' in text
    assert 'mdp_queries_total{protocol="pg",status="error"} 1' in text
    assert 'mdp_errors_total{code_class="42"} 1' in text
    assert "mdp_permission_denied_total 1" in text
    assert 'mdp_auth_failures_total{reason="invalid"} 1' in text
    assert "mdp_query_duration_seconds_count" in text
    assert (
        'mdp_query_duration_seconds_bucket{protocol="pg",le="0.1"} 0'
        in text
    )
    assert (
        'mdp_query_duration_seconds_bucket{protocol="pg",le="0.25"} 1'
        in text
    )
    assert (
        'mdp_query_duration_seconds_bucket{protocol="pg",le="0.5"} 2'
        in text
    )
    assert "mdp_flight_ingest_rows_total 10" in text
    assert "mdp_flight_ingest_bytes_total 1024" in text
    assert 'mdp_sessions{state="running"} 1' in text
    assert 'mdp_catalog_objects{kind="table"} 1' in text
    assert "mdp_catalog_snapshot_version 7" in text
    assert "mdp_build_info" in text


def test_metrics_http_endpoint():
    metrics = Metrics(_fake_server())
    metrics.query_started("pg")
    metrics.query_finished("pg", "ok", 0.01)

    server = MetricsServer(metrics, "127.0.0.1", 0)
    server.start()
    try:
        with urlopen(f"http://{server.address}/metrics", timeout=5) as response:
            body = response.read().decode("utf-8")
            assert response.status == 200
            assert "mdp_queries_total" in body
        with urlopen(f"http://{server.address}/healthz", timeout=5) as response:
            assert response.read() == b"ok\n"
    finally:
        server.stop()


def test_metrics_http_token():
    metrics = Metrics(_fake_server())
    server = MetricsServer(metrics, "127.0.0.1", 0, token="secret")
    server.start()
    try:
        try:
            urlopen(f"http://{server.address}/metrics", timeout=5)
        except HTTPError as exc:
            assert exc.code == 401
        else:
            raise AssertionError("metrics endpoint accepted a request without token")

        request = Request(
            f"http://{server.address}/metrics",
            headers={"Authorization": "Bearer secret"},
        )
        with urlopen(request, timeout=5) as response:
            assert response.status == 200
            assert "mdp_up" in response.read().decode("utf-8")
    finally:
        server.stop()


def test_metrics_profile_families():
    metrics = Metrics(_fake_server())
    metrics.profile_recorded(
        {
            "protocol": "pg",
            "kind": "select",
            "status": "ok",
            "duration_ms": 250.0,
            "rows_returned": 10,
            "rows_affected": 2,
            "bytes_returned": 1024,
            "bytes_written": 2048,
            "spill_bytes": 4096,
        }
    )
    metrics.profile_dropped("queue_full")
    metrics.profile_sampled_out()
    text = metrics.render()

    assert 'mdp_query_profiles_total{protocol="pg",kind="select",status="ok"} 1' in text
    assert 'mdp_query_profile_rows_total{protocol="pg"} 12' in text
    assert 'mdp_query_profile_bytes_total{protocol="pg",direction="returned"} 1024' in text
    assert 'mdp_query_profile_bytes_total{protocol="pg",direction="written"} 2048' in text
    assert 'mdp_query_profile_spill_bytes_total{protocol="pg"} 4096' in text
    assert 'mdp_query_profile_dropped_total{reason="queue_full"} 1' in text
    assert "mdp_query_profile_sampled_out_total 1" in text
