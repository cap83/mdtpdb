package io.mdtpdb.kafka.connect;

import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import io.grpc.StatusRuntimeException;
import java.io.FileInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.util.HashMap;
import java.util.Iterator;
import java.util.Map;
import java.util.concurrent.atomic.AtomicReference;
import org.apache.arrow.flight.Action;
import org.apache.arrow.flight.CallHeaders;
import org.apache.arrow.flight.CallStatus;
import org.apache.arrow.flight.FlightClient;
import org.apache.arrow.flight.FlightClientMiddleware;
import org.apache.arrow.flight.FlightDescriptor;
import org.apache.arrow.flight.Location;
import org.apache.arrow.flight.PutResult;
import org.apache.arrow.flight.Result;
import org.apache.arrow.flight.SyncPutListener;
import org.apache.arrow.memory.ArrowBuf;
import org.apache.arrow.memory.RootAllocator;
import org.apache.arrow.vector.VectorSchemaRoot;
import org.apache.kafka.connect.errors.ConnectException;

final class MdtpdbFlightClient implements AutoCloseable {
    private static final ObjectMapper MAPPER = new ObjectMapper();

    private final MdtpdbSinkConfig config;
    private final RootAllocator allocator = new RootAllocator(Long.MAX_VALUE);
    private final AtomicReference<String> sessionId = new AtomicReference<>();
    private final AtomicReference<String> sessionToken = new AtomicReference<>();
    private FlightClient client;

    MdtpdbFlightClient(MdtpdbSinkConfig config) {
        this.config = config;
    }

    private synchronized void ensureConnected() {
        if (client != null && sessionId.get() != null) {
            return;
        }
        invalidate();
        try {
            Location location = config.tls()
                    ? Location.forGrpcTls(config.host(), config.port())
                    : Location.forGrpcInsecure(config.host(), config.port());
            FlightClient.Builder builder = FlightClient.builder(allocator, location)
                    .intercept(new SessionMiddlewareFactory(sessionId, sessionToken));

            String caPath = config.tlsCaPath();
            if (config.tls() && caPath != null && !caPath.isBlank()) {
                try (InputStream ca = new FileInputStream(caPath)) {
                    builder.trustedCertificates(ca);
                    client = builder.build();
                }
            } else {
                client = builder.build();
            }
            login();
        } catch (Exception exc) {
            invalidate();
            throw new ConnectException("Failed to connect to MDTPDB Flight", exc);
        }
    }

    private void login() throws IOException {
        ObjectNode payload = MAPPER.createObjectNode();
        payload.put("user", config.user());
        payload.put("password", config.password());
        payload.put("database", config.database());
        payload.put("schema", config.schema());
        payload.put("client", "mdtpdb-kafka-connect");

        Iterator<Result> results = client.doAction(
                new Action("login", MAPPER.writeValueAsBytes(payload)));
        if (!results.hasNext()) {
            throw new ConnectException("MDTPDB login returned no result");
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
            throw new ConnectException("MDTPDB login returned an empty session id");
        }
        sessionId.set(id);
    }

    Map<String, Object> put(
            String table,
            VectorSchemaRoot root,
            String database,
            String schema,
            String requestId) {
        ensureConnected();
        try {
            ObjectNode payload = MAPPER.createObjectNode();
            payload.put("table", table);
            payload.put("mode", "append");
            if (database != null && !database.isBlank()) {
                payload.put("database", database);
            }
            if (schema != null && !schema.isBlank()) {
                payload.put("schema", schema);
            }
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
            throw new ConnectException("MDTPDB Flight ingestion failed", exc);
        }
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
