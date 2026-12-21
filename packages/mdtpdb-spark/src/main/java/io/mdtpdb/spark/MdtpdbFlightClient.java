package io.mdtpdb.spark;

import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import java.io.FileInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.util.HashMap;
import java.util.Iterator;
import java.util.Locale;
import java.util.Map;
import java.util.concurrent.atomic.AtomicReference;
import org.apache.arrow.flight.Action;
import org.apache.arrow.flight.CallHeaders;
import org.apache.arrow.flight.CallStatus;
import org.apache.arrow.flight.FlightClient;
import org.apache.arrow.flight.FlightClientMiddleware;
import org.apache.arrow.flight.FlightDescriptor;
import org.apache.arrow.flight.FlightInfo;
import org.apache.arrow.flight.FlightRuntimeException;
import org.apache.arrow.flight.FlightStream;
import org.apache.arrow.flight.Location;
import org.apache.arrow.flight.PutResult;
import org.apache.arrow.flight.Result;
import org.apache.arrow.flight.SyncPutListener;
import org.apache.arrow.memory.ArrowBuf;
import org.apache.arrow.memory.RootAllocator;
import org.apache.arrow.vector.VectorSchemaRoot;

final class MdtpdbFlightClient implements AutoCloseable {
    private static final ObjectMapper MAPPER = new ObjectMapper();

    private final MdtpdbSinkOptions options;
    private final RootAllocator allocator = new RootAllocator(Long.MAX_VALUE);
    private final AtomicReference<String> sessionId = new AtomicReference<>();
    private final AtomicReference<String> sessionToken = new AtomicReference<>();
    private FlightClient client;

    MdtpdbFlightClient(MdtpdbSinkOptions options) {
        this.options = options;
    }

    private synchronized void ensureConnected() {
        if (client != null && sessionId.get() != null) {
            return;
        }
        invalidate();
        try {
            Location location = options.tls
                    ? Location.forGrpcTls(options.host, options.port)
                    : Location.forGrpcInsecure(options.host, options.port);
            FlightClient.Builder builder = FlightClient.builder(allocator, location)
                    .intercept(new SessionMiddlewareFactory(sessionId, sessionToken));

            if (options.tls && options.tlsCaPath != null && !options.tlsCaPath.isBlank()) {
                try (InputStream ca = new FileInputStream(options.tlsCaPath)) {
                    builder.trustedCertificates(ca);
                    client = builder.build();
                }
            } else {
                client = builder.build();
            }
            login();
        } catch (Exception exc) {
            invalidate();
            throw new MdtpdbSinkException(
                    "Failed to connect to MDTPDB Flight at "
                            + options.host + ":" + options.port,
                    exc);
        }
    }

    private void login() throws IOException {
        ObjectNode payload = MAPPER.createObjectNode();
        payload.put("user", options.user);
        payload.put("password", options.password);
        payload.put("database", options.database);
        payload.put("schema", options.schema);
        payload.put("client", "mdtpdb-spark");

        Iterator<Result> results = client.doAction(
                new Action("login", MAPPER.writeValueAsBytes(payload)));
        if (!results.hasNext()) {
            throw new MdtpdbSinkException("MDTPDB login returned no result");
        }
        Result result = results.next();
        while (results.hasNext()) {
            results.next();
        }

        byte[] raw = result.getBody();
        String id = null;
        try {
            JsonNode node = MAPPER.readTree(raw);
            if (node.isObject() && node.hasNonNull("session_id")) {
                id = node.get("session_id").asText();
                if (node.hasNonNull("session_token")) {
                    sessionToken.set(node.get("session_token").asText());
                }
            }
        } catch (IOException ignored) {
            // Compatibility with pre-token servers: raw session id body.
        }
        if (id == null || id.isBlank()) {
            id = new String(raw, StandardCharsets.UTF_8).trim();
        }
        if (id.isBlank()) {
            throw new MdtpdbSinkException("MDTPDB login returned an empty session id");
        }
        sessionId.set(id);
    }

    Map<String, Object> put(
            String table,
            VectorSchemaRoot root,
            String mode,
            String requestId) {
        ensureConnected();
        try {
            ObjectNode payload = MAPPER.createObjectNode();
            payload.put("table", table);
            payload.put("mode", mode);
            payload.put("database", options.database);
            payload.put("schema", options.schema);
            if (requestId != null && !requestId.isBlank()) {
                payload.put("request_id", requestId);
            }

            FlightDescriptor descriptor = FlightDescriptor.command(
                    MAPPER.writeValueAsBytes(payload));
            SyncPutListener listener = new SyncPutListener();
            PutResult putResult = null;
            try {
                FlightClient.ClientStreamListener writer =
                        client.startPut(descriptor, root, listener);
                writer.putNext();
                writer.completed();
                listener.getResult();
                putResult = listener.read();
                return parseResult(putResult);
            } finally {
                if (putResult != null) {
                    putResult.close();
                }
                listener.close();
            }
        } catch (Exception exc) {
            invalidate();
            throw new MdtpdbSinkException("MDTPDB Flight ingestion failed", exc);
        }
    }

    boolean tableExists(String table) {
        ensureConnected();
        String sql = "SELECT 1 AS present FROM "
                + quoteIdentifier(options.database) + "."
                + quoteIdentifier(options.schema) + "."
                + quoteIdentifier(table)
                + " LIMIT 1";
        try {
            FlightInfo info = client.getInfo(
                    FlightDescriptor.command(sql.getBytes(StandardCharsets.UTF_8)));
            if (info.getEndpoints().isEmpty()) {
                return true;
            }
            FlightStream stream = client.getStream(info.getEndpoints().get(0).getTicket());
            try {
                while (stream.next()) {
                    // Consume the result so the session releases its query ticket.
                }
            } finally {
                stream.close();
            }
            return true;
        } catch (FlightRuntimeException exc) {
            String message = exc.getMessage() == null
                    ? ""
                    : exc.getMessage().toLowerCase(Locale.ROOT);
            if (message.contains("does not exist")
                    && (message.contains("relation") || message.contains("table"))) {
                return false;
            }
            throw new MdtpdbSinkException("MDTPDB table existence check failed", exc);
        } catch (Exception exc) {
            throw new MdtpdbSinkException("MDTPDB table existence check failed", exc);
        }
    }

    private static String quoteIdentifier(String identifier) {
        return "\"" + identifier.replace("\"", "\"\"") + "\"";
    }

    private static Map<String, Object> parseResult(PutResult putResult) throws IOException {
        if (putResult == null || putResult.getApplicationMetadata() == null) {
            return new HashMap<>();
        }
        ArrowBuf buffer = putResult.getApplicationMetadata();
        ByteBuffer bytes = buffer.nioBuffer();
        if (!bytes.hasRemaining()) {
            return new HashMap<>();
        }
        byte[] raw = new byte[bytes.remaining()];
        bytes.get(raw);
        return MAPPER.readValue(raw, new TypeReference<Map<String, Object>>() {
        });
    }

    @Override
    public synchronized void close() {
        FlightClient current = client;
        String id = sessionId.get();
        if (current != null && id != null) {
            try {
                Iterator<Result> ignored = current.doAction(
                        new Action("logout", id.getBytes(StandardCharsets.UTF_8)));
                while (ignored.hasNext()) {
                    ignored.next();
                }
            } catch (Exception ignored) {
                // Best-effort logout; the session is also reclaimed by idle expiry.
            }
        }
        invalidate();
        allocator.close();
    }

    private synchronized void invalidate() {
        FlightClient current = client;
        client = null;
        sessionId.set(null);
        sessionToken.set(null);
        if (current != null) {
            try {
                current.close();
            } catch (InterruptedException exc) {
                Thread.currentThread().interrupt();
            }
        }
    }

    private static final class SessionMiddlewareFactory implements FlightClientMiddleware.Factory {
        private final AtomicReference<String> sessionId;
        private final AtomicReference<String> sessionToken;

        SessionMiddlewareFactory(
                AtomicReference<String> sessionId,
                AtomicReference<String> sessionToken) {
            this.sessionId = sessionId;
            this.sessionToken = sessionToken;
        }

        @Override
        public FlightClientMiddleware onCallStarted(org.apache.arrow.flight.CallInfo info) {
            return new FlightClientMiddleware() {
                @Override
                public void onBeforeSendingHeaders(CallHeaders outgoingHeaders) {
                    String id = sessionId.get();
                    if (id != null) {
                        outgoingHeaders.insert("session-id", id);
                        String token = sessionToken.get();
                        if (token != null) {
                            outgoingHeaders.insert("session-token", token);
                        }
                    }
                }

                @Override
                public void onHeadersReceived(CallHeaders incomingHeaders) {
                }

                @Override
                public void onCallCompleted(CallStatus status) {
                }
            };
        }
    }
}
