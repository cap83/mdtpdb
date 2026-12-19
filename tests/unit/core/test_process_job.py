import multiprocessing as mp
import sys
import time

import pytest

from mdtpdb.runtime.process_job import ProcessJob


def _sleep_forever():
    time.sleep(60)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Job Objects only")
def test_process_job_kills_child_when_closed():
    context = mp.get_context("spawn")
    process = context.Process(target=_sleep_forever)
    process.start()
    job = ProcessJob.attach(process)
    assert job is not None
    try:
        assert process.is_alive()
        job.close()
        process.join(timeout=5)
        assert not process.is_alive()
    finally:
        if process.is_alive():
            process.terminate()
            process.join(timeout=5)
