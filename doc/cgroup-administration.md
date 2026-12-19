# Worker memory limits with cgroup v2

This is an administrator guide for Linux: how to enable cgroups for MDTPDB,
how to verify the setup and what to expect when limits are reached. The
[administrator guide](admin-guide.md) links to this document.

## 1. What cgroups provide — and what they do not

MDTPDB can place its child worker processes into separate cgroup v2 leaf
groups:

- SQL session workers;
- DML workers;
- ingestion workers;
- compaction merge workers;
- service processes (metadata/catalog service and gateways) for lifecycle
  containment and aggregate limits.

With cgroups enabled you can:

- set a **per-process** memory limit for execution workers with
  `workers.process_memory_mb`;
- set an **aggregate** memory limit for all child leaf groups with
  `workers.cgroup_memory_mb`;
- reliably terminate processes in a leaf via `cgroup.kill` when a worker
  closes;
- let the kernel OOM-kill a worker, after which the supervisor recreates it.

What MDTPDB cgroups do **not** do:

- control CPU, I/O or PIDs;
- use `memory.high` (soft throttling) — only the hard `memory.max`;
- limit swap through `memory.swap.max`;
- limit the MDTPDB coordinator or processes outside the cgroup;
- protect MDTPDB from unrelated services on the same host that consume CPU, RAM,
  page cache, disk I/O or network bandwidth;
- replace DuckDB limits (`dml.worker_memory_mb`,
  `compaction.merge_memory_mb` and session limits);
- work on Windows (Job Objects are used there) or support cgroup v1.

Cgroups are disabled by default: `workers.cgroup_root: ""`,
`workers.process_memory_mb: 0`, `workers.cgroup_memory_mb: 0`. DuckDB limits
and the parent-death watchdog still apply in that mode.

## 2. Requirements

You need:

1. Linux with cgroup v2 (unified hierarchy).
2. An available `memory` controller.
3. A **delegated** cgroup subtree that the MDTPDB service user can manage.
4. The MDTPDB coordinator must run in a child subgroup of that delegated
   subtree, and the cgroup pointed to by `workers.cgroup_root` must be empty
   (no own processes).

The last point is important. cgroup v2 forbids internal processes: a cgroup
cannot both contain processes and distribute controllers to its children.
Therefore the coordinator must not run directly in `cgroup_root`; it belongs
in a child subgroup such as `app`.

Minimal host check:

```bash
stat -fc %T /sys/fs/cgroup
# expected: cgroup2fs

grep -w memory /sys/fs/cgroup/cgroup.controllers
# expected: a line containing memory

grep -w memory /sys/fs/cgroup/cgroup.subtree_control
# memory must be enabled for child slices; otherwise check host
# systemd/MemoryAccounting settings

systemctl --version | head -2
```

If `/sys/fs/cgroup` is not `cgroup2fs` or `cgroup.controllers` has no
`memory`, do not enable the MDTPDB cgroup mode: the server has no memory
controller and will fall back.

## 3. Recommended setup: systemd on the host

For a native Linux deployment, run MDTPDB as a systemd service and delegate a
cgroup subtree to it.

Example unit:

```ini
[Unit]
Description=MDTPDB
After=network.target

[Service]
Type=simple
User=mdtpdb
Group=mdtpdb
Delegate=yes
DelegateSubgroup=app
MemoryAccounting=yes
ExecStart=/opt/mdtpdb/.venv/bin/python -m mdtpdb.server --config /etc/mdtpdb/server.yaml
Restart=on-failure
```

What the directives do:

- `Delegate=yes` — systemd delegates the unit cgroup to the service processes
  (with `User=` it is made accessible to that user);
- `DelegateSubgroup=app` — the service main process is placed in the `app`
  child group, leaving the unit cgroup empty so it can manage child groups;
- `MemoryAccounting=yes` — enables the memory controller for the unit.

`DelegateSubgroup=` requires systemd 254+. On older systemd the example is
not sufficient: you must provide an equivalent hierarchy manually where the
main process is in a child group and the delegated parent is empty. If you
cannot provide that, leave cgroups disabled.

Reload and start:

```bash
systemctl daemon-reload
systemctl enable --now mdtpdb.service
```

Get the cgroup path for the config as follows:

```bash
systemctl show -p ControlGroup --value mdtpdb.service
# example: /system.slice/mdtpdb.service
```

The full host path is `/sys/fs/cgroup<ControlGroup>`; for the example above it
is `/sys/fs/cgroup/system.slice/mdtpdb.service`. Point `workers.cgroup_root`
at the **unit cgroup without `/app`**.

If the unit has `ProtectControlGroups=yes`, the service cannot write to
cgroupfs. For cgroup mode, relax or remove that restriction, or allow access
to the delegated subtree.

## 4. Enabling in MDTPDB

In `server.yaml`:

```yaml
workers:
  cgroup_root: /sys/fs/cgroup/system.slice/mdtpdb.service
  process_memory_mb: 1024
  cgroup_memory_mb: 8192
```

Meaning:

- `process_memory_mb` — per-process limit for each execution worker (SQL
  session, DML, ingestion, compaction merge);
- `cgroup_memory_mb` — aggregate limit for all child leaf groups created by
  MDTPDB below its parent.

With `cgroup_memory_mb: 0`, no shared `<root>/mdtpdb` parent is created; leaf
groups are created directly under `cgroup_root`:

```text
<root>/mdtpdb-worker-<pid>
```

With `cgroup_memory_mb > 0`:

```text
<root>/mdtpdb/
<root>/mdtpdb/memory.max          # aggregate limit
<root>/mdtpdb/mdtpdb-worker-<pid>/memory.max
```

`process_memory_mb` and `cgroup_memory_mb` are independent:

- containment only (`cgroup_root`) without memory limits is possible;
- only per-process limits are possible;
- both limits can be enabled together.

Service processes (metadata/catalog service and gateways) get leaf cgroups for
containment, but no per-process `memory.max`: `process_memory_mb` does not
apply to them. They do count toward the aggregate limit.

## 5. Docker and other containers

A standard `docker run` on cgroup v2 normally mounts `/sys/fs/cgroup` into the
container **read-only** and uses a private cgroup namespace. The server cannot
create leaf groups in that mode: it logs a warning and stays on the
parent-death watchdog. Setting `workers.cgroup_root` alone does not fix a
default Docker deployment.

A container needs all of the following:

1. A delegated cgroup subtree writable by the container's effective user.
   The official image uses UID/GID `10001`; for rootless/user-namespace
   setups use the corresponding host UID.
2. The container process and the target subtree must be in a **shared
   delegated hierarchy**. cgroup v2 permits writing a PID to `cgroup.procs`
   only when the delegate can write `cgroup.procs` in both the target cgroup
   and the nearest common ancestor of the source and target cgroups. If the
   worker is in one subtree and `cgroup_root` is an unrelated top-level
   cgroup, the write fails with `Permission denied` even if the directory
   looks writable.
3. Visibility of the cgroup hierarchy from the container. A read-write
   bind-mount of a delegated subtree normally uses `--cgroupns=host`.
4. Mount only the dedicated subtree, not the whole `/sys/fs/cgroup`;
   `--privileged` is not required and is not recommended.

Example for infrastructure that already provides a delegated subtree with the
right owner and a shared hierarchy:

```bash
docker run -d --name mdtpdb \
  --cgroupns=host \
  -v /sys/fs/cgroup/mdtpdb:/run/mdtpdb-cgroup:rw \
  ...
```

Server config:

```yaml
workers:
  cgroup_root: /run/mdtpdb-cgroup
```

If the container is not run inside such a delegated hierarchy, cgroup mode
cannot be enabled. For a standard Docker deployment without delegation, keep
`workers.cgroup_root` empty: DuckDB limits and the parent-death watchdog still
work. For hard memory limits, prefer a systemd deployment on the host or an
explicitly configured container runtime with delegated cgroups.

## 6. Verifying after start

There is no dedicated “cgroup active” metric in `mdp.*` or Prometheus. Inspect
the cgroup filesystem and logs.

Find the cgroup path:

```bash
systemctl show -p ControlGroup --value mdtpdb.service
ls -l /sys/fs/cgroup/system.slice/mdtpdb.service
cat /sys/fs/cgroup/system.slice/mdtpdb.service/cgroup.controllers
```

Leaf groups `mdtpdb-worker-<pid>` should appear. With an aggregate limit they
are inside `mdtpdb/`:

```bash
find /sys/fs/cgroup/system.slice/mdtpdb.service -maxdepth 2 \
  -type d -name 'mdtpdb-*'
```

Check the limit and membership:

```bash
cat /sys/fs/cgroup/system.slice/mdtpdb.service/mdtpdb-worker-<pid>/memory.max
cat /sys/fs/cgroup/system.slice/mdtpdb.service/mdtpdb-worker-<pid>/memory.oom.group
cat /sys/fs/cgroup/system.slice/mdtpdb.service/mdtpdb-worker-<pid>/cgroup.procs
```

Expected values:

- `memory.max` — bytes corresponding to `process_memory_mb`;
- `memory.oom.group` — `1`;
- `cgroup.procs` — the PID of the corresponding child worker.

If `cgroup_memory_mb` is set, check the shared parent:

```bash
cat /sys/fs/cgroup/system.slice/mdtpdb.service/mdtpdb/memory.max
```

Look for fallback messages in the logs:

```bash
journalctl -u mdtpdb.service | grep -i cgroup
```

Examples:

- `cgroup: aggregate memory cap unavailable; using per-process leaves` —
  the shared parent could not be prepared; the aggregate limit is off;
- `cgroup: falling back to parent watchdog: ...` — a leaf could not be created
  or the PID could not be written; the memory limit is not active for that
  worker.

If there are no warnings and leaves are visible, cgroup mode is active.

## 7. What to expect when a limit is reached

### Sizing the limits

Start with `workers.process_memory_mb: 0` and `workers.cgroup_memory_mb: 0`,
run a representative workload, and inspect `memory.current`, `memory.peak`
(where available), and `memory.events` in the leaves. Set the per-process limit
above the measured peak with headroom; set the aggregate limit below host RAM
while leaving room for the kernel, the MDTPDB coordinator, service/gateway
processes and page cache. Both limits are hard: too low causes OOM. The
aggregate includes service leaves and page cache; `process_memory_mb` does not
apply to service processes and the coordinator is outside the worker leaves.
Use `sessions.max_active_operations` and worker counts to bound concurrency;
cgroup limits do not replace DuckDB limits. The tarball's `README-INSTALL.md`
has a starting-point example for a dedicated 24 CPU / 32 GiB host.

### Per-process limit

If a worker exceeds its leaf `memory.max`:

- the kernel applies the limit to the **whole** process, not just the DuckDB
  buffer;
- under memory pressure the OOM killer runs; the leaf has
  `memory.oom.group=1`, so the process group of that leaf is terminated;
- the current operation (SQL query, DML job, ingestion or compaction merge)
  fails or is interrupted;
- the supervisor notices the worker death and recreates it;
- for DML inspect `mdp.dml_queue` and the logs; Flight/session clients receive
  an error and the operation must be retried;
- there is no graceful backpressure: applications receive no early warning.
  `memory.high` is not used.

Choose `process_memory_mb` with headroom above the real peak of each worker
class. Too low a limit causes OOM on normal operations.

### Aggregate limit

The parent `memory.max` applies to the sum of all child leaf groups. When it
is reached, the kernel may kill one of the worker processes in the subtree;
which operations are affected is not guaranteed in advance. The aggregate
limit includes execution workers and service/gateway processes, so leave
headroom for the coordinator and service load.

`workers.cgroup_memory_mb` is not a per-session budget or a reservation; it is
an overall ceiling. Use `sessions.max_active_operations` to control how many
heavy operations run concurrently.

### Not limited

- the MDTPDB coordinator and processes not moved into a leaf;
- CPU, I/O, PIDs;
- swap: the code does not set `memory.swap.max`; control host swap separately
  if it is enabled;
- page cache that the kernel can reclaim before invoking OOM.

## 8. Troubleshooting

### `cgroup.procs`: `Permission denied`

The most common cause in containers or manual setups is a violation of
delegation containment: the worker and the target leaf are in different
delegated subtrees, or the user lacks permission on `cgroup.procs` of the
nearest common ancestor. For the systemd setup, check:

- `Delegate=yes`;
- `DelegateSubgroup=app` (or another child group);
- `workers.cgroup_root` points to the **unit cgroup**, not `/app`;
- the service runs as the user to which systemd delegated the cgroup;
- for Docker, check the host subtree owner and `--cgroupns=host`.

Do not try to fix this with `chmod -R` on `/sys/fs/cgroup`: that does not
delegate the cgroup and may affect systemd.

### `cgroup: aggregate memory cap unavailable; using per-process leaves`

Check that:

- `workers.cgroup_root` is a cgroup v2 directory;
- its `cgroup.controllers` includes `memory`;
- the parent cgroup allows the memory controller;
- the service user can write `cgroup.subtree_control` and `memory.max`;
- the cgroup has no own processes (`cgroup_root` must be an empty delegated
  parent and the main process must be in a child group).

The server does not fail; the aggregate limit is simply not enabled.

### `cgroup: falling back to parent watchdog`

Check permissions to create a child cgroup, write `cgroup.procs` and access
the memory controller. Check that `cgroup_root` is not read-only (standard
Docker mounts it read-only) and that the cgroup namespace exposes the target
hierarchy.

### No leaf groups

Check that:

- `workers.cgroup_root` is not empty;
- the server was restarted after changing the config;
- the server runs on Linux;
- the logs contain no cgroup errors.

There are currently no cgroup metrics in `/metrics` or `mdp.*`; the source of
truth is `/sys/fs/cgroup`, `journalctl` and `ps`/`mdp.sessions`.

### OOM / worker exit

Inspect `memory.events` in the leaf or parent, `journalctl`, the operation
status and supervisor logs. After an OOM death the worker is recreated; retry
the unfinished operation. If OOM repeats under normal load, increase the
per-process or aggregate limit, or reduce concurrency
(`sessions.max_active_operations`, `dml.max_parallel_workers`,
`ingestion.worker_processes`).

## 9. Disabling

1. Stop the MDTPDB service.
2. Set:

```yaml
workers:
  cgroup_root: ""
  process_memory_mb: 0
  cgroup_memory_mb: 0
```

3. Start the service again.
4. Confirm that no new leaf groups appear. On graceful shutdown the server
   kills and removes its leaf/parent groups.

On Windows, `workers.process_memory_mb` controls a Job Object independently of
cgroups; set it to `0` separately to disable the OS limit.

After an abrupt coordinator crash, empty cgroup directories may remain. Remove
them manually only after confirming there are no processes in them; do not
remove a cgroup used by other services.

## 10. Current implementation limits

- Linux cgroup v2 only; cgroup v1 is not supported.
- No automatic creation of the delegated hierarchy: the administrator must
  provide it.
- Cgroup mode is not tested end-to-end on a real kernel in CI; unit tests
  cover the file-level logic, so after enabling verify leaves and logs on the
  specific host.
- `memory.max` is a hard limit without soft throttling; exceeding it can cause
  OOM without a graceful warning.
- Standard Docker without a delegated cgroup subtree cannot use cgroup mode;
  use systemd on the host or an explicitly configured container runtime.
- No CPU/PIDs/I/O limits or cgroup metrics in `mdp.*`/Prometheus.

Related documents: [Administrator guide](admin-guide.md),
[Configuration reference](configuration-reference.md),
[Architecture](arch.md).
