
from mdtpdb.core.session.sql_session import SQLSession
import multiprocessing as mp
from multiprocessing import shared_memory
import struct
import duckdb
import pyarrow as pa
import pyarrow.flight as flight
from mdtpdb.catalog.metadata import MetadataCache

import json
from dataclasses import asdict

SLOT_SIZE = 8 * 1024 * 1024
SLOTS = 4

class SQLSessionWorker:

    def __init__(self, store):
        self.session = SQLSession()
        self.pending = {}
        self.ctx = mp.get_context("spawn")
        self.shm = shared_memory.SharedMemory(create=True, name=self.session.session_id, size=SLOT_SIZE * SLOTS)
        self.empty_queue = self.ctx.Queue()
        self.ready_queue = self.ctx.Queue()
        self.command_queue = self.ctx.Queue()

        for i in range(SLOTS):
            self.empty_queue.put(i)

        worker = self.ctx.Process(
            target=self.in_process_executor, args=(self.shm.name, self.command_queue, self.empty_queue, self.ready_queue, store)
        )

        worker.start()

    def get_schema_and_generator(self):

        first_slot = self.ready_queue.get()

        if first_slot is None:
            raise RuntimeError("No data")

        first_batch = self.read_slot(first_slot)

        schema = first_batch.schema

        def generator():

            # первый batch

            print("FLIGHT send", first_slot, first_batch.num_rows)

            yield first_batch

            self.empty_queue.put(first_slot)

            while True:

                slot = self.ready_queue.get()

                if slot is None:
                    break

                batch = self.read_slot(slot)

                print("FLIGHT send", slot, batch.num_rows)

                yield batch

                self.empty_queue.put(slot)

        return schema, flight.GeneratorStream(schema, generator())

    def exec_sql(self, command):
        self.command_queue.put(command)

    def in_process_executor(self, shm_name, command_queue, empty_queue, ready_queue, store):
        mc = MetadataCache(store)

        shm = shared_memory.SharedMemory(name=shm_name)
        conn = duckdb.connect(database=':memory:')

        while True:
            try:

                mc.refresh()
                #todo remove
                s = json.dumps(
                    asdict(mc.metadata),
                    indent=2,
                    ensure_ascii=False
                )

                print(s)

                # Blocks indefinitely until an item is available
                command = command_queue.get()

                reader = conn.execute(command).fetch_record_batch(5000)

                for batch in reader:
                    slot = empty_queue.get()

                    print("WORKER write", slot, batch.num_rows)

                    self.write_slot( slot, batch)

                    ready_queue.put(slot)

                ready_queue.put(None)

            except Exception as e:
                print(f"Error: {e}")
                break

    def slot_offset(self, slot):
        return slot * SLOT_SIZE


    def serialize_batch(self, batch):

        sink = pa.BufferOutputStream()

        with pa.ipc.new_stream(sink, batch.schema) as writer:
            writer.write_batch(batch)

        return sink.getvalue()


    def write_slot(self, slot, batch):

        ipc = self.serialize_batch(batch)

        size = ipc.size

        if size + 4 > SLOT_SIZE:
            raise RuntimeError(f"Batch {size} bytes > slot {SLOT_SIZE}")

        offset = self.slot_offset(slot)

        # размер блока
        struct.pack_into("I", self.shm.buf, offset, size)

        dst = self.shm.buf[offset + 4 : offset + 4 + size]

        # важно для Python 3.14
        dst[:] = memoryview(ipc).cast("B")


    def read_slot(self, slot):

        offset = self.slot_offset(slot)

        size = struct.unpack_from("I", self.shm.buf, offset)[0]

        src = self.shm.buf[offset + 4 : offset + 4 + size]

        buf = pa.py_buffer(src)

        reader = pa.ipc.open_stream(buf)

        return reader.read_next_batch()


