# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Supervised long-lived RPC service processes.

A service child exposes its control RPC endpoints through a ready queue. The
parent keeps the current RPC client pool and restarts the child after an
unexpected exit, updating the pool for subsequent calls.
"""

from __future__ import annotations

import multiprocessing as mp
import threading

from mdtpdb.runtime.errors import StartupError
from mdtpdb.runtime.logger import log
from mdtpdb.runtime.process_job import ProcessJob
from mdtpdb.protocols.control.gateway_rpc import RpcClientPool


class RpcServiceProcess:
    """Own a child RPC service and keep it running."""

    def __init__(
        self,
        *,
        target,
        args: tuple,
        name: str,
        startup_timeout: float = 30.0,
        restart_delay: float = 1.0,
    ) -> None:
        self._target = target
        self._args = tuple(args)
        self._name = str(name)
        self._startup_timeout = float(startup_timeout)
        self._restart_delay = max(0.05, float(restart_delay))
        self._context = mp.get_context("spawn")
        self._state_lock = threading.RLock()
        self._stop_requested = threading.Event()
        self._process = None
        self._job = None
        self._clients = None
        self._child_stop = None
        self._retired_clients = []
        self._start_child()
        self._supervisor = threading.Thread(
            target=self._supervise,
            name=f"mdtpdb-{self._name}-supervisor",
            daemon=True,
        )
        self._supervisor.start()

    def _start_child(self) -> None:
        with self._state_lock:
            if self._stop_requested.is_set():
                return
            ready = self._context.Queue()
            child_stop = self._context.Event()
            process = self._context.Process(
                target=self._target,
                args=(ready, child_stop, *self._args),
                name=self._name,
                daemon=True,
            )
            process.start()
            job = ProcessJob.attach(process)
            try:
                status, value = ready.get(timeout=self._startup_timeout)
            except Exception as exc:
                process.terminate()
                process.join(timeout=5)
                if job is not None:
                    job.close()
                raise StartupError(
                    f"{self._name} did not start"
                ) from exc
            if status != "ok":
                process.join(timeout=5)
                if job is not None:
                    job.close()
                raise StartupError(
                    f"Cannot start {self._name}: {value}"
                )
            clients = RpcClientPool(list(value))
            if self._stop_requested.is_set():
                clients.close()
                process.terminate()
                process.join(timeout=5)
                if job is not None:
                    job.close()
                return
            self._process = process
            self._job = job
            self._clients = clients
            self._child_stop = child_stop
            log.info("%s started (pid %s)", self._name, process.pid)

    def _supervise(self) -> None:
        while not self._stop_requested.is_set():
            with self._state_lock:
                process = self._process
            if process is None:
                if self._stop_requested.wait(self._restart_delay):
                    break
                try:
                    self._start_child()
                except Exception:
                    log.exception("%s: restart failed", self._name)
                continue
            while not self._stop_requested.is_set() and process.is_alive():
                self._stop_requested.wait(0.2)
            if self._stop_requested.is_set():
                break
            with self._state_lock:
                if self._process is not process:
                    continue
                self._retired_clients.append(self._clients)
                self._clients = None
                self._process = None
                job = self._job
                self._job = None
                self._child_stop = None
            if job is not None:
                job.close()
            log.warning("%s exited unexpectedly; restarting", self._name)
            if self._stop_requested.wait(self._restart_delay):
                break
            try:
                self._start_child()
            except Exception:
                log.exception("%s: restart failed", self._name)

    def call(self, method: str, *args, **kwargs):
        with self._state_lock:
            clients = self._clients
        if clients is None:
            raise RuntimeError(f"{self._name} is not running")
        return clients.call(method, *args, **kwargs)

    def close(self) -> None:
        self._stop_requested.set()
        with self._state_lock:
            process = self._process
            job = self._job
            clients = self._clients
            child_stop = self._child_stop
            retired = list(self._retired_clients)
            self._retired_clients.clear()
            self._process = None
            self._job = None
            self._clients = None
            self._child_stop = None
        if child_stop is not None:
            child_stop.set()
        if process is not None:
            process.join(timeout=15)
            if process.is_alive():
                process.terminate()
                process.join(timeout=5)
        if job is not None:
            job.close()
        if clients is not None:
            clients.close()
        for pool in retired:
            try:
                pool.close()
            except Exception:
                pass
        supervisor = getattr(self, "_supervisor", None)
        if supervisor is not None:
            supervisor.join(timeout=5)

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass
