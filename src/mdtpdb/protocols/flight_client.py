import pyarrow as pa
import pyarrow.flight as flight


class SessionClientMiddleware(
    flight.ClientMiddleware
):
    def __init__(self, factory):
        self.factory = factory

    def sending_headers(self):

        if self.factory.session_id:
            return {
                "session-id": self.factory.session_id
            }

        return {}

    def received_headers(self, headers):
        pass


class SessionClientMiddlewareFactory(
    flight.ClientMiddlewareFactory
):
    def __init__(self):
        self.session_id = None

    def start_call(self, info):
        return SessionClientMiddleware(self)


class MdtpFlightClient:

    def __init__(self, uri):

        self.middleware = (
            SessionClientMiddlewareFactory()
        )

        self.client = flight.FlightClient(
            uri,
            middleware=[self.middleware]
        )

    def login(self):

        result = next(
            self.client.do_action(
                flight.Action("login", b"")
            )
        )

        self.middleware.session_id = (
            result.body.to_pybytes().decode()
        )

        return self.middleware.session_id

    def query(self, sql: str) -> pa.Table:

        info = self.client.get_flight_info(
            flight.FlightDescriptor.for_command(
                sql.encode()
            )
        )

        endpoint = info.endpoints[0]

        reader = self.client.do_get(
            endpoint.ticket
        )

        return reader.read_all()

    def execute(self, sql: str):

        table = self.query(sql)

        return table.to_pandas()