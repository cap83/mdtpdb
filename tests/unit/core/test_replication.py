import pytest

from mdtpdb.replication.client import ReplicationClient, ReplicationClientError
from mdtpdb.replication.http_server import ReplicationHttpServer
from mdtpdb.replication.state import ReplicationState, ReplicationStateStore
from mdtpdb.runtime.config import ServerConfig


def test_replication_config_and_read_only(tmp_path):
    config_path = tmp_path / "server.yaml"
    config_path.write_text(
        """
read_only: true
replication:
  enabled: true
  role: replica
  cluster_id: cluster-a
  node_id: replica-a
  primary_url: http://127.0.0.1:9544/
  token: secret
  listen_port: 9555
  poll_interval_ms: 50
  wait_ms: 100
  batch_size: 7
  verify_files: false
""".strip(),
        encoding="utf-8",
    )

    config = ServerConfig.load(str(config_path))

    assert config.read_only is True
    assert config.replication.enabled is True
    assert config.replication.role == "replica"
    assert config.replication.cluster_id == "cluster-a"
    assert config.replication.node_id == "replica-a"
    assert config.replication.primary_url == "http://127.0.0.1:9544"
    assert config.replication.poll_interval_ms == 50
    assert config.replication.wait_ms == 100
    assert config.replication.batch_size == 7
    assert config.replication.verify_files is False


def test_replication_state_round_trip(tmp_path):
    store = ReplicationStateStore(tmp_path / "system.db")
    state = ReplicationState(
        cluster_id="cluster-a",
        node_id="replica-a",
        role="primary",
        epoch=3,
        promoted=True,
    )

    store.save(state)

    loaded = store.load()
    assert loaded == state
    assert loaded.to_dict()["promoted"] is True


def test_replication_http_identity_and_changes():
    current = [2]
    changes = [
        (1, {"format": 1, "entities": [], "deleted": []}),
        (2, {"format": 1, "entities": [], "deleted": []}),
    ]
    server = ReplicationHttpServer(
        "127.0.0.1",
        0,
        token="secret",
        identity=lambda: {
            "cluster_id": "cluster-a",
            "node_id": "primary-a",
            "epoch": 4,
            "current_version": current[0],
        },
        current_version=lambda: current[0],
        change_log_after=lambda after: [
            item for item in changes if item[0] > after
        ],
    )
    server.start()
    try:
        client = ReplicationClient("http://" + server.address, "secret")
        identity = client.identity()
        assert identity["cluster_id"] == "cluster-a"
        assert identity["epoch"] == 4
        assert identity["current_version"] == 2

        response = client.changes(after=0, limit=10, wait_ms=0)
        assert [item["version"] for item in response["changes"]] == [1, 2]
        assert response["current_version"] == 2

        with pytest.raises(ReplicationClientError):
            ReplicationClient(
                "http://" + server.address,
                "wrong",
            ).identity()

        with pytest.raises(ReplicationClientError):
            client.changes(after=3, limit=10, wait_ms=0)
    finally:
        server.stop()
