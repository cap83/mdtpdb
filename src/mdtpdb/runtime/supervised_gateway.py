# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""Supervision loop for gateway child processes."""

from __future__ import annotations

import multiprocessing as mp
import threading

from mdtpdb.runtime.errors import StartupError
from mdtpdb.runtime.logger import log
from mdtpdb.runtime.process_job import ProcessJob


class SupervisedGatewayProcess:
    """Keep one gateway child alive and restart it after unexpected exit."""

    def __init__(
        self,
        *,
        target,
        args: tuple,
        name: str,
        label: str,
        log_label: str = "gateway",
        startup_timeout: float = 30.0,
        restart_delay: float = 1.0,
    ) -> None:
        self._context = mp.get_context("spawn")
        self._target = target
        self._args = tuple(args)
        self._name = name
        self._label = label
        self._log_label = log_label
        self._startup_timeout = float(startup_timeout)
        self._restart_delay = max(0.05, float(restart_delay))
        self._stop_requested = threading.Event()
        self._state_lock = threading.RLock()
        self._process = None
        self._job = None
        self._launch()

    def _launch(self) -> None:
        with self._state_lock:
            if self._stop_requested.is_set():
                return
            ready = self._context.Queue()
            process = self._context.Process(
                target=self._target,
                args=(ready, *self._args),
                name=self._name,
                daemon=True,
            )
            process.start()
            job = ProcessJob.attach(process)
            try:
                status, message = ready.get(timeout=self._startup_timeout)
            except Exception as exc:
                process.terminate()
                process.join(timeout=5)
                if job is not None:
                    job.close()
                raise StartupError(f"{self._label} did not start") from exc
            if status != "ok":
                process.terminate()
                process.join(timeout=5)
                if job is not None:
                    job.close()
                raise StartupError(
                    f"Cannot start {self._label}: {message}"
                )
            if self._stop_requested.is_set():
                process.terminate()
                process.join(timeout=5)
                if job is not None:
                    job.close()
                return
            self._process = process
            self._job = job

    def _current_process(self):
        with self._state_lock:
            return self._process

    def _discard_current(self) -> None:
        with self._state_lock:
            process = self._process
            job = self._job
            self._process = None
            self._job = None
        if process is not None and process.is_alive():
            process.terminate()
            process.join(timeout=5)
            if process.is_alive():
                log.warning(
                    "%s did not stop after SIGTERM; killing process",
                    getattr(self, "_log_label", "gateway"),
                )
                process.kill()
                process.join(timeout=5)
        elif process is not None:
            process.join(timeout=1)
        if job is not None:
            job.close()

    def serve(self) -> None:
        while not self._stop_requested.is_set():
            process = self._current_process()
            if process is None:
                try:
                    self._launch()
                except Exception:
                    log.exception(
                        "%s: restart failed; retrying",
                        getattr(self, "_log_label", "gateway"),
                    )
                    if self._stop_requested.wait(self._restart_delay):
                        break
                    continue
                process = self._current_process()
                if process is None:
                    if self._stop_requested.wait(self._restart_delay):
                        break
                    continue
            process.join()
            if self._stop_requested.is_set():
                break
            log.warning(
                "%s exited unexpectedly; restarting",
                getattr(self, "_log_label", "gateway"),
            )
            self._discard_current()
            if self._stop_requested.wait(self._restart_delay):
                break

    def stop(self) -> None:
        self._stop_requested.set()
        self._discard_current()

    def __del__(self):
        try:
            self.stop()
        except Exception:
            pass
