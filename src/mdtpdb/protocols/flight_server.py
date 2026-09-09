import pyarrow as pa
from pyarrow import flight

from mdtpdb.core.session.sql_session import SQLSession
from mdtpdb.core.session.sql_session_worker import SQLSessionWorker
from mdtpdb.core.logger import log

import uuid
import threading

#import pyarrow.flight as flight


# =========================
# Session Worker
# =========================

# class SessionWorker:
#
#     def __init__(self, session_id: str):
#         self.session_id = session_id
#
#     def execute(self, sql: str):
#         print(f"[{self.session_id}] {sql}")
#         return f"Executed: {sql}"



class SessionMiddleware(flight.ServerMiddleware):
    def __init__(self, session_id=None):
        self.session_id = session_id

class SessionMiddlewareFactory(flight.ServerMiddlewareFactory):

    def start_call(self, info, headers):
        session_id = None
        if "session-id" in headers:
            session_id = headers["session-id"][0]

        return SessionMiddleware(session_id)

class MdtpFlightServer(flight.FlightServerBase):

    def __init__(self, server, location):
        self.server = server
        super().__init__(
            location,
            middleware={
                "session": SessionMiddlewareFactory()
            }
        )

        self.workers = {}
        self.lock = threading.Lock()

    def do_action(self, context, action):

        # LOGIN
        if action.type == "login":
            worker = SQLSessionWorker(self.server.metadata_store)

            with self.lock:
                self.workers[worker.session.session_id] = worker

            yield flight.Result(worker.session.session_id.encode())
            return

        # Все остальные команды требуют session-id
        # middleware = context.get_middleware("session")
        #
        # session_id = middleware.session_id
        #
        # if session_id not in self.sessions:
        #     raise KeyError("Invalid session")
        #
        # worker = self.sessions[session_id]
        #
        # # EXECUTE
        # if action.type == "execute":
        #
        #     sql = action.body.to_pybytes().decode()
        #
        #     result = worker.execute(sql)
        #
        #     yield flight.Result(result.encode())

    def get_flight_info(self, context, descriptor):
        mw = context.get_middleware("session")
        session_id = mw.session_id
        worker = self.workers[session_id]
        sql = descriptor.command.decode()
        worker.exec_sql(sql)

        schema, generator = worker.get_schema_and_generator()
        ticket = str(uuid.uuid4())

        worker.pending[ticket] = generator

        return flight.FlightInfo(
            schema,
            descriptor,
            [
                flight.FlightEndpoint(
                    flight.Ticket(ticket.encode()),
                    []
                )
            ],
            -1,
            -1,
        )

    def do_get(self, context, ticket):
        mw = context.get_middleware("session")

        session_id = mw.session_id
        worker = self.workers[session_id]

        generator = worker.pending.pop(
            ticket.ticket.decode()
        )

        return generator #flight.RecordBatchStream(reader)




# =========================
# Run Server
# =========================


    # def get_flight_info(self, context, descriptor):
    #     sql = descriptor.command.decode()
    #     log.info("QUERY REGISTER: %s", sql)
    #     query_id = str(uuid.uuid4())
    #     log.info("QUERY ID: %s", query_id)
    #     self.queries[query_id] = sql
    #     ticket = flight.Ticket(query_id.encode())
    #     endpoint = flight.FlightEndpoint(ticket, [self.location])
    #     return flight.FlightInfo(pa.schema([]), descriptor, [endpoint], -1, -1)
    #
    # def do_get(self, context, ticket):
    #     query_id = ticket.ticket.decode()
    #     sql = self.queries.pop(query_id)
    #     log.info("EXECUTE: %s", sql)
    #     table = self.executor.execute(sql)
    #     log.info("DONE rows=%s columns=%s", table.num_rows, len(table.column_names))
    #     return flight.RecordBatchStream(table)
